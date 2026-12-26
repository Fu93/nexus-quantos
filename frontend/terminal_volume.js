// The daily desk uses reported share counts. The heatmap alone allocates these
// shares to price intervals. Neither panel subscribes to the order book.
(() => {
  "use strict";
  const node = (tag, cls, text = "") => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    el.textContent = text;
    return el;
  };
  const number = (v, min, max = min) => v.toLocaleString("en-US", {
    minimumFractionDigits: min, maximumFractionDigits: max
  });
  const price = n => number(n, 2);
  const lots = n => number(n / 1000, 0, 3);
  const day = d => typeof d === "string" && /^\d{4}-\d\d-\d\d$/.test(d) &&
    Number.isFinite(Date.parse(d)) && new Date(d).toISOString().slice(0, 10) === d;
  const positive = n => Number.isFinite(n) && n > 0;
  const observers = new WeakMap();

  function clear(root) {
    if (!root) return;
    observers.get(root)?.disconnect();
    observers.delete(root);
    root.replaceChildren();
    delete root.dataset.symbol;
  }

  function heading(root, symbol, title, filename, csv, t) {
    clear(root);
    root.dataset.symbol = symbol;
    const titlebar = node("div", "vp-heading");
    titlebar.append(node("strong", "", title));
    const download = node("button", "btn-tab vp-download", "↓ CSV");
    download.type = "button";
    download.setAttribute("aria-label", t("下載 CSV", "Download CSV") + " · " + symbol);
    download.onclick = () => {
      // Header names are constants. Export cells are numbers or checked ISO dates.
      const raw = csv().map(row => row.join(",")).join("\r\n") + "\r\n";
      const url = URL.createObjectURL(new Blob([raw], {type: "text/csv;charset=utf-8"}));
      const link = node("a");
      link.download = symbol + "_" + filename + ".csv";
      link.href = url;
      root.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 15000);
    };
    titlebar.append(download);
    root.append(titlebar);
  }

  function daily(root, data, symbol, t) {
    const bars = data?.footprint_bars;
    if (data?.code !== symbol || data.volume_unit !== "shares" || !Array.isArray(bars) || !bars.length ||
        data.bars_count !== bars.length || data.data_date !== bars.at(-1)?.time ||
        !bars.every((b, i) => day(b.time) && (!i || b.time > bars[i-1].time) &&
          [b.low, b.high, b.close, b.open, b.total_volume].every(positive) && Number.isSafeInteger(b.total_volume) &&
          b.low <= Math.min(b.open, b.close) && Math.max(b.open, b.close) <= b.high)) {
      throw new Error("INVALID_DAILY_VOLUME");
    }
    const csv = () => [
      ["date", "open", "high", "low", "close", "volume_shares", "close_position_pct"],
      ...bars.map(b => [b.time, b.open, b.high, b.low, b.close, b.total_volume,
        b.high > b.low ? 100 * (b.close - b.low) / (b.high - b.low) : ""])
    ];
    const last = bars.at(-1).time;
    heading(root, symbol, t("每日成交", "Daily volume") + " · " + bars[0].time + " – " + last,
      "daily_" + last, csv, t);
    const range = node("div", "vp-readout");
    range.setAttribute("role", "status");
    const labels = node("div", "vp-day vp-labels");
    for (const name of [t("日期", "Date"), t("低 · 收 · 高", "Low · Close · High"), t("收盤", "Close"), t("成交量 (張)", "Lots")]) {
      labels.append(node("span", "", name));
    }
    const list = node("div", "vp-list");
    const foot = node("p", "vp-note", t(
      "各日採相同價格刻度。圓點為收盤價，日線無法區分主動買賣。",
      "Shared price scale. Dots mark closes. Daily bars cannot identify trade direction."
    ));
    root.append(range, labels, list, foot);
    const low = Math.min(...bars.map(b => b.low));
    const high = Math.max(...bars.map(b => b.high));
    const scale = value => high === low ? 50 : (value - low) / (high - low) * 100;
    const max = Math.max(...bars.map(b => b.total_volume));
    const entries = [...bars].reverse();
    function select(index) {
      const bar = entries[index];
      for (let i = 0; i < list.children.length; i++) {
        const button = list.children[i];
        button.setAttribute("aria-pressed", String(i === index));
        button.tabIndex = i === index ? 0 : -1;
      }
      range.dataset.date = bar.time;
      range.replaceChildren(
        node("strong", "", bar.time),
        node("span", "", t("開 ", "O ") + price(bar.open) + t("  高 ", "  H ") + price(bar.high) +
             t("  低 ", "  L ") + price(bar.low) + t("  收 ", "  C ") + price(bar.close)),
        node("span", "", number(bar.total_volume, 0) + t(" 股", " shares")),
        node("span", "", bar.high > bar.low ?
          t("收盤位置 ", "Close in range ") + number(100 * (bar.close - bar.low)/(bar.high - bar.low), 1) + "%" :
          t("全天同價", "Flat session"))
      );
    }
    entries.forEach((bar, i) => {
      const btn = node("button", "vp-day");
      btn.type = "button";
      btn.dataset.date = bar.time;
      const axis = node("span", "vp-axis");
      axis.setAttribute("aria-hidden", "true");
      const extent = node("i", "vp-extent");
      const dot = node("i", "vp-close");
      extent.style.left = scale(bar.low) + "%";
      extent.style.width = (scale(bar.high) - scale(bar.low)) + "%";
      dot.style.left = scale(bar.close) + "%";
      axis.append(extent, dot);
      const qty = node("span", "vp-qty", lots(bar.total_volume));
      qty.style.setProperty("--size", 100 * bar.total_volume / max + "%");
      btn.append(node("span", "", bar.time.slice(5)), axis, node("strong", "", price(bar.close)), qty);
      btn.onclick = () => select(i);
      btn.onkeydown = e => {
        const target = {ArrowUp: i-1, ArrowDown: i+1, Home: 0, End: entries.length-1}[e.key];
        if (!Number.isInteger(target)) return;
        e.preventDefault();
        const next = Math.min(entries.length - 1, Math.max(0, target));
        select(next);
        list.children[next].focus();
      };
      list.append(btn);
    });
    select(0);
  }

  function heatmap(root, data, symbol, t) {
    const days = data?.timestamps, edges = data?.price_edges, matrix = data?.estimated_shares;
    const volume = data?.daily_volume_shares, closes = data?.price_path;
    if (data?.symbol !== symbol || data.volume_unit !== "shares" || data.basis !== "uniform_daily_range" ||
        ![days, edges, matrix, volume, closes].every(arr => Array.isArray(arr) && arr.length) ||
        days.length !== closes.length || days.length !== volume.length || data.data_date !== days.at(-1) ||
        !days.every((d, i) => day(d) && (!i || d > days[i-1]) && positive(closes[i]) &&
          closes[i] >= edges[0] && closes[i] <= edges.at(-1) &&
          positive(volume[i]) && Number.isSafeInteger(volume[i])) ||
        edges.length !== matrix.length+1 || !edges.every((e,i) => positive(e) && (!i || e > edges[i-1] || (edges.length === 2 && e === edges[0]))) ||
        !matrix.every(row => Array.isArray(row) && row.length === days.length &&
          row.every(x => Number.isFinite(x) && x >= 0)) ||
        !days.every((_,i) => Math.abs(matrix.reduce((sum,row) => sum+row[i],0)-volume[i]) <= volume[i]*1e-9)) {
      throw new Error("INVALID_VOLUME_GRID");
    }
    const count = days.length, bins = matrix.length;
    const csv = () => [
      ["date", "low_twd", "high_twd", "estimated_shares", "daily_shares", "daily_close", "method"],
      ...days.flatMap((d, i) => matrix.map((row, j) =>
        [d, edges[j], edges[j+1], row[i], volume[i], closes[i], "uniform_daily_range"]))
    ];
    heading(root, symbol, t("分價量估計", "Est. volume") + " · " + days[0] + " – " + days.at(-1),
      "distribution_" + days.at(-1), csv, t);
    const details = node("div", "vp-readout");
    details.setAttribute("role", "status");
    const plot = node("div", "vp-plot");
    const canvas = node("canvas");
    canvas.id = "heatmapCanvas";
    canvas.tabIndex = 0;
    canvas.setAttribute("aria-label", t("左右鍵選日期，上下鍵選價位", "Use left and right for dates, up and down for prices"));
    canvas.setAttribute("aria-describedby", "heatmapHint");
    plot.append(canvas);
    const note = node("p", "vp-note", t(
      "日線估算。成交量均分於當日高低價間，白線為收盤價。點選格子或按方向鍵查看。",
      "Volume is spread uniformly across each daily range. White line = close. Tap a cell or use arrows."
    ));
    note.id = "heatmapHint";
    const key = node("div", "vp-key");
    const peak = Math.max(...matrix.map(row => Math.max(...row)));
    key.append(node("span", "", "0"), node("i"), node("span", "", lots(peak) + t(" 張", " lots")));
    root.append(details, plot, key, note);

    let col = count - 1;
    let row = Math.max(0, Math.min(bins - 1, edges.filter(p => closes[col] >= p).length - 1));
    let geometry;
    function read() {
      details.dataset.date = days[col];
      details.dataset.row = String(row);
      const span = edges[row] === edges[row+1] ? price(edges[row]) :
        number(edges[row], 2, 4) + "–" + number(edges[row+1], 2, 4);
      details.replaceChildren(
        node("strong", "", days[col]),
        node("span", "", t("收 ", "Close ") + price(closes[col])),
        node("span", "", t("全日 ", "Day ") + lots(volume[col]) + t(" 張", " lots")),
        node("span", "vp-cell-value", span + " · " + t("估計 ", "est. ") +
          lots(matrix[row][col]) + t(" 張", " lots") +
          " (" + number(100 * matrix[row][col] / volume[col], 1) + "%)")
      );
    }

    // Linear intensity scale with a separate selection outline and close line.
    const stops = [[8,18,33], [19,83,124], [27,166,177], [160,220,178], [255,201,80]];
    function color(x) {
      const z = peak ? x / peak * 4 : 0;
      const a = Math.min(3, Math.floor(z));
      return "rgb(" + stops[a].map((v,i) => Math.round(v+(stops[a+1][i]-v)*(z-a))).join(",") + ")";
    }

    function draw() {
      const w = Math.floor(plot.clientWidth), h = Math.floor(plot.clientHeight);
      if (w < 110 || h < 68) return;
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      const ctx = canvas.getContext("2d");
      ctx.scale(dpr, dpr);
      const top = 9, width = w - (w < 450 ? 59 : 70), height = h - top - 22;
      const dx = width / count, dy = height / bins;
      geometry = {dx, dy, top, width, height};
      const midX = i => (i + 0.5) * dx;
      const startY = j => top + (bins - j - 1) * dy;
      const pY = p => bins === 1 ? top + height/2 :
        top + height * (edges.at(-1) - p) / (edges.at(-1) - edges[0]);
      ctx.font = "11px Consolas, monospace";
      for (let j = 0; j < bins; j++) {
        for (let i = 0; i < count; i++) {
          ctx.fillStyle = color(matrix[j][i]);
          ctx.fillRect(i*dx, startY(j), dx+0.5, dy+0.5);
        }
      }
      ctx.textAlign = "right";
      ctx.fillStyle = "#b3c6df";
      ctx.textBaseline = "middle";
      const yStep = Math.max(1, Math.ceil(28 / dy));
      for (let j = 0; j <= bins; j += yStep) {
        if (bins === 1 && j > 0) break;
        const y = pY(edges[j]);
        ctx.fillText(price(edges[j]), w - 2, y, w-width-6);
      }
      const labels = Math.max(1, Math.min(count, Math.floor(width / 63)));
      ctx.textBaseline = "bottom";
      for (let i = 0; i < labels; i++) {
        const index = labels === 1 ? col : Math.round(i * (count - 1) / (labels - 1));
        ctx.textAlign = i === 0 ? "left" : i === labels - 1 ? "right" : "center";
        ctx.fillText(days[index].slice(5), i === 0 ? 0 : i === labels-1 ? width : midX(index), h-1);
      }
      ctx.beginPath();
      closes.forEach((p, i) => ctx.lineTo(midX(i), pY(p)));
      ctx.lineJoin = "round";
      ctx.lineWidth = 3.5;
      ctx.strokeStyle = "rgba(2, 8, 14, .75)";
      ctx.stroke();
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = "#fbfbff";
      ctx.stroke();
      ctx.fillStyle = "#fff";
      ctx.beginPath();
      ctx.arc(midX(col), pY(closes[col]), 3, 0, 2 * Math.PI);
      ctx.fill();
      ctx.lineWidth = 1;
      ctx.strokeStyle = "#172332";
      ctx.stroke();
      ctx.strokeStyle = "rgba(255,255,255,.5)";
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(midX(col), top); ctx.lineTo(midX(col), top + height);
      ctx.moveTo(0, startY(row)+dy/2); ctx.lineTo(width, startY(row)+dy/2);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.strokeStyle = "#080e16";
      ctx.lineWidth = 3;
      ctx.strokeRect(col*dx, startY(row), dx, dy);
      ctx.strokeStyle = "#ffce65";
      ctx.lineWidth = 1.5;
      ctx.strokeRect(col*dx, startY(row), dx, dy);
    }
    function select(i, j) {
      col = Math.min(count - 1, Math.max(0, i));
      row = Math.min(bins - 1, Math.max(0, j));
      read();
      draw();
    }
    canvas.onkeydown = event => {
      const target = {
        ArrowLeft: [col-1, row], ArrowRight: [col+1, row], Home: [0, row], End: [count-1, row],
        ArrowDown: [col, row-1], ArrowUp: [col, row+1]
      }[event.key];
      if (!Array.isArray(target)) return;
      event.preventDefault();
      select(...target);
    };
    canvas.onclick = e => {
      if (!geometry) return;
      const {top, width, height, dx, dy} = geometry;
      const rect = canvas.getBoundingClientRect();
      const x = e.clientX - rect.left, y = e.clientY - rect.top - top;
      if (x >= 0 && y >= 0 && x <= width && y <= height) {
        select(Math.floor(x / dx), bins - 1 - Math.floor(y / dy));
      }
    };
    const observer = new ResizeObserver(draw);
    observer.observe(plot);
    observers.set(root, observer);
    read();
    draw();
  }

  window.QuantosVolume = Object.freeze({clear, daily, heatmap});
})();
