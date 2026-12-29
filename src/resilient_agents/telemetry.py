"""LangSmith tracing that fails safe: if the key is missing or rejected, tracing is
switched off once at startup instead of erroring (or silently dropping traces) on
every call. Observability tooling is a dependency like any other: when it fails,
the product should degrade, not break."""

from __future__ import annotations

import logging
import os

log = logging.getLogger("resilient_agents")

_status: dict = {"enabled": False, "reason": "not checked", "project": None}


def configure_tracing() -> dict:
    key = os.getenv("LANGSMITH_API_KEY")
    want = os.getenv("LANGSMITH_TRACING", "false").lower() == "true"
    project = os.getenv("LANGSMITH_PROJECT", "resilient-agents")
    if not want or not key:
        os.environ["LANGSMITH_TRACING"] = "false"
        _status.update(enabled=False, reason="disabled or no key", project=None)
        return _status
    try:
        import requests

        endpoint = os.getenv("LANGSMITH_ENDPOINT", "https://api.smith.langchain.com")
        r = requests.get(f"{endpoint}/api/v1/sessions?limit=1", headers={"x-api-key": key}, timeout=8)
        if r.status_code == 200:
            _status.update(enabled=True, reason="ok", project=project)
            return _status
        reason = f"LangSmith rejected the key (HTTP {r.status_code})"
    except Exception as e:  # network down etc.
        reason = f"LangSmith unreachable ({type(e).__name__})"
    os.environ["LANGSMITH_TRACING"] = "false"
    _status.update(enabled=False, reason=reason, project=None)
    log.warning("tracing disabled: %s", reason)
    return _status


def tracing_status() -> dict:
    return dict(_status)
