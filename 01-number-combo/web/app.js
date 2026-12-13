/* Token 预算快测 · 前端（无依赖） */

const state = {
  cfg: null,
  runId: null,
  next: 0,
  results: [],
  summary: [],
  totals: { requests: 0, tokens: 0, solved: 0, total: 0 },
  status: "idle",
  timer: null,
  dirtyDetail: true,
  detailCount: -1,
  eventCount: 0,
  lastConfig: null,
  prevRanks: {},
  roundMoves: {},
  roundInfo: null,
  animateBoard: false,
  liveRows: [],
  activeCalls: 0,
  liveSig: "",
};

const STATUS_LABEL = {
  idle: "未运行",
  running: "运行中",
  stopping: "停止中",
  finished: "已完成",
  stopped: "已停止",
};

const RESULT_LABEL = {
  ok: "正确",
  wrong: "答错",
  truncated: "截断",
  overrun: "超预算",
  format: "格式",
  error: "失败",
  aborted: "中断",
};

const PHASE_LABEL = {
  waiting: "等待响应",
  thinking: "思考中",
  answering: "作答中",
  done: "已返回",
};

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const nf = (n) => (Number(n) || 0).toLocaleString("zh-CN");
const pct = (x) => `${Math.round((Number(x) || 0) * 100)}%`;
const budgetShort = (b) => (Number(b) === 0 ? "不限" : String(b));
const budgetLabel = (b) => (Number(b) === 0 ? "max_tokens 不限" : `max_tokens ${b}`);

function fmtElapsed(sec) {
  sec = Math.floor(Number(sec) || 0);
  const m = Math.floor(sec / 60), s = sec % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function fmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return [d.getHours(), d.getMinutes(), d.getSeconds()]
    .map((x) => String(x).padStart(2, "0")).join(":");
}

function toast(msg, isError = false) {
  let el = document.querySelector(".toast");
  if (!el) {
    el = document.createElement("div");
    el.className = "toast";
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.add("show");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove("show"), 3200);
}

/* ---------------- 初始化 ---------------- */

async function init() {
  bindTabs();
  bindActions();
  bindEstimators();
  bindCustomControls();
  try {
    const res = await fetch("/api/config");
    state.cfg = await res.json();
    $("envInfo").textContent = `${state.cfg.models.length} 个已配置模型`;
    $("rulesSummary").textContent = state.cfg.rules_summary || "";
    renderExamples(state.cfg.examples || [], state.cfg.error_examples || []);
    $("systemPrompt").textContent = state.cfg.system_prompt || "";
    renderModels();
    renderPresets();
    restoreForm();
    updateEstimate();
    await resumeCurrent();
  } catch (e) {
    toast(`读取配置失败：${e.message}`, true);
  }
}

function renderExamples(examples, errors) {
  $("exampleList").innerHTML = (examples || []).length
    ? `<div class="example-head">参考例题</div>` + (examples || []).map((e) => `
      <div class="example-row">
        <span class="ex-q">${esc(e.numbers)} → ${esc(e.target)}</span>
        <span class="ex-a">${esc(e.answer)}</span>
        <span class="ex-note">${esc(e.note)}</span>
      </div>`).join("")
    : "";
  $("errorExamples").innerHTML = (errors || []).length
    ? `<div class="example-head">错误示例（不要这样输出）</div>` + (errors || []).map((e) => `
      <div class="example-row error">
        <span class="ex-a">✗ ${esc(e.wrong)}</span>
        <span class="ex-note">${esc(e.reason)}</span>
      </div>`).join("")
    : "";
}

function renderModels() {
  const box = $("modelChips");
  box.innerHTML = "";
  const caps = state.cfg.temperature_caps || {};
  for (const m of state.cfg.models) {
    const label = document.createElement("label");
    label.className = "chip on";
    const cap = caps[m];
    const capTag = cap && !cap.adjustable
      ? `<span class="cap-tag" title="该模型不能按任意温度调用">${
          cap.locked_to != null ? `温度锁定 ${Number(cap.locked_to).toFixed(1)}` : "不支持调温"
        }</span>`
      : "";
    label.innerHTML = `<input type="checkbox" value="${esc(m)}" checked>
      <span class="dot"></span><span>${esc(m)}</span>${capTag}`;
    label.querySelector("input").addEventListener("change", (e) => {
      label.classList.toggle("on", e.target.checked);
      updateEstimate();
    });
    box.appendChild(label);
  }
  updateModelCount();
}

function renderPresets() {
  const sel = $("preset");
  sel.innerHTML = "";
  for (const p of state.cfg.presets) {
    const opt = document.createElement("option");
    opt.value = p.key;
    opt.dataset.count = p.count;
    opt.textContent = `${p.label}（${p.count} 题）`;
    opt.dataset.note = p.note || "";
    sel.appendChild(opt);
  }
  const customOpt = document.createElement("option");
  customOpt.value = "custom";
  customOpt.dataset.count = 0;
  customOpt.dataset.note = "每行一道：数字用空格分隔，后用 -> 或 = 写目标。";
  customOpt.textContent = "自定义题目…";
  sel.appendChild(customOpt);
  sel.addEventListener("change", () => {
    const opt = sel.selectedOptions[0];
    $("custom").hidden = sel.value !== "custom";
    $("presetHint").textContent = opt?.dataset.note || "";
    updateEstimate();
  });
  sel.dispatchEvent(new Event("change"));
}

function restoreForm() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem("probe-form") || "{}"); } catch (e) { /* ignore */ }

  if (saved.models && Array.isArray(saved.models)) {
    const wanted = new Set(saved.models);
    document.querySelectorAll("#modelChips input").forEach((inp) => {
      inp.checked = wanted.has(inp.value);
      inp.closest(".chip").classList.toggle("on", inp.checked);
    });
  }
  const presetVersion = state.cfg?.defaults?.presets_version ?? 0;
  const defaultPreset = state.cfg?.defaults?.preset;
  const canUseSaved = saved.presetVersion === presetVersion && saved.preset
    && document.querySelector(`#preset option[value="${CSS.escape(saved.preset)}"]`);
  if (canUseSaved) {
    $("preset").value = saved.preset;
    $("preset").dispatchEvent(new Event("change"));
  } else if (defaultPreset
             && document.querySelector(`#preset option[value="${CSS.escape(defaultPreset)}"]`)) {
    $("preset").value = defaultPreset;
    $("preset").dispatchEvent(new Event("change"));
  }
  for (const key of ["budgets", "temperature", "attempts", "thinking", "effort",
                     "thinkingBudget", "timeout", "workers", "custom"]) {
    if (saved[key] !== undefined && $(key)) $(key).value = saved[key];
  }
  if ($("preset").value !== "custom") $("custom").hidden = true;
  syncCustomControls();
  updateModelCount();
  updateEstimate();
}

/* ---------------- 三个参数的自定义控件 ---------------- */

const THINK_NOTES = {
  default: "跟随模型默认",
  disabled: "只作答",
  enabled: "先想后答",
};
const EFFORT_NOTES = {
  default: "不指定",
  low: "低",
  medium: "中",
  high: "高",
};

function bindCustomControls() {
  bindSeg("thinkingSeg", "thinking");
  bindSeg("effortSeg", "effort");
  const range = $("temperatureRange");
  const num = $("temperature");
  range.addEventListener("input", () => {
    num.value = Number(range.value).toFixed(1);
  });
  const pull = () => {
    const v = Number(num.value);
    if (Number.isFinite(v)) range.value = Math.min(2, Math.max(0, v));
  };
  num.addEventListener("input", pull);
  num.addEventListener("change", pull);
}

function bindSeg(segId, selectId) {
  const seg = $(segId);
  const sel = $(selectId);
  seg.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.disabled) return;
      sel.value = btn.dataset.value;
      syncSeg(segId, selectId);
      updateEstimate();
    });
  });
  syncSeg(segId, selectId);
}

function syncSeg(segId, selectId) {
  const seg = $(segId);
  const sel = $(selectId);
  seg.querySelectorAll("button").forEach((btn) => {
    const on = btn.dataset.value === sel.value;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  });
  if (selectId === "thinking") $("thinkingNote").textContent = THINK_NOTES[sel.value] || "";
  if (selectId === "effort") $("effortNote").textContent = EFFORT_NOTES[sel.value] || "";
  if (selectId === "thinking" || selectId === "effort") syncEffortAvailability();
}

/* 关闭深度思考时，思考强度由 reasoning_effort=none 接管，不允许再选。 */
function syncEffortAvailability() {
  const seg = $("effortSeg");
  if (!seg) return;
  const off = $("thinking").value === "disabled";
  const locked = state.status === "running" || state.status === "stopping";
  seg.querySelectorAll("button").forEach((btn) => { btn.disabled = off || locked; });
  if (off) $("effortNote").textContent = "由 reasoning_effort=none 接管";
  else if (!locked) $("effortNote").textContent = EFFORT_NOTES[$("effort").value] || "";
}

function syncCustomControls() {
  syncSeg("thinkingSeg", "thinking");
  syncSeg("effortSeg", "effort");
  const v = Number($("temperature").value);
  if (Number.isFinite(v)) $("temperatureRange").value = Math.min(2, Math.max(0, v));
}

function saveForm() {
  const data = {
    ...collectRaw(),
    presetVersion: state.cfg?.defaults?.presets_version ?? 0,
  };
  try { localStorage.setItem("probe-form", JSON.stringify(data)); } catch (e) { /* ignore */ }
}

function collectRaw() {
  const models = [...document.querySelectorAll("#modelChips input:checked")]
    .map((x) => x.value);
  return {
    models,
    preset: $("preset").value,
    custom: $("custom").value,
    budgets: $("budgets").value.trim(),
    temperature: $("temperature").value,
    attempts: $("attempts").value,
    thinking: $("thinking").value,
    effort: $("effort").value,
    thinkingBudget: $("thinkingBudget").value.trim(),
    timeout: $("timeout").value,
    workers: $("workers").value,
  };
}

function selectedModels() {
  return [...document.querySelectorAll("#modelChips input:checked")].map((x) => x.value);
}

function updateModelCount() {
  const total = document.querySelectorAll("#modelChips input").length;
  const on = document.querySelectorAll("#modelChips input:checked").length;
  $("modelCount").textContent = `${on} / ${total}`;
  $("selectAll").disabled = $("startBtn").disabled;
  $("selectNone").disabled = $("startBtn").disabled;
}

const UNLIMITED_ALIASES = ["0", "不限", "无限", "unlimited", "none", "∞", "inf", "infinity"];

function parseBudgets(raw) {
  return String(raw || "").split(/[,，\s]+/).map((x) => x.trim())
    .filter(Boolean).map((x) => {
      if (UNLIMITED_ALIASES.includes(x.toLowerCase())) return 0;
      const n = parseInt(x, 10);
      return Number.isFinite(n) && n >= 64 ? n : NaN;
    }).filter((x) => Number.isFinite(x));
}

function questionCount() {
  if ($("preset").value === "custom") {
    return $("custom").value.split("\n").filter((l) => l.trim() && !l.trim().startsWith("#")).length;
  }
  const opt = $("preset").selectedOptions[0];
  return parseInt(opt?.dataset.count || "0", 10);
}

function updateEstimate() {
  updateModelCount();
  const models = selectedModels().length;
  const budgets = parseBudgets($("budgets").value).length;
  const qs = questionCount();
  const attempts = Math.max(1, parseInt($("attempts").value || "1", 10));
  if (!models || !budgets || !qs) {
    $("estimate").innerHTML = "请选择模型、题目和至少一个 token 预算。";
    return;
  }
  const worst = models * budgets * qs * attempts;
  $("estimate").innerHTML =
    `组合 <strong>${models} × ${budgets} × ${qs}</strong> = ${models * budgets * qs} 个` +
    `，最多计划 <strong>${nf(worst)}</strong> 次答题（自定义重复题按一题执行，不含预检和网络重试）。` +
    `<br>每个预算档位单独排名；填 0 或「不限」表示不传 max_tokens。`;
}

function bindEstimators() {
  ["budgets", "attempts", "custom"].forEach((id) => {
    $(id).addEventListener("input", updateEstimate);
  });
  $("preset").addEventListener("change", updateEstimate);
  document.addEventListener("change", (e) => {
    if (e.target.matches("#modelChips input")) updateEstimate();
  });
}

/* ---------------- 操作 ---------------- */

function bindActions() {
  $("selectAll").addEventListener("click", () => setAllModels(true));
  $("selectNone").addEventListener("click", () => setAllModels(false));
  $("startBtn").addEventListener("click", startRun);
  $("stopBtn").addEventListener("click", stopRun);
  $("exportBtn").addEventListener("click", exportRun);
  $("configBtn").addEventListener("click", openConfigModal);
  $("configClose").addEventListener("click", closeConfigModal);
  $("configModal").addEventListener("click", (e) => {
    if (e.target === $("configModal")) closeConfigModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeConfigModal();
  });
  document.querySelectorAll(".quick-budgets button").forEach((b) => {
    b.addEventListener("click", () => {
      $("budgets").value = b.dataset.budget;
      updateEstimate();
    });
  });
}

function setAllModels(on) {
  document.querySelectorAll("#modelChips input").forEach((inp) => {
    inp.checked = on;
    inp.closest(".chip").classList.toggle("on", on);
  });
  updateEstimate();
}

async function startRun() {
  $("startError").textContent = "";
  const raw = collectRaw();
  if (!raw.models.length) {
    $("startError").textContent = "至少选择一个模型";
    return;
  }
  if (!parseBudgets(raw.budgets).length) {
    $("startError").textContent = "max_tokens 预算格式不对（用数字，或 0/不限）";
    return;
  }
  const payload = {
    models: raw.models,
    preset: raw.preset,
    custom: raw.custom,
    budgets: raw.budgets,
    temperature: parseFloat(raw.temperature || "0.2"),
    attempts: parseInt(raw.attempts || "1", 10),
    thinking: raw.thinking,
    effort: raw.effort,
    thinking_budget: raw.thinkingBudget || null,
    timeout: parseInt(raw.timeout || "600", 10),
    workers: parseInt(raw.workers || "4", 10),
  };

  const btn = $("startBtn");
  btn.disabled = true;
  try {
    const res = await fetch("/api/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "启动失败");

    saveForm();
    const skipped = data.excluded_models || [];
    if (skipped.length) {
      toast(`已跳过 ${skipped.length} 个不满足本次对比条件的模型：` +
        skipped.map((s) => `${s.model}（${s.reason}）`).join("；"));
    }
    state.runId = data.run_id;
    state.next = 0;
    state.results = [];
    state.summary = [];
    state.totals = { requests: 0, tokens: 0, solved: 0, total: 0 };
    state.status = "running";
    state.dirtyDetail = true;
    state.detailCount = -1;
    state.eventCount = 0;
    state.prevRanks = {};
    state.roundMoves = {};
    state.roundInfo = null;
    state.animateBoard = false;
    state.liveRows = [];
    state.activeCalls = 0;
    state.liveSig = "";
    $("eventLog").innerHTML = "";
    $("summaryBlocks").innerHTML = "";
    $("detailBlocks").innerHTML = "";
    $("liveBoard").innerHTML = "";
    $("liveBoard").hidden = true;
    $("liveBlocks").innerHTML = "";
    $("liveEmpty").hidden = false;
    $("liveTabCount").textContent = "";
    $("roundBanner").hidden = true;
    $("exportBtn").disabled = true;
    renderStatus();
    renderProgress({ status: "running", done: 0, total: estimateTotal(), elapsed: 0 });
    poll();
  } catch (e) {
    $("startError").textContent = e.message;
    toast(e.message, true);
    btn.disabled = false;
  }
}

function estimateTotal() {
  const models = selectedModels().length;
  const budgets = parseBudgets($("budgets").value).length;
  return models * budgets * questionCount();
}

async function stopRun() {
  if (!state.runId) return;
  $("stopBtn").disabled = true;
  try {
    const res = await fetch("/api/stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: state.runId }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "停止失败");
    state.status = "stopping";
    renderStatus();
    toast("已发送强制中断，正在断开进行中的请求");
  } catch (e) {
    toast(e.message, true);
    $("stopBtn").disabled = false;
  }
}

async function poll() {
  if (!state.runId) return;
  clearTimeout(state.timer);
  try {
    const res = await fetch(`/api/status?run_id=${encodeURIComponent(state.runId)}&since=${state.next}`);
    const data = await res.json();
    if (data.status === "idle") throw new Error("运行已不存在");

    state.next = data.next ?? state.next;
    state.status = data.status;
    state.lastConfig = data.config || state.lastConfig;
    state.liveRows = data.live || [];
    state.activeCalls = data.active_calls || 0;

    for (const ev of (data.events || [])) handleEvent(ev);
    // 一次轮询可能同时包含上一轮快照和本轮中断，最终以服务器最新统计为准。
    state.summary = data.summary || [];
    state.totals = data.totals || state.totals;

    renderStatus();
    renderProgress(data);
    renderRoundBanner(data);
    renderSummary(state.summary);
    renderLiveBoard(state.summary);
    renderLive();
    if (state.dirtyDetail && !$("detailPane").hidden) renderDetail();

    const finished = !["running", "stopping"].includes(data.status);
    if (finished) {
      state.liveRows = [];
      state.activeCalls = 0;
      renderLive();
      state.dirtyDetail = true;
      renderDetail();
      $("exportBtn").disabled = false;
    } else {
      state.timer = setTimeout(poll, 600);
    }
  } catch (e) {
    toast(`连接中断，重试中：${e.message}`, true);
    state.timer = setTimeout(poll, 1500);
  }
}

function handleEvent(ev) {
  if (ev.type === "log") {
    appendEvent(ev.msg, ev.level === "warn" ? "warn" : "", ev.ts);
    if (ev.level === "warn") toast(ev.msg);
  } else if (ev.type === "result") {
    state.results.push(ev.result);
    state.dirtyDetail = true;
    const r = ev.result;
    const icon = r.status === "ok" ? "✅"
      : r.status === "truncated" ? "截断"
      : r.status === "overrun" ? "超预算"
      : r.status === "error" ? "失败"
      : r.status === "aborted" ? "中断" : RESULT_LABEL[r.status] || r.status;
    appendEvent(`${icon} ${r.model}，预算 ${budgetShort(r.budget)}，第 ${r.q_index} 题，${nf(r.tokens)} token`,
      r.status === "ok" ? "result" : r.status === "error" ? "error" : "", ev.ts);
  } else if (ev.type === "excluded") {
    appendEvent(`剔除 ${ev.model}：${ev.reason}`, "warn", ev.ts);
    if (ev.stage === "runtime") toast(`${ev.model} 不参与本次对比：${ev.reason}`);
  } else if (ev.type === "preflight_done") {
    const ex = ev.excluded || [];
    if (ex.length) {
      toast(`能力预检剔除 ${ex.length} 个模型：` +
        ex.map((s) => `${s.model}（${s.reason}）`).join("；"));
    }
  } else if (ev.type === "stop") {
    appendEvent(`已强制中断，断开 ${ev.closed} 个进行中的请求`, "warn", ev.ts);
  } else if (ev.type === "preflight_start") {
    appendEvent(`开始能力预检：${ev.models.length} 个模型 × reasoning_effort=none`, "", ev.ts);
  } else if (ev.type === "round_start") {
    state.roundInfo = { phase: "running", round: ev.round,
      rounds_total: ev.rounds_total, numbers: ev.numbers,
      target: ev.target, note: ev.note };
    renderRoundBanner();
  } else if (ev.type === "round") {
    state.roundInfo = { phase: "done", round: ev.round,
      rounds_total: ev.rounds_total, numbers: ev.numbers,
      target: ev.target, note: ev.note };
    state.summary = ev.summary || state.summary;
    state.totals = ev.totals || state.totals;
    updateRoundMoves(state.summary);
    state.animateBoard = true;
    renderRoundBanner();
  } else if (ev.type === "finish") {
    appendEvent(`运行结束：${STATUS_LABEL[ev.status] || ev.status}`, "", ev.ts);
  }
}

function renderStatus() {
  const pill = $("statusPill");
  pill.className = `status-pill ${state.status}`;
  pill.innerHTML = `<i class="lamp"></i>${STATUS_LABEL[state.status] || state.status}`;
  refreshControls(state.status === "running" || state.status === "stopping");
}

function refreshControls(running) {
  const ids = ["budgets", "temperature", "temperatureRange", "attempts",
               "thinking", "effort", "thinkingBudget", "timeout", "workers",
               "custom", "preset"];
  ids.forEach((id) => { if ($(id)) $(id).disabled = running; });
  document.querySelectorAll(
    "#modelChips input, .quick-budgets button, #selectAll, #selectNone, " +
    "#thinkingSeg button, #effortSeg button"
  ).forEach((el) => { el.disabled = running; });
  $("startBtn").disabled = running;
  $("stopBtn").disabled = !running;
  syncEffortAvailability();
  if (!running) updateModelCount();
}

function renderProgress(data) {
  const done = data.done ?? state.totals.total ?? 0;
  const total = data.total ?? 0;
  const running = ["running", "stopping"].includes(data.status);

  const roundTxt = data.round
    ? ` · 第 ${data.round}/${data.rounds_total || "?"} 轮` : "";
  if (data.status === "idle") {
    $("progressText").textContent = "等待开始";
    $("progressSub").textContent = "";
  } else if (running) {
    $("progressText").textContent = data.status === "stopping" ? "停止中…" : "运行中";
    $("progressSub").textContent = `${done} / ${total} 组合${roundTxt}，已运行 ${fmtElapsed(data.elapsed)}`;
  } else {
    $("progressText").textContent = data.status === "finished" ? "已完成" : "已停止";
    $("progressSub").textContent = `${done} / ${total} 组合${roundTxt}，用时 ${fmtElapsed(data.elapsed)}`;
  }

  const p = total ? Math.min(100, Math.round(done / total * 100)) : 0;
  $("progressFill").style.width = `${p}%`;
  $("tokenText").textContent = `${nf(state.totals.tokens)} token`;

  const t = state.totals;
  $("statChips").innerHTML = [
    `<span class="stat-chip ok">正确 ${t.solved || 0} / ${t.total || 0}</span>`,
    `<span class="stat-chip warn">截断 ${t.truncated || 0}</span>`,
    `<span class="stat-chip warn">超预算 ${t.overrun || 0}</span>`,
    `<span class="stat-chip info">格式 ${t.format || 0}</span>`,
    `<span class="stat-chip bad">失败 ${t.errors || 0}</span>`,
    `<span class="stat-chip bad">中断 ${t.aborted || 0}</span>`,
    `<span class="stat-chip">请求 ${nf(t.requests || 0)}</span>`,
    `<span class="stat-chip info">进行中 ${nf(state.activeCalls || 0)}</span>`,
  ].join("");
}

/* ---------------- 模型接入设置（后台） ---------------- */

async function openConfigModal() {
  try {
    const res = await fetch("/api/model_configs");
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "读取接入配置失败");
    renderConfigList(data);
    $("configModal").hidden = false;
    const card = $("configModal").querySelector(".modal");
    if (card) card.scrollTop = 0;
  } catch (e) {
    toast(e.message, true);
  }
}

function closeConfigModal() {
  $("configModal").hidden = true;
  $("configList").innerHTML = "";  // 不把 Key 留在 DOM 里
}

function renderConfigList(data) {
  const d = data || {};
  $("configDefault").innerHTML =
    `全局默认：<code>${esc(d.default_base_url || "")}</code> · Key ${
      d.default_has_key ? "已配置" : "未配置"}`;

  const list = $("configList");
  list.innerHTML = (d.models || []).map((m) => {
    const it = (d.items || {})[m] || {};
    const keyPh = it.has_key
      ? `已配置 ${it.key_hint || "已隐藏"}，留空保持不变`
      : (d.default_has_key ? "留空沿用全局 Key" : "未配置");
    const tag = it.custom
      ? '<span class="cfg-tag custom">独立配置</span>'
      : '<span class="cfg-tag">跟随全局</span>';
    return `<div class="cfg-row" data-model="${esc(m)}">
      <div class="cfg-model">${esc(m)} ${tag}</div>
      <div class="cfg-fields">
        <label>Base URL
          <input class="cfg-url" value="${esc(it.base_url || "")}"
            placeholder="${esc(it.effective_base_url || d.default_base_url || "")}"
            autocomplete="off" spellcheck="false">
        </label>
        <label>API Key
          <input class="cfg-key" type="password" autocomplete="new-password"
            placeholder="${esc(keyPh)}">
        </label>
      </div>
      <div class="cfg-foot">
        <span class="cfg-updated">${esc(it.updated_at || "")}</span>
        <button type="button" class="primary cfg-save">保存</button>
        <button type="button" class="cfg-clear">清除独立配置</button>
      </div>
    </div>`;
  }).join("");

  list.querySelectorAll(".cfg-row").forEach((row) => {
    const model = row.dataset.model;
    row.querySelector(".cfg-save").addEventListener("click",
      () => saveModelConfig(row, model));
    row.querySelector(".cfg-clear").addEventListener("click",
      () => clearModelConfig(model));
  });
}

async function saveModelConfig(row, model) {
  const base_url = row.querySelector(".cfg-url").value.trim();
  const api_key = row.querySelector(".cfg-key").value.trim();
  const body = { model, base_url };
  if (api_key) body.api_key = api_key;

  try {
    const res = await fetch("/api/model_configs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "保存失败");
    row.querySelector(".cfg-key").value = "";
    toast(`已保存 ${model} 的接入配置`);
    await refreshConfigList();
  } catch (e) {
    toast(e.message, true);
  }
}

async function clearModelConfig(model) {
  if (!confirm(`清除 ${model} 的独立 Base URL / API Key，回退到全局配置？`)) return;
  try {
    const res = await fetch("/api/model_configs/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "清除失败");
    toast(`已清除 ${model} 的独立配置`);
    await refreshConfigList();
  } catch (e) {
    toast(e.message, true);
  }
}

async function refreshConfigList() {
  try {
    const res = await fetch("/api/model_configs");
    const data = await res.json();
    if (res.ok) renderConfigList(data);
  } catch (e) { /* ignore */ }
}

/* ---------------- 轮次与实时排行榜 ---------------- */

function renderRoundBanner(data) {
  const info = state.roundInfo;
  const round = info?.round || (data && data.round) || 0;
  const total = info?.rounds_total || (data && data.rounds_total) || 0;
  if (!round) { $("roundBanner").hidden = true; return; }

  const q = info || (data && data.round_question) || null;
  const nums = q?.numbers ? q.numbers.join(" ") : "";
  $("roundBanner").hidden = false;
  $("roundBadge").textContent = `第 ${round} / ${total || "?"} 轮`;
  $("roundQuestion").textContent = nums ? `${nums} → ${q.target}` : "";

  let label = "";
  if (state.status === "finished") label = `全部 ${total || round} 轮完成`;
  else if (state.status === "stopped") label = "已停止";
  else if (state.status === "stopping") label = "停止中…";
  else if (info?.phase === "done") label = "本轮完成，排名已更新";
  else if (state.status === "running") {
    label = state.activeCalls
      ? `作答中，${state.activeCalls} 个请求进行中…`
      : "所有模型作答中…";
  }
  $("roundState").textContent = label;
}

function moveTag(mv) {
  if (!mv) return "";
  return mv > 0
    ? `<span class="rank-move up">▲${mv}</span>`
    : `<span class="rank-move down">▼${-mv}</span>`;
}

function rankMap(blocks) {
  const out = {};
  for (const b of blocks || []) {
    for (const r of b.rows || []) out[`${b.budget}|${r.model}`] = r.rank;
  }
  return out;
}

function updateRoundMoves(blocks) {
  const now = rankMap(blocks);
  const moves = {};
  for (const [key, rank] of Object.entries(now)) {
    const prev = state.prevRanks[key];
    if (prev !== undefined && prev !== rank) moves[key] = prev - rank;
  }
  state.roundMoves = moves;
  state.prevRanks = now;
}

function renderLiveBoard(blocks) {
  const box = $("liveBoard");
  const hasRows = Array.isArray(blocks) && blocks.some((b) => b.rows?.length);
  if (!hasRows) {
    box.hidden = true;
    box.innerHTML = "";
    box.dataset.sig = "";
    return;
  }

  const sig = JSON.stringify(blocks);
  if (!state.animateBoard && box.dataset.sig === sig) {
    box.hidden = false;
    return;
  }
  box.dataset.sig = sig;
  box.hidden = false;

  const animate = state.animateBoard;
  state.animateBoard = false;
  const old = new Map();
  if (animate) {
    box.querySelectorAll(".board-row").forEach((el) => {
      old.set(el.dataset.key, el.getBoundingClientRect());
    });
  }

  box.innerHTML = blocks.filter((b) => b.rows?.length).map((b) => {
    const rows = b.rows.map((r) => {
      const key = `${b.budget}|${r.model}`;
      const mv = state.roundMoves[key] || 0;
      const rate = Number(r.rate) || 0;
      const cls = rate >= 0.8 ? "" : rate >= 0.4 ? "low" : "zero";
      return `<div class="board-row" data-key="${esc(key)}">
        <span class="board-rank ${r.rank === 1 ? "top1" : ""}">${r.rank}</span>
        <span class="board-model">${esc(r.model)}${moveTag(mv)}</span>
        <span class="board-score">${r.solved} / ${r.total}</span>
        <div class="board-bar"><div class="board-fill ${cls}" style="width:${Math.round(rate * 100)}%"></div></div>
        <span class="board-rate">${pct(rate)}</span>
      </div>`;
    }).join("");
    return `<div class="board-block">
      <div class="board-head">
        <span class="budget-badge">${budgetLabel(b.budget)}</span>
        <span class="board-meta">${b.rows.length} 个模型</span>
      </div>
      <div class="board-rows">${rows}</div>
    </div>`;
  }).join("");

  if (!animate) return;
  box.querySelectorAll(".board-row").forEach((el) => {
    const before = old.get(el.dataset.key);
    if (!before) return;
    const after = el.getBoundingClientRect();
    const dy = before.top - after.top;
    if (Math.abs(dy) < 2) return;
    el.style.transition = "none";
    el.style.transform = `translateY(${dy}px)`;
    el.classList.add("moved");
    requestAnimationFrame(() => {
      el.style.transition = "transform .5s cubic-bezier(.2,.8,.2,1)";
      el.style.transform = "";
    });
  });
}

/* ---------------- 实时调用（思考 / token） ---------------- */

function renderLive(force = false) {
  const rows = state.liveRows || [];
  $("liveTabCount").textContent = rows.length ? ` ${rows.length}` : "";
  $("liveEmpty").hidden = rows.length > 0;

  if ($("livePane").hidden) return;
  const sig = rows.map((r) =>
    `${r.key}:${r.reasoning_chars}:${r.content_chars}:${r.phase}:${r.est_output_tokens}`
  ).join("|");
  if (!force && sig === state.liveSig) return;
  state.liveSig = sig;

  const box = $("liveBlocks");
  if (!rows.length) { box.innerHTML = ""; return; }

  const sorted = [...rows].sort((a, b) =>
    (a.q_index - b.q_index) || (a.budget - b.budget) || a.model.localeCompare(b.model));

  box.innerHTML = sorted.map((r) => {
    const phase = PHASE_LABEL[r.phase] || r.phase || "";
    const meta = [
      r.reasoning_chars ? `思考 ${nf(r.reasoning_chars)} 字` : "",
      `输出 ${nf(r.content_chars)} 字`,
      `≈ ${nf(r.est_output_tokens)} token`,
      `${Math.round(Number(r.elapsed) || 0)}s`,
      `第 ${r.attempt || 1} 次尝试`,
    ].filter(Boolean).join(" · ");
    const reasoning = r.reasoning
      ? `<div class="live-block">
          <span class="live-label">思考过程</span>
          <pre class="live-reasoning">${esc(r.reasoning)}</pre>
        </div>` : "";
    const content = r.content
      ? `<div class="live-block">
          <span class="live-label">输出</span>
          <pre class="live-content">${esc(r.content)}</pre>
        </div>` : "";
    return `<div class="live-card" data-key="${esc(r.key)}">
      <div class="live-head">
        <span class="live-model">${esc(r.model)}</span>
        <span class="budget-badge">${budgetShort(r.budget)}</span>
        <span class="live-q">第 ${r.q_index} 题 · ${esc((r.numbers || []).join(" "))} → ${esc(r.target)}</span>
        <span class="live-phase ${esc(r.phase || "")}">${esc(phase)}</span>
      </div>
      <div class="live-meta">${esc(meta)}</div>
      ${reasoning}${content}
    </div>`;
  }).join("");

  // 思考/输出都只看最新的尾巴，渲染后滚到底部
  box.querySelectorAll("pre").forEach((pre) => { pre.scrollTop = pre.scrollHeight; });
}

/* ---------------- 汇总 ---------------- */

function renderSummary(blocks) {
  const wrap = $("summaryBlocks");
  const hasRows = Array.isArray(blocks) && blocks.some((b) => b.rows?.length);
  $("summaryEmpty").hidden = hasRows;

  const unranked = (blocks || []).flatMap(b => (b.unranked || []).map(r =>
    `<p class="excluded-note">${budgetLabel(b.budget)} · ${esc(r.model)} 未排名（${esc(r.reason)}）。已答 ${r.completed} 题，调用失败 ${r.errors} 次，中断 ${r.aborted} 次，消耗 ${nf(r.all_tokens)} token。</p>`)).join("");
  const excluded = state.lastConfig?.excluded_models || [];
  const exNote = excluded.length
    ? `<p class="excluded-note">本次已剔除 ${excluded.length} 个不满足对比条件的模型：${
        excluded.map((s) => `${esc(s.model)}（${esc(s.reason)}）`).join("；")}</p>`
    : "";
  if (!hasRows) { wrap.innerHTML = exNote + unranked; $("summaryEmpty").hidden = !!unranked; return; }

  wrap.innerHTML = exNote + unranked + blocks.map((b) => {
    if (!b.rows?.length) return "";
    const rows = b.rows.map((r) => {
      const rate = Number(r.rate) || 0;
      const cls = rate >= 0.8 ? "" : rate >= 0.4 ? "low" : "zero";
      const rankCls = r.rank === 1 ? "top1" : r.rank === 2 ? "top2" : r.rank === 3 ? "top3" : "";
      return `<tr>
        <td><span class="rank ${rankCls}">${r.rank}</span></td>
        <td class="model-cell">${esc(r.model)}${moveTag(state.roundMoves[`${b.budget}|${r.model}`] || 0)}</td>
        <td class="score">${r.solved} / ${r.total}<span class="token-sub">全部 ${r.all_solved} / ${r.completed}</span></td>
        <td class="rate-cell">
          <div class="rate-wrap">
            <div class="rate-bar"><div class="rate-fill ${cls}" style="width:${Math.round(rate * 100)}%"></div></div>
            <span class="rate-num">${pct(rate)}</span>
          </div>
        </td>
        <td class="score">${(Number(r.avg_attempts) || 0).toFixed(1)}</td>
        <td><span class="token-main">${nf(r.tokens)}</span>
          <span class="token-sub">出 ${nf(r.completion_tokens)}，思 ${nf(r.reasoning_tokens)}</span><span class="token-sub">全部 ${nf(r.all_tokens)}</span></td>
        <td class="score">${(Number(r.efficiency) || 0).toFixed(2)}</td>
        <td class="${r.truncated ? "num-warn" : "num-muted"}">${r.truncated || 0}</td>
        <td class="${r.overrun ? "num-warn" : "num-muted"}">${r.overrun || 0}</td>
        <td class="${r.format ? "num-warn" : "num-muted"}">${r.format || 0}</td>
        <td class="${r.wrong ? "num-bad" : "num-muted"}">${r.wrong || 0}</td>
        <td class="${r.errors ? "num-bad" : "num-muted"}">${r.errors || 0}</td>
        <td class="${r.aborted ? "num-warn" : "num-muted"}">${r.aborted || 0}</td>
      </tr>`;
    }).join("");

    return `<div class="summary-block">
      <div class="summary-head">
        <span class="budget-badge">${budgetLabel(b.budget)}</span>
        <span class="budget-meta">${b.rows.length} 个模型，${b.rows[0]?.total || 0} 道共同题</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>#</th><th>模型</th><th>解题</th><th>通过率</th><th>平均尝试</th>
            <th>共同题 token</th><th>效率</th><th>截断</th><th>超预算</th><th>格式</th><th>答错</th><th>失败</th><th>中断</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      <p class="hint-line">只按同档模型共同作答的题目排名，通过率相同并列。效率为每千输出 token 解出的题数。全部成绩、全部消耗、调用失败和中断按完整记录统计。</p>
    </div>`;
  }).join("");
}

/* ---------------- 逐题 ---------------- */

function renderDetail() {
  if (!state.dirtyDetail && state.detailCount === state.results.length) return;
  state.dirtyDetail = false;
  state.detailCount = state.results.length;

  const wrap = $("detailBlocks");
  $("detailEmpty").hidden = state.results.length > 0;
  if (!state.results.length) { wrap.innerHTML = ""; return; }

  const groups = new Map();
  for (const r of state.results) {
    if (!groups.has(r.q_index)) groups.set(r.q_index, []);
    groups.get(r.q_index).push(r);
  }

  const blocks = [...groups.entries()].sort((a, b) => a[0] - b[0]).map(([qi, rows]) => {
    rows.sort((a, b) => a.budget - b.budget || a.model.localeCompare(b.model));
    const q = rows[0];
    const body = rows.map((r) => {
      let expr;
      if (r.status === "error") {
        expr = `<span class="d-error" title="${esc(r.error || "")}">${esc((r.error || "调用失败").slice(0, 70))}</span>`;
      } else if (r.status === "aborted") {
        expr = `<span class="d-error" title="${esc(r.error || "")}">${esc(r.error || "已手动中断")}</span>`;
      } else if (r.status === "format") {
        expr = `<span class="d-error">${esc(r.reply_preview || "未抽取到合法算式")}</span>`;
      } else {
        expr = `<span class="d-expr">${esc(r.expr || "—")}</span>`;
        if (r.status === "truncated") expr += ` <span class="badge truncated">截断</span>`;
        if (r.budget_exceeded || r.status === "overrun") {
          expr += ` <span class="badge overrun" title="单次输出 ${nf(r.answer_completion_tokens)} token，超过预算 ${r.budget}：判负">超预算</span>`;
        }
      }
      const degraded = r.degraded?.length
        ? ` <span class="badge error" title="这些参数被接口拒绝并自动降级：${esc(r.degraded.join(", "))}">参数降级</span>` : "";
      return `<tr>
        <td><span class="budget-badge">${budgetShort(r.budget)}</span></td>
        <td class="model-cell">${esc(r.model)}</td>
        <td><span class="badge ${r.status}">${RESULT_LABEL[r.status] || r.status}</span>${degraded}</td>
        <td>${expr}<span class="token-sub">${["数学","格式","预算"].map((label,i) => {
          const v = [r.math_ok,r.format_ok,r.budget_ok][i];
          return label + (v == null ? " —" : v ? " ✓" : " ×");
        }).join("　")}</span></td>
        <td class="score">${r.attempts}</td>
        <td class="token-main">${nf(r.tokens)}</td>
        <td class="num-muted">${esc(r.finish_reason || "—")}</td>
      </tr>`;
    }).join("");

    return `<div class="q-card">
      <div class="q-head">
        <span class="q-index">第 ${qi} 题</span>
        <span class="q-expr">${esc(q.numbers.join(" "))} → ${esc(q.target)}</span>
        <span class="q-note">${esc(q.note || "")}</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>预算</th><th>模型</th><th>状态</th><th>算式 / 回复</th>
            <th>尝试</th><th>token</th><th>结束原因</th>
          </tr></thead>
          <tbody>${body}</tbody>
        </table>
      </div>
    </div>`;
  }).join("");

  wrap.innerHTML = blocks;
}

/* ---------------- 事件 ---------------- */

function appendEvent(msg, cls = "", ts = null) {
  const log = $("eventLog");
  const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  const line = document.createElement("div");
  line.className = `event-line ${cls}`;
  line.innerHTML = `<span class="event-time">${fmtTime(ts || Date.now() / 1000)}</span>
    <span class="event-msg">${esc(msg)}</span>`;
  log.appendChild(line);
  state.eventCount += 1;
  if (nearBottom) log.scrollTop = log.scrollHeight;
}

/* ---------------- 标签页 ---------------- */

function bindTabs() {
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      for (const name of ["summary", "detail", "live", "events", "history"]) {
        $(`${name}Pane`).hidden = name !== tab.dataset.tab;
      }
      if (tab.dataset.tab === "history") loadHistory();
      if (tab.dataset.tab === "detail") {
        state.dirtyDetail = true;
        renderDetail();
      }
      if (tab.dataset.tab === "live") {
        state.liveSig = "";
        renderLive(true);
      }
    });
  });
}

/* ---------------- 导出 ---------------- */

async function exportRun() {
  if (!state.runId) return;
  try {
    const res = await fetch(`/api/export?run_id=${encodeURIComponent(state.runId)}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "导出失败");
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `probe_${state.runId}.json`;
    a.click();
    URL.revokeObjectURL(url);
  } catch (e) {
    toast(e.message, true);
  }
}

/* ---------------- 接管已有运行 ---------------- */

async function resumeCurrent() {
  try {
    const res = await fetch("/api/status?since=0");
    const data = await res.json();
    if (!data.run_id || data.status === "idle") return;
    state.runId = data.run_id;
    state.next = 0;
    renderStatus();
    poll();
    toast("已接管当前运行");
  } catch (e) { /* ignore */ }
}

window.addEventListener("DOMContentLoaded", init);
