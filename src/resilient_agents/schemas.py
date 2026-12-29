"""Structured-output contracts for every agent, plus the shapes stored in graph state.

The LLM schemas avoid numeric constraints (ge/le, min_length) on purpose: Groq's
strict json_schema mode rejects some of them. We validate and clamp in code after
parsing instead."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# ----------------------------------------------------------------- LLM outputs


class PlannedTask(BaseModel):
    title: str = Field(description="Short name of the subtask, 3-8 words")
    instructions: str = Field(description="What the worker must find out, 1-2 sentences")
    search_query: str = Field(description="A focused web search query for this subtask")


class PlanOutput(BaseModel):
    strategy: str = Field(description="One sentence on how the question was decomposed")
    tasks: list[PlannedTask] = Field(description="Independent subtasks that can run in parallel")


class WorkerOutput(BaseModel):
    findings: str = Field(description="Answer to the subtask in 80-180 words of plain prose, citing [n] source numbers")
    key_points: list[str] = Field(description="2-4 short bullet facts")
    confidence: float = Field(description="0.0-1.0, how well the sources support the findings")
    cited_sources: list[int] = Field(description="Numbers of the sources actually used")


class TaskScore(BaseModel):
    task_id: str
    score: int = Field(description="1-10. 1 = wrong/off-topic, 6 = acceptable, 10 = excellent")
    on_topic: bool = Field(description="Does the output actually address the subtask?")
    issues: str = Field(description="Concrete problems, or 'none'. This is fed back to the worker on retry.")


class JudgeOutput(BaseModel):
    scores: list[TaskScore]
    notes: str = Field(description="One sentence overall assessment")


class SynthesisOutput(BaseModel):
    report_markdown: str = Field(description="The final answer in Markdown, 200-400 words, with a short 'Sources' list")


# ----------------------------------------------------------- state payloads


class Task(BaseModel):
    id: str
    index: int
    title: str
    instructions: str
    search_query: str
    replaces: str | None = None  # set when created by a re-plan
    abandoned: bool = False


class Source(BaseModel):
    n: int
    title: str
    url: str
    snippet: str = ""


ResultStatus = Literal["ok", "degraded", "failed"]


class WorkerResult(BaseModel):
    task_id: str
    status: ResultStatus
    round: int
    findings: str = ""
    key_points: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    sources: list[Source] = Field(default_factory=list)
    grounded: bool = False
    model: str | None = None
    attempts: int = 0
    fallbacks: list[str] = Field(default_factory=list)
    errors: list[dict] = Field(default_factory=list)
    failure_kind: str | None = None
    latency_ms: int = 0
    degraded_reason: str | None = None


class Score(BaseModel):
    task_id: str
    round: int
    score: int
    on_topic: bool
    issues: str
    judge: Literal["llm", "heuristic"] = "llm"
