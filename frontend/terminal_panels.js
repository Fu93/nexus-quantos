    // ────────────────────────────────────────────────────────────────────────
    // Panel load contract
    // ────────────────────────────────────────────────────────────────────────
    // A panel may never show numbers belonging to a symbol other than the one on
    // its badge. Every symbol-scoped loader goes through loadSymbolPanel(), which
    // is the single place that decides what a failed or refused load looks like:
    //   1. HTTP error / 404 refusal / 200 DATA_UNAVAILABLE -> cover the pane with
    //      the reason (never leave the last successful paint readable);
    //   2. a response that arrives after the user switched symbol is discarded;
    //   3. fields listed in PANEL_RESET_FIELDS are reset before a fresh paint, so
    //      a payload that omits a field cannot inherit the previous symbol's value.
    // Panels that deliberately keep their content while a *load* is in flight
    // (chart canvas, order ticket draft) are listed in PANEL_KEEP with the reason.
    const PANEL_VIEWS = {
      chart: "chartContainer",
      heatmap: "heatmapContainer",
      footprint: "footprintView",
      grid: "gridContainer",
      whales: "panelWhalesView",
      chip: "panelChipView",
      tdcc: "panelTdccView",
      margin: "panelMarginView",
      recall: "recallView",
      cost: "panelCostView",
      map: "panelMapView",
      chain: "panelChainView",
      vpin: "panelVpinView",
      disp: "panelDispView",
      odd: "panelOddView",
      rev: "panelRevView",
      des: "panelDesView",
      fa: "panelFaView",
      mops: "panelMopsView",
      arb: "panelArbView",
      deriv: "panelDerivView",
      cb: "panelCbView",
      anr: "panelAnrView",
      port: "panelPortView",
      attr: "panelAttrView",
      barra: "panelBarraView",
      dsr: "panelDsrView",
      statarb: "panelStatArbView",
      etfarb: "panelEtfArbView"
    };

    // Two deliberate exceptions, documented here so they cannot drift silently:
    // - chart canvas retains its frame during a same-symbol refresh only.
    //   During a symbol change the previous frame and data fields are hidden.
    // - the EMS order ticket is a draft the user is typing into; it is not a
    //   symbol-data panel, so refreshAccountSummary/trailing stop clear only their
    //   own sub-results and never paint over the ticket.

    // Fields reset before every successful paint so an omitted key cannot keep a
    // previous symbol's number. Placeholder text is deliberately neutral.
    const PANEL_RESET_FIELDS = {
      port: ["portExpRet", "portExpVol", "portSharpe", "portHrpDiv", "portSolverBadge"],
      margin: ["marginMmrBadge", "marginCurrentPrice", "marginAvgCost", "marginPrice140",
        "marginPrice130", "marginPrice120", "marginSource", "marginAlignment", "marginPriceDate",
        "marginBalanceLots", "marginShortLots", "marginShortRatio", "marginSblLots", "marginAsOf",
        "marginDiff", "marginDiff3", "marginDiff5", "marginShortDiff", "marginShortDiff3", "marginShortDiff5",
        "marginSblDiff", "marginSblDiff3", "marginSblDiff5", "marginSblLimit", "marginNoteBox",
        "marginAvgPeriod", "marginPrincipal", "marginPerShareLabel"],
      cost: ["costPriceDate", "costWindowDates", "costWinnerRatioTxt", "costTrappedRatioTxt",
        "costAvgHolderCost", "costAvgHolderPnl", "costDecayDates", "costDecayedVwap", "costTurnover",
        "costDevPct", "costTdccBase", "costDecayModel", "costResonanceRange", "costReferences",
        "costMatchedReports", "costGroups"],
      fa: ["faQuarterBadge", "faPitEps", "faAnnualEps", "faTtmEps", "faFairValue", "faMarginSafety", "faPe", "faClose", "faNote", "faRange"],
      chain: ["chainScope", "chainThematicTags", "chainStockTitle", "chainTierBadge", "chainMoatBadge", "chainNodeDetail", "chainPipelineText"],
      anr: ["anrRatingBadge", "anrRatingText", "anrCoverageText", "anrUpsideBadge", "anrTargetMedian",
        "anrTargetRange", "anrSurpCategory", "anrSurpPct", "anrSurpScore", "anrForwardEps",
        "anrYoyReported", "anrNarrativeBox"],
      tdcc: ["tdccRegimeBadge", "tdccSamples", "tdccHolders", "tdccPeopleChange", "tdccLargePeople",
        "tdccAverage", "tdccWhaleRatio", "tdccMidRatio", "tdccRetailRatio", "tdccCompare", "tdccInventory"],
      rev: ["peadStatusBadge"],
      chip: ["chipStatusBanner", "chipReports", "chipMatchText", "chipCoverageReason", "chipHudScore", "chipHudGrade", "chipHudConc", "chipHudBreadth", "chipHudCost"],
      des: ["desSymbolTitle", "desSectorBadge", "desMarketBadge", "desSharesOut",
        "desClose", "desMcapTwd", "desAnnualEps", "desRevenueSources", "des52wLow", "des52wPos", "des52wHigh",
        "desPeVal", "desPbVal", "desDivYield", "desRoeVal", "desWhaleRatio",
        "desTotalShareholders", "desBusinessSummary"],
      chart: ["chartAsOf", "chartQuotePrice", "chartQuoteChange", "chartQuoteVol"],
      map: ["breadthAdrVal", "breadthRegimeTag", "breadthRiskMul", "totalAdvCount", "totalDecCount", "limitUpCount", "limitDownCount", "tsmcChgVal", "tsmcCamoTag", "tsmcCamoStatusText", "breadthNarrativeBanner", "sectorScope"],
      whales: ["whalesVerdictBanner", "whalesSignalPills", "whalesInstitutionalNet", "whalesCoverage",
        "whalesTdccRatio", "whalesTdccDate", "whalesRetailRatio", "whales1wDiff", "whalesMmrPct",
        "whalesMmrStatus", "whalesWinnerRatio", "whalesDecayedCost", "whalesNetLots", "whalesRange",
        "whalesPairStatus", "whalesLeaders", "whalesPairMethod", "whalesDaily", "whalesWeightedClose",
        "whalesWinRateSummary", "whalesEvents", "whalesEventMethod", "whalesGbaHq", "whalesGbaList",
        "whalesCbCount", "whalesCbList"],
      disp: ["dispTitle", "dispLevelBadge", "dispIntervalVal", "dispDaysTag", "dispBanner",
        "dispEndDateVal", "dispAdv", "dispShare", "dispSummary", "dispPriceDate"],
      odd: ["oddPricesVal", "oddGrossSpreadVal", "oddFrictionVal", "oddArbSignalBadge",
        "oddNetProfitVal", "oddActionText", "oddSource", "oddBanner"],
      statarb: ["statarbTimeBadge", "statarbTotalPairs", "statarbCointCount", "statarbActiveSignals",
        "statarbAvgHalfLife"],
    };

    // Table bodies reset before paint / on failure (placeholder row instead of
    // rows that belong to the previous symbol).
    const PANEL_RESET_TABLES = {
      port: { id: "portWeightsTableBody", colspan: 5, get message() { return deskText("尚未完成配置試算"); } },
      disp: { id: "dispTableBody", colspan: 4, message: "—" },
      etfarb: { id: "etfTableBody", colspan: 6, message: "—" },
      chip: { id: "chipTableBody", colspan: 5, get message() { return deskText("尚無分點買賣明細"); } },
      rev: { id: "revTableBody", colspan: 6, get message() { return deskText("尚無月營收紀錄"); } },
      fa: { id: "riverTableBody", colspan: 4, get message() { return deskText("-- 無可用本益比區間 --"); } },
      tdcc: { id: "tdccTableBody", colspan: 6, get message() { return deskText("-- TDCC 資料不可用 --"); } },
      map: { id: "sectorHeatmapTableBody", colspan: 7, get message() { return deskText("產業分析暫無可用報價"); } },
      chain: { id: "chainPeersTableBody", colspan: 5, get message() { return deskText("-- 同業資料不可用 --"); } },
      anr: { id: "anrValuationTableBody", colspan: 5, get message() { return deskText("-- 估值資料不可用 --"); } }
    };

    const panelLoadSeq = Object.create(null);

    function panelView(panel) {
      return document.getElementById(PANEL_VIEWS[panel] || "");
    }

    function resetPanelFields(panel) {
      if (panel === "des") {
        document.getElementById("desThemes").hidden = true;
        const source = document.getElementById("desValuationSource");
        source.hidden = true;
        source.removeAttribute("href");
        source.textContent = "";
        document.getElementById("desLaterIndustry").hidden = true;
        document.getElementById("desLaterIndustry").textContent = "";
        document.getElementById("desQuality").textContent = "";
        document.getElementById("desQuality").hidden = true;
        document.getElementById("desRoeLabel").textContent = ticketText("股東權益報酬率 (ROE)", "Return on equity");
        document.getElementById("des52wBar").style.width = "0%";
      }
      if (panel === "port") {
        const help = document.getElementById("portHrpClusterBar");
        help.textContent = "";
        help.style.display = "none";
      }
      if (panel === "rev") {
        document.getElementById("revReports")?.replaceChildren();
        const scoring = document.getElementById("revScoring");
        if (scoring) scoring.style.display = "flex";
        const table = document.getElementById("revTableBody")?.closest?.("table");
        if (table) table.hidden = false;
      }
      if (panel === "chart") {
        document.getElementById("tile1").removeAttribute("data-reports");
        document.getElementById("chartReports").replaceChildren();
      }
      if (panel === "chain") {
        document.getElementById("chainComparison").replaceChildren();
        document.getElementById("chainPipeline").hidden = true;
      }
      if (panel === "map") {
        document.getElementById("breadthOverview").hidden = true;
        document.getElementById("breadthBoardRows").textContent = "";
        document.getElementById("sectorViewChoice").hidden = true;
        ["breadthBarAdv", "breadthBarDec"].forEach(id => { document.getElementById(id).style.width = "0%"; });
      }
      if (panel === "cost") document.getElementById("costDistribution")?.replaceChildren();
      if (panel === "cb") document.getElementById("cbResearch")?.replaceChildren();
      if (panel === "vpin") window.QuantosVolume?.clear(document.getElementById("activityPanel"));
      if (panel === "heatmap" || panel === "footprint") {
        window.QuantosVolume?.clear(document.getElementById(panel + "View"));
      }
      if (panel === "disp") dispAverageLots = null;
      if (panel === "tdcc" && typeof resetTdcc === "function") resetTdcc();
      if (panel === "margin" && typeof resetMarginScenario === "function") resetMarginScenario();
      (PANEL_RESET_FIELDS[panel] || []).forEach((id) => {
        const el = document.getElementById(id);
        if (el) el.textContent = "--";
      });
      const table = PANEL_RESET_TABLES[panel];
      if (table) {
        const tbody = document.getElementById(table.id);
        if (tbody) {
          tbody.innerHTML = `<tr><td colspan="${table.colspan}" style="text-align:center;color:var(--text-muted);">${table.message}</td></tr>`;
        }
      }
    }

    function clearPanelUnavailable(panel) {
      const view = panelView(panel);
      if (!view) return;
      view.querySelectorAll(`:scope > .panel-unavailable[data-panel-key="${panel}"]`).forEach((el) => el.remove());
      if (!view.querySelector(":scope > .panel-unavailable")) view.removeAttribute("data-panel-state");
    }

    function showPanelUnavailable(panel, sym, reason, detail) {
      const view = panelView(panel);
      if (!view) return;
      view.style.position = "relative";
      view.querySelectorAll(`:scope > .panel-unavailable[data-panel-key="${panel}"]`).forEach((el) => el.remove());
      const box = document.createElement("div");
      box.className = "panel-unavailable";
      box.setAttribute("role", "status");
      box.setAttribute("data-panel-key", panel);
      const tag = String(reason || "DATA_UNAVAILABLE");
      const _esc = (typeof escapeHtml === "function")
        ? escapeHtml
        : (v) => String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
      box.innerHTML = `<div class="pu-title">${deskText`${_esc(sym)} 的 ${_esc(panel.toUpperCase())} 面板未載入`}</div>`
        + `<details class="pu-detail"><summary>${deskText("技術詳情")}</summary>${_esc(tag)} · ${_esc(String(detail || ""))}</details>`
        + `<div class="pu-foot">${deskText("請確認代號與資料日期後重新載入。")}</div>`;
      view.appendChild(box);
      view.setAttribute("data-panel-state", "unavailable");
    }

    // Fetch + refusal normalization. Throws an error carrying reason/detail so
    // loadSymbolPanel() can render the same message for HTTP and payload refusals.
    async function panelJson(url, init, { keepUnavailable = false } = {}) {
      let res;
      try {
        res = await fetch(url, init);
      } catch (err) {
        const e = new Error(err && err.message ? err.message : "NETWORK_ERROR");
        e.reason = "NETWORK_ERROR";
        e.detail = e.message;
        e.expected = false;
        throw e;
      }
      let payload = null;
      try { payload = await res.json(); } catch (parseErr) { payload = null; }
      if (!res.ok) {
        const e = new Error((payload && (payload.detail || payload.reason)) || `HTTP ${res.status}`);
        e.reason = (payload && payload.reason) || (res.status === 404 ? "SYMBOL_NOT_IDENTIFIED" : `HTTP_${res.status}`);
        e.detail = (payload && (payload.detail || payload.reason)) || `HTTP ${res.status}`;
        e.expected = true;
        throw e;
      }
      if (!keepUnavailable && payload && (payload.status === "DATA_UNAVAILABLE" || payload.available === false)) {
        const e = new Error(payload.detail || payload.reason || "DATA_UNAVAILABLE");
        e.reason = payload.reason || "DATA_UNAVAILABLE";
        e.detail = payload.detail || payload.reason || "DATA_UNAVAILABLE";
        e.expected = true;
        throw e;
      }
      return payload;
    }

    async function loadSymbolPanel(panel, sym, fetchData, paint, opts = {}) {
      const seq = (panelLoadSeq[panel] = (panelLoadSeq[panel] || 0) + 1);
      const view = !opts.global && panelView(panel);
      const key = panel + "/" + seq;
      const stale = () => seq !== panelLoadSeq[panel] || (!opts.global && sym !== currentSymbol)
        || (view && view.getAttribute("data-panel-request") !== key);
      if (view) {
        // Keep the request tied to this panel across navigation and symbol changes.
        view.setAttribute("data-panel-request", key);
        if (view.getAttribute("data-panel-symbol") !== sym) {
          view.setAttribute("data-loading-symbol", sym);
          view.setAttribute("aria-busy", "true");
          resetPanelFields(panel);
        }
      }
      const finish = () => {
        if (!view || stale()) return;
        view.setAttribute("data-panel-symbol", sym);
        view.removeAttribute("data-loading-symbol");
        view.removeAttribute("aria-busy");
      };
      // Index is a valid subject for charts, not for company analytics. Refusing
      // locally keeps the console free of the 404s the backend must still return
      // to non-browser callers (and is the same reason the payload documents).
      if (!opts.global && opts.equity !== false && currentInstrumentKind === "INDEX") {
        resetPanelFields(panel);
        finish();
        showPanelUnavailable(
          panel, sym, "SYMBOL_NOT_EQUITY",
          deskText`代號 '${sym}' 是市場指數，不是個股/ETF/特別股；指數沒有營收、融資餘額或公司簡介，不能作為公司分析的主體。請改用指數走勢端點。`
        );
        return null;
      }
      try {
        const data = await fetchData();
        if (stale()) return null;
        resetPanelFields(panel);
        paint(data, sym);
        clearPanelUnavailable(panel);
        return data;
      } catch (e) {
        if (stale()) return null;
        resetPanelFields(panel);
        if (opts.silentOverlay) {
          // Canvas panels replace their own content with a message; the shared
          // reason is handed to them so the wording stays consistent.
          if (typeof opts.onFailure === "function") {
            opts.onFailure((e && e.reason) || "DATA_UNAVAILABLE", (e && (e.detail || e.message)) || "", sym);
          }
        } else {
          showPanelUnavailable(panel, sym, (e && e.reason) || "DATA_UNAVAILABLE", (e && (e.detail || e.message)) || "");
        }
        if (!(e && e.expected)) console.warn(`[panel:${panel}] ${sym} load failed: ${(e && e.message) || e}`);
        return null;
      } finally {
        finish();
      }
    }
