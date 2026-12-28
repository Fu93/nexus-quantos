(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const data = JSON.parse(byId("review-data").textContent);
  const {holdings, series, metrics: stats} = data;
  let en = new URLSearchParams(location.search || location.hash.slice(1)).get("lang") === "en";
  const t = (zh, english) => en ? english : zh;
  const set = (id, val) => { byId(id).textContent = val; };
  const element = (tag, val, cls) => {
    const node = document.createElement(tag);
    if (val != null) node.textContent = val;
    if (cls) node.className = cls;
    return node;
  };
  const num = (x, dec = 2, sign = false) => Number.isFinite(x)
    ? x.toLocaleString("en-US", {minimumFractionDigits:dec, maximumFractionDigits:dec, signDisplay:sign ? "exceptZero" : "auto"})
    : "—";
  const pct = (x, d = 2, signed = false) => Number.isFinite(x) ? num(x, d, signed) + "%" : "—";
  const money = (x, dec = 0) => (x < 0 ? "−" : "") + "NT$" + num(Math.abs(x), dec);
  const share = w => pct(w * 100, Math.abs(w * 100 - Math.round(w * 100)) < 1e-8 ? 0 : 2);
  const pp = x => Number.isFinite(x) ? num(x) + " pp" : "—";
  const at = series.length - 1;
  let high = 100;
  const indexDrawdown = series.map(r => { high = Math.max(high, r.taiex); return (r.taiex / high - 1) * 100; });
  let isDrawdown = false, cursor = at;
  const plot = byId("plot"), svg = byId("svg");
  let geometry;
  const points = i => isDrawdown ? [series[i].drawdown_pct, indexDrawdown[i]] : [series[i].portfolio, series[i].taiex];
  function shape(tag, attrs, parent = svg, content = null) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
    if (content !== null) node.textContent = content;
    parent.append(node);
    return node;
  }
  function select(i) {
    if (!geometry) return;
    const {x,y,top,bottom} = geometry;
    cursor = Math.min(at, Math.max(0, i));
    const values = points(cursor);
    const label = values.map(v => isDrawdown ? pct(v) : num(v));
    set("point-date", series[cursor].date);
    set("pv", label[0]);
    set("iv", label[1]);
    plot.setAttribute("aria-valuenow", cursor);
    plot.setAttribute("aria-valuetext", series[cursor].date + t(" 組合 ", " Portfolio ") + label[0] + " TAIEX " + label[1]);
    const focus = byId("plot-focus");
    focus.replaceChildren();
    shape("line", {x1:x(cursor),x2:x(cursor),y1:top,y2:bottom,stroke:"#aec0be","stroke-dasharray":"2 4"}, focus);
    [1,0].forEach(k => shape("circle", {cx:x(cursor),cy:y(values[k]),r:4.3,stroke:"#132a2f","stroke-width":1.6,
      fill:k ? "var(--teal)" : "var(--amber)"}, focus));
  }
  function draw() {
    const w = plot.clientWidth, h = plot.clientHeight;
    if (!w || !h) return;
    const left = isDrawdown ? 42 : 34, right = w - 8, top = 14, bottom = h - 32;
    const all = series.map((_, i) => points(i));
    const max = Math.max(...all.flat()), min = Math.min(...all.flat());
    const unit = Math.max((max - min) / 4, .01);
    const power = 10 ** Math.floor(Math.log10(unit));
    const step = [1,2,2.5,5,10].map(v => v * power).find(v => v >= unit) || power * 10;
    const lo = Math.floor(min / step) * step;
    const hi = Math.max(Math.ceil(max / step) * step, lo + step);
    const x = i => left + i * (right - left) / at;
    const y = v => top + (hi - v) * (bottom - top) / (hi - lo);
    geometry = {left,right,top,bottom,x,y};
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    svg.replaceChildren();
    const font = {"font-size":11,fill:"#b2c9c8"};
    const digits = step < 1 ? 2 : step % 1 ? 1 : 0;
    for (let k = 0; k <= Math.round((hi - lo) / step); k++) {
      const level = lo + k * step;
      const base = level === (isDrawdown ? 0 : 100);
      shape("line", {x1:left,x2:right,y1:y(level),y2:y(level),stroke:base?"#628084":"var(--grid)",
        "stroke-dasharray":base ? "5 3" : "none"});
      shape("text",{...font,x:left-7,y:y(level)+4,"text-anchor":"end"},svg,num(level,digits)+(isDrawdown?"%":""));
    }
    const count = Math.min(6, Math.max(2, Math.floor((right-left)/87)));
    for (let i = 0; i <= count; i++) {
      const j = Math.round(at*i/count);
      const day = series[j].date;
      const label = data.sessions > 200 ? day.slice(0,7) : day.slice(5).replace("-","/");
      shape("text",{...font,x:x(j),y:h-8,"text-anchor":i===0?"start":i===count?"end":"middle"},svg,label);
    }
    [1,0].forEach(k => {
      const line = all.map((v,i) => (i ? "L" : "M") + x(i).toFixed(2) + "," + y(v[k]).toFixed(2)).join(" ");
      const color = k ? "var(--teal)" : "var(--amber)";
      if (!k) {
        const base = isDrawdown ? y(0) : bottom;
        shape("path",{d:line+` L${right},${base} L${left},${base} Z`,fill:color,opacity:.058});
      }
      shape("path",{d:line,stroke:color,fill:"none","stroke-width":k?1.8:2.5,
        "stroke-linecap":"round","stroke-linejoin":"round","stroke-dasharray":k?"5 3":"none"});
    });
    shape("g",{id:"plot-focus"});
    select(cursor);
  }
  function mode(down) {
    isDrawdown = down;
    byId("growth").setAttribute("aria-pressed", !down);
    byId("drawdown").setAttribute("aria-pressed", down);
    plot.setAttribute("aria-label", down ? t("比較回撤","Compare drawdowns") : t("比較淨值","Compare growth"));
    set("chart-note", down ? t("相對各自的前期高點。左右鍵可逐日查看。","From each peak. Use arrow keys to inspect days.")
      : t("期初設為 100。左右鍵可逐日查看。","Starts at 100. Use arrow keys to inspect days."));
    draw();
  }
  byId("growth").onclick = () => mode(false);
  byId("drawdown").onclick = () => mode(true);
  byId("trough").onclick = () => {
    cursor = series.findIndex(day => day.date === stats.trough_date);
    mode(true);
    plot.focus({preventScroll:true});
  };
  plot.setAttribute("aria-valuemax", at);
  plot.onkeydown = e => {
    const options = {Home:0, End:at, ArrowLeft:cursor-1, ArrowRight:cursor+1, ArrowDown:cursor-1, ArrowUp:cursor+1};
    if (Object.hasOwn(options,e.key)) {e.preventDefault();select(options[e.key]);}
  };
  plot.onpointermove = plot.onpointerdown = e => {
    if (!geometry) return;
    const {left,right} = geometry;
    select(Math.round((e.clientX - plot.getBoundingClientRect().left - left) / (right - left) * at));
  };
  new ResizeObserver(draw).observe(plot);
  window.addEventListener("beforeprint", draw);
  window.addEventListener("afterprint", draw);

  function table(id, headers, rows, label) {
    const tbl = element("table");
    tbl.setAttribute("aria-label", label);
    const head = tbl.createTHead().insertRow();
    for (const h of headers) {
      const col = element("th", h);
      col.scope = "col";
      head.append(col);
    }
    const body = tbl.createTBody();
    for (const values of rows) {
      const row = body.insertRow();
      values.forEach((value, i) => {
        const cell = row.insertCell();
        cell.dataset.label = headers[i];
        cell.textContent = value;
      });
    }
    byId(id).replaceChildren(tbl);
  }
  function metrics() {
    const group = byId("stats");
    group.replaceChildren();
    for (const [label, value, detail] of [
      [t("期間價格報酬","Price return"),pct(stats.return_pct,2,true),"TAIEX  "+pct(stats.index_return_pct,2,true)],
      [t("年化波動率","Annual volatility"),pct(stats.annual_volatility_pct),t("每日波動 ","Daily volatility ")+pct(stats.daily_volatility_pct)],
      [t("最大回撤","Max drawdown"),pct(stats.drawdown_pct),stats.trough_date],
      [t("市場敏感度 β","Market beta"),num(stats.beta,3),t("下跌日 β ","Down beta ")+num(stats.down_beta,3)+
        t(" · "+stats.down_count+" 日"," · "+stats.down_count+" days")],
    ]) {
      const cell = element("div",null,"metric");
      cell.append(element("span",label),element("strong",value),element("small",detail));
      group.append(cell);
    }
    const list = byId("risk-list");
    list.replaceChildren();
    const denom = holdings.reduce((total,row) => total+Math.abs(row.risk_contribution_pp || 0),0);
    const ranked = [...holdings].sort((a,b) => Math.abs(b.risk_contribution_pp) - Math.abs(a.risk_contribution_pp));
    for (const row of ranked) {
      const item = element("div"), desc = element("div",null,"risk-label"), bar = element("div",null,"bar");
      desc.append(element("b",row.code),element("span",t("權重 ","Weight ")+share(row.weight)),
        element("strong",pp(row.risk_contribution_pp)));
      const fill = element("i");
      fill.dataset.sign = row.risk_contribution_pp < 0 ? "negative" : "positive";
      fill.style.width = (denom ? Math.abs(row.risk_contribution_pp)/denom * 100 : 0) + "%";
      bar.append(fill);
      item.append(desc,bar);
      list.append(item);
    }
    if (data.cash_weight > 0) {
      const row = element("div",null,"risk-label");
      row.append(element("b",t("現金","Cash")),element("span",t("權重 ","Weight ")+share(data.cash_weight)),
        element("strong","0.00 pp"));
      list.append(row);
    }
    set("total", pct(stats.annual_volatility_pct));
  }
  const sectors = {"半導體業":"Semiconductors","航運業":"Shipping","其他電子業":"Other electronics",
      "電腦及週邊設備業":"Computers","電子零組件業":"Components","水泥工業":"Cement","金融保險業":"Finance",
      "通信網路業":"Communications","電子通路業":"Distribution"};
  function tables() {
    const stock = t("代號","Symbol"), weight = t("權重","Weight"), close = t("期末收盤","Close");
    const beta = t("整體 β","Beta"), down = t("下跌日 β","Down β");
    const date = t("資料截止日","Latest data");
    const industry = name => name ? (en ? sectors[name] || name : name) : "—";
    table("holdings",[stock,t("產業","Industry"),weight,close,t("價格報酬","Return"),beta,down,date], holdings.map(h => [
      h.code, industry(h.sector), share(h.weight), num(h.close_twd), pct(h.return_pct,2,true), num(h.beta,3), num(h.down_beta,3),
      data.last_observations[h.code],
    ]), t("持倉明細","Portfolio holdings"));
    byId("holdings").classList.add("table");
    set("last",t("期末價採用共同收盤日 ","All positions priced on ")+data.end);
    const dates = Array.from(new Set(holdings.map(h => h.classification_date).filter(Boolean))).sort();
    const sectorNote = data.sectors.map(g => industry(g.sector)+" "+share(g.weight));
    if (data.unclassified_weight > 0) sectorNote.push(t("未分類 ","Unclassified ")+share(data.unclassified_weight));
    if (dates.length) sectorNote.push(t("分類快照僅供參考 ","Classification snapshot for reference ")+dates.join(", "));
    set("classification", sectorNote.join("   ·   "));
    table("alternatives",[t("合約","Contract"),t("口數","Count"),t("剩餘曝險","Exposure left")],
      data.short_scenarios.map(h => [h.contract,num(h.short_contracts,0),money(h.remaining_exposure_twd)]),
      t("三種獨立試算","Separate short scenarios"));
    table("ledger",[t("交易日","Date"), t("組合淨值","Portfolio"), "TAIEX", t("組合日報酬","Portfolio day"),
      t("指數日報酬","TAIEX day"), t("組合回撤","Drawdown")],
      series.map(day => [day.date,num(day.portfolio),num(day.taiex),pct(day.portfolio_return_pct,2,true),
        pct(day.taiex_return_pct,2,true),pct(day.drawdown_pct)]), t("每日明細","Daily values"));
  }
  function shock() {
    const change = Number(byId("shock").value);
    const effect = change * stats.beta;
    set("move", pct(change,1,true));
    set("delta", money(data.capital_twd * effect / 100));
    set("pct", pct(effect,2,true));
    byId("shock").setAttribute("aria-valuetext", pct(change,1,true));
  }
  byId("shock").oninput = shock;
  function context() {
    const sample = data.source === "demo_csv";
    set("source", sample ? t("內附範例","Demo sample") : t("本機行情","Local prices"));
    set("period", data.start+"  –  "+data.end);
    set("window", t(data.sessions+" 個交易日",data.sessions+" sessions"));
    set("capital", money(data.capital_twd, data.capital_twd % 1 ? 2 : 0));
    set("mix", t("持倉 ","Invested ")+share(1-data.cash_weight)+"   ·   "+t("現金 ","Cash ")+share(data.cash_weight));
    set("index", data.end+"   ·   TAIEX  "+num(data.index_points));
    set("shock-note", t("市場曝險 ","Beta exposure ")+money(stats.beta_exposure_twd)+t(
      "。這是線性估算，未包含個股事件。",". Linear sensitivity excludes company-specific moves."));
    set("method", t(
      "每個交易日收盤後假設回復相同權重，現金報酬為零。以原始收盤計算價格報酬，不含股息、費稅或交易衝擊。除權息與分割會影響結果。年化波動率採樣本標準差乘以 √252，回撤包含期初淨值。",
      "The portfolio resets to fixed weights each day. Cash earns zero. Raw closing prices exclude dividends, fees, taxes and impact. Corporate actions can distort returns. Annual volatility uses the sample standard deviation times √252. Drawdown includes the starting value."));
    set("fit",t("以相同交易日的組合與指數報酬做含截距線性迴歸，上下跌日分開估計，各需至少 5 筆且指數報酬有變異。波動貢獻按各檔權重及與組合的共變異數計算，可為負值。缺資料以破折號顯示。",
      "Beta comes from a regression on matched TAIEX returns with an intercept. Up and down fits each require five or more days and variation in index returns. Risk contributions use weights and covariance with the portfolio. They can be negative. A dash marks an unavailable value.")+
      "   R² "+num(stats.r_squared,3)+"   ·   "+t("上漲日 β ","Up beta ")+num(stats.up_beta,3)+"   ·   "+t("年化追蹤誤差 ","Annual tracking error ")+pct(stats.tracking_error_pct));
    const style = data.style_scenario;
    set("style",style.status === "SCENARIO" ? t(
      "五因子情境使用固定共變異數與單指數殘差估計，模型假設下的年化波動率為 ",
      "The five-factor scenario assumes fixed factor covariance and single-index residual risk. Its modeled annual volatility is ")+pct(style.annual_volatility_pct)+"."
      : t("五因子試算缺少輸入資料。","Five-factor scenario unavailable. ")+
        Object.entries(style.missing).map(([k,fields]) => k+" "+fields.join(", ")).join(" · "));
  }

  function download(ext, content, type) {
    const link = element("a");
    link.href = URL.createObjectURL(new Blob([content], {type:type+";charset=utf-8"}));
    link.download = "QuantOS-risk-"+data.end+"."+ext;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }
  byId("csv").onclick = () => {
    const columns = ["date","portfolio_base_100","taiex_base_100","portfolio_return_pct","taiex_return_pct",
      "portfolio_drawdown_pct","taiex_drawdown_pct",...holdings.map(h => "return_"+h.code+"_pct")];
    const lines = series.map((s,i) => [s.date,s.portfolio,s.taiex,s.portfolio_return_pct,s.taiex_return_pct,
      s.drawdown_pct,indexDrawdown[i],...holdings.map(h => s.returns_pct[h.code])]);
    download("csv","\ufeff"+[columns,...lines,[]].map(values => values.join(",")).join("\r\n"),"text/csv");
  };
  byId("json").onclick = () => download("json",JSON.stringify(data,null,2),"application/json");
  function render() {
    document.documentElement.lang = en ? "en" : "zh-Hant";
    document.title = t("持倉風險分析","Portfolio risk")+" · "+data.end+" · QuantOS";
    document.querySelectorAll("[data-t]").forEach(node => {
      const [zh, english] = node.dataset.t.split("|");
      node.textContent = t(zh,english);
    });
    set("locale",en ? "中文" : "EN");
    byId("locale").setAttribute("aria-label",en?"切換為繁體中文":"Switch to English");
    byId("modes").setAttribute("aria-label",t("圖表類別","Chart mode"));
    context();
    metrics();
    tables();
    shock();
    mode(isDrawdown);
  }
  byId("locale").onclick = () => {en = !en;render();};
  render();
})();
