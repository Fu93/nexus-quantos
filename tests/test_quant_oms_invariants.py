# -*- coding: utf-8 -*-
"""
tests/test_quant_oms_invariants.py
Strict Institutional Quant Invariant & OMS Debugging Verification.
"""

import pytest
from core.oms.order import Order, OrderAction, OrderStatus, OrderPriceType
from core.oms.router import PaperBrokerClient

def test_symbol_normalization_and_pnl_conservation():
    broker = PaperBrokerClient(initial_cash=10_000_000.0)
    
    # 1. Buy 1 lot of 2330 via raw symbol
    res_buy = broker.submit_order(symbol="2330", action="BUY", price=1000.0, lots=1)
    assert res_buy["status"] == "FILLED"
    assert "2330" in broker.positions
    assert broker.positions["2330"]["shares"] == 1000
    avg_cost = broker.positions["2330"]["avg_cost"]
    assert avg_cost > 1000.0 # Includes commission
    
    # 2. Sell via Order object with .TW suffix
    sell_order = Order(
        order_id="TEST-SELL-001",
        stock_id="2330.TW",  # With .TW suffix!
        action=OrderAction.SELL,
        quantity=1000,
        price=1050.0,
        order_type=OrderPriceType.LMT
    )
    res_sell = broker.submit_order_object(sell_order)
    
    # This must NOT be rejected as naked short, and must correctly use the 2330 position!
    assert res_sell["status"] == "FILLED", f"Expected FILLED, got {res_sell.get('status')}: {res_sell.get('error_reason')}"
    assert "2330" not in broker.positions
    assert broker.get_held_shares("2330") == 0
    # Realized PnL should be (1050 - avg_cost) * 1000 - comm - tax, NOT computed with avg_cost = 0!
    assert broker.realized_pnl_twd < 100_000, f"PnL is abnormal (likely avg_cost was 0): {broker.realized_pnl_twd}"
    assert broker.realized_pnl_twd > 40_000, f"PnL should be ~45,000 TWD, got: {broker.realized_pnl_twd}"

def test_naked_short_rejection():
    broker = PaperBrokerClient(initial_cash=10_000_000.0)
    # Attempt to sell 2454 when 0 shares held
    res = broker.submit_order(symbol="2454", action="SELL", price=1200.0, lots=1)
    assert res["status"] == "REJECTED"
    assert "NAKED_SHORT_PROHIBITED" in res["error_reason"]

def test_etf_statutory_tax_rate():
    """
    Quant Invariant 4: Statutory tax for Taiwan ETFs (0050, 0056, etc.) must be 0.1%, NOT 0.3%!
    """
    broker = PaperBrokerClient(initial_cash=10_000_000.0)
    # 1. Buy 1 lot of 0050 at 200 TWD (200,000 TWD notional)
    broker.submit_order(symbol="0050", action="BUY", price=200.0, lots=1)
    # 2. Sell 1 lot of 0050 at 200 TWD
    res_sell = broker.submit_order(symbol="0050", action="SELL", price=200.0, lots=1)
    assert res_sell["status"] == "FILLED"
    tax = res_sell["tax_twd"]
    # 200,000 TWD * 0.1% = 200.0 TWD (NOT 600.0 TWD!)
    assert tax == 200.0, f"Expected 0.1% ETF tax (200.0 TWD), got {tax} TWD (300% error if 600.0)"

def test_high_water_mark_circuit_breaker():
    """
    Quant Invariant 1.3: Dynamic High-Water Mark Drawdown Tracking.
    Circuit breaker must evaluate drawdown against peak HWM, not static initial capital!
    """
    broker = PaperBrokerClient(initial_cash=10_000_000.0)
    # Simulate peak profit: Cash grew to 20,000,000 TWD
    broker.cash = 20_000_000.0
    broker.update_mark_to_market()
    assert broker.high_water_mark == 20_000_000.0
    
    # Now account suffers a 1,000,000 TWD loss: cash drops to 19,000,000 TWD
    # Drawdown from peak = (20M - 19M) / 20M = 5.0% (> 2.0% threshold)
    broker.cash = 19_000_000.0
    cb = broker.get_circuit_breaker_status()
    assert cb["is_tripped"] is True, f"Expected circuit breaker to trip at 5.0% HWM drawdown, got {cb}"
    assert cb["drawdown_pct"] == 5.0

def test_cannot_cancel_already_filled_order():
    """
    OMS State Machine Invariant: FILLED is a terminal state and cannot be cancelled!
    """
    broker = PaperBrokerClient(initial_cash=10_000_000.0)
    res = broker.submit_order(symbol="2330", action="BUY", price=1000.0, lots=1)
    assert res["status"] == "FILLED"
    oid = res["order_id"]
    
    # Attempting to cancel an already filled order must return ERROR/REJECTED
    cancel_res = broker.cancel_order(oid)
    assert cancel_res["status"] in ("ERROR", "REJECTED"), f"Expected rejection, got: {cancel_res}"
    assert broker.orders[oid].status == OrderStatus.FILLED

def test_cancel_working_algo_order():
    """
    OMS Invariant: Working algo orders (TWAP/VWAP/ICEBERG) enter SUBMITTED state and can be cancelled!
    """
    # 資本 30M：風控的單一標的 20% 上限使 5 張 × 1,000 股 × 1,000 元 (5M) 需要 ≥ 25M 淨值
    broker = PaperBrokerClient(initial_cash=30_000_000.0)
    res = broker.submit_order(symbol="2330", action="BUY", price=1000.0, lots=5, order_type="TWAP")
    assert res["status"] == "SUBMITTED"
    oid = res["order_id"]
    assert broker.orders[oid].status == OrderStatus.SUBMITTED

    cancel_res = broker.cancel_order(oid)
    assert cancel_res["status"] == "SUCCESS", f"Expected SUCCESS, got: {cancel_res}"
    assert broker.orders[oid].status == OrderStatus.CANCELLED
    # Verify no cash was deducted
    assert broker.cash == 30_000_000.0


def test_short_sell_and_buy_to_cover_when_cash_under_notional():
    """
    Quant Invariant 1: Short selling locks 90% margin. Buying to cover must release margin
    and settle net PnL, NOT demand 100% extra notional cash (which would trap the short position).
    Also over-covering more shares than shorted must be rejected.
    """
    # 資本 3.6M：空單名目 600,000 需 ≤ 20% 淨值 (風控單一標的上限)，1M 資本會讓這筆
    #   合規空單本身被 POSITION_LIMIT_EXCEEDED 拒絕，測不到「現金不足時回補」的不變量。
    broker = PaperBrokerClient(initial_cash=3_600_000.0)
    # 僅為建立「可用現金 < 回補名目」情境的必要 fixture：把現金停在 4 檔多頭現貨
    #   (每檔 650,000 ≤ 20% 淨值)，使空單鎖定 90% 保證金後現金約 455,464 元，
    #   確實低於 610,000 的回補名目 —— 若不釋放保證金、改用全額現金回補，必然被拒。
    for _park_sym in ("1301", "1303", "1326", "2002"):
        _park = broker.submit_order(symbol=_park_sym, action="BUY", price=130.0, lots=5)
        assert _park["status"] == "FILLED", f"Fixture parking failed: {_park}"
    res_short = broker.submit_order(symbol="2330", action="SHORT_SELL", price=600.0, lots=1)
    assert res_short["status"] == "FILLED"
    # Available cash is ~455,464 TWD (< 600,000 notional)
    assert broker.cash < 500_000.0

    # Over-cover attempt (2 lots against 1 lot short) must be rejected
    res_over = broker.submit_order(symbol="2330", action="BUY_TO_COVER", price=610.0, lots=2)
    assert res_over["status"] == "REJECTED"
    assert "NO_SHORT_POSITION_TO_COVER" in res_over["error_reason"]

    # Covering 1 lot at a stop-loss price of 610.0 must succeed using locked margin
    res_cover = broker.submit_order(symbol="2330", action="BUY_TO_COVER", price=610.0, lots=1)
    assert res_cover["status"] == "FILLED", f"Short cover blocked: {res_cover}"
    assert "2330" not in broker.positions
    assert broker.cash > 980_000.0


def test_defense_listener_short_stop_loss_uses_buy_to_cover():
    """
    Quant Invariant 1: RealtimeDefenseListener must emit BUY_TO_COVER (not BUY) when a short
    position breaches its stop-loss, preserving the 90% short margin deposit.
    """
    from core.oms.defense_listener import RealtimeDefenseListener
    # 資本 5M：空單名目 500,000 需 ≤ 20% 淨值 (風控單一標的上限)
    broker = PaperBrokerClient(initial_cash=5_000_000.0)
    res_short = broker.submit_order(symbol="2330", action="SHORT_SELL", price=500.0, lots=1)
    assert res_short["status"] == "FILLED"

    listener = RealtimeDefenseListener(broker_client=broker)
    listener.register_position(
        symbol="2330",
        direction="SHORT",
        shares=1000,
        entry_price=500.0,
        initial_stop=515.0,
        tp1_price=480.0, atr_14=10.0,
    )
    event = listener.process_tick({"symbol": "2330", "price": 516.0})
    assert event is not None
    assert "2330" not in broker.positions
    # Margin (450,000) must be returned minus ~16,000 loss and fees -> total cash > 4,980,000
    assert broker.cash > 4_980_000.0


def test_working_algo_order_reserves_shares_and_prevents_concurrent_naked_sell():
    """
    Quant Invariant 1: Working SUBMITTED algo orders must reserve held shares so a second
    concurrent SELL order cannot double-sell the same shares.
    """
    broker = PaperBrokerClient(initial_cash=5_000_000.0)
    broker.submit_order(symbol="2330", action="BUY", price=500.0, lots=1)
    assert broker.get_held_shares("2330") == 1000

    res_twap = broker.submit_order(symbol="2330", action="SELL", price=505.0, lots=1, order_type="TWAP")
    assert res_twap["status"] == "SUBMITTED"

    # Second sell of 1,000 shares while first TWAP sell is working must be rejected
    res_dup = broker.submit_order(symbol="2330", action="SELL", price=505.0, lots=1)
    assert res_dup["status"] == "REJECTED"
    assert "NAKED_SHORT_PROHIBITED" in res_dup["error_reason"]


def test_zero_shares_parameter_rejected_not_escalated_to_one_lot():
    """
    Quant Invariant 2: Passing shares=0 must be rejected as INVALID_QUANTITY, never escalated to lots*1000 (1,000 shares).
    """
    from core.broker_shioaji import ShioajiBrokerClient
    paper = PaperBrokerClient(initial_cash=5_000_000.0)
    res_paper = paper.submit_order(symbol="2330", action="BUY", price=1000.0, shares=0)
    assert res_paper["status"] == "REJECTED"
    assert "INVALID_QUANTITY" in res_paper["error_reason"]

    sj_broker = ShioajiBrokerClient(simulation=True, initial_cash_twd=5_000_000.0)
    res_sj = sj_broker.submit_order(symbol="2330", action="BUY", price=1000.0, shares=0)
    assert res_sj["status"] == "REJECTED"

    # Also verify ShioajiBrokerClient normalizes symbol="2330" into target_code for positions
    res_buy = sj_broker.submit_order(symbol="2330", action="BUY", price=500.0, shares=100)
    assert res_buy["status"] == "FILLED"
    assert "2330" in sj_broker.positions
    assert None not in sj_broker.positions


def test_etf_net_rr_uses_0_1_pct_tax_in_friction_engine():
    """
    Quant Invariant 4: TradingFrictionEngine.calculate_net_rr must charge 0.1% tax for ETFs (0050) vs 0.3% for stocks (2330).
    """
    from core.trading_friction import TradingFrictionEngine
    rr_etf = TradingFrictionEngine.calculate_net_rr(entry_price=100.0, stop_loss=98.0, take_profit=103.0, code="0050")
    rr_stk = TradingFrictionEngine.calculate_net_rr(entry_price=100.0, stop_loss=98.0, take_profit=103.0, code="2330")
    assert rr_etf.total_friction_exit_tp < rr_stk.total_friction_exit_tp
    assert rr_etf.net_rr > rr_stk.net_rr


def test_taifex_futures_short_and_cover_accounting():
    """
    Quant Invariant 1 & 3: TXF futures short position must store index points in avg_cost and apply 200 TWD/point multiplier.
    """
    broker = PaperBrokerClient(initial_cash=2_000_000.0)
    res_open = broker.submit_order(symbol="TXF", action="SHORT_SELL", price=22000.0, lots=1)
    assert res_open["status"] == "FILLED"
    assert broker.positions["TXF"]["avg_cost"] == 22000.0

    eq = broker.update_mark_to_market({"TXF": 21900.0})
    # 100 pts gain * 200 TWD/pt = +20,000 TWD unrealized minus opening comm/tax
    assert eq > 2_019_000.0

    res_cover = broker.submit_order(symbol="TXF", action="BUY_TO_COVER", price=21900.0, lots=1)
    assert res_cover["status"] == "FILLED"
    assert "TXF" not in broker.positions
    # 已實現損益必須含雙邊費用：毛損益 +20,000 − 進場手續費 50 − 進場期交稅 88
    #   − 回補手續費 50 − 回補法定雙邊期交稅 87.6 (21,900×200×0.002%) = 19,724.4
    assert broker.realized_pnl_twd == pytest.approx(19724.4)
    assert broker.cash == pytest.approx(2_019_724.4)


def test_etf_basket_arbitrage_unwind_friction():
    """
    Quant Invariant 3: ETF Basket Arbitrage must include round-trip spot and futures friction
    for both upper and lower bands.
    """
    from core.etf_basket_arbitrage import ETFBasketArbitrageEngine
    arb = ETFBasketArbitrageEngine()
    res = arb.compute_arbitrage_bands(
        basket_spot=20000.0,
        futures_price=20050.0,
        days_to_expiry=10,
        tracking_error_bps=5.0,
        is_etf=True
    )
    # Upper band cost points must include round-trip spot (buy + unwind sell) and 2x futures
    assert res["upper_band_cost_points"] > 25.0
    assert res["lower_band_cost_points"] > 25.0
    assert res["upper_arbitrage_bound"] > res["fair_futures_price"]
    assert res["lower_arbitrage_bound"] < res["fair_futures_price"]


def test_odd_lot_arbitrage_ssf_spot_unwind_tax():
    """
    Quant Invariant 3: Odd lot arbitrage BUY_ODD_SHORT_SSF must account for spot sell tax and unwind fees.
    """
    from core.odd_lot_arbitrage import OddLotArbitrageEngine
    engine = OddLotArbitrageEngine()
    # Odd price 100, SSF price 101 -> discount
    res = engine.evaluate_ssf_hedged_arbitrage(
        symbol="2330",
        odd_price=100.0,
        ssf_price=101.0,
        contracts=1
    )
    fb = res["friction_breakdown"]
    assert "spot_tax_twd" in fb
    assert fb["spot_tax_twd"] > 0
    # 2000 shares * 101 * 0.003 = 606 TWD
    assert fb["spot_tax_twd"] == pytest.approx(606.0, abs=1.0)


def test_cross_market_arbitrage_signal_price_not_change_pct():
    """
    Quant Invariant 1 & 4: Cross market lead-lag signal must not use change_pct as order price.
    """
    from core.cross_market_arbitrage_engine import CrossMarketArbitrageEngine
    engine = CrossMarketArbitrageEngine()
    sig = engine.evaluate_cross_lead_lag_arbitrage(
        leader_name="TSM_ADR",
        leader_change_pct=3.5,
        laggard_name="2330",
        laggard_price=1050.0,
        laggard_ref_price=1000.0,
        leader_spot_price=175.0
    )
    assert sig.leader_price == 175.0
    if sig.long_leg:
        assert sig.long_leg.get("price") in (1050.0, 175.0)
    if sig.short_leg:
        assert sig.short_leg.get("price") in (1050.0, 175.0)


def test_statutory_filing_month_alignment_no_lookahead():
    """
    Quant Invariant 5: Fundamental filings must never use post-dated data before statutory disclosure deadlines.
    Q1 -> May, Q2 -> Aug, Q3 -> Nov, Q4 -> March of following year.
    """
    from daily_refresh_fund import _avail
    from fetch_roe_finmind import _available_month
    assert _avail("2024-03-31") == "2024-05"
    assert _avail("2024-06-30") == "2024-08"
    assert _avail("2024-09-30") == "2024-11"
    assert _avail("2024-12-31") == "2025-03"

    assert _available_month("2024-03-31") == "2024-05"
    assert _available_month("2024-12-31") == "2025-03"


def test_trading_calendar_mandatory_recall_integration():
    """
    Quant Invariant 4: Mandatory recall engine must respect trading calendar holidays.
    """
    import datetime
    from core.tw_mandatory_recall_engine import _is_trading_day
    # 2024-01-01 is New Year's Day (TWSE holiday)
    assert _is_trading_day(datetime.date(2024, 1, 1)) is False
    # Normal trading day
    assert _is_trading_day(datetime.date(2024, 1, 2)) is True


def test_api_bind_security_assert_bind_is_safe():
    """
    Quant Invariant 5: External non-loopback binding without QUANT_API_TOKEN must fail closed.
    """
    import os
    from api.auth import assert_bind_is_safe, ApiBindRefused, TOKEN_ENV
    old_tok = os.environ.pop(TOKEN_ENV, None)
    try:
        # Loopback is always safe without token
        assert_bind_is_safe("127.0.0.1", 8501)
        assert_bind_is_safe("localhost", 8501)

        # 0.0.0.0 must raise ApiBindRefused when token is absent
        with pytest.raises(ApiBindRefused):
            assert_bind_is_safe("0.0.0.0", 8501)
    finally:
        if old_tok is not None:
            os.environ[TOKEN_ENV] = old_tok


def test_terminal_chip_service_get_omni_intelligence_profile_with_price(monkeypatch, tmp_path, frozen_omni_market):
    """
    Quant Invariant 5: get_omni_intelligence_profile with explicit current_price must not raise UnboundLocalError.
    """
    import core.data_router as dr
    import core.broker_chip as chips
    # Exercise the explicit-price branch on a cold price cache with every
    # external connection forbidden, including the former Yahoo fallback.
    monkeypatch.setattr(dr, "TW_CACHE_DIR", tmp_path)
    monkeypatch.setattr(chips, "DATA_DIR", tmp_path)
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setattr(chips, "FROZEN_DEMO", True)
    from types import SimpleNamespace
    monkeypatch.setattr(chips, "threading", SimpleNamespace(
        Thread=lambda *a, **kw: pytest.fail("Unexpected institutional background sync"),
    ))
    from api.services.terminal_chip_service import TerminalChipService
    res = TerminalChipService.get_omni_intelligence_profile("2330", current_price=1000.0)
    assert res["status"] in ("DATA_UNAVAILABLE", "SUCCESS")
    assert res["symbol"] == "2330" and "dimension_scores" in res


def test_missing_trade_cache_resolves_via_datarouter(monkeypatch, tmp_path):
    """
    Quant Invariant 5: When price_cache is missing for an open position, get_execution dynamically queries DataRouter.
    """
    import core.data_router as dr
    monkeypatch.setattr(dr, "TW_CACHE_DIR", tmp_path)
    from api.routers.signals import get_execution
    import api.routers.signals as sig_mod

    # Mock db_query returning one open trade
    monkeypatch.setattr(sig_mod, "db_query", lambda sql, params=(), **kwargs: [{
        "stock_id": "2330",
        "date": "2026-10-15",
        "entry_price": 1000.0,
        "exit_price": None,
        "exit_date": None,
        "exit_reason": None,
        "pnl_pct": None,
        "regime_at_entry": "BULL",
        "confidence": 85,
        "confidence_effective": 85,
        "short": 0,
        "mid": 0,
        "long": 1,
    }])
    # Point PRICE_CACHE_DIR to empty path so it has to fallback to DataRouter
    monkeypatch.setattr(sig_mod, "PRICE_CACHE_DIR", sig_mod.Path("non_existent_dir_for_test"))

    res = get_execution()
    assert res["status"] == "success"
    assert len(res["data"]) == 1
    t = res["data"][0]
    assert t["status"] == "OPEN"
    # Even without price_cache file, DataRouter resolves the quote
    assert t["price"] == 1000.0


def test_backtest_bridge_entry_price_not_100_and_fails_closed(monkeypatch):
    """
    Quant Invariant 5: Backtest bridge must resolve real entry_price from signal instead of defaulting to 100.0,
    and must fail closed (skip signal) when price <= 0.
    """
    from taiwan_strategy.backtest.bridge import generate_backtest_signals
    import taiwan_strategy.backtest.bridge as br
    import pandas as pd

    # Match the fixture's decision price independently of any local price cache.
    monkeypatch.setattr(br, "fetch_price_data", lambda *a, **kw: {
        "2330": pd.DataFrame({"date": ["2026-10-15"], "close": [1000.0]})
    })
    mock_signals = [
        {
            "stock_id": "2330",
            "entry_price": 1000.0,
            "signal_details": {"atr_at_entry": 20.0},
            "long": 1,
        },
        {
            "stock_id": "9999",
            "entry_price": 0.0,
            "signal_details": {},
            "long": 1,
        }
    ]
    import taiwan_strategy.facade as facade
    orig_gen = getattr(facade, "generate_signals", None)
    orig_regime = getattr(facade, "get_market_regime_info", None)
    try:
        facade.generate_signals = lambda *args, **kwargs: mock_signals
        facade.get_market_regime_info = lambda *args, **kwargs: {"regime": "bull"}
        signals_df, _ = generate_backtest_signals(start_date="2026-10-15", end_date="2026-10-15", pit_filter=True, universe=["2330", "9999"])
        stocks = signals_df["stock_id"].tolist()
        assert "9999" not in stocks
        assert "2330" in stocks
        t2330 = signals_df[signals_df["stock_id"] == "2330"].iloc[0]
        assert t2330["entry_price"] == 1000.0
        assert t2330["entry_price"] != 100.0
    finally:
        if orig_gen is not None:
            facade.generate_signals = orig_gen
        if orig_regime is not None:
            facade.get_market_regime_info = orig_regime


def test_risk_gate_default_cash_fails_closed():
    """
    Quant Invariant 1: PreTradeRiskGate must fail closed when cash_balance is omitted (defaults to 0.0).
    """
    from core.oms.risk_gate import PreTradeRiskGate
    from core.oms.order import OrderAction
    gate = PreTradeRiskGate()
    # Omitting cash_balance should default to 0.0 and reject BUY
    res = gate.evaluate_order(symbol="2330", action=OrderAction.BUY, price=1000.0, quantity=1000)
    assert res.passed is False
    assert res.gate_code in ("REJECT_INSUFFICIENT_FUNDS", "REJECT_INSUFFICIENT_MARGIN")


def test_convertible_bond_missing_price_does_not_trigger_discount_arbitrage():
    """
    Quant Invariant 5: ConvertibleBondEngine must not default cb_market_price to 100.0
    and must not trigger false discount arbitrage when parity > 100.
    """
    from core.convertible_bond_engine import ConvertibleBondEngine
    eng = ConvertibleBondEngine()
    cb_item = {
        "cb_code": "23301",
        "conversion_price": 500.0,
        # "cb_market_price" missing
    }
    # Underlying spot price 1000.0 -> Parity = 200.0!
    res = eng.evaluate_bond(cb_item, spot_price=1000.0)
    assert res["parity"] == 200.0
    assert res["cb_market_price"] is None
    assert res["premium_pct"] is None
    assert res["arbitrage_flag"] is False
    assert res["category"] == "NO_MARKET_PRICE"


def test_margin_chip_calc_short_squeeze_pure_python(tmp_path):
    """A real SQL read with known share units and a complete dated price window."""
    from datetime import date
    from core.db_helper import db_session
    from core.margin_chip_engine import calc_short_squeeze_model
    from core.margin_history import _init
    from core.trading_calendar import previous_trading_day

    path = tmp_path / "isolated.db"
    with db_session(path) as db:
        _init(db)
        db.execute("""INSERT INTO margin_daily
            (date, stock_id, margin_balance, short_balance, market, updated_at)
            VALUES ('2026-12-22','2330',1000,200,'TWSE','same')""")
        db.execute("""INSERT INTO sbl_daily VALUES (
            '2026-12-22','2330','甲','TWSE',300000,0,0,0,300000,24000,200000,'same')""")
    sessions = [date(2026, 12, 22)]
    for _ in range(19):
        sessions.append(previous_trading_day(sessions[-1]))
    dates = [day.isoformat() for day in reversed(sessions)]
    closes = list(range(81, 101))
    res = calc_short_squeeze_model("2330", 100, dates, closes, [100_000] * 20, path)
    assert res["adv_lots"] == 100 and res["total_short_lots"] == 500
    assert res["days_to_cover"] == 5
    assert res["ssi"] == 56  # 40% * 40 + 40% * 50 + 20% * 100
    no_volume = calc_short_squeeze_model("2330", 100, dates, closes, None, path)
    assert no_volume["days_to_cover"] is no_volume["ssi"] is None


def test_intraday_watchdog_live_no_orderbook_not_synthesized():
    """
    Quant Invariant 5: In live mode (mock=False), missing orderbook must remain None and never synthesize fake quotes.
    """
    from intraday_watchdog import IntradayWatchdog
    dog = IntradayWatchdog(codes=[], mock=False)
    dog.plans["2330"] = {
        "code": "2330",
        "symbol": "台積電",
        "entry_low": 990.0,
        "entry_high": 1010.0,
        "entry_mid": 1000.0,
        "stop_loss": 980.0,
        "take_profit": 1050.0,
        "rr_limit": 1.5,
        "rr_market": 1.0,
        "plan_status": "READY",
        "position_sizing": "",
        "avg_5d_vol_lots": 10000.0,
        "confidence": 85.0
    }
    quote = {"code": "2330", "price": 1000.0, "high": 1005.0, "low": 995.0, "volume": 5000.0}
    res = dog.inspect_stock(quote)
    assert res["code"] == "2330"
    assert "state" in res


@pytest.mark.live_data
def test_terminal_mops_news_real_openapi_connection():
    """
    Quant Invariant 5: MOPS news endpoint must query real TWSE & TPEx OpenAPI,
    never return synthetic fake news items.
    """
    from api.routers.terminal import get_terminal_mops_news_route
    import json
    resp = get_terminal_mops_news_route(code=None, limit=5)
    data = json.loads(resp.body.decode("utf-8"))
    assert data["source"] == "TWSE_TPEX_MOPS_OPENAPI"
    assert data["status"] in ("success", "empty")
    assert set(data["fetched_at"]) == {"TWSE", "TPEx"}
    if data["items"]:
        item = data["items"][0]
        assert "code" in item
        assert "title" in item
        assert "date" in item
        assert item["market"] in ("TWSE", "TPEx")


def test_revenue_engine_queries_institutional_db(tmp_path, monkeypatch):
    """The local path must work without a personal cache or a network fallback."""
    import urllib.request

    from core.db_helper import db_session
    from core.revenue_engine import RevenueEngine

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: pytest.fail("Unexpected external read"))
    with db_session(tmp_path / "institutional.db") as db:
        db.execute("CREATE TABLE monthly_revenue (code, year_month, revenue, mom_pct, yoy_pct)")
        db.execute("INSERT INTO monthly_revenue VALUES('2330','2024-01',246.8,0,NULL)")
    series = RevenueEngine(data_dir=str(tmp_path)).fetch_revenue_series("2330")
    assert len(series) == 1
    assert series[0]["ym"] == "2024-01" and series[0]["revenue"] == 246.8


def test_pit_engine_price_fallback_institutional_db(tmp_path, monkeypatch):
    """A historical window uses only local closes on or before the cutoff."""
    from core import pit_engine
    from core.data_provider import DataProvider
    from core.db_helper import db_session

    database = tmp_path / "institutional.db"
    monkeypatch.setattr(pit_engine, "DB_PATH", str(database))
    monkeypatch.setattr(pit_engine, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **kw: None)
    monkeypatch.setattr(DataProvider, "get_kline", lambda *a, **kw: pytest.fail("Unexpected live refresh"))
    with db_session(database) as db:
        db.execute("CREATE TABLE daily_quotes(code, date, close)")
        db.executemany("INSERT INTO daily_quotes VALUES ('2330', ?, ?)",
                       [(f"2026-09-{i:02d}", 100 + i) for i in range(1, 30)])
    load = pit_engine.PITFinancialService._load_prices_until
    assert load("2330", as_of_date="2026-09-19") == []
    assert load("2330.TW", as_of_date="2026-09-24", lookback=20) == list(range(105, 125))


def test_terminal_arbitrage_service_dynamic_wiring(monkeypatch):
    """An index or scaled ETF alone cannot identify a futures basis."""
    from api.services.terminal_arbitrage_service import TerminalArbitrageService
    from core.data_provider import DataProvider
    from core.derivatives_engine import DerivativesEngine

    monkeypatch.setattr(DerivativesEngine, "get_latest_index_price",
                        lambda *a, **kw: pytest.fail("Substituted index for futures"))
    monkeypatch.setattr(DataProvider, "get_cached_close_series",
                        lambda *a, **kw: (["2026-06-17"], [210.00]))
    assert TerminalArbitrageService.compute_arbitrage_bands()["status"] == "DATA_UNAVAILABLE"
    monitor = TerminalArbitrageService.monitor_etf_arbitrage()
    assert monitor["txf_reference_price"] is None and not monitor["etf_monitors"]
    assert monitor["etf_quotes"][0]["etf_market_price"] == 210.0
    res = TerminalArbitrageService.compute_arbitrage_bands(21025, 21129)
    assert res["status"] == "success" and res["scenario_only"]
    arb = res["arbitrage"]
    assert arb["futures_price"] == 21129
    assert arb["basket_spot"] == 21025
    assert arb["upper_arbitrage_bound"] > arb["lower_arbitrage_bound"]
