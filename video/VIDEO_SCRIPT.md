# Demo video: narration script

Video: `video/out/resilient-agents-demo.mp4` · 1920×1080 · **4:01** · no audio yet
Script: 519 words · about 3.6 min at a relaxed pace. Every segment is held on screen a little longer than its lines take to read, so you never have to rush.

## How to record the voice-over (Clipchamp, already on Windows 11)

1. Open **Clipchamp** → *Create a new video* → drag in `resilient-agents-demo.mp4` → drag it onto the timeline.
2. Record your voice with the Windows **Sound Recorder** app (Start → type *Sound Recorder*). Two ways:
   - **One take:** play the video on your phone or a second window, press record, and read each block when its timestamp comes up.
   - **One clip per segment** (cleaner): record each block on its own and redo any you stumble on.
3. In Clipchamp, *Import media* → add the audio file(s) → drag them onto the audio track under the video, each at its timestamp below. If a clip runs a bit long, nudge the next one later; every segment has some slack at the end.
4. Export at **1080p**. For LinkedIn, also export a version with captions on (*Captions* → Auto-generate).

Tips: smile while you talk (it really does change your voice) · pause briefly at each full stop · use a headset mic or AirPods, not the laptop mic · record in a small room with soft furnishings.

---

### 0:00 – 0:19 · Title
*On screen:* Title card: Resilient Agents

> I built a multi-agent system, and then I spent a night trying to break it. This is Resilient Agents: a planner, parallel workers and a judge on LangGraph, plus a chaos lab that injects real failures to show that it survives them.

<sub>42 words · ~18s to read · 20s available</sub>

### 0:19 – 0:48 · Architecture
*On screen:* Architecture diagram: Planner → 3 workers → Judge → Synthesizer, plus the policy actions

> A planner splits the question into independent subtasks. LangGraph's Send API runs one worker per subtask in parallel, and each one searches the web and writes cited findings. A judge scores every output against its sources. But the judge only scores. Plain code decides whether to accept, retry, re-plan, or ship a partial answer, so no prompt can trap the graph in a loop.

<sub>64 words · ~27s to read · 29s available</sub>

### 0:48 – 1:09 · Happy path
*On screen:* Cursor picks *Happy path*, clicks **Run**. Three worker cards go blue, then green; the event log streams

> Here's a normal run. I'm using the simulated model so every failure can be reproduced; it goes through exactly the same code as live Groq. The planner creates three subtasks, the workers run at the same time, the judge scores them, and the synthesizer writes the answer.

<sub>47 words · ~20s to read · 21s available</sub>

### 1:09 – 1:30 · Provider outage
*On screen:* *Provider outage*: red errors in the log, then **circuit OPEN**; workers fall back to qwen; Model health shows gpt-oss-20b *circuit open*

> Now let's take the worker model down completely. Watch the event log. After three failures the circuit breaker opens. From then on, calls skip that model instantly instead of waiting for timeouts, and fall back to the next model in the chain. The run still succeeds.

<sub>46 words · ~19s to read · 21s available</sub>

### 1:30 – 1:53 · Hallucinating worker
*On screen:* *Hallucinating worker*: t1 gets ⚡, the judge scores it **2/10 off-topic**, decision **RETRY**, t1 try 2 passes

> A harder failure. Worker one returns a confident, perfectly formatted answer about the Great Barrier Reef. Schema validation can't catch that. The judge can: it scores the answer two out of ten, off-topic, and the policy sends it back with the judge's feedback. The retry comes back on topic.

<sub>49 words · ~20s to read · 22s available</sub>

### 1:53 – 2:10 · Dead worker
*On screen:* *Dead worker*: t2 crashes twice, decision **REPLAN**, the planner creates **t4 (replaces t2)**, t4 passes

> What if a worker crashes every single time? Retries can't help. Once the retry budget is used up, the policy asks the planner to re-plan. It writes a replacement subtask from a different angle, and the replacement succeeds.

<sub>38 words · ~16s to read · 18s available</sub>

### 2:10 – 2:31 · Crash + resume
*On screen:* *Crash + resume*: red **process crashed** banner; the cursor clicks **Resume from checkpoint**; the judge and synthesizer finish

> Now the worst case: the whole process dies inside the judge, after every worker has finished. LangGraph checkpoints each step to SQLite, so I can resume. Only the judge and the synthesizer run again, with zero repeated worker calls, and the test suite checks that.

<sub>45 words · ~19s to read · 21s available</sub>

### 2:31 – 2:49 · Cascading failure
*On screen:* *Cascading failure*: four faults at once, the scorecard shows **10/10 faults recovered**, then the view scrolls to the incident log

> Finally, everything at once: a provider outage, a dead worker, a rate-limited planner and a hallucination. The breakers, fallbacks, judge-driven retries and re-planning work together, and the scorecard shows that every injected fault was recovered.

<sub>35 words · ~15s to read · 18s available</sub>

### 2:49 – 3:07 · Live Groq run
*On screen:* Screenshot of the same scenario on **live Groq** (degraded, with the gap disclosed)

> And this is the same scenario on live Groq models, with real rate limits on top of the injected faults. It shipped a degraded answer and said exactly which part was missing, instead of hiding the gap.

<sub>37 words · ~15s to read · 18s available</sub>

### 3:07 – 3:25 · Eval results
*On screen:* Bar chart: Resilient **24/24** vs Naive **8/24**

> I measured all of this. Across twelve scenarios, the resilient pipeline reached the expected outcome in twenty-four of twenty-four runs. The same graph with the safety nets removed managed eight of twenty-four. CI runs this matrix on every push.

<sub>39 words · ~16s to read · 18s available</sub>

### 3:25 – 3:53 · Lessons from live models
*On screen:* Three cards: daily quota · cut-off answers · pedantic judge

> Running it on live models taught me things a design doc never would. Groq's free tier is a hundred requests per day per model, not per minute, so daily quota is now its own failure type. A fallback model was cutting answers off mid-sentence, so I added a semantic validator. And my first judge was a pedant, so the rubric now scores substance.

<sub>63 words · ~26s to read · 28s available</sub>

### 3:53 – 4:01 · Outro
*On screen:* GitHub URL and your name

> The code, the tests and the evals are all on GitHub. Thanks for watching.

<sub>14 words · ~6s to read · 8s available</sub>

---

## Posting it

**Title:** I broke my own multi-agent system 12 ways. Here's what survived. (LangGraph chaos engineering)

**Description:**

> Resilient Agents is a planner / parallel-workers / judge pipeline on LangGraph, with a built-in chaos lab. I inject provider outages, rate-limit storms, malformed JSON, hallucinating and crashing workers, a dead judge and a process crash, and the system recovers using circuit breakers, model fallback, JSON self-repair, judge-driven retries, re-planning and SQLite checkpoint resume.
>
> Evals: 24/24 chaos runs reach the expected outcome vs 8/24 for a naive baseline.
>
> Code: https://github.com/preksha2166/langgraph-resilient-agents
>
> 0:00 Intro · 0:19 Architecture · 0:48 Happy path · 1:09 Provider outage · 1:30 Hallucinating worker · 1:53 Dead worker · 2:10 Crash + resume · 2:31 Cascading failure · 2:49 Live Groq run · 3:07 Eval results · 3:25 Lessons from live models · 3:53 Outro

**Tags:** LangGraph, multi-agent, AI agents, LLM, chaos engineering, reliability, LLM-as-a-judge, FastAPI, Groq
