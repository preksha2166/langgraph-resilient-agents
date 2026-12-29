"""Builds video/VIDEO_SCRIPT.md from the storyboard and the real segment times in out/marks.json."""

import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from segments import SEGMENTS, WPS  # noqa: E402

SCREEN = {
    "title": "Title card: Resilient Agents",
    "arch": "Architecture diagram: Planner → 3 workers → Judge → Synthesizer, plus the policy actions",
    "happy": "Cursor picks *Happy path*, clicks **Run**. Three worker cards go blue, then green; the event log streams",
    "outage": "*Provider outage*: red errors in the log, then **circuit OPEN**; workers fall back to qwen; Model health shows gpt-oss-20b *circuit open*",
    "hallucination": "*Hallucinating worker*: t1 gets ⚡, the judge scores it **2/10 off-topic**, decision **RETRY**, t1 try 2 passes",
    "dead": "*Dead worker*: t2 crashes twice, decision **REPLAN**, the planner creates **t4 (replaces t2)**, t4 passes",
    "crash": "*Crash + resume*: red **process crashed** banner; the cursor clicks **Resume from checkpoint**; the judge and synthesizer finish",
    "cascade": "*Cascading failure*: four faults at once, the scorecard shows **10/10 faults recovered**, then the view scrolls to the incident log",
    "live": "Screenshot of the same scenario on **live Groq** (degraded, with the gap disclosed)",
    "evals": "Bar chart: Resilient **24/24** vs Naive **8/24**",
    "lessons": "Three cards: daily quota · cut-off answers · pedantic judge",
    "outro": "GitHub URL and your name",
}


def ts(sec: float) -> str:
    return f"{int(sec // 60)}:{int(sec % 60):02d}"


def main():
    marks = json.loads((HERE / "out" / "marks.json").read_text())
    starts = {m["id"]: m["start"] for m in marks}
    order = [m["id"] for m in marks]
    total = marks[-1]["start"]
    words = sum(len(s["narration"].split()) for s in SEGMENTS)

    lines = [
        "# Demo video: narration script",
        "",
        f"Video: `video/out/resilient-agents-demo.mp4` · 1920×1080 · **{ts(total)}** · no audio yet",
        f"Script: {words} words · about {words / WPS / 60:.1f} min at a relaxed pace. Every segment is held on screen "
        "a little longer than its lines take to read, so you never have to rush.",
        "",
        "## How to record the voice-over (Clipchamp, already on Windows 11)",
        "",
        "1. Open **Clipchamp** → *Create a new video* → drag in `resilient-agents-demo.mp4` → drag it onto the timeline.",
        "2. Record your voice with the Windows **Sound Recorder** app (Start → type *Sound Recorder*). Two ways:",
        "   - **One take:** play the video on your phone or a second window, press record, and read each block when its timestamp comes up.",
        "   - **One clip per segment** (cleaner): record each block on its own and redo any you stumble on.",
        "3. In Clipchamp, *Import media* → add the audio file(s) → drag them onto the audio track under the video, each at its "
        "timestamp below. If a clip runs a bit long, nudge the next one later; every segment has some slack at the end.",
        "4. Export at **1080p**. For LinkedIn, also export a version with captions on (*Captions* → Auto-generate).",
        "",
        "Tips: smile while you talk (it really does change your voice) · pause briefly at each full stop · "
        "use a headset mic or AirPods, not the laptop mic · record in a small room with soft furnishings.",
        "",
        "---",
        "",
    ]
    for seg in SEGMENTS:
        i = order.index(seg["id"])
        a, b = starts[seg["id"]], marks[i + 1]["start"]
        n = len(seg["narration"].split())
        lines += [
            f"### {ts(a)} – {ts(b)} · {seg['label']}",
            f"*On screen:* {SCREEN[seg['id']]}",
            "",
            f"> {seg['narration']}",
            "",
            f"<sub>{n} words · ~{n / WPS:.0f}s to read · {b - a:.0f}s available</sub>",
            "",
        ]
    lines += [
        "---",
        "",
        "## Posting it",
        "",
        "**Title:** I broke my own multi-agent system 12 ways. Here's what survived. (LangGraph chaos engineering)",
        "",
        "**Description:**",
        "",
        "> Resilient Agents is a planner / parallel-workers / judge pipeline on LangGraph, with a built-in chaos lab. "
        "I inject provider outages, rate-limit storms, malformed JSON, hallucinating and crashing workers, a dead judge "
        "and a process crash, and the system recovers using circuit breakers, model fallback, JSON self-repair, "
        "judge-driven retries, re-planning and SQLite checkpoint resume.",
        ">",
        "> Evals: 24/24 chaos runs reach the expected outcome vs 8/24 for a naive baseline.",
        ">",
        "> Code: https://github.com/preksha2166/langgraph-resilient-agents",
        ">",
        "> 0:00 Intro · " + " · ".join(f"{ts(starts[s['id']])} {s['label']}" for s in SEGMENTS[1:]),
        "",
        "**Tags:** LangGraph, multi-agent, AI agents, LLM, chaos engineering, reliability, LLM-as-a-judge, FastAPI, Groq",
        "",
    ]
    out = HERE / "VIDEO_SCRIPT.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print("wrote", out)


if __name__ == "__main__":
    main()
