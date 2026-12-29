import os
import tempfile

# Must be set before resilient_agents modules read the environment.
os.environ["RA_PROVIDER"] = "simulated"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ.setdefault("RA_CHECKPOINT_DB", os.path.join(tempfile.mkdtemp(), "test.sqlite"))

import pytest  # noqa: E402

from resilient_agents.chaos import ChaosConfig, scenario_config  # noqa: E402
from resilient_agents.config import get_settings  # noqa: E402
from resilient_agents.context import build_context  # noqa: E402

QUESTION = "Is nuclear power cheaper than utility-scale solar in 2026?"


def fast_settings(**kw):
    base = dict(provider="simulated", backoff_base_s=0.005, backoff_max_s=0.02, breaker_cooldown_s=60)
    base.update(kw)
    return get_settings(**base)


def make_ctx(scenario: str | None = None, chaos: ChaosConfig | None = None, **kw):
    settings = fast_settings(**kw.pop("settings", {}))
    ctx = build_context(chaos=chaos or scenario_config(scenario), provider="simulated", settings=settings, **kw)
    ctx.chaos.simulated_hang_s = 0.005
    ctx.router.provider.latency = (0.0, 0.005)
    return ctx


@pytest.fixture
def ctx_factory():
    return make_ctx
