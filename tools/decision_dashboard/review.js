(() => {
  "use strict";
  const get = id => document.getElementById(id);
  const doc = document.documentElement;
  const initial = "<!doctype html>\n" + doc.outerHTML;
  const rows = JSON.parse(get("dataset").textContent);
  const query = new URLSearchParams(location.search);
  const stored = (key, value) => {
    try {
      if (value !== undefined) localStorage.setItem("quantos.review." + key, value);
      return localStorage.getItem("quantos.review." + key);
    } catch { return null; }
  };
  let en = (query.get("lang") || doc.dataset.language || stored("lang")) === "en";
  const requested = (/^#\d{4}$/.test(location.hash) && location.hash.slice(1)) || query.get("symbol") || doc.dataset.selected;
  let selected = rows.find(r => r.code === requested) || rows[0];
  let missing = Boolean(requested && selected.code !== requested);
  const t = (zh, english) => en ? english : zh;
  const announce = line => {get("announce").textContent = line;};
  const el = (tag, content, className) => {
    const n = document.createElement(tag);
    if (content != null) n.textContent = content;
    if (className) n.className = className;
    return n;
  };
  const num = (v, dp = 2) => Number.isFinite(v) ? v.toLocaleString("en-US", {
    minimumFractionDigits: dp, maximumFractionDigits: dp,
  }) : "—";
  const signed = (v, dp = 2) => (v > 0 ? "+" : "") + num(v, dp);
  const pct = (v, dp = 2) => Number.isFinite(v) ? num(v, dp) + "%" : "—";
  const ratio = v => Number.isFinite(v) ? pct(100 * v, Math.abs(100 * v - Math.round(100 * v)) < .0001 ? 0 : 1) : "—";
  const side = v => v === 0 ? "" : v > 0 ? "up" : "down";
  const shift = r => {
    const prev = r.chart.candlesticks.at(-2).close;
    const diff = r.close - prev;
    return {diff, relative: diff / prev * 100};
  };
  const movePct = (r, periods) => {
    const old = r.chart.candlesticks.at(-1 - periods)?.close;
    return old ? 100 * (r.close / old - 1) : null;
  };
  const nice = (v, dp) => Number.isFinite(v) ? signed(v, dp) + "%" : "—";
  const planStatus = r => r.plan.allowed ? t("模擬計畫", "Paper plan") : t("僅供觀察", "Watch only");
  const liveRoute = /^https?:$/.test(location.protocol) && location.pathname === "/decision";
  const plot = createReviewChart({get, el, t, num, announce});
  const byCode = new Map(rows.map((r, i) => [r.code, i]));
  const sourceText = new Map([...document.querySelectorAll("[data-en]")].map(n => [n, n.textContent]));
  const panels = [...document.querySelectorAll('[role="tab"]')];

  const denial = {
    "唯讀歷史示範": "Read-only historical demo",
    "籌碼樣本不完整": "Incomplete ownership or flow data",
    "缺少完整的流動性估計": "Incomplete liquidity estimates",
    "法規狀態不可用": "Trading restrictions could not be verified",
    "無可用風險預算": "No risk budget available",
    "無法核對原始決策卡": "The source decision could not be verified",
    "研究分數未達 60": "Research score below 60",
    "研究分數未達 75": "Research score below 75",
    "ETF 不適用個股基本面模型": "Equity fundamentals do not apply to ETFs",
    "未取得有效進場許可": "No approved entry",
    "技術資料不足": "Insufficient price history",
    "未取得可比較的營收或基本面": "No comparable sales or fundamentals",
    "缺少同日大盤資料": "Missing same-day benchmark",
    "處置期間": "Trading restrictions in effect",
    "策略依大盤風控規則暫停新增模擬部位": "The strategy’s market risk rule paused new paper positions",
    "無法確認有效的進場、停損與目標價": "Price levels could not be verified",
    "扣除成本後報酬風險比未達 1.5": "Net reward/risk below 1.5",
    "指標方向不一致": "Conflicting indicators",
    "列為注意股票": "Stock under special attention",
    "風險預算不足": "Insufficient risk budget",
    "行情或風控日期與最近收盤日不符": "Snapshot predates the last verified close",
    "價位順序或跳動單位不符": "Invalid price ordering or tick size",
    "資金比重或風險預算超限": "Allocation or risk cap exceeded",
  };

  function theme(dark) {
    doc.dataset.theme = dark ? "ink" : "paper";
    const button = get("theme");
    const label = dark ? t("日間模式", "Light theme") : t("夜間模式", "Dark theme");
    button.title = label;
    button.setAttribute("aria-label", label);
    button.querySelector("use").setAttribute("href", dark ? "#sun" : "#moon");
  }

  function localize() {
    doc.lang = t("zh-Hant", "en");
    for (const [node, zh] of sourceText) node.textContent = t(zh, node.dataset.en);
    for (const node of document.querySelectorAll("[data-title]")) {
      node.title = t(node.dataset.title, node.dataset.tip);
      node.setAttribute("aria-label", node.title);
    }
    get("lang").textContent = t("EN", "繁中");
    get("lang").setAttribute("aria-label", t("Switch to English", "切換為繁體中文"));
    get("searchBox").placeholder = t("搜尋股票代號或名稱", "Search by symbol or name");
    get("searchBox").setAttribute("aria-label", get("searchBox").placeholder);
    get("findTitle").textContent = t(`清單（${rows.length}）`, `List (${rows.length})`);
    get("combo").textContent = /Mac/.test(navigator.platform) ? "Cmd K" : "Ctrl K";
    get("tape").setAttribute("aria-label", t("切換研究標的", "Select a stock"));
    get("details").setAttribute("aria-label", t("研究依據", "Research evidence"));
    theme(doc.dataset.theme === "ink");
  }

  function stats(container, pairs, missing = "—") {
    const children = pairs.map(([key, value, suffix]) => {
      const cell = el("div");
      const n = el("dd", value === "—" ? missing : value);
      if (suffix && value !== "—") n.append(el("small", " " + suffix));
      cell.append(el("dt", key), n);
      return cell;
    });
    container.replaceChildren(...children);
    return container;
  }

  function sparkline(r) {
    const ns = "http://www.w3.org/2000/svg";
    const vector = document.createElementNS(ns, "svg");
    vector.setAttribute("viewBox", "0 0 128 36");
    vector.setAttribute("aria-hidden", "true");
    vector.setAttribute("preserveAspectRatio", "none");
    const prices = r.chart.candlesticks.slice(-30).map(b => b.close);
    const min = Math.min(...prices), span = Math.max(...prices) - min;
    const coordinates = prices.map((p, i) =>
      [i * 126 / (prices.length - 1) + 1, span ? 33 - (p - min) / span * 30 : 18]);
    const path = document.createElementNS(ns, "polyline");
    path.setAttribute("points", coordinates.map(x => x.join(",")).join(" "));
    path.setAttribute("vector-effect", "non-scaling-stroke");
    path.setAttribute("stroke", "var(--muted)");
    vector.append(path);
    return vector;
  }

  function list() {
    get("tape").hidden = rows.length < 2;
    get("tape").replaceChildren();
    for (const r of rows) {
      const node = el("button");
      const change = shift(r);
      const label = el("span", null, "summary");
      label.append(el("b", r.name || r.code), el("small", r.code + r.board));
      const values = el("span", num(r.close), "totals");
      values.append(el("span", nice(change.relative), side(change.relative)));
      node.setAttribute("aria-current", String(selected === r));
      node.setAttribute("aria-label", [r.code, r.name, num(r.close), nice(change.relative), planStatus(r)].join(" "));
      node.title = t("最近 30 筆收盤走勢與單日漲跌", "Last 30 closes and one-day change");
      node.onclick = () => select(r, true);
      node.dataset.code = r.code;
      node.append(label, sparkline(r), values);
      get("tape").append(node);
    }
    get("prev").parentElement.hidden = rows.length < 2;
    highlight();
  }

  function search() {
    const area = get("matches");
    const filter = get("searchBox").value.trim().toUpperCase();
    const label = el("div", "", "labels");
    label.append(...[t("代號", "Stock"), t("收盤", "Close"), t("分數", "Score"), t("資金上限", "Cap")]
      .map(k => el("span", k)));
    area.replaceChildren(label);
    for (const r of rows.filter(x => (x.code + x.board + " " + x.name).toUpperCase().includes(filter))) {
      const btn = el("button");
      btn.append(...[r.code + " " + r.name, num(r.close), num(r.research.score, 1),
        pct(r.plan.allocation, r.plan.allowed ? 2 : 0)].map(v => el("span", v)));
      btn.setAttribute("aria-current", String(r === selected));
      btn.onclick = () => {get("switcher").close(); select(r);};
      area.append(btn);
    }
    if (area.children.length === 1) area.append(el("p", t("本次清單中沒有相符標的。", "No matching stocks in this scan.")));
  }

  function quote(r) {
    const past = r.date !== r.plan.as_of;
    get("history").textContent = r.demo ? t("歷史示範", "Demo") : past ? t("歷史重播", "Replay") : t("收盤快照", "Snapshot");
    get("asof").textContent = past ? t(`製表時最近收盤 ${r.plan.as_of}`, `Last close at publication ${r.plan.as_of}`) : "";
    if (r.demo) {
      get("asof").textContent = t(`示範資料中有 ${rows.length} 檔普通股具備同日收盤價`,
        `${rows.length} ordinary shares with a matching close in the archive`);
    }
    get("day").textContent = r.date;
    get("day").dateTime = r.date;
    get("ticker").textContent = r.code;
    get("heading").textContent = r.name || (r.code + r.board);
    get("board").textContent = r.board === ".TW" ? t("上市", "TWSE") : t("上櫃", "TPEx");
    get("close").textContent = num(r.close);
    const change = shift(r);
    get("move").className = side(change.diff);
    get("move").textContent = signed(change.diff) + " (" + nice(change.relative) + ")";
    const current = r.chart.candlesticks.at(-1);
    stats(get("headline"), [
      [t("最高", "High"), num(current.high)], [t("最低", "Low"), num(current.low)],
      [t("成交量（張）", "Volume · lots"), num(current.volume / 1000, 3)],
      [t("5 日漲跌", "5D change"), nice(movePct(r, 5))],
    ]);
    const allowPractice = liveRoute && r.demo && !missing;
    get("practice").hidden = !allowPractice;
    if (allowPractice) {
      get("ticket").href = "/terminal?" + new URLSearchParams({symbol:r.code, lang:t("zh-TW", "en"), view:"ems", from:"decision"});
    } else get("ticket").removeAttribute("href");
    get("allMarket").hidden = !liveRoute;
    if (liveRoute) get("allMarket").href = "/market?symbol=" + r.code;
    get("workspace").hidden = !liveRoute;
    if (liveRoute) {
      get("home").href = "/?lang=" + t("zh-TW", "en");
      get("workspace").href = "/terminal?symbol=" + r.code + "&lang=" + t("zh-TW", "en");
    }
    get("missing").hidden = !missing;
    get("missing").textContent = missing ? t(
      `指定的股票不在本次清單中。目前顯示 ${r.code}，可從清單切換。`,
      `The requested stock is missing from this report. Showing ${r.code}. Choose another stock from the list.`
    ) : "";
    document.title = `${r.code} ${r.name} · ${r.date} · Nexus QuantOS`;
  }

  function decision(r) {
    const p = r.plan;
    const record = r.research;
    const size = pct(p.allocation, p.allowed ? 2 : 0);
    const state = planStatus(r);
    get("review").dataset.approved = String(p.allowed);
    get("miniState").textContent = state;
    get("miniAllocation").textContent = t("新增部位上限 ", "Allocation cap ") + size;
    get("statusCode").textContent = p.allowed ? "PAPER" : "ON HOLD";
    get("reasonTitle").textContent = state;
    get("explain").textContent = p.allowed
      ? t("當日通過模擬條件，以下為原始計畫上限。未假設帳戶本金或成交。", "Paper conditions passed at this close. No account balance or fill is assumed.")
      : r.demo
      ? t("本頁用收盤時已知的資料評估條件。查看報告不會下單。", "This review uses the information available at the close. Reading it leaves your account unchanged.")
      : r.date !== p.as_of
      ? t("這筆行情早於製表時的最近收盤日。保留當日研究結果，不產生新增部位。", "This report uses an earlier close. The research remains available, with no new allocation.")
      : t("當日未通過全部風控條件。這份研究不列出交易價位。", "Entry checks did not all pass at this close. Trade levels are withheld.");
    stats(get("budget"), [
      [t("新增部位上限", "Allocation cap"), size],
      [t("帳戶風險上限", "Account risk cap"), pct(p.risk, p.allowed ? 3 : 0)],
    ]);
    const reasons = get("grounds");
    reasons.replaceChildren();
    if (p.allowed) {
      const levels = el("dl");
      for (const [key, value] of [
        [t("模擬區間", "Entry zone"), num(p.entry[0]) + "–" + num(p.entry[1])],
        [t("停損", "Stop"), num(p.stop)], [t("目標", "Target"), num(p.target)],
        [t("上緣淨報酬風險比", "Net reward/risk at cap"), num(p.net_rr)],
        [t("組合模型權重", "Model weight"), pct(p.model_weight)],
      ]) levels.append(el("dt", key), el("dd", value));
      reasons.append(levels, el("p", t(`含稅費，進場滑價 0.5 跳、出場 ${p.slip} 跳。跳空可能使損失超過上限。`,
        `Includes costs with 0.5 entry and ${p.slip} exit ticks of slippage. Gaps can cause larger losses.`)));
    } else {
      const issues = el("ul");
      for (const reason of p.reasons) {
        if ((r.date !== p.as_of && reason.includes("最近收盤日")) || (r.demo && reason === "唯讀歷史示範")) continue;
        if (reason === "缺少同日大盤資料" && r.demo && Number.isFinite(r.chart.candlesticks.at(-1).taiex)) {
          issues.append(el("li", t("已有指數收盤價，策略仍缺判斷市況所需的高低價歷史",
            "The index close is available. Regime checks still need daily high and low history.")));
          continue;
        }
        const label = reason === "大盤熔斷" ? "策略依大盤風控規則暫停新增模擬部位" : reason;
        const translation = Object.hasOwn(denial, label) ? denial[label] : label;
        issues.append(el("li", t(label, translation)));
      }
      reasons.append(issues);
      const a = record.market_pause;
      if (a) {
        const lines = [
          t(`加權指數收在 ${num(a.close)} 點，低於 20 日均線 ${num(a.ma20)} 點。`,
            `TAIEX closed at ${num(a.close)}, below its 20-day average of ${num(a.ma20)}.`),
        ];
        if (a.deep) lines.push(num(Math.abs(a.distance_pct)) === "4.00" ? t(
          `收盤比 60 日均線 ${num(a.ma60)} 點低超過 4%。`,
          `It closed more than 4% below the 60-day average of ${num(a.ma60)}.`) : t(
          `收盤比 60 日均線 ${num(a.ma60)} 點低 ${pct(Math.abs(a.distance_pct))}，超過 4% 門檻。`,
          `It closed ${pct(Math.abs(a.distance_pct))} below the 60-day average of ${num(a.ma60)}, beyond the 4% threshold.`));
        if (a.volatile) lines.push(num(a.atr_percentile) === "92.00" ? t(
          "20 日 ATR 百分位高於 92。", "The 20-day average true range ranked above the 92nd percentile.") : t(
          `20 日 ATR 百分位為 ${num(a.atr_percentile)}，高於 92。`,
          `The 20-day average true range ranked at percentile ${num(a.atr_percentile)}, above 92.`));
        reasons.append(el("p", lines.join(t("", " ")), "market-pause"));
      }
    }
    get("score").textContent = num(record.score, 1);
    get("coverage").textContent = ratio(record.coverage);
    get("meter").hidden = record.coverage == null;
    if (record.coverage != null) get("meter").firstElementChild.style.width = record.coverage * 100 + "%";
    const measured = Object.values(record.scores).filter(Number.isFinite).length;
    get("scoreNote").textContent = record.coverage == null
      ? t("缺少同日的權重明細，無法衡量資料覆蓋。", "Same-day weights are unavailable. Coverage is unknown.")
      : t(`5 個面向中有 ${measured} 個可評分，按可用權重重新計算。分數不代表勝率。`,
        `${measured} of 5 inputs scored. Available weights are rescaled. The score is not a win probability.`);
  }

  function table(columns, body) {
    const node = el("table");
    const head = node.createTHead().insertRow();
    for (const name of columns) {
      const h = el("th", name);
      h.scope = "col";
      head.append(h);
    }
    const target = node.createTBody();
    for (const row of body) {
      const tr = target.insertRow();
      row.forEach((value, index) => {
        const cell = el(index ? "td" : "th");
        if (!index) cell.scope = "row";
        if (value instanceof Node) cell.append(value);
        else cell.textContent = value;
        tr.append(cell);
      });
    }
    return node;
  }

  function article(heading, items, description, missing) {
    const part = el("article");
    part.append(el("h3", heading));
    if (items instanceof Node) part.append(items);
    else if (items.length) part.append(stats(el("dl"), items, missing));
    if (description) part.append(el("p", description, "note"));
    return part;
  }

  function disclosure(label, kind) {
    const box = el("details", null, "observations " + kind);
    box.append(el("summary", label));
    return box;
  }

  function quarterly(q, filing) {
    const c = q.components, d = q.details;
    const title = q.fscore == null ? "ROE" : t(`季度財務檢查 ${q.fscore} / 9`, `Quarterly checks ${q.fscore} / 9`);
    const box = disclosure(`${q.period} · ${title}`, "quarterly");
    box.append(table([t("基本面", "Quality"), t("得分", "Score"), t("採用權重", "Used")], [
      ["roe", "ROE"], ["fscore", t("九項檢查", "Nine checks")], ["valuation", t("估值", "Valuation")],
    ].map(([key, label]) => [label, key === "fscore" && filing?.equity_assets_pct != null ? t("不適用", "N/A") : num(c.scores[key], 1), ratio(c.weights[key])])));
    if (c.discount != null) box.append(el("p", t(
      `年化 ROE 達 18% 且通過少於 4 項，基本面分數打 85 折。${num(c.score, 1)} × 0.85 ≈ ${num(c.adjusted, 1)}。`,
      `Annualized ROE ≥ 18% with fewer than four checks passed. Quality is reduced by 15%. ${num(c.score, 1)} × 0.85 ≈ ${num(c.adjusted, 1)}.`
    ), "note"));
    if (q.roe != null) box.append(stats(el("dl"), [
      [t("本季年化 ROE", "Annualized ROE"), pct(q.roe, 3)],
      [t("上季年化 ROE", "Prior quarter"), pct(q.previous, 3)],
    ]));
    if (d) {
      const money = v => {
        if (!v) return "0";
        if (Math.abs(v) < (en ? 1000 : 100000)) return t(`${num(v, 0)} 千元`, `NT$${num(v, 0)}k`);
        return t(`${num(v / 100000)} 億元`, `NT$${num(v / 1000)}m`);
      };
      const parent = d.basis === "parent";
      box.append(el("p", t(
        `以${parent ? "歸屬母公司業主的" : "整體"}單季淨利 ${money(d.profit)} 乘以 4，再除以期初與期末權益的平均值（${money(d.beginning)}、${money(d.ending)}）。`,
        `Annualized ROE uses four times quarterly ${parent ? "profit attributable to owners" : "net income"} of ${money(d.profit)} divided by average opening and closing equity (${money(d.beginning)} and ${money(d.ending)}).`
      ), "note"));
      const percent = v => pct(100 * v, 3);
      const multiple = v => num(v, 4) + "×";
      const list = el("ul", null, "checks");
      const criteria = [
        ["positive_roa", "資產報酬率為正", "Positive return on assets", percent],
        ["positive_ocf", "營業現金流為正", "Positive operating cash flow", money],
        ["roa_improving", "資產報酬率上升", "Higher return on assets", percent],
        ["accruals_quality", "營業現金流高於淨利", "Operating cash flow exceeds net income", money],
        ["lower_leverage", "長期借款減少", "Lower long-term borrowings", money],
        ["higher_liquidity", "流動比率上升", "Higher current ratio", multiple],
        ["no_dilution", "普通股股本未增加", "No increase in common share capital", money],
        ["higher_gross_margin", "毛利率上升", "Higher gross margin", percent],
        ["higher_asset_turnover", "資產周轉率上升", "Higher asset turnover", multiple],
      ];
      for (const [key, zh, english, format] of criteria) {
        const [now, ref, pass] = d.checks[key];
        const baseline = key.startsWith("positive_") ? t("門檻", "Threshold")
          : key === "accruals_quality" ? t("淨利", "Net income") : t("上季", "Prior");
        const row = el("li");
        row.append(el("strong", t(zh, english)),
          el("span", pass ? t("通過", "Pass") : t("未通過", "Fail"), pass ? "pass" : "fail"),
          el("small", `${format(now)} · ${baseline} ${format(ref)}`));
        list.append(row);
      }
      box.append(list, el("p", t(
        "九項檢查使用公開資訊觀測站的單季數據與期末資產，依原始金額比較。畫面以新台幣顯示並四捨五入。",
        "Checks use quarterly MOPS figures and period-end assets. Calculations use unrounded values. Monetary figures are in Taiwan dollars."
      ), "note"));
    } else if (q.fscore != null) {
      box.append(el("p", t("已核對總分，缺少可重算各項結果的完整財報。",
        "Only the total could be reconciled. The underlying statements are incomplete or inconsistent."), "note"));
    }
    box.append(el("p", t(
      `用公告期限 ${q.deadline} 判斷可用期別。實際申報日可能不同，資料可能包含後續更正。`,
      `The filing deadline (${q.deadline}) determines eligibility. Filing dates can differ and later revisions may be included.`
    ), "note"));
    return box;
  }

  function factorNotes(a, source, funnel) {
    if (a.quarter) source.append(quarterly(a.quarter, a.filing));
    const m = a.monthly, i = a.industry, f = a.screen;
    if (m || i) {
      const box = disclosure(m && i ? t("營收與產業樣本", "Revenue and sector sample")
        : m ? t("營收變化", "Revenue changes") : t("產業樣本", "Sector sample"), "peers");
      if (m) box.append(el("p", t(
        `${m.period} 營收年增率 ${nice(m.yoy)}，月增率 ${nice(m.mom)}。年增率相較上月變動 ${signed(m.delta_yoy)} 個百分點。`,
        `${m.period} revenue changed ${nice(m.yoy)} YoY and ${nice(m.mom)} MoM. Yearly growth changed by ${signed(m.delta_yoy)} percentage points from the previous month.`
      )));
      if (i) {
        box.append(el("p", t(
          `產業內有 ${i.count} 家具備足夠的收盤價，其中 ${i.above} 家站上 20 日均線（${pct(100 * i.above / i.count, 1)}）。`,
          `Of ${i.count} peers with enough closes, ${i.above} finished above their 20-day moving average (${pct(100 * i.above / i.count, 1)}).`
        )));
        box.append(el("p", i.period
          ? t(`產業分類來自 ${i.period} 月營收申報，按 ${i.classified} 的公告期限取用。資料可能包含後續更正。`,
            `Sector membership uses the ${i.period} sales filings with a ${i.classified} deadline. Later revisions may be included.`)
          : t(`產業分類日期為 ${i.classified}。`, `Sector classification date is ${i.classified}.`), "note"));
      }
      source.append(box);
    }
    if (f?.points) {
      const sum = f.points.reduce((n, x) => n + (x.value ?? 0), 0);
      const box = disclosure(t(`得分明細 · ${num(sum)} / ${f.possible_points}`, `Points earned · ${num(sum)} / ${f.possible_points}`), "points");
      box.append(table([t("篩選條件", "Screen input"), t("得分", "Earned"), t("滿分", "Maximum")],
        f.points.map(x => [t(x.zh, x.en), num(x.value), num(x.limit, 0)])),
        el("p", t(`按完整的 ${f.possible_points} 分換算，空白代表缺資料，0 代表有資料但沒得分。換算前保留原始精度。`,
          `The denominator stays at ${f.possible_points}. A dash means unavailable. Zero means observed with no credit. Scoring uses unrounded values.`), "note"),
        el("p", `${num(sum)} ÷ ${f.possible_points} × 100 ≈ ${num(f.momentum_score, 1)}`));
      funnel.append(box);
    }
  }

  function factors(r) {
    const a = r.research;
    const names = {
      sector: t("產業", "Sector"), chips: t("籌碼", "Flows"), revenue: t("營收", "Revenue"),
      fundamental: t("基本面", "Quality"), technicals: t("技術", "Technical"),
    };
    const inputs = Object.keys(names).map(key => {
      const line = el("div", null, "barline");
      if (Number.isFinite(a.scores[key])) {
        const value = el("span");
        value.style.width = Math.min(100, Math.max(0, a.scores[key])) + "%";
        line.append(value);
      }
      return [names[key], line, num(a.scores[key], 1), ratio(a.original[key]), ratio(a.weights[key])];
    });
    const factors = table([t("面向", "Input"), "", t("分數", "Score"), t("原權重", "Base"), t("採用權重", "Used")], inputs);
    for (const row of factors.tBodies[0].rows) {
      if (row.cells[2].textContent === "—") row.className = "unavailable";
    }
    const title = t("分數怎麼來", "Score breakdown");
    const source = article(title, factors, t(
      "空白項目不計分。權重覆蓋按可用資料占原模型的比重計算，基本面資料可能只涵蓋部分子項。",
      "Unobserved inputs are omitted. Coverage measures the share of original weight observed, including partial fundamental inputs."));
    if (a.base != null) source.append(el("p", t(`原始分數 ${num(a.base, 1)}，扣分 ${num(a.penalties, 1)}，最終分數 ${num(a.score, 1)}。`,
      `Base score ${num(a.base, 1)}, deductions ${num(a.penalties, 1)}, final score ${num(a.score, 1)}.`)));
    const f = a.screen;
    let funnel;
    if (f) {
      funnel = article(t("動能篩選", "Momentum screen"), [
        [t("動能分數", "Momentum score"), num(f.momentum_score, 1), "/ 100"],
        [t("有資料的分項", "Points covered"), num(f.observed_points, 0) + " / " + num(f.possible_points, 0)],
        [t("5 日相對加權指數", "5D vs. TAIEX"), signed(f.rs_vs_taiex_5d_pp), t("百分點", "pp")],
        [t("相對前 5 日均量", "Volume vs. prior 5D"), num(f.volume_to_prior_5d), t("倍", "×")],
        [t("近 5 日法人合計", "5D institutional net"), signed(f.inst_5d_lots, 3), t("張", "lots")],
        [t("籌碼資料覆蓋", "Flow coverage"), pct(a.chip_coverage, 1)],
      ], t("動能篩選用來排列候選順序。分項覆蓋與研究分數的權重覆蓋採用不同計算方式，缺漏項目不加分。",
        "Momentum ranks candidates. Screen points and research weights use different denominators. Missing inputs earn no points."));
    } else {
      funnel = article(t("決策條件", "Decision checks"), [
        [t("籌碼資料覆蓋", "Flow coverage"), pct(a.chip_coverage, 1)],
        [t("權重覆蓋", "Weight covered"), ratio(a.coverage)],
      ], t("此卡未附同日動能篩選資料。評分僅供研究，通過價格、時效及風險檢查才可能列入模擬計畫。",
        "No same-day screen accompanies this card. Price, timing and risk checks are required before a paper plan can appear."));
    }
    const daily = r.chart.candlesticks.at(-1);
    if (f?.traded_shares != null && daily.volume !== f.traded_shares) {
      funnel.append(el("p", t(
        `成交量口徑不同。篩選日報記載 ${num(f.traded_shares, 0)} 股，K 線記載 ${num(daily.volume, 0)} 股。量比只使用 K 線序列。`,
        `Volume sources differ. The screen used ${num(f.traded_shares, 0)} shares and the last bar has ${num(daily.volume, 0)}. The volume ratio uses the bar series only.`
      )));
    }
    factorNotes(a, source, funnel);
    get("factorPanel").replaceChildren(source, funnel);
  }

  function structure(r) {
    const c = r.chart;
    const b = c.candlesticks.at(-1);
    const a = c.anchors[0];
    const p = c.profile;
    const prices = article(t("技術指標", "Technical indicators"), [
      ["MA 20", num(b.ma20)], ["MA 60", num(b.ma60)], ["MA 120", num(b.ma120)],
      ["RSI 14", num(b.rsi, 1)], ["MACD", num(b.hist)], [t("20 日均量", "20D average volume"), num(b.vol_ma20, 0), t("股", "shares")],
      [t("20 日漲跌", "20D change"), nice(movePct(r, 20))], [t("60 日漲跌", "60D change"), nice(movePct(r, 60))],
    ], t("均線按實際有成交的日線計算。圖上紅色表示收盤高於或等於開盤，綠色表示收盤低於開盤。", "Averages use observed traded sessions. Red candles close at or above the open. Green candles close below it."));
    if (c.pattern) prices.append(el("p", t(
      `形態標記採用「${c.pattern.name}」的 ${c.pattern.points.length} 個轉折點，只標出能對應當日高低區間的點。`,
      `Pattern markers show ${c.pattern.points.length} pivots within observed daily ranges (${c.pattern.name}).`)));
    const profile = article(t("成交價量分布估計", "Estimated volume by price"), [
      [t("估算量峰", "Peak bin"), num(p.poc)], [t("計入交易日", "Bars used"), num(p.observations, 0)],
      [t("價值區下緣", "Value area low"), num(p.val)], [t("價值區上緣", "Value area high"), num(p.vah)],
    ], t("假設當日成交股數均勻分布於日內高低價之間，從唯一量峰向外累積至少 70% 估算量。日線無法辨識實際持有人、委託方向或逐筆成交價。",
      "Shares are spread uniformly across each daily range. The value area expands from a unique peak to at least 70% of estimated volume. Daily bars cannot identify traders, order direction or individual fills."));
    if (a) profile.append(el("p", t(
      `原始錨點 ${a.date}，至本次收盤的量加權均價為 ${num(a.value)} 元。可在圖層中選擇其他起算日。`,
      `The original anchor on ${a.date} gives VWAP NT$${num(a.value)} at this close. Choose another start in chart layers.`)));
    if (c.fvg_zones.length) {
      profile.append(el("h3", t("近 60 日三根 K 棒缺口", "Recent three-bar gaps")));
      profile.append(table([t("形成日", "Formed"), t("價位區間", "Range"), t("單日最大覆蓋", "Max overlap")],
        c.fvg_zones.map(z => [z.startDate, num(z.bottom) + "–" + num(z.top), pct(z.fill_pct, 1)])));
      profile.append(el("p", t("比較第一根與第三根價位，篩選寬度至少為本次收盤價 0.1% 且後續單日覆蓋未達 95% 的最近四個區間。",
        "The four latest gaps between bars one and three at least 0.1% of this close wide, with no subsequent daily overlap of 95% or more."), "note"));
    }
    get("techPanel").replaceChildren(prices, profile);
  }

  function market(r) {
    const a = r.research, h = a.holders, m = a.market, f = a.screen, v = a.valuation;
    const unavailable = t("資料不足", "Unavailable");
    const count = v => Number.isFinite(v) ? num(v, 0) : unavailable;
    const part = article(t("市場背景", "Market context"), [
      [t("加權指數", "TAIEX"), num(r.chart.candlesticks.at(-1).taiex), t("點", "pts")],
      [t("市場上漲／下跌", "Advances / declines"), count(m.total_advance) + " / " + count(m.total_decline)],
      [t("外資臺指期淨未平倉", "Foreign net TX open interest"), signed(m.foreign_tx_net_oi, 0), t("口", "contracts")],
      [t("外資臺指期當日淨交易量", "Foreign net TX trading volume"), signed(m.foreign_tx_daily_diff, 0), t("口", "contracts")],
      [t("選擇權賣權／買權未平倉比", "Put/call open interest"), m.call_oi > 0 && m.put_oi != null ? ratio(m.put_oi / m.call_oi) : "—"],
      [t("市場敏感度 β", "Market beta"), num(r.risk.beta_raw, 3)],
    ], r.risk.observations != null ? t(
      `以最近 ${r.risk.observations} 筆同日收盤價的日報酬估計 β，R² 為 ${num(r.risk.r_squared)}。衍生品部位只描述當日市場。`,
      `Beta uses daily returns from ${r.risk.observations} matched closes. R² is ${num(r.risk.r_squared)}. Derivatives positions refer to this date only.`)
      : t("缺少足夠連續且同日的收盤價或報酬變異，未列出 β。", "Beta requires consecutive matched closes and return variation."), unavailable);
    const basis = f?.eps_basis === "ytd" ? t("累計", "YTD") : f?.eps_basis === "annualized" ? t("年化", "Ann.") : "";
    const filing = a.filing;
    const financial = Number.isFinite(filing?.equity_assets_pct);
    const revenue = f?.revenue_yoy_pct != null ? f : v || a.reported_revenue;
    const fundamentals = article(t("公司資料", "Company data"), [
      [`${f?.eps_period || v?.quarter || ""} ${f ? basis : t("年化", "Ann.")} EPS`, num(f ? f.eps : v?.annualized_eps)],
      [`${revenue?.revenue_month || ""} ${t("營收年增", "revenue YoY")}`, nice(revenue?.revenue_yoy_pct)],
      financial ? [t("金控權益占資產比", "Financial holding · equity / assets"), pct(filing.equity_assets_pct)]
        : [t("季度財務檢查", "Quarterly checks"), num(a.fscore, 0), "/ 9"],
      [t("集保股東人數", "TDCC holders"), num(h.total_shareholders, 0)],
      [t("千張以上持股比", "Holders with ≥1,000 lots"), pct(h.large_1000_ratio)],
      [t("集保資料日期", "TDCC date"), h.date || "—"],
    ], null, unavailable);
    if (a.reported_revenue) {
      fundamentals.append(el("p", t("營收年增率取自當月申報資料。缺少可核對的季度 EPS，未計算本益比情境價。",
        "Revenue growth comes from the monthly filing. Without verified quarterly EPS, the P/E scenario is unavailable."), "note"));
    }
    if (filing) {
      fundamentals.append(el("h3", t("公開資訊觀測站 · 合併財報", "MOPS · Consolidated filing") + " · " + filing.period));
      fundamentals.append(stats(el("dl"), [
        [t("單季基本 EPS", "Quarterly basic EPS"), num(filing.eps_quarter)],
        [t("累計基本 EPS", "YTD basic EPS"), num(filing.eps_ytd)],
      ]));
    }
    if (financial) {
      fundamentals.append(el("p", t(
        `上季權益占資產比 ${pct(filing.previous_equity_assets_pct)}。金控財報未列一般企業的毛利及流動比率，九項檢查不適用。此比率僅供比較，不計入評分。`,
        `Prior quarter equity / assets was ${pct(filing.previous_equity_assets_pct)}. The financial holding does not report industrial gross margin or current ratio. The nine checks do not apply. Equity / assets is unscored.`), "note"));
    } else if (a.fscore == null) {
      fundamentals.append(el("p", t("這期無法核對完整的九項財務檢查，未計分。缺項不算零分。",
        "A complete set of nine quarterly checks could not be verified. Missing checks are unscored."), "note"));
    }
    const q = a.closing_multiples;
    if (q) {
      fundamentals.append(el("h3", t("證交所收盤估值", "TWSE closing multiples") + " · " + r.date));
      fundamentals.append(stats(el("dl"), [
        [t("本益比", "P/E"), num(q.pe), "×"],
        [t("股價淨值比", "P/B"), num(q.pb), "×"],
        [t("殖利率", "Dividend yield"), pct(q.yield_pct)]
      ]));
      fundamentals.append(el("p", t("依證交所個股日報表核對收盤價。僅供比較，未納入原始評分。",
        "Matched to the TWSE daily close. These figures do not affect the original score."), "note"));
    }
    if (v) {
      fundamentals.append(el("h3", t("本益比情境", "P/E scenario")));
      fundamentals.append(el("p", t(
        `將 ${v.quarter} 累計獲利年化為每股 ${num(v.annualized_eps)} 元，套用假設本益比 ${num(v.assumed_pe, 1)} 倍，情境價為 ${num(v.price)} 元。`,
        `Annualized EPS of NT$${num(v.annualized_eps)} for ${v.quarter} at an assumed P/E of ${num(v.assumed_pe, 1)} gives NT$${num(v.price)}.`)));
      fundamentals.append(el("p", t(
        "依申報期限篩選資料。獲利與倍數假設對景氣循環股尤其敏感，情境價只用於研究，不作為目標價。",
        "Inputs use filing deadlines. Cyclical earnings and assumed multiples can change sharply. The scenario is separate from trade targets."), "note"));
    }
    if (r.demo && Number.isFinite(m.total_advance) && Number.isFinite(m.total_decline)) {
      part.append(el("p", t("漲跌家數合計上市與上櫃股票，排除平盤、無成交及無法比較者。",
        "Advances and declines cover TWSE and TPEx stocks. Flat, untraded and incomparable issues are excluded."), "note"));
    }
    get("marketPanel").replaceChildren(part, fundamentals);
  }

  function records(r) {
    const box = get("recordPanel");
    const sep = el("div", null, "dialog-head");
    const bars = r.chart.candlesticks;
    const download = el("button", t("匯出 CSV", "Export CSV"));
    download.onclick = csv;
    sep.append(el("h3", t(`日線行情 · ${bars.length} 筆`, `Daily bars · ${bars.length} rows`)), download);
    const scroll = el("div", null, "table");
    scroll.tabIndex = 0;
    const detail = table([t("交易日", "Session"), t("開盤", "Open"), t("最高", "High"), t("最低", "Low"),
      t("收盤", "Close"), t("成交股數", "Shares"), "MA 20", "MA 60", "MA 120", "RSI 14", "TAIEX"],
      bars.slice().reverse().map(b => [b.date, num(b.open), num(b.high), num(b.low), num(b.close),
        num(b.volume, 0), num(b.ma20), num(b.ma60), num(b.ma120), num(b.rsi, 1), num(b.taiex)]));
    scroll.append(detail);
    box.replaceChildren(sep, scroll);
  }

  function activateTab(button, focus = false) {
    for (const tab of panels) {
      const active = button === tab;
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      get(tab.getAttribute("aria-controls")).hidden = !active;
    }
    if (button.id === "records") records(selected);
    if (focus) button.focus({preventScroll: true});
  }

  function render() {
    const r = selected;
    quote(r);
    decision(r);
    factors(r);
    structure(r);
    market(r);
    if (!get("recordPanel").hidden) records(r);
    else get("recordPanel").replaceChildren();
    get("method").textContent = [
      t("資料範圍", "Coverage"),
      r.chart.candlesticks[0].date + " — " + r.date,
      t("台北時間", "Taipei time"),
      r.chart.price_basis === "post_split_units" ? t("分割後股數基準", "Post-split units") : t("原始價格", "Raw prices"),
      t("每張 1,000 股", "1,000 shares per lot"),
      t("「—」表示無可核對資料", "— means unverified or unavailable"),
    ].join("  ·  ");
    try {
      plot.show(r);
    } catch (error) {
      console.warn("Chart unavailable", error);
      get("plot").replaceChildren(el("p", t("圖表無法載入，請使用行情明細。", "Chart unavailable. Use the data table.")));
      get("layers").disabled = true;
      get("reset").disabled = true;
    }
    announce(`${r.code} ${r.name} · ${planStatus(r)} · ${r.date}`);
  }

  function select(r, keepFocus = false) {
    if (!r) return;
    selected = r;
    missing = false;
    try {
      const url = new URL(location.href);
      url.hash = r.code;
      if (url.searchParams.has("symbol")) url.searchParams.set("symbol", r.code);
      history.replaceState(null, "", url.toString());
    } catch { /* opaque local file */ }
    highlight(keepFocus);
    render();
  }

  function highlight(keepFocus = false) {
    const tape = get("tape");
    let active;
    for (const btn of tape.children) {
      const current = selected.code === btn.dataset.code;
      btn.setAttribute("aria-current", String(current));
      if (current) active = btn;
    }
    if (!active || !tape.clientWidth) return;
    const rect = active.getBoundingClientRect();
    const bounds = tape.getBoundingClientRect();
    if (rect.left < bounds.left || rect.right > bounds.right) {
      tape.scrollLeft += (rect.left + rect.right - bounds.left - bounds.right) / 2;
    }
    if (keepFocus) active.focus({preventScroll: true});
  }

  new ResizeObserver(() => highlight()).observe(get("tape"));

  function step(offset, keyboard = false) {
    if (rows.length < 2) return;
    select(rows[(byCode.get(selected.code) + offset + rows.length) % rows.length], keyboard);
  }

  function picker() {
    get("searchBox").value = "";
    search();
    get("switcher").showModal();
    get("searchBox").focus();
  }

  function save(name, blob) {
    const url = blob instanceof Blob ? URL.createObjectURL(blob) : blob;
    if (!url) return;
    const a = el("a");
    a.href = url;
    a.download = name;
    document.body.append(a);
    a.click();
    a.remove();
    if (blob instanceof Blob) setTimeout(() => URL.revokeObjectURL(url), 30000);
    announce(t("已準備檔案 ", "Prepared ") + name);
  }

  function filename() { return `QuantOS-${selected.code}-${selected.date}`; }

  function csv() {
    const fields = ["date", "open", "high", "low", "close", "volume", "ma20", "ma60", "ma120", "rsi", "taiex", "accumulation_distribution"];
    const header = "symbol,code,board,session,open_twd,high_twd,low_twd,close_twd,volume_shares,ma20,ma60,ma120,rsi14,taiex_points,ad_shares";
    const values = selected.chart.candlesticks.map(b =>
      [selected.code + selected.board, selected.code, selected.board, ...fields.map(k => b[k] ?? "")].join(","));
    save(filename() + ".csv", new Blob(["\ufeff" + [header, ...values, ""].join("\r\n")], {type: "text/csv;charset=utf-8"}));
  }

  function exportOptions() {
    const list = get("downloads");
    list.replaceChildren();
    const add = (label, note, fn) => {
      const button = el("button", label);
      button.append(el("small", note));
      button.onclick = () => {
        get("export").close();
        fn();
      };
      list.append(button);
    };
    add(t("完整離線報告 · HTML", "Offline report · HTML"), t("包含清單全部標的與圖表工具。", "All stocks and interactive charts."),
      () => {
        const view = `<html data-selected="${selected.code}" data-language="${doc.lang}" data-appearance="${doc.dataset.theme}"`;
        const copy = initial.replace(/<html(?: data-(?:selected|language|appearance)="[^"]*")*/, view);
        save("QuantOS-" + selected.date + ".html", new Blob([copy], {type: "text/html;charset=utf-8"}));
      });
    add(`${selected.code} · CSV`, t("全部日線、成交股數和技術指標，依日期由早至晚。", "Daily bars, share volume and indicators, oldest first."), csv);
    add(`${selected.code} · JSON`, t("研究依據、當日模擬權限與圖表資料。", "Research inputs, paper limits and chart observations."), () => {
      const copy = {...selected};
      delete copy.images;
      save(filename() + ".json", new Blob([JSON.stringify(copy, null, 2)], {type: "application/json"}));
    });
    if (!get("layers").disabled) add(t("目前圖表 · PNG", "Chart view · PNG"), t("保留目前視野與圖層。", "Keep the current viewport and overlays."),
      () => save(filename() + "-chart.png", plot.image()));
    const variant = selected.images[doc.dataset.theme === "ink" ? "dark" : "light"];
    if (variant) add(t("高解析度日線 · PNG", "High-resolution daily chart · PNG"), "2400 × 1350 px",
      () => save(filename() + "-daily.png", "data:image/png;base64," + variant));
    add(t("列印或另存 PDF", "Print or save PDF"), t("目前標的的圖表、決策與研究依據。", "Chart, decision and inputs for this stock."),
      () => window.print());
    get("export").showModal();
  }

  for (const btn of document.querySelectorAll(".dismiss")) btn.onclick = () => btn.closest("dialog").close();
  document.querySelectorAll("dialog").forEach(dialog => {
    dialog.addEventListener("click", e => {
      const r = dialog.getBoundingClientRect();
      if (e.target === dialog && (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)) dialog.close();
    });
  });
  get("theme").onclick = () => {
    theme(doc.dataset.theme !== "ink");
    stored("theme", doc.dataset.theme);
  };
  get("lang").onclick = () => {
    en = !en;
    stored("lang", t("zh-TW", "en"));
    if (liveRoute) {
      const url = new URL(location.href);
      url.searchParams.set("lang", t("zh-TW", "en"));
      history.replaceState(null, "", url.toString());
    }
    localize();
    list();
    render();
  };
  get("picker").onclick = picker;
  get("searchBox").oninput = search;
  get("searchBox").onkeydown = e => {
    const first = get("matches").querySelector("button");
    if (!first || e.isComposing) return;
    if (e.key === "Enter" || e.key === "ArrowDown") {
      e.preventDefault();
      e.stopPropagation();
      if (e.key === "Enter") first.click();
      else first.focus();
    }
  };
  get("prev").onclick = () => step(-1);
  get("next").onclick = () => step(1);
  get("save").onclick = exportOptions;
  let folded;
  window.addEventListener("beforeprint", () => {
    folded ??= [...document.querySelectorAll("#factorPanel details:not([open])")];
    for (const item of folded) item.open = true;
  });
  window.addEventListener("afterprint", () => {
    for (const item of folded || []) item.open = false;
    folded = null;
  });
  get("why").onclick = () => {
    activateTab(get("factors"), true);
    get("details").scrollIntoView({block: "start"});
  };
  panels.forEach((tab, index) => {
    tab.onclick = () => activateTab(tab);
    tab.onkeydown = e => {
      if (!["Home", "End", "ArrowLeft", "ArrowRight"].includes(e.key)) return;
      e.preventDefault();
      e.stopPropagation();
      const n = panels.length;
      const idx = e.key === "Home" ? 0 : e.key === "End" ? n - 1 : (index + (e.key === "ArrowRight" ? 1 : -1) + n) % n;
      activateTab(panels[idx], true);
    };
  });
  window.addEventListener("hashchange", () => {
    const r = rows.find(r => r.code === location.hash.slice(1));
    if (r) select(r);
    else if (/^#\d{4}$/.test(location.hash)) {
      missing = true;
      quote(selected);
    }
  });
  document.addEventListener("keydown", e => {
    if (e.isComposing || document.querySelector("dialog[open]") || get("graph").classList.contains("large")) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      picker();
    }
    if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
    if (e.target !== document.body && !get("tape").contains(e.target)) return;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      step(e.key === "ArrowLeft" ? -1 : 1, true);
    }
  });
  doc.dataset.theme = (doc.dataset.appearance || stored("theme")) === "ink" ? "ink" : "paper";
  localize();
  list();
  activateTab(panels[0]);
  render();
})();
