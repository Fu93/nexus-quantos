# -*- coding: utf-8 -*-
"""Wave 1 P0 hardening regression tests (CI, Lightweight Charts v5, direction, XSS, deadlock, DuckDB SQL)."""

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_chart_engine_uses_lightweight_charts_v5_api_and_correct_lot_units():
    src = (REPO_ROOT / "core" / "chart_engine.py").read_text(encoding="utf-8")
    assert "addCandlestickSeries" not in src
    assert "addHistogramSeries" not in src
    assert "addLineSeries" not in src
    assert "LightweightCharts.CandlestickSeries" in src
    assert "LightweightCharts.HistogramSeries" in src
    assert "LightweightCharts.LineSeries" in src
    assert "createSeriesMarkers" in src
    assert "成交量 (張)" in src
    assert "成交量 (千張)" not in src


def test_assets_route_blocks_prefix_sibling_traversal():
    from app import app

    client = TestClient(app)
    r = client.get("/assets/..%2Fassets_evil%2Fsecret.txt")
    assert r.status_code in (403, 404)
    # Direct path check in views.py uses is_relative_to instead of startswith
    views_src = (REPO_ROOT / "api" / "routers" / "views.py").read_text(encoding="utf-8")
    assert "is_relative_to" in views_src
    assert '"/research"' in views_src
    assert '"/ops"' in views_src


def test_duckdb_lakehouse_broker_mtm_pnl_avoids_sqlite_date_syntax():
    src = (REPO_ROOT / "core" / "partitioned_lakehouse.py").read_text(encoding="utf-8")
    assert "date('now'" not in src


def test_overview_route_does_not_hold_sync_lock_across_await():
    src = (REPO_ROOT / "api" / "routers" / "market.py").read_text(encoding="utf-8")
    assert "async with _get_overview_async_lock()" in src
    # Verify two concurrent async calls complete cleanly without deadlocking
    from api.routers import market

    async def _run():
        res = await asyncio.gather(market.get_overview(), market.get_overview())
        assert len(res) == 2

    asyncio.run(_run())


def test_signals_csv_production_direction_semantics_not_inverted(tmp_path, monkeypatch):
    from api.routers import signals as sig_mod

    csv_path = tmp_path / "daily_short_signals_20261221.csv"
    csv_path.write_text(
        "stock_id,fund_score,confidence,confidence_effective,short,entry_price,tech_reason\n"
        "2330 台積電,80,75,75,1,1000,多頭突破\n"
        "2603 長榮,50,65,65,-1,200,空頭跌破\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sig_mod, "DAILY_SCAN_DIR", tmp_path)
    loaded, _date, _stale = sig_mod._load_latest_short_signals()
    assert loaded is not None and len(loaded) == 2
    by_id = {row["stock_id"]: row for row in loaded}
    assert by_id["2330 台積電"]["direction"] == "LONG"
    assert by_id["2603 長榮"]["direction"] == "SHORT"


def test_terminal_html_has_global_escape_html_on_xss_sinks():
    html = (REPO_ROOT / "frontend" / "terminal.html").read_text(encoding="utf-8")
    assert "function escapeHtml(" in html
    assert "${escapeHtml(sym)} 不在證券主檔內" in html
    assert "${escapeHtml(item.title || '')}" in html
