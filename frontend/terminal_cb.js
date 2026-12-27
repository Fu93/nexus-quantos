/* Pair observed closes by date. User assumptions never become a stored bond quotation. */
(() => {
  "use strict";
  const finite = Number.isFinite;
  const positive = n => finite(n) && n > 0;
  const code = value => /^[0-9]{2}[0-9A-Z]{2,6}$/.test(value || "");
  const day = value => /^\d{4}-\d{2}-\d{2}$/.test(value || "") && Number.isFinite(Date.parse(value));
  const number = (n, places = 2) => finite(n) ? n.toLocaleString("en-US", {
    minimumFractionDigits: places, maximumFractionDigits: places,
  }) : "—";
  const pct = n => finite(n) ? (n > 0 ? "+" : "") + number(n) + "%" : "—";
  const tone = n => !n ? "" : n > 0 ? "cb-plus" : "cb-minus";
  const pair = r => r && code(r.underlying_code) && code(r.cb_code) && day(r.quote_date)
    && day(r.maturity_date) && r.quote_date < r.maturity_date && positive(r.spot_price)
    && positive(r.cb_market_price) && positive(r.conversion_price) && finite(r.premium_pct);
  function node(tag, cls = "", text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function action(label, listener, id) {
    const btn = node("button", "", label);
    if (id) btn.id = id;
    btn.type = "button";
    btn.addEventListener("click", listener);
    return btn;
  }
  function stat(label, value, cls = "") {
    const el = node("div");
    el.append(node("span", "", label), node("b", cls, value));
    return el;
  }
  function stats(...rows) {
    const el = node("div", "cb-stats");
    el.append(...rows.map(row => stat(...row)));
    return el;
  }
  function label(caption, field) {
    const el = node("label");
    el.append(node("span", "", caption), field);
    return el;
  }
  function field(name, value, min, max, step = "any") {
    const el = node("input");
    el.id = "cb-" + name;
    el.name = name;
    el.type = "number";
    el.inputMode = step === "1" ? "numeric" : "decimal";
    el.required = true;
    el.step = step;
    el.min = min;
    el.max = max;
    el.value = value;
    return el;
  }
  function plus(date, n) {
    return new Date(Date.parse(date) + n * 86400000).toISOString().slice(0, 10);
  }
  function validate(plan, sym, selected, ref, inputs) {
    const g = plan?.greeks_summary;
    const shocks = plan?.convexity_scenarios;
    const near = (a, b) => finite(a) && finite(b) && Math.abs(a - b) <= 1e-6;
    return g && plan.symbol === sym && plan.quote_date === ref.date && near(g.stock_price, ref.close)
      && plan.holding_cb_bonds === +inputs.get("holding_cb_bonds")
      && near(g.volatility_pct, 100 * +inputs.get("volatility"))
      && near(g.dividend_yield_pct, 100 * +inputs.get("dividend_yield"))
      && near(g.credit_spread_pct, 100 * +inputs.get("credit_spread"))
      && (selected
        ? plan.basis === "PAIRED_CLOSE" && plan.cb_code === selected.cb_code
          && near(g.cb_market_price, selected.cb_market_price) && plan.maturity_date === selected.maturity_date
          && near(g.conversion_price, selected.conversion_price) && near(g.parity_premium_pct, selected.premium_pct)
        : plan.basis === "SCENARIO" && plan.cb_code == null && g.cb_market_price == null && g.parity_premium_pct == null
          && near(g.conversion_price, +inputs.get("conversion_price")) && plan.maturity_date === inputs.get("maturity_date")
          && (inputs.has("reference_price") ? near(plan.scenario_price, +inputs.get("reference_price"))
            && finite(plan.scenario_premium_pct) : plan.scenario_price == null && plan.scenario_premium_pct == null))
      && near(plan.executable_short_shares + plan.residual_unhedged_shares, plan.delta_shares)
      && Array.isArray(shocks) && shocks.length === 5 && shocks.every((r, i) =>
        r.price_shock_pct === ["-10%", "-5%", "+0%", "+5%", "+10%"][i]
        && near(r.cb_leg_pnl_twd + r.stock_short_leg_pnl_twd - r.friction_cost_twd, r.net_portfolio_pnl_twd));
  }
  function results(el, p, t) {
    const g = p.greeks_summary, c = p.cost_model;
    const manual = p.basis === "SCENARIO";
    el.replaceChildren();
    const header = node("div", "cb-head");
    header.append(node("b", "", manual ? t("假設試算", "Scenario") : p.cb_code),
      node("span", "", `${p.symbol} · ${p.quote_date} → ${p.maturity_date} · ${p.days_to_maturity}${t(" 天", "d")}`));
    const bar = node("div", "cb-exposure");
    bar.setAttribute("aria-hidden", "true");
    const held = node("div");
    held.style.width = Math.max(0, Math.min(100, p.hedge_ratio_pct || 0)) + "%";
    bar.append(held);
    el.append(header, stats(
      [t("轉換價值", "Parity"), number(g.conversion_parity)],
      [manual ? t("假設溢價率", "Scenario premium") : t("同日溢價率", "Quoted premium"),
        pct(manual ? p.scenario_premium_pct : g.parity_premium_pct)],
      [t("模型值", "Model value"), number(g.theoretical_price)],
      [t("面額折現", "Face PV"), number(g.bond_floor)],
    ), node("p", "cb-note", t("每 100 元面額。模型值僅供敏感度比較。", "Per 100 face. Model values are sensitivity estimates.")),
    stats(
      [t("股價曝險", "Delta shares"), number(p.delta_shares)],
      [t("整張股數", "Board shares"), number(p.executable_short_shares, 0), "cb-blue"],
      [t("整張覆蓋率", "Coverage"), finite(p.hedge_ratio_pct) ? number(p.hedge_ratio_pct) + "%" : "—", "cb-blue"],
      [t("剩餘股數", "Residual shares"), number(p.residual_unhedged_shares), "cb-amber"],
    ), bar);
    const title = node("div", "cb-head");
    title.append(node("b", "", t("股價衝擊", "Spot shock")), node("span", "", t("扣假設成本後 · 元", "After model costs · TWD")));
    el.append(title);
    const shocks = p.convexity_scenarios;
    const max = Math.max(1, ...shocks.map(x => Math.abs(x.net_portfolio_pnl_twd)));
    for (const row of shocks) {
      const net = row.net_portfolio_pnl_twd;
      const line = node("div", "cb-shock " + tone(net));
      const track = node("div", "cb-track");
      const mark = node("i");
      mark.style.width = (50 * Math.abs(net) / max) + "%";
      mark.style[net > 0 ? "left" : "right"] = "50%";
      track.append(mark);
      line.append(node("span", "", row.price_shock_pct), track, node("b", "", (net > 0 ? "+" : "") + number(net)));
      el.append(line);
    }
    const info = node("details");
    info.id = "cbGreeks";
    const greeks = g.greeks;
    const costs = shocks[2].charges_twd;
    info.append(node("summary", "", t("敏感度、模型與成本明細", "Greeks, assumptions and costs")),
      node("p", "cb-note", t("每 100 元面額。Vega 按波動率 1 個百分點，Theta 按日曆日。", "Per 100 face. Vega per volatility point, theta per calendar day.")),
      stats(["Delta", number(greeks.bond_delta, 5)], ["Gamma", number(greeks.bond_gamma, 6)],
        ["Vega", number(greeks.bond_vega, 5)], ["Theta", number(greeks.bond_theta_daily, 5)]),
      node("p", "cb-note", t(
        `每張面額 10 萬元，可轉換 ${number(p.shares_per_bond)} 股。利率 ${number(g.risk_free_rate_pct)}%。歐式買權加零息債，忽略票息、提前贖回、賣回、違約與轉換窗口。`,
        `TWD 100,000 face per bond · ${number(p.shares_per_bond)} shares · risk-free rate ${number(g.risk_free_rate_pct)}%. European call plus zero-coupon debt. Ignores coupons, calls, puts, default and conversion windows.`)),
      node("p", "cb-note", t(
        `固定剩餘年期重估，依模型值計雙邊轉債手續費各 ${c.cb_fee_pct}%。現股各 ${number(c.stock_fee_pct, 4)}%，每筆最低 ${c.min_stock_fee_twd} 元，賣出稅 ${c.stock_sell_tax_pct}%。另估借券 ${c.borrow_days} 日、年率 ${c.annual_borrow_pct}%。`,
        `Constant maturity. Fees per leg use model marks for bonds (${c.cb_fee_pct}%) and stock notionals (${number(c.stock_fee_pct, 4)}%, min TWD ${c.min_stock_fee_twd}). Stock sell tax ${c.stock_sell_tax_pct}%. Borrow budget for ${c.borrow_days} days at ${c.annual_borrow_pct}% p.a.`)),
      node("b", "", t("股價不變時的假設成本 · 元", "Unchanged spot · costs in TWD")),
      stats([t("轉債費稅", "Bond charges"), number(costs.cb_commission + costs.cb_sell_tax)],
        [t("現股手續費", "Stock fees"), number(costs.stock_commission)],
        [t("賣出稅", "Sell tax"), number(costs.stock_sell_tax)], [t("借券", "Borrow"), number(costs.borrow)]));
    el.append(node("p", "cb-note", t("僅做模型壓力測試。未驗證可借數量，未計滑價與流動性。", "Model stress only. Borrow availability, slippage and liquidity are unverified.")), info);
    el.append(action(t("匯出試算 JSON", "Download model JSON"), () => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(p, null, 2) + "\n"], {type:"application/json"}));
      const a = node("a");
      a.href = url;
      a.download = `CB-${p.symbol}-${p.cb_code || "scenario"}-${p.quote_date}.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, "cbExport"));
  }

  // Reconcile the chosen report with the chart actually on screen. Either
  // response may finish first. A scenario never reprices the paper ticket.
  function compareDates(root, chart, t) {
    const label = root.querySelector("#cbDateCheck");
    if (!label) return;
    label.hidden = true;
    label.textContent = "";
    const {symbol, date, price} = label.dataset;
    if (!chart || chart.code !== symbol || chart.price_unit !== "TWD" || !positive(chart.current_price)
        || !day(chart.data_date) || !day(date) || !positive(Number(price))) return;
    const close = number(chart.current_price);
    if (date === chart.data_date && Number(price) === chart.current_price) return;
    label.hidden = false;
    label.textContent = t(
      `轉債頁採用 ${date} 收盤 ${number(Number(price))} 元。走勢圖為 ${chart.data_date} 收盤 ${close} 元。試算不會更改模擬委託價。`,
      `This panel uses the ${date} close of NT$${number(Number(price))}. The chart shows NT$${close} on ${chart.data_date}. This calculation leaves the paper ticket unchanged.`
    );
  }

  let requested = null;
  function draw(root, {stock, market, sym, t, active, request, switchTo, chart}) {
    if (stock?.code !== sym || !Array.isArray(stock.convertible_bonds)) throw new Error("Invalid stock");
    const rows = stock.convertible_bonds.filter(r => pair(r) && r.underlying_code === sym);
    const target = requested?.underlying_code === sym ? requested : null;
    requested = null;
    const ref = stock.reference_close;
    const available = day(ref?.date) && positive(ref?.close);
    const all = (market?.bonds || []).filter(pair);
    const book = node("details", "cb-book");
    book.id = "cbBook";
    if (all.length) {
      const search = node("input");
      search.type = "search";
      search.placeholder = t("股票、債券代號或名稱", "Stock, bond code or name");
      search.setAttribute("aria-label", search.placeholder);
      const list = node("div", "cb-list");
      const show = () => {
        const q = search.value.trim().toUpperCase();
        list.replaceChildren();
        for (const r of all) {
          if (![r.cb_code, r.cb_name, r.underlying_code, r.underlying_name]
              .some(v => String(v || "").toUpperCase().includes(q))) continue;
          const btn = action("", () => {
            book.open = false;
            if (r.underlying_code !== sym) {
              requested = r;
              switchTo(r.underlying_code);
            } else if (rows.some(x => x.cb_code === r.cb_code && x.quote_date === r.quote_date)) {
              selection.value = r.cb_code;
              choose();
              selection.focus();
            } else {
              book.open = true;
              list.textContent = t("清單已變更，請重新開啟 CB。", "List changed. Please reopen CB.");
            }
          });
          btn.append(node("b", "", r.cb_code), node("span", "", r.cb_name),
            node("span", "", r.quote_date), node("b", "", pct(r.premium_pct)));
          list.append(btn);
        }
        if (!list.childElementCount) list.textContent = t("查無相符報價", "No matching quote");
      };
      search.addEventListener("input", show);
      book.addEventListener("toggle", () => { if (book.open) show(); });
      book.append(node("summary", "", t(`本地股債配對 · ${all.length} 筆`, `Local pairs · ${all.length}`)),
        node("p", "cb-note", t("選擇債券可查看轉換條款，溢價率各依當日報價。", "Choose a bond for terms. Premiums use each row’s date.")), search, list);
    }
    const panel = node("div");
    root.replaceChildren(panel);
    if (all.length) root.prepend(book);
    if (!rows.length && !available) {
      panel.append(node("p", "cb-note", t(`${sym} 缺少有日期的收盤價，無法試算。`, `No dated close for ${sym}. Scenario unavailable.`)));
      return;
    }
    const form = node("form");
    form.id = "cbForm";
    const headline = node("div", "cb-head");
    const notice = node("p", "cb-note");
    notice.id = "cbSource";
    const dates = node("p", "cb-note cb-amber");
    dates.id = "cbDateCheck";
    dates.hidden = true;
    dates.setAttribute("aria-live", "polite");
    const selection = node("select");
    selection.id = "cbIssue";
    for (const r of rows) selection.add(new Option(`${r.cb_code} · ${r.cb_name || r.underlying_code}`, r.cb_code));
    if (available) selection.add(new Option(t("自訂假設", "Scenario"), ""));
    if (target && rows.some(r => r.cb_code === target.cb_code && r.quote_date === target.quote_date)) {
      selection.value = target.cb_code;
    } else if (target || rows.length > 1) {
      const prompt = new Option(t("選擇債券", "Choose issue"), "PICK");
      prompt.disabled = true;
      selection.prepend(prompt);
      selection.value = "PICK";
    }
    const conversion = field("conversion_price", "", 0.0001, 1e7);
    const price = field("reference_price", "", 0.0001, 1e7);
    price.required = false;
    price.placeholder = t("選填", "Optional");
    const expiry = node("input");
    expiry.type = "date";
    expiry.id = "cb-maturity_date";
    expiry.name = "maturity_date";
    expiry.required = true;
    if (available) {
      expiry.min = plus(ref.date, 1);
      expiry.max = plus(ref.date, 365 * 50);
    }
    const qty = field("holding_cb_bonds", 10, 1, 100000, "1");
    const vol = field("volatility", 30, 0.01, 500);
    const div = field("dividend_yield", 2, 0, 100);
    const spread = field("credit_spread", 1.5, 0, 100);
    const termInputs = node("div", "cb-inputs");
    termInputs.append(label(t("轉換價 · 元", "Strike · TWD"), conversion),
      label(t("到期日", "Maturity"), expiry), label(t("假設債價", "Bond input"), price));
    const assumptions = node("div", "cb-inputs cb-four");
    assumptions.append(label(t("持有張數", "Bonds"), qty), label(t("年波動率 %", "Volatility %"), vol),
      label(t("股息率 %", "Yield %"), div), label(t("信用利差 %", "Spread %"), spread));
    const terms = node("div");
    const actions = node("div", "cb-actions");
    const status = node("p", "cb-note");
    status.id = "cbStatus";
    status.setAttribute("role", "status");
    const out = node("div");
    out.id = "cbResult";
    const submit = node("button", "", t("計算曝險", "Run model"));
    submit.type = "submit";
    submit.id = "cbSubmit";
    const example = action(t("試算平價 · 365 天", "Try at par · 365d"), () => {
      if (!available) return;
      conversion.value = ref.close;
      expiry.value = plus(ref.date, 365);
      price.value = "";
      invalidate();
      form.requestSubmit();
    }, "cbExample");
    actions.append(submit, example);
    form.append(termInputs, terms, assumptions, actions);
    panel.append(headline, dates, notice);
    if (rows.length) panel.append(label(t("指定債券或試算", "Issue or scenario"), selection));
    panel.append(form, status, out);
    let seq = 0;
    const issue = () => rows.find(r => r.cb_code === selection.value);
    function invalidate() {
      ++seq;
      out.replaceChildren();
      status.textContent = "";
      form.setAttribute("aria-busy", "false");
      submit.disabled = false;
    }
    function choose() {
      invalidate();
      const bond = issue();
      form.hidden = selection.value === "PICK";
      dates.dataset.symbol = sym;
      dates.dataset.date = form.hidden ? "" : (bond?.quote_date || ref?.date || "");
      dates.dataset.price = form.hidden ? "" : String(bond?.spot_price || ref?.close || "");
      compareDates(root, chart?.(), t);
      if (form.hidden) {
        headline.textContent = sym;
        notice.textContent = target
          ? t("原先選取的報價已變更，請重新選擇。", "Quote has changed. Choose an issue again.")
          : t("同一公司有多檔轉債，請指定債券。", "Multiple issues found. Choose one to start.");
        if (!rows.length && available) panel.insertBefore(selection, form);
        return;
      }
      headline.replaceChildren(node("b", "", sym + " · " + (bond ? t("股債同日", "Paired close") : t("假設試算", "Scenario"))),
        node("b", "cb-blue", `${bond?.quote_date || ref?.date} · ${t("股價", "Spot")} ${number(bond?.spot_price || ref?.close)}`));
      notice.textContent = bond
        ? t("依所選債券的同日收盤計算。溢價率未扣除費用。", "Same-day close for this issue. Premium excludes costs.")
        : (rows.length ? "" : t("本地缺少同日股債報價。", "No matched local quotes. "))
          + t("自行設定轉換價與到期日，或以當日收盤價為轉換價試算。", "Set terms or try the close as the conversion price.");
      if (!rows.length && stock.reason === "INVALID_REPORT") {
        notice.textContent += t("報價檔格式有誤或債券代碼重複。", " Invalid file or duplicate issue.");
      }
      termInputs.hidden = example.hidden = !!bond;
      for (const el of [price, expiry, conversion]) el.disabled = !!bond;
      terms.replaceChildren();
      if (bond) {
        terms.append(stats([t("債券報價", "Bond close"), number(bond.cb_market_price)],
          [t("轉換價", "Strike"), number(bond.conversion_price)],
          [t("到期日", "Maturity"), bond.maturity_date],
          [t("溢價率", "Premium"), pct(bond.premium_pct)]));
        if (bond.source === "TPEX_CB_DAILY_V1") {
          const note = text => terms.append(node("p", "cb-note", text));
          note(t(`櫃買看板 · 價格生效 ${bond.effective_date} · 發行檔 ${bond.registry_date}`,
            `TPEx · Price effective ${bond.effective_date} · Issue register ${bond.registry_date}`));
          const early = bond.quote_date < bond.conversion_start;
          terms.append(node("b", early ? "cb-amber" : "cb-blue",
            t(early ? "尚未到轉換起日" : "公告轉換期間", early ? "Conversion has not started" : "Stated conversion period")
            + ` · ${bond.conversion_start} → ${bond.conversion_end}`));
          if (bond.call_start) terms.append(node("p", "cb-amber", t("贖回期間", "Issuer call") +
            ` · ${bond.call_start} → ${bond.call_end} · ${number(bond.call_price)}`));
          if (bond.put_start) note(t("賣回期間", "Investor put") +
            ` · ${bond.put_start} → ${bond.put_end} · ${number(bond.put_price)}`);
          if (bond.delist_date) note(t("預定下櫃", "Delisting date") + " · " + bond.delist_date);
          note(t("看板由發行人填報，請另核對停止轉換公告。下方模型忽略上述窗口及贖回。", "Issuer-reported. Check conversion suspensions separately. The model ignores these windows and calls."));
        }
        form.requestSubmit();
      }
    }
    form.addEventListener("input", invalidate);
    selection.addEventListener("change", choose);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      invalidate();
      const turn = seq;
      const bond = issue();
      const spot = bond ? {date: bond.quote_date, close: bond.spot_price} : ref;
      const inputs = new URLSearchParams(new FormData(form));
      if (!inputs.get("reference_price")) inputs.delete("reference_price");
      if (bond) inputs.set("cb_code", bond.cb_code);
      inputs.set("quote_date", spot.date);
      for (const input of [vol, div, spread]) inputs.set(input.name, String(input.valueAsNumber / 100));
      submit.disabled = true;
      form.setAttribute("aria-busy", "true");
      status.textContent = t("計算中…", "Calculating…");
      const current = () => turn === seq && form.isConnected && active();
      try {
        const res = await request(inputs);
        if (!current()) return;
        if (!validate(res?.data, sym, bond, spot, inputs)) throw new Error("Observation mismatch");
        results(out, res.data, t);
        status.textContent = "";
      } catch (_) {
        if (!current()) return;
        out.replaceChildren();
        status.textContent = t("無法核對報價或輸入，請檢查假設或重新開啟 CB。", "Quote or input could not be verified. Check the terms or reopen CB.");
      } finally {
        if (turn === seq && form.isConnected) {
          submit.disabled = false;
          form.setAttribute("aria-busy", "false");
        }
      }
    });
    choose();
  }
  window.QuantosCB = { draw, compareDates };
})();
