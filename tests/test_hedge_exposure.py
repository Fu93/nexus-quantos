"""Short exposure is a scenario based on the rounded instruments, never an order."""
from datetime import date
import json

import pytest

from core.macro_hedging_engine import HedgeInputUnavailable, MacroHedgingEngine as Hedge
from core.trading_constants import futures_initial_margin


MARKET = [.01, -.02, .012, -.001, .013, .002]


def scenario(**kwargs):
    args = dict(
        market="TW_STOCK", portfolio_capital=500_000., weights=[1.],
        asset_returns_matrix=[MARKET], benchmark_returns=MARKET,
        regime_str="PANIC", txf_price=38_437.38,
    )
    return Hedge.build_hedging_card(**{**args, **kwargs})


def test_zero_contracts_leave_the_portfolio_exposed():
    card = scenario()
    assert card.recommended_hedge_ratio == 1 and card.target_hedge_notional == 500_000.
    assert not card.is_hedging_active and card.post_hedge_net_beta == card.portfolio_gross_beta == 1.
    result = card.taifex_overlay
    assert result.txf_contracts == result.mtx_contracts == result.est_margin_required == 0
    assert result.residual_unhedged_notional == 500_000. and result.hedge_coverage_pct == 0.
    assert result.txf_price == 38_437.38 and result.price_source == "SUPPLIED_POINTS"
    json.dumps(card.to_dict(), allow_nan=False)


def test_uninvested_cash_negative_exposure_and_high_sensitivity_are_preserved():
    cash = scenario(weights=[.25], portfolio_capital=10_000_000., regime_str="BEAR")
    assert cash.portfolio_gross_beta == .25 and cash.target_hedge_notional == 2_000_000.
    assert cash.taifex_overlay.txf_contracts == 0 and cash.taifex_overlay.mtx_contracts == 1
    assert cash.post_hedge_net_beta == pytest.approx(.25 - 38_437.38 * 50 / 10_000_000)
    assert cash.taifex_overlay.est_margin_required == futures_initial_margin("MTX")
    negative = scenario(asset_returns_matrix=[[-x for x in MARKET]])
    assert negative.portfolio_gross_beta == negative.post_hedge_net_beta == -1.
    assert negative.target_hedge_notional == 0. and not negative.is_hedging_active
    zero = scenario(weights=[.8, -.8], asset_returns_matrix=[MARKET, MARKET])
    assert zero.post_hedge_net_beta == 0 and not zero.is_hedging_active
    high = scenario(asset_returns_matrix=[[5*x + .002 for x in MARKET]])
    assert high.portfolio_gross_beta == pytest.approx(5)
    assert high.target_hedge_notional == 2_500_000.


@pytest.mark.parametrize(("units", "tx", "mt"), [
    (0, 0, 0), (.50, 0, 0), (.500001, 0, 1), (1.5, 0, 1), (2.5, 0, 2),
    (3.5, 0, 3), (3.51, 1, 0), (5, 1, 1), (7.99, 2, 0), (251.2, 62, 3),
])
def test_nearest_integer_contracts_carry_ties_and_cash_margin(units, tx, mt):
    target = units * 1_250_000
    plan = Hedge.size_taifex_overlay(target, 25_000)
    assert (plan.txf_contracts, plan.mtx_contracts) == (tx, mt)
    assert plan.effective_hedge_notional + plan.residual_unhedged_notional == pytest.approx(target)
    assert abs(plan.residual_unhedged_notional) <= 625_000
    assert plan.est_margin_required == tx * futures_initial_margin("TXF") + mt * futures_initial_margin("MTX")


def test_overhedge_is_visible_in_signed_beta():
    card = scenario(portfolio_capital=1_000_000., txf_price=25_000.)
    assert card.post_hedge_net_beta == pytest.approx(-.25)
    assert card.taifex_overlay.hedge_coverage_pct == 125
    assert card.taifex_overlay.residual_unhedged_notional == -250_000.
    assert any("轉負" in s for s in card.macro_alerts)


@pytest.mark.parametrize(("bad", "reason"), [
    ({"market": "FUTURE?"}, "UNKNOWN_HEDGE_MARKET"),
    ({"portfolio_capital": 0}, "INVALID_PORTFOLIO_CAPITAL"),
    ({"portfolio_capital": True}, "INVALID_PORTFOLIO_CAPITAL"),
    ({"portfolio_capital": float("inf")}, "INVALID_PORTFOLIO_CAPITAL"),
    ({"weights": [.4, .6]}, "INVALID_PORTFOLIO_WEIGHTS"),
    ({"weights": [float("nan")]}, "INVALID_PORTFOLIO_WEIGHTS"),
    ({"weights": [False]}, "INVALID_PORTFOLIO_WEIGHTS"),
    ({"asset_returns_matrix": [MARKET, MARKET]}, "INVALID_PORTFOLIO_WEIGHTS"),
    ({"asset_returns_matrix": [MARKET[:-1]]}, "UNALIGNED_OBSERVATIONS"),
    ({"asset_returns_matrix": [[float("nan"), *MARKET[1:]]]}, "INVALID_RETURN"),
    ({"benchmark_returns": [-1., *MARKET[1:]]}, "INVALID_RETURN"),
    ({"regime_str": "DATA_UNAVAILABLE"}, "UNKNOWN_MARKET_REGIME"),
    ({"regime_str": "NOT_BULL"}, "UNKNOWN_MARKET_REGIME"),
    ({"regime_str": None}, "MISSING_MARKET_REGIME"),
    ({"benchmark_closes": [False]*60}, "INVALID_BENCHMARK_CLOSE"),
    ({"pc_ratio": float("nan")}, "INVALID_PC_RATIO"),
    ({"foreign_tx_net_oi": 1.5}, "INVALID_FOREIGN_OI"),
    ({"txf_price": float("nan")}, "TXF_PRICE_INVALID"),
    ({"txf_price": 0}, "TXF_PRICE_INVALID"),
    ({"txf_price": 25_000.123}, "TXF_PRICE_INVALID"),
    ({"market": "CRYPTO", "btc_price": 0}, "INVALID_BTC_PRICE"),
    ({"market": "CRYPTO", "leverage": 0}, "INVALID_LEVERAGE"),
    ({"market": "CRYPTO", "funding_rate_8h": float("inf")}, "INVALID_FUNDING_RATE"),
])
def test_unknown_or_invalid_inputs_do_not_create_a_hedge(bad, reason):
    with pytest.raises(HedgeInputUnavailable, match=reason):
        scenario(**bad)


def test_crypto_requires_its_own_price_and_keeps_unsupplied_costs_unknown():
    unavailable = scenario(market="CRYPTO", btc_price=None)
    assert unavailable.status == "DATA_UNAVAILABLE" and unavailable.reason == "BTC_PRICE_UNAVAILABLE"
    assert unavailable.post_hedge_net_beta is None and not unavailable.is_hedging_active
    assert unavailable.crypto_overlay.btc_price is None and unavailable.crypto_overlay.btc_short_qty is None
    card = scenario(market="CRYPTO", portfolio_capital=1_000., btc_price=73_200.)
    assert card.crypto_overlay.btc_short_qty == .0137
    assert card.crypto_overlay.est_margin_required is None and card.crypto_overlay.funding_cost_daily_pct is None
    assert card.post_hedge_net_beta == pytest.approx(1 - .0137 * 73_200 / 1_000.)
    exact = scenario(market="CRYPTO", portfolio_capital=10_000., btc_price=50_000., funding_rate_8h=-.0001, leverage=2.)
    assert exact.crypto_overlay.est_margin_required == 5_000.
    assert exact.crypto_overlay.funding_cost_daily_pct == -.03


def test_only_the_dated_index_is_eligible_on_the_frozen_workspace(tmp_path, monkeypatch):
    from core import paths, risk_inputs
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(paths, "PRICE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(risk_inputs, "settled_session", lambda: date(2026, 12, 21))
    monkeypatch.setattr(risk_inputs, "_cached", lambda *a: pytest.fail("Crossed into an unrelated cache"))
    path = tmp_path / "TAIEX.csv"
    with pytest.raises(HedgeInputUnavailable, match="TXF_PRICE_UNAVAILABLE"):
        scenario(txf_price=None)
    path.write_text("date,close\n2026-12-18,38437.38\n2026-12-22,35000\n")
    plan = scenario(txf_price=None).taifex_overlay
    assert plan.price_source == "TAIEX_CLOSE_PROXY" and plan.price_date == "2026-12-18"
    assert plan.txf_price == 38_437.38
    path.write_text("date,close\n2026-12-18,38437.38\n2026-12-18,35000\n")
    with pytest.raises(HedgeInputUnavailable, match="TXF_PRICE_UNAVAILABLE"):
        scenario(txf_price=None)
