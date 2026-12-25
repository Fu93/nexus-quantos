# -*- coding: utf-8 -*-
"""
台指期保證金維持率 / 追繳 / 強制平倉 (斷頭代沖銷) 不變量測試。

缺口來源: docs/QUANT_AUDIT_2026-10-12.md:135 — 帳戶層級沒有維持率、沒有追繳、沒有強平。
本檔以「反向測試」釘住該機制：每一條都必須在機制被移除或口徑漂移時失敗。

不變量:
  I-1 現貨帳戶不得虛構維持率 (applicable=False)，且不得被斷頭。
  I-2 維持率分子 = 帳戶權益總值（進場保證金不得重複計入），分母 = 原始保證金 × 75% × 口數。
  I-3 維持率 < 100% → 追繳：禁止新增期貨曝險，但平倉/回補必須仍可執行。
  I-4 維持率 < 25% → 斷頭：強制平倉後現金、部位與 realized_pnl 三帳必須對得上。
  I-5 斷頭永不得留下負現金；缺口超出保證金+現金時必須明確記錄 deficit。
  I-6 空單斷頭 = 買進回補，不得課期交稅（與 BUY_TO_COVER 同口徑）。
  I-7 無法計價的保證金部位 (SSOT 查無原始保證金) 一律 fail-closed，不得靜默略過。
  I-8 實盤循環 (OmniMasterOrchestrator) 盯市後必須真的執行保證金檢查。
"""

import json
from types import SimpleNamespace

import pytest

from core.oms.order import Order, OrderAction, OrderStatus
from core.oms.router import PaperBrokerClient
from core.trading_constants import (
    FUTURES_FORCED_LIQUIDATION_RATIO,
    FUTURES_MAINTENANCE_MARGIN_RATIO,
    INDEX_FUTURES_TAX_RATE,
    futures_initial_margin,
    futures_maintenance_margin,
)

PER_CONTRACT_COMM = 50.0


def _broker(cash=310_000.0):
    return PaperBrokerClient(initial_cash=cash)


def _open_long(broker, price=22000.0, lots=1):
    res = broker.submit_order(symbol="TXF", action="BUY", price=price, lots=lots)
    assert res["status"] == "FILLED", res.get("error_reason")
    return res


def test_spot_only_account_has_no_fabricated_maintenance_ratio():
    """I-1: 純現貨帳戶不得虛構期貨維持率，也不得被強制平倉。"""
    broker = _broker(cash=1_000_000.0)
    assert broker.submit_order(symbol="2330", action="BUY", price=100.0, lots=1)["status"] == "FILLED"

    status = broker.get_margin_status()
    assert status["applicable"] is False
    assert status["maintenance_ratio_pct"] is None
    assert status["call_level"] == "OK"
    assert status["maintenance_margin_required_twd"] == 0.0

    events = broker.enforce_margin()
    assert events["liquidated_count"] == 0
    assert events["liquidations"] == []
    assert "2330" in broker.positions


def test_maintenance_ratio_is_account_equity_over_ssot_maintenance_margin():
    """I-2: 維持率口徑 = 權益總值 / (原始保證金 × 75% × 口數)，且保證金不重複計入。"""
    broker = _broker(cash=5_000_000.0)
    _open_long(broker)

    status = broker.get_margin_status()
    required = futures_maintenance_margin("TXF", 1)
    assert required == pytest.approx(
        futures_initial_margin("TXF") * FUTURES_MAINTENANCE_MARGIN_RATIO
    )
    assert status["applicable"] is True
    assert status["maintenance_margin_required_twd"] == pytest.approx(required)

    equity = broker.get_account_summary()["total_equity_twd"]
    assert status["account_equity_twd"] == pytest.approx(equity)
    assert status["maintenance_ratio_pct"] == pytest.approx(equity / required * 100.0)
    # 進場保證金自現金扣除、又經部位權益加回 → 不得重複計入淨值
    assert equity == pytest.approx(
        broker.cash + status["futures_margin_deposit_twd"] + status["futures_unrealized_pnl_twd"]
    )

    # 點值口徑: TXF 200 元/點
    broker.update_mark_to_market({"TXF": 22200.0})
    assert broker.get_margin_status()["futures_unrealized_pnl_twd"] == pytest.approx(200.0 * 200.0)

    # 小台 MTX 50 元/點，且維持保證金基準同樣來自 SSOT
    mtx = _broker(cash=200_000.0)
    assert mtx.submit_order(symbol="MTX", action="BUY", price=22000.0, lots=1)["status"] == "FILLED"
    before = mtx.get_account_summary()["total_equity_twd"]
    after = mtx.update_mark_to_market({"MTX": 22100.0})
    assert after - before == pytest.approx(100.0 * 50.0)
    assert mtx.get_margin_status()["maintenance_margin_required_twd"] == pytest.approx(
        futures_maintenance_margin("MTX", 1)
    )


def test_margin_call_blocks_new_futures_exposure_but_not_exits():
    """I-3: 追繳狀態禁止新增期貨部位，但減倉/平倉必須放行。"""
    broker = _broker(cash=310_000.0)
    _open_long(broker)
    assert broker.get_margin_status()["call_level"] == "OK"

    # 500 點逆風 = -100,000 元 → 維持率跌破 100%
    broker.update_mark_to_market({"TXF": 21500.0})
    status = broker.get_margin_status()
    assert status["maintenance_ratio_pct"] < 100.0
    assert status["call_level"] == "MARGIN_CALL"

    before = (broker.cash, json.dumps(broker.positions, sort_keys=True), broker.realized_pnl_twd)
    blocked = broker.submit_order(symbol="TXF", action="BUY", price=21500.0, lots=1)
    assert blocked["status"] == "REJECTED"
    assert "MARGIN_CALL" in blocked["error_reason"]
    after = (broker.cash, json.dumps(broker.positions, sort_keys=True), broker.realized_pnl_twd)
    assert before == after, "追繳被拒的委託不得動到帳本"

    exit_res = broker.submit_order(symbol="TXF", action="SELL", price=21500.0, lots=1)
    assert exit_res["status"] == "FILLED", exit_res.get("error_reason")
    assert "TXF" not in broker.positions
    assert broker.get_margin_status()["applicable"] is False


def test_forced_liquidation_below_25pct_reconciles_cash_realized_and_position():
    """I-4: 維持率 < 25% 觸發斷頭，且現金/已實現損益/部位三帳守恒。"""
    broker = _broker(cash=310_000.0)
    _open_long(broker)
    cash_before = broker.cash
    realized_before = broker.realized_pnl_twd

    broker.update_mark_to_market({"TXF": 20700.0})   # -1,300 點 = -260,000 元
    status = broker.get_margin_status()
    assert status["maintenance_ratio_pct"] < FUTURES_FORCED_LIQUIDATION_RATIO * 100.0
    assert status["call_level"] == "FORCED_LIQUIDATION"

    events = broker.enforce_margin()
    assert events["liquidated_count"] == 1
    event = events["liquidations"][0]
    assert event["symbol"] == "TXF"
    assert "TXF" not in broker.positions

    expected_net = (20700.0 - 22000.0) * 200.0 - PER_CONTRACT_COMM - 20700.0 * 200.0 * INDEX_FUTURES_TAX_RATE
    assert event["realized_pnl_twd"] == pytest.approx(expected_net)
    assert broker.realized_pnl_twd - realized_before == pytest.approx(expected_net)
    assert broker.cash == pytest.approx(cash_before + futures_initial_margin("TXF") + expected_net)
    assert event["deficit_twd"] == pytest.approx(0.0)
    assert events["call_level"] == "OK"
    assert events["margin_status"]["applicable"] is False


def test_forced_liquidation_on_gap_through_never_leaves_negative_cash():
    """I-5: 跳空穿倉時現金歸零並記錄缺口，絕不出現負現金或悄悄吞掉虧損。"""
    broker = _broker(cash=310_000.0)
    _open_long(broker)
    broker.update_mark_to_market({"TXF": 18000.0})   # -4,000 點 = -800,000 元，遠超保證金+現金

    events = broker.enforce_margin()
    assert events["liquidated_count"] == 1
    event = events["liquidations"][0]
    assert broker.cash >= -1e-9
    assert broker.cash == pytest.approx(0.0)
    assert event["deficit_twd"] > 0.0
    assert event["deficit_twd"] == pytest.approx(
        -(event["cash_before_twd"] + event["released_margin_twd"] + event["realized_pnl_twd"])
    )
    assert "TXF" not in broker.positions


def test_short_liquidation_is_a_cover_and_charges_statutory_two_sided_futures_tax():
    """I-6: 依《期貨交易稅條例》第 2 條，期貨買賣雙邊皆課 0.002% 期交稅（含空單回補斷頭），損益守恆。"""
    broker = _broker(cash=310_000.0)
    opened = broker.submit_order(symbol="TXF", action="SHORT_SELL", price=22000.0, lots=1)
    assert opened["status"] == "FILLED", opened.get("error_reason")
    cash_before = broker.cash
    realized_before = broker.realized_pnl_twd

    broker.update_mark_to_market({"TXF": 23400.0})   # 空單逆風 +1,400 點 = -280,000 元
    status = broker.get_margin_status()
    assert status["positions"][0]["side"] == "SHORT"
    assert status["call_level"] == "FORCED_LIQUIDATION"

    event = broker.enforce_margin()["liquidations"][0]
    assert event["side"] == "SHORT"
    expected_tax = round(23400.0 * 200.0 * INDEX_FUTURES_TAX_RATE, 2)
    assert event["tax_twd"] == pytest.approx(expected_tax)
    expected_net = (22000.0 - 23400.0) * 200.0 - PER_CONTRACT_COMM - expected_tax
    assert event["realized_pnl_twd"] == pytest.approx(expected_net)
    assert broker.realized_pnl_twd - realized_before == pytest.approx(expected_net)
    assert broker.cash == pytest.approx(cash_before + futures_initial_margin("TXF") + expected_net)
    assert broker.cash >= 0.0
    assert "TXF" not in broker.positions


def test_margin_enforcement_is_noop_above_call_level():
    """I-4 反向: 資金充足帳戶即使有未實現虧損也不得被斷頭。"""
    broker = _broker(cash=5_000_000.0)
    _open_long(broker)
    events = broker.enforce_margin({"TXF": 21500.0})   # -100,000 元，維持率仍遠高於 100%
    assert events["liquidated_count"] == 0
    assert events["call_level"] == "OK"
    assert "TXF" in broker.positions


def test_unmapped_futures_margin_basis_is_rejected_fail_closed():
    """I-7: SSOT 查無原始保證金的期貨商品，必須拒收而非以 0 保證金建倉。"""
    broker = _broker(cash=25_000_000.0)
    order = Order(
        order_id="MARGIN-UNMAPPED",
        stock_id="TJF",                     # 非本 SSOT 收錄之台指期/小台
        action=OrderAction.BUY,
        quantity=1000,
        price=20000.0,
    )
    order.details["asset_class"] = "TAIFEX_FUTURE"
    res = broker.submit_order(order=order)
    assert res["status"] == "REJECTED"
    assert "UNKNOWN_FUTURES_MARGIN" in res["error_reason"]
    assert broker.positions == {}
    assert broker.get_margin_status()["applicable"] is False


def test_orchestrator_mark_to_market_enforces_margin_and_reports_notes():
    """I-8: 實盤循環盯市後必須真的執行保證金檢查並把事件寫進 notes。"""
    from core.omni_master_orchestrator import OmniMasterOrchestrator

    broker = _broker(cash=310_000.0)
    _open_long(broker)

    orchestrator = OmniMasterOrchestrator()
    orchestrator.pipeline = SimpleNamespace(router=broker)
    orchestrator.target_capital = None
    orchestrator.current_cash = None

    capital, cash, positions, notes = orchestrator._resolve_account({"TXF": 20700.0})

    assert any(note.startswith("FORCED_LIQUIDATED: TXF") for note in notes), notes
    assert "TXF" not in broker.positions
    assert capital == pytest.approx(broker.get_account_summary()["total_equity_twd"])
    assert cash == pytest.approx(broker.cash)
    assert positions == {}
