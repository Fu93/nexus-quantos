# -*- coding: utf-8 -*-
"""
tests/test_audit_swarm_regressions.py
Regression guards for docs/QUANT_AUDIT_SWARM_2026-10-12.md (third-stage audit).

Every test exercises the REAL code path — no mocks, no injected money. The two
`xfail` tests pin defects that were deliberately NOT fixed here because they change
LIVE trading behaviour (crypto scanner signal / market-regime sizing) and need the
owner's decision; each xfail reason names the file and the exact fix.

Coverage before this file: the suite was 208-green but NO test called
simulate_trailing_exit, the paper broker's MKT-sell tax path,
build_micro_and_risk_profile, or asserted zero_mock_compliance.
"""
import io
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from taiwan_strategy.strategy.exit import simulate_trailing_exit
from core.oms.router import PaperBrokerClient


# =============================================================================
# V1 - taiwan_strategy/strategy/exit.py: short trailing-stop comparison
# =============================================================================
def _shallow_drift() -> pd.DataFrame:
    """A gentle, shallow drift: neither a long nor a short should be stopped out."""
    return pd.DataFrame({
        "date":  ["d1", "d2", "d3", "d4", "d5"],
        "open":  [100.0, 99.8, 99.6, 99.7, 99.5],
        "close": [100.0, 99.9, 99.5, 99.6, 99.4],
        "atr":   [2.0, 2.0, 2.0, 2.0, 2.0],
    })


def test_short_trailing_stop_is_not_hit_on_shallow_drift():
    """V1: the short branch compared `day_close <= trailing_stop`; since lowest_close
    always includes today's close, that fired on essentially every bar."""
    px, dt, why = simulate_trailing_exit(99.9, -1, _shallow_drift(), atr_mult=2.0)
    assert "Trailing stop" not in str(why), (
        f"short was stopped out early by the inverted comparison at {dt}: {why}"
    )
    assert dt == "d5", f"expected the short to run to max_hold, got {dt} ({why})"


def test_long_trailing_stop_unaffected_by_the_fix():
    """Control: the long branch (already correct) must not exit early either."""
    px, dt, why = simulate_trailing_exit(99.9, 1, _shallow_drift(), atr_mult=2.0)
    assert "Trailing stop" not in str(why), f"long stopped out unexpectedly: {why}"
    assert dt == "d5"


def test_missing_atr_refuses_instead_of_exiting_on_bar_one():
    """V1b: with the `atr` column absent, row.get('atr', 0) made the atr-mode stop
    collapse onto the entry bar (silent bar-1 exit). It must refuse instead."""
    df = _shallow_drift().drop(columns=["atr"])
    px, dt, why = simulate_trailing_exit(99.9, 1, df, atr_mult=2.0)
    assert dt is None and px is None, f"faked an exit with no ATR data: {dt}/{why}"
    assert "ATR" in str(why)


# =============================================================================
# V2 - core/oms/router.py: market SELL was taxed at the day-trade rate
# =============================================================================
NOTIONAL = 1000 * 1000.0          # 1 lot @ 1000 TWD
SWING_TAX = round(NOTIONAL * 0.0030, 2)
DAY_TRADE_TAX = round(NOTIONAL * 0.0015, 2)


def _round_trip_sell(order_type: str, **kwargs):
    b = PaperBrokerClient(initial_cash=10_000_000.0)
    b.submit_order(symbol="2330", action="BUY", price=1000.0, lots=1, order_type="LMT")
    return b.submit_order(symbol="2330", action="SELL", price=1000.0, lots=1,
                          order_type=order_type, **kwargs)


def test_market_sell_is_taxed_at_the_statutory_swing_rate():
    """V2: `is_day_trade=(order_type == OrderPriceType.MKT)` charged every market
    sell the 0.15% day-trade rate. A market order is a PRICE attribute, not a
    holding period."""
    res = _round_trip_sell("MKT")
    assert res["status"] == "FILLED"
    assert res["tax_twd"] == pytest.approx(SWING_TAX), (
        f"market SELL taxed {res['tax_twd']} instead of the 0.30% swing rate {SWING_TAX}"
    )


def test_limit_and_market_sells_are_taxed_identically():
    """V2: the price type must not change the tax at all."""
    assert _round_trip_sell("MKT")["tax_twd"] == pytest.approx(_round_trip_sell("LMT")["tax_twd"])


def test_day_trade_rate_requires_explicit_opt_in():
    """V2: the 0.15% rate is still reachable, but only when explicitly asked for."""
    res = _round_trip_sell("MKT", is_day_trade=True)
    assert res["tax_twd"] == pytest.approx(DAY_TRADE_TAX)


# =============================================================================
# V4 - api/routers/terminal.py: hardcoded VERIFIED_COMPLIANT
# =============================================================================
def test_compliance_status_is_derived_from_the_sub_flags():
    """V4: the status was a static string, so an empty DB still reported green.
    Assert the reported status always agrees with its own sub-flags."""
    from api.routers import terminal as t

    t._DIAG_CACHE["data"] = None                      # bypass the 60s cache
    payload = json.loads(t.get_terminal_system_diagnostics_route().body)
    flags = payload["zero_mock_compliance"]

    all_ok = (
        flags["taifex_options_oi_available"]
        and flags["market_breadth_available"]
        and flags["pure_factors_benchmarks_available"]
        and flags["decision_cycle_verified"]
        and flags["daily_data_chain_available"]
        and flags["fundamentals_complete"]
    )
    assert (flags["status"] == "SCOPED_CHECKS_PASSED") == all_ok, (
        f"compliance status '{flags['status']}' contradicts its own sub-flags: {flags}"
    )
    assert flags["status"] in ("SCOPED_CHECKS_PASSED", "DEGRADED", "UNVERIFIED")
    assert isinstance(flags["degraded_checks"], list)
    assert flags["scope"]["certification"] == "NONE"
    assert "100%" not in flags["policy"]
    assert "not_checked" in flags["scope"] and flags["scope"]["not_checked"]


# =============================================================================
# V6 - tools/build_decision_dashboard.py: invalid stop geometry failed OPEN
# =============================================================================
def _profile(close: float, stop: float):
    from tools.build_decision_dashboard import build_micro_and_risk_profile
    return build_micro_and_risk_profile({"close": close, "decision_card": {"stop_loss": stop}})


def test_stop_above_price_refuses_to_size():
    """V6: `max(0.5, (px-sl)/px*100)` clamped a negative risk distance to 0.5%,
    which pushed sizing to its 15% ceiling (fail-open) — the opposite of the JS
    guard. It must size zero instead."""
    risk = _profile(100.0, 105.0)["risk"]
    assert risk["sizing_pct"].startswith("0.0%"), (
        f"degenerate stop geometry sized {risk['sizing_pct']} instead of 0"
    )
    assert "不建倉" in risk["retail_sizing_50w"]


def test_valid_stop_still_sizes_normally():
    """Control: a valid stop still produces a real, capped position size."""
    risk = _profile(100.0, 94.0)["risk"]
    assert risk["sizing_pct"].startswith("8.3%"), risk["sizing_pct"]
    assert "不建倉" not in risk["retail_sizing_50w"]


# =============================================================================
# P0 / V3 — fixed 2026-10-12 (these were pinned as xfail, now real assertions)
# =============================================================================
def test_regime_detection_shrinks_when_index_history_is_unavailable(tmp_path):
    """P0: with no TWII history AND the online self-heal disabled, detection must
    admit 'unknown' and shrink — never report BULL_NORMAL at full size."""
    from core.regime_sizing_engine import (
        RegimeSizingEngine, UNKNOWN_REGIME_RISK_MULTIPLIER,
    )

    eng = RegimeSizingEngine(twii_path=str(tmp_path / "missing.json"),
                             allow_network_heal=False)
    st = eng.detect_regime()

    assert st.regime_name == "UNKNOWN_REGIME"
    assert st.risk_multiplier == pytest.approx(UNKNOWN_REGIME_RISK_MULTIPLIER)
    assert st.risk_multiplier < 1.0, "unknown regime must not be sized at full risk"
    assert st.is_circuit_breaker is False


def test_regime_history_self_heals_by_refetching_twii(tmp_path, monkeypatch):
    """P0: a missing TWII series must AUTO-FILL (reusing MarketDataSync's ^TWII
    refetch) rather than silently degrade to full-risk sizing."""
    import core.regime_sizing_engine as rse
    from core.market_data_sync import MarketDataSync

    from datetime import date, timedelta
    target = tmp_path / "TWII_index.json"
    bars = 140

    def _fake_heal(self):                    # replaces only the network hop
        target.write_text(json.dumps({
            "sym": "^TWII",
            "dates": [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(bars)],
            "n": bars,
            "o": [100.0 + i for i in range(bars)],
            "h": [101.0 + i for i in range(bars)],
            "l": [99.0 + i for i in range(bars)],
            "c": [100.0 + i for i in range(bars)],
            "v": [0.0] * bars,
        }), encoding="utf-8")
        return True

    monkeypatch.setattr(MarketDataSync, "_heal_twii_index", _fake_heal)
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)  # The network hop is replaced above.
    monkeypatch.setitem(rse._TWII_HEAL_STATE, "ts", 0.0)   # bypass the throttle

    eng = rse.RegimeSizingEngine(twii_path=str(target), allow_network_heal=True)
    assert eng.ensure_twii_history() is True, "self-heal did not restore the series"

    st = eng.detect_regime()
    assert st.regime_name != "UNKNOWN_REGIME", "healed history still reported unknown"
    assert st.twii_close > 0


def test_crypto_scanner_indicators_use_closed_bars():
    """V3: the primary indicators must read closed bars (c[:-1]), not the forming
    c[-1] that the same function strips elsewhere. Guards against repaint drift."""
    src = (REPO_ROOT / "pipelines" / "crypto_futures.py").read_text(encoding="utf-8", errors="replace")
    assert "r['rsi']=ta.rsi(cc)[-1]" in src, "RSI should be computed on closed bars"
    assert "ta.rsi(c)[-1]" not in src, "crypto_futures still reads the forming bar for RSI"
    assert "ta.sma(cc,20)[-1]" in src, "MA20 should be computed on closed bars"


# =============================================================================
# SSOT convergence (round 3) - one definition site per concept
# =============================================================================
def test_risk_free_rate_has_a_single_source():
    """Rf used to be hardcoded as 0.015 / 0.02 in six modules; core/macro_params
    declares itself the only authority (env-overridable via MACRO_RF)."""
    import inspect

    from core.macro_params import RISK_FREE_RATE
    import api.routers.terminal as term
    import core.cb_arbitrage_advanced as cb
    import core.etf_basket_arbitrage as etf
    import taiwan_strategy.report.benchmark as bm
    import taiwan_strategy.risk.position_sizing as ps

    for mod in (cb, etf, bm, ps):
        assert mod.RISK_FREE_RATE == RISK_FREE_RATE, f"{mod.__name__} hardcodes its own Rf"
    assert term.TerminalOptimizeRequest.model_fields["risk_free_rate"].default == RISK_FREE_RATE

    from core.portfolio_optimizer import BlackLittermanOptimizer
    assert inspect.signature(BlackLittermanOptimizer.__init__).parameters[
        "risk_free_rate"].default is None, "optimizer must resolve Rf from the SSOT, not a literal"


def test_broker_discount_matches_ssot_in_both_algo_paths():
    """Both Almgren-Chriss trajectories defaulted to a 3折 (0.30) discount while the
    SSOT says 6折 (0.60), understating execution cost ~50%."""
    import inspect

    from core.trading_constants import DEFAULT_BROKER_DISCOUNT
    from core.oms.algo_executor import AlgoExecutor
    from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine

    for fn in (AlgoExecutor.decompose_order_almgren_chriss,
               OptimalExecutionTrajectoryEngine.solve_trajectory):
        assert inspect.signature(fn).parameters["broker_discount"].default == DEFAULT_BROKER_DISCOUNT


def test_risk_caps_come_from_the_ssot():
    import inspect

    from core import trading_constants as tc
    import core.regime_sizing_engine as rse
    from core.risk_control import calculate_position_size

    assert rse.MAX_SINGLE_POSITION_PCT == tc.MAX_SINGLE_POSITION_PCT
    assert (inspect.signature(calculate_position_size)
            .parameters["risk_per_trade"].default == tc.RISK_PER_TRADE_CAP_PCT)


def test_zero_atr_multiplier_does_not_crash_position_sizing():
    """atr_multiplier<=0 divided by a zero stop distance (guards covered atr only)."""
    from core.risk_control import calculate_position_size

    assert calculate_position_size(capital=1_000_000.0, price=100.0, atr=2.0,
                                   atr_multiplier=0) == 0


def test_institutional_db_failure_is_flagged_not_scored_as_flat():
    """A failed institutional DB read used to look identical to 'this stock had no
    institutional activity', so it was scored as a real flat zero."""
    src = (REPO_ROOT / "core" / "broker_chip.py").read_text(encoding="utf-8", errors="replace")
    assert '"data_ok"' in src and '"error"' in src
    assert "verify_mode = ssl.CERT_NONE" not in src


def test_cache_freshness_comparison_does_not_mix_date_and_timestamp():
    """data_loader now uses the Taipei expected-bar day for cache freshness.
    pandas raises TypeError on Timestamp vs datetime.date, and that comparison sits
    in the hot price path, so pin the exact pattern used."""
    import pandas as pd

    from core.data_router import _expected_latest_tw_bar_day

    current_bar_day = pd.Timestamp(_expected_latest_tw_bar_day())
    stale = pd.Timestamp("2020-01-01").normalize()
    fresh = current_bar_day.normalize()

    assert (stale >= current_bar_day) is False
    assert (fresh >= current_bar_day) is True


def test_factor_exposures_stay_neutral_without_inputs():
    """Missing inputs used to produce a plausible non-neutral exposure vector."""
    from core.factor_risk_model import FactorRiskEngine

    out = FactorRiskEngine.compute_asset_factor_exposures()
    assert out.get("data_ok") is False, "must admit unknown instead of fabricating"
    assert all(isinstance(v, (int, float)) for k, v in out.items() if k != "data_ok"), (
        "values must stay numeric so downstream arithmetic cannot crash"
    )


# =============================================================================
# Math audit (docs/QUANT_AUDIT_MATH_2026-10-12.md) - M1 / M2 / B1
# =============================================================================
def _div_ohlcv() -> pd.DataFrame:
    """6 bars of flat 100 with a single ex-date at 2024-01-04."""
    return pd.DataFrame({
        "date": pd.to_datetime([f"2024-01-0{i}" for i in range(1, 7)]),
        "open": [100.0] * 6,
        "max": [101.0] * 6,
        "min": [99.0] * 6,
        "close": [100.0] * 6,
        "volume": [1000.0] * 6,
    })


def test_cash_dividend_does_not_distort_historical_volume():
    """M1: a cash dividend returns cash - the share count is unchanged, so pre-ex
    volume must not move at all. The old code divided volume by the PRICE factor
    (95/100 = 0.95), inflating every pre-ex bar by ~5.3% (a 5% yield). This branch
    had NO test coverage before this test."""
    from core.dividend import adjust_price_for_dividends

    div = pd.DataFrame({"date": pd.to_datetime(["2024-01-04"]),
                        "cash_dividend": [5.0], "stock_dividend": [0.0]})
    r = adjust_price_for_dividends(_div_ohlcv(), div)

    vols = r["volume"].tolist()
    assert all(v == pytest.approx(1000.0) for v in vols), f"cash dividend distorted volume: {vols}"
    # the price side must still be back-adjusted (100 -> 95 before the ex-date)
    assert r["close"].iloc[0] == pytest.approx(95.0), "price back-adjustment regressed"
    assert r["close"].iloc[5] == pytest.approx(100.0)


def test_stock_dividend_still_scales_historical_volume_by_share_count():
    """M1 control: a stock dividend DOES create shares, so pre-ex volume must scale
    up by (1 + ratio) = 1.03 for 30-per-1000. Guards against over-correcting M1."""
    from core.dividend import adjust_price_for_dividends

    div = pd.DataFrame({"date": pd.to_datetime(["2024-01-04"]),
                        "cash_dividend": [0.0], "stock_dividend": [30.0]})
    r = adjust_price_for_dividends(_div_ohlcv(), div)

    assert r["volume"].iloc[0] == pytest.approx(1030.0), r["volume"].tolist()
    assert r["volume"].iloc[5] == pytest.approx(1000.0), r["volume"].tolist()
    assert r["close"].iloc[0] == pytest.approx(100.0 / 1.03, abs=1e-2)


def test_cornish_fisher_var_tightens_with_the_requested_alpha():
    """M2: `z` was hardcoded to the 5% quantile (-1.644853), so Cornish-Fisher VaR
    came out IDENTICAL for alpha=0.05 and alpha=0.01 while the historical simulation
    correctly tightened to the 1% tail - a systematic underestimate of 1% tail risk."""
    from core.tail_risk_allocator import TailRiskAllocator

    rets = [0.010, -0.020, -0.015, 0.005, -0.030, 0.002, -0.012, -0.008, 0.004, -0.025,
            -0.018, 0.006, -0.022, -0.011, 0.003, -0.028, -0.016, 0.001, -0.020, -0.014]
    r05 = TailRiskAllocator.calculate_cvar(rets, alpha=0.05)
    r01 = TailRiskAllocator.calculate_cvar(rets, alpha=0.01)

    assert r05["confidence_pct"] == 95.0 and r01["confidence_pct"] == 99.0
    assert r05["cornish_fisher_var_pct"] > 0.0
    assert r01["cornish_fisher_var_pct"] > r05["cornish_fisher_var_pct"], (
        f"CF-VaR did not tighten with alpha ({r01['cornish_fisher_var_pct']} vs "
        f"{r05['cornish_fisher_var_pct']}) - z is likely hardcoded again"
    )


def test_beta_uses_a_single_degrees_of_freedom_convention():
    """B1: np.cov defaults to ddof=1 but np.var defaults to ddof=0, so beta was
    inflated by n/(n-1) (+25% at n=5, +0.4% at n=252). A book identical to its
    benchmark must report beta == 1.0 exactly."""
    from taiwan_strategy.report.benchmark import calculate_benchmark_metrics

    eq = [1000.0, 1010.0, 1005.0, 1020.0, 1015.0, 1030.0, 1025.0]
    dates = pd.to_datetime([f"2024-01-0{i}" for i in range(1, 8)])
    port = pd.DataFrame({"date": dates, "total_equity": eq})
    bench = pd.DataFrame({"date": dates, "close": eq})       # identical -> true beta 1.0

    m = calculate_benchmark_metrics(port, bench)
    assert m["beta"] == pytest.approx(1.0, abs=1e-9), (
        f"beta of a self-replicating book was {m['beta']} (ddof mismatch inflates it)"
    )


# =============================================================================
# Math audit U2 / U3 / U4 / U7 (docs/QUANT_AUDIT_MATH_2026-10-12.md 6.4)
# =============================================================================
def _risk_assets(weights):
    from core.factor_risk_model import FactorRiskEngine

    return [
        {
            "symbol": f"S{i}",
            "weight": w,
            "exposures": FactorRiskEngine.compute_asset_factor_exposures(
                beta=1.1, momentum_return_pct=1.0, volatility_ann_pct=25.0
            ),
        }
        for i, w in enumerate(weights)
    ]


def test_portfolio_risk_does_not_renormalize_away_cash():
    """U2: the weights handed in are CAPITAL fractions, so a half-cash book must
    report HALF the volatility of the fully-invested one. The old code renormalised
    w to sum to 1, silently grossing a 50% cash book up by 1/0.5 - the printed vol
    was 2x reality. Cash carries no risk, so [0.3, 0.2] is exactly 0.5 * [0.6, 0.4]."""
    from core.factor_risk_model import FactorRiskEngine

    full = FactorRiskEngine.decompose_portfolio_risk(_risk_assets([0.6, 0.4]))
    half_cash = FactorRiskEngine.decompose_portfolio_risk(_risk_assets([0.3, 0.2]))

    assert full["data_ok"] is True and half_cash["data_ok"] is True
    assert half_cash["total_portfolio_vol_ann_pct"] == pytest.approx(
        full["total_portfolio_vol_ann_pct"] * 0.5, abs=0.05
    ), (
        "cash was normalised away: a 50% cash book reported the fully-invested risk "
        f"({half_cash['total_portfolio_vol_ann_pct']} vs {full['total_portfolio_vol_ann_pct']})"
    )
    # factor/specific SPLIT is scale-invariant - only the level should have moved
    assert half_cash["specific_risk_pct"] == pytest.approx(
        full["specific_risk_pct"], abs=0.1
    )


def test_portfolio_risk_refuses_invalid_weights_instead_of_reporting_zero_risk():
    """U2: an all-zero/negative weight vector is an INVALID book, not a riskless one.
    The old code forced total_w=1 and answered "vol 0%, specific risk 100%" (fail-open)."""
    from core.factor_risk_model import FactorRiskEngine

    out = FactorRiskEngine.decompose_portfolio_risk(_risk_assets([0.0, 0.0]))
    assert out["data_ok"] is False
    assert out["total_portfolio_vol_ann_pct"] is None, "0.0 would read as zero risk"
    assert out["specific_risk_pct"] is None
    assert "INVALID_WEIGHTS" in out["error"]


def test_cvar_refuses_to_fabricate_tail_risk_from_a_tiny_sample():
    """U3: n<10 used to return invented var=3.0 / cvar=5.0 / std=2.0 / cf=3.5, which
    no caller can distinguish from measured numbers. Keys stay (no KeyError) but the
    risk fields are None, plus an explicit data_ok=False."""
    from core.tail_risk_allocator import TailRiskAllocator

    r = TailRiskAllocator.calculate_cvar([0.01, -0.02, 0.005], alpha=0.05)
    assert r["observations"] == 3
    assert r["data_ok"] is False
    for k in ("var_95_pct", "cvar_95_pct", "std_dev_pct", "cornish_fisher_var_pct"):
        assert r[k] is None, f"{k} is still a fabricated number"
    assert "DATA_UNAVAILABLE" in r["error"]

    # no over-refusal: a sufficient sample is still measured and flagged ok
    good = TailRiskAllocator.calculate_cvar([0.01, -0.02, 0.004, -0.011] * 5, alpha=0.05)
    assert good["data_ok"] is True
    assert good["cvar_95_pct"] is not None


def test_tail_risk_audit_does_not_divide_none_on_nan_heavy_returns():
    """U3 follow-through: audit_portfolio_tail_risk only checks the RAW series length
    (>=10), while calculate_cvar filters NaN/inf first - so the degraded branch is
    genuinely reachable through this caller. It must refuse, not TypeError on None/100."""
    from core.tail_risk_allocator import TailRiskAllocator

    rets = {"A": [0.01, float("nan")] * 8}      # 16 raw entries, only 8 valid
    out = TailRiskAllocator.audit_portfolio_tail_risk(rets)
    assert out["is_compliant"] is False
    assert out["portfolio_cvar_95_pct"] is None
    assert out["cvar_details"]["data_ok"] is False
    assert "DATA_UNAVAILABLE" in out["verdict"]


def test_commission_applies_the_minimum_fee_floor():
    """U4: evaluate_order_cost omitted the NT$20 minimum commission, so a tiny order's
    friction_bps was understated by thousands of times. This repo's other three costing
    paths (broker_shioaji / oms.risk_gate / trading_friction) floor the fee AFTER the
    discount - this engine must agree."""
    from core.institutional_friction_engine import InstrumentType, TaiwanFrictionEngine
    from core.trading_constants import BROKER_MIN_COMMISSION_TWD

    eng = TaiwanFrictionEngine()
    tiny = eng.evaluate_order_cost(
        InstrumentType.STOCK, False, 100.0, 1.0, 1_000_000.0, 0.02
    )
    assert tiny["commission"] == pytest.approx(BROKER_MIN_COMMISSION_TWD), tiny

    # a large order clears the floor by a wide margin and must be untouched by it
    big = eng.evaluate_order_cost(
        InstrumentType.STOCK, False, 100.0, 10_000.0, 1_000_000.0, 0.02
    )
    raw = 100.0 * 10_000.0 * eng.commission_rate
    assert raw > BROKER_MIN_COMMISSION_TWD, "fixture must exercise the non-floor branch"
    assert big["commission"] == pytest.approx(round(raw, 2))

    # a zero-share order never incurred a fee -> must not be charged a floor either
    zero = eng.evaluate_order_cost(
        InstrumentType.STOCK, False, 100.0, 0.0, 1_000_000.0, 0.02
    )
    assert zero["commission"] == 0.0


def test_min_commission_has_a_single_definition():
    """U4 SSOT: the floor is defined once, in the authoritative friction engine, and
    trading_constants merely re-exports it - otherwise the two can drift apart again."""
    from core.institutional_friction_engine import TaiwanFrictionEngine
    from core.trading_constants import BROKER_MIN_COMMISSION_TWD

    assert BROKER_MIN_COMMISSION_TWD == TaiwanFrictionEngine.MIN_COMMISSION_TWD


def test_dividend_adjust_failure_is_marked_not_silent(monkeypatch):
    """U7: `except Exception: return df_x` returned the raw (un-adjusted) frame with no
    marker at all, so an adjustment failure was indistinguishable from success and the
    ex-date gap silently polluted ATR/volatility. It must now be logged and tagged."""
    from core import data_loader as dl

    def _boom(*_a, **_k):
        raise RuntimeError("simulated dividend table failure")

    monkeypatch.setattr(dl, "adjust_price_for_dividends", _boom)

    df = _div_ohlcv()
    out = dl._apply_dividend_adjust(df)

    assert out["close"].tolist() == df["close"].tolist(), "must still return the raw frame"
    assert out.attrs.get("dividend_adjustment_degraded") is True
    assert out.attrs.get("dividend_adjustment_source") == "fallback_raw"
    assert "simulated dividend table failure" in out.attrs.get("dividend_adjustment_error", "")
