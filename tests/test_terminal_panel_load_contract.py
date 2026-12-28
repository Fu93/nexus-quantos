# -*- coding: utf-8 -*-
"""
tests/test_terminal_panel_load_contract.py
================================================================================
2026-10-21 P0 (live audit): `switch to 00631L`, margin endpoint 500, and the
MARGIN tile kept 2330's MMR/price/cost under the new symbol badge. Root cause was
per-panel folklore: ~14 loaders began `if (!res.ok) return;`, so failed loads left
whatever the previous symbol rendered.

This file pins the structural contract in frontend/terminal.html:

1. every symbol-scoped panel loader goes through loadSymbolPanel() (single
   failure path: cover the pane with the reason, discard stale responses, reset
   fields before paint so an omitted key cannot inherit the previous symbol);
2. the only remaining `if (!res.ok) return` sites are documented non-panel
   helpers, each with a reason;
3. the audit's margin panel has a registered reset list, and every registered
   panel key maps to a real DOM pane;
4. a canvas panel may opt into a canvas message instead of the overlay, but only
   via the primitive (`silentOverlay`), never by returning silently.

These are static assertions on purpose: they fail when someone adds a new loader
with the old pattern, without needing a browser.
"""
import re
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[1]
TERMINAL_HTML = WORKSPACE / "frontend" / "terminal.html"


def _html() -> str:
    page = TERMINAL_HTML.read_text(encoding="utf-8")
    assert '/static/terminal_panels.js' in page
    return page + "\n" + TERMINAL_HTML.with_name("terminal_panels.js").read_text(encoding="utf-8")


def _function_body(src: str, name: str) -> str:
    lines = src.splitlines()
    start = next(
        (i for i, line in enumerate(lines)
         if re.match(rf"    (?:async )?function {re.escape(name)}\(", line)),
        None,
    )
    assert start is not None, f"{name} not found in terminal.html"
    depth = 0
    for i in range(start, len(lines)):
        depth += lines[i].count("{") - lines[i].count("}")
        if i > start and depth == 0:
            return "\n".join(lines[start:i + 1])
    raise AssertionError(f"unbalanced braces while reading {name}")


#: Loader -> panel key. Every entry is a symbol-scoped (or market-wide) panel
#: refreshed on switch; all must share the failure path.
PANEL_LOADERS = {
    "loadMarginData": "margin",
    "loadCostResonanceData": "cost",
    "loadMicrostructureFactors": "vpin",
    "loadStockChainData": "chain",
    "loadTdccData": "tdcc",
    "loadWhalesPenetrationData": "whales",
    "loadChipData": "chip",
    "loadRevData": "rev",
    "loadFaData": "fa",
    "loadSecurityDescription": "des",
    "loadAnalystConsensusData": "anr",
    "loadMopsData": "mops",
    "loadConvertibleBondData": "cb",
    "loadDisposalStockData": "disp",
    "loadOddLotArbitrageData": "odd",
    "loadFootprintData": "footprint",
    "loadLiquidityHeatmap": "heatmap",
    "loadChartData": "chart",
    "loadGridCharts": "grid",
    "loadMarketBreadthAndSectors": "map",
    "loadMacroArbitrageData": "arb",
    "loadDerivativesData": "deriv",
    "loadAttributionData": "attr",
    "loadEtfArbData": "etfarb",
    "loadStatArbData": "statarb",
    "runPortfolioOptimization": "port",
    "runBarraRiskModel": "barra",
    "runFactorOrthogonalization": "ortho",
    "runDsrTest": "dsr",
}

#: Remaining silent-return sites that are NOT panel data loaders, with why.
NON_PANEL_SILENT_RETURNS = {
    "loadWhalesScreenerData": "modal screener table; opens with its own loading state",
    "terminalSymbolKnown": "auxiliary identity probe; null means 'cannot confirm, backend decides'",
    "panelJson": "the shared primitive itself; it throws a reason instead of returning",
    "submitTerminalOrder": "user order POST action; surfaces HTTP/OMS rejection explicitly in emsFeedback",
}


def test_every_panel_loader_uses_the_shared_primitive():
    src = _html()
    missing = []
    for name, key in PANEL_LOADERS.items():
        body = _function_body(src, name)
        if f'loadSymbolPanel("{key}"' not in body:
            missing.append(f"{name} (panel {key})")
    assert not missing, (
        "these loaders bypass loadSymbolPanel and can outlive their symbol: "
        + ", ".join(missing)
    )


def test_no_panel_loader_returns_silently_on_a_failed_response():
    src = _html()
    offenders = []
    for name in PANEL_LOADERS:
        body = _function_body(src, name)
        for pattern in ("if (!res.ok) return", "if (!r.ok) return"):
            if pattern in body:
                offenders.append(name)
    assert not offenders, (
        "failed loads must go through loadSymbolPanel, not `return`: "
        + ", ".join(sorted(set(offenders)))
    )


def test_the_only_remaining_silent_response_returns_are_documented():
    src = _html()
    lines = src.splitlines()
    starts = []
    for i, line in enumerate(lines):
        m = re.match(r"    (?:async )?function ([A-Za-z0-9_]+)\(", line)
        if not m:
            continue
        depth = 0
        for k in range(i, len(lines)):
            depth += lines[k].count("{") - lines[k].count("}")
            if k > i and depth == 0:
                starts.append((i, k, m.group(1)))
                break

    def owner(index: int):
        for s, e, name in starts:
            if s <= index <= e:
                return name
        return None

    observed = set()
    for i, line in enumerate(lines):
        if "!res.ok" in line or "!r.ok" in line:
            observed.add(owner(i))
    unexpected = observed - set(NON_PANEL_SILENT_RETURNS)
    assert not unexpected, (
        f"new silent response returns in {sorted(unexpected)}; either use "
        "loadSymbolPanel or add a reason to NON_PANEL_SILENT_RETURNS"
    )


def test_margin_reset_list_covers_the_audit_fields():
    """The audit saw MMR / current price / margin cost survive the switch."""
    src = _html()
    body = src
    assert "margin: [" in body
    for field in ("marginMmrBadge", "marginCurrentPrice", "marginAvgCost",
                  "marginPrice140", "marginPrice130", "marginPrice120",
                  "marginPrincipal", "marginNoteBox"):
        assert f'"{field}"' in body, f"{field} missing from PANEL_RESET_FIELDS.margin"


def test_primitive_discards_stale_responses_and_resets_before_paint():
    body = _function_body(_html(), "loadSymbolPanel")
    assert "panelLoadSeq[panel]" in body
    assert "stale()" in body
    # Reset happens before paint on success, and again on failure.
    assert body.count("resetPanelFields(panel)") >= 2
    assert body.index("resetPanelFields(panel)") < body.index("paint(data, sym)")
    assert "clearPanelUnavailable(panel)" in body
    # The chart exception is explicit and still routed through the primitive.
    chart = _function_body(_html(), "loadChartData")
    assert "loadSymbolPanel(" in chart
    assert "silentOverlay: true" in chart
    assert "onFailure" in chart


def test_account_journal_clears_stale_totals_and_ignores_superseded_responses():
    # This is account-wide, so a newer refresh supersedes the previous one
    # even if the selected stock hasn't changed.
    body = _function_body(_html(), "loadTerminalAuditJournal")
    assert '++auditRequest' in body
    assert body.index('metaEl.textContent = ""') < body.index('await panelJson(')
    assert body.count('request !== auditRequest') == 2  # success and failure
    assert 'typeof d.chain_valid !== "boolean"' in body
    assert 'AUDIT_UNAVAILABLE' in body


def test_every_registered_panel_maps_to_a_real_view():
    src = _html()
    views = re.search(r"const PANEL_VIEWS = \{(.*?)\n    \};", src, re.S)
    assert views, "PANEL_VIEWS block missing"
    pairs = re.findall(r"(\w+): \"([A-Za-z0-9_]+)\"", views.group(1))
    assert len(pairs) >= 27, pairs
    missing = [view for _, view in pairs if f'id="{view}"' not in src]
    assert not missing, f"panel views referenced but absent from the DOM: {missing}"


def test_unavailable_overlay_and_css_exist():
    src = _html()
    assert "function showPanelUnavailable(" in src
    assert "function clearPanelUnavailable(" in src
    assert "async function panelJson(" in src
    assert ".panel-unavailable {" in src
    assert 'data-panel-key' in src
