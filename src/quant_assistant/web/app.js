const $ = (id) => document.getElementById(id);
const tabs = ["candidates", "diagnosis", "validation"];
const strategies = {
  confirmed: {name: "行业与基本面双确认", reason: "低位连续回升，同行 20 日收益中位数跑赢同期股票池。已披露的归母净利润为正，营业收入和归母净利润同比增长。"},
  improved: {name: "连续回升", reason: "前后两个 10 日区间均上涨，剔除最大单日涨幅后其余交易日的累计收益仍为正。按上涨日占比和价格路径效率排序。"},
  recovery: {name: "低位反弹", reason: "股价高于 20 日均线，5 日和 20 日收益均为正。排名综合价格位置、反弹幅度与短期波动。"},
  trend: {name: "中期趋势回调", reason: "股价高于 20 日均线，最近 5 日回升。跳过最近一个月后，6 个月与 12 个月收益的均值为正，按风险调整后的动量排序。"},
  defensive: {name: "低波动回升", reason: "股价高于 20 日均线，最近 20 日上涨。优先展示过去一年日收益波动较低的股票。"},
  high52: {name: "52周高点强度", reason: "在满足行情覆盖要求的股票中，按信号日收盘价与近 252 个交易日盘中最高价的比值排序。"},
  momentum_12_1: {name: "跳月截面动量", reason: "跳过最近 21 个交易日，按 T−252 到 T−21 的累计收益在当期股票池内排序。"},
};
const strategyOrder = Object.keys(strategies);
const pageSize = 8;
let data, selected, page = 0, chartRequest, chartObserver;
let offline;

async function readDashboard() {
  const embedded = $("offline-data");
  if (embedded) {
    offline ??= JSON.parse(embedded.textContent);
    return offline.dashboard;
  }
  const response = await fetch("/api/dashboard", {cache: "no-store"});
  if (!response.ok) throw Error("dashboard");
  return response.json();
}

async function readChart(r, signal) {
  if (offline) {
    const id = [r.date, r.symbol].join("|");
    return offline.charts?.[id + "|" + r.strategy] || offline.charts?.[id] || {points: [], series: []};
  }
  const params = new URLSearchParams({symbol: r.symbol, date: r.date, strategy: r.strategy});
  const response = await fetch("/api/chart?" + params, {signal});
  if (!response.ok) throw Error("chart");
  return response.json();
}

function showWarnings(dataset) {
  const warnings = [...(dataset.warnings || [])];
  if (dataset.snapshot_label || offline) warnings.unshift(dataset.snapshot_label || "随项目附带的历史快照 · 非实时");
  html("alerts", warnings.map(w => '<p class="notice">' + escapeHtml(w) + '</p>').join(""));
}

const escapeHtml = (text) => String(text ?? "").replace(/[&<>"']/g, (c) =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]);
const known = (n) => typeof n === "number" && Number.isFinite(n);
const percent = (v, digits = 1, signed = false) => known(v)
  ? (signed && v > 0 ? "+" : "") + (100 * v).toFixed(digits) + "%" : "—";
const points = (v) => known(v) ? (v > 0 ? "+" : "") + (v * 100).toFixed(2) : "—";
const tone = (v) => !known(v) || v === 0 ? "" : (v > 0 ? "rise" : "fall");
const label = (s) => Object.hasOwn(strategies, s) ? strategies[s].name : s;
const badge = (s) => '<span class="pill ' + (Object.hasOwn(strategies, s) ? s : "unknown") +
  '">' + escapeHtml(label(s)) + '</span>';
const key = (r) => [r.date, r.strategy, r.symbol].join("|");
const html = (id, text) => { $(id).innerHTML = text; };
const filteredDate = () => data.candidates.filter(r => r.date === $("signal-date").value);

function setTab() {
  const requested = location.hash.slice(1);
  const tab = tabs.includes(requested) ? requested : "candidates";
  for (const id of tabs) $(id).hidden = id !== tab;
  for (const link of document.querySelectorAll("nav a")) {
    if (link.dataset.tab === tab) {
      link.setAttribute("aria-current", "page");
      document.title = link.textContent + " · 量化助手";
    } else {
      link.removeAttribute("aria-current");
    }
  }
}

async function refreshReports() {
  const current = location.hash.slice(1);
  if (current !== "diagnosis" && current !== "validation") return;
  const buttons = document.querySelectorAll(".refresh");
  for (const button of buttons) button.disabled = true;
  try {
    const latest = await readDashboard();
    data.diagnosis = latest.diagnosis;
    data.validation = latest.validation;
    data.relapses = latest.relapses;
    data.confirmation = latest.confirmation;
    data.factor_validation = latest.factor_validation;
    data.gate_study = latest.gate_study;
    showWarnings(latest);
    renderDiagnosis();
    renderValidation();
    renderRelapses();
    renderConfirmation();
  } catch {
    html("alerts", '<p class="notice">刷新报告失败，请检查本地服务后重试。</p>');
  } finally {
    for (const button of buttons) button.disabled = false;
  }
}

function changeDate() {
  const rows = filteredDate();
  const day = $("signal-date").value;
  const runs = data.runs?.[day] || {};
  const available = [...new Set([...Object.keys(runs), ...rows.map(r => r.strategy)])];
  available.sort((a, b) => strategyOrder.indexOf(a) - strategyOrder.indexOf(b));
  const missing = strategyOrder.filter(s => !available.includes(s));
  const previous = $("strategy").value;
  html("strategy", '<option value="">全部策略</option>' + available.map(s =>
    '<option value="' + escapeHtml(s) + '">' + escapeHtml(label(s)) +
    (runs[s]?.count === 0 ? " · 0 只" : "") + '</option>').join("") +
    (missing.length ? '<optgroup label="该日期无运行记录">' + missing.map(s =>
      '<option value="' + escapeHtml(s) + '">' + escapeHtml(label(s)) + '</option>').join("") + '</optgroup>' : ""));
  $("strategy").value = available.includes(previous) || missing.includes(previous) ? previous : "";
  const uniqueStocks = new Set(rows.map(r => r.symbol)).size;
  const sizes = [...new Set(Object.values(runs).map(s => s.universe_size).filter(known))];
  $("overview").textContent = !data.dates.length ? "尚无筛选快照。" :
    (available.length ? available.length + " 套策略有记录 · " : "") +
    uniqueStocks + " 只股票入选" + (sizes.length === 1 ? " · 记录的股票池规模 " + sizes[0] + " 只" : "") +
    "。各策略独立排名。";
  page = 0;
  renderList();
}

function renderList() {
  const query = $("search").value.trim().toLowerCase();
  const filter = $("strategy").value;
  const rows = filteredDate().filter(r => (!filter || r.strategy === filter) &&
    (r.symbol + " " + r.name).toLowerCase().includes(query));
  const byStock = new Map();
  for (const row of rows) {
    if (!byStock.has(row.symbol)) byStock.set(row.symbol, []);
    byStock.get(row.symbol).push(row);
  }
  const stocks = [...byStock.values()];
  for (const group of stocks) group.sort((a, b) => label(a.strategy).localeCompare(label(b.strategy), "zh-CN"));
  stocks.sort((a, b) => (filter ? a[0].rank - b[0].rank : 0) ||
    (a[0].name || a[0].symbol).localeCompare(b[0].name || b[0].symbol, "zh-CN") ||
    a[0].symbol.localeCompare(b[0].symbol));
  const pages = Math.max(1, Math.ceil(stocks.length / pageSize));
  page = Math.min(Math.max(0, page), pages - 1);
  const visible = stocks.slice(page * pageSize, (page + 1) * pageSize);
  selected = visible.flat().find(r => selected && key(r) === key(selected)) || visible[0]?.[0] || null;
  $("list-count").textContent = stocks.length + " 只股票 · " + (filter ? "按组内名次" : "按名称排序");
  $("strategy-heading").textContent = filter ? "策略" : "入选策略 · 组内名次";
  $("rank-heading").hidden = !filter;
  html("stocks", visible.map((group, i) => {
    const r = group.includes(selected) ? selected : group[0];
    const groupSelected = r === selected;
    const choices = group.map((s, j) => {
      const css = Object.hasOwn(strategies, s.strategy) ? s.strategy : "unknown";
      return '<button type="button" class="strategy-choice pill ' + css + '" data-strategy="' + j +
        '" aria-pressed="' + (s === selected) + '" aria-label="' + escapeHtml(label(s.strategy)) +
        '，组内第 ' + s.rank + ' 名">' + escapeHtml(label(s.strategy)) + ' · ' + s.rank + '</button>';
    }).join("");
    return '<tr data-i="' + i + '"' + (groupSelected ? ' class="selected"' : '') +
      '><td><button type="button" class="stock-name" aria-pressed="' + groupSelected + '">' +
      escapeHtml(r.name || r.symbol) + '</button>' +
      (r.name ? '<span class="ticker">' + escapeHtml(r.symbol.toUpperCase()) + '</span>' : '') +
      '</td><td>' + (filter ? badge(r.strategy) + '</td><td class="num">' + r.rank :
        '<div class="strategy-choices">' + choices + '</div>') +
      '</td><td class="num ' + tone(r.momentum) + '">' + percent(r.momentum, 1, true) +
      '</td><td class="num">' + percent(r.volatility) + '</td></tr>';
  }).join(""));
  $("stocks").onclick = (event) => {
    const tr = event.target.closest("tr[data-i]");
    if (!tr) return;
    const group = visible[Number(tr.dataset.i)], choice = event.target.closest("button[data-strategy]");
    selected = choice ? group[Number(choice.dataset.strategy)] : group.includes(selected) ? selected : group[0];
    for (const row of $("stocks").rows) {
      row.classList.toggle("selected", row === tr);
      row.querySelector(".stock-name").setAttribute("aria-pressed", row === tr);
      for (const b of row.querySelectorAll("button[data-strategy]")) {
        b.setAttribute("aria-pressed", row === tr && group[Number(b.dataset.strategy)] === selected);
      }
    }
    const numeric = tr.querySelectorAll("td.num");
    const momentum = numeric[numeric.length - 2], volatility = numeric[numeric.length - 1];
    momentum.textContent = percent(selected.momentum, 1, true);
    momentum.className = "num " + tone(selected.momentum);
    volatility.textContent = percent(selected.volatility);
    renderDetail();
    if (matchMedia("(max-width: 810px)").matches) $("detail").scrollIntoView({block:"start"});
  };
  $("no-stocks").hidden = Boolean(rows.length);
  const run = data.runs?.[$("signal-date").value]?.[filter];
  $("no-stocks").textContent = query ? "没有符合搜索条件的候选。" : filter && !run ?
    "该策略在所选日期没有运行记录。" : filter ? "该策略在所选日期入选 0 只。" : "该日期没有入选股票。";
  $("pagination").hidden = stocks.length <= pageSize;
  $("page-text").textContent = "第 " + (page + 1) + " / " + pages + " 页";
  $("prev").disabled = page === 0;
  $("next").disabled = page >= pages - 1;
  renderDetail();
}

function renderEvidence(strategy) {
  const box = $("research-evidence");
  box.hidden = !strategy;
  if (!strategy) return;
  let summary = "暂无该策略的样本外检验记录。";
  if (strategy === "confirmed" && data.confirmation) {
    const report = data.confirmation;
    const group = report.strategies?.find(s => s.strategy === strategy);
    const pair = report.comparisons?.find(s => s.reference === "pool");
    if (group && pair) summary = (report.verdict || "已有留出检验") + "。" + pair.periods +
      " 个与股票池配对的信号期，" + group.measured + " 笔可测。20 日平均净超额 " +
      points(group.mean_excess_return) + " 个百分点。";
  } else {
    const panels = [...(data.factor_validation?.panels || []), ...(data.validation?.panels || [])];
    const found = panels.map(p => [p, p.strategies?.find(s => s.strategy === strategy)]).filter(([, s]) => s);
    if (found.length) {
      summary = found.map(([p, s]) => (p.label || p.id) + " · " + (s.measured_periods ?? s.periods ?? s.active_periods) +
        " 期、" + s.measured + " 笔可测，20 日平均净超额 " + points(s.mean_excess_return) + " 个百分点").join("。") + "。";
      if (strategy === "improved" && data.validation?.verdict) summary += data.validation.verdict + "。";
      if (found.every(([, s]) => known(s.phase_count) && known(s.ci_low) && known(s.ci_high) && s.ci_low <= 0 && s.ci_high >= 0)) {
        summary += "各样本原起点净超额的 95% 区间均含零。";
      }
    }
  }
  box.innerHTML = '<div><strong>' + escapeHtml(label(strategy)) + ' · 历史检验</strong><p>' +
    escapeHtml(summary) + '</p></div><a href="#validation">查看验证</a>';
}

function renderDetail() {
  renderEvidence(selected?.strategy || $("strategy").value);
  if (chartRequest) chartRequest.abort();
  if (chartObserver) chartObserver.disconnect();
  if (!selected) {
    html("detail", '<p class="empty">选择一只候选股票可查看价格走势与入选指标。</p>');
    return;
  }
  const r = selected;
  const factors = [["信号前 5 日涨幅",r.rebound],["信号前 20 日涨幅",r.momentum],["近 20 日年化波动",r.volatility],
    ["收盘 / 52 周盘中高点",r.high_52w_ratio],["跳月 12–1 动量",r.momentum_12_1],
    ["一年年化波动",r.long_volatility],["跳月 6 月收益",r.trend_6m],["跳月 12 月收益",r.trend_12m],
    ["上涨日占比",r.up_day_share],["剔除最大涨幅日收益",r.ex_best_return],["前 10 日收益",r.first_10d],
    ["后 10 日收益",r.last_10d],["路径效率",r.path_efficiency]].filter(([,v]) => known(v));
  const name = escapeHtml(r.name || r.symbol);
  const research = r.strategy === "improved" ? '<p class="citations">研究依据　' +
    '<a href="https://academic.oup.com/rfs/article/27/7/2171/1578455" target="_blank" rel="noopener noreferrer">价格路径连续性</a> · ' +
    '<a href="https://doi.org/10.1080/23322039.2026.2700045" target="_blank" rel="noopener noreferrer">A 股最大日收益</a></p>' : '';
  html("detail", '<div class="detail-top"><div><p class="eyebrow">候选详情</p><h2>' + name +
    '</h2><span class="ticker">' + escapeHtml(r.symbol.toUpperCase()) + '</span></div>' + badge(r.strategy) +
    '</div><dl class="metrics"><div><dt>组内排序分</dt><dd>' + (known(r.score) ? r.score.toFixed(1) : '—') +
    '</dd></div><div><dt>252 日区间位置</dt><dd>' + percent(r.range_position) +
    '</dd></div><div><dt>距最高收盘</dt><dd>' + percent(r.drawdown) + '</dd></div></dl>' +
    '<div class="subsection"><div class="chart-head"><h3>252 日收盘走势</h3><span class="muted">复权收盘 · MA20</span></div>' +
    '<div id="chart" class="chart-holder"><p class="muted">正在读取价格…</p></div></div>' +
    '<div class="subsection"><h3>入选理由</h3><p class="reason">' + escapeHtml(strategies[r.strategy]?.reason || "来源文件提供该策略的排名与因子。") +
    '</p><dl class="factor-list">' + factors.map(([name,v]) => '<div><dt>' + escapeHtml(name) +
      '</dt><dd>' + (name === "路径效率" ? v.toFixed(3) : percent(v)) + '</dd></div>').join("") + '</dl>' +
      research + '</div>' + (r.strategy === "confirmed" ? '<div class="subsection"><h3>信号日行业与财报</h3>' + factorEvidence(r) + '</div>' : ''));
  chartRequest = new AbortController();
  loadChart(r, chartRequest.signal);
}

async function loadChart(r, signal) {
  try {
    const payload = await readChart(r, signal);
    if (signal.aborted) return;
    const points = payload.points || (payload.series || []).map(([d, p]) => [d, p, null]);
    if (points.filter(([, p]) => known(p)).length < 2) {
      html("chart", '<p class="empty">暂无该股票截至信号日的可用日线。</p>');
      return;
    }
    drawChart(points, r.date);
  } catch (error) {
    if (!signal.aborted) html("chart", '<p class="empty">价格文件读取失败，请检查本地行情。</p>');
  }
}

function drawChart(series, signalDay) {
  const dates = series.map(row => row[0]), prices = series.map(row => row[1]), ma = series.map(row => row[2]);
  const closes = prices.filter(known);
  const peak = prices.indexOf(Math.max(...closes)), floor = prices.indexOf(Math.min(...closes));
  const signal = dates.indexOf(signalDay);
  const marks = [[peak, "高点", "#99533a"], [floor, "低点", "#38659a"]];
  if (signal >= 0 && known(prices[signal])) marks.push([signal, "信号日", "#224b41"]);
  html("chart", '<canvas role="img" aria-label="复权收盘走势"></canvas><div class="chart-caption"><span>' +
    escapeHtml(dates[0]) + '</span><span>' + escapeHtml(dates.at(-1)) + '</span></div>' +
    '<div class="chart-legend"><span>复权收盘</span><span>20 日均线</span></div>' +
    '<p class="chart-marks">' + marks.map(([i, label]) => label + ' ' + escapeHtml(dates[i]) +
      ' · ' + prices[i].toFixed(2)).join('　') + '</p><p id="chart-value" class="chart-value"></p>');
  const canvas = $("chart").querySelector("canvas");
  const values = [...closes, ...ma.filter(known)];
  const min = Math.min(...values), max = Math.max(...values);
  const pad = 0.06 * (max-min || max || 1);
  const lo = min - pad, hi = max + pad;
  let hover = null;
  const summary = prices.length + " 个市场交易日 · " + closes.length + " 个有效收盘 · 区间涨幅 " +
    percent(closes.at(-1) / closes[0] - 1, 1, true);
  canvas.setAttribute("aria-label", dates[0] + " 至 " + dates.at(-1) + " 复权收盘走势，" + summary);
  function paint() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(w*dpr);
    canvas.height = Math.round(h*dpr);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.scale(dpr,dpr);
    ctx.font = '10px Consolas, monospace';
    const right = Math.ceil(Math.max(ctx.measureText(lo.toFixed(1)).width,ctx.measureText(hi.toFixed(1)).width)) + 8;
    const width = w-right-4, top=8, bottom=h-8;
    const x = i => 2 + i/(prices.length-1)*width;
    const y = value => top + (hi-value)/(hi-lo)*(bottom-top);
    ctx.fillStyle = "#758278"; ctx.strokeStyle="#e3eae4"; ctx.lineWidth=1;
    for (let i=0; i<=2; i++) {
      const value = lo + (hi-lo)*i/2;
      ctx.beginPath();ctx.moveTo(0,y(value));ctx.lineTo(w-right,y(value));ctx.stroke();
      ctx.fillText(value.toFixed(1), w-right+4, y(value)+3);
    }
    function line(values, color, thickness) {
      ctx.beginPath();
      values.forEach((v, i) => {
        if (!known(v)) return;
        if (i && known(values[i - 1])) ctx.lineTo(x(i), y(v));
        else ctx.moveTo(x(i), y(v));
      });
      ctx.strokeStyle = color;
      ctx.lineWidth = thickness;
      ctx.lineJoin = "round";
      ctx.stroke();
    }
    line(prices, "#24765c", 1.8);
    line(ma, "#b16d24", 1.3);
    for (const [i, label, color] of marks) {
      ctx.beginPath(); ctx.arc(x(i), y(prices[i]), 3, 0, 2*Math.PI);
      ctx.fillStyle = color; ctx.fill();
    }
    if (hover !== null) {
      const i = Math.min(prices.length-1,Math.max(0,Math.round((hover-2)/width*(prices.length-1))));
      ctx.beginPath();ctx.moveTo(x(i),top);ctx.lineTo(x(i),bottom);ctx.strokeStyle="#9aafa2";ctx.lineWidth=1;ctx.stroke();
      if (known(prices[i])) {
        ctx.beginPath();ctx.arc(x(i),y(prices[i]),3.5,0,2*Math.PI);ctx.fillStyle="#226348";ctx.fill();
      }
      $("chart-value").textContent = dates[i] + " · 收盘 " +
        (known(prices[i]) ? prices[i].toFixed(2) : "无有效报价") + " · MA20 " +
        (known(ma[i]) ? ma[i].toFixed(2) : "—");
    } else {
      $("chart-value").textContent = summary;
    }
  }
  canvas.addEventListener("pointermove", e => {hover=e.clientX-canvas.getBoundingClientRect().left;paint();});
  canvas.addEventListener("pointerleave", () => {hover=null;paint();});
  chartObserver = new ResizeObserver(paint);
  chartObserver.observe(canvas);
  paint();
}

function reportTable(headings, rows, selectable = false) {
  return '<div class="table-scroll"><table class="report-table"><thead><tr>' +
    headings.map((t,i) => '<th scope="col"' + (i ? ' class="num"' : '') + '>' + escapeHtml(t) + '</th>').join("") +
    '</tr></thead><tbody>' + rows.map((row, rowIndex) => '<tr>' + row.map((v,i) =>
      '<td' + (i ? ' class="num"' : '') + '>' + (selectable && !i ?
        '<button type="button" class="case-link" data-case="' + rowIndex + '" aria-pressed="' + (rowIndex === 0) + '">' +
        escapeHtml(v) + '</button>' : escapeHtml(v ?? "—")) + '</td>').join("") + '</tr>').join("") +
    '</tbody></table></div>';
}
function reportEmpty(id, file) {
  html(id, '<div class="panel empty">尚未生成 ' + escapeHtml(file) + '，暂无可展示的研究结果。</div>');
}

function metricStrip(entries) {
  return '<dl class="metrics validation-metrics">' + entries.map(([title, value]) =>
    '<div><dt>' + escapeHtml(title) + '</dt><dd>' + escapeHtml(value ?? "—") + '</dd></div>').join("") + '</dl>';
}

function attributionPanel(total) {
  const a = total.attribution;
  if (!Array.isArray(a?.cells)) return "";
  const rows = a.cells.map(c => [c.industry_pass ? "行业偏强" : "行业未达标", c.financial_pass ? "盈利改善" : "盈利未达标",
    c.n, c.relapses, percent(c.relapse_rate, 1), c.sustained, percent(c.sustained_rate, 1)]);
  const financial = Array.isArray(a.financial_cells) && a.financial_cells.some(c => c.n) ?
    '<p class="note"><strong>只要求财报可测</strong>　' + a.financial_cells.map(c =>
      (c.financial_pass ? "盈利改善" : "盈利未达标") + '组 ' + escapeHtml(c.relapses) + ' / ' + escapeHtml(c.n) +
      ' 笔回落（' + percent(c.relapse_rate) + '）').join('，') + '。此处也计入只有财报可测的事件。</p>' : '';
  return '<article class="panel report-panel"><h2>信号日的行业与盈利条件</h2><p>在第 5 日盈利的 ' +
    escapeHtml(a.day5_winners) + ' 笔事件中，' + escapeHtml(a.comparable) +
    ' 笔同时具备两项数据。下表仅使用这些事件，比较各组最终回落与持续上涨的比例。</p>' +
    reportTable(["行业相对强弱", "基本面", "事件数", "回落数", "回落率", "持续数", "持续上涨率"], rows) +
    '<p class="note">同行取自各自当期研究股票池，须连续 21 个交易日有有效行情。剔除候选本身后，少于 3 只可比同行的行业记为不可测。同一股票在不同股票池可能得到不同结论。缺少任一因子的事件未参与表中分组。</p>' +
    financial + '</article>';
}

function filingLink(f, name) {
  if (f?.financial_status !== "ok" || !f.filing_url) return "";
  try {
    const url = new URL(f.filing_url);
    if (url.protocol !== "https:" || url.username || url.password) return "";
    return '<a href="' + escapeHtml(url.href) + '" target="_blank" rel="noopener noreferrer">' + escapeHtml(name) + '</a>';
  } catch {
    return "";
  }
}

function factorEvidence(f) {
  const availability = {ok: "可用", later_revision: "信号日后有修订", stale: "报告超出有效期",
    missing: "缺少记录", incomplete: "字段不全"};
  const industryStatus = {not_requested: "本样本仅核对财报", missing_industry: "缺少历史行业",
    insufficient_peers: "可比同行少于 3 只", ok: "可用"};
  const pass = value => value === true ? "通过" : value === false ? "未达标" : "不可测";
  const values = [["行业", f?.industry], ["同行样本数", f?.peer_count],
    ["行业超额 (pp)", points(f?.industry_excess)], ["行业确认", pass(f?.industry_pass)],
    ["财报截止日", f?.report_period], ["原公告日", f?.published],
    ["该版数据日期", f?.financial_status === "later_revision" ? "信号日后修订" : f?.available_date],
    ["营业收入同比", percent(f?.revenue_yoy, 2, true)], ["归母净利润同比", percent(f?.profit_yoy, 2, true)],
    ["基本面确认", pass(f?.financial_pass)]];
  if (f?.financial_status) values.push(["财报状态", availability[f.financial_status] || f.financial_status]);
  if (f?.industry_status) values.push(["行业数据状态", industryStatus[f.industry_status] || f.industry_status]);
  const source = filingLink(f, f?.source === "定期报告原文" ? "公告原文" : "财报数据来源");
  return '<dl class="evidence-list">' + values.map(([name, value]) =>
    '<div><dt>' + name + '</dt><dd>' + escapeHtml(value ?? "—") + '</dd></div>').join("") + '</dl>' +
    (source ? '<p class="citations">' + source + '</p>' : '');
}

function renderRelapses() {
  const report = data.relapses;
  if (!report?.total || !Array.isArray(report.panels)) return reportEmpty("relapse-content", "relapses.json");
  const total = report.total;
  const panels = new Map(report.panels.map(p => [p.id, p.label]));
  const rows = report.panels.map(p => [p.label, p.measured, p.day5_winners, p.relapses,
    percent(p.relapse_rate, 1), p.sustained]);
  const medians = Object.entries(total.groups || {}).map(([status, g]) =>
    [status === "relapse" ? "反弹后回落" : "持续上涨", percent(g.lookback20, 2), percent(g.volatility20, 2),
      percent(g.net5, 2, true), percent(g.net10, 2, true), percent(g.net20, 2, true)]);
  html("relapse-content", '<article class="panel report-panel"><h2>反弹后又跌了多少</h2><p>' +
    escapeHtml(report.definition) + '</p>' + metricStrip([["第 5 日盈利", total.day5_winners],
      ["到第 20 日回落", total.relapses], ["早期盈利后回落率", percent(total.relapse_rate)]]) +
    reportTable(["已研究样本", "可测事件", "第 5 日盈利", "反弹后回落", "回落率", "持续上涨"], rows) +
    '<p class="note">回落事件共涉及 ' + escapeHtml(total.relapse_stocks) + ' 只股票，同一股票不同信号日分别计数。回落率以第 5 日盈利且第 20 日可测的事件为分母。</p></article>' +
    '<article class="panel report-panel"><h2>两类股票的收益路径</h2><p>' + escapeHtml(total.relapses) + ' 笔回落事件中，' +
    escapeHtml(total.failed_by_day10) + ' 笔在第 10 日已经净亏或持平，' + escapeHtml(total.relapses_in_down_pool) +
    ' 笔发生在同期股票池 20 日净收益不大于零的信号期。下表列出各组中位数。</p>' +
    reportTable(["价格路径", "信号前 20 日收益", "20 日年化波动", "第 5 日净收益", "第 10 日净收益", "第 20 日净收益"], medians) +
    '</article>' + attributionPanel(total) +
    '<article class="panel report-panel"><h2>逐笔核对价格路径</h2><p>各日净收益均从次日开盘算起。回落日为第 5 日之后首次净收益降至零或以下的交易日。</p>' +
    '<div class="case-filters"><label>样本<select id="case-panel"><option value="">全部已研究样本</option>' +
    report.panels.map(p => '<option value="' + escapeHtml(p.id) + '">' + escapeHtml(p.label) + '</option>').join("") +
    '</select></label><label>价格路径<select id="case-status"><option value="relapse">反弹后回落</option>' +
    '<option value="sustained">持续上涨</option><option value="other">其他路径</option><option value="unmeasured">无法测量</option></select></label>' +
    '<label>股票<input id="case-search" type="search" placeholder="名称或代码" autocomplete="off"></label></div>' +
    '<div id="case-table"></div><div class="pagination case-pagination"><span id="case-count" aria-live="polite"></span>' +
    '<div><button type="button" id="case-prev">上一页</button><button type="button" id="case-next">下一页</button></div></div>' +
    '<div id="case-evidence" class="case-evidence" aria-live="polite"></div></article>');
  const events = Array.isArray(report.events) ? report.events : [];
  let casePage = 0;
  function draw() {
    const panel = $("case-panel").value, status = $("case-status").value, query = $("case-search").value.trim().toLowerCase();
    const matches = events.filter(e => (!panel || e.panel === panel) && e.status === status &&
      [e.name, e.symbol].join(" ").toLowerCase().includes(query));
    const start = casePage * pageSize, visible = matches.slice(start, start + pageSize);
    const columns = ["股票 / 代码", "信号日", "第 5 日", "第 10 日", "第 20 日", "首次回落日", "样本"];
    const records = visible.map(e => [[e.name, e.symbol].filter(Boolean).join(" · "), e.signal_date,
      percent(e.net5, 2, true), percent(e.net10, 2, true), percent(e.net20, 2, true),
      e.first_nonpositive_after5, panels.get(e.panel) || e.panel]);
    html("case-table", records.length ? reportTable(columns, records, true) : '<p class="empty">没有符合条件的事件。</p>');
    function showEvent(index) {
      const event = visible[index];
      $("case-evidence").hidden = !event;
      if (!event) return;
      const title = (event.name || event.symbol) + " · " + event.signal_date + " 当日可见信息";
      html("case-evidence", '<h3>' + escapeHtml(title) + '</h3>' + (event.factors ?
        factorEvidence(event.factors) : '<p class="note">此事件暂无已对齐信号日的行业与财报数据。</p>'));
      for (const button of $("case-table").querySelectorAll("button[data-case]")) {
        button.setAttribute("aria-pressed", Number(button.dataset.case) === index);
      }
    }
    $("case-table").onclick = e => {
      const button = e.target.closest("button[data-case]");
      if (button) showEvent(Number(button.dataset.case));
    };
    showEvent(0);
    $("case-count").textContent = matches.length ? "第 " + (start + 1) + "–" + (start + visible.length) + " 笔，共 " + matches.length + " 笔" : "0 笔";
    $("case-prev").disabled = casePage === 0;
    $("case-next").disabled = start + pageSize >= matches.length;
  }
  for (const id of ["case-panel", "case-status", "case-search"]) {
    $(id).addEventListener(id === "case-search" ? "input" : "change", () => { casePage = 0; draw(); });
  }
  $("case-prev").onclick = () => { casePage--; draw(); };
  $("case-next").onclick = () => { casePage++; draw(); };
  draw();
}

function renderConfirmation() {
  const report = data.confirmation;
  $("target").textContent = "持续上涨要求第 5、10、20 日的净收益均为正，且第 20 日高于第 5 日。";
  if (!Array.isArray(report?.strategies) || !Array.isArray(report?.comparisons)) {
    return reportEmpty("confirmation-content", "confirmation-validation.json");
  }
  const pool = report.comparisons.find(c => c.reference === "pool");
  const pp = value => known(value) ? points(value) + " pp" : "—";
  const verdict = report.verdict ? '<p class="conclusion">' + escapeHtml(report.verdict) + '</p>' : "";
  const period = [report.period_start, report.period_end].filter(Boolean).join(" 至 ");
  const pairRows = report.comparisons.map(c => [c.label || c.reference, c.periods,
    percent(c.confirmed_rate, 2), percent(c.reference_rate, 2), points(c.delta),
    known(c.ci_low) && known(c.ci_high) ? points(c.ci_low) + " 至 " + points(c.ci_high) : "—"]);
  const strategyRows = report.strategies.map(s => [s.label || label(s.strategy), s.active_periods,
    s.selected, s.measured, percent(s.continued_rate, 2), percent(s.relapse_rate, 2),
    [s.relapses ?? "—", s.day5_winners ?? "—"].join(" / "), points(s.mean_excess_return)]);
  const observations = Array.isArray(report.observations) ? report.observations : [];
  const coverage = report.coverage;
  const coverageNote = coverage && known(coverage.total) ? '<p class="note">因子覆盖（按观察记录计）　' +
    [["行业", coverage.industry], ["财报", coverage.financial], ["两项齐备", coverage.both]].map(([name, n]) =>
      name + ' ' + escapeHtml(n ?? "—") + ' / ' + escapeHtml(coverage.total)).join('　·　') + '</p>' : '';
  const description = [period, known(report.universe_size) ? report.universe_size + " 只股票" : "",
    known(report.periods) ? report.periods + " 个信号期" : "",
    known(pool?.periods) ? "与股票池配对 " + pool.periods + " 期" : ""].filter(Boolean).join("　·　");
  const strict = report.strict_overlap_check, strictPair = strict?.comparisons?.find(c => c.reference === "pool");
  const omitted = Array.isArray(strict?.excluded) ? strict.excluded.length : strict?.excluded;
  const strictCheck = strictPair ? '<aside class="sensitivity"><h3>剔除曾出现在日常筛选行情中的股票</h3><p>' +
    (known(omitted) ? '剔除 ' + omitted + ' 只后，剩余 ' : '') + escapeHtml(strict.universe_size) +
    ' 只严格隔离股票。确认规则与全池共有 ' + escapeHtml(strictPair.periods) +
    ' 个可测配对期。确认规则命中率 ' + percent(strictPair.confirmed_rate, 2) + '，同日股票池 ' +
    percent(strictPair.reference_rate, 2) + '，相差 ' + pp(strictPair.delta) +
    (known(strictPair.ci_low) && known(strictPair.ci_high) ? '，约 95% 区间为 ' + points(strictPair.ci_low) +
      ' 至 ' + points(strictPair.ci_high) + ' pp' : '') + '。</p></aside>' : '';
  html("confirmation-content", '<article class="panel report-panel verdict"><h2>' +
    escapeHtml(report.title || "行业与基本面确认 · 独立验证") + '</h2><p class="sample-meta">' + escapeHtml(description) + '</p>' +
    (pool ? metricStrip([["确认规则命中率", percent(pool.confirmed_rate, 2)], ["同日股票池命中率", percent(pool.reference_rate, 2)],
      ["相对股票池", pp(pool.delta)]]) : "") + verdict + '</article>' +
    '<article class="panel report-panel"><h2>同日命中率对比</h2><p>每行只比较确认规则与对应参照都有可测股票的信号日，各日等权。差值以百分点（pp）计。预设通过标准要求相对全池和原规则各有至少 8 个配对期，且两组差值的 95% 区间下界都大于零。</p>' +
    (pairRows.length ? reportTable(["参照", "配对期数", "确认规则", "参照命中率", "差值 (pp)", "约 95% 区间 (pp)"], pairRows) :
      '<p class="empty">本次样本没有可配对的日期。</p>') + strictCheck + '</article>' +
    '<article class="panel report-panel"><h2>行业与基本面分别带来了什么变化</h2><p>同行来自当期研究股票池，须连续 21 个交易日有有效行情。行业确认要求同行过去 20 日涨幅中位数高于同期股票池，两边都剔除候选自身。少于 3 只同行记为不可测。基本面确认要求信号日前已披露的数据同时满足归母净利润为正、收入同比增长、归母净利润同比增长。</p>' +
    reportTable(["规则 / 股票池", "活跃期数", "入选", "可测", "持续上涨率", "回落率", "回落 / 早期盈利", "平均超额 (pp)"], strategyRows) +
    '<p class="note">各行命中率按自身可测信号日等权。回落率按第 5 日盈利且可测第 20 日净收益的事件计数。</p>' +
    coverageNote + '</article>' +
    (observations.length ? '<article class="panel report-panel"><h2>逐期核对双确认入选</h2>' +
      '<div class="case-filters"><label>信号日<select id="holdout-date">' + observations.map((o, i) =>
        '<option value="' + i + '">' + escapeHtml(o.date) + '　·　' + escapeHtml(o.selections.confirmed.length) +
        ' 只入选</option>').join("") + '</select></label></div><div id="holdout-picks"></div></article>' : '') +
    (report.protocol || report.note ? '<article class="panel report-panel"><h2>样本与验证口径</h2>' +
      [report.protocol, report.note].filter(t => typeof t === "string" && t).map(t => '<p>' + escapeHtml(t) + '</p>').join("") +
      '</article>' : ''));
  if (!observations.length) return;
  function showPeriod() {
    const o = observations[Number($("holdout-date").value)];
    const rows = o.selections.confirmed.map(code => {
      const f = o.factors[code] || {};
      const outcome = o.outcomes?.[code];
      const path = outcome?.sustained === true ? "持续上涨" :
        known(outcome?.net5) && outcome.net5 > 0 && known(outcome?.net20) && outcome.net20 <= 0 ? "反弹后回落" :
        outcome?.sustained === false ? "其他路径" : "无法测量";
      return [code, f.industry, points(f.industry_excess), percent(outcome?.net5, 2, true),
        percent(outcome?.net10, 2, true), percent(outcome?.net20, 2, true), path];
    });
    const timing = '<p class="note">次日开盘 ' + escapeHtml(o.entry) + ' 入场，第 20 日 ' + escapeHtml(o.exit) +
      ' 退出。该期双确认持续上涨 ' + escapeHtml(o.strategies.confirmed.hits) + ' / ' +
      escapeHtml(o.strategies.confirmed.measured) + ' 笔可测，股票池命中率 ' + percent(o.strategies.pool.continued_rate, 2) + '。</p>';
    html("holdout-picks", (rows.length ? reportTable(["代码", "信号日行业", "行业超额 (pp)", "第 5 日净收益",
      "第 10 日净收益", "第 20 日净收益", "后续走势"], rows, true) :
      '<p class="note">本期没有股票同时通过两项确认。</p>') + timing +
      (rows.length ? '<div id="holdout-evidence" class="case-evidence" aria-live="polite"></div>' : ''));
    if (!rows.length) return;
    function selectCode(index) {
      const code = o.selections.confirmed[index];
      html("holdout-evidence", '<h3>' + escapeHtml(code) + ' · 信号日因子与财报</h3>' + factorEvidence(o.factors[code]));
      for (const b of $("holdout-picks").querySelectorAll("button[data-case]")) {
        b.setAttribute("aria-pressed", Number(b.dataset.case) === index);
      }
    }
    $("holdout-picks").onclick = e => {
      const button = e.target.closest("button[data-case]");
      if (button) selectCode(Number(button.dataset.case));
    };
    selectCode(0);
  }
  const firstActive = observations.findIndex(o => o.selections.confirmed.length > 0);
  $("holdout-date").value = String(Math.max(0, firstActive));
  $("holdout-date").onchange = showPeriod;
  showPeriod();
}

function renderDiagnosis() {
  const report = data.diagnosis;
  if (!report) return reportEmpty("diagnosis-content","diagnosis.json");
  const findings = Array.isArray(report.findings) ? report.findings : [];
  const strategies = Object.entries(report.strategies || {});
  if (!findings.length && !strategies.length) return reportEmpty("diagnosis-content","有效诊断结果");
  const cards = findings.map(f => '<article class="panel finding"><h3>' + escapeHtml(f.title) +
    '</h3><p>' + escapeHtml(f.detail) + '</p></article>').join("");
  const rows = strategies.map(([s,{summary:m}]) => [label(s),m.active_periods,points(m.low_minus_benchmark),
    points(m.gate_minus_low),points(m.ranking_increment),points(m.mean_excess)]);
  html("diagnosis-content", '<div class="findings">' + cards + '</div>' +
    (rows.length ? '<article class="panel report-panel"><h2>收益差距分解</h2><p>按策略有可测候选的日期等权，收益差以百分点计。</p>' +
      reportTable(["策略","有候选期数","低位池 − 全池","回升门槛贡献","排名贡献","总超额"],rows) + '</article>' : ""));
}

function medianMetric(rows, field) {
  const values = rows.map(row => row[field]).filter(known).sort((a,b) => a-b);
  const middle = Math.floor(values.length / 2);
  if (!values.length) return null;
  return values.length % 2 ? values[middle] : (values[middle - 1] + values[middle]) / 2;
}

function renderGateResearch() {
  const rows = data.gate_study;
  if (!Array.isArray(rows) || !rows.length) return reportEmpty("gate-research", "gate-phases.csv");
  const prior = $("gate-rule")?.value || "improved";
  html("gate-research", '<article class="panel report-panel"><div class="panel-heading"><h2>低位门槛与选股日</h2>' +
    '<select id="gate-rule" aria-label="门槛实验策略"><option value="improved">连续回升</option>' +
    '<option value="recovery">低位反弹</option></select></div><p>每 20 个交易日选一次股。依次把首次选股日推迟 0 至 19 个交易日，比较每种安排下的扣费收益。</p>' +
    '<p class="note">保留组要求 252 日区间位置 ≤45%、距最高收盘至少 10%。放宽组改为 ≤65%、距高点至少 5%。取消组移除这两道门槛，均线、回升和排名条件继续生效。</p>' +
    '<div id="gate-tables"></div></article>');
  $("gate-rule").value = prior;
  const gates = {original:"保留", relaxed:"放宽", none:"取消"};
  const panels = {earlier:"历史沪深 300", other_stocks:"同期中证 500"};
  function update() {
    const selection = rows.filter(r => r.strategy === $("gate-rule").value);
    const summary = [], details = [];
    for (const [panel, title] of Object.entries(panels)) {
      for (const [gate, name] of Object.entries(gates)) {
        const cohort = selection.filter(r => r.panel === panel && r.gate === gate)
          .sort((a,b) => a.offset-b.offset);
        if (!cohort.length) continue;
        const measured = cohort.filter(r => known(r.excess));
        summary.push([title, name, points(medianMetric(cohort,"excess")),
          measured.filter(r => r.excess > 0).length + "/" + measured.length,
          gate === "original" ? "参照" : points(medianMetric(cohort,"paired_net_delta")),
          gate === "original" ? "参照" : points(medianMetric(cohort,"paired_hit_delta"))]);
        for (const r of cohort) details.push([title, name, r.offset, r.active + "/" + r.periods,
          points(r.excess), gate === "original" ? "参照" : points(r.paired_net_delta)]);
      }
    }
    html("gate-tables", reportTable(["历史股票池","低位门槛","超额中位数","跑赢全池的起点",
      "比保留组多赚","命中率增量"], summary) +
      '<p class="note">收益差和命中率差均以百分点计。后两列只在两种规则同日有可测候选时配对，再取各起点的中位数。20 个起点共用行情；空仓期单列。</p>' +
      '<details class="strategy-breakdown"><summary>逐起点数据</summary>' +
      reportTable(["历史股票池","低位门槛","推迟交易日","有信号 / 总期数","对全池超额","对原门槛增量"], details) + '</details>');
  }
  $("gate-rule").onchange = update;
  update();
}

function renderFactorResearch() {
  const report = data.factor_validation;
  if (!Array.isArray(report?.panels)) return reportEmpty("factor-research", "factor-validation.json");
  const rows = report.panels.flatMap(p => (p.strategies || []).map(r => [p.label, r.label,
    r.periods, points(r.mean_excess_return), points(r.ci_low) + " 至 " + points(r.ci_high),
    points(r.phase_median), r.positive_phases + "/" + r.phase_count]));
  html("factor-research", '<article class="panel report-panel"><h2>52 周高点与跳月动量</h2>' +
    '<p>每次从全池选排名前十的股票。原起点报告对同日股票池的平均净超额与约 95% 区间，最后两列汇总所有起点。收益差以百分点计。</p>' +
    reportTable(["复验样本","策略","原起点期数","原起点超额","原起点区间","20 起点中位数","跑赢全池的起点"], rows) +
    '<p class="note">' + escapeHtml(report.note) + '</p></article>');
}

function renderValidation() {
  renderGateResearch();
  renderFactorResearch();
  const report = data.validation;
  if (!report || !Array.isArray(report.panels) || !report.panels.length) return reportEmpty("validation-content","validation.json");
  const panels = report.panels.map(p => {
    const results = p.strategies || [];
    const improved = results.find(s => s.strategy === "improved");
    const baseline = results.find(s => s.strategy === "recovery");
    const interval = improved && known(improved.ci_low) && known(improved.ci_high)
      ? '差值约 95% 区间为 ' + points(improved.ci_low) + ' 至 ' + points(improved.ci_high) + ' 个百分点。'
      : '目前无法估计差值区间。';
    const poolComparison = improved && known(improved.continued_rate) && known(improved.benchmark_continued_rate)
      ? '<p class="note">在连续回升有可测候选的全部信号期，入选股票持续上涨率为 ' +
        percent(improved.continued_rate, 2) + '，同日合格股票池为 ' + percent(improved.benchmark_continued_rate, 2) + '。</p>'
      : '';
    const summary = improved && baseline ? '<dl class="metrics validation-metrics"><div><dt>连续回升命中率</dt><dd>' +
      percent(improved.paired_rate, 2) + '</dd></div><div><dt>低位反弹命中率</dt><dd>' +
      percent(improved.paired_reference_rate, 2) + '</dd></div><div><dt>配对命中率差</dt><dd>' +
      points(improved.paired_delta) + ' <small>pp</small></dd></div></dl><p class="note">以上仅比较双方均有可测候选的 ' +
      escapeHtml(improved.paired_periods ?? "—") + ' 个信号期。' + interval + '</p>' : '';
    const rows = results.map(s => {
      const ci = known(s.ci_low) && known(s.ci_high) ? points(s.ci_low) + " 至 " + points(s.ci_high) : "—";
      return [s.label || label(s.strategy), s.active_periods, (s.measured ?? "—") + "/" + (s.selected ?? "—"),
        percent(s.continued_rate,2), points(s.mean_excess_return), s.paired_periods, points(s.paired_delta), ci];
    });
    return '<article class="panel report-panel"><h2>' + escapeHtml(p.label || p.id) + '</h2><p>' +
      escapeHtml(p.period_start) + ' 至 ' + escapeHtml(p.period_end) + '　·　股票池 ' +
      escapeHtml(p.universe_size ?? "—") + ' 只　·　' + escapeHtml(p.periods ?? "—") + ' 个信号期</p>' + summary + poolComparison +
      (rows.length ? '<details class="strategy-breakdown"><summary>各策略明细</summary><p class="note">明细中的持续上涨率按各策略自己的可测信号期等权。</p>' +
        reportTable(["策略","有候选期数","可测/入选","持续上涨率","平均超额 (pp)","配对期数","命中率差 (pp)","约 95% 区间 (pp)"],rows) + '</details>' :
        '<p class="empty">该样本暂无可测策略。</p>') + '</article>';
  }).join("");
  const verdict = report.verdict ? '<article class="panel report-panel verdict"><h2>验证结论</h2><p>' +
    escapeHtml(report.verdict) + '</p></article>' : "";
  html("validation-content", verdict + panels + '<p class="report-intro">pp 表示百分点。各策略与低位反弹策略比较命中率，只配对双方都有可测候选的日期。约 95% 区间按连续 3 期区块法估计。</p>' +
    (report.note ? '<p class="report-intro">' + escapeHtml(report.note) + '</p>' : ''));
}

async function init() {
  try {
    data = await readDashboard();
    showWarnings(data);
    html("signal-date", data.dates.length ? data.dates.map(d => '<option>' + escapeHtml(d) + '</option>').join("") : '<option>暂无日期</option>');
    $("signal-date").disabled = !data.dates.length;
    $("signal-date").addEventListener("change", changeDate);
    for (const id of ["strategy","search"]) $(id).addEventListener(id === "search" ? "input" : "change", () => {page=0;renderList();});
    $("prev").addEventListener("click", () => {page--;renderList();});
    $("next").addEventListener("click", () => {page++;renderList();});
    addEventListener("hashchange", () => {
      setTab();
      refreshReports();
    });
    for (const button of document.querySelectorAll(".refresh")) button.addEventListener("click", refreshReports);
    changeDate();
    renderDiagnosis();
    renderValidation();
    renderRelapses();
    renderConfirmation();
    $("loading").hidden = true;
    setTab();
  } catch {
    $("loading").textContent = "无法读取研究数据，请检查本地服务后刷新页面。";
  }
}
init();
