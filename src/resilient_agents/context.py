"""Per-run runtime dependencies, injected into every node through LangGraph's
`context_schema`. These objects are live (clients, breakers, counters) and are
deliberately *not* part of checkpointed state."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from .chaos import ChaosConfig, ChaosInjector
from .config import Settings, get_settings
from .events import emit
from .providers import make_provider
from .router import ModelRouter
from .tools import SearchTool


@dataclass
class RunContext:
    settings: Settings
    router: ModelRouter
    search: SearchTool
    chaos: ChaosInjector
    require_approval: bool = False
    n_workers: int = 3
    extra: dict = field(default_factory=dict)


def build_context(*, chaos: ChaosConfig | None = None, provider: str | None = None,
                  n_workers: int | None = None, require_approval: bool = False,
                  settings: Settings | None = None) -> RunContext:
    s = settings or get_settings()
    if provider:
        s.provider = provider
    if s.provider == "groq" and not s.groq_available:
        s.provider = "simulated"
    injector = ChaosInjector(chaos or ChaosConfig(),
                             on_inject=lambda e: emit("chaos", **e),
                             simulated_hang_s=float(os.getenv("RA_CHAOS_HANG", "1.5")))
    prov = make_provider(s.provider)
    router = ModelRouter(prov, s, injector)
    search = SearchTool(s, injector, simulated=(s.provider == "simulated"))
    n = max(1, min(n_workers or s.default_workers, s.max_workers))
    return RunContext(s, router, search, injector, require_approval, n)
