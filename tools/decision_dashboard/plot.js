/* One chart for the selected statement. Prices are always read from the
   report, and every overlay can be removed without changing the decision. */
function createReviewChart({get, el, t, num, announce}) {
  const lib = window.LightweightCharts;
  const box = get("plot");
  const color = {
    up: "#ff7874", down: "#38c4a2", ma20: "#ffc761", ma60: "#85cced", ma120: "#c7a7ff",
    market: "#ef9bd5", avwap: "#edf6ed", gaps: "#a3b5c0", pattern: "#fff1bd",
  };
  const options = {ma20: true, ma60: true, ma120: false, market: false,
    avwap: false, gaps: false, pattern: false, lower: "volume"};
  let frame = "daily", span = 60, data, bars, plot, candles, marker, anchor, point, lastHover;
  let rendered = false, keyboardCursor = false, pendingCursor = 0;
  // A redraw emits a crosshair event using old pixel coordinates. Keyboard
  // selection is a bar index, so only actual pointer input can release it.
  const pointer = () => { keyboardCursor = false; };
  box.addEventListener("pointerdown", pointer, true);
  box.addEventListener("pointermove", pointer, true);
  const pin = () => {
    if (!keyboardCursor || !plot || pendingCursor) return;
    pendingCursor = requestAnimationFrame(() => {
      pendingCursor = 0;
      if (keyboardCursor && plot) plot.setCrosshairPosition(bars[point].close, bars[point].date, candles);
    });
  };
  const size = () => ({width: Math.floor(box.clientWidth), height: Math.floor(box.clientHeight)});
  const resize = () => {
    if (!plot) return;
    const {width, height} = size();
    if (width && height) {
      plot.resize(width, height, true);
      pin();
    }
  };
  const observer = new ResizeObserver(resize);
  observer.observe(box);

  function text(value, cls) {
    const node = el("span", value);
    if (cls) node.className = cls;
    return node;
  }

  function dates() {
    return frame === "daily" ? data.chart.candlesticks : data.chart.weekly;
  }

  function mill(volume) {
    if (!Number.isFinite(volume)) return "—";
    const abs = Math.abs(volume);
    if (abs >= 1e9) return num(volume / 1e9, 2) + "B";
    if (abs >= 1e6) return num(volume / 1e6, 2) + "M";
    if (abs >= 1e3) return num(volume / 1e3, 1) + "K";
    return num(volume, 0);
  }

  const lowerName = () => ({
    volume: t("股數", "Shares"), rsi: "RSI 14", macd: "MACD", ad: "A/D",
  }[options.lower]);

  function lowerValue(bar) {
    if (frame === "weekly" || options.lower === "volume") return mill(bar.volume);
    if (options.lower === "ad") return mill(bar.accumulation_distribution);
    if (options.lower === "rsi") return num(bar.rsi, 1);
    return num(bar.hist);
  }

  function read(i, keyboard = false) {
    if (i < 0 || i >= bars.length || (!keyboard && lastHover === i)) return;
    lastHover = point = i;
    const b = bars[i];
    const label = text(b.date);
    const info = [label];
    for (const [key, name] of [["open", t("開", "O")], ["high", t("高", "H")],
      ["low", t("低", "L")], ["close", t("收", "C")], ["lower", lowerName()]]) {
      const val = key === "lower" ? lowerValue(b) : num(b[key]);
      const part = text(val, key === "close" ? (b.close >= b.open ? "up" : "down") : "");
      part.prepend(el("small", name));
      info.push(part);
    }
    get("cursor").replaceChildren(...info);
    for (const key of ["ma20", "ma60", "ma120"]) {
      const button = get("key-" + key);
      if (button) button.textContent = key.toUpperCase() + " " + num(b[key]);
    }
    if (keyboard) announce(info.map(p => p.innerText).join(" · "));
  }

  function anchored() {
    let volume = 0, mean = 0;
    const values = [];
    for (const b of bars) {
      if (b.date < anchor) continue;
      volume += b.volume;
      const typical = (b.high + b.low + b.close) / 3;
      mean += (b.volume / volume) * (typical - mean);
      values.push({time: b.date, value: mean});
    }
    return values;
  }

  function line(key, values, extra = {}, pane = 0) {
    if (!values.length) return;
    const series = plot.addSeries(lib.LineSeries, {
      color: color[key], lineWidth: 2, priceLineVisible: false, lastValueVisible: false,
      crosshairMarkerVisible: false, ...extra,
    }, pane);
    series.setData(values);
  }

  function valuesFor(key) {
    return bars.filter(b => Number.isFinite(b[key])).map(b => ({time: b.date, value: b[key]}));
  }

  function chartLayers() {
    for (const key of ["ma20", "ma60", "ma120"]) {
      if (options[key] && (frame === "daily" || key === "ma20")) line(key, valuesFor(key));
    }
    if (options.market) {
      const first = bars.slice(span ? -span : 0).find(b => b.taiex > 0);
      if (first) {
        const ratio = first.close / first.taiex;
        line("market", bars.map(b => b.taiex > 0 ? {time: b.date, value: ratio * b.taiex} : {time: b.date}),
          {lineStyle: lib.LineStyle.Dashed});
      }
    }
    if (frame === "weekly") return;
    if (options.avwap) line("avwap", anchored(), {lineStyle: lib.LineStyle.Dotted});
    if (options.gaps) {
      for (const z of data.chart.fvg_zones) {
        for (const value of [z.top, z.bottom]) {
          line("gaps", [{time: z.startDate, value}, ...(z.endDate === z.startDate ? [] : [{time: z.endDate, value}])],
            {lineWidth: 1, lineStyle: lib.LineStyle.Dashed, pointMarkersVisible: z.startDate === z.endDate});
        }
      }
    }
    if (options.pattern && data.chart.pattern) {
      const pts = data.chart.pattern.points;
      line("pattern", pts, {lineWidth: 1, pointMarkersVisible: true, pointMarkersRadius: 4});
      marker = lib.createSeriesMarkers(candles, pts.map((p, i) => ({
        time: p.time, position: p.value <= bars[p.i].close ? "belowBar" : "aboveBar",
        shape: "circle", color: color.pattern, text: String.fromCharCode(65 + i), size: .5,
      })));
    }
  }

  function lowerPanel() {
    const section = options.lower;
    const tape = {lastValueVisible: false, priceLineVisible: false};
    if (section === "ad" || section === "rsi") {
      line("ma60", valuesFor(section === "ad" ? "accumulation_distribution" : "rsi"), {
        ...tape, priceFormat: section === "ad" ? {type: "volume"} : {type: "price", precision: 1, minMove: .1},
      }, 1);
    } else {
      const isVolume = section === "volume";
      const serie = plot.addSeries(lib.HistogramSeries, {...tape, priceFormat: {type: isVolume ? "volume" : "price"}}, 1);
      serie.setData(bars.filter(b => isVolume || Number.isFinite(b.hist)).map(b => ({
        time: b.date, value: isVolume ? b.volume : b.hist,
        color: (isVolume ? b.close >= b.open : b.hist >= 0) ? "#e07472ac" : "#3bb598ae",
      })));
      if (!isVolume) {
        line("ma20", valuesFor("dif"), {...tape, lineWidth: 1}, 1);
        line("ma60", valuesFor("dea"), {...tape, lineWidth: 1}, 1);
      }
    }
    const second = plot.panes()[1];
    if (second) {
      plot.panes()[0].setStretchFactor(780);
      second.setStretchFactor(220);
      second.priceScale("right").applyOptions({scaleMargins: {top: .12, bottom: .02}, entireTextOnly: true});
    }
  }

  function updateLegend() {
    const area = get("legend");
    area.replaceChildren();
    const keys = frame === "daily" ? ["ma20", "ma60", "ma120"] : ["ma20"];
    for (const key of keys) {
      if (!bars.some(b => Number.isFinite(b[key]))) continue;
      const button = el("button", key);
      button.id = "key-" + key;
      button.style.setProperty("--swatch", color[key]);
      button.setAttribute("aria-pressed", String(options[key]));
      button.onclick = () => {
        options[key] = !options[key];
        render(true);
        get("key-" + key)?.focus({preventScroll: true});
      };
      area.append(button);
    }
  }

  function ranges() {
    for (const btn of get("period").children) {
      btn.setAttribute("aria-pressed", String(btn.dataset.mode === frame));
      btn.disabled = btn.dataset.mode === "weekly" && !data.chart.weekly.length;
      btn.onclick = () => {
        if (btn.dataset.mode === frame) return;
        frame = btn.dataset.mode;
        if (frame === "weekly") options.lower = "volume";
        span = frame === "weekly" ? 26 : 60;
        render();
        btn.focus({preventScroll: true});
      };
    }
    get("ranges").replaceChildren();
    const periods = frame === "daily" ? [20, 60, 120, 0] : [13, 26, 0];
    for (const n of periods) {
      const unit = frame === "daily" ? t("日", "D") : t("週", "W");
      const btn = el("button", n ? n + unit : t("全部", "All"));
      btn.setAttribute("aria-pressed", String(span === n));
      if (n && n >= bars.length) btn.disabled = true;
      btn.dataset.span = String(n);
      btn.onclick = () => {
        span = n;
        render();
        get("ranges").querySelector('[data-span="' + n + '"]').focus({preventScroll: true});
      };
      get("ranges").append(btn);
    }
  }

  function render(keep = false) {
    const old = keep ? plot?.timeScale().getVisibleLogicalRange() : null;
    get("layers").disabled = get("reset").disabled = !lib;
    keyboardCursor = false;
    if (marker) marker.detach();
    marker = null;
    if (plot) plot.remove();
    plot = null;
    rendered = false;
    box.replaceChildren();
    bars = dates();
    if (bars.length <= span) span = 0;
    if (frame === "weekly") options.lower = "volume";
    lastHover = null;
    ranges();
    updateLegend();
    read(bars.length - 1);
    box.setAttribute("aria-label", `${data.code} · ${bars[0].date} — ${bars.at(-1).date} · ${t("收盤行情","Closing prices")}`);
    if (!lib) {
      box.append(el("p", t("圖表無法載入，請查看下方行情明細。", "Chart unavailable. Use the data table below.")));
      return;
    }
    plot = lib.createChart(box, {
      ...size(),
      layout: {background: {type: lib.ColorType.Solid, color: "#11212a"},
        textColor: "#bed0d8", fontSize: box.clientWidth < 450 ? 10 : 12,
        fontFamily: "ui-monospace, monospace", attributionLogo: true,
        panes: {separatorColor: "#354a54", separatorHoverColor: "#627e87", enableResize: true}},
      grid: {vertLines: {visible: false}, horzLines: {color: "#273c47"}},
      rightPriceScale: {borderVisible: false, entireTextOnly: true, scaleMargins: {top: .08, bottom: .08}},
      timeScale: {borderVisible: false, timeVisible: false, minBarSpacing: .5, fixLeftEdge: true,
        fixRightEdge: true, rightOffset: 1},
      crosshair: {mode: lib.CrosshairMode.Magnet,
        vertLine: {color: "#94aab5", labelBackgroundColor: "#456071"},
        horzLine: {color: "#94aab5", labelBackgroundColor: "#456071"}},
      localization: {locale: t("zh-TW", "en-US"), dateFormat: "yyyy-MM-dd"},
      handleScroll: {vertTouchDrag: false, horzTouchDrag: true, mouseWheel: false, pressedMouseMove: true},
    });
    candles = plot.addSeries(lib.CandlestickSeries, {
      upColor: color.up, downColor: color.down, borderVisible: false, wickUpColor: color.up, wickDownColor: color.down,
      priceLineWidth: 1, priceLineStyle: lib.LineStyle.Dashed, lastValueVisible: false,
    });
    candles.setData(bars.map(bar => ({...bar, time: bar.date})));
    chartLayers();
    lowerPanel();
    const count = span || bars.length;
    const viewport = old || {from: bars.length - count - .5, to: bars.length - .5};
    plot.timeScale().setVisibleLogicalRange(viewport);
    plot.timeScale().subscribeVisibleLogicalRangeChange(pin);
    plot.subscribeCrosshairMove(event => {
      if (keyboardCursor) return;
      const idx = event.time ? bars.findIndex(b => b.date === event.time) : -1;
      if (idx < 0 && event.logical != null && event.point) {
        read(Math.max(0, Math.min(bars.length - 1, Math.round(event.logical))));
      } else {
        read(idx >= 0 ? idx : bars.length - 1);
      }
    });
    rendered = true;
  }

  function reset() {
    if (!plot) return;
    keyboardCursor = false;
    plot.clearCrosshairPosition();
    plot.priceScale("right").applyOptions({autoScale: true});
    plot.timeScale().setVisibleLogicalRange({from: bars.length - (span || bars.length) - .5, to: bars.length - .5});
    read(bars.length - 1);
  }

  function toggleLarge() {
    const target = get("graph");
    const large = target.classList.toggle("large");
    get("expandChart").setAttribute("aria-pressed", String(large));
    const name = large ? t("縮小圖表", "Collapse chart") : t("放大圖表", "Expand chart");
    get("expandChart").setAttribute("aria-label", name);
    get("expandChart").title = name;
    for (const sibling of document.querySelectorAll("header,.topline,#tape,.quote,.mini-status,#decision,#details,.method,footer")) {
      sibling.inert = large;
    }
    const before = plot?.timeScale().getVisibleLogicalRange();
    resize();
    if (before) plot.timeScale().setVisibleLogicalRange(before);
    get("expandChart").focus({preventScroll: true});
  }

  function settings() {
    const daily = frame === "daily";
    const box = get("choices");
    box.replaceChildren();
    const field = (control, name) => {
      const label = el("label");
      label.append(control, document.createTextNode(name));
      box.append(label);
    };
    function tick(key, name, available) {
      const input = el("input");
      input.type = "checkbox";
      input.dataset.control = key;
      input.disabled = !available;
      input.checked = available && options[key];
      input.onchange = () => {
        options[key] = input.checked;
        const reveal = input.checked && (key === "pattern" || key === "avwap");
        if (reveal) span = 0;
        render(!reveal);
      };
      field(input, name + (available ? "" : t("（資料不足）", " (unavailable)")));
    }
    tick("ma20", t("20 期均線", "20-period average"), valuesFor("ma20").length > 0);
    if (daily) {
      tick("ma60", t("60 日均線", "60-day average"), valuesFor("ma60").length > 0);
      tick("ma120", t("120 日均線", "120-day average"), valuesFor("ma120").length > 0);
    }
    tick("market", t("加權指數比較", "Rebased TAIEX"), valuesFor("taiex").length > 1);
    box.append(el("p", t("指數以所選期間第一筆共同收盤價換算。紅色代表上漲，綠色代表下跌。",
      "TAIEX is scaled to the first shared close of the selected period. Red indicates gains, green declines."), "note"));
    if (daily) {
      box.append(el("hr"));
      tick("pattern", t("形態轉折點", "Pattern pivots"), Boolean(data.chart.pattern));
      tick("gaps", t("近 60 日三根 K 棒缺口", "Three-bar gaps over 60 days"), !!data.chart.fvg_zones.length);
      tick("avwap", t("錨定均價", "Anchored VWAP"), true);
      const select = el("select");
      select.id = "anchorDay";
      for (const bar of bars.slice().reverse()) {
        const op = el("option", bar.date);
        op.value = bar.date;
        op.selected = bar.date === anchor;
        select.append(op);
      }
      select.onchange = () => {
        anchor = select.value;
        span = 0;
        options.avwap = true;
        box.querySelector('[data-control=avwap]').checked = true;
        render();
        showValue();
      };
      const inline = el("label", t("起算日", "Start date"));
      inline.append(select);
      const current = el("p", "", "note");
      function showValue() {
        const value = num(anchored().at(-1)?.value);
        current.textContent = t(`均價 ${value} 元。依每日高、低、收盤均價和成交股數加權。`,
          `VWAP NT$${value}. Each day's typical price is weighted by shares traded.`);
      }
      showValue();
      box.append(inline, current, el("hr"));
      const lower = el("select");
      lower.id = "indicator";
      for (const [key, label] of Object.entries({volume: t("成交量", "Volume"), rsi: "RSI 14", macd: "MACD", ad: "A/D"})) {
        const option = el("option", label);
        option.value = key;
        option.selected = key === options.lower;
        lower.append(option);
      }
      const label = el("label", t("下方指標", "Lower indicator"));
      label.append(lower);
      box.append(label);
      lower.onchange = () => {options.lower = lower.value; render(true);};
      box.append(el("p", t("A/D 為收盤位置加權的累積股數，無法辨識主動買賣。MACD 黃線為 DIF，藍線為訊號線。",
        "A/D weights volume by close location. It cannot identify trade initiators. MACD is gold, the signal line is blue."), "note"));
    } else {
      box.append(el("p", t("週線以本週最後一筆已收盤資料標示。切回日線可查看錨定均價及更多指標。",
        "Weeks end on the last observed close. Switch to daily bars for anchored VWAP and more indicators."), "note"));
    }
    get("chartOptions").showModal();
  }

  box.onkeydown = e => {
    if (!["ArrowRight", "ArrowLeft", "Home", "End"].includes(e.key) || !plot) return;
    e.preventDefault();
    e.stopPropagation();
    keyboardCursor = true;
    const i = e.key === "Home" ? 0 : e.key === "End" ? bars.length - 1
      : Math.min(bars.length - 1, Math.max(0, point + (e.key === "ArrowRight" ? 1 : -1)));
    const range = plot.timeScale().getVisibleLogicalRange();
    if (range && (i < range.from || i > range.to)) {
      const delta = i < range.from ? i - range.from - 1 : i - range.to + 1;
      plot.timeScale().setVisibleLogicalRange({from: range.from + delta, to: range.to + delta});
    }
    plot.setCrosshairPosition(bars[i].close, bars[i].date, candles);
    read(i, true);
    pin();
  };
  get("reset").onclick = reset;
  get("layers").onclick = settings;
  get("expandChart").onclick = toggleLarge;
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && get("graph").classList.contains("large") && !document.querySelector("dialog[open]")) {
      toggleLarge();
    }
  });
  window.addEventListener("beforeprint", () => {resize(); reset();});
  window.addEventListener("afterprint", () => {resize(); reset();});

  function image() {
    if (!rendered) return null;
    const shot = plot.takeScreenshot();
    const scale = Math.max(1, 1250 / shot.width);
    const out = el("canvas");
    out.width = Math.round(shot.width * scale);
    out.height = Math.round(shot.height * scale) + 145;
    const g = out.getContext("2d");
    g.fillStyle = "#11212a";
    g.fillRect(0, 0, out.width, out.height);
    g.drawImage(shot, 0, 86, out.width, out.height - 145);
    g.fillStyle = "#fffefa";
    g.font = "bold 30px system-ui";
    g.fillText(`Nexus QuantOS     /     ${data.code}${data.board}   ${data.name}`, 24, 53, out.width * .62);
    g.textAlign = "right";
    g.fillText(`${data.date}     NT$${num(data.close)}`, out.width - 24, 53);
    g.textAlign = "left";
    g.font = "20px system-ui";
    g.fillStyle = "#bfd0d5";
    g.fillText(`${frame}    /    ${lowerName()}    /    ${t("歷史收盤","Historical close")}    /    TradingView Lightweight Charts™`, 24, out.height - 22);
    return out.toDataURL("image/png");
  }

  return {
    show(stock) {
      const changed = data?.code !== stock.code;
      data = stock;
      if (changed) {
        anchor = data.chart.anchors[0]?.date || data.chart.candlesticks.at(-20).date;
        if (!data.chart.weekly.length) frame = "daily";
      }
      get("period").style.display = stock.chart.weekly.length ? "" : "none";
      get("graph").setAttribute("aria-label", t("價格與成交量", "Price and volume"));
      render(!changed);
    },
    image, resize, showRange: reset,
    get daily() { return frame === "daily"; },
    get anchor() { return anchor; },
  };
}
