/* Two independent analyses. A changed input invalidates the previous numbers and both exports. */
(() => {
  "use strict";
  const basket = "2330,2317,2454,2382,2603";
  const factors = ["TAIEX", "0051-0050", "0052-0050"];
  const styles = ["RETURN_5D_PCT", "PREVIOUS_15D_PCT", "VOL_20D_ANN_PCT", "TAIEX_BETA", "VOLUME_5D_VS_15D"];
  const finite = Number.isFinite;
  const vector = (a,n) => Array.isArray(a) && a.length === n && a.every(finite);
  const date = v => typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v) &&
    Number.isFinite(Date.parse(v)) && new Date(v).toISOString().slice(0,10) === v;
  const ticker = v => typeof v === "string" && /^[0-9]{4,6}[A-Z]?$/.test(v);
  const total = a => a.reduce((sum,v) => sum + v,0);
  const near = (a,b) => finite(a) && finite(b) && Math.abs(a - b) <= 1e-7 * Math.max(1,Math.abs(b));
  const num = (v,d=2) => finite(v) ? (v || 0).toLocaleString("en-US",{
    minimumFractionDigits:d, maximumFractionDigits:d
  }) : "—";
  const pct = v => num(v) + "%";
  const signed = v => (v > 0 ? "+" : "") + num(v);
  const keyList = (row,keys) => keys.every(k => finite(row?.[k]));
  const datesMatch = (d,rows) => rows[0] === d.start && rows.at(-1) === d.end &&
    rows.every((v,i) => date(v) && (!i || v > rows[i-1]));

  function matchesPortfolio(d, query) {
    const requested = query.symbols.split(",").map(v => v.trim().toUpperCase().split(":"));
    const n = requested.length, k = query.model === "market" ? 1 : 3;
    const r = d?.risk_decomposition;
    if (!d?.available || d.status !== "success" || d.model !== query.model || d.sessions !== +query.days ||
        !["demo_csv","local_csv","local_cache"].includes(d.source) || !vector(d.weights,n) ||
        d.symbols?.length !== n || d.holdings?.length !== n || new Set(d.symbols).size !== n ||
        d.factors?.length !== k || d.observations?.length !== d.sessions ||
        !near(total(d.weights) + d.cash_weight,1) || !finite(d.cash_weight) || d.cash_weight < 0 ||
        !keyList(r,["total_volatility_pct","market_beta","active_risk_pct","factor_risk_pct",
                    "residual_risk_pct","daily_intercept_pct"]) ||
        !(r.total_volatility_pct > 0) || r.active_risk_pct < 0 || r.residual_risk_pct < 0 ||
        !near(r.factor_risk_pct + r.residual_risk_pct,100)) return false;
    if (!d.holdings.every((h,i) => {
      const [code,w] = requested[i];
      const allocation = w == null ? 1/n : w.trim().endsWith("%") ? Number.parseFloat(w)/100 : Number(w);
      return ticker(h.code) && h.code === code.trim().replace(/\.TWO?$/,"") && h.code === d.symbols[i] &&
        near(allocation,h.weight) && near(h.weight,d.weights[i]) && h.weight > 0 &&
        keyList(h,["annual_volatility_pct","market_beta","risk_contribution_pp","close_twd"]) &&
        h.close_twd > 0 && h.annual_volatility_pct > 0;
    }) || !near(total(d.holdings.map(h => h.risk_contribution_pp)),r.total_volatility_pct)) return false;
    const required = [...d.symbols,"TAIEX",...(k===3 ? ["0050","0051","0052"] : [])];
    if (!required.every(key => date(d.last_observations?.[key]) && d.last_observations[key] >= d.end) ||
        !d.factors.every((f,j) => f.name === factors[j] && finite(f.beta) &&
          finite(f.variance_share_pct) && f.variance_share_pct >= 0) ||
        !near(total(d.factors.map(f => f.variance_share_pct)),r.factor_risk_pct)) return false;
    if (!datesMatch(d,[d.start,...d.observations.map(o => o.end)])) return false;
    if (!d.observations.every((o,i,a) => o.start === (i ? a[i-1].end : d.start) &&
      vector(o.asset_pct,n) && vector(o.moves_pct,k) && finite(o.residual_pct) && finite(o.fitted_pct) &&
      near(o.portfolio_pct,o.fitted_pct + o.residual_pct) &&
      near(o.portfolio_pct,total(o.asset_pct.map((v,j) => v*d.weights[j]))) &&
      near(o.fitted_pct,r.daily_intercept_pct + total(o.moves_pct.map((v,j) => v*d.factors[j].beta))))) return false;
    // Check the summary against the actual export, even when the headline and
    // holding rows agree with each other but belong to a different window.
    const center = a => {
      const mean = total(a) / a.length;
      return a.map(x => x - mean);
    };
    const dot = (a,b) => total(a.map((x,i) => x*b[i]));
    const vol = a => Math.sqrt(dot(a,a) * 252 / (d.sessions - 1));
    const actual = center(d.observations.map(o => o.portfolio_pct));
    const market = center(d.observations.map(o => o.moves_pct[0]));
    const errors = d.observations.map(o => o.residual_pct);
    const beta = dot(actual,market) / dot(market,market);
    return near(vol(actual),r.total_volatility_pct) && near(beta,r.market_beta) &&
      near(vol(actual.map((v,i) => v - market[i])),r.active_risk_pct) &&
      near(100 * dot(errors,errors) / dot(actual,actual),r.residual_risk_pct);
  }

  function matchesUniverse(response, query) {
    const d = response?.data;
    return response?.status === "success" && response.available && d?.requested_size === +query.top_n &&
      ["demo_csv","exchange_reports"].includes(d.source) && d.dates?.length === 21 && datesMatch(d,d.dates) &&
      d.universe_size === Math.min(d.requested_size,d.eligible_count) && d.universe_size > 5 &&
      Number.isInteger(d.candidate_count) && d.candidate_count >= d.eligible_count &&
      d.universe_size === d.tickers.length && new Set(d.tickers).size === d.universe_size &&
      vector(d.evidence?.taiex,21) && finite(d.condition_number) && d.condition_number >= 1 &&
      d.tickers.every(code => ticker(code) && ["raw_values","gram_schmidt_scores","lowdin_scores"]
        .every(field => keyList(d[field]?.[code],styles)) && vector(d.evidence.equities[code]?.closes,21) &&
        vector(d.evidence.equities[code]?.shares,21)) &&
      styles.every((key,i) => key === d.factor_names[i] && d.vif_reports[i].factor_name === key &&
        finite(d.vif_reports[i].vif) && d.vif_reports[i].vif >= .999999 &&
        vector(d.raw_correlation_matrix[i],5) && near(d.raw_correlation_matrix[i][i],1) &&
        d.raw_correlation_matrix[i].every((v,j) => Math.abs(v) < 1.000001 && near(v,d.raw_correlation_matrix[j][i])));
  }

  function csv(d) {
    const header = ["start","end","portfolio_pct","fitted_pct","residual_pct","daily_intercept_pct",
      ...d.factors.map(f => f.name + "_pct"), ...d.factors.map(f => f.name + "_beta"),
      ...d.symbols.map(s => s + "_pct"), ...d.symbols.map(s => s + "_weight"),"cash_weight"];
    const rows = d.observations.map(o => [o.start,o.end,o.portfolio_pct,o.fitted_pct,o.residual_pct,
      d.risk_decomposition.daily_intercept_pct,...o.moves_pct,...d.factors.map(f => f.beta),
      ...o.asset_pct,...d.weights,d.cash_weight]);
    return [header,...rows].map(row => row.join(",")).join("\r\n") + "\r\n";
  }

  function el(tag,css="",text) {
    const item = document.createElement(tag);
    if (css) item.className = css;
    if (text !== undefined) item.textContent = text;
    return item;
  }
  const note = text => el("p","rk-note",text);
  function btn(label,action,css="") {
    const b = el("button",css,label);
    b.type = "button";
    b.addEventListener("click",action);
    return b;
  }
  function save(name,contents,mime) {
    const url = URL.createObjectURL(new Blob([contents],{type:mime}));
    const a = el("a");
    a.href = url;
    a.download = "quantos-" + name;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url),2000);
  }
  function section(title) {
    const box = el("div","rk-section");
    box.append(el("h4","",title));
    return box;
  }
  function select(name,options,initial) {
    const field = el("select");
    field.setAttribute("aria-label",name);
    options.forEach(([key,text]) => field.add(new Option(text,key)));
    field.value = initial;
    return field;
  }
  function stats(entries) {
    const row = el("dl","rk-stats");
    for (const [label,value,css] of entries) {
      const cell = el("div");
      cell.append(el("dt","",label),el("dd",css,value));
      row.append(cell);
    }
    return row;
  }
  function grid(title,headers,rows) {
    const wrap = el("div","rk-grid"), table = el("table");
    wrap.tabIndex = 0;
    wrap.setAttribute("role","region");
    wrap.setAttribute("aria-label",title);
    const head = table.createTHead().insertRow();
    for (const key of headers) {
      const th = el("th","",key);
      th.scope = "col";
      head.append(th);
    }
    const body = table.createTBody();
    rows.forEach(values => {
      const row = body.insertRow();
      values.forEach((v,j) => {
        const cell = el(j ? "td" : "th");
        if (!j) cell.scope = "row";
        cell.append(v);
        row.append(cell);
      });
    });
    wrap.append(table);
    return wrap;
  }

  function daily(d,t) {
    const rows = d.observations;
    const box = section(t("逐日核對","Daily check"));
    const keys = ["portfolio_pct","fitted_pct"];
    const labels = [t("投組","Portfolio"), t("擬合","Fitted"), t("殘差","Residual")];
    const names = el("div","rk-line rk-keys");
    names.append(el("span","rk-real",labels[0]),el("span","rk-fit",labels[1]));
    const max = Math.max(...rows.flatMap(row => keys.map(k => Math.abs(row[k]))));
    const extent = Math.max(.01,Math.ceil(max * 10) / 10);
    names.append(el("span","",t("縱軸 ±","Y ±") + pct(extent)));
    const width = 600, height = 130;
    const x = i => 4 + i * (width - 8) / (rows.length - 1);
    const y = v => height / 2 - v * (height / 2 - 5) / extent;
    const svg = (tag,attrs) => {
      const item = document.createElementNS("http://www.w3.org/2000/svg",tag);
      for (const [key,value] of Object.entries(attrs)) item.setAttribute(key,value);
      return item;
    };
    const plot = svg("svg",{viewBox:"0 0 600 130",preserveAspectRatio:"none","aria-hidden":"true"});
    plot.append(svg("line",{x1:0,x2:width,y1:y(0),y2:y(0),stroke:"#48607a","stroke-dasharray":"4 4"}));
    const cursor = svg("line",{y1:0,y2:height,stroke:"#ffda8a"});
    plot.append(cursor);
    const colors = ["#71ddec","#ffbc63"];
    const points = keys.map((field,j) => {
      const line = svg("polyline",{
        points:rows.map((o,i) => x(i) + "," + y(o[field])).join(" "),fill:"none",stroke:colors[j],
        "stroke-width":1.7,"vector-effect":"non-scaling-stroke","stroke-linejoin":"round",
        "stroke-dasharray":j ? "5 3" : "none"
      });
      const point = svg("circle",{fill:colors[j],r:4});
      plot.append(line,point);
      return point;
    });
    const slider = el("input");
    slider.type = "range";
    slider.min = 0;
    slider.max = rows.length - 1;
    slider.step = 1;
    slider.setAttribute("aria-label",t("選取報酬日期","Choose return date"));
    const summary = el("output","rk-day");
    const ends = el("div","rk-axis");
    ends.append(el("span","",rows[0].end),el("span","",rows.at(-1).end));
    function show(i) {
      const row = rows[i], at = x(i);
      slider.value = i;
      slider.setAttribute("aria-valuetext",row.end + " · " + signed(row.portfolio_pct) + "%");
      cursor.setAttribute("x1",at);
      cursor.setAttribute("x2",at);
      points.forEach((point,j) => {
        point.setAttribute("cx",at);
        point.setAttribute("cy",y(row[keys[j]]));
      });
      summary.replaceChildren(el("b","",row.end),...labels.map((label,j) =>
        el("span",["rk-real","rk-fit",""][j],label + " " + signed(row[keys[j] || "residual_pct"]) + "%")));
    }
    const largest = rows.reduce((best,row,i) =>
      Math.abs(row.residual_pct) > Math.abs(rows[best].residual_pct) ? i : best,0);
    names.append(btn(t("最大絕對殘差","Largest |residual|"),() => show(largest)));
    slider.oninput = () => show(+slider.value);
    plot.addEventListener("click",e => {
      const area = plot.getBoundingClientRect();
      show(Math.round(Math.max(0, Math.min(1,(e.clientX - area.left)/area.width)) * (rows.length-1)));
    });
    show(rows.length - 1);
    box.append(names,plot,slider,ends,summary);
    return box;
  }

  function portfolio(d,t) {
    const r = d.risk_decomposition, model = d.model === "spreads";
    const fragment = document.createDocumentFragment();
    const range = el("div","rk-line rk-stamp");
    range.append(el("b","",d.start + " → " + d.end),el("span","",d.sessions + t(" 筆報酬"," returns")),
      el("span","",d.source === "demo_csv" ? t("歷史示範","Frozen demo") :
        d.source === "local_csv" ? "CSV" : t("本機日線","Local closes")));
    const downloads = el("div","rk-line");
    const suffix = d.model + "-" + d.sessions + "-" + d.end;
    downloads.append(btn(t("逐日 CSV","Daily CSV"),() => save("daily-" + suffix + ".csv",csv(d),"text/csv")),
      btn(t("完整 JSON","Full JSON"),() => save("risk-" + suffix + ".json",JSON.stringify(d,null,2),"application/json")));
    range.append(downloads);
    const measures = stats([
      [t("年化波動率","Annual vol."),pct(r.total_volatility_pct),"rk-real"],
      [t("市場 β","Market β"),num(r.market_beta,3)],
      [t("追蹤誤差","Tracking error"),pct(r.active_risk_pct)],
      [t("現金","Cash"),pct(d.cash_weight*100)]
    ]);
    fragment.append(range,measures);
    const required = [...d.symbols,"TAIEX",...(model ? ["0050","0051","0052"] : [])];
    const dates = required.map(key => [key,d.last_observations[key]]);
    const bound = dates.filter(([,v]) => v === d.end).map(([k]) => k);
    if (bound.length < dates.length) {
      fragment.append(note(t("共同區間截至 ","The common window ends on ") + d.end +
        t("，受限於 "," due to ") + bound.join(", ") + t("。",".")));
    }
    const variance = section(t("變異分解","Sources of variance") + " · R² " + pct(r.factor_risk_pct));
    const entries = [...d.factors.map((f,i) => [
      [t("加權指數","TAIEX"),t("中型股 0051−0050","Mid-cap 0051−0050"),t("科技股 0052−0050","Tech 0052−0050")][i],
      f.variance_share_pct, num(f.beta,3)
    ]),[t("未解釋部分","Residual"),r.residual_risk_pct,"—"]];
    const shares = el("div","rk-shares");
    shares.setAttribute("aria-hidden","true");
    const items = entries.map(([label,v,b],i) => {
      const part = el("i","rk-part"+(i === entries.length-1 ? 3 : i));
      part.style.width = v + "%";
      shares.append(part);
      const title = el("span","rk-key",label);
      title.prepend(el("i",part.className));
      return [title,pct(v),b];
    });
    variance.append(shares,grid(t("變異分解","Variance decomposition"),
      [t("來源","Source"),t("變異占比","Share"),t("迴歸係數","Coefficient")],items));
    if (model) variance.append(el("b","rk-real",t("兩組 ETF 報酬差增加 ","ETF spreads add ") +
      num(r.factor_risk_pct - d.factors[0].variance_share_pct) + t(" 個百分點的解釋力"," pp to R²")),note(t(
      "先放入市場，再平均兩種加入順序的新增解釋力。係數採三因子共同迴歸，與上方單獨估計的市場 β 可能不同。",
      "Market enters first. The two ETF spreads share the incremental fit averaged across both orders. Joint coefficients may differ from standalone market β.")));
    variance.append(note(t(
      "殘差可能包含共同風險。這是歷史樣本內的估計，無法預測未來波動。",
      "Residuals can contain shared risk. In-sample estimates do not predict future volatility.")));
    const holdings = section(t("個股對年化波動的貢獻","Contributions to annual volatility"));
    holdings.append(grid(t("持股明細","Holdings"),[t("代號","Code"),t("權重","Weight"),"β",
      t("個股波動","Own vol."),t("貢獻 ‧ 百分點","Risk · pp")],d.holdings.map(h => [
      h.code,pct(h.weight*100),num(h.market_beta,3),pct(h.annual_volatility_pct),
      el("b",h.risk_contribution_pp < 0 ? "rk-real" : "",signed(h.risk_contribution_pp))
    ])),note(t("各項貢獻加總為 ","Contributions sum to ") + pct(r.total_volatility_pct) +
      t("。負值代表這段期間降低整體波動。"," before rounding. A negative value reduced portfolio risk over these dates.")));
    const methods = el("details","rk-help");
    methods.append(el("summary","",t("資料日期與估計方法","Dates and methodology")),
      note(t("採收盤價報酬，每日回到固定權重，現金報酬為零。未扣成本或另計現金股利。以樣本標準差乘 √252 年化，追蹤誤差採相對加權指數的日報酬差。","Close-to-close price returns with daily target weights and zero cash return. Excludes costs and cash dividends. Sample volatility and tracking error versus TAIEX use √252.")),
      note(t("含截距的最小平方法，日截距 ","Least squares with a daily intercept of ") +
        num(r.daily_intercept_pct,4) + t("%。CSV 報酬以百分點表示，權重用小數。","%. CSV returns are in percentage points and weights are fractions.")),
      grid(t("最新觀測日","Last observations"),[t("標的","Series"),t("最後收盤日","Last close")],dates));
    fragment.append(variance,holdings,daily(d,t),methods);
    return fragment;
  }

  function universe(d,t) {
    const result = document.createDocumentFragment();
    const names = [
      t("近 5 日報酬","Last 5d return"),t("此前 15 日報酬","Prior 15d return"),
      t("年化波動率","Annual volatility"),t("市場 β","Market β"),t("量比","Volume ratio")
    ];
    const keys = names.map((_,i) => String.fromCharCode(65 + i));
    const stamp = el("div","rk-line rk-stamp");
    stamp.append(el("b","",d.start + " → " + d.end),el("span","",d.source === "demo_csv"
      ? t("歷史示範","Frozen demo") : t("上市與上櫃日報","TWSE + TPEx reports")),
      btn(t("資料與計算 JSON","Evidence JSON"),() =>
        save("overlap-" + d.requested_size + "-" + d.end + ".json",JSON.stringify(d,null,2),"application/json")));
    const maxVif = Math.max(...d.vif_reports.map(v => v.vif));
    result.append(stamp,stats([
      [t("當日股票","Candidates"),num(d.candidate_count,0)],
      [t("符合資料條件","Eligible"),num(d.eligible_count,0)],
      [t("分析樣本","Selected"),String(d.universe_size)],
      [t("條件數 κ","Condition κ"),num(d.condition_number),d.condition_number >= 25 ? "rk-warn" : ""]
    ]),note(t(
      "取連續 21 日都有量價且報酬有變動的個股，依最近 20 日平均成交股數排序。量比為後 5 日相對前 15 日的日均成交股數。",
      "Stocks need 21 traded closes and nonconstant returns. Selection uses 20-day average shares traded. Volume ratio divides average shares in the last 5 sessions by the previous 15.")));
    const lead = el("p",maxVif >= 5 || d.condition_number >= 25 ? "rk-warn" : "rk-real",
      t("最高 VIF · ","Highest VIF · ") + names[d.vif_reports.findIndex(v => v.vif === maxVif)] + " " + num(maxVif) +
      (d.universe_size < 15 ? t(" · 樣本小，估計容易變動"," · Small sample, estimates are sensitive") : ""));
    const table = grid(t("因子重疊","Factor overlap"),[t("指標","Measure"),"VIF",t("重疊程度","Overlap")],
      d.vif_reports.map(({vif},i) => [
        keys[i] + " · " + names[i],el("b",vif >= 5 ? "rk-warn" : "",num(vif)),
        vif >= 10 ? t("高","High") : vif >= 5 ? t("中","Moderate") : t("低","Low")]));
    result.append(lead,table,note(t(
      "VIF 越高，這項指標越容易被其餘四項解釋。以 5 與 10 區分程度，相關矩陣條件數達 25 時另外標示。這些是診斷門檻。",
      "Higher VIF means greater overlap with the other four measures. VIF thresholds of 5 and 10 and a correlation condition number of 25 are diagnostic guides.")));
    const heat = section(t("正交化前的相關係數","Correlations before whitening"));
    heat.append(grid(t("相關矩陣","Correlation matrix"),["",...keys],d.raw_correlation_matrix.map((row,i) => [
      keys[i],...row.map((value,j) => {
        const item = el("span","rk-corr",num(value));
        item.title = names[i] + " × " + names[j];
        item.style.backgroundColor = i === j ? "#223146" :
          "rgba(" + (value >= 0 ? "46,169,193" : "230,145,67") + "," + Math.abs(value)*.48 + ")";
        return item;
      })
    ])),note(t("青色為正，橘色為負。數字為各股票間的皮爾森相關係數。","Teal indicates positive and amber negative Pearson correlation across stocks.")));
    const compare = section(t("比較個股指標","Compare stock measures") + " · " + d.universe_size + t(" 檔"," stocks"));
    const choice = select(t("轉換方法","Transformation"),[
      ["raw_values",t("原始觀測","Observed values")],["lowdin_scores",t("Löwdin 對稱正交","Löwdin symmetric")],
      ["gram_schmidt_scores",t("依序正交 A → E","Sequential A → E")]
    ],"raw_values");
    const content = el("div","rk-values");
    choice.onchange = () => {
      const field = choice.value, raw = field === "raw_values";
      const description = raw ? t("A 至 C 為百分比。D 為 β，E 為倍數。","A–C use percent. D is beta and E is a ratio.") :
        t("數值為標準化後的相對位置，無報酬單位。依序法保留先放入的指標，對稱法同時調整全部指標。",
          "Scores are unitless. Sequential whitening preserves earlier columns first. Symmetric whitening adjusts all columns together.");
      content.replaceChildren(note(description),grid(t("個股比較","Stock comparison"),[t("代號","Code"),...keys],
        d.tickers.map(code => [code,...styles.map((key,i) => {
          const v = d[field][code][key];
          return raw && i < 3 ? pct(v) : num(v);
        })])));
    };
    choice.onchange();
    compare.append(choice,content);
    result.append(heat,compare);
    return result;
  }

  function issue(payload,t,main,query) {
    const box = el("div","rk-issue");
    const code = payload?.reason;
    const msg = (zh,en) => box.append(note(t(zh,en)));
    if (!payload || payload.status !== "DATA_UNAVAILABLE") {
      msg("回應不完整或與輸入不符，請再試一次。","The response was incomplete or did not match the request. Please try again.");
    } else if (["INVALID_PORTFOLIO","INVALID_WEIGHTS"].includes(code)) {
      msg("輸入 1 到 24 個不重複的新台幣證券代號。若指定權重，每檔都須大於零且合計不超過 100%。",
        "Enter 1–24 distinct TWD instruments. Specify all positive weights totaling at most 100%, or use bare codes.");
    } else if (code === "PROXY_IN_PORTFOLIO") {
      msg("0050、0051、0052 也是這個模型的解釋變數。請移除它們，或改選市場模型。",
        "0050, 0051 and 0052 are used as proxies. Remove them or select the market model.");
    } else if (["UNIDENTIFIED_FACTORS","UNRECONCILED_VARIANCE","ASSET_VARIANCE_ZERO","BENCHMARK_VARIANCE_ZERO",
                "SINGULAR_FACTORS","CONSTANT_EXPOSURE","INVALID_CORRELATION","INVALID_VIF"].includes(code)) {
      msg("這組資料無法分離各項風險，請換一段期間或調整樣本。","These inputs cannot separate the effects. Change the window or sample.");
    } else if (payload.frozen) {
      msg("示範檔沒有足夠的共同交易日。請試用五檔範例，或縮短期間。","No complete window in the frozen files. Try the five-stock basket or fewer sessions.");
    } else if (main) {
      msg("每檔與加權指數都須涵蓋最近收盤日和前一段連續交易日。可在本機工作區更新行情，再重試。",
        "Each series and TAIEX must cover the latest close and all preceding sessions. Update local prices and try again.");
      const list = [...(payload.symbols || []),...(query.model === "spreads" ? ["0050","0051","0052"] : [])];
      if (list.length && list.every(ticker)) {
        const months = ({"20":3,"60":5,"120":8})[query.days];
        box.append(el("code","","quantos sync --type history --codes " + list.join(",") + " --months " + months + " --reuse-reports"),
          el("code","","quantos sync --type index --months " + months));
      }
    } else {
      msg("需要兩市場最近 21 個交易日的完整日報、加權指數與至少 6 檔有效股票。","Requires 21 recent sessions on both exchanges, the index and at least six eligible stocks.");
      box.append(el("code","","quantos sync --type sectors"));
    }
    if (Array.isArray(payload?.affected) && payload.affected.length && payload.affected.every(k => ticker(k) || k === "TAIEX")) {
      box.append(note(t("需核對 · ","Check · ") + payload.affected.join(", ")));
    }
    if (Number.isInteger(payload?.common_closes) && Number.isInteger(payload?.needed_closes)) {
      box.append(note(t("共同收盤日 ","Common closes ") + payload.common_closes + " / " + payload.needed_closes));
    }
    return box;
  }

  function mount(root,t,fit,inspect,current,invalidate) {
    const nav = el("div","rk-line rk-nav"), a = el("form","rk-form"), b = el("form","rk-form");
    const status = el("div","rk-status"), output = el("div","rk-output");
    const inputs = el("div","rk-line"), controls = el("div","rk-line");
    status.setAttribute("role","status");
    output.setAttribute("aria-live","off");
    const codes = el("input");
    codes.id = "barraSymbolsInput";
    codes.value = basket;
    codes.placeholder = "2330:30%,2603:10%";
    codes.autocomplete = "off";
    codes.maxLength = 640;
    codes.spellcheck = false;
    const label = el("label","",t("投組","Basket"));
    label.htmlFor = codes.id;
    const period = select(t("報酬筆數","Return window"),["20","60","120"].map(
      v => [v,v + t(" 日"," sessions")]),"60");
    const model = select(t("風險模型","Return model"),[
      ["market",t("加權指數","TAIEX")],["spreads",t("市場與 ETF 報酬差","Market + ETF spreads")]
    ],"market");
    const size = select(t("樣本上限","Sample limit"),["10","20","50","100"].map(
      v => [v,t("最多 ","Up to ") + v + t(" 檔"," stocks")]),"20");
    const action = el("button","rk-primary",t("計算","Analyze"));
    const compare = el("button","rk-primary",t("檢查重疊","Check overlap"));
    action.type = compare.type = "submit";
    let active = "barra", request = null, opened = false;
    function clear() {
      request = null;
      invalidate(active);
      output.replaceChildren();
      output.removeAttribute("data-ready");
      output.removeAttribute("aria-busy");
      status.classList.remove("rk-warn");
      status.textContent = "";
    }
    function setBasket(text) {
      codes.value = text;
      fit();
    }
    codes.oninput = () => {
      clear();
      status.textContent = t("投組已更改。按 Enter 重新計算。","Basket changed. Press Enter to update.");
    };
    period.onchange = model.onchange = fit;
    size.onchange = inspect;
    a.onsubmit = e => { e.preventDefault(); fit(); };
    b.onsubmit = e => { e.preventDefault(); inspect(); };
    inputs.append(label,codes,btn(t("目前標的","Current symbol"),() => setBasket(current())),
      btn(t("五檔等權","Five stocks"),() => setBasket(basket)));
    controls.append(period,model,action);
    a.append(inputs,controls,note(t(
      "逗號分隔即等權。輸入 2330:30%,2603:10% 會保留 60% 現金。只分析此處的投組。",
      "Comma-separated codes use equal weights. 2330:30%,2603:10% leaves 60% cash. Only the basket here is analyzed.")));
    const sample = el("div","rk-line");
    sample.append(size,compare);
    b.append(sample,note(t("以另一組市場樣本檢查五項量價指標。改變樣本上限可比較選樣影響。",
      "Check five price and volume measures in a separate market sample. Change the limit to see how selection affects the result.")));
    const risk = btn(t("投組波動","Portfolio risk"),() => open("barra"));
    const checks = btn(t("市場因子重疊","Market overlap"),() => open("ortho"));
    nav.append(risk,checks);
    root.replaceChildren(nav,a,b,status,output);
    function open(tab,load=true) {
      clear();
      active = tab;
      a.hidden = active !== "barra";
      b.hidden = active !== "ortho";
      risk.setAttribute("aria-pressed",String(!a.hidden));
      checks.setAttribute("aria-pressed",String(!b.hidden));
      if (load) (active === "barra" ? fit : inspect)();
    }
    function begin(key) {
      if (key !== active) open(key,false);
      clear();
      request = key === "barra" ? {symbols:codes.value.trim(),days:period.value,model:model.value} : {top_n:size.value};
      output.setAttribute("aria-busy","true");
      status.textContent = t("正在核對交易日…","Checking sessions…");
      return new URLSearchParams(request);
    }
    function paint(key,response) {
      if (key !== active || !request) return;
      const main = key === "barra";
      let content;
      try {
        if (main ? matchesPortfolio(response,request) : matchesUniverse(response,request)) {
          content = main ? portfolio(response,t) : universe(response.data,t);
        }
      } catch (err) {
        console.warn("[risk] " + err.name);
      }
      output.replaceChildren(content || issue(response,t,main,request));
      output.removeAttribute("aria-busy");
      if (content) output.dataset.ready = key;
      status.textContent = content ? "" : t("無法計算","Analysis unavailable");
      status.classList.toggle("rk-warn",!content);
    }
    open(active,false);
    function refresh({local=false}={}) {
      if (!opened && local && ticker(current())) codes.value = current();
      opened = true;
      open(active);
    }
    return {begin,paint,refresh};
  }
  window.QuantosRisk = Object.freeze({mount});
})();
