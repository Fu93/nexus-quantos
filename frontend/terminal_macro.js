/* ARB is a global comparison, irrespective of the equity selected in the other tiles. */
(() => {
  "use strict";
  const finite = Number.isFinite;
  const positive = v => finite(v) && v > 0;
  const isDay = s => /^\d{4}-\d{2}-\d{2}$/.test(s) && Number.isFinite(Date.parse(s)) &&
    new Date(s).toISOString().slice(0, 10) === s;
  const fmt = (n, places = 2) => finite(n) ? n.toLocaleString("en-US", {
    minimumFractionDigits: places, maximumFractionDigits: places
  }) : "—";
  const signed = (n, unit = "") => finite(n) ? (n > 0 ? "+" : "") + fmt(n) + unit : "—";
  const element = (tag, cls, text) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text != null) el.textContent = text;
    return el;
  };
  function button(id, text, click) {
    const b = element("button", "", text);
    b.id = id;
    b.type = "button";
    b.addEventListener("click", click);
    return b;
  }
  function group(cls, ...nodes) {
    const parent = element("div", cls);
    parent.append(...nodes);
    return parent;
  }
  function metric(label, value, tone = "") {
    return group("mc-stat", element("span", "", label), element("strong", tone, value));
  }
  function checked(rows) {
    return Array.isArray(rows) && rows.length <= 60 && rows.every((r, i) => r && isDay(r.date)
      && (!i || r.date > rows[i-1].date) && [r.adr_usd, r.tw_close, r.usdtwd_rate].every(positive)
      && finite(r.premium_pct) && Math.abs((r.adr_usd * r.usdtwd_rate / 5 / r.tw_close - 1) * 100 - r.premium_pct) < 1e-5
      && Number.isInteger(r.sample_size) && r.sample_size >= 0 && r.sample_size <= 60
      && (r.z_score === null ? r.mean === null && r.lower_2std === null && r.upper_2std === null :
        r.sample_size >= 10 && [r.z_score,r.mean,r.lower_2std,r.upper_2std].every(finite)
        && r.lower_2std <= r.mean && r.mean <= r.upper_2std));
  }
  function download(rows) {
    const keys = ["date","tw_close","adr_usd","usdtwd_rate","premium_pct","sample_size","mean","std",
      "lower_2std","upper_2std","z_score"];
    const csv = [keys.join(","), ...rows.map(r =>
      keys.map(k => k === "date" || finite(r[k]) ? r[k] : "").join(","))].join("\r\n");
    const anchor = element("a");
    anchor.download = `tsm-2330-${rows.at(-1).date}.csv`;
    anchor.href = URL.createObjectURL(new Blob([csv + "\r\n"], {type: "text/csv;charset=utf-8"}));
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(anchor.href), 1200);
  }

  // One horizontal step per matched observation. Gaps in the rolling baseline stay blank.
  function plot(rows, selected, alt, choose, width) {
    const size = Math.max(280, Math.min(width || 600, 870));
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 " + size + " 144");
    svg.setAttribute("aria-label", alt);
    svg.setAttribute("role", "img");
    const add = (tag, attrs, text) => {
      const el = document.createElementNS(svg.namespaceURI, tag);
      for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
      if (text) el.textContent = text;
      svg.append(el);
    };
    const values = rows.flatMap(r => [r.premium_pct,r.lower_2std,r.upper_2std]).filter(finite);
    const lo = Math.min(...values), hi = Math.max(...values);
    const margin = Math.max(0.05, (hi - lo) * .055);
    const x = i => rows.length === 1 ? (size + 53) / 2 : 65 + i / (rows.length - 1) * (size - 77);
    const y = price => 117 - (price - lo + margin) / (hi - lo + margin * 2) * 108;
    const xy = (i, key) => [x(i), y(rows[i][key])].join(",");
    for (const value of new Set([lo,(hi+lo)/2,hi])) {
      add("line", {x1:65, x2:size-12, y1:y(value), y2:y(value), stroke:"#263952"});
      add("text", {x:57, y:y(value)+4, fill:"#a7bbd3", "text-anchor":"end"}, fmt(value, 1)+"%");
    }
    let run = [];
    for (let i = 0; i <= rows.length; i++) {
      if (finite(rows[i]?.mean)) run.push(i);
      else if (run.length) {
        const edge = run.map(i => xy(i,"upper_2std")).concat(run.slice().reverse().map(i => xy(i,"lower_2std")));
        add("polygon", {points:edge.join(" "), fill:"#5d8edc", opacity:0.21});
        add("polyline", {points:run.map(i => xy(i,"mean")).join(" "), stroke:"#95acc6",
          fill:"none", "stroke-dasharray":"4 4"});
        run = [];
      }
    }
    add("polyline", {points:rows.map((_, i) => xy(i,"premium_pct")).join(" "),
      stroke:"#60e6d3", fill:"none", "stroke-width":2, "stroke-linejoin":"round"});
    add("line", {x1:x(selected), x2:x(selected), y1:4, y2:118, stroke:"#ffc568"});
    add("circle", {cx:x(selected), cy:y(rows[selected].premium_pct), r:4, fill:"#ffc568"});
    add("text", {x:65, y:139, fill:"#a7bbd3"}, rows[0].date);
    if (rows.length > 1) add("text", {x:size-12, y:139, fill:"#a7bbd3", "text-anchor":"end"}, rows.at(-1).date);
    svg.addEventListener("click", e => {
      const ctm = svg.getScreenCTM();
      if (!ctm) return;
      const location = new DOMPoint(e.clientX, e.clientY).matrixTransform(ctm.inverse());
      choose(Math.max(0, Math.min(rows.length-1, Math.round((location.x-65) / (size-77) * (rows.length-1)))));
    });
    return svg;
  }

  function validCurve(report) {
    const integer = n => Number.isSafeInteger(n) && n >= 0;
    return report?.status === "OK" && ["TAIFEX_SNAPSHOT","TAIFEX_OPENAPI"].includes(report.source)
      && isDay(report.trade_date) && (report.spot === null || positive(report.spot))
      && report.basis_type === "SETTLEMENT_MINUS_TAIEX_CLOSE"
      && Array.isArray(report.contracts) && report.contracts.length === 6
      && report.contracts.every((q, i, all) => q && typeof q.month === "string" && /^[0-9]{4}(0[1-9]|1[0-2])$/.test(q.month)
        && isDay(q.expiry) && q.expiry >= report.trade_date && q.expiry.slice(0,7).replace("-","") === q.month
        && (!i || all[i-1].month < q.month) && positive(q.settlement)
        && [q.open_interest,q.volume].every(integer) && (q.night_volume === null || integer(q.night_volume))
        && (q.last === null || positive(q.last) && q.volume > 0)
        && (q.night_last === null || positive(q.night_last) && q.night_volume > 0)
        && (report.spot === null ? q.basis === null
          : finite(q.basis) && Math.abs(q.basis - (q.settlement - report.spot)) < .005001));
  }

  function exportContracts(report) {
    if (!validCurve(report)) return;
    const header = ["trade_date","source","month","expiry","taiex_close","settlement","basis_settle",
      "regular_last","basis_last","volume","open_interest","prior_night_last","prior_night_volume"];
    const csv = [header.join(","), ...report.contracts.map(q => [
      report.trade_date, report.source, q.month, q.expiry, report.spot, q.settlement, q.basis, q.last,
      q.last && report.spot ? (q.last - report.spot).toFixed(2) : null,
      q.volume, q.open_interest, q.night_last, q.night_volume
    ].join(","))].join("\r\n");
    const a = element("a");
    a.download = "TX-" + report.trade_date + ".csv";
    a.href = URL.createObjectURL(new Blob([csv + "\r\n"], {type:"text/csv;charset=utf-8"}));
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1200);
  }

  function mount(root, t, onPage) {
    const note = text => element("p", "mc-note", text);
    const info = element("span", "mc-info", t("查詢收盤資料…", "Checking closes…"));
    const panes = {parity: group(""), history: group(""), contracts: group(""), night: group("")};
    const titles = {parity: t("ADR 換算", "ADR parity"), history:t("歷史溢價", "History"), contracts:t("台指期", "TX curve"), night:t("夜盤情境", "Night TX")};
    const tabs = group("mc-tabs");
    for (const [key, panel] of Object.entries(panes)) {
      panel.id = "mcPanel-" + key;
      const b = button("mcTab-" + key, titles[key], () => select(key));
      b.setAttribute("aria-controls", panel.id);
      tabs.append(b);
    }
    let rows = [], page = "parity", edited = false, revision = 0, active = null;
    let resize = null;
    const inputs = {};
    function field(key, title, min=0.000001, max=1e8) {
      const label = element("label");
      const box = inputs[key] = element("input");
      Object.assign(box, {id:"mc-"+key, type:"number", required:true, step:"any", min, max,
        inputMode:min < 0 ? "text" : "decimal", placeholder:"—", autocomplete:"off"});
      label.append(element("span","",title), box);
      return label;
    }
    const spot = field("tsmc_close_twd", t("2330 現貨 · 元", "2330 · TWD"));
    const usd = field("tsm_adr", "TSM · USD");
    const fx = field("fx", "USD/TWD");
    const common = group("mc-inputs", spot, usd, fx);
    const values = element("div", "mc-stats");
    const message = element("div", "mc-note");
    message.setAttribute("role","status");
    const source = element("span", "mc-info", t("自訂試算", "Manual scenario"));
    const latest = button("mcLatest", t("帶入最近同日收盤", "Use latest match"), () => apply(rows.at(-1)));
    const reset = button("mcClear", t("清除", "Clear"), () => {
      for (const box of Object.values(inputs)) box.value = "";
      edited = true;
      source.textContent = t("自訂試算", "Manual scenario");
      refresh();
    });
    const actions = group("mc-row", source, group("mc-buttons", latest, reset));
    const sensitivity = group("mc-sensitivity");
    panes.parity.append(values, message, sensitivity,
      note(t("一份 TSM 代表五股台積電。折算價等於 ADR 美元價 × 匯率 ÷ 5。未扣換股費、稅和交易成本。",
        "One ADR represents five common shares. Multiply the USD quote by USD/TWD and divide by 5. Fees and taxes are excluded.")));
    const future = group("mc-foot");
    const model = element("form","mc-model");
    const tx = field("night_tx",t("夜盤 TX · 點","Night TX · pts"));
    const ref = field("reference_tx",t("同合約參考價","Contract reference"));
    const us = field("nasdaq_pct",t("那指變動 %","Nasdaq 100 Δ %"), -100, 1e6);
    const premium = field("structural_premium_pct",t("假設溢價 %","Assumed premium %"),-99.999,1e6);
    const compute = element("button","mc-primary",t("試算夜盤價差","Model TX spread"));
    compute.type="submit";
    const nightStatus = group("mc-note");
    nightStatus.setAttribute("role","status");
    const nightResult = group("mc-stats");
    model.append(group("mc-inputs mc-four", tx, ref, us, premium), compute);
    panes.night.append(model, nightStatus, nightResult,
      note(t("敏感度假設為台積電每變動 1 元影響 8.35 點，其餘科技股比重 65%、β 為 0.60。請輸入同一 TX 合約的夜盤價格與參考價。",
        "The scenario uses 8.35 index points per TWD, a 65% tech weight and a beta of 0.60. Use the same TX contract for both prices.")));
    const heading = element("b","");
    const mast = group("mc-row", heading, info);
    root.replaceChildren(mast, tabs, common, actions, ...Object.values(panes), future);
    root.addEventListener("input", event => {
      if (!common.contains(event.target) && !model.contains(event.target)) return;
      if (common.contains(event.target)) {
        edited = true;
        source.textContent = t("自訂試算", "Manual scenario");
      }
      refresh();
    });

    function select(key) {
      const changed = page !== key;
      page = key;
      root.dataset.page = page;
      heading.textContent = page === "contracts" ? t("台指期交割月份", "TX delivery months") : "TSM / 2330 · TXF";
      info.hidden = page === "contracts";
      if (changed) onPage?.(page);
      for (const [id, pane] of Object.entries(panes)) {
        pane.hidden = id !== page;
        tabs.querySelector("#mcTab-" + id).setAttribute("aria-pressed", String(page === id));
      }
      actions.hidden = common.hidden = page === "history" || page === "contracts";
      future.hidden = common.hidden || !future.childElementCount;
    }
    function apply(row) {
      if (!row) return;
      edited = true;
      inputs.tsmc_close_twd.value = row.tw_close;
      inputs.tsm_adr.value = row.adr_usd;
      inputs.fx.value = row.usdtwd_rate;
      source.textContent = row.date + t(" · 收盤試算"," · Close scenario");
      refresh();
    }
    function refresh() {
      revision++;
      active?.abort();
      compute.disabled = false;
      nightStatus.textContent = t("僅供敏感度分析。改動數值後請重新試算。", "Sensitivity only. Recalculate after editing.");
      nightResult.replaceChildren();
      sensitivity.replaceChildren();
      const [spot, adr, fx] = ["tsmc_close_twd","tsm_adr","fx"].map(key =>
        inputs[key].validity.valid ? inputs[key].valueAsNumber : null);
      const equivalent = adr && fx ? adr * fx / 5 : null;
      const premium = equivalent && spot ? 100 * (equivalent / spot - 1) : null;
      const parity = spot && fx ? spot * 5 / fx : null;
      values.replaceChildren(
        metric(t("每股折合 · 元","TWD per share"), fmt(equivalent), "mc-gold"),
        metric(t("溢價率","Premium"), signed(premium,"%"), "mc-sky"),
        metric(t("平價 ADR · USD","Parity · USD"), fmt(parity))
      );
      message.textContent = finite(premium)
        ? t("每股價差 ", "Difference per share ") + signed(equivalent - spot,t(" 元"," TWD"))
        : t("請填入現貨價、ADR 美元價及每美元可兌換的台幣金額。", "Enter a stock price, an ADR quote and TWD per US dollar.");
      if (!positive(equivalent) || !spot) return;
      const shifts = [-1,0,1];
      sensitivity.append(element("b", "", t("匯率 ↓  ADR →","FX ↓  ADR →")),
        ...shifts.map(v => element("b", "", (v > 0 ? "+" : "") + v + "%")));
      for (const x of shifts) {
        sensitivity.append(element("b","",fmt(fx*(1+x/100),4)));
        for (const y of shifts) {
          const pct = 100 * (equivalent * (1 + x/100) * (1 + y/100) / spot - 1);
          sensitivity.append(element("span", (!x && !y) ? "mc-base" : "",signed(pct,"%")));
        }
      }
    }
    model.addEventListener("submit", async event => {
      event.preventDefault();
      refresh();
      if (!Object.values(inputs).every(el => el.reportValidity())) return;
      const params = new URLSearchParams(Object.entries(inputs).map(([key, input]) => [key,String(input.valueAsNumber)]));
      const token = revision;
      const controller = active = new AbortController();
      compute.disabled = true;
      nightStatus.textContent = t("試算中…","Calculating…");
      try {
        const reply = await fetch("/api/terminal/arbitrage/night_tx?" + params, {signal:controller.signal});
        const result = await reply.json();
        if (token !== revision) return;
        const model = result.arbitrage;
        if (!reply.ok || result.status !== "success" || result.basis !== "SCENARIO" || !model ||
            ![model.implied_tsmc_twd, model.synthetic_tx_fair, model.basis_spread_pts].every(finite)
            || result.stock_source !== "caller" || result.tx_price_source !== "caller"
            || result.reference_tx_source !== "caller" || result.adr_source !== "caller") throw Error("NIGHT_UNAVAILABLE");
        const good = model.parity_consistent === true;
        nightResult.replaceChildren(
          metric(t("隱含股價 · 元","Implied TWD"), fmt(model.implied_tsmc_twd)),
          metric(t("模型 TX · 點", "Model TX"), good ? fmt(model.synthetic_tx_fair,1) : "—"),
          metric(t("夜盤 − 模型","TX − model"), good ? signed(model.basis_spread_pts) : "—", "mc-gold")
        );
        nightStatus.textContent = !good
          ? t("隱含價與現貨偏離過大，請核對輸入值。","Parity gap exceeds the model limit. Check the inputs.")
          : t("台積電影響 ", "TSMC impact ") + signed(model.tsmc_index_impact_pts)
            + t(" 點 · 科技股影響 ", " pts · Tech impact ") + signed(model.us_tech_beta_pts,t(" 點"," pts"));
      } catch {
        if (token === revision) nightStatus.textContent = t("無法試算，請檢查各欄數值。","Scenario unavailable. Check the inputs.");
      } finally {
        if (token === revision) compute.disabled = false;
      }
    });

    function renderHistory() {
      resize?.disconnect();
      const target = panes.history;
      if (!rows.length) {
        target.replaceChildren(note(t("沒有 2330、TSM 和 USD/TWD 的同日收盤組合。請先在研究環境匯入台股日報和 ADR 資料。",
          "No matched closes for 2330, TSM and USD/TWD. Import the Taiwan and ADR reports in your research workspace.")),
          element("code","","quantos sync --type quote"),element("code","","quantos sync --type adr"),
          note(t("歷史示範不連網。可用 ADR 換算頁手動試算。","The historical demo stays offline. Use ADR parity for manual scenarios.")));
        return;
      }
      const title = element("b");
      const chart = group("mc-chart");
      const slider = element("input");
      Object.assign(slider,{id:"mcDay",type:"range",min:0,max:rows.length-1,value:rows.length-1});
      slider.setAttribute("aria-label", t("選擇收盤日期", "Select close date"));
      slider.hidden = rows.length === 1;
      const stats = group("mc-stats");
      const baseline = note("");
      const show = i => {
        const row = rows[i];
        slider.value = i;
        slider.setAttribute("aria-valuetext", row.date);
        title.textContent = row.date + "  " + signed(row.premium_pct,"%") +
          (finite(row.z_score) ? "  ·  " + signed(row.z_score,"σ") : "");
        chart.replaceChildren(plot(rows, i, t("同日收盤溢價","Premium across matched closes"), show, chart.clientWidth));
        stats.replaceChildren(metric("2330 · TWD",fmt(row.tw_close)),metric("TSM · USD",fmt(row.adr_usd)),
          metric("USD/TWD",fmt(row.usdtwd_rate,6)));
        baseline.textContent = t("前 ","Previous ") + row.sample_size + t(" 筆 · "," closes · ") +
          (finite(row.z_score)
            ? t("均值 ", "Mean ") + signed(row.mean,"%") + " · ±2σ  " + signed(row.lower_2std,"%") + " – " + signed(row.upper_2std,"%")
            : t("至少需 10 筆且標準差須大於零。", "Requires 10 or more closes and non-zero variation."));
      };
      slider.addEventListener("input", () => show(slider.valueAsNumber));
      const copy = button("mcCopy",t("帶入試算", "Use in parity"), () => {
        apply(rows[slider.valueAsNumber]);
        select("parity");
      });
      const save = button("mcExport", "CSV · " + rows.length, () => download(rows));
      target.replaceChildren(group("mc-row", title, group("mc-buttons",copy,save)), chart, slider, stats, baseline,
        note(t("綠線為溢價，藍帶為過去最多 60 筆的均值 ±2σ。資料按各市場日期對齊，收盤時間不同。",
          "Teal shows premium. The band spans ±2σ over up to 60 prior observations. Market dates match, closing times differ.")),
        note(t("台股本機收盤價 · Yahoo Finance 的 TSM、TWD=X 日線", "Local Taiwan closes · TSM and TWD=X daily closes from Yahoo Finance")));
      show(rows.length-1);
      resize = new ResizeObserver(() => {
        if (chart.clientWidth && chart.isConnected) show(slider.valueAsNumber);
      });
      resize.observe(chart);
    }

    let selectedMonth = "", txBasis = "settlement";
    function renderContracts(report) {
      const host = panes.contracts;
      host.replaceChildren();
      if (!validCurve(report)) {
        host.append(note(t("台指期月報價無法核對。請在研究工作區匯入同日的指數和台指期日報。",
          "Could not verify TX prices. Import the index and futures reports for the same day.")),
          element("code","","quantos sync --type quote"), element("code","","quantos sync --type tx"));
        return;
      }
      const quotes = report.contracts;
      const spot = report.spot;
      const selected = quotes.find(q => q.month === selectedMonth) || quotes[0];
      selectedMonth = selected.month;
      const byLast = txBasis === "last";
      const spread = q => byLast ? (q.last && spot ? q.last - spot : null) : q.basis;
      const controls = group("mc-buttons");
      for (const [key,label] of [["settlement",t("結算價","Settle")],["last",t("日盤末筆","Last trade")]]) {
        const b = button("mcTx-" + key, label, () => {
          txBasis = key;
          renderContracts(report);
          document.getElementById(b.id)?.focus({preventScroll:true});
        });
        b.setAttribute("aria-pressed", String(key === txBasis));
        controls.append(b);
      }
      const day = element("b","",report.trade_date + (report.source === "TAIFEX_SNAPSHOT" ? t(" · 快照"," · Snapshot") : " · TAIFEX"));
      const csv = button("mcTxCsv", "CSV", () => exportContracts(report));
      csv.title = t("匯出各月合約和兩種基差","Export contracts and both spreads");
      const headline = group("mc-stats",metric("TAIEX",fmt(spot)),
        metric(selected.month + (byLast ? t(" 末筆"," last") : t(" 結算"," settle")),fmt(selected[txBasis],0),"mc-sky"),
        metric(t("基差 · 點","Basis · pts"),signed(spread(selected)),"mc-gold"));
      headline.id = "mcTxQuote";
      headline.setAttribute("aria-live","polite");
      host.append(group("mc-row", day, csv),headline,
        group("mc-row",element("span","mc-info",t("期貨 − 加權指數","TX − TAIEX")), controls));

      const list = group("mc-contracts");
      const labels = [t("交割月","Month"),t("末筆","Last"),t("結算","Settle"),t("基差","Basis"),t("未平倉","OI")];
      list.append(group("mc-contract-labels",...labels.map(v=>element("span","",v))));
      const spreads = quotes.map(spread).filter(finite);
      const floor = Math.min(0,...spreads), width = Math.max(0,...spreads)-floor || 1;
      for (const q of quotes) {
        const b = button("mcTx-" + q.month,"",() => {
          selectedMonth = q.month;
          renderContracts(report);
          document.getElementById(b.id)?.focus({preventScroll:true});
        });
        b.setAttribute("aria-pressed", String(q === selected));
        const fields = [q.month, fmt(q.last,0), fmt(q.settlement,0), signed(spread(q)), fmt(q.open_interest,0)];
        b.setAttribute("aria-label",labels.map((v,i)=>v+" "+fields[i]).join(" · "));
        for (const [i,value] of fields.entries()) {
          const cell = element("span",i === 3 ? "mc-basis" : "", value);
          if (i === 3 && finite(spread(q))) {
            const left = (Math.min(0,spread(q)) - floor) * 100 / width;
            const end = (Math.max(0,spread(q)) - floor) * 100 / width;
            const color = spread(q) < 0 ? "#633b22" : "#17435d";
            cell.style.backgroundImage = "linear-gradient(to right,transparent "+left+"%,"+color+" "+left+"% "+end+"%,transparent "+end+"%)";
          }
          b.append(cell);
        }
        list.append(b);
      }
      const detail = group("mc-stats",metric(t("日盤成交量","Day vol"),fmt(selected.volume,0)),
        metric(t("前夜末筆","Prior night"),fmt(selected.night_last,0)), metric(t("前夜成交量","Night vol"),fmt(selected.night_volume,0)));
      const expiry = note(selected.month + t(" 到期日 "," expiry ") + selected.expiry);
      host.append(list,expiry,detail);
      if (selected.volume > 0 && !selected.last) {
        host.append(note(t("缺少單式成交高低價，末筆價不列入比較。","Outright range missing. The last price is withheld.")));
      }
      if (!spot) host.append(note(t("缺少同日加權指數，基差留白。","Same-day TAIEX missing. Basis unavailable.")));
      host.append(note(t("前夜指歸入本交易日的盤後時段。一般交易時段和現貨收盤時間可能不同。基差未扣除利息、股息與交易成本。",
        "Prior night belongs to this trading date. Cash and futures can close at different times. Basis excludes financing, dividends and trading costs.")));
    }

    function update(report) {
      renderContracts(report?.tx_curve);
      rows = checked(report?.history) ? report.history : [];
      const reference = report?.stock_reference;
      const stock = positive(reference?.price) && isDay(reference?.date) ? reference : null;
      const last = rows.at(-1);
      const basis = report?.txf_basis;
      const flow = report?.institutional_flow;
      const index = report?.tpex;
      // These are independent exchange closes. Never pass them to the basis,
      // ADR scenario, history or order panels.
      const sample = report?.frozen === true && isDay(report.display_closes?.date)
        ? report.display_closes : null;
      const stamp = document.getElementById("tapeSession");
      if (stamp) stamp.textContent = sample
        ? sample.date + t(" 各市場收盤", " Local closes")
        : !report ? t("行情載入失敗", "Quote request failed")
        : report.frozen ? t("歷史示範", "Snapshot") : t("市場行情", "Markets");
      function tape(id, price, date, places, source, prefix = "") {
        const el = document.getElementById(id);
        if (!el) return;
        const valid = positive(price) && isDay(date);
        const missing = !report ? t("載入失敗", "Failed") : report.frozen
          ? t("未收錄", "Not included") : t("缺報價", "No quote");
        el.textContent = valid ? prefix + fmt(price,places) + (sample ? "" : " · "+date) : missing;
        el.title = valid ? source + " · " + date : missing;
        el.classList.toggle("tape-missing", !valid);
      }
      if (sample) {
        tape("tapeTaiex",sample.taiex,sample.date,2,"TWSE · MI_INDEX");
        tape("tapeTpex",sample.tpex,sample.date,2,"TPEx · inx");
        const txMonth = /^\d{4}(0[1-9]|1[0-2])$/.test(sample.tx_month);
        tape("tapeTxf",txMonth ? sample.tx_last : null,sample.date,0,
          t("期交所 · 日盤最後成交價", "TAIFEX · last day-session trade"),sample.tx_month+" · ");
        tape("tapeAdr",sample.tsm_usd,sample.date,2,"Yahoo Finance · TSM · New York","US$");
        tape("tapeFx",sample.usdtwd,sample.date,4,"Yahoo Finance · TWD=X · London");
      } else {
        const cash = report?.index_reference;
        const useSpot = positive(basis?.spot_price) && isDay(basis?.spot_date);
        tape("tapeTaiex",useSpot ? basis.spot_price : cash?.price,useSpot ? basis.spot_date : cash?.date,2,"TAIEX");
        tape("tapeTpex",index?.index,index?.quote_date,2,"TPEx");
        tape("tapeTxf",basis?.futures_price,basis?.futures_date,0,basis?.contract || "TXF");
        tape("tapeAdr",last?.adr_usd,last?.date,2,"TSM","US$");
        tape("tapeFx",last?.usdtwd_rate,last?.date,4,"USD/TWD");
      }
      info.textContent = report ? (stock ? t("2330 收盤 ", "2330 close ") + stock.date : t("無現貨行情", "Stock close missing"))
        : t("價格載入失敗 · 可手動試算", "Quotes failed · Enter prices manually");
      latest.hidden = !last;
      if (!edited) {
        inputs.tsmc_close_twd.value = stock?.price ?? "";
        inputs.tsm_adr.value = inputs.fx.value = "";
        if (last && last.date === stock?.date && last.tw_close === stock.price) {
          inputs.tsm_adr.value = last.adr_usd;
          inputs.fx.value = last.usdtwd_rate;
          source.textContent = last.date + t(" · 收盤試算", " · Close scenario");
        } else source.textContent = t("自訂試算", "Manual scenario");
        refresh();
      }
      future.replaceChildren();
      if (basis?.status === "OK" && finite(basis.raw_basis)) {
        future.append(element("b","",t("期現基差 ","TX basis ") + signed(basis.raw_basis,t(" 點"," pts"))),
          note("TAIEX "+fmt(basis.spot_price)+" · "+basis.spot_date+"  /  "+(basis.contract || "TXF")+" "+
            fmt(basis.futures_price)+" · "+basis.futures_date));
      }
      if (flow?.source === "DATABASE" && isDay(flow.date)) {
        future.append(element("b","",t("台指期淨未平倉與選擇權全到期別 · ","TX net OI & all TXO expiries · ") + flow.date),
          group("mc-stats",metric(t("外資 · 口","Foreign"),fmt(flow.foreign_tx_net_oi,0)),
            metric(t("投信 · 口","Trusts"),fmt(flow.itrust_tx_net_oi,0)),
            metric(t("自營商 · 口","Dealers"),fmt(flow.dealer_tx_net_oi,0))),
          group("mc-stats",metric(t("外資淨成交 · 口","Foreign net traded"),fmt(flow.foreign_tx_net_volume,0)),
            metric(t("P/C 未平倉 %","P/C OI %"),fmt(flow.pc_ratio)),
            metric(t("P/C 成交量 %","P/C volume %"),fmt(flow.volume_ratio))));
      }
      renderHistory();
      select(page);
    }
    latest.hidden = true;
    renderHistory();
    panes.contracts.append(note(t("查詢交割月份…","Loading delivery months…")));
    refresh();
    select(page);
    return {select,update};
  }
  window.QuantosMacro = {mount};
})();
