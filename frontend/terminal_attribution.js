/* Read one immutable report per request. Never join a curve from a different run. */
(() => {
  "use strict";
  const finite = Number.isFinite;
  const cents = n => Math.round(n * 100);
  const total = (rows, key) => rows.reduce((n, v) => n + cents(v[key]), 0);
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const number = (n, places = 2) => finite(n) ? n.toLocaleString("en-US", {
    minimumFractionDigits: places, maximumFractionDigits: places
  }) : "—";
  const signed = n => (n > 0 ? "+" : "") + number(n);
  const percent = n => finite(n) ? number(n || 0) + "%" : "—";
  const tone = n => n === 0 || !finite(n) ? "" : n > 0 ? "gain" : "loss";
  function node(tag, css = "", text) {
    const el = document.createElement(tag);
    if (css) el.className = css;
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function button(text, click, css = "") {
    const el = node("button", css, text);
    el.type = "button";
    el.addEventListener("click", click);
    return el;
  }
  function metric(label, value, color = "") {
    const el = node("div");
    el.append(node("span", "", label), node("b", color, value));
    return el;
  }
  function metrics(...items) {
    const el = node("div", "attr-metrics");
    el.append(...items.map(values => metric(...values)));
    return el;
  }
  function matches(row, children) {
    return ["gross_twd", "costs_twd", "net_twd"].every(key =>
      finite(row[key]) && children.every(v => finite(v[key])) && total(children, key) === cents(row[key])
    ) && cents(row.gross_twd) - cents(row.costs_twd) === cents(row.net_twd);
  }
  function valid(d) {
    if (!d || d.status !== "success" || !Array.isArray(d.symbol_breakdown) ||
        !count(d.total_settled_trades) || d.risk?.status !== "success") return false;
    const r = d.risk, list = d.symbol_breakdown;
    if (d.basis === "TW_FORECASTS") {
      return r.basis === "FORECAST_DISTRIBUTION" && r.horizon === "FILL_TO_T_PLUS_FIVE" &&
        r.as_of === d.as_of && finite(d.avg_return_pct) && r.observations === d.total_settled_trades &&
        list.every(x => x.symbol && count(x.observations) && finite(x.mean_net_pct)) &&
        list.reduce((n, x) => n + x.observations, 0) === r.observations;
    }
    const nav = r.timeline, positions = d.trades;
    if (r.horizon !== "ONE_SESSION" || r.start_date !== d.start_date || r.end_date !== d.end_date ||
        !count(d.candidates) || !count(d.exit_count) || !count(r.tail_count) ||
        (r.tail_count > 0 && (!finite(r.var_95_pct) || !finite(r.cvar_95_pct) || r.cvar_95_pct < r.var_95_pct)) ||
        new Set(list.map(x => x.key)).size !== list.length) return false;
    if (d.basis !== "CLOSED_REPLAY" || !d.run_id || r.run_id !== d.run_id || r.basis !== "DAILY_EQUITY" ||
        !Array.isArray(nav) || nav.length < 2 || r.observations !== nav.length - 1 ||
        nav[0].date !== d.start_date || nav.at(-1).date !== d.end_date ||
        nav[0].equity_twd !== d.initial_capital_twd || nav.at(-1).equity_twd !== d.closing_equity_twd ||
        !finite(d.total_cumulative_return_pct) || !finite(r.max_drawdown_pct) ||
        !nav.every((x, i) => x.equity_twd > 0 && finite(x.equity_twd) && finite(x.drawdown_pct) &&
          x.drawdown_pct <= 0 && (i === 0 ? x.return_pct === null : x.date > nav[i-1].date && finite(x.return_pct)))) return false;
    const lowest = Math.min(...nav.map(x => x.drawdown_pct));
    if (-lowest !== r.max_drawdown_pct ||
        (lowest < 0 && !nav.some(x => x.date === r.trough_date && x.drawdown_pct === lowest)) ||
        [r.peak_date, r.recovery_date].some(day => day && !nav.some(x => x.date === day && x.drawdown_pct === 0))) return false;
    return Array.isArray(positions) && positions.length === d.total_settled_trades &&
      cents(d.closing_equity_twd) - cents(d.initial_capital_twd) === cents(d.net_twd) &&
      matches(d, positions) && matches(d, list) &&
      positions.every(p => p.symbol && finite(p.entry_price) && Array.isArray(p.fills) && p.fills.length &&
        matches(p, p.fills) && p.fills.every(f => count(f.quantity) && f.quantity > 0 && finite(f.exit_price) && typeof f.exit_reason === "string") &&
        p.quantity === p.fills.reduce((n, f) => n + f.quantity, 0)) &&
      positions.reduce((n, v) => n + v.fills.length, 0) === d.exit_count &&
      list.every(x => {
        const group = positions.filter(p => p.symbol === x.key);
        return x.trades === group.length && matches(x, group);
      });
  }

  function download(filename, columns, rows) {
    const cell = value => {
      if (value == null) return "";
      if (finite(value)) return String(value);
      const text = String(value);
      const safe = /^\s*[=+@-]/.test(text) ? "'" + text : text;
      return '"' + safe.replaceAll('"', '""') + '"';
    };
    const csv = [columns.join(","), ...rows.map(row => columns.map(k => cell(row[k])).join(","))].join("\r\n");
    const link = node("a");
    link.href = URL.createObjectURL(new Blob(["\ufeff", csv, "\r\n"], {type: "text/csv;charset=utf-8"}));
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  }
  function exportPositions(data, positions) {
    const columns = ["run_id", "symbol", "name", "period", "direction", "signal_date", "entry_date",
      "entry_price", "position_quantity", "id", "exit_date", "quantity", "exit_price", "exit_reason",
      "gross_twd", "costs_twd", "net_twd"];
    const rows = positions.flatMap(p => p.fills.map(f => ({
      ...p, ...f, run_id: data.run_id, position_quantity: p.quantity
    })));
    download("quantos-exits-" + data.end_date + ".csv", columns, rows);
  }
  function mount(root, t) {
    if (!root) return null;
    let mode = "summary", data, pane, tabs, symbol = "", period = "";
    const note = text => node("p", "attr-note", text);
    const reset = (text, status) => {
      data = pane = tabs = undefined;
      symbol = period = "";
      root.dataset.state = status;
      root.setAttribute("aria-busy", String(status === "loading"));
      const message = note(text);
      message.setAttribute("role", "status");
      root.replaceChildren(message);
    };
    function pending(requested) {
      if (requested) mode = requested;
      reset(t("正在核對帳本…", "Checking the ledger…"), "loading");
    }
    function fail(reason) {
      reset(t("目前無法核對績效。請執行 quantos demo，或用 quantos audit --preview 檢查本機預測紀錄。",
        "Cannot reconcile performance. Run quantos demo or inspect local forecasts with quantos audit --preview.") +
        "  " + (reason || "DATA_UNAVAILABLE"), "unavailable");
    }

    function showForecasts(d) {
      const r = d.risk;
      root.append(
        node("b", "", t("台股預測 · 成交至 T+5", "TW forecasts · fill to T+5") + "  ·  " + d.as_of),
        note(t("預測可能重疊，無法推算帳戶淨值、每日風險或最大回撤。",
          "Forecasts can overlap. Account equity, daily risk and drawdown are unavailable.")),
        metrics([t("已結算", "Settled"), r.observations], [t("平均淨報酬", "Mean net"), percent(d.avg_return_pct)],
          [t("勝率", "Win rate"), percent(d.win_rate_pct)], [t("平均超額", "Mean active"), percent(d.avg_alpha_pct)]),
        note(t(`基準對齊 ${d.matched_count} 筆 · 待結算 ${d.pending_count} · 未觸價 ${d.not_touched_count} · 排除 ${d.excluded_count}`,
          `${d.matched_count} matched to benchmark · ${d.pending_count} pending · ${d.not_touched_count} unfilled · ${d.excluded_count} excluded`)),
        note(r.tail_count ? t(`最差 ${r.tail_count} 筆的平均損失 `, `Mean loss in worst ${r.tail_count} observations `) + percent(r.cvar_95_pct)
          : t("少於 20 筆，暫不估計尾端風險。", "At least 20 observations are needed for a tail estimate."))
      );
      for (const row of d.symbol_breakdown) {
        const el = node("div", "attr-line");
        el.append(node("b", "", row.symbol), node("span", "", "n = " + row.observations),
          node("b", tone(row.mean_net_pct), percent(row.mean_net_pct)));
        root.append(el);
      }
    }

    function summary() {
      const d = data, list = d.symbol_breakdown;
      pane.append(metrics(
        [t("毛損益", "Gross"), signed(d.gross_twd)],
        [t("成本", "Costs"), number(d.costs_twd)],
        [t("淨損益", "Net"), signed(d.net_twd), tone(d.net_twd)],
        [t("區間報酬", "Return"), percent(d.total_cumulative_return_pct), tone(d.net_twd)]));
      const stats = node("div", "attr-stats");
      stats.append(
        node("span", "", t("勝率 ", "Win rate ") + percent(d.win_rate_pct)),
        node("span", "", t("平均賺賠比 ", "Avg win/loss ") + number(d.profit_loss_ratio)),
        node("span", "", t("獲利因子 ", "Profit factor ") + number(d.profit_factor)));
      pane.append(stats);
      if (list.length === 0) {
        pane.append(note(t("本期沒有已平倉部位。", "No closed positions in this run.")));
        return;
      }
      const top = list[0];
      const impact = finite(d.cost_share_gross_pct)
        ? t(`成本占毛利 ${percent(d.cost_share_gross_pct)}。`, `Costs absorbed ${percent(d.cost_share_gross_pct)} of gross profit. `)
        : "";
      if (finite(d.net_excluding_top_symbol_twd) && top.net_twd > 0 && list.length > 1) {
        const rest = signed(d.net_excluding_top_symbol_twd);
        pane.append(note(impact + t(`扣掉 ${top.key} 的貢獻後，淨損益為 ${rest} 元，未重配資金。`,
          `Subtract ${top.key} and net P&L is NT$${rest} without reallocating capital.`)));
      } else if (impact) {
        pane.append(note(impact));
      }
      const scale = Math.max(1, ...list.map(x => Math.abs(x.net_twd)));
      const title = node("div", "attr-line attr-kicker");
      title.append(node("span", "", t("點選標的查看出場", "Select a symbol to inspect fills")),
        node("span", "", t("淨損益 · 元", "Net · TWD")));
      pane.append(title);
      for (const x of list) {
        const row = button("", () => {
          symbol = x.key;
          period = "";
          show("positions");
          pane.querySelector("select").focus({preventScroll: true});
        }, "attr-rank");
        row.dataset.symbol = x.key;
        const label = node("span", "attr-title");
        label.append(node("b", "", x.key), node("span", "attr-name", x.name || ""));
        const track = node("span", "attr-track"), bar = node("i", tone(x.net_twd));
        bar.style.width = (50 * Math.abs(x.net_twd) / scale) + "%";
        track.append(bar);
        row.append(label, track, node("b", tone(x.net_twd), signed(x.net_twd)));
        row.title = [x.key, x.name, t(`${x.trades} 筆部位`, `${x.trades} positions`)].join(" · ");
        pane.append(row);
      }
    }

    function reason(value) {
      const parts = value.split(" (開盤跳空)");
      const labels = {
        "TP1 部分停利": "TP1 partial", "TP2 停利出場": "TP2 exit",
        "Trailing stop 觸發": "Trailing stop", "停損觸發": "Stop",
      };
      return t(value, (labels[parts[0]] || parts[0].replace(/^持有期滿 \((\d+)天\)$/, "Time exit ($1d)")) +
        (parts.length > 1 ? " · gap" : ""));
    }
    function horizon(key) {
      return { short: t("短線", "Short term"), mid: t("中線", "Medium term"), long: t("長線", "Long term") }[key];
    }
    function position(row) {
      const el = node("details");
      const head = node("summary");
      head.append(node("b", "", row.symbol), node("span", "", row.entry_date),
        node("span", "attr-count", t(`${row.fills.length} 次出場`, `${row.fills.length} ${row.fills.length === 1 ? "exit" : "exits"}`)),
        node("b", tone(row.net_twd), signed(row.net_twd)));
      const side = row.direction === 1 ? t("做多", "Long") : t("做空", "Short");
      el.append(head,
        note([row.name, side, horizon(row.period), t("訊號 ", "Signal ") + row.signal_date,
          number(row.quantity, 0) + " × " + row.entry_price].join(" · ")),
        metrics([t("毛損益", "Gross"), signed(row.gross_twd)], [t("成本", "Costs"), number(row.costs_twd)],
          [t("淨損益", "Net"), signed(row.net_twd), tone(row.net_twd)], [t("淨報酬", "Return"), percent(row.net_return_pct)]));
      for (const f of row.fills) {
        const fill = node("div", "attr-fill");
        fill.append(node("span", "", f.exit_date), node("span", "", reason(f.exit_reason)),
          node("b", tone(f.net_twd), signed(f.net_twd)),
          node("small", "", [number(f.quantity, 0) + " × " + f.exit_price,
            t("毛損益 ", "Gross ") + signed(f.gross_twd), t("成本 ", "Costs ") + number(f.costs_twd)].join(" · ")));
        el.append(fill);
      }
      return el;
    }
    function positions() {
      const d = data;
      const bar = node("div", "attr-actions"), results = node("div", "attr-results");
      let selected;
      function apply() {
        selected = d.trades.filter(p => (!symbol || p.symbol === symbol) && (!period || p.period === period));
        const n = selected.reduce((sum, p) => sum + p.fills.length, 0);
        const net = total(selected, "net_twd") / 100;
        const caption = node("div", "attr-line");
        caption.setAttribute("role", "status");
        caption.append(node("b", "", t(`${selected.length} 筆部位 · ${n} 次出場`,
          `${selected.length} positions · ${n} exits`)), node("b", tone(net), signed(net)));
        results.replaceChildren(caption, ...selected.map(position));
        save.disabled = !selected.length;
      }
      function choose(label, values, current, change) {
        const el = node("select");
        el.setAttribute("aria-label", label);
        el.add(new Option(label, ""));
        for (const [key, value] of values) el.add(new Option(value, key));
        el.value = current;
        el.addEventListener("change", () => { change(el.value); apply(); });
        return el;
      }
      const symbols = d.symbol_breakdown.map(x => [x.key, (x.key + " " + (x.name || "")).trim()]).sort();
      const periods = [...new Set(d.trades.map(x => x.period))].sort().map(key => [key, horizon(key)]);
      const save = button(t("出場 CSV", "Exits CSV"), () => exportPositions(d, selected));
      bar.append(choose(t("所有標的", "All symbols"), symbols, symbol, v => { symbol = v; }),
        choose(t("所有週期", "All horizons"), periods, period, v => { period = v; }), save);
      apply();
      pane.append(bar, note(t("按進場日排列。展開部位可核對每次出場。", "Ordered by entry date. Expand a position to check its exits.")), results);
    }

    function risk() {
      const r = data.risk, nav = r.timeline;
      pane.append(metrics(
        [t("最大回撤", "Max drawdown"), percent(-r.max_drawdown_pct), tone(-r.max_drawdown_pct)],
        [t("年化波動", "Ann. volatility"), percent(r.annualized_volatility_pct)],
        ["VaR 95%", percent(r.var_95_pct)], ["CVaR 95%", percent(r.cvar_95_pct)]));
      pane.append(note(r.tail_count
        ? t(`${r.observations} 筆日報酬中，最差 ${r.tail_count} 筆的損失門檻為 VaR，平均損失為 CVaR。`,
          `Of ${r.observations} daily returns, VaR is the loss threshold for the worst ${r.tail_count}. CVaR is their mean loss.`)
        : t("日報酬少於 20 筆，暫不估計尾端風險。", "At least 20 daily returns are needed for tail estimates.")));
      const plot = node("div", "attr-plot"), cursor = node("input"), readout = node("output", "attr-line");
      const xs = i => 600 * i / (nav.length - 1);
      const svgNode = (tag, attrs) => {
        const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
        for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
        return el;
      };
      const svg = svgNode("svg", {viewBox: "0 0 600 138", preserveAspectRatio: "none", "aria-hidden": "true"});
      const values = nav.map(x => x.equity_twd);
      const lo = Math.min(...values), hi = Math.max(...values);
      const equityY = i => hi === lo ? 42 : 80 - 73 * (values[i] - lo) / (hi - lo);
      const depthY = i => 91 - 42 * nav[i].drawdown_pct / (r.max_drawdown_pct || 1);
      const path = y => nav.map((_, i) => xs(i).toFixed(2) + "," + y(i).toFixed(2)).join(" ");
      const marker = svgNode("line", {y1: 0, y2: 138, stroke: "#f3f7ff", "stroke-dasharray": "3 3"});
      const polyline = (y, stroke) => svgNode("polyline", {
        points: path(y), stroke, fill: "none", "stroke-width": "1.5", "vector-effect": "non-scaling-stroke"
      });
      svg.append(svgNode("line", {x1: 0, x2: 600, y1: 91, y2: 91, stroke: "#49566b"}),
        polyline(equityY, "#65deef"),
        svgNode("polygon", {points: "0,91 " + path(depthY) + " 600,91", fill: "#ffbf6730"}),
        polyline(depthY, "#ffbf67"), marker);
      cursor.type = "range";
      cursor.min = "0";
      cursor.max = nav.length - 1;
      cursor.setAttribute("aria-label", t("檢視交易日", "Inspect session"));
      const select = i => {
        cursor.value = i;
        const day = nav[i];
        const equity = t("淨值 ", "NAV ") + number(day.equity_twd);
        const dd = t("回撤 ", "Drawdown ") + percent(day.drawdown_pct);
        const ret = t("單日 ", "Day ") + percent(day.return_pct);
        cursor.setAttribute("aria-valuetext", [day.date, equity, ret, dd].join(" · "));
        marker.setAttribute("x1", xs(i));
        marker.setAttribute("x2", xs(i));
        readout.replaceChildren(node("b", "", day.date), node("b", "attr-nav-value", equity),
          node("span", tone(day.return_pct), ret), node("b", "attr-dd-value", dd));
      };
      cursor.addEventListener("input", () => select(cursor.valueAsNumber));
      svg.addEventListener("click", event => {
        const box = svg.getBoundingClientRect();
        const ratio = Math.max(0, Math.min(1, (event.clientX - box.left) / box.width));
        select(Math.round(ratio * (nav.length - 1)));
      });
      const axis = node("div", "attr-axis");
      axis.setAttribute("aria-hidden", "true");
      for (const v of [number(hi, 0), number(lo, 0), "0%", percent(-r.max_drawdown_pct)]) {
        axis.append(node("span", "", v));
      }
      plot.append(axis, svg);
      const controls = node("div", "attr-actions");
      for (const [label, date] of [
        [t("前高", "Peak"), r.peak_date], [t("谷底", "Trough"), r.trough_date],
        [t("收復", "Recovered"), r.recovery_date], [t("期末", "Last"), data.end_date]
      ]) {
        if (!date) continue;
        const i = nav.findIndex(x => x.date === date);
        if (i < 0) throw new Error("MISSING_SESSION");
        const jump = button(label + " " + date.slice(5), () => select(i));
        jump.dataset.date = date;
        controls.append(jump);
      }
      controls.append(button(t("每日 CSV", "Daily CSV"), () =>
        download("quantos-daily-" + data.end_date + ".csv",
          ["run_id", "date", "equity_twd", "return_pct", "drawdown_pct"],
          nav.map(row => ({...row, run_id: data.run_id})))));
      select(nav.length - 1);
      pane.append(readout, plot, cursor, controls);
      if (r.trough_date && !r.recovery_date) pane.append(note(t("期末仍未回到回撤前高點。",
        "Equity had not regained its prior peak by the final close.")));
    }

    function show(id) {
      mode = id;
      for (const el of tabs.children) el.setAttribute("aria-pressed", String(el.dataset.page === mode));
      pane.replaceChildren();
      ({summary, positions, risk})[mode]();
    }
    function paint(d) {
      if (!valid(d)) return fail("INCONSISTENT_REPORT");
      data = d;
      root.dataset.state = "ready";
      root.setAttribute("aria-busy", "false");
      root.replaceChildren();
      if (d.basis === "TW_FORECASTS") return showForecasts(d);
      const source = node("div", "attr-line attr-source");
      source.append(node("b", "", t("離線回放 · 新台幣", "Replay · TWD")),
        node("span", "", d.start_date + " – " + d.end_date));
      const totals = t(`${d.candidates} 個候選 · ${d.total_settled_trades} 筆平倉部位 · ${d.exit_count} 次出場`,
        `${d.candidates} candidates · ${d.total_settled_trades} closed positions · ${d.exit_count} exits`);
      tabs = node("div", "attr-tabs");
      for (const [id, label] of [["summary", t("標的貢獻", "Contribution")],
        ["positions", t("交易明細", "Positions")], ["risk", t("每日風險", "Daily risk")]]) {
        const el = button(label, () => show(id));
        el.dataset.page = id;
        tabs.append(el);
      }
      pane = node("div", "attr-pane");
      root.append(source, note(totals), tabs, pane);
      show(mode);
    }
    return {pending, paint, fail};
  }
  window.QuantosAttribution = {mount};
})();
