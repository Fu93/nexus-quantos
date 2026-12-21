# -*- coding: utf-8 -*-
"""放空保證金與單一標的曝險上限的互動（AUDIT 失敗 #2 的依據）。

`test_short_sell_and_buy_to_cover_when_cash_under_notional` 以 1,000,000 元資本
放空 600,000 元名目（60% 淨值），起點就先違反 `core/oms/policy.py` 的單一標的
20% 上限，因此在進場就被風控拒絕，根本走不到它想驗證的回補金流。

本檔在同一條真實路徑上分別驗證：
1. 合規規模（3,600,000 元，20% = 720,000 ≥ 602,313）下，放空→超額回補拒絕→
   回補成交→保證金釋放＋淨損益結算，現金不變量成立。
2. 1,000,000 元、600,000 元名目必須被 POSITION_LIMIT_EXCEEDED 拒絕（不放寬風控）。
"""
from core.oms.router import PaperBrokerClient


def test_short_cover_cash_invariant_at_policy_compliant_size():
    initial = 3_600_000.0
    broker = PaperBrokerClient(initial_cash=initial)

    res_short = broker.submit_order(symbol="2330", action="SHORT_SELL", price=600.0, lots=1)
    assert res_short["status"] == "FILLED", res_short
    # 90% 保證金 + 手續費/稅後，現金必須低於原始資本但不可歸零
    assert 3_000_000.0 < broker.cash < initial - 500_000.0
    assert "2330" in broker.positions

    res_over = broker.submit_order(symbol="2330", action="BUY_TO_COVER", price=610.0, lots=2)
    assert res_over["status"] == "REJECTED"
    assert "NO_SHORT_POSITION_TO_COVER" in res_over["error_reason"]

    res_cover = broker.submit_order(symbol="2330", action="BUY_TO_COVER", price=610.0, lots=1)
    assert res_cover["status"] == "FILLED", res_cover
    assert "2330" not in broker.positions
    # 保證金釋放並結算約 1 萬元的停損損失與摩擦成本（不是再扣一次全額名目）
    assert broker.cash > initial - 30_000.0


def test_short_above_single_name_cap_is_rejected_not_silently_allowed():
    broker = PaperBrokerClient(initial_cash=1_000_000.0)

    res = broker.submit_order(symbol="2330", action="SHORT_SELL", price=600.0, lots=1)

    assert res["status"] == "REJECTED"
    assert "POSITION_LIMIT_EXCEEDED" in res["error_reason"]
    assert broker.cash == 1_000_000.0
    assert broker.positions == {}
