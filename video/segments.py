"""The demo video's storyboard: what is on screen, and what the narrator says.

The recorder holds each segment on screen for at least as long as its narration takes to read
(WPS words per second plus a short pause), so the voice-over always fits."""

WPS = 2.4  # comfortable narration pace (~145 words/min)
PAD = 1.4  # breathing room after each line

REPO = "github.com/preksha2166/langgraph-resilient-agents"

Q = {
    "nuclear": "Is nuclear power cheaper than utility-scale solar in 2026, once storage is included?",
    "frameworks": "How do LangGraph, CrewAI and AutoGen differ for building production multi-agent systems?",
    "chips": "What are the main causes of the 2026 memory chip shortage and when will prices normalise?",
    "pgvector": "Should a US startup choose Postgres + pgvector or a dedicated vector database in 2026?",
}

SEGMENTS = [
    dict(id="title", kind="card", card="title", label="Title",
         narration="I built a multi-agent system, and then I spent a night trying to break it. "
                   "This is Resilient Agents: a planner, parallel workers and a judge on LangGraph, "
                   "plus a chaos lab that injects real failures to show that it survives them."),
    dict(id="arch", kind="card", card="arch", label="Architecture",
         narration="A planner splits the question into independent subtasks. LangGraph's Send API runs one "
                   "worker per subtask in parallel, and each one searches the web and writes cited findings. "
                   "A judge scores every output against its sources. But the judge only scores. Plain code "
                   "decides whether to accept, retry, re-plan, or ship a partial answer, so no prompt can trap "
                   "the graph in a loop."),
    dict(id="happy", kind="run", scenario="happy_path", question=Q["pgvector"], label="Happy path",
         caption=("Happy path", "Planner → 3 parallel workers → judge → synthesizer, streamed live over SSE"),
         narration="Here's a normal run. I'm using the simulated model so every failure can be reproduced; "
                   "it goes through exactly the same code as live Groq. The planner creates three subtasks, "
                   "the workers run at the same time, the judge scores them, and the synthesizer writes the answer."),
    dict(id="outage", kind="run", scenario="provider_outage", question=Q["nuclear"], label="Provider outage",
         caption=("Provider outage", "Worker model down → circuit breaker opens → instant fallback"),
         narration="Now let's take the worker model down completely. Watch the event log. After three failures "
                   "the circuit breaker opens. From then on, calls skip that model instantly instead of waiting "
                   "for timeouts, and fall back to the next model in the chain. The run still succeeds."),
    dict(id="hallucination", kind="run", scenario="hallucinating_worker", question=Q["chips"],
         label="Hallucinating worker",
         caption=("Hallucinating worker", "Valid JSON, wrong answer: only the judge can catch it"),
         narration="A harder failure. Worker one returns a confident, perfectly formatted answer about the "
                   "Great Barrier Reef. Schema validation can't catch that. The judge can: it scores the answer "
                   "two out of ten, off-topic, and the policy sends it back with the judge's feedback. The retry "
                   "comes back on topic."),
    dict(id="dead", kind="run", scenario="dead_worker", question=Q["frameworks"], label="Dead worker",
         caption=("Dead worker", "Crashes on every try → the planner re-plans around it"),
         narration="What if a worker crashes every single time? Retries can't help. Once the retry budget is "
                   "used up, the policy asks the planner to re-plan. It writes a replacement subtask from a "
                   "different angle, and the replacement succeeds."),
    dict(id="crash", kind="run", scenario="crash_and_resume", question=Q["nuclear"], label="Crash + resume",
         caption=("Process crash + resume", "SQLite checkpoint: finished workers are never re-run"),
         narration="Now the worst case: the whole process dies inside the judge, after every worker has "
                   "finished. LangGraph checkpoints each step to SQLite, so I can resume. Only the judge and the "
                   "synthesizer run again, with zero repeated worker calls, and the test suite checks that."),
    dict(id="cascade", kind="run", scenario="cascading_failure", question=Q["frameworks"], label="Cascading failure",
         caption=("Cascading failure", "Outage + dead worker + rate limit + hallucination, all at once"),
         show_incidents=True,
         narration="Finally, everything at once: a provider outage, a dead worker, a rate-limited planner and a "
                   "hallucination. The breakers, fallbacks, judge-driven retries and re-planning work together, "
                   "and the scorecard shows that every injected fault was recovered."),
    dict(id="live", kind="card", card="live", label="Live Groq run",
         narration="And this is the same scenario on live Groq models, with real rate limits on top of the "
                   "injected faults. It shipped a degraded answer and said exactly which part was missing, "
                   "instead of hiding the gap."),
    dict(id="evals", kind="card", card="evals", label="Eval results",
         narration="I measured all of this. Across twelve scenarios, the resilient pipeline reached the expected "
                   "outcome in twenty-four of twenty-four runs. The same graph with the safety nets removed managed "
                   "eight of twenty-four. CI runs this matrix on every push."),
    dict(id="lessons", kind="card", card="lessons", label="Lessons from live models",
         narration="Running it on live models taught me things a design doc never would. Groq's free tier is a "
                   "hundred requests per day per model, not per minute, so daily quota is now its own failure type. "
                   "A fallback model was cutting answers off mid-sentence, so I added a semantic validator. And my "
                   "first judge was a pedant, so the rubric now scores substance."),
    dict(id="outro", kind="card", card="outro", label="Outro",
         narration="The code, the tests and the evals are all on GitHub. Thanks for watching."),
]


def min_seconds(seg: dict) -> float:
    return len(seg["narration"].split()) / WPS + PAD
