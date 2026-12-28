# -*- coding: utf-8 -*-
"""
tests/test_terminal_index_subject_gate.py
================================================================================
P0 (live audit): TWII/TAIEX were admitted to every equity endpoint because the
symbol gate returned Security(kind="INDEX") and callers ignored kind. Live:
  /api/terminal/analyst_consensus/TWII -> 200 actual_revenue 0.0, "IN_LINE",
                                           rating 中立持有
  /api/terminal/margin_profile/TWII    -> 200 full ladder at MMR 203.1%
  /api/terminal/description/TWII       -> 200 invented business summary
while /api/terminal/securities/resolve/TWII returned 404 — the same alias list
behaving differently in two places.

Contract pinned here:
1. An index is a valid *identity* (resolve/search return it with kind=INDEX).
2. An index is a valid *subject* only for the two chart routes that actually
   render an index; every other gated route refuses it as SYMBOL_NOT_EQUITY.
3. Policy is per route template, not one global allow-list: the inventory test
   walks every {code}/{symbol} template in the app and asserts the classification.
4. Refusal payloads carry no computed fields (no rating, revenue, ladder).
"""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import app
from api.services.terminal_symbol_guard import (
    INDEX_ALLOWED_PATH_TEMPLATES,
    NON_EQUITY_ALIASES,
    SYMBOL_NOT_EQUITY,
    SymbolNotIdentified,
    require_terminal_symbol_from_path,
)

client = TestClient(app)

#: The only routes where an index is a legitimate analysis subject.
EXPECTED_INDEX_SUBJECTS = {
    "/api/terminal/chart/{code}",
    "/api/terminal/chart_data/{code}",
}

#: The audit's three equity-analytics endpoints.
AUDIT_EQUITY_ENDPOINTS = (
    "/api/terminal/analyst_consensus/{code}",
    "/api/terminal/margin_profile/{code}",
    "/api/terminal/description/{code}",
)

#: Refusal must not look like a computed result.
FABRICATION_KEYS = (
    "actual_revenue", "surprise_category", "rating", "rating_consensus",
    "mmr_pct", "ladder", "margin_cost", "business_summary", "fair_base",
)


def _symbol_templates():
    return sorted(
        path for path in app.openapi()["paths"]
        if path.startswith("/api/terminal")
        and ("{code}" in path or "{symbol}" in path)
    )


def _fake_request(template: str):
    path = template.replace("{code}", "TWII").replace("{symbol}", "TWII")
    return SimpleNamespace(
        path_params={"code": "TWII"} if "{code}" in template else {"symbol": "TWII"},
        scope={"route": SimpleNamespace(path=template)},
        url=SimpleNamespace(path=path),
        headers={},
    )


def test_index_subject_allow_list_is_exactly_the_chart_routes():
    assert INDEX_ALLOWED_PATH_TEMPLATES == EXPECTED_INDEX_SUBJECTS
    inventory = set(_symbol_templates())
    assert INDEX_ALLOWED_PATH_TEMPLATES <= inventory, (
        "index-allowed templates missing from the app inventory: "
        f"{sorted(INDEX_ALLOWED_PATH_TEMPLATES - inventory)}"
    )


@pytest.mark.parametrize("template", _symbol_templates())
def test_every_symbol_route_classifies_index_per_template(template):
    """Per-route policy, not one global allow-list: every template is asserted."""
    req = _fake_request(template)
    if template in EXPECTED_INDEX_SUBJECTS:
        asyncio.run(require_terminal_symbol_from_path(req))  # index passes
        return
    with pytest.raises(SymbolNotIdentified) as exc:
        asyncio.run(require_terminal_symbol_from_path(req))
    assert exc.value.reason == SYMBOL_NOT_EQUITY, template


@pytest.mark.parametrize("symbol", ["TWII", "TAIEX"])
@pytest.mark.parametrize("template", AUDIT_EQUITY_ENDPOINTS)
def test_audit_endpoints_refuse_index(symbol, template):
    r = client.get(template.format(code=symbol))
    assert r.status_code == 404, r.text
    body = r.json()
    assert body["status"] == "not_found"
    assert body["available"] is False
    assert body["reason"] == SYMBOL_NOT_EQUITY
    assert body["code"] == symbol
    for key in FABRICATION_KEYS:
        assert key not in body, f"{template} refusal leaked {key}"


@pytest.mark.parametrize("symbol", ["TWII", "TAIEX"])
def test_other_equity_panels_refuse_index_too(symbol):
    """Representative non-audit equity endpoints must share the same rule."""
    for path in (
        f"/api/terminal/financials_pit/{symbol}",
        f"/api/terminal/revenue_radar/{symbol}",
        f"/api/terminal/chip_details/{symbol}",
        f"/api/terminal/whales_penetration/{symbol}",
    ):
        r = client.get(path)
        assert r.status_code == 404, (path, r.text)
        assert r.json()["reason"] == SYMBOL_NOT_EQUITY, path


@pytest.mark.parametrize("symbol", ["TWII", "TAIEX", "^TWII"])
def test_index_chart_routes_still_work(symbol, observed_terminal_prices):
    """Index-bearing chart panels keep working, and aliases canonicalize to TWII."""
    r = client.get(f"/api/terminal/chart_data/{symbol}?days=30")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("code") == "TWII"
    candles = (body.get("daily") or {}).get("candles") or []
    assert len(candles) > 0, "index chart returned no candles"
    assert candles[-1]["close"] == 39520.69
    assert body["price_unit"] == "points" and body["volume_unit"] is None
    assert candles[-1]["volume"] is None and body["daily"]["cvd"] == []
    assert body["trade_plan"] is None and not body["anchors"] and not body["smc"]["profile"]

    assert client.get(f"/api/terminal/chart/{symbol}").status_code == 200


def test_avwap_body_cannot_use_an_index():
    r = client.post("/api/terminal/calc_avwap", json={"code": "TWII"})
    assert r.status_code == 404, r.text
    assert r.json()["reason"] == SYMBOL_NOT_EQUITY


def test_resolve_and_search_agree_with_the_gate_alias_set():
    for symbol in ("TWII", "TAIEX", "^TWII"):
        r = client.get(f"/api/terminal/securities/resolve/{symbol}")
        assert r.status_code == 200, (symbol, r.text)
        sec = r.json()["security"]
        assert sec["code"] == "TWII"
        assert sec["kind"] == "INDEX"
        assert sec["name"] == "TAIEX"

    search = client.get("/api/terminal/securities/search", params={"q": "TWII"}).json()
    assert search["count"] >= 1
    assert search["results"][0]["code"] == "TWII"
    assert search["results"][0]["kind"] == "INDEX"

    # Unknown identities still fail, with the standard refusal payload.
    r = client.get("/api/terminal/securities/resolve/9999")
    assert r.status_code == 404
    assert r.json()["reason"] == "SYMBOL_NOT_IDENTIFIED"


def test_equities_still_pass_the_same_routes(observed_terminal_prices):
    """The index refusal must not become an all-symbol refusal."""
    for path in (
        "/api/terminal/analyst_consensus/2330",
        "/api/terminal/margin_profile/2330",
        "/api/terminal/description/2330",
        "/api/terminal/chart_data/2330?days=30",
    ):
        r = client.get(path)
        assert r.status_code == 200, (path, r.text)
    body = client.get("/api/terminal/analyst_consensus/2330").json()
    assert body.get("status") == "success"
    assert "rating" in body or "consensus" in body


def test_alias_map_has_one_canonical_code():
    assert NON_EQUITY_ALIASES["TWII"][2] == "TWII"
    assert NON_EQUITY_ALIASES["TAIEX"][2] == "TWII"
    assert NON_EQUITY_ALIASES["^TWII"][2] == "TWII"


@pytest.mark.parametrize("symbol", ["^TWII", "TAIEX", "TWII", "TWOII"])
def test_index_never_requests_company_financials(monkeypatch, symbol):
    from pipelines import fetch_piotroski as fscore

    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setattr(fscore, "_finmind", lambda *a: pytest.fail("index has no company statements"))
    assert fscore.get_fscore(symbol, use_cache=False) == []


def test_offline_financials_skip_credentials_and_remote_requests(monkeypatch):
    from pipelines import fetch_piotroski as fscore

    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.setattr(fscore, "_token", lambda: pytest.fail("offline token lookup"))
    monkeypatch.setattr(fscore.urllib.request, "urlopen", lambda *a, **k: pytest.fail("offline access"))
    assert fscore._finmind("TaiwanStockFinancialStatements", "2330") == []
    assert fscore.get_fscore("2330", use_cache=False) == []


def test_index_export_uses_observed_points_without_an_equity_signal(observed_terminal_prices, monkeypatch):
    from core.chart_engine import UnifiedAssetEngine

    def unexpected(*args, **kwargs):
        pytest.fail("No equity decision is required to chart TAIEX")

    monkeypatch.setattr(UnifiedAssetEngine, "analyze", unexpected)
    response = client.get("/api/terminal/chart/TAIEX?format=meta&days=60&lang=en")
    assert response.status_code == 200
    fields = response.json()
    assert fields["subject"] == "^TWII" and fields["unit"] == "points"
    assert fields["bars"] == 60 and fields["data_date"] == "2026-12-21"
    assert all(fields[key] is None for key in ("trade_plan", "comparison", "volume_profile", "investor_flows", "anchor"))
    assert client.get(fields["png_url"]).content.startswith(b"\x89PNG")
    page = client.get(fields["html_url"])
    assert page.status_code == 200 and "39,520.69 points" in page.text
    assert "$39520.69" not in page.text and "P/E model" not in page.text
