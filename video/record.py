"""Records the demo video of the real UI.

    uv run --no-project --with playwright --with imageio-ffmpeg python video/record.py

It starts its own server (simulated provider, slowed down so viewers can follow), drives the
UI with a visible cursor, shows title cards between scenarios, then writes:
    video/out/resilient-agents-demo.mp4   1920x1080 H.264, no audio
    video/out/marks.json                  start time of every segment (feeds the script)
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent
ROOT = HERE.parent
OUT = HERE / "out"
sys.path.insert(0, str(HERE))
from segments import REPO, SEGMENTS, min_seconds  # noqa: E402

PORT = 8011
W, H = 1600, 900


def free_port(p: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", p)) != 0


def start_server() -> subprocess.Popen:
    env = dict(os.environ, RA_SIM_LATENCY="0.7,1.7", RA_CHAOS_HANG="1.0", RA_BACKOFF_BASE="0.6",
               RA_CHECKPOINT_DB=str(OUT / "demo.sqlite"), LANGSMITH_TRACING="false",
               RA_RUNS_PER_IP_PER_HOUR="1000", PYTHONUTF8="1")
    assert free_port(PORT), f"port {PORT} busy"
    proc = subprocess.Popen(["uv", "run", "uvicorn", "resilient_agents.api:app", "--port", str(PORT)],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        time.sleep(0.5)
        if not free_port(PORT):
            return proc
    raise RuntimeError("server did not start")


# ----------------------------------------------------------------------------- cards

def cards() -> dict[str, str]:
    shot = base64.b64encode((ROOT / "docs" / "ui-cascading-failure.jpg").read_bytes()).decode()
    return {
        "title": f"""
          <div class="kicker">LangGraph · Groq · FastAPI · chaos engineering</div>
          <h1>Resilient Agents</h1>
          <p class="lead">A planner, parallel workers and a judge, plus a chaos lab that breaks every part of it on purpose and shows the system recovering.</p>
          <div class="by"><b>Preksha Dewoolkar</b> · {REPO}</div>""",
        "arch": """
          <div class="kicker">Architecture</div>
          <h2>The LLM scores. Code decides.</h2>
          <div class="arch">
            <div class="abox">Planner<small>splits the question into independent subtasks</small></div><div class="arr"></div>
            <div><div class="abox w">Worker t1 · search + cite</div><div class="abox w">Worker t2 · search + cite</div><div class="abox w">Worker t3 · search + cite</div></div><div class="arr"></div>
            <div class="abox j">Judge<small>scores each output against its source excerpts</small></div><div class="arr"></div>
            <div class="abox c">Synthesizer<small>answers from accepted findings only</small></div>
          </div>
          <div class="pol"><span>policy.decide() →</span><span class="a">accept</span><span class="r">retry with feedback</span><span class="p">re-plan</span><span class="d">degrade + disclose</span><span class="f">fail honestly</span></div>
          <p class="note">Every LLM call goes through a router: fallback chain · circuit breakers · backoff · JSON self-repair · rate limits · token budget. Every step is checkpointed to SQLite.</p>""",
        "live": f"""
          <div class="tag">Live Groq + Tavily · cascading failure</div>
          <img class="shot" src="data:image/jpeg;base64,{shot}" />""",
        "evals": """
          <div class="kicker">Evals · 12 chaos scenarios × 2 questions</div>
          <h2>Runs that reached the expected outcome</h2>
          <div class="bars">
            <div class="bar good"><span>Resilient</span><div class="track"><div class="fill" style="--w:100%"></div></div><span class="num">24 / 24</span></div>
            <div class="bar bad"><span>Naive baseline</span><div class="track"><div class="fill" style="--w:33.3%"></div></div><span class="num">8 / 24</span></div>
          </div>
          <p class="note">Naive = the same graph with no retries, no fallback, no judge-driven retry, no re-plan, no resume.<br>It fails outright on rate-limit storms, provider outages and cascades, and loses its work on a crash. CI runs this matrix on every push.</p>""",
        "lessons": """
          <div class="kicker">What live models taught me</div>
          <div class="lessons">
            <div class="les"><div class="i">⏳</div><div><b>Groq's free tier is 100 requests per day per model, not per minute</b><span>A daily-quota 429 is now its own failure type: the model is blocked process-wide until the reset time, with no pointless retries.</span></div></div>
            <div class="les"><div class="i">✂️</div><div><b>A fallback model returned answers cut off mid-sentence</b><span>Valid JSON, broken prose. A semantic validator sends them back through self-repair before the judge ever sees them.</span></div></div>
            <div class="les"><div class="i">⚖️</div><div><b>The first judge was a pedant</b><span>It docked good answers for missing page numbers. The rubric now scores substance and checks claims against the source excerpts.</span></div></div>
          </div>""",
        "outro": f"""
          <div class="kicker">Open source · 56 tests · CI chaos gate</div>
          <h1 style="font-size:50px;white-space:nowrap">{REPO}</h1>
          <p class="lead">LangGraph · Send fan-out · SQLite checkpoints · interrupt() human gate · Groq · Tavily · FastAPI SSE</p>
          <div class="by"><b>Preksha Dewoolkar</b> · MS in AI, Northeastern University</div>""",
    }


# ----------------------------------------------------------------------------- driving

class Director:
    def __init__(self, page, t0):
        self.page, self.t0 = page, t0
        self.marks: list[dict] = []

    def now(self) -> float:
        return time.monotonic() - self.t0

    def js(self, code: str, *args):
        return self.page.evaluate(code, *args)

    def move_click(self, selector: str, steps: int = 28, pause: float = 0.25):
        el = self.page.locator(selector).first
        box = el.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        self.page.mouse.move(x, y, steps=steps)
        time.sleep(pause)
        self.js("([x,y]) => window.__ov.ripple(x,y)", [x, y])
        el.click()
        time.sleep(0.2)

    def wait_status(self, want: tuple[str, ...], timeout: float = 45) -> str:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            st = self.page.locator("#run-status").text_content().strip().lower().replace(" ", "_")
            if st in want:
                return st
            time.sleep(0.25)
        self.page.screenshot(path=str(OUT / "timeout.png"))
        info = self.js("({hint: document.querySelector('#run-hint').textContent, status: document.querySelector('#run-status').textContent, prov: document.querySelector('#provider .on')?.dataset.v, n: document.querySelectorAll('#timeline li').length})")
        raise TimeoutError(f"status never reached {want}: {info}")

    def scroll(self, y: int, dur: float = 1.2):
        self.js(f"window.scrollTo({{top:{y},behavior:'smooth'}})")
        time.sleep(dur)

    def card(self, html: str, seconds: float):
        self.js("window.__ov.cursor(false)")
        self.js("h => window.__ov.card(h)", html)
        time.sleep(seconds)
        self.js("window.__ov.hideCard()")
        time.sleep(0.7)
        self.js("window.__ov.cursor(true)")

    def run_scenario(self, seg: dict, budget: float):
        start = time.monotonic()
        self.js("window.scrollTo({top:0})")
        t, s = seg["caption"]
        self.js("([t,s]) => window.__ov.caption(t,s)", [t, s])
        # scroll only the scenario list (never the page) so the pipeline stays on screen
        self.js("""id => { const c = document.querySelector('#scenarios'); const el = c.querySelector(`.scn[data-id=${id}]`);
                   const cr = c.getBoundingClientRect(), er = el.getBoundingClientRect();
                   c.scrollTo({top: c.scrollTop + (er.top - cr.top) - c.clientHeight / 2 + er.height / 2, behavior: 'smooth'}); }""",
                seg["scenario"])
        time.sleep(0.8)
        self.move_click(f".scn[data-id={seg['scenario']}]")
        self.js("q => { const t = document.querySelector('#question'); t.value = q; }", seg["question"])
        self.js("window.scrollTo({top:0})")
        time.sleep(0.4)
        self.move_click("#run")
        self.js("window.scrollTo({top:0})")
        self.page.mouse.move(W * 0.62, H * 0.36, steps=30)  # park the cursor over the pipeline
        if seg["scenario"] == "crash_and_resume":
            self.wait_status(("crashed",))
            time.sleep(3.2)
            self.move_click("#banner button")
            self.page.mouse.move(W * 0.62, H * 0.36, steps=30)
        self.wait_status(("success", "degraded", "failed"))
        time.sleep(1.2)
        if seg.get("show_incidents"):
            self.js("document.querySelector('#incidents').closest('.panel').scrollIntoView({behavior:'smooth', block:'center'})")
            time.sleep(1.4)
        remaining = budget - (time.monotonic() - start)
        if remaining > 0:
            time.sleep(remaining)
        self.js("window.__ov.hideCaption()")
        time.sleep(0.5)


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    raw = OUT / "raw"
    server = start_server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport={"width": W, "height": H}, device_scale_factor=1,
                                      record_video_dir=str(raw), record_video_size={"width": W, "height": H})
            page = ctx.new_page()
            t_ctx = time.monotonic()
            page.goto(f"http://127.0.0.1:{PORT}/", wait_until="networkidle")
            page.add_script_tag(path=str(HERE / "overlay.js"))
            page.evaluate("document.fonts.ready")
            # switch the UI to the simulated provider once, before the first frame we keep
            page.click("#provider [data-v=simulated]")
            page.evaluate("window.__ov.cursor(true)")
            page.mouse.move(W * 0.5, H * 0.5)
            C = cards()
            # Start with the title card already covering the page, and trim everything before it.
            page.evaluate("window.__ov.cursor(false)")
            page.evaluate("h => window.__ov.card(h)", C["title"])
            time.sleep(0.8)
            lead_in = time.monotonic() - t_ctx
            d = Director(page, time.monotonic())
            for i, seg in enumerate(SEGMENTS):
                budget = min_seconds(seg)
                d.marks.append({"id": seg["id"], "label": seg["label"], "start": round(d.now(), 2)})
                print(f"[{d.now():6.1f}s] {seg['id']} (min {budget:.1f}s)", flush=True)
                if seg["kind"] == "card":
                    if i == 0:  # title card is already showing
                        time.sleep(budget)
                        page.evaluate("window.__ov.hideCard()")
                        time.sleep(0.7)
                        page.evaluate("window.__ov.cursor(true)")
                    else:
                        d.card(C[seg["card"]], budget)
                else:
                    d.run_scenario(seg, budget)
            d.marks.append({"id": "end", "label": "End", "start": round(d.now(), 2)})
            time.sleep(0.5)
            ctx.close()
            browser.close()
    finally:
        # On Windows, terminating `uv` leaves the uvicorn child alive: kill the whole tree.
        subprocess.run(["taskkill", "/PID", str(server.pid), "/T", "/F"], capture_output=True)

    webm = next(raw.glob("*.webm"))
    import imageio_ffmpeg

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    mp4 = OUT / "resilient-agents-demo.mp4"
    subprocess.run([ff, "-y", "-ss", f"{lead_in:.2f}", "-i", str(webm),
                    "-vf", "scale=1920:1080:flags=lanczos,fps=30,format=yuv420p",
                    "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-movflags", "+faststart", "-an", str(mp4)],
                   check=True, capture_output=True)
    (OUT / "marks.json").write_text(json.dumps(d.marks, indent=2))
    print("wrote", mp4, f"{d.marks[-1]['start']:.1f}s")


if __name__ == "__main__":
    main()
