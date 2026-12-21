# -*- coding: utf-8 -*-
"""Beta must be measured or explicitly unavailable — never substituted.

2026-10-21: `calculate_stock_beta_and_hedge` returned beta=1.0 / r²=0.5 (and a
"no hedge required" verdict) when the benchmark series was thin, constant, or
missing; `calculate_portfolio_macro_hedge` did the same per position when the
beta lookup failed. Both numbers feed contract sizing, so the contract here is:

  * a measured beta is reported with its raw (unclamped) value and observation
    count;
  * an unmeasurable beta raises SizingInputUnavailable with a machine-readable
    reason, and the portfolio hedge returns DATA_UNAVAILABLE with no contracts;
  * a downside/upside beta that cannot be measured is None, never the overall
    beta wearing a different name.
"""
import pytest

from core.regime_sizing_engine import (
    MarketRegimeState,
    RegimeSizingEngine,
    SizingInputUnavailable,
)


def _bench_returns(patterns):
    """Build a price path from a return pattern; returns closes."""
    closes = [100.0]
    for r in patterns:
        closes.append(closes[-1] * (1.0 + r))
    return closes


def _stock_from(patterns, beta, start=50.0):
    closes = [start]
    for r in patterns:
        closes.append(closes[-1] * (1.0 + beta * r))
    return closes


# 60 returns, alternating sign, so both legs have >= 5 observations.
PATTERN = [(0.012 if i % 3 else -0.009) if i % 2 else (-0.006 if i % 5 else 0.011)
           for i in range(60)]


def _ols(asset, bench):
    rs = [(asset[i] / asset[i - 1]) - 1.0 for i in range(1, len(asset))]
    rm = [(bench[i] / bench[i - 1]) - 1.0 for i in range(1, len(bench))]
    n = len(rs)
    ma, mb = sum(rs) / n, sum(rm) / n
    var = sum((x - mb) ** 2 for x in rm) / (n - 1)
    cov = sum((rs[i] - ma) * (rm[i] - mb) for i in range(n)) / (n - 1)
    return cov / var


class TestUnmeasurableBetaRaises:
    def test_too_few_observations(self):
        with pytest.raises(SizingInputUnavailable) as ei:
            RegimeSizingEngine.calculate_stock_beta_and_hedge(
                stock_closes=[100.0, 101.0, 102.0], twii_closes=[1.0, 2.0, 3.0],
            )
        assert ei.value.reason == "INSUFFICIENT_ALIGNED_OBSERVATIONS"

    def test_no_series_at_all(self):
        with pytest.raises(SizingInputUnavailable) as ei:
            RegimeSizingEngine.calculate_stock_beta_and_hedge(
                stock_closes=[], twii_path="does-not-exist.json",
            )
        assert ei.value.reason == "INSUFFICIENT_ALIGNED_OBSERVATIONS"

    def test_constant_benchmark_has_no_beta(self):
        with pytest.raises(SizingInputUnavailable) as ei:
            RegimeSizingEngine.calculate_stock_beta_and_hedge(
                stock_closes=[100.0 + (i % 3) for i in range(40)],
                twii_closes=[20000.0] * 40,
            )
        assert ei.value.reason == "BENCHMARK_VARIANCE_ZERO"

    def test_constant_stock_has_no_r_squared(self):
        with pytest.raises(SizingInputUnavailable) as ei:
            RegimeSizingEngine.calculate_stock_beta_and_hedge(
                stock_closes=[100.0] * 40,
                twii_closes=[20000.0 + (i % 5) for i in range(40)],
            )
        assert ei.value.reason == "ASSET_VARIANCE_ZERO"

    def test_error_carries_reason_and_detail(self):
        with pytest.raises(SizingInputUnavailable) as ei:
            RegimeSizingEngine.calculate_stock_beta_and_hedge(
                stock_closes=[100.0, 101.0], twii_closes=[1.0, 2.0],
            )
        assert ei.value.reason in str(ei.value)
        assert ei.value.detail


class TestMeasuredBeta:
    def test_beta_matches_ols_and_is_labelled(self):
        bench = _bench_returns(PATTERN)
        stock = _stock_from(PATTERN, 1.8)
        expected = _ols(stock, bench)

        res = RegimeSizingEngine.calculate_stock_beta_and_hedge(
            stock_closes=stock, twii_closes=bench, regime_name="BULL_NORMAL",
        )
        assert res["status"] == "success"
        assert res["reason"] is None
        assert res["observations"] == len(stock) - 1
        assert res["beta_raw"] == pytest.approx(expected, abs=5e-3)
        assert res["beta"] == pytest.approx(round(expected, 2), abs=1e-9)
        assert 0.0 <= res["r_squared"] <= 1.0
        assert res["beta_down_status"] == "MEASURED"
        assert res["beta_up_status"] == "MEASURED"
        assert res["effective_beta"] == res["beta"]
        assert res["effective_beta_source"] == "OVERALL_BETA"

    def test_clamp_is_disclosed_not_hidden(self):
        """A tiny measured beta is clamped to the 0.05 policy floor — raw value stays visible."""
        bench = _bench_returns(PATTERN)
        stock = _stock_from(PATTERN, 0.01)
        res = RegimeSizingEngine.calculate_stock_beta_and_hedge(
            stock_closes=stock, twii_closes=bench,
        )
        assert res["beta"] == 0.05
        assert res["beta_raw"] < 0.05
        assert res["beta_raw"] > 0.0

    def test_thin_downside_sample_leaves_downside_beta_none(self):
        """48 up days, 2 down days -> no downside measurement, and no substitution."""
        pattern = [0.004] * 48 + [-0.006, -0.007]
        bench = _bench_returns(pattern)
        stock = _stock_from(pattern, 1.5)
        res = RegimeSizingEngine.calculate_stock_beta_and_hedge(
            stock_closes=stock, twii_closes=bench, regime_name="BULL_NORMAL",
        )
        assert res["beta_down"] is None
        assert res["beta_down_raw"] is None
        assert res["beta_down_status"] == "INSUFFICIENT_DOWNSIDE_OBSERVATIONS"
        # BULL uses the overall beta — named, not silently max()'d over a fake downside beta
        assert res["effective_beta"] == res["beta"]
        assert res["effective_beta_source"] == "OVERALL_BETA"

    def test_panic_without_downside_beta_says_so(self):
        pattern = [0.004] * 48 + [-0.006, -0.007]
        bench = _bench_returns(pattern)
        stock = _stock_from(pattern, 1.5)
        res = RegimeSizingEngine.calculate_stock_beta_and_hedge(
            stock_closes=stock, twii_closes=bench, regime_name="PANIC_MELTDOWN",
        )
        assert res["beta_down"] is None
        assert res["effective_beta"] == res["beta"]
        assert res["effective_beta_source"].startswith("OVERALL_BETA_ONLY")
        assert "DOWNSIDE" in res["effective_beta_source"]
        assert "不可得" in res["regime_desc"]


class TestPortfolioHedge:
    @staticmethod
    def _regime(name="RANGE_CHOP", close=20000.0):
        return MarketRegimeState(
            "2026-10-20", close, close - 100, close - 200, 180.0, 0.5,
            name, 0.66, False, "test fixture",
        )

    @pytest.fixture(autouse=True)
    def _pin_regime(self, monkeypatch):
        monkeypatch.setattr(
            RegimeSizingEngine, "detect_regime",
            staticmethod(lambda *a, **k: TestPortfolioHedge._regime()),
        )

    def test_missing_beta_blocks_contract_sizing(self, monkeypatch):
        import tw_technical as ta

        monkeypatch.setattr(ta, "fetch_ohlcv", lambda *a, **k: ([], [], [], [], [], []))
        out = RegimeSizingEngine.calculate_portfolio_macro_hedge(
            positions=[{"symbol": "2330", "capital": 2_000_000},
                       {"symbol": "2454", "capital": 2_000_000}],
            total_equity=5_000_000.0,
        )
        assert out["status"] == "DATA_UNAVAILABLE"
        assert out["reason"] == "BETA_UNAVAILABLE"
        assert out["portfolio_beta"] is None
        assert out["effective_portfolio_beta"] is None
        assert out["beta_unavailable_symbols"] == ["2330", "2454"]
        assert (out["txf_contracts"], out["mtx_contracts"], out["micro_contracts"]) == (0, 0, 0)
        assert out["hedge_size_available"] is False
        assert "不可得" in out["summary"]
        assert all(p["beta"] is None for p in out["positions"])
        assert all(p["beta_status"] for p in out["positions"])

    def test_engine_failure_is_reported_not_defaulted(self, monkeypatch):
        import tw_technical as ta

        def boom(*a, **k):
            raise RuntimeError("history provider down")

        monkeypatch.setattr(ta, "fetch_ohlcv", boom)
        out = RegimeSizingEngine.calculate_portfolio_macro_hedge(
            positions=[{"symbol": "2330", "capital": 1_000_000}],
            total_equity=2_000_000.0,
        )
        assert out["status"] == "DATA_UNAVAILABLE"
        assert out["positions"][0]["beta_status"].startswith("BETA_LOOKUP_ERROR")
        assert out["positions"][0]["beta"] is None

    def test_caller_supplied_beta_is_used_and_downside_stays_unknown(self):
        out = RegimeSizingEngine.calculate_portfolio_macro_hedge(
            positions=[{"symbol": "2330", "capital": 2_000_000, "beta": 1.2}],
            total_equity=5_000_000.0,
        )
        assert out["status"] == "success"
        assert out["portfolio_beta"] == pytest.approx(1.2)
        assert out["portfolio_beta_down"] is None
        assert out["positions"][0]["beta_status"] == "CALLER_SUPPLIED_NO_DOWNSIDE"
        assert out["effective_beta_source"] == "PORTFOLIO_BETA"
        # RANGE -> 50% of 2,000,000 * 1.2 = 1,200,000 notional
        assert out["hedge_exposure_twd"] == pytest.approx(1_200_000.0)
        assert out["micro_contracts"] == int(round(1_200_000.0 / (20000.0 * 10.0)))

    def test_zero_exposure_position_does_not_require_beta(self, monkeypatch):
        import tw_technical as ta

        monkeypatch.setattr(ta, "fetch_ohlcv", lambda *a, **k: ([], [], [], [], [], []))
        out = RegimeSizingEngine.calculate_portfolio_macro_hedge(
            positions=[{"symbol": "2330", "capital": 0}],
            total_equity=5_000_000.0,
        )
        assert out["status"] == "success"
        assert out["portfolio_beta"] == 0.0
        assert out["txf_contracts"] == 0


class TestDashboardConsumer:
    def test_card_reports_unavailable_instead_of_beta_one(self):
        from tools.build_decision_dashboard import build_micro_and_risk_profile

        risk = build_micro_and_risk_profile(
            {"code": "2330", "close": 600.0, "chart_data": {"candlesticks": []}}
        )["risk"]
        assert risk["beta"] is None
        assert risk["effective_beta"] is None
        assert risk["beta_status"] == "DATA_UNAVAILABLE"
        assert risk["beta_unavailable_reason"] == "INSUFFICIENT_ALIGNED_OBSERVATIONS"
        # the old default text claimed there was nothing to hedge — a calm-looking lie
        assert "無須期指對沖" not in risk["hedge_desc"]
        assert "不可用" in risk["hedge_desc"]
        assert risk["alpha_ann_pct"] is None

    def test_card_passes_measured_beta_through(self, monkeypatch):
        """With a measured result, the card must carry the measurement, not a default."""
        from tools.build_decision_dashboard import build_micro_and_risk_profile

        measured = {
            "status": "success", "reason": None,
            "beta": 1.4, "beta_raw": 1.41,
            "beta_down": 1.2, "beta_down_status": "MEASURED",
            "beta_up": 1.5, "beta_up_status": "MEASURED",
            "effective_beta": 1.4, "effective_beta_source": "OVERALL_BETA",
            "alpha_ann_pct": 2.5, "observations": 60,
            "hedge_ratio_pct": 20.0,
            "hedge_100w_desc": "【多頭高Beta適度對冲】避險率 20%",
        }
        monkeypatch.setattr(
            RegimeSizingEngine, "calculate_stock_beta_and_hedge",
            staticmethod(lambda **kwargs: measured),
        )
        risk = build_micro_and_risk_profile(
            {"code": "2330", "close": 600.0, "chart_data": {"candlesticks": []}}
        )["risk"]
        assert risk["beta"] == 1.4
        assert risk["beta_raw"] == 1.41
        assert risk["beta_down"] == 1.2
        assert risk["effective_beta"] == 1.4
        assert risk["beta_status"] == "success"
        assert risk["effective_beta_source"] == "OVERALL_BETA"
        assert risk["alpha_ann_pct"] == 2.5
        assert risk["hedge_desc"].startswith("【多頭高Beta適度對冲】")
