/* TXO option chain. Each load is tied to an exact trade date and expiry. */
(() => {
  "use strict";
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  const button = (id, name, click) => {
    const el = node("button", name);
    el.type = "button";
    el.id = id;
    el.onclick = click;
    return el;
  };
  const fmt = (n, digits = 0, suffix = "") => Number.isFinite(n)
    ? n.toLocaleString("en-US", {maximumFractionDigits: digits, minimumFractionDigits: digits}) + suffix : "—";
  const validDate = value => typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)
    && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
  const nonnegative = n => Number.isSafeInteger(n) && n >= 0;
  const positive = x => Number.isFinite(x) && x > 0;
  const seriesCode = v => typeof v === "string" && /^\d{6}([WF][1-5])?$/.test(v);
  const fileFields = [
    "trade_date", "contract_month", "expiry_date", "strike", "call_oi", "put_oi", "call_vol", "put_vol",
    "call_settlement", "put_settlement", "call_iv_pct", "put_iv_pct", "call_delta", "put_delta",
    "total_loss_pain", "spot_index", "forward_price", "forward_source", "rate", "report_source",
  ];

  function verified(data, expiry, day) {
    if (!data || !validDate(data.trade_date) || !validDate(data.expiry_date) || !seriesCode(data.contract_month) ||
        (expiry && expiry !== data.contract_month) || (day && day !== data.trade_date) ||
        !positive(data.days_to_expiry) || (Date.parse(data.expiry_date) - Date.parse(data.trade_date)) / 86400000 !== data.days_to_expiry ||
        !Array.isArray(data.available_series) || !data.available_series.some(s => s?.code === data.contract_month && s.expiry === data.expiry_date) ||
        data.available_series.some(s => !seriesCode(s?.code) || !validDate(s.expiry) || s.expiry <= data.trade_date) ||
        !Array.isArray(data.strikes) || !data.strikes.length || data.strike_count !== data.strikes.length ||
        !["LOCAL_SNAPSHOT", "TAIFEX_OPENAPI", "TAIFEX_DAILY_HTML"].includes(data.report_source) ||
        !["PUT_CALL_PARITY", "DATA_UNAVAILABLE"].includes(data.forward_source) ||
        (data.forward_source === "PUT_CALL_PARITY" ? !positive(data.forward_price) : data.forward_price !== null) ||
        (data.spot_index !== null && !positive(data.spot_index)) || !Number.isFinite(data.rate)) return false;
    const all = data.session_report;
    if (data.report_source === "LOCAL_SNAPSHOT") {
      if (all !== null) return false;
    } else if (all?.source !== data.report_source || !/^[a-f0-9]{64}$/.test(all.chain_digest) ||
        ![all.rows, all.call_volume, all.put_volume, all.call_oi, all.put_oi].every(nonnegative) ||
        !all.call_oi || !all.put_oi || all.rows < 2 * data.strike_count || all.call_volume < data.total_call_volume ||
        all.put_volume < data.total_put_volume || all.call_oi < data.total_call_oi || all.put_oi < data.total_put_oi) return false;
    const rows = data.strikes;
    for (const [i, row] of rows.entries()) {
      if (!positive(row?.strike) || (i && rows[i - 1].strike >= row.strike) ||
          ![row.call_vol, row.put_vol].every(nonnegative) ||
          ![row.call_oi, row.put_oi].every(x => x === null || nonnegative(x)) ||
          !fileFields.slice(8, 12).every(key => row[key] === null || positive(row[key])) ||
          !fileFields.slice(12, 14).every(key => row[key] === null || Number.isFinite(row[key]) && Math.abs(row[key]) <= 1.01) ||
          !(row.total_loss_pain === null || Number.isFinite(row.total_loss_pain) && row.total_loss_pain >= 0)) return false;
    }
    if (data.contract_multiplier_twd !== 50 || new Set(data.available_series.map(s => s.code)).size !== data.available_series.length) return false;
    for (const side of ["call", "put"]) {
      const voi = rows.map(row => row[side + "_oi"]);
      const total = voi.includes(null) ? null : voi.reduce((a, b) => a + b, 0);
      if (data["total_" + side + "_oi"] !== total ||
          data["total_" + side + "_volume"] !== rows.reduce((a, r) => a + r[side + "_vol"], 0)) return false;
      const maximum = total ? Math.max(...voi) : null;
      const strike = maximum ? rows[voi.indexOf(maximum)].strike : null;
      if (maximum !== data[side + "_wall_oi"] || strike !== data[side + "_wall_strike"]) return false;
    }
    const complete = Boolean(data.total_call_oi && data.total_put_oi);
    const correctRatio = (x, put, call) => call ? Number.isFinite(x) && Math.abs(x - 100 * put / call) <= .00500001 : x === null;
    if (complete !== data.oi_complete || !correctRatio(data.pc_ratio_oi, data.total_put_oi, complete && data.total_call_oi) ||
        !correctRatio(data.pc_ratio_volume, data.total_put_volume, data.total_call_volume)) return false;
    if (!complete) return data.max_pain_strike === null && data.min_pain_value_twd === null &&
      rows.every(row => row.total_loss_pain === null);
    const minimum = rows.reduce((a, b) => a.total_loss_pain <= b.total_loss_pain ? a : b);
    return rows.every(row => row.total_loss_pain !== null) && data.min_pain_value_twd === minimum.total_loss_pain &&
      data.max_pain_strike === minimum.strike;
  }

  function sameFit(book, fit) {
    if (!fit || fit.status !== "success" || fit.trade_date !== book.trade_date || fit.contract_month !== book.contract_month ||
        fit.forward_price !== book.forward_price || fit.expiry_date !== book.expiry_date || fit.rate !== book.rate ||
        fit.forward_source !== book.forward_source || fit.spot_index !== book.spot_index ||
        fit.report_source !== book.report_source || fit.session_report?.chain_digest !== book.session_report?.chain_digest ||
        fit.delta_basis !== "DISCOUNTED_FORWARD" || fit.svi_parameters?.butterfly_grid_passed !== true ||
        fit.svi_parameters?.roger_lee_satisfied !== true || !Array.isArray(fit.smile_curve?.smile_points)) return false;
    const points = fit.smile_curve.smile_points, quotes = fit.observed_ivs, greeks = fit.greeks_matrix;
    if (!positive(book.forward_price) || !Array.isArray(quotes) || !Array.isArray(greeks) || quotes.length < 5 || quotes.length !== greeks.length ||
        points.length < 2 || !positive(fit.smile_curve.atm_vol_pct) ||
        quotes[0]?.strike >= book.forward_price || quotes.at(-1)?.strike < book.forward_price ||
        !points.every((p, i) => positive(p?.strike) && positive(p.implied_vol_pct) && (!i || p.strike > points[i - 1].strike))) return false;
    const byStrike = new Map(book.strikes.map(row => [row.strike, row]));
    return quotes.every((q, i) => {
      if (!positive(q?.strike) || (i && q.strike <= quotes[i - 1].strike)) return false;
      const side = q.strike >= book.forward_price ? "Call" : "Put";
      return positive(q.iv) && q.side === side && positive(q.settlement) &&
        byStrike.get(q.strike)?.[side.toLowerCase() + "_settlement"] === q.settlement &&
        byStrike.get(q.strike)[side.toLowerCase() + "_vol"] > 0 &&
        greeks[i]?.strike === q.strike && greeks[i]?.observed_iv === q.iv && positive(greeks[i].volatility);
    });
  }

  function toCsv(book) {
    if (!verified(book)) throw new Error("UNVERIFIED_CHAIN");
    const fields = fileFields.join(",");
    const rows = book.strikes.map(row => fileFields.map(key => {
      const value = fileFields.slice(3, 15).includes(key) ? row[key] : book[key];
      if (!["trade_date", "contract_month", "expiry_date", "forward_source", "report_source"].includes(key)) {
        return Number.isFinite(value) ? String(value) : "";
      }
      return '"' + String(book[key]) + '"';
    }).join(","));
    return [fields, ...rows, ""].join("\r\n");
  }

  function draw(el, fit, t) {
    const width = Math.max(260, Math.floor(el.clientWidth)), height = width > 490 ? 180 : 160;
    const observed = fit.observed_ivs.map(q => [q.strike, q.iv * 100]);
    const curve = fit.smile_curve.smile_points.map(p => [p.strike, p.implied_vol_pct]);
    const values = [...observed, ...curve].map(p => p[1]);
    const high = Math.max(...values), low = Math.min(...values);
    const pad = Math.max((high - low) * .15, .15), ceiling = high + pad, floor = Math.max(0, low - pad);
    const left = 51, right = width - 12, bottom = height - 28;
    const x = v => left + (v - observed[0][0]) * (right - left) / (observed.at(-1)[0] - observed[0][0]);
    const y = v => bottom - (v - floor) * (bottom - 14) / (ceiling - floor);
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const add = (tag, attrs, text) => {
      const item = document.createElementNS(svg.namespaceURI, tag);
      for (const [name, value] of Object.entries(attrs)) item.setAttribute(name, value);
      if (text != null) item.textContent = text;
      svg.append(item);
      return item;
    };
    svg.setAttribute("viewBox", "0 0 " + width + " " + height);
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", t("觀測隱含波動率與 SVI 曲線，下表列出數值", "Observed IV and SVI curve. Values in table below."));
    for (let i = 0; i <= 3; i++) {
      const iv = ceiling - i * (ceiling - floor) / 3;
      add("line", {x1: left, x2: right, y1: y(iv), y2: y(iv), stroke: "#253c52"});
      add("text", {x: left - 7, y: y(iv) + 4, "text-anchor":"end"}, fmt(iv, 1, "%"));
    }
    const ticks = width < 430 ? 2 : 4;
    for (let i = 0; i <= ticks; i++) {
      const k = observed[Math.round(i * (observed.length - 1) / ticks)][0];
      add("text", {x:x(k), y:height-8, "text-anchor": !i ? "start" : i === ticks ? "end" : "middle"}, fmt(k));
    }
    add("line", {x1:x(fit.forward_price), x2:x(fit.forward_price), y1:10, y2:bottom, stroke:"#90a7c2", "stroke-dasharray":"3 4"});
    add("polyline", {points: curve.map(([k, v]) => x(k) + "," + y(v)).join(" "), fill:"none", stroke:"#66dff3", "stroke-width":2});
    for (const [k, v] of observed) {
      const dot = add("circle", {cx:x(k), cy:y(v), r:width < 410 ? 2.5 : 3, stroke:"#09111f", fill:"#ffb555"});
      const tip = document.createElementNS(svg.namespaceURI, "title");
      tip.textContent = fmt(k) + " · " + fmt(v, 2, "%");
      dot.append(tip);
    }
    el.replaceChildren(svg);
  }
  function mount(root, t, fetchJson) {
    let book, fit, error = "", mode = "OI", revision = 0, center, choice = "", asOf = "";
    const head = node("div", null, "txo-head");
    const title = node("b", "TXO");
    const choose = node("select");
    choose.id = "txoSeries";
    choose.setAttribute("aria-label", t("選擇權到期系列", "Option expiry"));
    choose.disabled = true;
    choose.onchange = () => { choice = choose.value; load(); };
    const save = button("txoCsv", "CSV", () => {
      if (!book || save.disabled) return;
      const file = new Blob(["\uFEFF" + toCsv(book)], {type:"text/csv;charset=utf-8"});
      const a = node("a");
      a.href = URL.createObjectURL(file);
      a.download = "TXO-" + book.trade_date + "-" + book.contract_month + ".csv";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    });
    save.title = t("匯出本期所有履約價", "Export all strikes for this expiry");
    save.disabled = true;
    const reload = button("txoReload", t("更新", "Refresh"), () => { choice = asOf = ""; load(); });
    head.append(title, choose, save, reload);

    const source = node("p", "", "txo-source");
    source.id = "txoSource";
    source.setAttribute("role", "status");
    const metrics = node("div", null, "txo-metrics");
    const tabs = node("div", null, "txo-tabs");
    const body = node("div", null, "txo-body");
    const note = node("p", "", "txo-note");
    const tableBox = node("div", null, "txo-scroll");
    tableBox.tabIndex = 0;
    const chart = node("div", null, "txo-chart");
    chart.id = "txoCurve";
    const views = {
      OI: t("未平倉", "Open interest"),
      SVI: t("波動率", "IV smile"),
      GREEKS: t("敏感度", "Greeks"),
    };
    const buttons = {};
    for (const [key, label] of Object.entries(views)) {
      const b = button("btnDerivView" + (key === "GREEKS" ? "Greeks" : key), label, () => switchView(key));
      buttons[key] = b;
      tabs.append(b);
    }
    root.replaceChildren(head, source, metrics, tabs, body);
    const metric = (label, value, id, detail, jump) => {
      const group = jump ? button(id + "Jump", "", jump) : node("div");
      const main = node("b", value);
      main.id = id;
      group.append(node("span", label), main, node("small", detail));
      if (jump) group.title = t("跳至該履約價", "Locate strike in the table");
      metrics.append(group);
    };
    const focus = k => {
      center = k;
      switchView("OI");
      tableBox.focus({preventScroll: true});
      tableBox.scrollIntoView({block: "nearest"});
    };
    const heading = (list, id) => {
      const table = node("table");
      table.setAttribute("aria-label", views[mode]);
      const row = table.createTHead().insertRow();
      for (const label of list) {
        const cell = node("th", label);
        cell.scope = "col";
        row.append(cell);
      }
      const tbody = table.createTBody();
      tbody.id = id;
      tableBox.replaceChildren(table);
      tableBox.scrollTop = tableBox.scrollLeft = 0;
      return tbody;
    };
    function paintBook() {
      metrics.replaceChildren();
      if (!book) return;
      const d = book;
      const chooseStrike = k => positive(k) ? () => focus(k) : null;
      metric(t("最低賠付價", "Min payout"), fmt(d.max_pain_strike), "derivMaxPainPoint",
        Number.isFinite(d.min_pain_value_twd) ? fmt(d.min_pain_value_twd / 1e6, 2, t(" 百萬元", "M TWD")) : "—",
        chooseStrike(d.max_pain_strike));
      metric(t("買權峰值", "Call peak"), fmt(d.call_wall_strike), "derivCallWallStrike",
        fmt(d.call_wall_oi, 0, t(" 口", " OI")), chooseStrike(d.call_wall_strike));
      metric(t("賣權峰值", "Put peak"), fmt(d.put_wall_strike), "derivPutWallStrike",
        fmt(d.put_wall_oi, 0, t(" 口", " OI")), chooseStrike(d.put_wall_strike));
      metric(t("本期未平倉 P/C", "Expiry OI P/C"), fmt(d.pc_ratio_oi, 2, "%"), "derivPcRatioText",
        t("成交量 ", "Vol ") + fmt(d.pc_ratio_volume, 2, "%"));
    }
    function renderLadder() {
      const caption = node("div", null, "txo-totals");
      caption.append(node("span", t("買權 ", "Calls ") + fmt(book.total_call_oi), "txo-call"),
        node("span", t("賣權 ", "Puts ") + fmt(book.total_put_oi), "txo-put"));
      const reference = book.forward_price || book.spot_index;
      if (reference) {
        caption.append(button("txoNearest", t("回到價平", "Near ATM"), () => focus(reference)));
      }
      body.append(caption, tableBox, note);
      const table = heading([
        t("履約價", "Strike"), t("買權 OI", "Call OI"), t("賣權 OI", "Put OI"),
        t("買權 IV", "Call IV"), t("賣權 IV", "Put IV"), t("買權結算", "Call settle"),
        t("賣權結算", "Put settle"), t("總賠付（元）", "Payout (TWD)"),
      ], "derivStrikeTableBody");
      const peak = Math.max(...book.strikes.flatMap(r => [r.call_oi, r.put_oi]).filter(Number.isFinite));
      const pivot = center || reference;
      const closest = pivot && book.strikes.reduce((a,b) => Math.abs(a.strike-pivot) <= Math.abs(b.strike-pivot) ? a : b);
      let selected;
      for (const item of book.strikes) {
        const row = table.insertRow();
        row.dataset.strike = item.strike;
        if (item === closest) {
          selected = row;
          row.dataset.selected = "true";
        }
        row.insertCell().textContent = fmt(item.strike);
        for (const key of ["call", "put"]) {
          const count = item[key + "_oi"], value = row.insertCell();
          value.textContent = fmt(count);
          value.className = "txo-" + key;
          if (peak > 0 && count > 0) value.style.setProperty("--weight", (100 * count / peak) + "%");
        }
        for (const n of [item.call_iv_pct, item.put_iv_pct]) row.insertCell().textContent = fmt(n, 2, "%");
        for (const n of [item.call_settlement, item.put_settlement]) row.insertCell().textContent = fmt(n, 2);
        row.insertCell().textContent = fmt(item.total_loss_pain);
      }
      note.textContent = book.oi_complete ? t(
        "各欄涵蓋本期全部履約價。峰值代表未平倉量最高處。最低賠付價按每點 50 元計算，不預測結算點位。",
        "Totals cover every strike in this expiry. Peaks mark the highest open interest. Minimum payout uses TWD 50 per point and does not predict settlement."
      ) : t("未平倉量資料不完整，無法核對最低賠付價。", "Incomplete open interest. Minimum payout is unavailable.");
      requestAnimationFrame(() => {
        if (!selected?.isConnected) return;
        tableBox.scrollTop += selected.getBoundingClientRect().top - tableBox.getBoundingClientRect().top - tableBox.clientHeight / 2;
        tableBox.scrollLeft = 0;
      });
    }

    function renderCurve() {
      const s = fit.smile_curve;
      const info = node("div", null, "txo-model");
      const badge = (label, value, id) => {
        const item = node("span", label + " ");
        const figure = node("b", value);
        figure.id = id;
        item.append(figure);
        info.append(item);
      };
      badge("ATM IV", fmt(s.atm_vol_pct, 2, "%"), "sviAtmVolVal");
      badge(t("25Δ 偏斜", "25Δ skew"), fmt(s.skew_25d_pct, 2, t(" 點", " pp")), "sviSkewVal");
      badge("RMSE", fmt(s.iv_rmse_pp, 2, t(" 點", " pp")), "sviError");
      const legend = node("div", null, "txo-legend");
      legend.append(node("span", t("觀測 IV", "Observed IV") + " · " + fit.observed_ivs.length),
        node("span", t("SVI 擬合", "SVI fit")), node("span", t("遠期價", "Forward")));
      body.append(info, chart, legend, note, tableBox);
      draw(chart, fit, t);
      note.textContent = t(
        "僅採有成交的價外合約結算價。25Δ 偏斜為賣權減買權的波動率差，兩端超出樣本時留空。模型通過網格檢查。",
        "Uses settlements of traded OTM options. Skew is 25Δ put IV minus call IV, in percentage points. A missing wing leaves it blank. The density grid passed."
      );
      const table = heading([t("履約價","Strike"), t("方向","Side"), t("結算價","Settle"),
        t("觀測 IV","Observed"), t("模型 IV","Fitted"), t("差異（點）","Gap (pp)")], "derivSviTableBody");
      fit.observed_ivs.forEach((q, i) => {
        const row = table.insertRow(), model = fit.greeks_matrix[i].volatility;
        const side = q.side === "Call" ? t("買權","Call") : t("賣權","Put");
        for (const value of [fmt(q.strike),side,fmt(q.settlement,2),fmt(100*q.iv,2,"%"),fmt(100*model,2,"%"),fmt(100*(model-q.iv),2)]) {
          row.insertCell().textContent = value;
        }
      });
    }
    function renderGreeks() {
      note.textContent = t(
        "Black-76 · Delta 以遠期價計算。Vega 為波動率上升 1 個百分點的影響，Theta 以日計。",
        "Black-76 · Forward delta. Vega measures a one percentage point change in IV. Theta is per calendar day."
      );
      body.append(note, tableBox);
      const table = heading([
        t("履約價","Strike"),t("買權 Δ","Call Δ"),t("賣權 Δ","Put Δ"),"Gamma","Vega","Theta C","Theta P",
        "Vanna","Volga","Charm C","Smile Δ","IV",
      ], "derivGreeksTableBody");
      for (const g of fit.greeks_matrix) {
        const row = table.insertRow();
        for (const [key, digits] of [["strike",0],["call_delta",4],["put_delta",4],["gamma",6],["vega",2],
          ["call_theta",2],["put_theta",2],["vanna",4],["volga",4],["call_charm",6],["smile_delta",4]]) {
          row.insertCell().textContent = fmt(g[key], digits);
        }
        row.insertCell().textContent = fmt(100 * g.volatility, 2, "%");
      }
    }
    function switchView(next) {
      if (!Object.hasOwn(views, next)) return;
      mode = next;
      for (const [key, b] of Object.entries(buttons)) b.setAttribute("aria-pressed", String(key === mode));
      body.replaceChildren();
      if (!book) return;
      if (mode === "OI") renderLadder();
      else if (!fit) {
        const pending = t("核對同日報價…", "Matching settlements…");
        const text = error === "NO_VERIFIED_FORWARD"
          ? t("缺少至少三組同時有成交及結算價的買賣權，無法估計遠期價。", "The forward requires three pairs with trades and settlements on both sides.")
          : t("合約或報價不足，無法核對模型。", "The series or quotes could not be verified.");
        body.append(node("p", error ? text + " [" + error + "]" : pending, "txo-note"));
      } else if (mode === "SVI") renderCurve();
      else renderGreeks();
    }
    if (window.ResizeObserver) {
      const observer = new ResizeObserver(() => {
        if (mode === "SVI" && fit && chart.isConnected && chart.clientWidth) draw(chart, fit, t);
      });
      observer.observe(chart);
    }
    async function load() {
      const seq = ++revision;
      const day = choice && asOf;
      const expiry = choice;
      book = fit = center = null;
      error = "";
      save.disabled = true;
      title.textContent = "TXO";
      source.textContent = t("讀取期交所結算資料…", "Loading TAIFEX settlements…");
      paintBook();
      switchView(mode);
      try {
        const query = new URLSearchParams();
        if (expiry) query.set("expiry", expiry);
        if (day) query.set("as_of_date", day);
        const reply = await fetchJson("/api/terminal/derivatives_surface" + (query.size ? "?" + query : ""));
        if (seq !== revision) return;
        if (reply?.status !== "success" || !verified(reply.data, expiry, day)) throw new Error("unverified data");
        book = reply.data;
        asOf = book.trade_date;
        title.textContent = "TXO · " + book.trade_date;
        choose.replaceChildren();
        for (const s of book.available_series) {
          const opt = node("option", s.code + " · " + s.expiry);
          opt.value = s.code;
          choose.append(opt);
        }
        choose.value = book.contract_month;
        choose.disabled = save.disabled = false;
        const unit = t(" 天到期", book.days_to_expiry === 1 ? " day to expiry" : " days to expiry");
        source.textContent = [
          book.days_to_expiry + unit, book.strike_count + t(" 個履約價"," strikes"),
          "TAIEX " + fmt(book.spot_index, 2), t("推算遠期價 ", "Implied forward ") + fmt(book.forward_price, 2),
          t("假設年利率 ", "Assumed rate ") + fmt(100 * book.rate, 2, "%"),
          book.report_source === "TAIFEX_OPENAPI"
            ? t("期交所全日總量已核對。依交易曆推算到期日。全到期別未平倉 P/C ",
                "TAIFEX daily totals verified. Expiry from trading calendar. All expiries OI P/C ") +
                fmt(100 * book.session_report.put_oi / book.session_report.call_oi, 2, "%")
            : book.report_source === "TAIFEX_DAILY_HTML"
              ? t("期交所歷史日報", "TAIFEX historical report")
              : t("本機歷史快照", "Local snapshot"),
        ].join("  ·  ");
        paintBook();
        switchView(mode);
      } catch (e) {
        if (seq !== revision) return;
        source.textContent = t("無法核對選擇權資料。", "Chain unavailable.") + " [" + (e.reason || "UNVERIFIED_CHAIN") + "]";
        if (!expiry) {
          choose.replaceChildren();
          choose.disabled = true;
          source.textContent += t(" 研究工作區可執行 ", " In a research workspace run ") + "quantos sync --type options";
        }
        return;
      }

      const basis = new URLSearchParams({as_of_date: book.trade_date, expiry: book.contract_month});
      try {
        const data = await fetchJson("/api/terminal/derivatives/svi_surface?" + basis);
        if (seq !== revision) return;
        if (!sameFit(book, data)) throw new Error("unverified model");
        fit = data;
      } catch (e) {
        if (seq !== revision) return;
        error = e.reason || "UNVERIFIED_MODEL";
      }
      if (mode !== "OI") switchView(mode);
    }
    switchView(mode);
    return {load, switchView};
  }

  window.QuantosOptions = Object.freeze({mount, verified, sameFit, toCsv});
})();
