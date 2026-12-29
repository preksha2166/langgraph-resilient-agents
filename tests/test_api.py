import time

from fastapi.testclient import TestClient

from resilient_agents.api import app

from .conftest import QUESTION


def wait(client, rid, until=("success", "degraded", "failed", "crashed", "awaiting_approval", "rejected"), t=20):
    end = time.time() + t
    while time.time() < end:
        r = client.get(f"/api/runs/{rid}").json()
        if r["status"] in until:
            return r
        time.sleep(0.1)
    raise AssertionError("run did not finish")


def test_health_and_scenarios():
    with TestClient(app) as c:
        h = c.get("/api/health").json()
        assert h["ok"] and "worker" in h["chains"]
        sc = c.get("/api/scenarios").json()
        assert {s["id"] for s in sc} >= {"happy_path", "provider_outage", "crash_and_resume"}


def test_run_lifecycle_and_stream():
    with TestClient(app) as c:
        rid = c.post("/api/runs", json={"question": QUESTION, "provider": "simulated", "scenario": "happy_path"}).json()["run_id"]
        r = wait(c, rid)
        assert r["status"] == "success" and r["report"]
        assert r["summary"]["llm_calls"] >= 5
        with c.stream("GET", f"/api/runs/{rid}/stream") as s:
            lines = []
            for line in s.iter_lines():
                if line.startswith("data:"):
                    lines.append(line)
                if '"run_end"' in line:
                    break
        assert any('"plan"' in x for x in lines) and any('"run_end"' in x for x in lines)


def test_crash_then_resume_over_http():
    with TestClient(app) as c:
        rid = c.post("/api/runs", json={"question": QUESTION, "provider": "simulated",
                                        "scenario": "crash_and_resume"}).json()["run_id"]
        assert wait(c, rid)["status"] == "crashed"
        assert c.post(f"/api/runs/{rid}/resume").status_code == 200
        r = wait(c, rid, until=("success", "degraded", "failed"))
        assert r["status"] == "success"
        assert r["summary"]["crashes_survived"] == 1
        assert r["incidents"][0]["handled_by"] == "resumed from SQLite checkpoint"


def test_validation_and_unknown_scenario():
    with TestClient(app) as c:
        assert c.post("/api/runs", json={"question": "hi"}).status_code == 422
        assert c.post("/api/runs", json={"question": QUESTION, "scenario": "nope"}).status_code == 400
        assert c.get("/api/runs/doesnotexist").status_code == 404
