// The page: project list, steps and the review gate, lessons tab. State is re-fetched on every event.
import { Viewer } from "./viewer.js";
import { barLayout, batchItems, elapsed, mdLite, modelOptions, money, nameFromFile, nextStep, projectFromHash,
  projectStatus, versioned } from "./sunmath.js";

const STEPS = ["drawing", "model", "bipv", "sun", "costing"];
const TITLES = { drawing: "1. Read + clean drawing", model: "2. 3D model", bipv: "3. BIPV components",
  sun: "4. Sun path + generation", costing: "5. Costing" };
const NAMES = { drawing: "Clean drawing", model: "Build 3D model", bipv: "Import solar panels",
  sun: "Sun path & yearly yield", costing: "Costing" };
// Status is always an icon plus a word, never colour alone.
const svg = (d, extra = "") => `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" ` +
  `stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" ${extra}>${d}</svg>`;
const STATUS = {
  pending: ["Pending", svg('<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>')],
  running: ["Running", '<span class="spin" style="width:10px;height:10px;border-width:2px"></span>'],
  waiting_human: ["Waiting for you", svg('<circle cx="12" cy="12" r="9"/><path d="M9.500 9.500a2.500 2.500 0 1 1 3.500 2.300c-.6.300-1 .8-1 1.500M12 17h.01"/>')],
  at_gate: ["At review", svg('<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>')],
  approved: ["Approved", svg('<path d="m5 12 5 5 9-10"/>')],
  stale: ["Stale", svg('<path d="M5 12h14"/>')],
  failed: ["Failed", svg('<circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 17h.01"/>')],
  cancelled: ["Cancelled", svg('<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6M15 9l-6 6"/>')],
};
const chip = (st) => { const [label, icon] = STATUS[st] || [st.replace("_", " "), ""]; return `<span class="chip ${st}">${icon}${label}</span>`; };
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;",
  '"': "&quot;", "'": "&#39;" })[c]);
const enc = encodeURIComponent;

let viewer = null;
let current = null;       // project name
let state = null;         // project state
let shownStep = null;     // the step whose gate is shown
let source = null;        // EventSource
let act_ = null;          // the shown step's activity (what it did, what it waits on)
let health_ = null;       // the last /api/health: providers, their models, the default
const cancelling = new Set();   // "project|step" whose cancel was pressed while it still runs
const skipped = new Set(JSON.parse(sessionStorage.getItem("pb-skipped") || "[]"));

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(body?.detail ? (typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail)) : r.statusText);
  return body;
}
const post = (path, json) => api(path, json === undefined ? { method: "POST" } :
  { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(json) });
const fileUrl = (rel) => `/api/projects/${enc(current)}/files/${rel.split("/").map(enc).join("/")}`;

// ---------- health ----------
async function health() {
  try {
    const h = await api("/api/health");
    const missing = [];
    if (!h.llm) missing.push(`the language model (${h.provider}): set its API key and restart`);
    if (!h.accoreconsole) missing.push("AutoCAD accoreconsole (needed to read .dwg files)");
    if (!h.pyrevit) missing.push("pyRevit (needed for the Revit model)");
    showModels(h);
    $("health").hidden = !missing.length;
    $("health").innerHTML = missing.length ? `<b>Not available:</b> ${esc(missing.join("; "))}.` : "";
  } catch (e) {
    $("health").hidden = false;
    $("health").innerHTML = `<b>Server not reachable:</b> ${esc(e.message)}`;
  }
}

// The header picker: OpenAI, Anthropic or Gemini, and the step and fix model, for the open project (its own
// models) or as the default for new projects. A provider without a key is greyed out; defaults are marked.
const choiceOf = (prov) => (health_?.choices || []).find((c) => c.provider === prov);
function defaultLlm() {
  if (!health_) return null;
  const c = choiceOf(health_.provider) || (health_.choices || [])[0];
  if (!c) return null;
  return { provider: c.provider, step: health_.models?.step || c.defaults.step, fix: health_.models?.fix || c.defaults.fix };
}
const llmOf = () => (state && state.llm) || defaultLlm();

function showModels(h) {
  health_ = h;
  const l = llmOf();
  if (!l) return;
  $("llm-label").textContent = `${choiceOf(l.provider)?.label || l.provider} · ${l.step}`;
  $("llm-info").title = `Steps: ${l.step}. Fixes: ${l.fix}. ` + (!state ? "Default for new projects."
    : state.llm ? "This project's own models." : "This project follows the default.");
  if (!$("llm-pop").hidden) fillPicker();
}

function fillPicker(provider) {
  const l = llmOf();
  if (!l) return;
  const prov = provider || l.provider;
  $("provider").innerHTML = (health_.choices || []).map((c) =>
    `<option value="${esc(c.provider)}"${c.available ? "" : " disabled"}>${esc(c.label)}` +
    `${c.available ? "" : " (no key)"}</option>`).join("");
  $("provider").value = prov;
  const c = choiceOf(prov);
  for (const role of ["step", "fix"]) {
    const sel = $(`${role}-model`);
    const picked = prov === l.provider ? l[role] : c.defaults[role];
    sel.innerHTML = modelOptions(c, role, picked).map((o) => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join("");
    sel.value = picked;
    sel.dataset.last = picked;
  }
  $("llm-project").hidden = !current;
  $("llm-scope").textContent = current ? `Project "${current}" ${state?.llm ? "uses its own models" : "follows the default"}.`
    : "No project open: this sets the default for new projects.";
  $("llm-error").textContent = "";
}

const picked = () => ({ provider: $("provider").value, step: $("step-model").value, fix: $("fix-model").value });

function wireProvider() {
  $("llm-info").onclick = (ev) => {
    ev.stopPropagation();
    const open = $("llm-pop").hidden;
    $("llm-pop").hidden = !open;
    $("llm-info").setAttribute("aria-expanded", String(open));
    if (open) fillPicker();
  };
  $("llm-pop").onclick = (ev) => ev.stopPropagation();
  document.addEventListener("click", () => { $("llm-pop").hidden = true; $("llm-info").setAttribute("aria-expanded", "false"); });
  $("provider").onchange = () => fillPicker($("provider").value);
  for (const role of ["step", "fix"]) {
    const sel = $(`${role}-model`);
    sel.onchange = () => {
      if (sel.value !== "__other") { sel.dataset.last = sel.value; return; }
      const id = (prompt(`Model id for ${role === "step" ? "the steps" : "fixes"}`, "") || "").trim();
      if (!id) { sel.value = sel.dataset.last; return; }
      const o = new Option(id, id);
      sel.insertBefore(o, sel.lastElementChild);
      sel.value = sel.dataset.last = id;
    };
  }
  const save = async (fn) => {
    $("llm-error").textContent = "";
    try {
      await fn();
      $("llm-pop").hidden = true;
      await health();
      await refresh();
      await loadProjects();
    } catch (e) {
      $("llm-error").textContent = e.message;
    }
  };
  $("llm-project").onclick = () => save(async () => {
    state = await api(`/api/projects/${enc(current)}/llm`, { method: "PUT",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(picked()) });
  });
  $("llm-default").onclick = () => save(async () => showModels(await post("/api/provider", picked())));
}

// The project's models go with a new project, so a later change of the default does not change it.
function withModels(fd) {
  const l = defaultLlm();
  if (l) { fd.set("provider", l.provider); fd.set("step_model", l.step); fd.set("fix_model", l.fix); }
  return fd;
}

// ---------- projects ----------
// Every project with its status and models, so a batch can be followed from here; refreshed every few seconds.
async function loadProjects() {
  const list = await api("/api/projects");
  $("projects").innerHTML = list.map((p) => {
    const meta = [p.llm ? `${choiceOf(p.llm.provider)?.label || p.llm.provider} · ${p.llm.step}` : "",
      p.batch ? `batch ${p.batch.index} of ${p.batch.of}` : ""].filter(Boolean).join(" · ");
    return `<li data-name="${esc(p.name)}" class="${p.name === current ? "active" : ""}" title="${esc(p.name)}">` +
      `<span class="pname">${esc(p.name)}</span>${chip(projectStatus(p.steps))}` +
      (meta ? `<span class="pmeta">${esc(meta)}</span>` : "") + "</li>";
  }).join("") || '<li class="hint">No projects yet</li>';
  for (const li of $("projects").querySelectorAll("li[data-name]")) li.onclick = () => openProject(li.dataset.name);
}
setInterval(() => { if (!document.hidden) loadProjects().catch(() => {}); }, 4000);

async function openProject(name) {
  current = name;
  shownStep = null;
  if (source) source.close();
  source = new EventSource(`/api/projects/${enc(name)}/events`);
  let timer = null;
  const refetch = () => { clearTimeout(timer); timer = setTimeout(refresh, 150); };
  source.addEventListener("status", refetch);
  for (const kind of ["usage", "tool", "tool_error", "text"]) source.addEventListener(kind, refetch);
  $("upload-input").hidden = false;
  await loadProjects();
  await refresh();
}

async function refresh() {
  if (!current) return;
  state = await api(`/api/projects/${enc(current)}`);
  $("project-title").textContent = state.name;
  $("stage-eyebrow").textContent = state.name;
  $("project-actions").hidden = false;
  const busy = STEPS.some((s) => state.steps[s].status === "running");
  $("rename-project").disabled = busy;
  $("delete-project").disabled = busy;
  $("rename-project").title = $("delete-project").title = busy ? "Wait for the running step to stop" : "";
  if (!shownStep || !state.steps[shownStep]) shownStep = currentStep();
  for (const k of [...cancelling]) {
    const [proj, step] = k.split("|");
    if (proj === current && state.steps[step]?.status !== "running") cancelling.delete(k);
  }
  if (health_) showModels(health_);
  renderSteps();
  renderGate();
  await renderActivity();
  await renderViewer();
}

function currentStep() {
  return STEPS.find((s) => state.steps[s].status !== "approved") || STEPS[STEPS.length - 1];
}

function renderSteps() {
  $("steps").innerHTML = STEPS.map((s) => {
    const st = state.steps[s].status;
    const stop = ["running", "waiting_human"].includes(st) && !cancelling.has(`${current}|${s}`)
      ? `<button class="icon row-cancel" data-cancel="${s}" title="Cancel ${esc(NAMES[s])}" aria-label="Cancel ${esc(NAMES[s])}">` +
        svg('<path d="m7 7 10 10M17 7 7 17"/>') + "</button>" : "";
    return `<li data-step="${s}" class="${s === shownStep ? "current" : ""}"><span class="num">0${STEPS.indexOf(s) + 1}</span>` +
      `<span class="name">${NAMES[s]}</span>${chip(st)}${stop}</li>`;
  }).join("");
  for (const b of $("steps").querySelectorAll("button[data-cancel]")) {
    b.onclick = (ev) => { ev.stopPropagation(); cancelStep(b.dataset.cancel); };
  }
  const done = STEPS.filter((s) => state.steps[s].status === "approved").length;
  $("steps-count").textContent = `${done} of ${STEPS.length} approved`;
  for (const li of $("steps").querySelectorAll("li")) li.onclick = () => { shownStep = li.dataset.step; refresh(); };
}

// ---------- gate ----------
function renderGate() {
  const s = state.steps[shownStep];
  const g = s.gate || {};
  $("gate-title").textContent = NAMES[shownStep];
  $("stage-title").textContent = NAMES[shownStep];
  $("stage-sub").textContent = `Step ${STEPS.indexOf(shownStep) + 1} of ${STEPS.length}: ${(STATUS[s.status] || [s.status])[0].toLowerCase()}`;
  setRich("gate-summary", s.summary);
  const u = g.usage;
  $("gate-usage").textContent = u && u.cost_usd !== undefined ? `Step cost about $${u.cost_usd.toFixed(2)}` : "";
  $("gate-usage").title = u ? `${u.input_tokens + u.cache_read_input_tokens} input, ${u.output_tokens} output tokens` : "";
  $("gate-metrics").innerHTML = Object.entries(g.metrics || {}).map(([k, v]) =>
    `<div class="tile"><span>${esc(k.replaceAll("_", " "))}</span><b>${esc(typeof v === "object" ? JSON.stringify(v) : v)}</b></div>`).join("");
  renderStateRow(s);
  $("gate-problems").innerHTML = (s.problems || []).map((p) => `<li>${esc(p)}</li>`).join("");
  $("gate-charts").innerHTML = "";
  for (const ch of g.charts || []) $("gate-charts").appendChild(barChart(ch));
  $("gate-tables").innerHTML = (g.tables || []).map((t, i) => `<h4>${esc(t.title)}</h4><table><thead><tr>` +
    t.columns.map((c) => `<th>${esc(c)}</th>`).join("") + "</tr></thead><tbody>" +
    t.rows.map((r) => "<tr>" + r.map((c) => `<td>${esc(c)}</td>`).join("") + "</tr>").join("") +
    "</tbody></table>" + (t.fix ? `<button type="button" class="table-fix" data-i="${i}">${esc(t.fix.label)}</button>` : ""))
    .join("");
  $("gate-tables").querySelectorAll(".table-fix").forEach((b) => {
    b.onclick = () => { $("fix-text").value = g.tables[b.dataset.i].fix.text; $("fix-text").focus(); };
  });
  $("gate-notes").innerHTML = (g.notes || []).map((n) => `<li>${esc(n)}</li>`).join("");
  const files = [...(g.files || []), ...(g.images || []).slice(shownStep === "drawing" ? 1 : 0)];
  $("gate-files").innerHTML = files.map((f) => /\.png$/i.test(f) ? `<img src="${fileUrl(f)}" alt="${esc(f)}">`
    : `<a href="${fileUrl(f)}" download>${esc(f)}</a>`).join(" ");
  const used = s.lessons_used || [];
  $("gate-lessons").querySelector("summary").textContent = `Lessons used (${used.length})`;
  $("gate-lessons").querySelector("ul").innerHTML = used.map((id) => `<li data-id="${esc(id)}">${esc(id)}</li>`).join("");
  fillLessonNames(used);
  renderFixResult(s.fix_result);
  $("question").hidden = s.status !== "waiting_human";
  setRich("question-text", s.question);
  const pl = s.proposed_lesson;
  const key = `${current}|${shownStep}|${s.changed}`;
  $("lesson-card").hidden = !pl || skipped.has(key);
  if (pl && document.activeElement !== $("lesson-rule")) {
    $("lesson-rule").value = pl.rule;
    $("lesson-scope").value = pl.scope;
    $("lesson-surface-label").hidden = pl.scope !== "surface";
  }
  $("lesson-card").dataset.key = key;
  $("approve").disabled = s.status !== "at_gate";
  $("rerun").disabled = s.status === "running" || s.status === "pending" && shownStep !== currentStep();
  const asking = s.status === "waiting_human" && s.mode !== "fix";
  $("apply-fix").disabled = !(["at_gate", "approved", "failed", "cancelled"].includes(s.status) || asking);
  const stopping = cancelling.has(`${current}|${shownStep}`);
  $("cancel-step").disabled = stopping || !["running", "waiting_human"].includes(s.status);
  $("cancel-step").lastChild.textContent = stopping ? " Cancelling..." : " Cancel";
  $("question-skip").hidden = !asking;
  $("gate-error").textContent = "";
}

// Agent text as short paragraphs and bullets; long text starts folded with a "Show more" button.
function setRich(id, text) {
  const el = $(id);
  el.innerHTML = mdLite(text || "");
  el.nextElementSibling?.classList.contains("more") && el.nextElementSibling.remove();
  el.classList.remove("clamp");
  if ((text || "").length <= 600) return;
  el.classList.add("clamp");
  const b = document.createElement("button");
  b.className = "secondary more";
  b.textContent = "Show more";
  b.onclick = () => { const on = el.classList.toggle("clamp"); b.textContent = on ? "Show more" : "Show less"; };
  el.after(b);
}

// A calm line under the steps for every state but "running" (the live "Now:" line covers that one).
const STATE_TEXT = { at_gate: ["Paused for your review", STATUS.at_gate[1]], waiting_human: ["Waiting for your answer", STATUS.waiting_human[1]],
  failed: ["This step failed", STATUS.failed[1]], cancelled: ["Cancelled: press Re-run to start it again", STATUS.cancelled[1]],
  approved: ["Approved", STATUS.approved[1]], stale: ["Stale: an earlier step changed", STATUS.stale[1]],
  pending: ["Not started", STATUS.pending[1]] };
function renderStateRow(s) {
  const row = $("state-row");
  const [text, icon] = STATE_TEXT[s.status] || ["", ""];
  row.hidden = s.status === "running" || !text;
  row.innerHTML = `${icon}<span>${esc(text)}</span>`;
}

function setRunPill() {
  const pill = $("run-pill");
  const s = state && state.steps[currentStep()];
  const st = s && s.status;
  const name = state ? NAMES[currentStep()].toLowerCase() : "";
  const text = { running: `Working on ${name}`, at_gate: `${NAMES[currentStep()]} ready for review`,
    waiting_human: `Waiting for your answer: ${name}`, failed: `${NAMES[currentStep()]} failed`,
    cancelled: `${NAMES[currentStep()]} cancelled` }[st];
  pill.hidden = !text;
  pill.className = `pill ${st === "running" ? "run" : st === "failed" || st === "cancelled" ? "bad" : "warn"}`;
  const secs = st === "running" ? sinceSecs() : null;
  pill.textContent = text ? text + (secs !== null ? `, ${elapsed(secs)}` : "") : "";
}

// ---------- activity: what the step did and what it is doing now ----------
const hhmmss = (t) => (t || "").slice(11, 19);
async function renderActivity() {
  try {
    act_ = await api(`/api/projects/${enc(current)}/activity?step=${shownStep}`);
  } catch {
    act_ = null;
  }
  $("project-cost").textContent = act_ ? `${money(act_.project_cost_usd)} spent` : "";
  $("project-cost").hidden = !act_;
  const lines = act_?.lines || [];
  const running = state.steps[shownStep].status === "running";
  $("activity").hidden = !lines.length;
  if (running) $("activity").open = true;
  $("activity").querySelector("summary").textContent = `What it did (${lines.length})` +
    (act_?.run_cost_usd ? `, about ${money(act_.run_cost_usd)}` : "");
  const list = $("activity-list");
  const atEnd = list.scrollTop + list.clientHeight >= list.scrollHeight - 4;
  list.innerHTML = lines.map((l) =>
    `<li class="${esc(l.kind)}"><span class="t">${esc(hhmmss(l.t))}</span>${esc(l.text)}</li>`).join("");
  if (atEnd || running) list.scrollTop = list.scrollHeight;
  tickNow();
}

// The "Now:" line ticks every second while the step runs, so a long tool call still looks alive.
function sinceSecs() {
  const w = act_?.waiting_on;
  const since = w ? w.t : act_?.last_t;
  return since ? (Date.now() - new Date(since).getTime()) / 1000 : null;
}
function tickNow() {
  if (state) setRunPill();
  const running = !!state && state.steps[shownStep]?.status === "running";
  $("now").hidden = !running;
  if (!running) return;
  const w = act_?.waiting_on;
  const secs = sinceSecs();
  $("now-text").textContent = `Now: ${w ? w.label : "thinking about the next move"}`;
  $("now-time").textContent = secs !== null ? elapsed(secs) : "";
}
setInterval(tickNow, 1000);

// One-series column chart (SVG): blue columns, 4 px rounded tops, square at the baseline, hairline grid,
// a tooltip per column. The table below the chart is its table view.
const BAR = "#4f8a6c";
const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
function barChart(ch) {
  const GRID = cssVar("--line"), INK = cssVar("--muted");
  const W = 370, H = 170, NS = "http://www.w3.org/2000/svg";
  const L = barLayout(ch.values, W, H);
  const wrap = document.createElement("div");
  wrap.className = "chart";
  const fmt = (v) => Math.round(v).toLocaleString("en-IN");
  let svg = `<svg xmlns="${NS}" width="${W}" height="${H}" role="img" aria-label="${esc(ch.title)}">`;
  for (const t of [0, L.max / 2, L.max]) {
    const y = L.base - (L.max > 0 ? (t / L.max) * L.plotH : 0);
    svg += `<line x1="${L.left}" x2="${W}" y1="${y}" y2="${y}" stroke="${GRID}" stroke-width="1"/>` +
      `<text x="${L.left - 6}" y="${y + 4}" text-anchor="end" font-size="10" fill="${INK}">${fmt(t)}</text>`;
  }
  L.bars.forEach((b, i) => {
    const r = Math.min(4, b.w / 2, b.h);
    const d = b.h <= 0 ? "" : `M${b.x},${L.base} V${b.y + r} Q${b.x},${b.y} ${b.x + r},${b.y} H${b.x + b.w - r} ` +
      `Q${b.x + b.w},${b.y} ${b.x + b.w},${b.y + r} V${L.base} Z`;
    svg += `<path d="${d}" fill="${BAR}"/>` +
      `<rect class="hit" data-i="${i}" x="${b.x - 4}" y="${L.top}" width="${b.w + 8}" height="${L.plotH}" fill="transparent"/>` +
      `<text x="${b.x + b.w / 2}" y="${H - 4}" text-anchor="middle" font-size="10" fill="${INK}">${esc(ch.labels[i])}</text>`;
  });
  wrap.innerHTML = `<h4>${esc(ch.title)}</h4>` + svg + "</svg>";
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.hidden = true;
  wrap.appendChild(tip);
  for (const hit of wrap.querySelectorAll("rect.hit")) {
    const b = L.bars[hit.dataset.i];
    hit.onmouseenter = () => {
      tip.textContent = `${ch.labels[hit.dataset.i]}: ${fmt(b.v)} ${ch.unit || ""}`;
      tip.style.left = `${b.x + b.w / 2}px`;
      tip.style.top = `${b.y + 24}px`;
      tip.hidden = false;
    };
    hit.onmouseleave = () => { tip.hidden = true; };
  }
  return wrap;
}

function renderFixResult(fr) {
  const box = $("fix-result");
  box.hidden = !fr;
  if (!fr) return;
  if (fr.ok === false) {
    box.innerHTML = `<p class="error">${esc(fr.message)}</p>` +
      (fr.kept_commit ? `<p>An earlier edit of this fix was kept (commit ${esc(fr.kept_commit.slice(0, 7))}).</p>` : "") +
      (fr.test_output ? `<pre>${esc(fr.test_output)}</pre>` : "");
  } else {
    box.innerHTML = `<p>Fix applied${fr.commit ? ` (commit ${esc(fr.commit.slice(0, 7))})` : ""}.</p>` +
      (fr.restart && fr.restart.length ? `<p class="error">Restart ProjectBuilder to use the changed app code ` +
        `(${fr.restart.map(esc).join(", ")}).</p>` : "") +
      (fr.diff ? `<details><summary>Code change</summary><pre>${esc(fr.diff)}</pre></details>` : "");
  }
}

let lessonNames = {};
async function fillLessonNames(ids) {
  if (!ids.length) return;
  if (ids.some((id) => !(id in lessonNames))) {
    lessonNames = Object.fromEntries((await api("/api/lessons")).map((l) => [l.id, l.rule]));
  }
  for (const li of $("gate-lessons").querySelectorAll("li")) li.textContent = lessonNames[li.dataset.id] || li.dataset.id;
}

async function act(fn) {
  try {
    await fn();
    await refresh();
  } catch (e) {
    $("gate-error").textContent = e.message;
  }
}

// Cancel a running step (it stops at its next model or tool call; a Revit or AutoCAD call already running ends
// first) or a waiting question. Re-run starts the step again.
async function cancelStep(step) {
  const st = state.steps[step].status;
  const what = st === "waiting_human" ? "drop its question" : "stop it at its next move";
  if (!confirm(`Cancel "${NAMES[step]}"?\n\nThis will ${what}. Re-run starts it again.`)) return;
  if (st === "running") cancelling.add(`${current}|${step}`);
  await act(() => post(`/api/projects/${enc(current)}/steps/${step}/cancel`));
}

function wireGate() {
  const step = () => `/api/projects/${enc(current)}/steps/${shownStep}`;
  $("cancel-step").onclick = () => cancelStep(shownStep);
  $("approve").onclick = () => act(async () => { await post(`${step()}/approve`); shownStep = nextStep(STEPS, shownStep); });
  $("rerun").onclick = () => act(() => post(`${step()}/rerun`));
  $("apply-fix").onclick = () => act(async () => {
    await post(`${step()}/fix`, { text: $("fix-text").value });
    $("fix-text").value = "";
  });
  $("send-answer").onclick = () => act(async () => {
    await post(`${step()}/answer`, { text: $("answer-text").value });
    $("answer-text").value = "";
  });
  $("lesson-scope").onchange = () => { $("lesson-surface-label").hidden = $("lesson-scope").value !== "surface"; };
  $("save-lesson").onclick = () => act(async () => {
    const scope = $("lesson-scope").value;
    await post(`${step()}/lesson`, { rule: $("lesson-rule").value, scope,
      surface: scope === "surface" ? $("lesson-surface").value : null });
    lessonNames = {};
  });
  $("skip-lesson").onclick = () => {
    skipped.add($("lesson-card").dataset.key);
    sessionStorage.setItem("pb-skipped", JSON.stringify([...skipped]));
    $("lesson-card").hidden = true;
  };
}

// ---------- viewer ----------
async function getJson(rel) {
  try { return await api(fileUrl(rel)); } catch { return null; }
}

let viewMode = "3d", viewModeStep = null;
async function renderViewer() {
  const g = state.steps[shownStep].gate || {};
  const planImg = ((state.steps.drawing.gate || {}).images || [])[0];
  if (viewModeStep !== shownStep) {
    viewModeStep = shownStep;
    if (viewMode !== "dwg") viewMode = shownStep === "drawing" ? "plan" : "3d";
  }
  $("view-dwg").classList.toggle("active", viewMode === "dwg");
  $("dwg").hidden = viewMode !== "dwg";
  if (viewMode === "dwg") {
    for (const id of ["viewer", "plan", "legend", "viewer-tools"]) $(id).hidden = true;
    $("view-3d").classList.remove("active");
    $("view-plan").classList.remove("active");
    document.querySelector(".stage-title").hidden = true;
    loadDwg();
    return;
  }
  const plan = viewMode === "plan" && planImg;
  $("view-3d").classList.toggle("active", !plan);
  $("view-plan").classList.toggle("active", !!plan);
  $("view-plan").disabled = !planImg;
  $("plan").hidden = !plan;
  document.querySelector(".stage-title").hidden = !!plan;   // the plan image has its own title
  $("viewer").hidden = !!plan;
  $("legend").hidden = !!plan;
  $("viewer-tools").hidden = !!plan;
  if (plan) {
    $("plan").src = fileUrl(planImg);
    return;
  }
  $("viewer-tools").hidden = !g.glb;
  $("legend").hidden = !g.glb;
  if (!g.glb) {
    viewer.clear();
    return;
  }
  try {
    await viewer.load(versioned(fileUrl(g.glb), runStamp(state.steps[shownStep])));
  } catch (e) {
    $("gate-error").textContent = `Could not load the 3D model: ${e.message}`;
    return;
  }
  const panels = g.glb.startsWith("bipv/") ? await getJson("bipv/panels.json") : null;
  viewer.setPanels(panels);
  const sunpath = g.sunpath ? await getJson(g.sunpath) : null;
  viewer.setSunPath(sunpath, state.params.north_deg || 0);
  const days = sunpath ? Object.keys(sunpath.days) : [];
  if ($("sun-date").dataset.days !== days.join("|")) {
    $("sun-date").innerHTML = days.map((d) => `<option>${esc(d)}</option>`).join("");
    $("sun-date").dataset.days = days.join("|");
    if (days.includes("Jun 21")) $("sun-date").value = "Jun 21";
  }
  viewer.setYields(panels, g.yields ? await getJson(g.yields) : null,
                   g.panel_yields ? await getJson(g.panel_yields) : null);
  setSun();
  $("sunpath-toggle").hidden = !sunpath;
}

// When the shown step last produced its result: a new run or fix gives the glb a new URL.
function runStamp(s) {
  const runs = s.runs || [];
  return runs.length ? runs[runs.length - 1].t : null;
}

function setSun() {
  const h = Number($("sun-time").value);
  $("sun-time-out").textContent = `${String(Math.floor(h)).padStart(2, "0")}:${String(Math.round((h % 1) * 60)).padStart(2, "0")}`;
  viewer.setSunTime($("sun-date").value || null, h);
}

// ---------- new project and inputs ----------
function wireForms() {
  $("new-project").onsubmit = async (ev) => {
    ev.preventDefault();
    $("new-error").textContent = "";
    try {
      const fd = withModels(new FormData($("new-project")));
      const p = await api("/api/projects", { method: "POST", body: fd });
      $("new-project").reset();
      await openProject(p.name);
      await post(`/api/projects/${enc(p.name)}/start`);
      await refresh();
    } catch (e) {
      $("new-error").textContent = e.message;
    }
  };
  // Batch: one row per drawing (its project name and prompt); a row without a prompt takes the prompt for all.
  let batchFiles = [];
  $("batch-files").onchange = () => {
    batchFiles = [...$("batch-files").files];
    $("batch-rows").innerHTML = batchFiles.map((f, i) => `<li data-i="${i}"><div class="bfile">${esc(f.name)}</div>` +
      `<input class="b-name" value="${esc(nameFromFile(f.name))}" aria-label="Project name for ${esc(f.name)}" ` +
      'pattern="[A-Za-z0-9][A-Za-z0-9 _.()\\-]{0,79}">' +
      `<textarea class="b-prompt" rows="2" aria-label="Prompt for ${esc(f.name)}" ` +
      'placeholder="Prompt for this drawing (empty: the prompt for all)"></textarea></li>').join("");
    $("batch-submit").textContent = batchFiles.length > 1 ? `Create and start all ${batchFiles.length}` : "Create and start";
  };
  $("new-batch").onsubmit = async (ev) => {
    ev.preventDefault();
    $("batch-error").textContent = "";
    const rows = [...$("batch-rows").children].map((li) => ({ file: batchFiles[li.dataset.i].name,
      name: li.querySelector(".b-name").value, prompt: li.querySelector(".b-prompt").value }));
    const items = batchItems(rows, $("batch-shared").value);
    if (items.error) { $("batch-error").textContent = items.error; return; }
    const fd = withModels(new FormData());
    batchFiles.forEach((f) => fd.append("dwgs", f, f.name));
    items.prompts.forEach((x) => fd.append("prompts", x));
    items.names.forEach((x) => fd.append("names", x));
    $("batch-submit").disabled = true;
    try {
      const r = await api("/api/batch", { method: "POST", body: fd });
      $("new-batch").reset();
      $("batch-rows").innerHTML = "";
      batchFiles = [];
      const notStarted = r.projects.filter((x) => !x.started);
      if (notStarted.length) $("batch-error").textContent = notStarted.map((x) => `${x.name}: ${x.error || "not started"}`).join("; ");
      await loadProjects();
      await openProject(r.projects[0].name);
    } catch (e) {
      $("batch-error").textContent = e.message;
    } finally {
      $("batch-submit").disabled = false;
    }
  };
  $("upload-input").onsubmit = async (ev) => {
    ev.preventDefault();
    try {
      const r = await api(`/api/projects/${enc(current)}/inputs`, { method: "POST", body: new FormData($("upload-input")) });
      $("upload-result").textContent = `Saved as ${r.path}. Re-run the BIPV step to import it.`;
    } catch (e) {
      $("upload-result").textContent = e.message;
    }
  };
}

// ---------- rename / delete a project ----------
async function projectAct(fn) {
  $("project-error").textContent = "";
  try {
    await fn();
  } catch (e) {
    $("project-error").textContent = e.message;
  }
}

function closeProject() {
  if (source) source.close();
  source = null;
  current = state = shownStep = null;
  history.replaceState(null, "", location.pathname);
  $("project-title").textContent = "No project open";
  $("project-actions").hidden = true;
  $("project-cost").textContent = "";
  $("upload-input").hidden = true;
  location.reload();
}

function wireProjectActions() {
  $("rename-project").onclick = () => projectAct(async () => {
    const name = prompt("New name for this project", current);
    if (name === null || !name.trim() || name.trim() === current) return;
    const p = await api(`/api/projects/${enc(current)}`, { method: "PATCH",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: name.trim() }) });
    history.replaceState(null, "", `#project=${enc(p.name)}`);
    await openProject(p.name);
  });
  $("delete-project").onclick = () => projectAct(async () => {
    if (!confirm(`Delete project "${current}"?\n\nIt moves to the trash folder next to projects/, ` +
      "so it can be restored by moving it back.")) return;
    await api(`/api/projects/${enc(current)}`, { method: "DELETE" });
    closeProject();
  });
}

// ---------- lessons tab ----------
async function loadLessons() {
  const rows = (await api("/api/lessons")).filter((l) => !l.retired);
  $("lesson-count").textContent = rows.length || "";
  $("lessons-table").querySelector("tbody").innerHTML = rows.map((l) => `<tr data-id="${esc(l.id)}">` +
    `<td>${esc(l.rule)}</td><td>${esc(l.step)}</td><td>${esc(l.scope)}</td><td>${esc(l.project)}</td>` +
    `<td>${esc(l.surface)}</td><td>${esc(l.kind)}</td>` +
    `<td><button class="secondary edit">Edit</button><button class="secondary retire">Retire</button></td></tr>`).join("");
  for (const tr of $("lessons-table").querySelectorAll("tbody tr")) {
    const id = tr.dataset.id;
    tr.querySelector(".edit").onclick = async () => {
      const rule = prompt("Rule", tr.cells[0].textContent);
      if (rule && rule.trim()) {
        await api(`/api/lessons/${enc(id)}`, { method: "PATCH", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ rule }) });
        loadLessons();
      }
    };
    tr.querySelector(".retire").onclick = async () => {
      await api(`/api/lessons/${enc(id)}`, { method: "DELETE" });
      loadLessons();
    };
  }
}

function wireTabs() {
  for (const b of document.querySelectorAll(".tabs .tab")) {
    b.onclick = () => {
      for (const x of document.querySelectorAll(".tabs .tab")) x.classList.toggle("active", x === b);
      $("workflow").hidden = b.dataset.tab !== "work";
      $("lessons").hidden = b.dataset.tab !== "lessons";
      $("dock").hidden = b.dataset.tab !== "work";
      if (b.dataset.tab === "lessons") loadLessons();
    };
  }
}

// Both side panels collapse to a thin rail so the 3D view can fill the screen; the choice is remembered.
function wirePanels() {
  const set = (side, collapsed) => {
    $("work").classList.toggle(`${side}-collapsed`, collapsed);
    localStorage.setItem(`pb-${side}-collapsed`, collapsed ? "1" : "0");
  };
  for (const side of ["left", "right"]) {
    $(`collapse-${side}`).onclick = () => set(side, true);
    $(`expand-${side}`).onclick = () => set(side, false);
    set(side, localStorage.getItem(`pb-${side}-collapsed`) === "1");
  }
}

// The architect's own drawing, so the reviewer can check the agent's words against it. The server draws the DWG
// as an SVG once (it can take a while the first time) and caches it; the page pans and zooms the picture.
let dwgFor = null;
const dwgView = { x: 0, y: 0, k: 1 };
function applyDwg() {
  $("dwg-img").style.transform = `translate(${dwgView.x}px, ${dwgView.y}px) scale(${dwgView.k})`;
}
function fitDwg() {
  const img = $("dwg-img"), box = $("dwg").getBoundingClientRect();
  if (!img.naturalWidth || !box.width) return;
  dwgView.k = Math.min(box.width / img.naturalWidth, box.height / img.naturalHeight) * 0.96;
  dwgView.x = (box.width - img.naturalWidth * dwgView.k) / 2;
  dwgView.y = (box.height - img.naturalHeight * dwgView.k) / 2;
  applyDwg();
}
function loadDwg() {
  if (dwgFor === current) return;
  dwgFor = current;
  const img = $("dwg-img");
  $("dwg-msg").textContent = "Drawing the DWG (the first time takes up to a minute)...";
  img.style.visibility = "hidden";
  img.onload = () => { $("dwg-msg").textContent = ""; img.style.visibility = "visible"; fitDwg(); };
  img.onerror = async () => {
    dwgFor = null;
    try { await api(`/api/projects/${enc(current)}/source-drawing`); } catch (e) { $("dwg-msg").textContent = e.message; }
  };
  img.src = `/api/projects/${enc(current)}/source-drawing?t=${Date.now()}`;
}
function wireDwg() {
  const box = $("dwg");
  let drag = null;
  box.onpointerdown = (ev) => { drag = { x: ev.clientX - dwgView.x, y: ev.clientY - dwgView.y }; box.setPointerCapture(ev.pointerId); };
  box.onpointermove = (ev) => { if (drag) { dwgView.x = ev.clientX - drag.x; dwgView.y = ev.clientY - drag.y; applyDwg(); } };
  box.onpointerup = () => { drag = null; };
  box.ondblclick = fitDwg;
  box.onwheel = (ev) => {
    ev.preventDefault();
    const r = box.getBoundingClientRect(), px = ev.clientX - r.left, py = ev.clientY - r.top;
    const f = ev.deltaY < 0 ? 1.15 : 1 / 1.15;
    dwgView.x = px - (px - dwgView.x) * f;
    dwgView.y = py - (py - dwgView.y) * f;
    dwgView.k *= f;
    applyDwg();
  };
}

// Light or dark: the choice is remembered; the 3D view and the charts follow it.
const SUN = '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.900 4.900l1.400 1.400M17.700 17.700l1.400 1.400M2 12h2M20 12h2M4.900 19.100l1.400-1.400M17.700 6.300l1.400-1.400"/>';
const MOON = '<path d="M21 12.800A9 9 0 1 1 11.200 3a7 7 0 0 0 9.800 9.800z"/>';
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  $("theme-icon").innerHTML = theme === "dark" ? SUN : MOON;
  $("theme-toggle").title = theme === "dark" ? "Switch to light mode" : "Switch to dark mode";
  viewer.setTheme(theme === "dark");
  if (state) renderGate();
}
function wireTheme() {
  applyTheme(document.documentElement.dataset.theme || "light");
  $("theme-toggle").onclick = () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    localStorage.setItem("pb-theme", next);
    applyTheme(next);
  };
}

function wireStage() {
  $("view-3d").onclick = () => { viewMode = "3d"; if (state) renderViewer(); };
  $("view-plan").onclick = () => { viewMode = "plan"; if (state) renderViewer(); };
  $("view-dwg").onclick = () => { viewMode = "dwg"; if (state) renderViewer(); };
  wireDwg();
  $("sunpath-toggle").onclick = () => {
    const on = !$("sunpath-toggle").classList.contains("on");
    $("sunpath-toggle").classList.toggle("on", on);
    $("sunpath-toggle").setAttribute("aria-pressed", String(on));
    $("sunpath-toggle").textContent = on ? "Sun path on" : "Sun path off";
    viewer.setShowDome(on);
  };
  $("reset-view").onclick = () => viewer.frame(!!viewer.sunpath);
  $("fullscreen").onclick = () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else document.querySelector(".centre").requestFullscreen();
  };
  $("menu-toggle").onclick = (ev) => { ev.stopPropagation(); $("menu-list").hidden = !$("menu-list").hidden; };
  document.addEventListener("click", () => { $("menu-list").hidden = true; });
}

// ---------- start ----------
viewer = new Viewer($("viewer"), $("legend"));
$("color-mode").onchange = () => viewer.setColorMode($("color-mode").value);
$("sun-time").oninput = setSun;
$("sun-date").onchange = setSun;
wireGate();
wireProjectActions();
wireForms();
wireTabs();
wirePanels();
wireStage();
wireTheme();
wireProvider();
health().then(() => loadProjects()).catch(() => {});
api("/api/lessons").then((r) => { $("lesson-count").textContent = r.filter((l) => !l.retired).length || ""; }).catch(() => {});
loadProjects().then(() => {
  // A link like /#project=yugee-run opens that project (autorun.py sends the browser there).
  const name = projectFromHash(location.hash);
  if (name) openProject(name);
});
