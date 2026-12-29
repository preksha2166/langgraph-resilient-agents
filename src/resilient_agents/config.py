"""Runtime settings. Everything is overridable through environment variables so the
same code runs locally, in CI (simulated provider, no keys) and on Render."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()

GPT_OSS_120B = "openai/gpt-oss-120b"
GPT_OSS_20B = "openai/gpt-oss-20b"
QWEN_27B = "qwen/qwen3.8-27b"

# Each role gets an ordered fallback chain. The primary model is first.
# Workers default to the small model: they are the most numerous calls and Groq's
# free tier allows 8k tokens/minute *per model*, so spreading roles across models
# is itself a capacity decision.
DEFAULT_CHAINS: dict[str, list[str]] = {
    "planner": [GPT_OSS_120B, QWEN_27B, GPT_OSS_20B],
    "worker": [GPT_OSS_20B, QWEN_27B, GPT_OSS_120B],
    "judge": [GPT_OSS_120B, QWEN_27B, GPT_OSS_20B],
    "synthesizer": [GPT_OSS_120B, GPT_OSS_20B, QWEN_27B],
}

# USD per 1M tokens (input, output). Estimates for the paid tier, used only to show
# what a run *would* cost; edit if Groq's price sheet changes.
PRICING: dict[str, tuple[float, float]] = {
    GPT_OSS_120B: (0.15, 0.60),
    GPT_OSS_20B: (0.075, 0.30),
    QWEN_27B: (0.20, 0.60),
}

# Whether to use strict (constrained) JSON decoding. gpt-oss needs it, or it echoes the
# schema back. qwen under strict mode truncated long string fields mid-word (finish_reason
# "stop", always about 200 tokens), so it runs non-strict and a validator checks the prose.
STRICT_JSON: dict[str, bool] = {GPT_OSS_120B: True, GPT_OSS_20B: True, QWEN_27B: False}

# Free-tier limits measured from Groq's 429 responses (per model, per API key).
# rpd = requests/day, otpm = output tokens/minute (None = only the shared TPM applies),
# max_out = cap on max_tokens so one request can never exceed the model's output budget.
MODEL_LIMITS: dict[str, dict] = {
    GPT_OSS_120B: {"rpd": 100, "otpm": None, "max_out": 1600},
    GPT_OSS_20B: {"rpd": 100, "otpm": None, "max_out": 1600},
    QWEN_27B: {"rpd": 100, "otpm": 1000, "max_out": 600},
}

# Model-specific request options.
MODEL_OPTIONS: dict[str, dict] = {
    GPT_OSS_120B: {"reasoning_effort": "low"},
    GPT_OSS_20B: {"reasoning_effort": "low"},
    QWEN_27B: {"reasoning_effort": "none"},
}


def _env_int(name: str, default: int) -> int:
    return int(os.getenv(name, default))


def _env_float(name: str, default: float) -> float:
    return float(os.getenv(name, default))


def _env_bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    # Pipeline shape
    max_workers: int = field(default_factory=lambda: _env_int("RA_MAX_WORKERS", 5))
    default_workers: int = field(default_factory=lambda: _env_int("RA_DEFAULT_WORKERS", 3))
    max_rounds: int = field(default_factory=lambda: _env_int("RA_MAX_ROUNDS", 2))
    max_replans: int = field(default_factory=lambda: _env_int("RA_MAX_REPLANS", 1))
    accept_score: int = field(default_factory=lambda: _env_int("RA_ACCEPT_SCORE", 6))

    # Per-call resilience
    attempts_per_model: int = field(default_factory=lambda: _env_int("RA_ATTEMPTS_PER_MODEL", 2))
    llm_timeout_s: float = field(default_factory=lambda: _env_float("RA_LLM_TIMEOUT", 30.0))
    worker_deadline_s: float = field(default_factory=lambda: _env_float("RA_WORKER_DEADLINE", 90.0))
    backoff_base_s: float = field(default_factory=lambda: _env_float("RA_BACKOFF_BASE", 0.5))
    backoff_max_s: float = field(default_factory=lambda: _env_float("RA_BACKOFF_MAX", 8.0))
    breaker_threshold: int = field(default_factory=lambda: _env_int("RA_BREAKER_THRESHOLD", 3))
    breaker_cooldown_s: float = field(default_factory=lambda: _env_float("RA_BREAKER_COOLDOWN", 20.0))
    per_model_concurrency: int = field(default_factory=lambda: _env_int("RA_MODEL_CONCURRENCY", 3))
    tokens_per_minute: int = field(default_factory=lambda: _env_int("RA_TPM", 8000))

    # Budget guardrail: a run that burns more than this many tokens is cut short
    # and answered with what it has.
    run_token_budget: int = field(default_factory=lambda: _env_int("RA_RUN_TOKEN_BUDGET", 60000))

    # Tools
    search_results: int = field(default_factory=lambda: _env_int("RA_SEARCH_RESULTS", 3))
    search_timeout_s: float = field(default_factory=lambda: _env_float("RA_SEARCH_TIMEOUT", 15.0))
    search_snippet_chars: int = field(default_factory=lambda: _env_int("RA_SNIPPET_CHARS", 600))

    # Provider: "groq" (real) or "simulated" (deterministic fake LLM + fake search).
    provider: str = field(default_factory=lambda: os.getenv("RA_PROVIDER", "groq"))

    # Public demo protection
    max_concurrent_runs: int = field(default_factory=lambda: _env_int("RA_MAX_CONCURRENT_RUNS", 2))

    checkpoint_db: str = field(default_factory=lambda: os.getenv("RA_CHECKPOINT_DB", "checkpoints.sqlite"))

    chains: dict[str, list[str]] = field(default_factory=lambda: {k: list(v) for k, v in DEFAULT_CHAINS.items()})

    @property
    def groq_available(self) -> bool:
        return bool(os.getenv("GROQ_API_KEY"))

    @property
    def tavily_available(self) -> bool:
        return bool(os.getenv("TAVILY_API_KEY"))


def get_settings(**overrides) -> Settings:
    s = Settings()
    for k, v in overrides.items():
        setattr(s, k, v)
    return s
