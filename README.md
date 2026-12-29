# Resilient Agents

**A planner → parallel workers → judge pipeline on LangGraph that keeps working when its parts fail, plus a chaos lab that proves it.**

[![ci](https://github.com/preksha2166/langgraph-resilient-agents/actions/workflows/ci.yml/badge.svg)](https://github.com/preksha2166/langgraph-resilient-agents/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.12-blue) ![langgraph](https://img.shields.io/badge/LangGraph-1.3-purple) ![tests](https://img.shields.io/badge/tests-52%20passing-brightgreen)

Multi-agent demos usually show the happy path. In production the interesting part is what happens
when a model times out, a provider goes down, a worker returns confident nonsense, the search API
returns 502, or the process dies halfway through. This project builds a research pipeline in which
**every one of those failures is injected on purpose, detected, handled, and recorded**, and an
eval harness measures how much each safety net is worth.

![UI during a cascading-failure run on live Groq models](docs/ui-cascading-failure.jpg)
<sub>A real run (live Groq + Tavily) under the *cascading failure* scenario. The primary worker model is down, so its circuit opens and calls skip it; worker t2 crashes on every try and the planner re-plans around it (t4); a hallucination is injected into t3, caught by the judge and fixed on retry. The replacement t4 came back cut off from the rate-limited fallback model, so the judge dropped it and the run shipped as **degraded**, saying which part is missing. ⚡ marks injected faults.</sub>

---

## What it does

1. **Planner** (`gpt-oss-120b`) breaks a question into *N* independent subtasks.
2. **Workers** (`gpt-oss-20b`) run **in parallel** using LangGraph `Send`. Each one searches the web (Tavily) and writes cited findings.
3. **Judge** (`gpt-oss-120b`) scores each output against the source excerpts. It catches off-topic, unsupported or cut-off answers.
4. A **deterministic policy** turns the scores into an action: `accept`, `retry` the weak tasks with the judge's feedback, `replan` around dead tasks, `degrade` (ship a partial answer that states its gaps), or `fail` honestly.
5. **Synthesizer** writes the final answer from accepted findings only. An optional **human gate** (`interrupt()`) pauses degraded answers for approval.

```mermaid
flowchart LR
    S([start]) --> P[Planner]
    P -- "Send × N" --> W1[Worker t1] & W2[Worker t2] & W3[Worker t3]
    W1 & W2 & W3 --> J[Judge + policy]
    J -- "retry (Send, with feedback)" --> W2
    J -- replan --> P
    J -- degrade + approval --> H{{Human gate}}
    J -- accept / degrade --> Y[Synthesizer]
    H -- approve --> Y
    Y --> E([end])
```

Every LLM call goes through a `ModelRouter` that adds a **per-role fallback chain, per-model circuit
breakers, jittered exponential backoff, self-repair of malformed JSON, a per-model concurrency
limit, a token-bucket rate limiter sized to Groq's tokens/minute quota, a per-call timeout and a
per-run token budget**. State is checkpointed to **SQLite** after every step, so a crashed run resumes without re-paying for finished work.

## Failure matrix

Every row is a runnable scenario (`uv run resilient-agents scenarios`), a test in `tests/test_scenarios.py`, and a row in the eval table.

| Failure | How it's detected | What handles it | Code |
|---|---|---|---|
| Model hangs | per-call `asyncio.wait_for` timeout | backoff + retry, then fallback model | `router.py` |
| 429 rate limit | Groq `RateLimitError` / chaos | honours `Retry-After`, drains the shared token bucket, retries | `router.py`, `resilience.TokenBucket` |
| Provider/model outage | 5xx / connection errors | **circuit breaker** opens after 3 failures; later calls skip that model instantly (half-open probe after cooldown) | `resilience.CircuitBreaker` |
| Malformed JSON / schema echo | Pydantic parse failure, `finish_reason=length` | **self-repair**: re-asks with the parse error attached, then falls back | `router.py`, `providers.py` |
| Hallucinated / off-topic answer | **judge** checks findings against source excerpts | retry with the judge's feedback; dropped and disclosed if it doesn't improve | `agents/judge.py`, `policy.py` |
| Worker crashes every time | worker bulkhead turns exceptions into `failed` results | policy **re-plans**: the planner writes a replacement subtask from a different angle | `agents/worker.py`, `agents/planner.py` |
| Search API down | Tavily error / timeout | retry once, then answer from model knowledge marked **ungrounded**; the run ships as `degraded` | `tools.py` |
| Judge down | every judge model fails | **rule-based judge** (topical overlap, grounding, citations) takes over | `agents/judge.py` |
| Planner down | every planner model fails | fallback single-task plan | `agents/planner.py` |
| Synthesizer down | every synth model fails | deterministic stitched report with renumbered sources | `agents/synthesizer.py` |
| Process crash mid-run | unhandled exception escapes a node | **resume from the SQLite checkpoint**; finished steps aren't re-run (tested) | `runner.resume`, `POST /api/runs/{id}/resume` |
| Runaway cost or loops | token accounting, step count | per-run token budget, `recursion_limit`, per-task retry cap, replan cap | `router.py`, `policy.py` |
| Observability vendor down | LangSmith health check at startup | tracing switches itself off instead of failing every call | `telemetry.py` |
| Everything fails | no usable result | returns "could not answer" plus the reasons instead of making something up | `agents/synthesizer.py` |

## Results

The eval harness runs every scenario twice: with the full system (**resilient**), and with the safety nets removed (**naive**: one attempt per call, no fallback, no judge-driven retry, no re-plan, no resume).

**Simulated provider** (deterministic, so the comparison is exact: same faults, same outputs):

<!-- SIMULATED_TABLE -->

**Live Groq + Tavily** (resilient mode, real models, real faults on top of the injected ones):

<!-- GROQ_TABLE -->

Full per-scenario tables: [`evals/RESULTS_simulated.md`](evals/RESULTS_simulated.md), [`evals/RESULTS_groq.md`](evals/RESULTS_groq.md).

## What running it for real taught me

These came up on live models, not from the design doc:

- **`gpt-oss-20b` often echoed the JSON *schema* back instead of an instance of it** (2 of 3 worker calls in json_schema mode). The router recovered every time (self-repair, then fallback), but it was wasteful. Turning on Groq's strict, constrained decoding (`strict=True`) fixed it at the source, and self-repair is kept as the backstop.
- **The first judge was a pedant.** It scored good answers 4/10 for missing page numbers, so the run degraded for nothing. The fix was a rubric that scores substance, plus giving the judge the source excerpts so it checks claims instead of citation formatting.
- **The judge then caught a real defect**: the fallback model's answer was cut off mid-sentence. That led to `finish_reason == "length"` being treated as malformed output, so it gets repaired instead of shipped.
- **Groq's free tier allows 8k tokens/minute *per model*.** Assigning roles to different models (planner/judge on 120B, workers on 20B) is a capacity decision as much as a quality one, and the token bucket plus `Retry-After` handling keeps 3–5 parallel workers under the limit.
- **Shared rate-limiter state made the test suite 34× slower** (295 s → 8.7 s once fixed). The simulated provider was draining the real per-model token buckets. Buckets are now keyed by limit, and the simulated provider bypasses them.
- **My LangSmith key was rejected (HTTP 403).** Rather than let a broken observability vendor log an error on every call, tracing checks itself at startup and degrades. The UI's own event stream covers the same ground.

## Design decisions

- **The LLM scores; code decides.** The judge only produces scores. `policy.decide()` is a pure function that picks retry, replan, drop or ship, so no prompt can talk the graph into an infinite loop, and every routing decision has a unit test.
- **Workers are bulkheads.** A worker never raises. Provider outages, crashes, deadlines and budget overruns all come back as typed `failed` results, so one bad worker can't cancel its siblings in the same `Send` superstep.
- **Chaos goes in at the real seam.** Injected faults raise the same exception types as the Groq adapter, at the same place in the router, so the recovery code can't tell them apart from real faults. `poison` is the exception: it returns a *valid-but-wrong* answer that only the judge can catch.
- **State is plain JSON.** No live objects in graph state, so checkpoints are portable and a run can resume in a fresh process (the API rebuilds a run from SQLite after a restart).
- **Retries are targeted.** A retry round re-runs only the rejected tasks, and the judge re-scores only new outputs; accepted scores are cached.
- **Per-run breakers, process-wide rate limits.** Groq's quota belongs to the API key, so token buckets are shared. Breakers are per run so one demo user's chaos can't trip another's. In a multi-replica deployment both would live in Redis.

## Quickstart

```bash
uv sync
cp .env.example .env          # add GROQ_API_KEY, TAVILY_API_KEY (LangSmith optional)

# CLI: coloured live trace in the terminal
uv run resilient-agents scenarios
uv run resilient-agents run "Is nuclear cheaper than solar in 2026?" --scenario provider_outage
uv run resilient-agents run "..." --provider simulated --scenario cascading_failure   # no keys needed

# Web UI + API
uv run uvicorn resilient_agents.api:app --port 8000    # http://localhost:8000

# Tests (no keys, ~9 s) and evals
uv run pytest -q
uv run python evals/run_evals.py --provider simulated
uv run python evals/run_evals.py --provider groq --modes resilient
```

Without a `GROQ_API_KEY` everything falls back to a deterministic simulated provider, so CI and
anyone cloning the repo can run every failure path for free.

### API

| method | path | |
|---|---|---|
| `POST` | `/api/runs` | `{question, scenario? \| faults?, provider?, workers?, require_approval?}` → `{run_id}` |
| `GET` | `/api/runs/{id}/stream` | Server-Sent Events: every plan, call, retry, fallback, breaker, score and decision |
| `GET` | `/api/runs/{id}` | final state, report, scorecard, incident log, breaker states |
| `POST` | `/api/runs/{id}/resume` | resume a crashed run from its checkpoint (works after a server restart too) |
| `POST` | `/api/runs/{id}/approve` | `{approve: bool}` answers a human-gate interrupt |
| `GET` | `/api/scenarios`, `/api/health`, `/api/graph` | scenario catalogue, provider/tracing status, compiled graph as Mermaid |

Custom faults are a list of `{target, kind, times}`. For example, `{"target": "model:openai/gpt-oss-20b", "kind": "outage", "times": -1}` takes the worker model down for the whole run.

## Project layout

```
src/resilient_agents/
  graph.py          LangGraph wiring: Send fan-out, judge routing, human gate
  agents/           planner, worker (bulkhead), judge (+ rule-based fallback), synthesizer
  policy.py         deterministic accept/retry/replan/degrade/fail decision
  router.py         fallback chains, breakers, backoff, self-repair, rate limits, budget
  resilience.py     failure taxonomy, CircuitBreaker, TokenBucket, backoff
  chaos.py          fault injector + 12 named scenarios
  providers.py      Groq adapter (error classification) + deterministic simulated provider
  tools.py          Tavily search with retry, cache and ungrounded fallback
  runner.py         run / resume / answer-interrupt; reliability scorecard
  api.py            FastAPI + SSE, SQLite checkpointer, demo guardrails
  static/           live UI (vanilla JS, no build step)
tests/              52 tests: primitives, policy, router, every scenario end-to-end, API
evals/              chaos eval matrix (resilient vs naive), results
```

## Deploy (Render)

`render.yaml` is a Blueprint: **New → Blueprint →** pick the repo, then paste `GROQ_API_KEY`,
`TAVILY_API_KEY` (and optionally `LANGSMITH_API_KEY`). The public demo is rate-limited per IP and
capped at 2 concurrent runs to protect the free Groq quota; the *Simulated $0* mode is unlimited.

## What I'd do next

- Move breakers and token buckets to Redis, and checkpoints to Postgres, for multi-replica deployments.
- Calibrate the judge against a small human-labelled set (LangSmith dataset) and track agreement over time.
- Cost-aware routing: pick the cheapest model whose recent judge scores clear the bar for each role.
- OpenTelemetry spans alongside LangSmith, so the incident log feeds normal on-call tooling.

---

Built by **Preksha Dewoolkar** · MS in AI, Northeastern University ·
[GitHub](https://github.com/preksha2166)
