const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../src/quant_assistant/web/app.js"), "utf8")
  .replace(/init\(\);\s*$/, "");

function client(replies = []) {
  const elements = new Map(), timers = new Map(), requests = [];
  let nextId = 0;
  function getElementById(id) {
    if (!elements.has(id)) {
      elements.set(id, {value: "", hidden: false, textContent: "", dataset: {},
        setAttribute(key, value) { this[key] = value; }});
    }
    return elements.get(id);
  }
  const app = vm.createContext({
    document: {getElementById}, assert,
    setTimeout(fn) { timers.set(++nextId, fn); return nextId; },
    clearTimeout(id) { timers.delete(id); },
    async fetch(url, options) {
      requests.push([url, options]);
      const next = replies.shift();
      if (next instanceof Error) throw next;
      return {ok: true, json: async () => next};
    }
  });
  vm.runInContext(source, app);
  const run = expression => vm.runInContext(expression, app);
  return {run, getElementById, requests, timers, async poll() {
    const [id, fn] = timers.entries().next().value;
    timers.delete(id);
    await fn();
  }};
}

test("low-recovery list keeps strength and experimental-only picks out of its main list", () => {
  const app = client();
  app.run(`
    const records = [
      {symbol:"L",strategy:"recovery"}, {symbol:"L",strategy:"low_breakout"},
      {symbol:"X",strategy:"low_breakout"}, {symbol:"S",strategy:"high52"}
    ];
    assert.equal(candidateRows(records, "").map(r => r.symbol).join(","), "L,L");
    assert.equal(candidateRows(records, "low_breakout").map(r => r.symbol).join(","), "L,X");
    scope = "strength";
    assert.equal(candidateRows(records, "").map(r => r.symbol).join(","), "S");
    scope = "all";
    assert.equal(candidateRows(records, "").length, 4);
  `);
});

test("one POST, one polling timer, and a dashboard reload on completion", async () => {
  const app = client([{status:"running", message:"已读取 50/300 只股票"},
    {status:"running", message:"筛选中"}, {status:"success", trade_date:"2026-11-30", counts:{trend:4}},
    {dates:["2026-11-30","2026-11-27"]}]);
  app.run(`data = {dates:["2026-11-27"]};
    readDashboard = async () => (await fetch("/api/dashboard", {})).json();
    showDashboard = (latest, day) => { data = latest; $("signal-date").value = day; };`);
  await Promise.all([app.run('updateMarket("POST")'), app.run('updateMarket("POST")')]);
  assert.equal(app.requests.length, 1);
  assert.equal(app.requests[0][1].body, "{}");
  assert.equal(app.timers.size, 1);
  assert.match(app.getElementById("market-state").textContent, /50\/300/);
  await app.poll();
  assert.equal(app.timers.size, 1);
  await app.poll();
  assert.equal(app.timers.size, 0);
  assert.equal(app.getElementById("signal-date").value, "2026-11-30");
  assert.equal(app.getElementById("update-market").disabled, false);
  assert.match(app.getElementById("market-state").textContent, /4 条策略入选/);
});

test("the low view sorts by price position, supports volatility and name, and keeps strategy ranks", () => {
  const app = client();
  app.run(`
    const day = "2026-11-27";
    $("signal-date").value = day; $("search").value = ""; $("strategy").value = "";
    data = {dates:[day], runs:{}, candidates:[
      {date:day,symbol:"A",name:"AAA",strategy:"recovery",rank:1,range_position:.35,volatility:.25},
      {date:day,symbol:"B",name:"BBB",strategy:"recovery",rank:2,range_position:.2,volatility:.31},
      {date:day,symbol:"C",name:"CCC",strategy:"defensive",rank:1,range_position:.3,volatility:.16}
    ]};
    renderDetail = () => {};
    renderList();
    const order = () => [...$("stocks").innerHTML.matchAll(/class="stock-name"[^>]*>([^<]+)/g)].map(m => m[1]).join(",");
    assert.equal($("stock-sort").value,"range");
    assert.equal(order(),"BBB,CCC,AAA");
    $("stock-sort").value="volatility"; renderList();
    assert.equal(order(),"CCC,AAA,BBB");
    $("stock-sort").value="name"; renderList();
    assert.equal(order(),"AAA,BBB,CCC");
    $("strategy").value="recovery"; renderList();
    assert.equal($("stock-sort").value,"rank");
    assert.equal(order(),"AAA,BBB");
  `);
});

test("a dropped POST reconnects by GET and a restored running job also polls by GET", async () => {
  const app = client([new Error("connection reset"), {status:"running",message:"读取财报"},
    {status:"error",message:"行情源暂时不可用"}]);
  app.run('data = {dates:["2026-11-27"]}');
  await app.run('updateMarket("POST")');
  await app.poll();
  await app.poll();
  assert.deepEqual(app.requests.map(([,o]) => o.method), ["POST","GET","GET"]);
  assert.equal(app.getElementById("market-state").textContent, "行情源暂时不可用");
  assert.equal(app.getElementById("update-market").disabled, false);
  const restored = client([{status:"running",message:"读取行情"}]);
  restored.run('data = {dates:[]}');
  await restored.run('updateMarket("GET")');
  assert.equal(restored.timers.size, 1);
  assert.equal(restored.requests[0][1].method, "GET");
});

test("the offline update button only opens the launcher instructions", () => {
  const app = client();
  app.run('offline = {}; $("offline-update").hidden = true; connectUpdate(); $("update-market").onclick()');
  assert.equal(app.getElementById("offline-update").hidden, false);
  assert.equal(app.requests.length, 0);
});

test("candidate evidence names its cohort and report details load only on demand", async () => {
  const reports = {validation:{panels:[]}, relapses:{events:[]}, warnings:[]};
  const app = client([reports]);
  app.run(`data = {warnings: [], validation:{panels:[{label:"历史沪深 300",universe_size:120,
    strategies:[{strategy:"recovery",mean_excess_return:.01}]}]}};
    assert.match(strategyEvidence("recovery"), /历史沪深 300（120 只）/);
    document.querySelectorAll = () => [];
    let tab = "candidates"; currentTab = () => tab;
    let renders = []; renderRelapses = renderDiagnosis = () => renders.push("diagnosis");
    renderConfirmation = renderValidation = () => renders.push("validation");
    showWarnings = () => {}; marketPool = "mainland_a";`);
  await app.run('refreshReports()');
  assert.equal(app.requests.length, 0);
  await app.run('tab = "diagnosis"; refreshReports()');
  assert.deepEqual(app.requests.map(([url]) => url), ["/api/reports?pool=mainland_a"]);
  assert.equal(app.run('renders.join(",")'), "diagnosis,diagnosis");
  await app.run('tab = "validation"; refreshReports()');
  assert.equal(app.requests.length, 1);
  assert.equal(app.run('renders.join(",")'), "diagnosis,diagnosis,validation,validation");
});
