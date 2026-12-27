// Read-only estimate. Never copy a projected fill into the order ticket or ledger.
(() => {
  "use strict";
  const get = id => document.getElementById(id);
  const number = (value, places = 2) => value.toLocaleString("en-US", {
    minimumFractionDigits: places, maximumFractionDigits: places
  });
  const cash = n => (n < 0 ? "−" : "") + "NT$" + number(Math.abs(n));
  const rate = (v, places = 2) => number(100 * v, places) + "%";
  const finite = (data, keys) => keys.every(key => Number.isFinite(data?.[key]));
  const same = (a, b) => Math.abs(a - b) < 0.005;
  const validDate = value => typeof value === "string" && /^\d{4}-\d\d-\d\d$/.test(value)
    && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;

  // Verify response identity, share counts and cash before showing or exporting it.
  function matches(data, req) {
    if (!data || data.input_source !== "OBSERVED" || !validDate(data.as_of)
        || data.symbol !== req.symbol || data.side !== req.side || data.execution_mode !== req.execution_mode
        || data.total_shares !== req.total_shares || data.risk_aversion_lambda !== req.risk_aversion
        || data.total_duration_minutes !== req.duration_minutes || data.num_slices !== req.num_slices
        || !Array.isArray(data.slices) || data.slices.length !== req.num_slices) return false;
    const metrics = ["initial_price", "daily_volatility_pct", "adv_20_shares", "sell_tax_rate", "commission_rate",
      "minimum_commission_twd", "total_tax_twd", "total_commission_twd", "total_friction_twd", "tick_impact_twd",
      "estimated_total_cost_twd", "estimated_cash_flow_twd", "gross_notional_twd", "expected_cost_twd",
      "expected_slippage_bps", "cvar_95_twd", "cost_savings_vs_twap_twd"];
    if (!finite(data, metrics) || data.initial_price <= 0 || data.daily_volatility_pct <= 0
        || data.adv_20_shares <= 0 || data.commission_rate <= 0 || data.minimum_commission_twd < 0
        || data.sell_tax_rate < 0 || (req.side === "BUY" && data.sell_tax_rate !== 0)) return false;

    let remaining = req.total_shares, gross = 0, fees = 0, tax = 0;
    for (const [index, s] of data.slices.entries()) {
      if (!finite(s, ["time_minutes", "trade_shares", "remaining_shares", "gross_notional", "discrete_tick_price",
        "broker_commission", "transaction_tax", "pct_of_total"]) || s.step !== index + 1
          || !Number.isSafeInteger(s.trade_shares) || s.trade_shares < 0 || s.trade_shares > remaining
          || !same(s.time_minutes, s.step * req.duration_minutes / req.num_slices)
          || Math.abs(s.pct_of_total - 100 * s.trade_shares / req.total_shares) > 0.005001
          || s.broker_commission < 0 || s.transaction_tax < 0 || s.discrete_tick_price <= 0
          || !same(s.gross_notional, s.trade_shares * s.discrete_tick_price)
          || (s.trade_shares === 0 && (s.broker_commission || s.transaction_tax))) return false;
      remaining -= s.trade_shares;
      if (remaining !== s.remaining_shares) return false;
      gross += s.gross_notional;
      fees += s.broker_commission;
      tax += s.transaction_tax;
    }
    const sign = data.side === "BUY" ? 1 : -1;
    return remaining === 0 && same(gross, data.gross_notional_twd)
      && same(fees, data.total_commission_twd) && same(tax, data.total_tax_twd)
      && same(fees + tax, data.total_friction_twd)
      && same(sign * (gross - data.initial_price * req.total_shares), data.tick_impact_twd)
      && same(data.tick_impact_twd + fees + tax, data.estimated_total_cost_twd)
      && same(-sign * gross - fees - tax, data.estimated_cash_flow_twd);
  }

  // Numeric fields only, plus validated symbol/date/side. Preserve leading zeroes in the source CSV.
  function scheduleCsv(data) {
    const fields = ["symbol", "as_of", "side", "total_shares", "initial_price", "adv_20_shares",
      "daily_volatility_pct", "risk_aversion_lambda", "commission_rate", "minimum_commission_twd", "sell_tax_rate"];
    const perSlice = ["step", "time_minutes", "trade_shares", "remaining_shares", "discrete_tick_price",
      "gross_notional", "broker_commission", "transaction_tax"];
    const rows = [[...fields, ...perSlice, "tick_impact_twd", "estimated_cost_twd", "cash_change_twd"]];
    const sign = data.side === "BUY" ? 1 : -1;
    for (const s of data.slices) {
      const impact = sign * (s.gross_notional - s.trade_shares * data.initial_price);
      const fees = s.broker_commission + s.transaction_tax;
      rows.push([...fields.map(k => data[k]), ...perSlice.map(k => s[k]), impact.toFixed(2),
        (impact + fees).toFixed(2), (-sign * s.gross_notional - fees).toFixed(2)]);
    }
    return rows.map(row => row.join(",")).join("\r\n") + "\r\n";
  }

  function render(data, t) {
    const text = (id, value) => { get(id).textContent = value; };
    text("acTotal", cash(data.estimated_total_cost_twd));
    text("acCash", cash(data.estimated_cash_flow_twd));
    text("acTickCost", cash(data.tick_impact_twd));
    text("acFrictionVal", cash(data.total_friction_twd));
    text("acSlippageBpsVal", number(data.expected_slippage_bps) + " bps");
    text("acCostTwdVal", cash(data.expected_cost_twd));
    text("acCvarVal", cash(data.cvar_95_twd));
    text("acSavingsVal", cash(data.cost_savings_vs_twap_twd));
    const fee = rate(data.commission_rate, 4), min = cash(data.minimum_commission_twd);
    const tax = rate(data.sell_tax_rate, 2);
    text("acBasis", t(
      `手續費 ${fee}，每筆至少 ${min}。本次稅率 ${tax}。各時段買進價向上取檔，賣出價向下取檔。`,
      `Commission ${fee}, minimum ${min} per trade. Tax ${tax}. Buy prices round up to the next tick and sells round down.`
    ));
    const adv = number(data.adv_20_shares), vol = number(data.daily_volatility_pct, 4) + "%";
    const risk = data.risk_aversion_lambda;
    text("acModelInputs", t(
      `日均量 ${adv} 股 · 日波動率 ${vol} · 風險厭惡係數 ${risk}`,
      `Mean daily volume ${adv} shares · daily volatility ${vol} · risk aversion ${risk}`
    ));
    const body = get("acScheduleTableBody");
    for (const s of data.slices) {
      const row = body.insertRow();
      [number(s.time_minutes, 2).replace(/\.00$/, ""), number(s.trade_shares, 0), number(s.remaining_shares, 0),
        number(s.pct_of_total), s.trade_shares ? number(s.discrete_tick_price) : "—",
        number(s.gross_notional), number(s.broker_commission), number(s.transaction_tax)]
        .forEach(value => { row.insertCell().textContent = value; });
    }
    renderBars(data, t, body);
    get("acResults").hidden = false;
  }

  function renderBars(data, t, table) {
    const chart = get("acBars"), rows = Array.from(table.rows);
    const peak = Math.max(...data.slices.map(s => s.trade_shares));
    chart.style.setProperty("--mean", 95 * data.total_shares / data.num_slices / peak + "%");
    const buttons = data.slices.map(s => {
      const button = document.createElement("button"), bar = document.createElement("span");
      const minutes = number(s.time_minutes).replace(/\.00$/, ""), shares = number(s.trade_shares, 0);
      const value = t(minutes + " 分 · " + shares + " 股", minutes + " min · " + shares + " shares");
      button.type = "button";
      button.setAttribute("aria-label", value + " · " + number(s.pct_of_total) + "%");
      bar.style.height = (95 * s.trade_shares / peak) + "%";
      button.append(bar);
      chart.append(button);
      return button;
    });
    function select(index, scroll) {
      buttons.forEach((item, i) => {
        item.setAttribute("aria-pressed", String(i === index));
        item.tabIndex = i === index ? 0 : -1;
        rows[i].toggleAttribute("data-active", i === index);
      });
      get("acCursor").textContent = buttons[index].getAttribute("aria-label");
      if (scroll) {
        const scroller = table.closest(".ac-scroll");
        const offset = rows[index].getBoundingClientRect().top - scroller.getBoundingClientRect().top;
        scroller.scrollTop += offset - scroller.clientHeight / 2;
      }
    }
    buttons.forEach((item, index) => {
      item.addEventListener("click", () => select(index, true));
      item.addEventListener("keydown", event => {
        const target = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: buttons.length - 1 }[event.key];
        if (typeof target !== "number") return;
        event.preventDefault();
        event.stopPropagation();
        if (buttons[target]) {
          select(target, true);
          buttons[target].focus({ preventScroll: true });
        }
      });
    });
    select(0, false);
    table.closest(".ac-scroll").scrollTop = 0;
  }

  function mount(t, lookup) {
    const run = get("acRun"), report = get("acResults"), status = get("acStatus");
    let current = "", pending, result;
    const read = () => ({
      symbol: get("orderCode").value.trim().toUpperCase().replace(/\.(TW|TWO)$/, ""),
      total_shares: Number(get("orderLots").value) * 1000, side: get("orderAction").value,
      execution_mode: "SWING", duration_minutes: Number(get("acDuration").value),
      num_slices: Number(get("acIntervals").value), risk_aversion: Number(get("acRisk").value)
    });
    function clear(message, state = "ready") {
      result = null;
      report.hidden = true;
      get("acBars").replaceChildren();
      get("acCursor").textContent = "";
      for (const el of report.querySelectorAll(".ac-metrics strong, #acModelInputs, #acBasis, tbody")) el.replaceChildren();
      status.dataset.state = state;
      status.textContent = message;
      run.disabled = state === "loading";
    }
    function sync() {
      const req = read(), key = JSON.stringify(req);
      if (current === key) return;
      current = key;
      pending?.abort();
      pending = null;
      const valid = /^\d{4,6}[A-Z]?$/.test(req.symbol) && Number.isSafeInteger(req.total_shares / 1000)
        && req.total_shares > 0 && req.total_shares <= 1000000;
      get("acSummary").textContent = valid ? req.symbol + " · " + number(req.total_shares, 0) + t(" 股", " shares") : "";
      clear(valid ? t("選擇條件後按「試算成本」。", "Choose a schedule, then select Estimate.")
        : t("請在上方輸入代號和 1 至 1,000 的整數張數。", "Enter a symbol and 1 to 1,000 whole lots above."),
        valid ? "ready" : "error");
      run.disabled = !valid;
    }
    async function estimate() {
      sync();
      if (run.disabled) return;
      const req = read(), controller = new AbortController();
      pending = controller;
      const active = () => pending === controller && current === JSON.stringify(read());
      clear(t("正在核對近 20 日量價…", "Checking the last 20 sessions…"), "loading");
      const timer = setTimeout(() => controller.abort(), 15000);
      try {
        const identity = await lookup(req.symbol);
        if (!active()) return;
        if (!identity?.known || identity.kind === "INDEX") {
          clear(t("無法確認這個現股代號，請核對後重試。", "Could not verify this symbol. Check it and try again."), "error");
          return;
        }
        const response = await fetch("/api/terminal/execution/almgren_chriss", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(req),
          signal: controller.signal
        });
        const body = await response.json();
        if (!active()) return;
        if (body?.status === "DATA_UNAVAILABLE") {
          clear(t("缺少連續 21 日收盤價或有效成交量與波動率。", "Requires 21 consecutive closes, valid volume and measurable volatility."), "error");
        } else if (!response.ok || body?.status !== "success" || !matches(body.data, req)) {
          clear(t("試算資料不完整或金額無法核對，請重試。", "Could not reconcile the estimate. Try again."), "error");
        } else {
          const data = body.data;
          const price = cash(data.initial_price);
          const side = req.side === "BUY" ? t("買進", "Buy") : t("賣出", "Sell");
          const size = number(req.total_shares, 0);
          clear(t(`${data.as_of} 收盤 ${price} · ${side} ${req.symbol} 共 ${size} 股`,
                  `${data.as_of} close ${price} · ${side} ${size} shares of ${req.symbol}`), "success");
          render(data, t);
          result = data;
        }
      } catch {
        if (active()) clear(t("試算暫時無法使用，請稍後重試。", "Estimate unavailable. Try again."), "error");
      } finally {
        clearTimeout(timer);
        if (pending === controller) pending = null;
        sync();
      }
    }
    get("acExport").addEventListener("click", () => {
      sync();
      if (!result) return;
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([scheduleCsv(result)], {type: "text/csv;charset=utf-8"}));
      link.download = `quantos-estimate-${result.symbol}-${result.as_of}-${result.side}.csv`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    });
    for (const id of ["orderCode", "orderLots", "orderAction", "acDuration", "acIntervals", "acRisk"]) {
      get(id).addEventListener("input", sync);
      get(id).addEventListener("change", sync);
    }
    run.addEventListener("click", estimate);
    get("acPlanner").addEventListener("toggle", sync);
    sync();
    return { sync };
  }

  window.QuantosExecution = { mount, matches, scheduleCsv };
})();
