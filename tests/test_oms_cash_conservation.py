# -*- coding: utf-8 -*-
"""迴歸測試：PaperBrokerClient 現金守恆（2026-10-10 修復對應）。

core/oms/router.py _execute_paper_match：風控閘門的 est_comm 未含券商折讓
與 20 元低消，小單通過閘門後在扣款時把現金打成負數
（實證：25 元現金買 1 股 10 元，扣 30 元 → -5 元且狀態 FILLED）。
現撮合前二次確認，現金不足直接 REJECTED，現金永不為負。
"""
from core.oms.order import Order, OrderAction
from core.oms.router import PaperBrokerClient


def _odd_order(qty=1, price=10.0):
    return Order(order_id="T1", stock_id="2330", action=OrderAction.BUY,
                 quantity=qty, price=price)


def test_small_order_never_drives_cash_negative():
    b = PaperBrokerClient(initial_cash=25.0)
    r = b.submit_order_object(_odd_order())
    assert r["status"] == "REJECTED"
    assert b.cash == 25.0


def test_affordable_small_order_still_fills():
    # 帳戶資本需 ≥ 5 倍委託成本：風控的單一標的 20% 上限會把「成本 > 20% 淨值」的小單
    #   （10 元 + 20 元低消 = 30 元）擋掉，此處測的是「買得起的小單必然成交」。
    b = PaperBrokerClient(initial_cash=200.0)
    r = b.submit_order_object(_odd_order())
    assert r["status"] == "FILLED"
    # 10 + max(20, 10*0.001425*0.6) = 30
    assert b.cash == 170.0


def test_naked_sell_rejected_cash_untouched():
    b = PaperBrokerClient(initial_cash=1_000_000.0)
    r = b.submit_order(symbol="2330", action="SELL", price=1000.0, lots=1)
    assert r["status"] == "REJECTED"
    assert b.cash == 1_000_000.0
    assert b.get_held_shares("2330") == 0
