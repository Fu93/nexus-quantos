# -*- coding: utf-8 -*-
"""
tests/test_market_data_provenance.py
驗證盤口來源分類：SIMULATED 不得進入 OFI/零股套利訊號；LIVE 與 EOD SNAPSHOT 仍可用。
"""
import logging
from types import SimpleNamespace

import pytest

import core.market_streamer as market_streamer
from core.microstructure_factors import get_microstructure_factor_suite
from core.odd_lot_arbitrage import OddLotArbitrageEngine


class _FakeOrderBook:
    def __init__(self, snapshot):
        self._snapshot = snapshot

    def get_snapshot(self):
        return self._snapshot


def _snapshot(provenance: str) -> dict:
    base = {
        "status": "success",
        "code": "2330",
        "current_price": 612.5,
        "bids": [{"level": i + 1, "price": 612.0 - i, "lots": 100 + i} for i in range(5)],
        "asks": [{"level": i + 1, "price": 613.0 + i, "lots": 120 + i} for i in range(5)],
    }
    if provenance == "LIVE":
        base.update({"is_live": True, "is_simulated": False, "data_quality": "LIVE", "source": "TWSE_MIS_LIVE"})
    elif provenance == "SNAPSHOT":
        base.update({
            "is_live": False, "is_simulated": False, "data_quality": "OFF_HOURS_NO_LOB",
            "source": "EOD_SNAPSHOT", "current_price": 601.0, "bids": [], "asks": [],
        })
    elif provenance == "SIMULATED":
        base.update({
            "is_live": False, "is_simulated": True, "data_quality": "SIMULATED",
            "source": "SIMULATED", "current_price": 999.0,
        })
    else:
        base.update({"is_live": False, "data_quality": "SOMETHING_ELSE"})
    return base


@pytest.fixture
def kline(monkeypatch):
    closes = [600.0 + (i % 5) for i in range(30)]
    volumes = [1_000_000 + i for i in range(30)]
    monkeypatch.setattr(
        "core.data_provider.DataProvider.get_kline",
        classmethod(lambda cls, *a, **k: SimpleNamespace(closes=closes, volumes=volumes)),
    )


def _use_book(monkeypatch, provenance: str):
    snap = _snapshot(provenance)
    monkeypatch.setattr(
        "core.market_streamer.get_order_book",
        lambda code, initial_price=None: _FakeOrderBook(snap),
    )
    return snap


def test_snapshot_provenance_is_fail_closed():
    assert market_streamer.snapshot_provenance(_snapshot("LIVE")) == market_streamer.PROVENANCE_LIVE
    assert market_streamer.snapshot_provenance(_snapshot("SNAPSHOT")) == market_streamer.PROVENANCE_SNAPSHOT
    assert market_streamer.snapshot_provenance(_snapshot("SIMULATED")) == market_streamer.PROVENANCE_SIMULATED
    assert market_streamer.snapshot_provenance(_snapshot("UNKNOWN")) == market_streamer.PROVENANCE_UNAVAILABLE
    assert market_streamer.is_trusted_book_snapshot(_snapshot("SIMULATED")) is False
    assert market_streamer.is_trusted_price_snapshot(_snapshot("SIMULATED")) is False


def test_streamer_marks_eod_snapshot_without_network():
    ob = market_streamer.TaiwanOrderBookL2("2330", initial_price=600.0)
    snap = ob.get_snapshot()
    assert snap["source"] == "EOD_SNAPSHOT"
    assert snap["is_simulated"] is False
    assert market_streamer.snapshot_provenance(snap) == market_streamer.PROVENANCE_SNAPSHOT
    assert snap["bids"] == [] and snap["asks"] == []


def test_simulated_book_cannot_produce_ofi(monkeypatch, kline, caplog):
    _use_book(monkeypatch, "SIMULATED")
    with caplog.at_level(logging.WARNING):
        res = get_microstructure_factor_suite("2330")
    assert res["latest_ofi"] is None
    assert res["cum_ofi"] is None
    assert res["ofi_available"] is False
    assert res["ofi_data_quality"] == "SIMULATED"
    assert res["rejected_sources"][0]["source"] == "SIMULATED"
    assert "REJECTED_SIMULATED_MARKET_DATA" in caplog.text
    assert "OFI: N/A" in res["comment"]


def test_simulated_book_cannot_supply_odd_lot_price(monkeypatch, kline, caplog):
    _use_book(monkeypatch, "SIMULATED")
    with caplog.at_level(logging.WARNING):
        res = OddLotArbitrageEngine().calculate_arbitrage_spread("2330")
    assert res["lot_price"] == 604.0
    assert res["lot_price_source"] == "EOD_CLOSE"
    assert res["rejected_sources"][0]["source"] == "SIMULATED"
    assert res["signal"] == "ODD_PRICE_UNAVAILABLE"
    assert "REJECTED_SIMULATED_MARKET_DATA" in caplog.text


def test_live_book_still_produces_ofi_and_odd_lot_numbers(monkeypatch, kline):
    snap = _use_book(monkeypatch, "LIVE")
    snap.update(timestamp_ms=10000, best_quotes=[
        dict(timestamp_ms=5000, bid_price_1=612, bid_volume_1=70, ask_price_1=613, ask_volume_1=110),
        dict(timestamp_ms=10000, bid_price_1=612, bid_volume_1=100, ask_price_1=613, ask_volume_1=120),
    ])
    ofi = get_microstructure_factor_suite("2330")
    assert ofi["latest_ofi"] == ofi["cum_ofi"] == 20.0
    assert ofi["ofi_intervals"] == 1
    assert ofi["ofi_available"] is True
    assert ofi["ofi_data_quality"] == "LIVE"
    assert isinstance(ofi["latest_ofi"], float)
    assert ofi["rejected_sources"] == []

    odd = OddLotArbitrageEngine().calculate_arbitrage_spread("2330", odd_price=613.0)
    assert odd["lot_price"] == 612.5
    assert odd["lot_price_source"] == "LIVE_ORDER_BOOK"
    assert odd["rejected_sources"] == []
    assert odd["signal"] in (
        "ODD_PREMIUM_BUY_LOT_SELL_ODD",
        "ODD_DISCOUNT_BUY_ODD_SELL_LOT",
        "NO_ARBITRAGE_OPPORTUNITY",
    )


def test_eod_snapshot_allows_price_but_not_ofi(monkeypatch, kline):
    _use_book(monkeypatch, "SNAPSHOT")
    ofi = get_microstructure_factor_suite("2330")
    assert ofi["latest_ofi"] is None
    assert ofi["ofi_data_quality"] == "SNAPSHOT"

    odd = OddLotArbitrageEngine().calculate_arbitrage_spread("2330", odd_price=602.0)
    assert odd["lot_price"] == 601.0
    assert odd["lot_price_source"] == "EOD_SNAPSHOT"
    assert odd["rejected_sources"] == []
