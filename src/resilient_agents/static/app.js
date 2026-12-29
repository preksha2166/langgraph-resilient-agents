// Resilient Agents UI: plain JS, no build step. It subscribes to the run's SSE stream
// and turns each event into DOM updates.

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const short = (m) => (m || "").replace("openai/", "").replace("qwen/", "");

const SAMPLES = [
  "Is nuclear power cheaper than utility-scale solar in 2026, once storage is included?",
  "What are the main causes of the 2026 memory chip shortage and when will prices normalise?",
  "How do LangGraph, CrewAI and AutoGen differ for building production multi-agent systems?",
  "Should a US startup choose Postgres + pgvector or a dedicated vector database in 2026?",
];
const FAULT_KINDS = ["timeout", "rate_limit", "server_error", "malformed", "poison", "crash", "outage", "tool_outage", "hard_crash"];

const UI = { provider: "groq", scenario: "happy_path", custom: false, scenarios: [], health: null };
let S = null; // current run state
let es = null;

// ------------------------------------------------------------------ boot
async function boot() {
  $("#samples").innerHTML = SAMPLES.map((q, i) => `<span class="chip" data-i="${i}">${esc(q.slice(0, 34))}…</span>`).join("");
  $("#samples").onclick = (e) => { const i = e.target.dataset.i; if (i != null) $("#question").value = SAMPLES[i]; };
  $("#workers").oninput = (e) => ($("#workers-v").textContent = e.target.value);
  $("#provider").onclick = (e) => {
    const v = e.target.dataset.v; if (!v) return;
    UI.provider = v;
    [...$("#provider").children].forEach((b) => b.classList.toggle("on", b.dataset.v === v));
  };
  $("#toggle-custom").onclick = () => {
    UI.custom = !UI.custom;
    $("#custom").classList.toggle("hidden", !UI.custom);
    $("#toggle-custom").textContent = UI.custom ? "use preset scenarios" : "custom faults";
    $("#scenarios").style.opacity = UI.custom ? 0.35 : 1;
    if (UI.custom && !$("#fault-rows").children.length) addFault("worker:1", "timeout", 1);
  };
  $("#add-fault").onclick = () => addFault("worker:*", "rate_limit", 1);
  $("#run").onclick = startRun;
  $("#show-graph").onclick = showGraph;

  const [health, scenarios] = await Promise.all([fetch("/api/health").then((r) => r.json()), fetch("/api/scenarios").then((r) => r.json())]);
  UI.health = health; UI.scenarios = scenarios;
  if (!health.groq) { UI.provider = "simulated"; $("#provider").children[0].disabled = true; $("#provider").children[0].title = "No GROQ_API_KEY on the server"; }
  const workerModels = (health.chains?.worker) || [];
  const quotaOut = workerModels.length && workerModels.every((m) => (health.quota_blocked || {})[m]);
  if (health.groq && (quotaOut || health.live_runs_today >= health.live_runs_per_day)) {
    UI.provider = "simulated";
    $("#run-hint").textContent = "Live Groq quota for today is used up (free tier: 100 requests/day per model). Simulated mode runs every failure path for free.";
  }
  [...$("#provider").children].forEach((b) => b.classList.toggle("on", b.dataset.v === UI.provider));
  renderHealth();
  renderScenarios();
  renderModels({});
}

function renderHealth() {
  const h = UI.health, t = h.tracing || {};
  $("#health-pills").innerHTML = [
    `<span class="pill ${h.groq ? "ok" : "off"}">Groq <b>${h.groq ? "live" : "no key"}</b></span>`,
    `<span class="pill ${h.tavily ? "ok" : "off"}">Tavily <b>${h.tavily ? "live" : "simulated"}</b></span>`,
    `<span class="pill ${t.enabled ? "ok" : "off"}" title="${esc(t.reason)}">LangSmith <b>${t.enabled ? "tracing" : "off"}</b></span>`,
  ].join("");
}

function renderScenarios() {
  $("#scenarios").innerHTML = UI.scenarios.map((s) => `
    <button class="scn ${s.id === UI.scenario ? "on" : ""}" data-id="${s.id}" title="${esc(s.story)}">
      <div class="t"><span>${esc(s.title)}</span><span class="e ${s.expect}">${s.expect}</span></div>
      <div class="d">${esc(s.story)}</div>
    </button>`).join("");
  $("#scenarios").onclick = (e) => {
    const b = e.target.closest(".scn"); if (!b) return;
    UI.scenario = b.dataset.id; renderScenarios();
  };
}

function addFault(target, kind, times) {
  const row = document.createElement("div");
  row.className = "fault-row";
  row.innerHTML = `<input type="text" value="${esc(target)}" aria-label="target" />
    <select aria-label="kind">${FAULT_KINDS.map((k) => `<option ${k === kind ? "selected" : ""}>${k}</option>`).join("")}</select>
    <input type="number" value="${times}" min="-1" aria-label="times" />
    <button class="x" title="remove">×</button>`;
  row.querySelector(".x").onclick = () => row.remove();
  $("#fault-rows").appendChild(row);
}

function customFaults() {
  return [...$("#fault-rows").children].map((r) => ({
    target: r.children[0].value.trim(), kind: r.children[1].value, times: parseInt(r.children[2].value || "1", 10),
  })).filter((f) => f.target);
}

// ------------------------------------------------------------------ run
async function startRun() {
  const body = {
    question: $("#question").value.trim(),
    provider: UI.provider,
    workers: parseInt($("#workers").value, 10),
    require_approval: $("#approval").checked,
  };
  if (UI.custom) body.faults = customFaults(); else body.scenario = UI.scenario;
  $("#run").disabled = true;
  $("#run-hint").textContent = "";
  try {
    const r = await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail?.[0]?.msg || j.detail || r.statusText);
    resetRun(j.run_id);
    subscribe(j.run_id);
  } catch (err) {
    $("#run-hint").textContent = "⚠ " + err.message;
    $("#run").disabled = false;
  }
}

function resetRun(id) {
  S = { id, t0: Date.now() / 1000, tasks: {}, order: [], models: {}, n: 0, decision: null, scores: {} };
  $("#timeline").innerHTML = "";
  $("#banner").innerHTML = "";
  $("#tiles").innerHTML = `<p class="muted">Running…</p>`;
  $("#report").innerHTML = `<p class="muted">Waiting for the synthesizer…</p>`;
  $("#report-meta").textContent = "";
  $("#incidents").innerHTML = `<tbody><tr><td class="muted">Collecting…</td></tr></tbody>`;
  $("#n-workers").innerHTML = `<div class="node ghostnode"><div class="node-title">Workers</div><div class="node-body muted">waiting for plan…</div></div>`;
  for (const n of ["planner", "judge", "synth"]) {
    const el = $("#n-" + n); el.className = "node";
    el.querySelector(".node-body").innerHTML = `<span class="muted">waiting</span>`;
  }
  renderModels({});
  setStatus("running");
}

function subscribe(id) {
  if (es) es.close();
  es = new EventSource(`/api/runs/${id}/stream`);
  es.onmessage = (m) => { try { onEvent(JSON.parse(m.data)); } catch (e) { console.error(e, m.data); } };
  es.onerror = () => { /* the browser reconnects; the backlog replay is de-duplicated by seq */ };
}

function setStatus(st) {
  const el = $("#run-status");
  el.className = "run-status " + st;
  el.textContent = st.replace("_", " ");
}

// ------------------------------------------------------------------ events
function taskOf(e) {
  if (e.task_id) return S.tasks[e.task_id];
  if (e.task_index != null) return S.tasks["t" + e.task_index];
  return null;
}

function onEvent(e) {
  if (!S || (e.seq != null && e.seq < S.n)) return; // de-dup on reconnect
  S.n = (e.seq ?? S.n) + 1;
  const h = HANDLERS[e.type];
  if (h) h(e);
  const line = fmt(e);
  if (line) log(e, line[0], line[1], line[2]);
}

const HANDLERS = {
  node_start(e) {
    if (e.node === "planner") nodeState("planner", "active", e.mode === "replan" ? `re-planning around ${e.failed.join(", ")}…` : `planning ${e.n} subtasks…`);
    if (e.node === "worker") { const t = S.tasks[e.task_id]; if (t) { t.status = e.try_n > 1 ? "retrying" : "running"; t.try = e.try_n; t.dots.push("s0"); renderWorkers(); } }
    if (e.node === "judge") nodeState("judge", "active", `judging ${e.judging.length} output(s)…`);
    if (e.node === "synthesizer") nodeState("synth", "active", "writing answer…");
  },
  plan(e) {
    for (const t of e.tasks) {
      S.tasks[t.id] = { id: t.id, title: t.title, status: "queued", model: null, try: 0, dots: [], fallbacks: [], zap: false, score: null, replaces: t.replaces };
      S.order.push(t.id);
      if (t.replaces && S.tasks[t.replaces]) S.tasks[t.replaces].abandoned = true;
    }
    nodeState("planner", "done", `<div>${esc(e.strategy)}</div>` + (e.replan ? `<div class="decision"><b class="replan">re-plan</b> created ${e.tasks.map((t) => t.id).join(", ")}</div>` : ""));
    renderWorkers();
  },
  chaos(e) { const t = taskOf(e); if (t) { t.zap = true; renderWorkers(); } },
  llm_error(e) { const t = taskOf(e); if (t) { popDot(t); t.dots.push(e.injected ? "c" : "e"); renderWorkers(); } model(e.model, "flaky"); },
  retry(e) { const t = taskOf(e); if (t) { t.status = "retrying"; t.dots.push("r0"); renderWorkers(); } },
  fallback(e) { const t = taskOf(e); if (t) { if (!t.fallbacks.includes(e.to_model)) t.fallbacks.push(e.to_model); t.dots.push("r0"); renderWorkers(); } },
  circuit_open(e) { model(e.model, e.reason === "quota" ? "quota" : "open"); },
  circuit_skip(e) { model(e.model, e.reason === "quota" ? "quota" : "open"); },
  llm_ok(e) { const t = taskOf(e); if (t) { popDot(t); t.dots.push("s"); t.model = e.model; renderWorkers(); } model(e.model, "closed"); },
  tool_error(e) { const t = taskOf(e); if (t) { t.dots.push(e.injected ? "c" : "e"); renderWorkers(); } },
  worker_done(e) {
    const t = S.tasks[e.task_id]; if (!t) return;
    t.status = e.status; t.model = e.model || t.model; t.latency = e.latency_ms; t.failure = e.failure_kind; t.grounded = e.grounded;
    t.dots = t.dots.filter((d) => d !== "s0" && d !== "r0");
    renderWorkers();
  },
  scores(e) {
    for (const s of e.scores) { const t = S.tasks[s.task_id]; if (t) { t.score = s.score; t.onTopic = s.on_topic; t.judge = s.judge; } }
    renderWorkers();
  },
  decision(e) {
    S.decision = e;
    for (const id of e.dropped || []) if (S.tasks[id]) S.tasks[id].dropped = true;
    const scores = Object.values(S.tasks).filter((t) => t.score != null && !t.abandoned)
      .map((t) => `<span class="badge score ${t.score < 6 || t.onTopic === false ? "low" : ""}">${t.id} ${t.score}/10</span>`).join(" ");
    const judgeMode = Object.values(S.tasks).some((t) => t.judge === "heuristic") ? ` <span class="badge fb">rule-based judge</span>` : "";
    nodeState("judge", e.action === "accept" ? "done" : e.action === "fail" ? "failed" : "degraded",
      `<div class="meta">${scores}${judgeMode}</div><div class="decision"><b class="${e.action}">${e.action}</b> · ${esc(e.reason)}</div>`);
    renderWorkers();
  },
  degraded(e) {
    if (e.node === "planner") nodeState("planner", "degraded", esc(e.reason));
    if (e.node === "synthesizer") nodeState("synth", "degraded", esc(e.reason));
  },
  interrupt(e) {
    setStatus("awaiting_approval");
    const p = (e.payload && e.payload[0]) || {};
    $("#banner").innerHTML = `<div class="banner approve"><div>⏸ <b>Human approval needed.</b> ${esc(p.reason || "")}</div>
      <div class="actions"><button class="okbtn" onclick="approve(true)">Ship partial answer</button><button class="danger" onclick="approve(false)">Reject</button></div></div>`;
  },
  final(e) { nodeState("synth", e.status === "success" ? "done" : e.status === "failed" ? "failed" : "degraded", `answer ready · <b>${e.status}</b>`); },
  crash(e) {
    nodeState("judge", "failed", `<b style="color:var(--bad)">process crashed</b>`);
    $("#banner").innerHTML = `<div class="banner crash"><div>💥 <b>The process crashed:</b> <code>${esc(e.error)}</code><br>
      <span class="muted">Worker results were checkpointed to SQLite before the crash. Resuming re-runs only the step that crashed.</span></div>
      <div class="actions"><button class="danger" onclick="resumeRun()">Resume from checkpoint</button></div></div>`;
  },
  resume() { $("#banner").innerHTML = ""; setStatus("running"); },
  async run_end(e) {
    setStatus(e.status);
    $("#run").disabled = false;
    if (e.status === "crashed") { $("#tiles").innerHTML = `<p class="muted">Crashed. Resume from the checkpoint to finish the run.</p>`; return; }
    if (e.status === "awaiting_approval") { $("#tiles").innerHTML = `<p class="muted">Paused for human approval.</p>`; return; }
    const r = await fetch(`/api/runs/${S.id}`).then((x) => x.json());
    renderFinal(r, e.duration_s);
  },
};

function popDot(t) { const i = t.dots.lastIndexOf("s0"); if (i >= 0) t.dots.splice(i, 1); const j = t.dots.lastIndexOf("r0"); if (j >= 0) t.dots.splice(j, 1); }

function nodeState(n, cls, html) {
  const el = $("#n-" + n);
  el.className = "node " + cls;
  el.querySelector(".node-body").innerHTML = html;
}

function model(m, st) {
  if (!m) return;
  const cur = S.models[m];
  if (st === "flaky" && (cur === "open" || cur === "quota")) return;
  if (cur === "quota" && st !== "closed") return;
  if (st === "closed" && cur === "open") st = "closed"; // half-open probe succeeded
  S.models[m] = st;
  renderModels(S.models);
}

function renderModels(state) {
  const all = new Set(Object.values(UI.health?.chains || {}).flat());
  const label = { closed: "healthy", open: "circuit open", flaky: "errors", idle: "idle", quota: "daily quota used" };
  const blocked = UI.health?.quota_blocked || {};
  $("#models").innerHTML = [...all].map((m) => {
    const st = state[m] || (blocked[m] ? "quota" : "idle");
    return `<div class="model"><span>${esc(m)}</span><span class="st ${st}">${label[st]}</span></div>`;
  }).join("");
}

function renderWorkers() {
  const ids = S.order;
  if (!ids.length) return;
  $("#n-workers").innerHTML = ids.map((id) => {
    const t = S.tasks[id];
    const st = t.abandoned ? "abandoned" : t.status;
    const dots = t.dots.map((d) => `<span class="dot ${d[0]}"></span>`).join("");
    const fb = t.fallbacks.length ? `<span class="badge fb">⇢ ${t.fallbacks.map(short).join(" ⇢ ")}</span>` : "";
    const score = t.score != null ? `<span class="badge score ${t.score < 6 || t.onTopic === false ? "low" : ""}">${t.score}/10${t.onTopic === false ? " off-topic" : ""}</span>` : "";
    const extra = [
      t.model ? `<span class="badge">${esc(short(t.model))}</span>` : "",
      t.try > 1 ? `<span>try ${t.try}</span>` : "",
      fb, score,
      t.grounded === false && t.status !== "failed" ? `<span class="badge fb">ungrounded</span>` : "",
      t.failure ? `<span style="color:var(--bad)">${esc(t.failure)}</span>` : "",
      t.replaces ? `<span>replaces ${t.replaces}</span>` : "",
      t.abandoned ? `<span>re-planned</span>` : t.dropped ? `<span style="color:var(--warn)">dropped</span>` : "",
      t.latency ? `<span>${(t.latency / 1000).toFixed(1)}s</span>` : "",
    ].join("");
    return `<div class="wcard ${st} ${t.zap ? "zap" : ""}">
      <div class="top"><div class="name"><span class="tid">${id}</span>${esc(t.title)}</div><span class="chip-s ${st}">${st}</span></div>
      <div class="meta"><span class="dots">${dots}</span>${extra}</div></div>`;
  }).join("");
}

// ------------------------------------------------------------------ log formatting
const ICON = { chaos: "⚡", error: "✗", warn: "↻", ok: "✓", info: "·", major: "▶" };
function fmt(e) {
  const tid = e.task_id ? `[${e.task_id}] ` : e.task_index != null ? `[t${e.task_index}] ` : "";
  switch (e.type) {
    case "run_start": return ["major", "▶", `run started · ${e.provider} · ${e.workers} workers · ${e.faults.length} fault(s) armed`];
    case "node_start":
      if (e.node === "worker") return ["info", "▶", `${tid}worker start${e.try_n > 1 ? ` (try ${e.try_n}, with judge feedback)` : ""}`];
      return ["major", "▶", `${e.node}${e.mode === "replan" ? " (REPLAN)" : ""}`];
    case "plan": return ["ok", "✓", `plan: ${e.tasks.map((t) => t.id + " " + t.title).join(" | ")}`];
    case "chaos": return ["chaos", "⚡", `chaos: ${e.kind} → ${e.target}${e.model ? " (" + short(e.model) + ")" : ""}`];
    case "tool_ok": return ["info", "·", `${tid}search: ${e.results} results${e.cached ? " (cache)" : ""}`];
    case "tool_error": return ["error", "✗", `${tid}search failed: ${e.message}`];
    case "llm_error": return ["error", "✗", `${tid}${e.role}@${short(e.model)} attempt ${e.attempt}: ${e.kind}`];
    case "retry": return ["warn", "↻", `${tid}retry in ${e.delay_s}s (${e.reason})`];
    case "repair": return ["warn", "🔧", `${tid}self-repair: parse error fed back to the model`];
    case "fallback": return ["warn", "⇢", `${tid}${e.role} falls back to ${short(e.to_model)}`];
    case "circuit_open": return e.reason === "quota"
      ? ["error", "⛔", `${short(e.model)} daily quota exhausted · blocked for ${Math.round(e.cooldown_s / 60)} min (all runs)`]
      : ["error", "⛔", `circuit OPEN for ${short(e.model)} (${e.cooldown_s}s cooldown)`];
    case "circuit_skip": return ["info", "⤼", `${tid}skipped ${short(e.model)} (${e.reason === "quota" ? "daily quota used" : "circuit open"}, no wait)`];
    case "throttle": return ["info", "⏳", `${tid}rate limiter: waiting ${e.wait_s}s for ${short(e.model)}`];
    case "llm_ok": return ["ok", "✓", `${tid}${e.role}@${short(e.model)} ok · ${e.latency_ms}ms · ${e.tokens} tok`];
    case "degraded": return ["warn", "◐", `${tid}degraded: ${e.reason}`];
    case "worker_done": return [e.status === "ok" ? "ok" : e.status === "failed" ? "error" : "warn", "■", `${tid}worker ${e.status}${e.failure_kind ? " (" + e.failure_kind + ")" : ""}`];
    case "scores": return ["info", "⚖", e.scores.map((s) => `${s.task_id}=${s.score}${s.on_topic ? "" : "(off-topic)"}`).join("  ") + (e.scores[0]?.judge === "heuristic" ? "  [rule-based]" : "")];
    case "decision": return ["major", "➜", `decision: ${e.action.toUpperCase()} · ${e.reason}`];
    case "crash": return ["error", "💥", `CRASH: ${e.error}`];
    case "resume": return ["major", "⟲", "resuming from SQLite checkpoint"];
    case "interrupt": return ["warn", "⏸", "waiting for human approval"];
    case "human_decision": return ["major", "👤", `human ${e.approved ? "approved" : "rejected"}`];
    case "run_end": return ["major", "■", `run ${e.status}${e.duration_s != null ? " in " + e.duration_s + "s" : ""}`];
  }
  return null;
}

function log(e, kind, icon, text) {
  const li = document.createElement("li");
  li.className = "k-" + kind;
  const dt = e.ts ? (e.ts - S.t0).toFixed(1) : "";
  li.innerHTML = `<span class="ts">+${dt}s</span><span>${icon}</span><span>${esc(text)}</span>`;
  const tl = $("#timeline");
  const stick = tl.scrollHeight - tl.scrollTop - tl.clientHeight < 40;
  tl.appendChild(li);
  if (stick) tl.scrollTop = tl.scrollHeight;
  $("#ev-count").textContent = `${tl.children.length} events`;
}

// ------------------------------------------------------------------ final
function renderFinal(r, duration) {
  const s = r.summary || {};
  const tile = (v, k, cls = "") => `<div class="tile ${cls}"><div class="v">${v}</div><div class="k">${k}</div></div>`;
  const stCls = { success: "good", degraded: "warn", failed: "bad", rejected: "bad" }[s.status] || "";
  $("#tiles").innerHTML = [
    tile(s.status || r.status, "outcome", stCls),
    tile((duration ?? 0).toFixed(1) + "s", "wall time"),
    tile(s.faults_injected ?? 0, "faults injected", "chaos"),
    tile(`${s.faults_recovered ?? 0}/${s.faults_total ?? 0}`, "faults recovered", s.faults_total && s.faults_recovered === s.faults_total ? "good" : "warn"),
    tile(s.worker_retries ?? 0, "worker retries"),
    tile(s.fallbacks_used ?? 0, "model fallbacks"),
    tile(s.replans ?? 0, "re-plans"),
    s.crashes_survived ? tile(s.crashes_survived, "crashes survived", "good") : "",
    tile(s.llm_calls ?? 0, "LLM calls"),
    tile(((s.tokens_in + s.tokens_out) / 1000).toFixed(1) + "k", "tokens"),
    tile("$" + (s.est_cost_usd ?? 0).toFixed(4), "est. cost (paid tier)"),
  ].join("");

  const md = r.report || "_no report_";
  const html = window.marked ? marked.parse(md) : `<pre>${esc(md)}</pre>`;
  $("#report").innerHTML = window.DOMPurify ? DOMPurify.sanitize(html) : html;
  $("#report").querySelectorAll("a").forEach((a) => { a.target = "_blank"; a.rel = "noopener noreferrer"; });
  $("#report-meta").textContent = `${s.status} · judge: ${(s.judge_modes || []).join(", ") || "llm"}${s.dropped?.length ? " · dropped " + s.dropped.join(", ") : ""}`;

  const inc = r.incidents || [];
  if (!inc.length) { $("#incidents").innerHTML = `<tbody><tr><td class="muted">No incidents. Clean run.</td></tr></tbody>`; return; }
  $("#incidents").innerHTML = `<thead><tr><th>agent</th><th>task</th><th>model</th><th>failure</th><th>source</th><th>handled by</th><th>recovered</th><th>detail</th></tr></thead><tbody>` +
    inc.map((i) => `<tr>
      <td>${esc(i.role)}</td><td class="mono">${esc(i.task_id || "-")}</td><td class="mono">${esc(short(i.model) || "-")}</td>
      <td class="mono">${esc(i.kind)}</td><td>${i.injected ? '<span style="color:var(--chaos)">⚡ chaos</span>' : (i.kind === "circuit_open" || i.kind === "quota_exhausted") ? '<span class="muted">breaker skip</span>' : "real"}</td>
      <td>${esc(i.handled_by)}${!i.recovered && i.recovered_final ? ' <span class="muted">→ fixed by graph (retry / re-plan)</span>' : ""}</td><td class="${(i.recovered_final ?? i.recovered) ? "y" : "n"}">${(i.recovered_final ?? i.recovered) ? "yes" : "no"}</td>
      <td class="muted">${esc((i.message || "").slice(0, 110))}</td></tr>`).join("") + "</tbody>";
}

async function resumeRun() {
  $("#banner").innerHTML = "";
  await fetch(`/api/runs/${S.id}/resume`, { method: "POST" });
  $("#run").disabled = true;
}

async function approve(ok) {
  $("#banner").innerHTML = "";
  await fetch(`/api/runs/${S.id}/approve`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ approve: ok }) });
}

async function showGraph() {
  const d = $("#graph-dialog");
  const { mermaid } = await fetch("/api/graph").then((r) => r.json());
  $("#mermaid").textContent = mermaid;
  d.showModal();
  if (!window.mermaid) {
    await new Promise((res) => { const s = document.createElement("script"); s.src = "https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"; s.onload = res; document.head.appendChild(s); });
    window.mermaid.initialize({ startOnLoad: false, theme: "default" });
  }
  $("#mermaid").removeAttribute("data-processed");
  await window.mermaid.run({ nodes: [$("#mermaid")] });
}

window.approve = approve;
window.resumeRun = resumeRun;
boot();
