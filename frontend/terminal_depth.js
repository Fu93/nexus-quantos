// Book depth is sampled independently from the historical chart. No client
// replay, unstamped book, chart close or user input can provide live levels.
(() => {
  "use strict";
  const pos = n => Number.isFinite(n) && n > 0;
  const whole = n => Number.isSafeInteger(n) && n > 0;
  const number = (n, min = 0, max = min) => n.toLocaleString("en-US", {
    minimumFractionDigits: min, maximumFractionDigits: max,
  });
  const value = (n, digits) => Number.isFinite(n) ? number(n, digits) : "--";
  const side = (rows, sign) => Array.isArray(rows) && rows.length <= 5 &&
    rows.every((r, i) => pos(r?.price) && whole(r.lots) && r.level === i+1 &&
      (!i || sign * (r.price - rows[i-1].price) > 0));

  function usable(d, code) {
    return d?.code === code && d.is_live === true && d.is_simulated === false &&
      d.source === "TWSE_MIS_LIVE" && d.data_quality === "LIVE" && pos(d.current_price) &&
      whole(d.timestamp_ms) && /^\d{4}-\d\d-\d\d$/.test(d.data_date) &&
      /^\d\d:\d\d:\d\d$/.test(d.quote_time) &&
      Math.floor(d.timestamp_ms / 1000) === Date.parse(d.data_date + "T" + d.quote_time + "+08:00") / 1000 &&
      side(d.bids, -1) && side(d.asks, 1) &&
      (!d.bids.length || !d.asks.length || d.bids[0].price < d.asks[0].price);
  }

  function render(data, symbol, t, fill) {
    const el = id => document.getElementById(id);
    const set = (id, text) => { el(id).textContent = text; };
    const root = el("panelL2View");
    const quote = usable(data, symbol);
    const paired = quote && data.bids.length && data.asks.length;
    const depth = quote && (data.bids.length || data.asks.length);
    const eod = data?.source === "EOD_SNAPSHOT" && data.code === symbol && data.is_live === false &&
      data.is_simulated === false && pos(data.current_price) && /^\d{4}-\d\d-\d\d$/.test(data.data_date);
    root.toggleAttribute("data-live", quote);
    root.dataset.symbol = symbol;
    const sampled = t("五檔抽樣", "Sampled depth");
    const unavailable = t("暫無可用五檔資料。", "Order book unavailable.");
    el("l2StreamStatusBadge").className = "";
    set("l2StreamStatusBadge", quote ? sampled + " · " + data.data_date + " " + data.quote_time + " TPE"
      : data?.frozen ? t("歷史快照未收錄五檔與逐筆成交。", "Depth and time & sales are not included in this snapshot.")
      : unavailable);
    const lots = t(" 張", " lots");
    const volume = quote || eod ? data.total_volume_lots : null;
    set("l2Reference", symbol + (quote || eod ?
      " · " + (quote ? t("成交 ", "Last ") : data.data_date + t(" 收盤 ", " close ")) +
      number(data.current_price, 2) + (eod && pos(volume) ? " · " + number(volume, 0, 3) + lots : "") : ""));
    el("l2Empty").hidden = !!depth;
    set("l2EmptyTitle", t("改看這檔股票的歷史成交", "Explore the reported daily bars"));
    set("l2EmptyDetail", t("日線可核對成交量與價位，無法還原委託簿、買賣方向或累積量差。",
      "Daily bars show traded volume and prices. They cannot recover the order book, aggressor side or CVD."));
    set("l2Daily", t("日線價量", "Daily volume"));
    set("l2Distribution", t("分價熱圖", "Volume heatmap"));
    el("l2Metrics").hidden = !depth;
    set("l2SpreadTitle", t("買賣價差", "Spread"));
    set("l2MicroTitle", t("微觀價格", "Microprice"));
    set("l2SpreadBadge", paired && whole(data.spread_ticks) ?
      number(data.spread_ticks) + t(" 檔", data.spread_ticks === 1 ? " tick" : " ticks") : "--");
    set("l2MicropriceBadge", paired && pos(data.microprice) ? value(data.microprice, 3) : "--");
    const ofi = paired && data.ofi_basis === "sampled_best_quotes" && whole(data.ofi_intervals) &&
      Number.isFinite(data.ofi) ? (data.ofi > 0 ? "+" : "") + number(data.ofi) + lots : "--";
    set("l2OfiBadge", ofi);
    set("l2CvdBadge", "--");
    el("domLadderContainer").hidden = !depth;
    set("l2PressureBadge", "");
    el("l2BidRatio").parentElement.hidden = !paired;
    set("l2BidsTitle", t("委買量（張）· 價格", "Bid lots · Price"));
    set("l2AsksTitle", t("價格 · 委賣量（張）", "Price · Ask lots"));
    set("domSpreadMidText", depth ? t("點選價位只會填入模擬委託單。", "Select a price to fill the paper ticket.") : "");
    const bids = depth ? data.bids : [], asks = depth ? data.asks : [];
    const maximum = Math.max(1, ...bids.concat(asks).map(x => x.lots));
    if (paired) {
      const total = rows => rows.reduce((sum, r) => sum + r.lots, 0);
      const b = total(bids), a = total(asks);
      const bp = b / (a+b) * 100;
      el("l2BidRatio").style.width = bp + "%";
      set("l2PressureBadge", t("委買 ", "Bids ") + number(bp, 1) + "%  ·  " +
        t("委賣 ", "Asks ") + number(100-bp, 1) + "%");
    }
    function levels(rows, id, isBid) {
      const box = el(id);
      if (!rows.length) {
        box.textContent = depth ? "—" : "";
        return;
      }
      const word = isBid ? t("委買", "Bid") : t("委賣", "Ask");
      // Keep keyboard focus on unchanged levels across polling intervals.
      if (box.firstChild?.nodeType === Node.TEXT_NODE) box.replaceChildren();
      while (box.children.length > rows.length) box.lastChild.remove();
      rows.forEach((row, i) => {
        let btn = box.children[i];
        if (!btn) {
          btn = document.createElement("button");
          btn.type = "button";
          btn.className = "dom-row";
          btn.append(document.createElement("span"), document.createElement("b"));
          box.append(btn);
        }
        const color = isBid ? "#83193266" : "#12775566";
        btn.style.backgroundImage = "linear-gradient(to " + (isBid ? "left" : "right") + ", " +
          color + " " + row.lots/maximum*100 + "%, transparent 0)";
        btn.firstChild.textContent = number(row.lots);
        btn.lastChild.textContent = number(row.price, 2);
        btn.setAttribute("aria-label", word + " " + row.level + " · " + number(row.price, 2) +
          " · " + number(row.lots) + lots);
        btn.onclick = () => fill(row.price, isBid ? "BUY" : "SELL");
      });
    }
    levels(bids, "l2BidsList", true);
    levels(asks, "l2AsksList", false);
    el("l2Sampled").hidden = !quote;
    set("l2PrintsTitle", t("成交抽樣", "Sampled trades"));
    set("l2TotalVolumeBadge", pos(volume) ? t("總量 ", "Day ") + number(volume) + lots : "");
    set("l2TimeTitle", t("時間", "Time"));
    set("l2PriceTitle", t("成交價", "Price"));
    set("l2QtyTitle", t("張數", "Lots"));
    set("l2ChangeTitle", t("較前次", "Move"));
    const tbody = el("l2TradesTableBody");
    tbody.replaceChildren();
    const trades = quote && Array.isArray(data.recent_trades) ? data.recent_trades : [];
    trades.slice(0, 8).forEach(r => {
      if (!pos(r?.price) || !whole(r.lots) || !/^\d\d:\d\d:\d\d$/.test(r.time)) return;
      const row = tbody.insertRow();
      const change = r.direction === "UPTICK" ? "↑" : r.direction === "DOWNTICK" ? "↓" :
        r.direction === "UNCHANGED" ? "=" : "—";
      for (const s of [r.time, number(r.price, 2), number(r.lots), change]) row.insertCell().textContent = s;
    });
    if (quote && !tbody.children.length) {
      const td = tbody.insertRow().insertCell();
      td.colSpan = 4;
      td.textContent = t("本次無可核對的成交量", "No trade size was reported");
    }
    set("l2Method", quote ? t("公開報價為抽樣資料。OFI 比較相鄰兩次最佳報價，箭頭只表示價格變化。委買賣量無法確認成交方向。",
      "OFI compares consecutive sampled best quotes. Arrows show price moves. Resting depth cannot identify trade direction.") : "");
  }
  window.QuantosDepth = Object.freeze({render, usable});
})();
