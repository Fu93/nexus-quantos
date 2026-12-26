# -*- coding: utf-8 -*-
"""Negative tests for handlers that used to swallow a failure on a displayed path.

Each test pins one of two contracts:
  1. a missing/invalid input becomes an explicit DATA_UNAVAILABLE state, never a
     plausible-looking number (beta=1.0, change=0.0%, a broken PNG served as 200);
  2. the failure is still visible somewhere (diagnostics / logger), so an
     operator can tell "no data" from "the read broke".
"""
import io
import json
import logging
import sys

import pytest

from core.macro_hedging_engine import HedgeInputUnavailable, MacroHedgingEngine

BENCH = [0.004, -0.003, 0.006, -0.001, 0.002, 0.005, -0.004, 0.003]
ASSET = [0.006, -0.004, 0.009, -0.002, 0.003, 0.008, -0.006, 0.004]


class TestBetaIsNotFabricated:
    def test_missing_benchmark_series_raises_instead_of_beta_one(self):
        with pytest.raises(HedgeInputUnavailable) as ei:
            MacroHedgingEngine.calculate_single_beta(ASSET, None)
        assert ei.value.reason == "MISSING_RETURN_SERIES"

    def test_short_series_raises_instead_of_beta_one(self):
        with pytest.raises(HedgeInputUnavailable) as ei:
            MacroHedgingEngine.calculate_single_beta(ASSET[:4], BENCH[:4])
        assert ei.value.reason == "INSUFFICIENT_RETURN_OBSERVATIONS"

    def test_constant_benchmark_has_no_defined_beta(self):
        with pytest.raises(HedgeInputUnavailable) as ei:
            MacroHedgingEngine.calculate_single_beta(ASSET, [0.0] * len(ASSET))
        assert ei.value.reason == "BENCHMARK_VARIANCE_ZERO"

    def test_portfolio_beta_requires_a_benchmark(self):
        with pytest.raises(HedgeInputUnavailable) as ei:
            MacroHedgingEngine.calculate_portfolio_beta([0.5, 0.5], [ASSET, ASSET], None)
        assert ei.value.reason == "MISSING_BENCHMARK_RETURNS"

    def test_portfolio_beta_requires_return_series(self):
        with pytest.raises(HedgeInputUnavailable) as ei:
            MacroHedgingEngine.calculate_portfolio_beta([], [], BENCH)
        assert ei.value.reason == "MISSING_RETURN_SERIES"

    def test_real_series_still_produces_a_beta(self):
        beta = MacroHedgingEngine.calculate_portfolio_beta([1.0], [ASSET], BENCH)
        assert beta != 1.0
        assert 0.1 <= beta <= 3.5


def _optimizer():
    from core.portfolio_optimizer import BlackLittermanOptimizer

    return BlackLittermanOptimizer(
        symbols=["2330", "2454"],
        historical_returns=[ASSET, ASSET[::-1]],
        market_caps=[1.0e12, 8.0e11],
        confidence_scores=[70.0, 70.0],
    )


class TestOverlayUnavailableIsExplicit:
    def test_capital_without_benchmark_marks_overlay_unavailable(self):
        """The old code raised TypeError inside build_hedging_card and swallowed it."""
        res = _optimizer().optimize(objective="MAX_SHARPE", portfolio_capital=4_000_000.0)
        ov = res.hedging_overlay
        assert ov is not None, "overlay must not be indistinguishable from 'not requested'"
        assert ov["status"] == "DATA_UNAVAILABLE"
        assert ov["reason"] == "MISSING_BENCHMARK_RETURNS"
        assert ov["is_hedging_active"] is False
        assert ov["taifex_overlay"] is None
        assert ov["target_hedge_notional"] is None
        assert any(d.startswith("HEDGE_DATA_UNAVAILABLE(MISSING_BENCHMARK_RETURNS)") for d in res.diagnostics)

    def test_overlay_with_real_benchmark_sizes_futures_against_that_beta(self):
        res = _optimizer().optimize(
            objective="MAX_SHARPE",
            portfolio_capital=50_000_000.0,
            benchmark_returns=BENCH,
            regime_str="VOLATILE_RANGE",
            txf_price=27000.0,
        )
        ov = res.hedging_overlay
        assert ov["status"] != "DATA_UNAVAILABLE"
        beta = ov["portfolio_gross_beta"]
        h = ov["recommended_hedge_ratio"]
        assert beta is not None and h == 0.35
        assert ov["target_hedge_notional"] == pytest.approx(50_000_000.0 * beta * h, rel=1e-6)
        tx = ov["taifex_overlay"]
        assert tx["txf_contracts"] + tx["mtx_contracts"] >= 1
        assert tx["txf_price"] == 27000.0
        assert ov["is_hedging_active"] is True


class TestLiveTaiexFailureIsVisible:
    @pytest.fixture(autouse=True)
    def isolate_market_inputs(self, monkeypatch):
        monkeypatch.setattr("taiwan_strategy.facade.get_market_regime_info", lambda: ("unknown", {}))
        monkeypatch.setattr("api.services.report_health_service.build_report_health", lambda: {})

    def test_failed_quote_is_unavailable_not_zero_percent(self, monkeypatch, caplog):
        from api.routers import market

        def boom(**kwargs):
            raise ConnectionError("twse unreachable")

        monkeypatch.setattr("core.realtime_twse.get_realtime_index", boom)
        with caplog.at_level(logging.WARNING, logger="twquant.api.market"):
            out = market.get_live_taiex()

        assert out["status"] == "DATA_UNAVAILABLE"
        assert out["reason"] == "LIVE_QUOTE_ERROR:ConnectionError"
        assert out["change"] is None, "0.0 would render as a real +0% move"
        assert out["price"] == 0.0
        assert any("live_taiex" in r.message for r in caplog.records)

    def test_overview_change_is_none_when_quote_missing(self, monkeypatch):
        from api.routers import market

        monkeypatch.setattr(market, "get_live_taiex", lambda: {
            "price": 0.0, "change": None, "volume": 0.0,
            "status": "DATA_UNAVAILABLE", "reason": "NO_LIVE_QUOTE",
        })
        data = market._compute_overview()["data"]
        assert data["twse_change"] is None
        assert data["twse_status"] == "DATA_UNAVAILABLE"
        assert data["twse_reason"] == "NO_LIVE_QUOTE"

    def test_overview_change_is_numeric_when_quote_present(self, monkeypatch):
        from api.routers import market

        monkeypatch.setattr(market, "get_live_taiex", lambda: {
            "price": 23000.0, "change": -1.13, "volume": 17924.7, "status": "success",
        })
        data = market._compute_overview()["data"]
        assert data["twse_change"] == -1.13
        assert data["twse_status"] == "success"


class TestChartValidation:
    def test_corrupt_png_is_not_served(self, tmp_path, monkeypatch, caplog):
        from api.routers import charts

        charts_dir = tmp_path / "reports" / "charts"
        charts_dir.mkdir(parents=True)
        corrupt = charts_dir / "2330_20261001_quant.png"
        corrupt.write_bytes(b"not a png at all")

        monkeypatch.setattr(charts, "REPO_ROOT", tmp_path)
        from core.chart_engine import InstitutionalChartEngine
        monkeypatch.setattr(
            InstitutionalChartEngine, "generate_chart",
            lambda self, *a, **k: None,
        )
        with caplog.at_level(logging.WARNING, logger="twquant.api"):
            assert charts._chart_is_valid(corrupt, False) is False
            out = charts._find_or_generate_chart("2330", False)

        assert out is None, "a file PIL cannot decode must not be returned as a chart"
        assert any("無法解碼" in r.message for r in caplog.records)

    def test_missing_pillow_does_not_turn_every_chart_into_404(self, tmp_path, monkeypatch):
        from api.routers import charts

        p = tmp_path / "2330_quant.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\nstill-not-decoded")
        monkeypatch.setitem(sys.modules, "PIL", None)  # `from PIL import Image` -> ImportError
        assert charts._chart_is_valid(p, False) is True


class TestTerminalCardLoad:
    def test_corrupt_enriched_cards_falls_back_and_warns(self, tmp_path, monkeypatch, caplog):
        from api.routers import charts

        reports = tmp_path / "reports"
        reports.mkdir()
        (reports / "latest_enriched_cards.json").write_text("{not json", encoding="utf-8")
        (reports / "latest_cards.json").write_text(
            json.dumps([{"code": "2330"}]), encoding="utf-8")
        monkeypatch.setattr(charts, "REPO_ROOT", tmp_path)

        with caplog.at_level(logging.WARNING, logger="twquant.api"):
            out = charts._load_terminal_data()
        assert out == [{"code": "2330"}]
        assert any("latest_enriched_cards.json" in r.message for r in caplog.records)

    def test_both_cards_corrupt_warns_twice_and_returns_empty(self, tmp_path, monkeypatch, caplog):
        from api.routers import charts

        reports = tmp_path / "reports"
        reports.mkdir()
        (reports / "latest_enriched_cards.json").write_text("{not json", encoding="utf-8")
        (reports / "latest_cards.json").write_text("[] trailing", encoding="utf-8")
        monkeypatch.setattr(charts, "REPO_ROOT", tmp_path)

        with caplog.at_level(logging.WARNING, logger="twquant.api"):
            out = charts._load_terminal_data()
        assert out == []
        assert sum("讀取" in r.message for r in caplog.records) == 2


class TestDiagnosticsCountFailure:
    def test_failed_row_count_is_kept_as_none_not_dropped(self, monkeypatch, caplog):
        import api.services.terminal_diagnostics_service as tds

        class FakeCursor:
            def __init__(self, rows):
                self._rows = rows

            def fetchall(self):
                return self._rows

            def fetchone(self):
                return self._rows[0] if self._rows else None

        class FakeConn:
            def execute(self, sql, *a):
                if "count(*) FROM broken_table" in sql:
                    raise RuntimeError("database disk image is malformed")
                if "sqlite_master" in sql:
                    return FakeCursor([("broken_table",), ("market_breadth_daily",)])
                if "count(*)" in sql:
                    return FakeCursor([(3,)])
                return FakeCursor([("2026-10-20",)])

        class FakeSession:
            def __enter__(self):
                return FakeConn()

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(tds, "db_session", lambda *a, **k: FakeSession())
        monkeypatch.setattr(tds, "build_report_health", lambda *a, **k: {
            "status": "ok", "ok": True, "degraded": False, "reasons": [],
            "daily_chain": {"status": "ok", "degraded": False},
            "fundamentals": {"status": "ok", "degraded": False},
        })
        tds.TerminalDiagnosticsService._DIAG_CACHE["data"] = None
        tds.TerminalDiagnosticsService._DIAG_CACHE["ts"] = 0.0

        import pathlib
        import time

        real_exists = pathlib.Path.exists
        monkeypatch.setattr(
            pathlib.Path, "exists",
            lambda self: True if "institutional.db" in str(self) else real_exists(self),
        )
        with caplog.at_level(logging.WARNING, logger="twquant.api.terminal.diagnostics"):
            payload = tds.TerminalDiagnosticsService.get_system_diagnostics(
                repo_root=pathlib.Path("."), process_start_time=time.time(),
            )
        tds.TerminalDiagnosticsService._DIAG_CACHE["data"] = None
        tds.TerminalDiagnosticsService._DIAG_CACHE["ts"] = 0.0
        tables = payload["database_tables"]
        assert tables["broken_table"] is None
        assert tables["market_breadth_daily"] == 3
        assert any("broken_table" in r.message for r in caplog.records)


class TestLedgerCalendarFailure:
    def test_unreadable_taiex_logs_and_returns_empty(self, tmp_path, caplog):
        from taiwan_strategy.risk.portfolio_accounting import _get_trading_dates

        (tmp_path / "TAIEX.csv").write_bytes(b"\xff\xfe\x00\x00bad")
        with caplog.at_level(logging.WARNING, logger="twquant.risk.portfolio_accounting"):
            out = _get_trading_dates(tmp_path)
        assert out == []
        assert any("TAIEX.csv" in r.message for r in caplog.records)

    def test_unreadable_fallback_csv_is_reported(self, tmp_path, caplog):
        from taiwan_strategy.risk.portfolio_accounting import _get_trading_dates

        (tmp_path / "2330.csv").write_bytes(b"\xff\xfe\x00\x00bad")
        with caplog.at_level(logging.WARNING, logger="twquant.risk.portfolio_accounting"):
            out = _get_trading_dates(tmp_path)
        assert out == []
        assert any("2330.csv" in r.message for r in caplog.records)


class TestFactorEndpointsDeclareSource:
    def test_factor_exposure_reports_fallback_reason(self, monkeypatch):
        from api.routers import signals

        import taiwan_strategy.db.duckdb_store as store

        monkeypatch.setattr(store, "is_factor_duckdb_ready", lambda: True)

        def boom():
            raise RuntimeError("duckdb out of memory")

        monkeypatch.setattr(store, "query_factor_exposure", boom)
        monkeypatch.setattr(signals, "db_query", lambda sql: [{"date": "2026-10-20"}])

        out = signals.get_factor_exposure()
        assert out["source"] == "sqlite"
        assert out["fallback_reason"] == "DUCKDB_QUERY_ERROR:RuntimeError"
        assert out["data"] == [{"date": "2026-10-20"}]
