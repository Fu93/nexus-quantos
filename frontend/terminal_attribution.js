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
  const prices = ["entry_fill", "exit_fill", "entry_reference", "entry_low", "entry_high", "exit_reference", "exit_open",
    "exit_low", "exit_high", "comparison_exit"];
  const amounts = ["fixed_slippage_twd", "cash_slippage_twd", "impact_ticks_twd", "commission_twd", "tax_twd",
    "reference_gross_twd", "foregone_gap_twd", "entry_drag_twd", "exit_drag_twd",
    "entry_costs_twd", "exit_costs_twd"];
  const balances = ["cash_twd", "market_value_twd", "short_proceeds_twd", "locked_margin_twd", "gross_market_value_twd"];
  const money = x => finite(x) && Number.isSafeInteger(cents(x)) && Math.abs(cents(x) - x * 100) < .00001;
  const inRange = (x, lo, hi) => lo <= x && x <= hi;
  function checkedFill(p, f) {
    const dir = p.direction, size = f.quantity * dir;
    if (![1, -1].includes(dir) || (dir === -1 && f.quantity % 1000) ||
        !prices.every(k => money(f[k]) && f[k] > 0) ||
        !amounts.every(k => money(f[k]) && (k === "reference_gross_twd" || f[k] >= 0)) ||
        !inRange(f.entry_reference, f.entry_low, f.entry_high) || !inRange(f.exit_open, f.exit_low, f.exit_high) ||
        !inRange(f.comparison_exit, f.exit_low, f.exit_high) ||
        f.entry_outside !== !inRange(p.entry_price, f.entry_low, f.entry_high) ||
        f.exit_outside !== !inRange(f.exit_price, f.exit_low, f.exit_high)) return false;
    const gap = /^TP[12] /.test(f.exit_reason) && p.entry_date < f.exit_date &&
      dir * (f.exit_open - f.exit_reference) > 0;
    const basis = gap ? f.exit_open : f.exit_reference;
    return f.entry_fill === f.entry_reference && f.exit_fill === basis &&
      cents(f.fixed_slippage_twd) >= cents(f.cash_slippage_twd) &&
      cents(f.fixed_slippage_twd) - cents(f.cash_slippage_twd) + cents(f.impact_ticks_twd) ===
        cents(f.entry_drag_twd) + cents(f.exit_drag_twd) &&
      cents(f.commission_twd) + cents(f.tax_twd) + cents(f.cash_slippage_twd) === cents(f.costs_twd) &&
      f.comparison_exit === basis && cents(f.reference_gross_twd) === size * (cents(basis) - cents(f.entry_reference)) &&
      cents(f.foregone_gap_twd) === size * (cents(basis) - cents(f.exit_reference)) &&
      cents(f.entry_drag_twd) === size * (cents(p.entry_price) - cents(f.entry_reference)) &&
      cents(f.exit_drag_twd) === size * (cents(f.exit_reference) - cents(f.exit_price)) &&
      cents(f.gross_twd) === size * (cents(f.exit_price) - cents(p.entry_price)) &&
      cents(f.entry_costs_twd) + cents(f.exit_costs_twd) === cents(f.costs_twd);
  }
  function checkedBook(d) {
    const report = d.execution, fills = d.trades.flatMap(p => p.fills);
    if (!report || new Set(fills.map(f => f.id)).size !== fills.length ||
        !amounts.every(k => money(report[k]) && cents(report[k]) === total(fills, k)) ||
        report.outside_entries !== d.trades.filter(p => p.fills[0].entry_outside).length ||
        report.outside_exits !== fills.filter(f => f.exit_outside).length ||
        report.favorable_gaps !== fills.filter(f => f.foregone_gap_twd > 0).length ||
        report.outside_targets !== fills.filter(f => !inRange(f.exit_reference, f.exit_low, f.exit_high)).length) return false;
    const days = new Map(d.risk.timeline.map(x => [x.date, {cash:0, held:0, delta:0}]));
    for (const p of d.trades) {
      const start = days.get(p.entry_date), end = days.get(p.exit_date);
      if (!start || !end || p.entry_date <= p.signal_date || p.exit_date !== p.fills.at(-1).exit_date) return false;
      start.delta++;
      end.delta--;
      for (const f of p.fills) {
        const exit = days.get(f.exit_date);
        if (!exit || f.exit_date < p.entry_date || f.exit_date > p.exit_date || !checkedFill(p, f) ||
            !["entry_reference", "entry_low", "entry_high", "entry_fill"].every(k => p.fills[0][k] === f[k])) return false;
        const value = cents(p.entry_price) * f.quantity;
        const deposit = p.direction === -1 ? value * 9 / 10 : value;
        if (p.direction === -1) {
          start.held += value;
          exit.held -= value;
        }
        start.cash -= deposit + cents(f.entry_costs_twd);
        exit.cash += deposit + cents(f.gross_twd) - cents(f.exit_costs_twd);
      }
    }
    let cash = cents(d.initial_capital_twd), held = 0, positions = 0, peak = 0, prior = 0;
    return d.risk.timeline.every(x => {
      const flow = days.get(x.date);
      cash += flow.cash;
      held += flow.held;
      positions += flow.delta;
      const equity = cents(x.equity_twd);
      peak = Math.max(peak, equity);
      const validReturn = prior ? Math.abs(100 * (equity - prior) / prior - x.return_pct) < 1e-8 : x.return_pct === null;
      prior = equity;
      return balances.every(k => money(x[k])) && cash === cents(x.cash_twd) && held === cents(x.short_proceeds_twd) &&
        held * 9 / 10 === cents(x.locked_margin_twd) && positions === x.open_positions &&
        cash + held * 19 / 10 + cents(x.market_value_twd) === equity &&
        x.gross_market_value_twd >= Math.abs(x.market_value_twd) && (held > 0 || x.gross_market_value_twd === x.market_value_twd) &&
        validReturn && Math.abs(100 * (equity - peak) / peak - x.drawdown_pct) < 1e-8;
    });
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
      checkedBook(d) && list.every(x => {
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
      "gross_twd", "costs_twd", "net_twd", ...prices, ...amounts, "entry_outside", "exit_outside"];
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
      const a = d.execution, slip = node("details", "attr-assumptions");
      slip.append(node("summary", "", t("從參考價到淨損益", "From reference prices to net P&L")),
        metrics([t("參考損益", "Reference P&L"), signed(a.reference_gross_twd)],
          [t("停利價差", "Capped gaps"), number(a.foregone_gap_twd)],
          [t("進場價差", "Entry impact"), number(a.entry_drag_twd)],
          [t("出場價差", "Exit impact"), number(a.exit_drag_twd)]),
        note(t(`固定股數下，有 ${a.favorable_gaps} 筆隔夜跳空只認停利價。參考損益扣除這筆價差、進出場衝擊與檔位取整，即為毛損益。`,
          `At fixed quantities, ${a.favorable_gaps} favorable opening gaps were capped at the target. Subtract the gaps and both rounded price impacts from reference P&L to get gross. `)),
        note(t(`毛損益再扣進場 ${number(a.entry_costs_twd)} 元及出場 ${number(a.exit_costs_twd)} 元。費稅與固定滑價只扣一次。`,
          `Gross less entry charges of NT$${number(a.entry_costs_twd)} and exit charges of NT$${number(a.exit_costs_twd)} gives net. Charges include fees, taxes and any fixed slippage.`)),
        note(t(`模型進場價有 ${a.outside_entries} 筆、出場價有 ${a.outside_exits} 筆超出當日高低區間，其中 ${a.outside_targets} 筆停利門檻已在區間外。此處為扣除成本的折算價，模擬成交使用折算前的市場價。`,
          `Modeled prices fall outside the daily range for ${a.outside_entries} entries and ${a.outside_exits} exits. Of those exits, ${a.outside_targets} targets already lay outside the bar. These are cost-adjusted values. The simulated fills use market prices before these deductions.`)));
      slip.append(note(t("按成本類別拆解同一筆損益，以下金額已包含在上方計算中。",
        "The same deductions grouped by cost type, already included above.")),
        metrics([t("固定滑價", "Base slippage"), number(a.fixed_slippage_twd)],
          [t("衝擊與檔位", "Impact & ticks"), number(a.impact_ticks_twd)],
          [t("手續費", "Commission"), number(a.commission_twd)],
          [t("交易稅", "Tax"), number(a.tax_twd)]));
      pane.append(slip);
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
          number(row.quantity, 0) + " × " + number(row.fills[0].entry_fill)].join(" · ")),
        metrics([t("毛損益", "Gross"), signed(row.gross_twd)], [t("成本", "Costs"), number(row.costs_twd)],
          [t("淨損益", "Net"), signed(row.net_twd), tone(row.net_twd)], [t("淨報酬", "Return"), percent(row.net_return_pct)]));
      const first = row.fills[0];
      el.append(note([t("次日開盤 ", "Next open ") + number(first.entry_reference),
        number(first.entry_low) + "–" + number(first.entry_high),
        t("進場成本價 ", "Effective entry ") + number(row.entry_price) +
          (first.entry_outside ? t("（區間外）", " (outside range)") : "")].join(" · ")));
      for (const f of row.fills) {
        const fill = node("div", "attr-fill");
        fill.append(node("span", "", f.exit_date), node("span", "", reason(f.exit_reason)),
          node("b", tone(f.net_twd), signed(f.net_twd)),
          node("small", "", [number(f.quantity, 0) + " × " + number(f.exit_fill),
            t("毛損益 ", "Gross ") + signed(f.gross_twd), t("成本 ", "Costs ") + number(f.costs_twd)].join(" · ")));
        fill.append(node("small", "", [t("開盤 ", "Open ") + number(f.exit_open),
          number(f.exit_low) + "–" + number(f.exit_high),
          t("出場基準 ", "Exit basis ") + number(f.exit_reference),
          t("出場折算價 ", "Effective exit ") + number(f.exit_price) +
            (f.exit_outside ? t("（區間外）", " (outside range)") : "")].join(" · ")));
        fill.append(node("small", "", [
          t("滑價 ", "Slippage ") + number(f.fixed_slippage_twd),
          t("衝擊與檔位 ", "Impact & ticks ") + number(f.impact_ticks_twd),
          t("手續費 ", "Fee ") + number(f.commission_twd),
          t("稅 ", "Tax ") + number(f.tax_twd)].join(" · ")));
        if (f.foregone_gap_twd) fill.append(node("small", "", t("未計入的有利跳空價差 ", "Capped gap · NT$") + number(f.foregone_gap_twd)));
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
          ["run_id", "date", "equity_twd", "return_pct", "drawdown_pct", "open_positions", ...balances],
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
