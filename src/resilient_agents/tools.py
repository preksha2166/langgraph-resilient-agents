"""Web search with its own failure handling: timeout, one retry, a small cache, and
a graceful 'ungrounded' fallback if the search API itself is down."""

from __future__ import annotations

import asyncio
import os
from collections import OrderedDict
from dataclasses import dataclass, field

from .chaos import ChaosInjector
from .config import Settings
from .events import emit
from .resilience import ToolError
from .schemas import Source


@dataclass
class SearchOutcome:
    sources: list[Source]
    grounded: bool
    error: str | None = None
    cached: bool = False


class _LRU(OrderedDict):
    def __init__(self, size=128):
        super().__init__()
        self.size = size

    def get_(self, k):
        if k in self:
            self.move_to_end(k)
            return self[k]
        return None

    def put(self, k, v):
        self[k] = v
        self.move_to_end(k)
        if len(self) > self.size:
            self.popitem(last=False)


_CACHE = _LRU()


@dataclass
class SearchTool:
    settings: Settings
    chaos: ChaosInjector = field(default_factory=ChaosInjector)
    simulated: bool = False

    async def _tavily(self, query: str) -> list[Source]:
        from tavily import AsyncTavilyClient

        client = AsyncTavilyClient(api_key=os.environ["TAVILY_API_KEY"])
        res = await asyncio.wait_for(
            client.search(query, max_results=self.settings.search_results, search_depth="basic"),
            timeout=self.settings.search_timeout_s,
        )
        out = []
        for i, r in enumerate(res.get("results", [])[: self.settings.search_results], start=1):
            out.append(Source(n=i, title=(r.get("title") or "")[:160], url=r.get("url", ""),
                              snippet=(r.get("content") or "")[: self.settings.search_snippet_chars]))
        return out

    @staticmethod
    def _fake(query: str) -> list[Source]:
        slug = "-".join(query.lower().split()[:5])
        return [
            Source(n=1, title=f"Overview: {query}", url=f"https://example.org/{slug}",
                   snippet=f"Simulated source summarising {query}."),
            Source(n=2, title=f"Recent analysis of {query}", url=f"https://example.com/analysis/{slug}",
                   snippet=f"Simulated recent data about {query}."),
        ]

    async def search(self, query: str, task_id: str, task_index: int) -> SearchOutcome:
        emit("tool_call", tool="search", task_id=task_id, query=query)
        if (hit := _CACHE.get_(query)) is not None and not self.chaos.config.enabled:
            emit("tool_ok", tool="search", task_id=task_id, results=len(hit), cached=True)
            return SearchOutcome(hit, True, cached=True)

        last_err = None
        for attempt in range(2):
            try:
                self.chaos.before_search(task_index)
                if self.simulated or not self.settings.tavily_available:
                    await asyncio.sleep(0.1)
                    sources = self._fake(query)
                else:
                    sources = await self._tavily(query)
                if not sources:
                    raise ToolError("search returned zero results")
                _CACHE.put(query, sources)
                emit("tool_ok", tool="search", task_id=task_id, results=len(sources))
                return SearchOutcome(sources, True)
            except Exception as e:  # network, timeout, API error, chaos
                last_err = f"{type(e).__name__}: {e}"
                emit("tool_error", tool="search", task_id=task_id, attempt=attempt + 1, message=last_err[:200],
                     injected=str(e).startswith("[chaos]"))
                if attempt == 0:
                    await asyncio.sleep(0.5)

        emit("degraded", task_id=task_id, reason="search unavailable; answering from model knowledge (ungrounded)")
        return SearchOutcome([], False, error=last_err)
