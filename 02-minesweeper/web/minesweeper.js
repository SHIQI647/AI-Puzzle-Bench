/* 扫雷推理 · 模型评测前端（无框架） */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const S = {
  config: null,
  questions: [],
  qmap: {},
  runId: null,
  since: 0,
  timer: null,
  results: [],
  summary: [],
  events: [],
  activeTab: "summary",
  historyRuns: [],
  historyDetail: null,
  detailSig: "",
  summarySig: "",
};

const STATUS_ZH = {
  ok: "通过",
  wrong: "答错",
  format: "格式错误",
  truncated: "截断",
  overrun: "超预算",
  error: "调用失败",
  aborted: "中断",
};

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function pct(v) {
  return v === null || v === undefined ? "-" : `${Math.round(v * 100)}%`;
}

function badge(status) {
  return `<span class="badge ${esc(status)}">${esc(STATUS_ZH[status] || status)}</span>`;
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  let data;
  try {
    data = await res.json();
  } catch (e) {
    data = { error: `响应不是 JSON（HTTP ${res.status}）` };
  }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function showError(msg) {
  $("#startError").textContent = msg || "";
}

/* ------------------------------------------------------------ 初始化 */

async function init() {
  try {
    S.config = await api("/api/config");
    renderModels(S.config.models || []);
    renderPresets(S.config.presets || []);
    $("#systemPrompt").textContent = S.config.system_prompt || "";
    applyDefaults(S.config.defaults || {});
    bind();
    await loadHistoryList();
  } catch (e) {
    showError(`初始化失败：${e.message}`);
  }
}

function applyDefaults(d) {
  if (d.preset) {
    const select = $("#preset");
    if ([...select.options].some((o) => o.value === d.preset)) select.value = d.preset;
  }
  if (d.budgets !== undefined) $("#budgets").value = d.budgets;
  if (d.temperature !== undefined) $("#temperature").value = d.temperature;
  if (d.thinking) $("#thinking").value = d.thinking;
  if (d.effort) $("#effort").value = d.effort;
  if (d.workers !== undefined) $("#workers").value = d.workers;
  if (d.timeout !== undefined) $("#timeout").value = d.timeout;
  updatePresetNote();
}

function renderModels(models) {
  const box = $("#modelChips");
  box.innerHTML = "";
  if (!models.length) {
    box.innerHTML = "<p class='hint'>.env 里没有模型，请先配置 LLM_MODELS。</p>";
  }
  for (const model of models) {
    const label = document.createElement("label");
    label.className = "chip checked";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.value = model;
    cb.checked = true;
    cb.addEventListener("change", () => {
      label.classList.toggle("checked", cb.checked);
      updateModelCount();
    });
    label.appendChild(cb);
    label.appendChild(document.createTextNode(model));
    box.appendChild(label);
  }
  updateModelCount();
}

function updateModelCount() {
  const all = $$("#modelChips input[type=checkbox]");
  const checked = all.filter((cb) => cb.checked).length;
  $("#modelCount").textContent = `${checked} / ${all.length}`;
}

function selectedModels() {
  return $$("#modelChips input[type=checkbox]")
    .filter((cb) => cb.checked).map((cb) => cb.value);
}

function renderPresets(presets) {
  const select = $("#preset");
  select.innerHTML = "";
  for (const p of presets) {
    const opt = document.createElement("option");
    opt.value = p.key;
    opt.textContent = p.label || `${p.key}（${p.count} 题）`;
    opt.dataset.note = p.note || "";
    opt.dataset.count = p.count;
    select.appendChild(opt);
  }
  updatePresetNote();
}

function updatePresetNote() {
  const select = $("#preset");
  const opt = select.selectedOptions[0];
  $("#presetNote").textContent = opt ? (opt.dataset.note || "") : "";
  const limit = $("#limit");
  if (opt) limit.max = opt.dataset.count;
}

function bind() {
  $("#startBtn").addEventListener("click", startRun);
  $("#stopBtn").addEventListener("click", stopRun);
  $("#selectAll").addEventListener("click", () => {
    $$("#modelChips input").forEach((cb) => {
      cb.checked = true;
      cb.closest(".chip").classList.add("checked");
    });
    updateModelCount();
  });
  $("#selectNone").addEventListener("click", () => {
    $$("#modelChips input").forEach((cb) => {
      cb.checked = false;
      cb.closest(".chip").classList.remove("checked");
    });
    updateModelCount();
  });
  $$(".quick button").forEach((btn) => {
    btn.addEventListener("click", () => { $("#budgets").value = btn.dataset.budget; });
  });
  $("#preset").addEventListener("change", updatePresetNote);
  $$(".tab").forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });
  $("#exportBtn").addEventListener("click", exportRun);
  $("#historyLoad").addEventListener("click", () => {
    const id = $("#historyRun").value;
    if (id) loadHistory(id);
  });
  $("#historyRun").addEventListener("change", () => {
    const id = $("#historyRun").value;
    if (id) loadHistory(id);
  });
}

/* ------------------------------------------------------------ 运行 */

function collectPayload() {
  return {
    models: selectedModels(),
    preset: $("#preset").value,
    budgets: $("#budgets").value.trim(),
    temperature: parseFloat($("#temperature").value),
    thinking: $("#thinking").value,
    effort: $("#effort").value,
    workers: parseInt($("#workers").value, 10),
    timeout: parseInt($("#timeout").value, 10),
    limit: $("#limit").value.trim(),
  };
}

async function startRun() {
  showError("");
  const payload = collectPayload();
  if (!payload.models.length) return showError("至少选择一个模型");
  $("#startBtn").disabled = true;
  $("#stopBtn").disabled = false;
  $("#exportBtn").disabled = true;
  S.results = [];
  S.summary = [];
  S.events = [];
  S.since = 0;
  S.runId = null;
  S.detailSig = "";
  S.summarySig = "";
  $("#summaryBlocks").innerHTML = "";
  $("#detailBlocks").innerHTML = "";
  $("#eventLog").innerHTML = "";
  $("#historySummary").innerHTML = "";
  $("#summaryEmpty").hidden = false;
  $("#detailEmpty").hidden = false;
  switchTab("summary");
  setStatus("running");
  try {
    const res = await api("/api/start", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    S.runId = res.run_id;
    $("#exportBtn").disabled = false;
    await loadQuestions(payload.preset);
    if (res.excluded_models && res.excluded_models.length) {
      for (const item of res.excluded_models) {
        addEvent({ type: "excluded", model: item.model, reason: item.reason });
      }
    }
    poll();
  } catch (e) {
    showError(e.message);
    $("#startBtn").disabled = false;
    $("#stopBtn").disabled = true;
    setStatus("idle");
  }
}

async function loadQuestions(preset) {
  try {
    const data = await api(`/api/questions?preset=${encodeURIComponent(preset)}`);
    S.questions = data.questions || [];
    S.qmap = {};
    for (const q of S.questions) S.qmap[q.qid] = q;
  } catch (e) {
    S.questions = [];
    S.qmap = {};
    addEvent({ type: "log", level: "warn", msg: `题面加载失败：${e.message}` });
  }
}

async function stopRun() {
  try {
    await api("/api/stop", {
      method: "POST",
      body: JSON.stringify({ run_id: S.runId }),
    });
    $("#stopBtn").disabled = true;
    addEvent({ type: "log", level: "warn", msg: "已请求停止：当前请求完成后结束" });
    renderEvents();
  } catch (e) {
    showError(e.message);
  }
}

async function poll() {
  if (!S.runId) return;
  clearTimeout(S.timer);
  try {
    const status = await api(
      `/api/status?run_id=${encodeURIComponent(S.runId)}&since=${S.since}`);
    if (status.status === "idle") {
      setStatus("idle");
      $("#startBtn").disabled = false;
      $("#stopBtn").disabled = true;
      return;
    }
    S.since = status.next || S.since;
    for (const ev of status.events || []) handleEvent(ev);
    if (status.summary) S.summary = status.summary;
    updateProgress(status);
    renderSummary();
    if (S.activeTab === "detail") renderDetail();
    renderEvents();
    if (status.status === "finished" || status.status === "stopped") {
      setStatus(status.status);
      $("#startBtn").disabled = false;
      $("#stopBtn").disabled = true;
      await loadHistoryList();
      return;
    }
    setStatus(status.status === "stopping" ? "stopping" : "running");
    S.timer = setTimeout(poll, 700);
  } catch (e) {
    addEvent({ type: "log", level: "error", msg: `状态轮询失败：${e.message}` });
    renderEvents();
    S.timer = setTimeout(poll, 1500);
  }
}

function handleEvent(ev) {
  S.events.push(ev);
  if (S.events.length > 600) S.events = S.events.slice(-600);
  if (ev.type === "result" && ev.result) {
    S.results.push(ev.result);
  } else if (ev.type === "round" && ev.summary) {
    S.summary = ev.summary;
  } else if (ev.type === "excluded") {
    addEvent({
      type: "log", level: "warn",
      msg: `${ev.model} 不参与对比：${ev.reason}`,
    });
  }
}

function addEvent(ev) {
  S.events.push(ev);
  if (S.events.length > 600) S.events = S.events.slice(-600);
  renderEvents();
}

/* ------------------------------------------------------------ 进度与状态 */

function setStatus(status) {
  const pill = $("#statusPill");
  const labels = {
    idle: "未运行", running: "运行中", stopping: "停止中",
    finished: "已完成", stopped: "已停止",
  };
  pill.className = `pill ${status}`;
  pill.textContent = labels[status] || status;
}

function updateProgress(status) {
  const done = status.done || 0;
  const total = status.total || 0;
  const fill = total ? Math.min(100, (done / total) * 100) : 0;
  $("#progressFill").style.width = `${fill}%`;
  const label = {
    running: "运行中", stopping: "停止中", finished: "已完成", stopped: "已停止",
  }[status.status] || "等待开始";
  $("#progressText").textContent = `${label}　${done} / ${total}`;
  $("#progressSub").textContent = status.rounds_total
    ? `第 ${status.round} / ${status.rounds_total} 轮` : "";
  const tokens = (status.totals && status.totals.tokens) || 0;
  $("#tokenText").textContent = `${tokens} token`;

  const banner = $("#roundBanner");
  if (status.round_question) {
    const q = status.round_question;
    banner.hidden = false;
    $("#roundBadge").textContent = `第 ${status.round}/${status.rounds_total} 轮`;
    $("#roundQuestion").textContent =
      `${q.qid} · ${q.difficulty || ""} · ${q.rows}×${q.cols}`;
    const counts = q.counts || {};
    $("#roundState").textContent =
      `S${counts.S || 0} / M${counts.M || 0} / ?${counts["?"] || 0}`;
  } else {
    banner.hidden = true;
  }
}

/* ------------------------------------------------------------ 汇总 */

function summaryHtml(summary) {
  if (!summary || !summary.length || !summary.some((b) => (b.rows || []).length)) {
    return "<p class='empty'>还没有可排名的结果。</p>";
  }
  const parts = [];
  for (const block of summary) {
    const label = block.unlimited ? "不限" : block.budget;
    parts.push(`<h3>max_tokens = ${esc(label)}</h3>`);
    if (!block.rows || !block.rows.length) {
      parts.push("<p class='muted'>没有可排名的模型。</p>");
    } else {
      const rows = block.rows.map((row) => {
        const diffs = Object.entries(row.per_difficulty || {})
          .map(([k, v]) => `${esc(k)} ${pct(v.rate)}`).join(" ");
        const cats = ((row.categories || {}).by_true) || {};
        const catText = ["S", "M", "?"]
          .filter((c) => cats[c])
          .map((c) => `${esc(c)} ${cats[c].correct}/${cats[c].total}`).join(" ");
        const fails = `答错${row.wrong || 0} 格式${row.format || 0} ` +
          `截断${row.truncated || 0} 超预算${row.overrun || 0}`;
        return `<tr>
          <td class="num">${row.rank}</td>
          <td class="model">${esc(row.model)}</td>
          <td class="num">${row.solved}/${row.total}</td>
          <td class="num">${pct(row.rate)}</td>
          <td class="num">${row.tokens}</td>
          <td class="num">${Math.round(row.avg_tokens || 0)}</td>
          <td class="num">${row.errors || 0}</td>
          <td class="small">${fails}</td>
          <td class="small">${diffs}</td>
          <td class="small">${catText}</td>
          <td class="num">${(row.categories || {}).false_safe ?? "-"}</td>
          <td class="num">${(row.categories || {}).ambiguous_as_safe ?? "-"}</td>
        </tr>`;
      }).join("");
      parts.push(`<table><thead><tr>
        <th>#</th><th>模型</th><th>整题通过</th><th>正确率</th>
        <th>总 token</th><th>平均 token</th><th>调用错误</th>
        <th>失败原因</th><th>按难度</th><th>分类命中 S/M/?</th>
        <th>误判安全</th><th>不确定→S</th>
      </tr></thead><tbody>${rows}</tbody></table>`);
    }
    if (block.unranked && block.unranked.length) {
      parts.push("<p class='muted small'>未排名：" +
        block.unranked.map((r) => `${esc(r.model)}（${esc(r.reason)}）`).join("；") +
        "</p>");
    }
  }
  return parts.join("");
}

function renderSummary(force = false) {
  const sig = JSON.stringify(S.summary);
  if (!force && sig === S.summarySig) return;
  S.summarySig = sig;
  const box = $("#summaryBlocks");
  const hasRows = !!(S.summary && S.summary.some(
    (b) => (b.rows && b.rows.length)
      || (b.unranked && b.unranked.length)));
  box.innerHTML = hasRows ? summaryHtml(S.summary) : "";
  $("#summaryEmpty").hidden = hasRows;
}

function historyDetailHtml(data) {
  const summary = data.summary || [];
  const results = data.results || [];
  const parts = [];
  // 预算曲线：同一模型在不同 max_tokens 下的正确率
  if (summary.length > 1) {
    const labels = summary.map((b) => b.unlimited ? "不限" : b.budget);
    const models = [...new Set(summary.flatMap(
      (b) => (b.rows || []).map((r) => r.model)))];
    const rows = models.map((model) => {
      const cells = summary.map((b) => {
        const row = (b.rows || []).find((r) => r.model === model);
        return `<td class="num">${row ? pct(row.rate) : "-"}</td>`;
      }).join("");
      return `<tr><td class="model">${esc(model)}</td>${cells}</tr>`;
    }).join("");
    parts.push(`<h3>预算曲线（正确率）</h3>
      <table><thead><tr><th>模型</th>
      ${labels.map((l) => `<th class="num">${esc(l)}</th>`).join("")}
      </tr></thead><tbody>${rows}</tbody></table>`);
  }
  // 逐题热力图
  const byKey = {};
  for (const r of results) {
    byKey[`${r.qid}|${r.model}|${r.budget}`] = r;
  }
  for (const block of summary) {
    const models = (block.rows || []).map((r) => r.model);
    if (!models.length) continue;
    const qids = block.common_questions
      || [...new Set(results.filter((r) => r.budget === block.budget)
        .map((r) => r.qid))];
    if (!qids.length) continue;
    const head = models.map((m) => `<th>${esc(m)}</th>`).join("");
    const rows = qids.map((qid) => {
      const cells = models.map((model) => {
        const r = byKey[`${qid}|${model}|${block.budget}`];
        if (!r) return '<td class="muted">-</td>';
        return `<td class="cell ${esc(r.status)}" title="${esc(r.detail || "")}">
          ${esc(STATUS_ZH[r.status] || r.status)}
          <span class="tok">${r.tokens || 0}t</span></td>`;
      }).join("");
      return `<tr><th>${esc(qid)}</th>${cells}</tr>`;
    }).join("");
    const label = block.unlimited ? "不限" : block.budget;
    parts.push(`<h3>逐题热力图 · max_tokens = ${esc(label)}</h3>
      <div class="matrix-wrap"><table class="matrix"><thead><tr>
      <th>题目</th>${head}</tr></thead><tbody>${rows}</tbody></table></div>`);
  }
  return parts.join("");
}

function renderHistorySummary() {
  const data = S.historyDetail;
  const box = $("#historySummary");
  if (!data) { box.innerHTML = ""; return; }
  const cfg = data.config || {};
  const totals = data.totals || {};
  box.innerHTML = `
    <div class="kpis">
      <div class="kpi"><b>${esc(data.status || "-")}</b><span>状态</span></div>
      <div class="kpi"><b>${totals.solved || 0}/${totals.total || 0}</b><span>整题通过</span></div>
      <div class="kpi"><b>${totals.tokens || 0}</b><span>总 token</span></div>
      <div class="kpi"><b>${esc(cfg.preset || "-")}</b><span>题集</span></div>
      <div class="kpi"><b>${esc(cfg.question_count || "-")}</b><span>题量</span></div>
    </div>
    <p class="muted small">模型：${esc((cfg.models || []).join(", "))}</p>
    ${summaryHtml(data.summary || [])}
    ${historyDetailHtml(data)}`;
  $("#historyNote").textContent = `run ${data.run_id}`;
}

/* ------------------------------------------------------------ 逐题 */

function stateAnswer(state) {
  return (state && state.answer) ? state.answer.join(" ") : "";
}

function boardTable(state, parsed) {
  if (!state || !state.cells) return "";
  const coords = (state.coordinates || []).map((p) => `${p[0]},${p[1]}`);
  const idx = {};
  coords.forEach((key, i) => { idx[key] = i; });
  const answer = state.answer || [];
  const rows = [];
  for (let r = 0; r < state.rows; r++) {
    const tds = [];
    for (let c = 0; c < state.cols; c++) {
      const v = state.cells[r][c];
      if (v !== null && v !== undefined) {
        tds.push(`<td class="clue">${esc(v)}</td>`);
        continue;
      }
      if (!parsed) {
        tds.push('<td class="pending">?</td>');
        continue;
      }
      const i = idx[`${r},${c}`];
      const got = parsed[i];
      const want = answer[i];
      const cls = got === want ? "correct" : "wrong";
      tds.push(`<td class="${cls}" title="应为 ${esc(want)}">${esc(got)}</td>`);
    }
    rows.push(`<tr>${tds.join("")}</tr>`);
  }
  return `<table class="board-table"><tbody>${rows.join("")}</tbody></table>`;
}

function clueTable(state) {
  if (!state || !state.cells) return "";
  const rows = [];
  for (let r = 0; r < state.rows; r++) {
    for (let c = 0; c < state.cols; c++) {
      const value = state.cells[r][c];
      if (value === null || value === undefined) continue;
      const adj = [];
      for (let dr = -1; dr <= 1; dr++) {
        for (let dc = -1; dc <= 1; dc++) {
          if (!dr && !dc) continue;
          const nr = r + dr, nc = c + dc;
          if (nr < 0 || nr >= state.rows || nc < 0 || nc >= state.cols) continue;
          if (state.cells[nr][nc] === null) adj.push(`(${nr + 1},${nc + 1})`);
        }
      }
      rows.push(`<tr><td>(${r + 1},${c + 1})</td><td>${esc(value)}</td>
        <td>${esc(adj.join(" ") || "无")}</td></tr>`);
    }
  }
  return `<details><summary>查看判分依据：每条可见数字约束了哪些问号格</summary>
    <table><thead><tr><th>线索格</th><th>数字</th><th>相邻问号格</th>
    </tr></thead><tbody>${rows.join("")}</tbody></table></details>`;
}

function renderDetail(force = false) {
  const sig = `${S.results.length}|${S.activeTab}`;
  if (!force && sig === S.detailSig) return;
  S.detailSig = sig;

  const byQid = {};
  for (const r of S.results) {
    if (!byQid[r.qid]) byQid[r.qid] = [];
    byQid[r.qid].push(r);
  }
  const qids = [];
  for (const q of S.questions) qids.push(q.qid);
  for (const qid of Object.keys(byQid)) {
    if (!qids.includes(qid)) qids.push(qid);
  }
  const box = $("#detailBlocks");
  if (!qids.length) {
    box.innerHTML = "";
    $("#detailEmpty").hidden = false;
    return;
  }
  $("#detailEmpty").hidden = true;

  box.innerHTML = qids.map((qid, n) => {
    const q = S.qmap[qid];
    const results = byQid[qid] || [];
    const state = (q && q.state) || (results[0] && results[0].state);
    if (!state) {
      return `<section class="question"><h3>${n + 1}. ${esc(qid)}</h3>
        <p class="muted">等待题面...</p></section>`;
    }
    const coords = (state.coordinates || [])
      .map((p) => `(${p[0] + 1},${p[1] + 1})`).join(" ");
    const rows = results
      .slice().sort((a, b) => (a.model + a.budget).localeCompare(b.model + b.budget))
      .map((r) => {
        const m = r.metrics || {};
        const cats = m.by_true || {};
        const catText = ["S", "M", "?"].filter((c) => cats[c])
          .map((c) => `${c} ${cats[c].correct}/${cats[c].total}`).join(" ");
        return `<tr>
          <td>${esc(r.model)}</td>
          <td class="num">${esc(r.unlimited ? "不限" : r.budget)}</td>
          <td>${badge(r.status)}</td>
          <td><code>${esc(r.answer || "(空)")}</code></td>
          <td class="small">${esc(r.detail || "")}</td>
          <td class="small">${catText}</td>
          <td class="num">${m.false_safe ?? "-"}</td>
          <td class="num">${r.tokens || 0}</td>
        </tr>`;
      }).join("");
    const minis = results.filter((r) => r.parsed !== null && r.parsed !== undefined)
      .map((r) => `<div class="mini">
        <div class="mini-head">${esc(r.model)}
          <span class="muted">max_tokens=${esc(r.unlimited ? "不限" : r.budget)}</span>
          ${badge(r.status)}</div>
        ${boardTable(state, r.parsed)}
      </div>`).join("");
    return `<section class="question">
      <h3>${n + 1}. ${esc(qid)}</h3>
      <p class="meta">${esc(q && q.difficulty || "")} ·
        ${state.rows}×${state.cols} ·
        S${(state.counts || {}).S || 0} / M${(state.counts || {}).M || 0} /
        ?${(state.counts || {})["?"] || 0}</p>
      <div class="q-body">
        ${boardTable(state, null)}
        <div>
          <p><b>标准答案：</b><code>${esc(stateAnswer(state))}</code></p>
          <p class="small muted">问号格顺序：${esc(coords)}</p>
        </div>
      </div>
      ${clueTable(state)}
      ${results.length ? `<table><thead><tr>
        <th>模型</th><th>预算</th><th>状态</th><th>回答</th>
        <th>判分说明</th><th>分类命中</th><th>误判安全</th><th>token</th>
      </tr></thead><tbody>${rows}</tbody></table>` :
        '<p class="muted small">等待本轮结果...</p>'}
      ${minis ? `<h4>各模型分类盘面（错误格标红）</h4>
        <div class="mini-boards">${minis}</div>` : ""}
    </section>`;
  }).join("");
}

/* ------------------------------------------------------------ 事件 */

function renderEvents() {
  const box = $("#eventLog");
  const items = S.events.slice(-300).map((ev) => {
    let cls = "event";
    if (ev.level === "warn") cls += " warn";
    if (ev.level === "error") cls += " error";
    const ts = ev.ts ? new Date(ev.ts * 1000).toLocaleTimeString() : "";
    let text = "";
    if (ev.type === "log") text = ev.msg || "";
    else if (ev.type === "result") {
      const r = ev.result;
      text = `结果：${r.model} · max_tokens=${r.unlimited ? "不限" : r.budget} · ` +
        `${r.qid} · ${STATUS_ZH[r.status] || r.status} · ${r.tokens || 0}t`;
    } else if (ev.type === "round_start") {
      text = `第 ${ev.round}/${ev.rounds_total} 轮开始：${ev.qid}`;
    } else if (ev.type === "round") {
      text = `第 ${ev.round}/${ev.rounds_total} 轮完成，排名已更新`;
    } else if (ev.type === "excluded") {
      text = `剔除 ${ev.model}：${ev.reason}`;
      cls += " warn";
    } else if (ev.type === "finish") {
      text = `运行结束：${ev.status}`;
    } else {
      text = ev.msg || ev.type;
    }
    return `<div class="${cls}"><span class="ts">${esc(ts)}</span>${esc(text)}</div>`;
  });
  box.innerHTML = items.join("") || '<p class="empty">暂无事件。</p>';
  box.scrollTop = box.scrollHeight;
}

/* ------------------------------------------------------------ 历史 */

async function loadHistoryList() {
  try {
    const data = await api("/api/history");
    S.historyRuns = data.runs || [];
    const select = $("#historyRun");
    const current = select.value;
    select.innerHTML = "";
    for (const run of S.historyRuns) {
      const opt = document.createElement("option");
      opt.value = run.run_id;
      const when = new Date((run.mtime || 0) * 1000).toLocaleString();
      opt.textContent = `${when} · ${run.preset || "?"} · ${run.run_id} · ` +
        `${(run.totals || {}).solved || 0}/${(run.totals || {}).total || 0}`;
      select.appendChild(opt);
    }
    if (current && [...select.options].some((o) => o.value === current)) {
      select.value = current;
    }
    $("#historyNote").textContent = S.historyRuns.length
      ? `共 ${S.historyRuns.length} 个批次` : "还没有历史批次";
  } catch (e) {
    $("#historyNote").textContent = `历史加载失败：${e.message}`;
  }
}

async function loadHistory(runId) {
  try {
    $("#historyNote").textContent = "载入中...";
    S.historyDetail = await api(
      `/api/history?run_id=${encodeURIComponent(runId)}`);
    renderHistorySummary();
  } catch (e) {
    $("#historyNote").textContent = `载入失败：${e.message}`;
  }
}

/* ------------------------------------------------------------ 标签页 / 导出 */

function switchTab(tab) {
  S.activeTab = tab;
  $$(".tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tab);
  });
  const panes = {
    summary: "#summaryPane", detail: "#detailPane",
    events: "#eventsPane", history: "#historyPane",
  };
  for (const [key, sel] of Object.entries(panes)) {
    $(sel).hidden = key !== tab;
  }
  if (tab === "summary") renderSummary(true);
  if (tab === "detail") renderDetail(true);
  if (tab === "events") renderEvents();
  if (tab === "history") {
    if (!S.historyRuns.length) {
      loadHistoryList().then(() => {
        const id = $("#historyRun").value;
        if (id) loadHistory(id);
      });
    } else {
      const id = $("#historyRun").value;
      if (id && (!S.historyDetail || S.historyDetail.run_id !== id)) {
        loadHistory(id);
      }
    }
  }
}

function exportRun() {
  const runId = S.runId || $("#historyRun").value;
  if (!runId) return showError("还没有可导出的批次");
  window.open(`/api/export?run_id=${encodeURIComponent(runId)}`, "_blank");
}

init();