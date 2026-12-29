"""LLM providers behind one tiny interface.

`GroqProvider` is the real one. `SimulatedProvider` is a deterministic stand-in used
by the test suite, CI, and the demo's "simulated" mode, so the pipeline (and every
failure path) can be exercised without keys or quota."""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
import re
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel

from .config import MODEL_OPTIONS, STRICT_JSON
from .resilience import FailureKind, LLMCallError
from .schemas import JudgeOutput, PlanOutput, SynthesisOutput, WorkerOutput


@dataclass
class Completion:
    parsed: BaseModel | None
    raw_text: str
    input_tokens: int
    output_tokens: int
    parse_error: str | None = None


class Provider(Protocol):
    name: str

    async def complete(self, model: str, messages: list[tuple[str, str]], schema: type[BaseModel],
                       max_tokens: int, timeout: float) -> Completion: ...


# ------------------------------------------------------------------------ groq


def classify_groq_error(exc: Exception) -> LLMCallError:
    import groq

    msg = str(exc)
    retry_after = None
    resp = getattr(exc, "response", None)
    if resp is not None:
        try:
            ra = resp.headers.get("retry-after")
            retry_after = float(ra) if ra else None
        except (TypeError, ValueError):
            retry_after = None

    low_msg = msg.lower()
    if isinstance(exc, groq.RateLimitError) and ("per day" in low_msg or "(rpd)" in low_msg or "(tpd)" in low_msg):
        m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", low_msg)
        secs = None
        if m and any(m.groups()):
            h, mi, s = (float(x) if x else 0.0 for x in m.groups())
            secs = h * 3600 + mi * 60 + s
        return LLMCallError(msg, kind=FailureKind.QUOTA_EXHAUSTED, retry_after=secs or 3600.0)

    if isinstance(exc, groq.APITimeoutError) or isinstance(exc, asyncio.TimeoutError | TimeoutError):
        kind = FailureKind.TIMEOUT
    elif isinstance(exc, groq.RateLimitError):
        kind = FailureKind.REQUEST_TOO_LARGE if "too large" in msg.lower() else FailureKind.RATE_LIMIT
    elif isinstance(exc, groq.AuthenticationError | groq.PermissionDeniedError):
        kind = FailureKind.AUTH
    elif isinstance(exc, groq.APIConnectionError):
        kind = FailureKind.CONNECTION
    elif isinstance(exc, groq.BadRequestError):
        low = msg.lower()
        if any(s in low for s in ("json_validate_failed", "tool_use_failed", "output_parse_failed", "did not call a tool")):
            kind = FailureKind.MALFORMED_OUTPUT
        elif "too large" in low or "context_length" in low:
            kind = FailureKind.REQUEST_TOO_LARGE
        else:
            kind = FailureKind.BAD_REQUEST
    elif isinstance(exc, groq.APIStatusError) and getattr(exc, "status_code", 0) >= 500:
        kind = FailureKind.SERVER_ERROR
    else:
        kind = FailureKind.UNKNOWN
    return LLMCallError(msg, kind=kind, retry_after=retry_after)


class GroqProvider:
    name = "groq"

    async def complete(self, model, messages, schema, max_tokens, timeout) -> Completion:
        from langchain_groq import ChatGroq

        llm = ChatGroq(model=model, temperature=0.2, max_retries=0, max_tokens=max_tokens,
                       request_timeout=timeout, **MODEL_OPTIONS.get(model, {}))
        # strict=True turns on constrained decoding. Without it gpt-oss-20b often echoes the
        # JSON *schema* back instead of an instance of it (3 of 3 calls in an isolated test).
        structured = llm.with_structured_output(schema, method="json_schema", strict=STRICT_JSON.get(model, True),
                                                include_raw=True)
        try:
            out = await asyncio.wait_for(structured.ainvoke(messages), timeout=timeout)
        except Exception as exc:  # map SDK errors into our taxonomy
            raise classify_groq_error(exc) from exc
        raw = out.get("raw")
        usage = getattr(raw, "usage_metadata", None) or {}
        err = out.get("parsing_error")
        finish = (getattr(raw, "response_metadata", None) or {}).get("finish_reason")
        if finish == "length" and not err:
            # Hit max_tokens: the JSON may still parse, but the prose inside is cut off.
            err = "output was truncated at max_tokens; answer more concisely"
            out["parsed"] = None
        return Completion(
            parsed=out.get("parsed"),
            raw_text=getattr(raw, "content", "") or "",
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            parse_error=str(err) if err else None,
        )


# ------------------------------------------------------------------- simulated

_ANGLES = [
    ("Background and definitions", "Explain the core concepts and how they are measured."),
    ("Current numbers and recent data", "Find the most recent figures and where they come from."),
    ("Trade-offs and comparison", "Compare the main options on cost, risk and practicality."),
    ("Outlook and open questions", "Summarise forecasts and what experts still disagree on."),
    ("Practical implications", "Explain what this means for someone acting on it today."),
]


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", s.lower())}


class SimulatedProvider:
    """Deterministic fake. Output depends only on the prompt, so tests are stable."""

    name = "simulated"

    def __init__(self, latency: tuple[float, float] = (0.15, 0.6)):
        self.latency = latency

    async def complete(self, model, messages, schema, max_tokens, timeout) -> Completion:
        prompt = "\n".join(c for _, c in messages)
        seed = int(hashlib.sha256((model + prompt).encode()).hexdigest()[:8], 16)
        rng = random.Random(seed)
        await asyncio.sleep(rng.uniform(*self.latency))
        parsed = self._build(schema, prompt)
        text = parsed.model_dump_json()
        return Completion(parsed=parsed, raw_text=text, input_tokens=len(prompt) // 4,
                          output_tokens=len(text) // 4)

    def _build(self, schema: type[BaseModel], prompt: str) -> BaseModel:
        if schema is PlanOutput:
            m = re.search(r"exactly (\d+) subtasks", prompt)
            n = int(m.group(1)) if m else 3
            q = re.search(r"QUESTION:\s*(.+)", prompt)
            topic = (q.group(1).strip() if q else "the question")[:80]
            start = 0
            if "REPLAN" in prompt:
                start = 3  # pick different angles when routing around a failure
            tasks = []
            for i in range(n):
                title, instr = _ANGLES[(start + i) % len(_ANGLES)]
                tasks.append({"title": title, "instructions": f"{instr} Topic: {topic}",
                              "search_query": f"{topic} {title.lower()}"})
            return PlanOutput(strategy=f"Split '{topic}' into {n} independent angles.", tasks=tasks)

        if schema is WorkerOutput:
            t = re.search(r"SUBTASK:\s*(.+)", prompt)
            title = t.group(1).strip() if t else "the subtask"
            return WorkerOutput(
                findings=(f"On {title.lower()}: the sources agree on the main point [1] and add recent "
                          f"context [2]. Taken together, {title.lower()} points to a clear but qualified answer, "
                          f"with the caveats that source [1] covers only one region."),
                key_points=[f"{title}: main finding backed by [1]", f"{title}: recent context from [2]"],
                confidence=0.78, cited_sources=[1, 2])

        if schema is JudgeOutput:
            scores = []
            for tid, title, block in re.findall(r"### (t\d+) \| (.+?)\n(.*?)(?=\n### t\d+ \||\Z)", prompt, re.S):
                m = re.search(r"FINDINGS: (.*)", block)
                body = m.group(1) if m else block
                overlap = len(_words(title) & _words(body))
                ok = overlap >= 1
                scores.append({"task_id": tid, "score": 8 if ok else 2, "on_topic": ok,
                               "issues": "none" if ok else "Output does not address the subtask at all; it reads like an unrelated answer."})
            return JudgeOutput(scores=scores, notes="Simulated judge: topical overlap check.")

        if schema is SynthesisOutput:
            q = re.search(r"QUESTION:\s*(.+)", prompt)
            topic = q.group(1).strip() if q else "the question"
            sections = re.findall(r"### (t\d+) \| (.+?)\n", prompt)
            body = "\n".join(f"- **{title}**: covered by worker {tid}." for tid, title in sections)
            return SynthesisOutput(report_markdown=f"## Answer: {topic}\n\n{body}\n\n_Simulated synthesis._")

        raise ValueError(f"simulated provider has no template for {schema.__name__}")


def make_provider(kind: str) -> Provider:
    if kind == "simulated":
        # RA_SIM_LATENCY="0.6,1.6" slows the fake model down (used for demo recordings).
        lo, hi = (float(x) for x in os.getenv("RA_SIM_LATENCY", "0.15,0.6").split(","))
        return SimulatedProvider(latency=(lo, hi))
    return GroqProvider()
