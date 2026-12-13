/* 只读快测分析。图表使用原生 SVG，与运行中的事件轮询相互独立。 */
const historyPanel = (() => {
  const run = $("historyRun"), budget = $("historyBudget");
  const note = $("historyNote"), charts = $("historyCharts");
  const states = ["ok", "wrong", "format", "overrun", "truncated", "error", "aborted"];
  const marks = ["✓", "×", "格", "超", "截", "!", "停"];
  let data, revision = 0, focusModel = "";
  const date = id => id.slice(4, 19).replace(/(....)(..)(..)_(..)(..)(..)/, "$1-$2-$3 $4:$5:$6");
  const legend = codes => '<div class="h-legend">' + codes.map(s =>
    '<span><i class="h-' + s + '">' + marks[states.indexOf(s)] + '</i>' + RESULT_LABEL[s] + '</span>').join("") + '</div>';

  async function read(url) {
    const r = await fetch(url);
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || "读取失败");
    return d;
  }

  async function load(list = true) {
    const ticket = ++revision;
    note.textContent = "正在读取本地报告…";
    charts.replaceChildren();
    data = null;
    budget.replaceChildren();
    try {
      if (list) {
        const {runs} = await read("/api/history");
        if (revision !== ticket) return;
        const old = run.value;
        run.replaceChildren(...runs.map(r => new Option(
          date(r.id) + " · " + r.preset + " · " + r.models + " 模型" +
          (r.status === "stopped" ? " · 已停止" : ""), r.id)));
        if (runs.some(r => r.id === old)) run.value = old;
      }
      if (!run.value) {
        note.textContent = "还没有可分析的报告。完成一次 Web 快测后刷新此处。";
        return;
      }
      const d = await read("/api/history?run=" + encodeURIComponent(run.value));
      if (revision !== ticket) return;
      data = d;
      budget.replaceChildren(...d.summary.map(b => new Option(budgetShort(b.budget), b.budget)));
      render();
    } catch (err) {
      if (revision === ticket) note.textContent = err.message;
    }
  }

  // 百分比轴固定为 0–100%，避免微小差异被自动缩放放大。
  function plot(points, axis, line = false) {
    if (!points.length) return '<p class="hint-line">没有可比较的数值预算档。</p>';
    const xmax = Math.max(1, ...points.map(p => p.x));
    const xy = p => [line && points.length === 1 ? 198 : 46 + 304 * p.x / xmax, 162 - p.rate * 138];
    const grid = [0,.25,.5,.75,1].map(v => {
      const y = xy({x:0,rate:v})[1];
      return `<path d="M46 ${y}H350"/><text x="38" y="${y+4}" text-anchor="end">${pct(v)}</text>`;
    }).join("");
    const coords = points.map(p => xy(p).join(",")).join(" ");
    const ticks = line && points.length === 1 ?
      '<text x="198" y="183" text-anchor="middle">' + (points[0].x ? nf(points[0].x) : "不限") + '</text>' :
      [0,.5,1].map(v => `<text x="${46+304*v}" y="183" text-anchor="middle">${nf(Math.round(v*xmax))}</text>`).join("");
    const dots = points.map(p => {
      const [x,y] = xy(p);
      return `<circle cx="${x}" cy="${y}" r="${p.highlight?6:4.5}" fill="${p.highlight?'var(--signal)':'var(--measure)'}" tabindex="0" aria-label="${esc(p.title)}"><title>${esc(p.title)}</title></circle>`;
    }).join("");
    return `<svg viewBox="0 0 388 216" role="img" aria-label="${esc(axis)}与通过率">
      ${grid}${ticks}<text x="198" y="207" text-anchor="middle">${axis}</text>
      ${line && points.length>1 ? '<polyline points="'+coords+'"/>' : ""}${dots}</svg>`;
  }

  function render() {
    if (!data) return;
    const b = data.summary.find(x => String(x.budget) === budget.value);
    if (!b) { note.textContent = "该批次没有有效明细。"; return; }
    const records = data.results.filter(r => r.budget === b.budget);
    const qs = [...new Set(records.map(r => r.q_index))].sort((a,b) => a-b);
    const ranked = b.rows.map(r => r.model);
    const models = [...new Set([...ranked,...records.map(r=>r.model)])];
    if (!ranked.includes(focusModel)) focusModel = ranked[0] || "";
    const cfg = data.meta;
    note.textContent = `温度 ${cfg.temperature ?? "默认"} · 思考 ${cfg.effort === "none" || cfg.thinking === "disabled" ? "关闭" : cfg.effort || (cfg.thinking === "enabled" ? "开启" : "默认")} · ${cfg.attempts || 1} 次机会 · ${b.common_questions.length} 道共同题 · 全部消耗 ${nf(records.reduce((s,r)=>s+r.tokens,0))} token` +
      (records.some(r=>r.usage_estimated) ? "（含估算）" : "") +
      (cfg.grading_version ? "" : " · 旧版判题，按新规则重算排名");
    const map = new Map(records.map(r => [r.model+"|"+r.q_index,r]));
    const matrix = models.map((m,i) => {
      const cells = qs.map(q => {
        const r = map.get(m+"|"+q);
        if (!r || !states.includes(r.status)) return "<td>·</td>";
        const label = m+" · 第 "+q+" 题 · "+RESULT_LABEL[r.status];
        return `<td><button class="h-${r.status}" data-cell="${i}|${q}" title="${esc(label)}" aria-label="${esc(label)}">${marks[states.indexOf(r.status)]}</button></td>`;
      }).join("");
      const row = b.rows.find(r => r.model === m);
      return `<tr><th scope="row">${esc(m)}</th>${cells}<td>${row ? row.solved+"/"+row.total : "未排名"}</td></tr>`;
    }).join("");
    const errors = states.slice(1);
    const bars = models.map(m => {
      const counts = errors.map(s=>records.filter(r=>r.model===m && r.status===s).length);
      const sum = counts.reduce((a,b)=>a+b,0);
      const desc = counts.map((n,i)=>n ? RESULT_LABEL[errors[i]]+" "+n : "").filter(Boolean).join("，");
      return `<div class="h-bar" title="${esc(desc)}"><span>${esc(m)}</span><div>${counts.map((n,i)=>n ?
        '<i class="h-'+errors[i]+'" style="width:'+100*n/qs.length+'%">'+n+'</i>' : "").join("")}</div><b>${sum}</b></div>`;
    }).join("");
    charts.innerHTML = `
      <h3>逐题表现</h3>
      <div class="h-scroll"><table class="h-grid"><thead><tr><th>模型</th>${qs.map(q=>'<th class="'+(b.common_questions.includes(q)?"h-common":"")+'">'+q+'</th>').join("")}<th>共同题</th></tr></thead>
      <tbody>${matrix}</tbody></table></div>
      ${b.unranked.map(r=>'<p class="hint-line">'+esc(r.model)+' 未排名（'+esc(r.reason)+'）</p>').join("")}
      ${legend(states)}<p class="hint-line">带下划线的题号参与排名。点选任意格查看题目和回答。</p>
      <div id="hDetail" aria-live="polite"></div>
      ${ranked.length ? '<label class="h-focus">关注模型<select id="hFocus"></select></label><div class="h-plots"><div><h3>预算与通过率</h3><div id="hCurve"></div></div><div><h3>平均消耗与通过率</h3><div id="hScatter"></div></div></div>' : '<p>本档暂无共同作答的题目，暂不比较通过率。</p>'}
      <h3>未通过的原因</h3>
      <p class="hint-line">按本档全部题目统计，每条满宽代表 ${qs.length} 题，右侧为未通过总数。</p>
      ${legend(errors)}${bars}`;
    function inspect(button) {
      if (!button) return;
      charts.querySelector("[aria-pressed=true]")?.removeAttribute("aria-pressed");
      button.setAttribute("aria-pressed","true");
      const [i,q] = button.dataset.cell.split("|");
      const r = map.get(models[i]+"|"+q);
      $("hDetail").textContent = `${r.model} · 第 ${q} 题　${r.numbers.join(" ")} → ${r.target}　${RESULT_LABEL[r.status]} · ${nf(r.tokens)} token　${r.expr || "没有算式"}`;
    }
    charts.querySelector(".h-grid").onclick = e => inspect(e.target.closest("[data-cell]"));
    inspect(charts.querySelector("[data-cell]"));
    if (!ranked.length) return;
    const select = $("hFocus");
    select.replaceChildren(...ranked.map(m=>new Option(m,m)));
    select.value = focusModel;
    function plots() {
      focusModel = select.value;
      const curve = (data.curves[focusModel] || []).sort((x,y)=>x.budget-y.budget);
      const pts = curve.filter(p=>p.budget>0).map(p=>({...p,x:p.budget,
        highlight:p.budget===b.budget,title:p.budget+" · "+pct(p.rate)+" · "+date(p.source)}));
      if (!pts.length && curve.length) {
        pts.push({x:0, rate:curve[0].rate, highlight:true, title:"不限 · "+pct(curve[0].rate)});
      }
      const scatter = b.rows.map(r => ({x:r.avg_tokens,rate:r.rate,highlight:r.model===focusModel,
        title:r.model+" · "+nf(Math.round(r.avg_tokens))+" token · "+pct(r.rate)})).sort((a,b)=>a.highlight-b.highlight);
      $("hCurve").innerHTML = plot(pts,"输出上限（token）",true) +
        (pts.length > 1 ? '<p class="hint-line">同题同设置，优先本批次，其余档取最近一批。不限档单列。</p>' :
          '<p class="hint-line">只有一个可绘制的档位。选择两个以上数值预算测试即可比较趋势。</p>') +
        curve.map(p=>`<div class="h-source">${budgetShort(p.budget)} · ${p.solved}/${p.total} · ${date(p.source)}</div>`).join("");
      $("hScatter").innerHTML = plot(scatter,"共同题平均总 token") +
        '<p class="hint-line">橙点为关注模型，左上方表示消耗较低且通过率较高。相同读数可能重叠。</p>' +
        '<div class="h-source">'+esc(scatter.at(-1).title)+'</div>';
    }
    select.onchange = plots;
    plots();
  }
  run.onchange = () => load(false);
  budget.onchange = render;
  $("historyRefresh").onclick = () => load();
  return load;
})();
function loadHistory() { return historyPanel(); }
