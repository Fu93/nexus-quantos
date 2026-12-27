/* Paper order history and delivery retries. No network access or order creation here. */
(() => {
  "use strict";
  const get = id => document.getElementById(id);
  const node = (tag, value, cls) => {
    const n = document.createElement(tag);
    if (value != null) n.textContent = value;
    if (cls) n.className = cls;
    return n;
  };
  const integer = n => Number.isSafeInteger(n) ? n.toLocaleString("en-US") : "—";
  const money = n => Number.isFinite(n) ? n.toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2}) : "—";
  const amount = n => Number.isFinite(n) ? "NT$ " + money(n) : "—";
  const csvFields = [
    "created_at", "order_id", "code", "action", "order_type", "algo_type", "status", "quantity",
    "filled_quantity", "quote_date", "reference_price", "observed_close", "limit_price", "filled_price",
    "commission_twd", "tax_twd", "cash_before_twd", "cash_change_twd", "cash_after_twd", "execution_basis", "error_reason"
  ];
  function csvCell(value) {
    if (value == null) return "";
    if (typeof value === "number") return Number.isFinite(value) ? String(value) : "";
    let text = String(value);
    if (/^[\s\u0000-\u001f]*[=+@\-]/.test(text)) text = "'" + text;
    return '"' + text.replaceAll('"', '""') + '"';
  }
  function toCsv(orders) {
    return [csvFields.join(","), ...orders.map(order => csvFields.map(key => {
      if (key === "filled_price") return order.filled_quantity > 0 ? csvCell(order.price) : "";
      return csvCell(order[key]);
    }).join(",")), ""].join("\r\n");
  }

  // Keep one retry key per identical, unresolved draft in this tab. Changing
  // the paper session or the order fields can never reuse the old key.
  const pending = new Map();
  function identify(draft) {
    if (!draft.paper_session) throw new Error("PAPER_SESSION_MISSING");
    const key = "quantos.pending." + JSON.stringify(draft);
    let id = pending.get(key);
    try { id ||= sessionStorage.getItem(key); } catch { /* tab storage is optional */ }
    if (!/^[a-f0-9]{32}$/.test(id || "")) {
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      id = Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
    }
    pending.set(key, id);
    try { sessionStorage.setItem(key, id); } catch { /* memory remains available */ }
    const clear = () => {
      pending.delete(key);
      try { sessionStorage.removeItem(key); } catch { /* tab storage is optional */ }
    };
    return {body: {...draft, request_id: id}, clear};
  }

  function reconciles(record) {
    const {cash_before_twd: before, cash_change_twd: change, cash_after_twd: after} = record;
    if (![before, change, after].every(Number.isFinite) || Math.abs(before + change - after) >= .005) return false;
    const {price, quantity, filled_quantity: shares, commission_twd: fee, tax_twd: tax} = record;
    if (record.status !== "FILLED") {
      return change === 0 && (shares ?? 0) === 0 && (fee ?? 0) === 0 && (tax ?? 0) === 0;
    }
    if (shares !== quantity || !(price > 0) || price !== record.observed_close
        || ![price, fee, tax].every(x => Number.isFinite(x) && x >= 0)) return false;
    // Cash-market orders debit a purchase and credit a sale, including fees.
    // Short collateral is accounted for separately by the paper engine.
    if (record.action === "BUY" || record.action === "SELL") {
      const gross = (record.action === "BUY" ? -1 : 1) * price * shares;
      return Math.abs(gross - fee - tax - change) < .005 && (record.action !== "BUY" || tax === 0);
    }
    return true;
  }

  // The ticket and the paper matcher settle each fee to cents, half up.
  // A Taiwan cash-equity lot has an integral gross amount in TWD.
  function charge(gross, rate, minimum = 0) {
    if (![gross, rate, minimum].every(n => Number.isFinite(n) && n >= 0)) return null;
    const raw = Math.max(minimum, gross * rate) * 100;
    const cents = Math.round(raw + 2 * Number.EPSILON * raw);
    return Number.isSafeInteger(cents) ? cents / 100 : null;
  }

  function reconcileCash(orders, account) {
    if (account?.simulation !== true || !account.paper_session || !Array.isArray(orders)
        || orders.length !== account.session_order_count) return null;
    const cents = value => {
      const c = Math.round(value * 100);
      return Number.isFinite(value) && Number.isSafeInteger(c) && c / 100 === value ? c : NaN;
    };
    let balance = cents(account.session_opening_cash_twd);
    let buys = 0, sales = 0, fees = 0, tax = 0, fills = 0;
    const seen = new Set();
    // The server returns newest first. A timestamp may cover multiple orders.
    for (let i = orders.length - 1; i >= 0; i--) {
      const row = orders[i];
      if (!row?.order_id || seen.has(row.order_id) || row.paper_session !== account.paper_session ||
          balance !== cents(row.cash_before_twd) || !reconciles(row)) return null;
      seen.add(row.order_id);
      if (row.status === "FILLED") {
        if (row.execution_basis !== "settled_close" || !Number.isSafeInteger(row.quantity) || row.quantity <= 0) return null;
        const gross = Math.round(row.filled_quantity * row.price * 100);
        if (row.action === "BUY") buys += gross;
        else if (row.action === "SELL") sales += gross;
        else return null;
        fees += cents(row.commission_twd);
        tax += cents(row.tax_twd);
        fills++;
      } else if (row.status !== "REJECTED") return null;
      balance += cents(row.cash_change_twd);
      if (balance !== cents(row.cash_after_twd)) return null;
    }
    const change = sales - buys - fees - tax;
    if (![buys, sales, fees, tax, change, balance].every(Number.isSafeInteger) ||
        balance !== cents(account.cash_balance_twd) || change + cents(account.session_opening_cash_twd) !== balance) return null;
    return {buys: buys / 100, sales: sales / 100, fees: fees / 100, tax: tax / 100, fills,
      opening: account.session_opening_cash_twd, closing: account.cash_balance_twd, change: change / 100};
  }

  function checkReceipt(reply, submitted) {
    if (!reply || reply.simulated !== true || typeof reply.order_id !== "string" || !reply.order_id) return false;
    const direct = submitted.algo_type === "DIRECT";
    return reply.request_id === submitted.request_id && reply.paper_session === submitted.paper_session
      && reply.symbol === submitted.code && reply.action === submitted.action
      && reply.quantity === submitted.lots * 1000 && reply.quote_date === submitted.quote_date
      && reply.observed_close === submitted.observed_close && reply.reference_price === submitted.prev_close
      && reply.limit_price === (submitted.order_type === "MKT" ? null : submitted.price)
      && reply.time_in_force === submitted.time_in_force
      && reply.execution_basis === (direct ? "settled_close" : "staged_limit")
      && (reply.status === "REJECTED" || (
        reply.status === (direct ? "FILLED" : "SUBMITTED") && reply.order_type === submitted.order_type
        && reply.algo_type === submitted.algo_type))
      && reconciles(reply);
  }

  function paintStatement(t, account, totals, estimate) {
    const panel = get("paperStatement");
    panel.replaceChildren();
    panel.hidden = true;
    if (!account?.frozen_demo || account.simulation !== true) return;
    if (!totals) {
      panel.dataset.state = "stale";
      panel.textContent = t("帳戶與紀錄尚未核對。請更新下方委託紀錄。", "Cash is unverified. Refresh paper orders below.");
      panel.hidden = false;
      return;
    }
    const preview = !totals.fills;
    if (preview && !estimate) return;
    panel.hidden = false;
    panel.dataset.state = preview ? "preview" : "matched";
    const {fees, tax} = preview ? estimate : totals;
    const cost = fees + tax;
    const line = (label, val, cls) => {
      const row = node("div", null, cls || "");
      row.append(node("span", label), node("b", val));
      panel.append(row);
    };
    if (preview) {
      line(t("同價來回成本試算", "Round-trip estimate"), amount(cost), "statement-main");
      panel.append(node("p", t(
        "假設按同一收盤價買入再賣出，各收一次手續費，賣出另計交易稅。",
        "Buying and selling at the same close incurs two commissions and a sale tax."
      )));
    } else {
      line(t("本次現金增減", "Cash movement"), amount(totals.change), "statement-main");
      line(t("期初現金", "Opening cash"), money(totals.opening));
      line(t("買進總額", "Purchases"), money(-totals.buys || 0));
      line(t("賣出總額", "Sales"), money(totals.sales));
    }
    if (cost > 0) {
      const bar = node("div", null, "cost-bar");
      bar.setAttribute("aria-hidden", "true");
      const commissions = node("i");
      commissions.style.width = (fees / cost * 100) + "%";
      bar.append(commissions);
      panel.append(bar);
    }
    line(t("手續費", "Commissions"), money(preview ? fees : -fees || 0), "statement-fee");
    line(t("交易稅", "Sale tax"), money(preview ? tax : -tax || 0), "statement-tax");
    if (!preview) {
      line(t("已核對餘額", "Reconciled cash"), amount(totals.closing), "statement-match");
    }
  }

  function mount(t, cancel, select, refresh, describe) {
    const tbody = get("emsBlotterTableBody");
    const table = tbody.closest("table");
    const pageSize = 10;
    const heading = get("historyTitle");
    const summary = get("orderSummary");
    const button = (label, handler, cls = "btn-tab") => {
      const b = node("button", label, cls);
      b.type = "button";
      b.onclick = handler;
      return b;
    };
    const download = get("orderCsv");
    const more = get("olderOrders");
    const less = get("newerOrders");
    const dialog = get("receipt");
    const title = get("receiptTitle");
    let orders = [], page = 0;
    let account, totals, estimate;
    function accountChanged(data) {
      account = data;
      totals = summary.dataset.state === "ok" ? reconcileCash(orders, account) : null;
      download.disabled = !orders.length || (account?.frozen_demo === true && !totals);
      paintStatement(t, account, totals, estimate);
    }
    function setEstimate(cost) {
      estimate = cost;
      if (totals && !totals.fills) paintStatement(t, account, totals, estimate);
    }

    heading.textContent = t("模擬委託紀錄", "Paper orders");
    table.setAttribute("aria-labelledby", "historyTitle");
    get("orderReload").textContent = t("更新", "Refresh");
    get("orderReload").onclick = refresh;
    more.textContent = t("較早", "Older");
    less.textContent = t("較新", "Newer");
    const close = get("receiptClose");
    close.textContent = t("關閉", "Close");
    close.onclick = () => dialog.close();
    dialog.onclose = () => get("receiptBody").replaceChildren();
    const headers = [
      t("台北時間", "Taipei"), t("單號", "Order ID"), t("代號", "Symbol"), t("買賣", "Side"),
      t("單型", "Type"), t("成交價", "Fill"), t("委託股數", "Shares"), t("狀態", "Status"), t("操作", "Action"),
    ];
    const line = table.tHead.rows[0];
    line.replaceChildren(...headers.map(h => node("th", h)));
    let activeSession = null;
    function show(order) {
      title.textContent = t("模擬委託明細", "Paper order receipt");
      const body = get("receiptBody");
      const status = node("div", order.status, "receipt-state");
      status.dataset.status = order.status;
      const sec = node("p", [order.code, order.action, integer(order.quantity) + t(" 股", " shares")].join(" · "), "receipt-heading");
      const details = node("dl");
      const add = (label, value, important = false) => {
        details.append(node("dt", label), node("dd", value ?? "—", important ? "receipt-money" : ""));
      };
      const style = order.algo_type && order.algo_type !== "DIRECT" ? order.algo_type : order.order_type;
      add(t("單號", "Order ID"), order.order_id);
      add(t("提交時間（台北）", "Submitted in Taipei"), order.created_at);
      add(t("行情日期", "Quote date"), order.quote_date);
      add(t("前次收盤", "Prior close"), money(order.reference_price));
      add(t("核對收盤", "Verified close"), money(order.observed_close));
      add(t("委託種類", "Order type"), style);
      add(t("委託限價", "Limit price"), money(order.limit_price));
      add(t("已成交股數", "Filled shares"), integer(order.filled_quantity));
      add(t("成交價", "Fill price"), order.filled_quantity > 0 ? money(order.price) : "—");
      add(t("手續費", "Fee"), amount(order.commission_twd));
      add(t("交易稅", "Tax"), amount(order.tax_twd));
      add(t("提交前現金", "Cash before"), amount(order.cash_before_twd));
      add(t("現金變動", "Cash change"), amount(order.cash_change_twd), true);
      add(t("提交後現金", "Cash after"), amount(order.cash_after_twd), true);
      body.replaceChildren(status, sec, details);
      if (order.status === "REJECTED") body.append(node("p", describe(order.error_reason || "REJECTED", {price: order.observed_close})));
      if (order.execution_basis === "staged_limit") {
        body.append(node("p", t("限價僅供預留資源。這筆紀錄沒有盤中撮合。", "Staged at the limit for reservation. No intraday fills.")));
      }
      dialog.showModal();
    }
    function exportAll() {
      if (!orders.length) return;
      const a = node("a");
      const file = new Blob(["\ufeff", toCsv(orders)], {type: "text/csv;charset=utf-8"});
      a.href = URL.createObjectURL(file);
      a.download = "QuantOS-paper-orders-" + (orders[0].created_at || "").slice(0, 10) + ".csv";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    }
    function paint() {
      const start = page * pageSize;
      const end = Math.min(start + pageSize, orders.length);
      const total = orders.length;
      get("emsBlotterCount").textContent = t("總委託 ", "Orders ") + total;
      get("orderPage").textContent = total ? `${start + 1}–${end} / ${total}` : "";
      more.disabled = end >= total;
      less.disabled = page === 0;
      get("orderPager").hidden = total <= pageSize;
      download.disabled = !total || (account?.frozen_demo === true && !totals);
      download.textContent = t("匯出全部 CSV", "Export all CSV");
      tbody.replaceChildren();
      if (!total) {
        const row = tbody.insertRow();
        const message = row.insertCell();
        message.colSpan = headers.length;
        message.textContent = t("尚無委託紀錄", "No orders yet");
        return;
      }
      const labels = { BUY: t("買進", "Buy"), SELL: t("賣出", "Sell"),
        SHORT_SELL: t("放空", "Short"), BUY_TO_COVER: t("回補", "Cover") };
      for (const order of orders.slice(start, end)) {
        const row = tbody.insertRow();
        row.dataset.orderId = order.order_id;
        const cell = (value, cls = "") => {
          const n = row.insertCell();
          n.className = cls;
          n.dataset.label = headers[n.cellIndex];
          if (value instanceof Node) n.append(value);
          else n.textContent = value ?? "—";
          return n;
        };
        const open = button(order.order_id, () => show(order), "receipt-open");
        open.setAttribute("aria-label", t("檢視委託 ", "View receipt ") + order.order_id);
        cell(order.time);
        cell(open);
        cell(button(order.code, () => select(order.code), "receipt-open"));
        cell(labels[order.action] ?? order.action, order.action === "BUY" ? "receipt-buy" : "receipt-sell");
        cell(order.algo_type && order.algo_type !== "DIRECT" ? order.algo_type : order.order_type);
        cell(order.filled_quantity > 0 ? money(order.price) : "—", "receipt-num");
        cell(integer(order.quantity), "receipt-num");
        cell(order.status, "receipt-state").dataset.status = order.status;
        const cancelable = ["SUBMITTED", "PARTIAL_FILLED", "PARTIALLY_FILLED"].includes(order.status);
        cell(cancelable ? button(t("撤單", "Cancel"), () => cancel(order.order_id))
          : button(t("明細", "Receipt"), () => show(order)));
      }
    }
    function accept(response, session) {
      if (response?.status !== "SUCCESS" || !Array.isArray(response.orders) || response.count !== response.orders.length ||
          response.orders.some(o => !o?.order_id || !o.code || !o.status || !Number.isSafeInteger(o.quantity) || o.quantity <= 0
            || (o.paper_session && !reconciles(o))) ||
          new Set(response.orders.map(o => o.order_id)).size !== response.orders.length) throw new Error("INVALID_HISTORY");
      const sessions = new Set(response.orders.map(o => o.paper_session).filter(Boolean));
      if (sessions.size > 1 || (session && sessions.size && !sessions.has(session))) throw new Error("STALE_HISTORY");
      activeSession = sessions.values().next().value ?? null;
      if (dialog.open) dialog.close();
      orders = response.orders;
      page = 0;
      const fills = orders.filter(o => o.filled_quantity > 0);
      const complete = fills.every(o => [o.commission_twd, o.tax_twd].every(v => Number.isFinite(v) && v >= 0));
      const cost = complete ? fills.reduce((sum, o) => sum + Math.round(100 * o.commission_twd) + Math.round(100 * o.tax_twd), 0) / 100 : null;
      summary.textContent = orders.length ? [
        t("有成交 ", "With fills ") + fills.length, t("累計費稅 ", "Fees and tax ") + amount(cost),
        t("伺服器重啟前請匯出紀錄。", "Export before restarting the server."),
      ].join("  ·  ") : t("模擬紀錄只保留到本次服務結束。", "Receipts last until the server stops.");
      summary.dataset.state = "ok";
      accountChanged(account);
      paint();
    }
    function unavailable() {
      orders = [];
      activeSession = null;
      if (dialog.open) dialog.close();
      paint();
      get("emsBlotterCount").textContent = "—";
      tbody.replaceChildren();
      summary.textContent = t("紀錄無法載入。重送前請先更新確認。", "History unavailable. Refresh and check before resubmitting.");
      summary.dataset.state = "error";
      accountChanged(account);
    }
    download.onclick = exportAll;
    less.onclick = () => {if (page > 0) {page--; paint();}};
    more.onclick = () => {if ((page + 1) * pageSize < orders.length) {page++; paint();}};
    return {accept, unavailable, accountChanged, setEstimate, belongs: session => !activeSession || session === activeSession};
  }
  window.QuantosReceipts = Object.freeze({mount, identify, checkReceipt, toCsv, charge, reconcileCash});
})();
