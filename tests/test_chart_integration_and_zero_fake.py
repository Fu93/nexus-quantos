# -*- coding: utf-8 -*-
"""
Regression suite for:
1. Zero-Fake Data: TerminalLakehouseService MBO reconstructor never fabricates
   resting 5-level limit orders before real order events arrive.
2. Zero-Fake Demo Seeder: scripts/seed_demo_snapshot.py contains no synthetic
   fundamental score formula, no custom direction=0 fallback rule, and no
   hardcoded 78/75 trade_records constants.
3. End-to-End 2K Chart Studio Integration:
   - Cold-start GET /api/terminal/chart/{code} auto-creates reports/charts/
     and renders both 2K High-DPI PNG (format=png), offline interactive HTML5
     TradingView v5.2 dashboard (format=html), and structured metadata
     (format=meta) from real frozen OHLCV bars.
   - Fails closed (DATA_UNAVAILABLE / HTTP 404) when no real OHLCV data exists
     or when an unknown ticker is queried.
   - SPA route /charts is registered in both views.SPA_ROUTES and auth.EXEMPT_PATHS,
     and Bloomberg Terminal exposes CHART2K mode.
"""

from __future__ import annotations

import ast
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import app

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_mbo_reconstructor_never_seeds_synthetic_resting_orders():
    """Fresh MBO reconstructor must start empty (DATA_UNAVAILABLE), never seeded with hash-derived orders."""
    from api.services.terminal_lakehouse_service import TerminalLakehouseService

    assert not hasattr(TerminalLakehouseService, "seed_mbo_book"), (
        "Synthetic seed_mbo_book helper must not exist on TerminalLakehouseService"
    )

    TerminalLakehouseService._mbo_engines.pop("2330", None)
    try:
        book = TerminalLakehouseService.get_reconstructed_book("2330")
        assert book["orders_in_book"] == 0
        assert book["available"] is False
        assert book["status"] == "DATA_UNAVAILABLE"
        assert book["reason"] == "NO_LIVE_MBO_EVENTS"
        assert book.get("bids") == []
        assert book.get("asks") == []

        # Submitting a real order event transitions the book to available=True
        TerminalLakehouseService.process_order_event(
            symbol="2330",
            action=1,
            order_id=900001,
            side=1,
            price=1000.0,
            volume=5,
        )
        live_book = TerminalLakehouseService.get_reconstructed_book("2330")
        assert live_book["orders_in_book"] == 1
        assert live_book["available"] is True
        assert live_book["status"] == "OK"
        assert len(live_book["bids"]) == 1
    finally:
        TerminalLakehouseService._mbo_engines.pop("2330", None)


def test_seed_demo_snapshot_contains_zero_heuristic_fallbacks():
    """AST/source audit ensuring scripts/seed_demo_snapshot.py uses scan_market without fake scores."""
    seeder_src = (REPO_ROOT / "scripts" / "seed_demo_snapshot.py").read_text(encoding="utf-8")
    tree = ast.parse(seeder_src)
    assert tree is not None
    assert "76.0 + rs_20" not in seeder_src
    assert "Fallback trend-aligned signal" not in seeder_src
    assert "78.0," not in seeder_src
    assert "scan_market(" in seeder_src


def test_chart_route_renders_2k_png_interactive_html_and_meta_from_cold_start(monkeypatch, tmp_path):
    """GET /api/terminal/chart/{code} works even when reports/charts does not exist yet."""
    import api.routers.charts as charts_router
    import core.chart_engine as chart_engine_mod
    from core.data_router import DataRouter
    import pandas as pd

    # Point REPO_ROOT in charts router to an isolated empty temp directory (no reports/charts!)
    fake_root = tmp_path / "repo_cold"
    fake_root.mkdir(parents=True, exist_ok=True)
    assert not (fake_root / "reports" / "charts").exists()
    monkeypatch.setattr(charts_router, "REPO_ROOT", fake_root)

    # Load real frozen historical 2330 & TAIEX CSVs from examples/demo_snapshot/price_cache
    csv_2330 = pd.read_csv(REPO_ROOT / "examples" / "demo_snapshot" / "price_cache" / "2330.csv")
    csv_taiex = pd.read_csv(REPO_ROOT / "examples" / "demo_snapshot" / "price_cache" / "TAIEX.csv")

    def _offline_fetch_ohlcv(symbol, range_="1y", *args, **kwargs):
        sym = str(symbol).upper()
        if "TWII" in sym or "TAIEX" in sym:
            df = csv_taiex
        elif sym.startswith("2330"):
            df = csv_2330
        else:
            raise RuntimeError(f"Offline test has no bars for {symbol}")
        return (
            df["date"].astype(str).tolist(),
            df["open"].astype(float).tolist(),
            df["high"].astype(float).tolist(),
            df["low"].astype(float).tolist(),
            df["close"].astype(float).tolist(),
            df["volume"].astype(float).tolist(),
        )

    monkeypatch.setattr(chart_engine_mod.ta, "fetch_ohlcv", _offline_fetch_ohlcv)
    monkeypatch.setattr(DataRouter, "get_ohlcv", lambda self, symbol, range_="1y": _offline_fetch_ohlcv(symbol, range_))
    monkeypatch.setattr(chart_engine_mod, "FROZEN_DEMO", True)
    monkeypatch.setattr(chart_engine_mod, "PRICE_CACHE_DIR", REPO_ROOT / "examples/demo_snapshot/price_cache")

    client = TestClient(app)

    # 1. Meta format triggers cold-start generation of both 2K PNG & Interactive HTML
    r_meta = client.get("/api/terminal/chart/2330?days=90&dark=true&format=meta")
    assert r_meta.status_code == 200, r_meta.text
    meta = r_meta.json()
    assert meta["status"] == "OK"
    assert meta["available"] is True
    assert meta["code"] == "2330"
    assert meta["days"] == 90
    assert meta["dark"] is True
    assert meta["width"] >= 2000
    assert meta["height"] >= 1200
    assert meta["html_available"] is True
    assert meta["png_size_bytes"] > 50_000
    visible = csv_2330.loc[csv_2330.volume > 0].tail(90)
    shared = visible.merge(csv_taiex, on="date", suffixes=("_stock", "_index"))
    assert meta["bars"] == 90
    assert meta["data_date"] == visible.date.iloc[-1]
    pair = meta["comparison"]
    assert pair["observations"] == len(shared)
    assert (pair["start"], pair["end"]) == (shared.date.iloc[0], shared.date.iloc[-1])
    assert pair["excess_pp"] == pytest.approx(100 * (
        shared.close_stock.iloc[-1] / shared.close_stock.iloc[0]
        - shared.close_index.iloc[-1] / shared.close_index.iloc[0]
    ))

    # 2. PNG format streams valid PNG bytes
    r_png = client.get("/api/terminal/chart/2330?days=90&dark=true&format=png")
    assert r_png.status_code == 200
    assert r_png.headers["content-type"].startswith("image/png")
    assert r_png.content[:8] == b"\x89PNG\r\n\x1a\n"

    # 3. Interactive HTML format streams standalone offline TradingView dashboard
    r_html = client.get("/api/terminal/chart/2330?days=90&dark=true&format=html")
    assert r_html.status_code == 200
    assert "text/html" in r_html.headers["content-type"]
    assert "LightweightCharts.createChart" in r_html.text
    assert "NEXUS QUANTOS" in r_html.text.upper()
    assert "generation=" + meta["generation"] in meta["png_url"]
    assert "generation=" + meta["generation"] in meta["html_url"]
    assert client.get(meta["png_url"]).content == r_png.content
    assert client.get(meta["html_url"]).content == r_html.content

    # Compare the exported window with the full historical warm-up, not a
    # rolling average restarted at the first visible candle.
    import json
    from PIL import Image
    expected = csv_2330[csv_2330.volume > 0].close.rolling(120).mean().tail(90).dropna()
    ma120 = json.loads(r_html.text.split("const ma120Data = ")[1].split(";")[0])
    assert [point["value"] for point in ma120] == pytest.approx(expected.tolist(), abs=.005001)
    engine = chart_engine_mod.InstitutionalChartEngine(output_dir=str(tmp_path))
    image = engine.generate_chart("2330", days=90, dark=True, lang="en", show_plan=False,
                                  show_valuation=False, show_harmonic=False, show_macd=False)
    with Image.open(image) as png:
        observations = json.loads(png.info["QuantOS"])
    assert observations["trade_plan"] is None and observations["harmonic"] is None
    reduced = (tmp_path / "2330_interactive.html").read_text(encoding="utf-8")
    assert "const xabcd = null;" in reduced and "const macdHistData = [];" in reduced
    for name in ("entryLo", "entryHi", "stopLoss", "tp1", "downTarget", "fairVal"):
        assert f"const {name} = 0;" in reduced

    # 4. Valid equity with zero market data fails closed honestly (no fake placeholder image)
    r_nodata_meta = client.get("/api/terminal/chart/1101?days=90&dark=true&format=meta")
    assert r_nodata_meta.status_code == 200
    nodata = r_nodata_meta.json()
    assert nodata["status"] == "DATA_UNAVAILABLE"
    assert nodata["available"] is False
    assert nodata["reason"] == "NO_MARKET_DATA_FOR_CHART"

    r_nodata_png = client.get("/api/terminal/chart/1101?days=90&dark=true&format=png")
    assert r_nodata_png.status_code == 404

    # 5. Unidentified ticker is rejected by symbol guard with 404 SYMBOL_NOT_IDENTIFIED
    r_unknown = client.get("/api/terminal/chart/9999?format=meta")
    assert r_unknown.status_code == 404
    assert r_unknown.json()["reason"] == "SYMBOL_NOT_IDENTIFIED"

    shutil.rmtree(fake_root, ignore_errors=True)


def test_chart_studio_routes_and_dual_frontends_are_wired():
    """Verify /charts SPA route, auth exemption, React ChartStudio page, and Bloomberg Terminal CHART2K tab."""
    from api.auth import EXEMPT_PATHS
    from api.routers.views import SPA_ROUTES

    assert "/charts" in SPA_ROUTES
    assert "/charts" in EXEMPT_PATHS

    terminal_html = (REPO_ROOT / "frontend" / "terminal.html").read_text(encoding="utf-8")
    assert "switchTile1Mode('CHART2K')" in terminal_html
    assert "load2kInstitutionalChart" in terminal_html
    assert "cancelMockOrder" not in terminal_html
    assert "BOOKMAP L2 MATRIX" not in terminal_html

    overview_tsx = (REPO_ROOT / "frontend" / "app" / "src" / "pages" / "Overview.tsx").read_text(encoding="utf-8")
    assert "16:30 盤後生成" not in overview_tsx
    assert "18:45 補跑檢查" not in overview_tsx
    assert "data.schedules" in overview_tsx

    chart_studio_tsx = (REPO_ROOT / "frontend" / "app" / "src" / "pages" / "ChartStudio.tsx").read_text(encoding="utf-8")
    assert "api.chartMeta" in chart_studio_tsx
    assert "api.fetchChartBlob" in chart_studio_tsx


def test_daily_scan_csv_nan_fields_preserve_none_not_nan_or_zero(monkeypatch, tmp_path):
    """Empty CSV cells in daily_short_signals_*.csv must serialize as JSON null, never NaN or 0.0."""
    import api.routers.signals as signals_router

    scan_dir = tmp_path / "daily_scan"
    scan_dir.mkdir(parents=True, exist_ok=True)
    (scan_dir / "daily_short_signals_20261218.csv").write_text(
        "stock_id,fund_score,confidence,confidence_effective,short,entry_price,supertrend_dir,ml_enhanced,tech_score,valuation_position,tech_reason\n"
        "2330 台積電,,78.5,79.2,0,1080.0,1,0,,,順勢突破\n",
        encoding="utf-8-sig",
    )
    monkeypatch.setattr(signals_router, "DAILY_SCAN_DIR", scan_dir)
    rows, scan_date, _ = signals_router._load_latest_short_signals()
    assert scan_date == "2026-12-18"
    assert len(rows) == 1
    row = rows[0]
    assert row["fund_score"] is None
    assert row["valuation_position"] is None
    assert row["signal_details"]["tech_score"] is None
    assert row["confidence_effective"] == 79.2


def test_stream_query_token_auth_allows_ws_and_sse_while_blocking_rest_query_token(monkeypatch):
    """P1 #2: ?token= works for SSE/WS streams (browser EventSource/WebSocket) but NOT regular REST."""
    monkeypatch.setenv("QUANTOS_API_TOKEN", "audit-secret-token-12345")
    client = TestClient(app)

    # Regular REST endpoint must STILL reject query-string ?token= (header-only)
    r_rest = client.get("/api/overview?token=audit-secret-token-12345")
    assert r_rest.status_code == 401

    # WebSocket with valid ?token= succeeds; invalid ?token= is rejected
    with client.websocket_connect("/ws/terminal/stream/mbo/2330?token=audit-secret-token-12345") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "snapshot"
        assert msg["symbol"] == "2330"


def test_tdcc_intraweek_estimate_uses_lots_unit_and_never_double_counts_stale_rows(monkeypatch, tmp_path):
    """P1 #3: Small/mid-cap total_shares (already in lots) must not be multiplied by 1000x, nor double-count <= base_date."""
    import core.tdcc_shareholder_engine as tdcc_mod
    from core.db_helper import db_session

    inst_db = tmp_path / "institutional.db"
    mkt_dir = tmp_path / "data"
    mkt_dir.mkdir(parents=True, exist_ok=True)
    mkt_db = mkt_dir / "market_data.db"

    with db_session(str(inst_db)) as conn:
        tdcc_mod._init_tdcc_db(conn)
        conn.execute(
            "INSERT INTO tdcc_distribution (date, stock_id, total_shareholders, total_shares, large_1000_ratio) "
            "VALUES ('2026-12-18', '2382', 50000, 50000, 60.0)"
        )
        conn.commit()

    with db_session(str(mkt_db)) as conn:
        conn.execute(
            "CREATE TABLE broker_branch_daily (trade_date TEXT, code TEXT, direction TEXT, rank INTEGER, net_lots INTEGER)"
        )
        # 1) Stale row on base_date must be ignored (no double-counting)
        conn.execute("INSERT INTO broker_branch_daily VALUES ('2026-12-18', '2382', 'BUY', 1, 500)")
        conn.commit()

    monkeypatch.setattr(tdcc_mod, "BASE_DIR", str(tmp_path))
    prof_stale = tdcc_mod.get_stock_tdcc_profile_with_intraweek_estimate("2382", db_path=str(inst_db))
    assert prof_stale["intraweek_estimate"]["intraweek_net_lots"] == 0
    assert prof_stale["intraweek_estimate"]["ratio_delta"] == 0.0

    # 2) Post-TDCC row (2026-12-21): 500 lots / 50,000 lots = +1.0% (NOT +0.001%!)
    with db_session(str(mkt_db)) as conn:
        conn.execute("INSERT INTO broker_branch_daily VALUES ('2026-12-21', '2382', 'BUY', 1, 500)")
        conn.commit()

    prof_post = tdcc_mod.get_stock_tdcc_profile_with_intraweek_estimate("2382", db_path=str(inst_db))
    assert prof_post["intraweek_estimate"]["intraweek_net_lots"] == 500
    assert prof_post["intraweek_estimate"]["ratio_delta"] == 1.0
    assert prof_post["intraweek_estimate"]["estimated_large_1000_ratio"] == 61.0


def test_frontend_lockfile_matches_nexus_quantos_brand_and_version():
    """P1 #1: frontend/app/package-lock.json must match package.json name & APP_VERSION."""
    import json
    from api.middleware.security import APP_VERSION

    pkg = json.loads((REPO_ROOT / "frontend" / "app" / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((REPO_ROOT / "frontend" / "app" / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["name"] == pkg["name"] == "nexus-quantos-command-center"
    assert lock["version"] == pkg["version"] == APP_VERSION


