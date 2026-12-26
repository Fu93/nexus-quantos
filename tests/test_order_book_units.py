"""Synthetic, hand-computable book events. The fixtures never contact a feed."""
from dataclasses import replace

import numpy as np
import pytest

from core.market_microstructure_engine import (
    TWSEIcebergAndSpoofDetector, TWSEMarketSnapshot, TWSEOpeningAuctionFilter, TWSEOrderBookMetrics,
)


def quote(bid=99., bid_size=100., ask=101., ask_size=100., **extra):
    return TWSEMarketSnapshot(
        timestamp_ms=extra.pop("time", 1), symbol=extra.pop("symbol", "2603"),
        bid_prices=np.array([bid]), bid_volumes=np.array([bid_size]),
        ask_prices=np.array([ask]), ask_volumes=np.array([ask_size]),
        last_trade_price=extra.pop("price", 100.), last_trade_volume=extra.pop("qty", 0.),
        trade_flag=extra.pop("side", 0), **extra,
    )


@pytest.mark.parametrize("changes,net", [
    (dict(ask_size=70), 30), (dict(ask_size=145), -45), (dict(ask=100), -100), (dict(ask=102), 100),
    (dict(bid_size=70), -30), (dict(bid_size=145), 45), (dict(bid=100), 100), (dict(bid=98), -100),
    (dict(bid_size=145, ask_size=145), 0), (dict(bid_size=150, ask_size=80), 70),
])
def test_ofi_each_side_consistent_with_aggressive_print(changes, net):
    book = TWSEOrderBookMetrics(1e5, lambda_decay=0)
    old = quote()
    assert book.calculate_multi_level_ofi(old) == (0, 0)
    old.bid_volumes[0] = 99_000  # a reusable feed array must not mutate previous state
    now = quote(**changes, qty=5, side=-1, time=2)
    assert book.calculate_multi_level_ofi(now) == (net / 5, net / 5 - 5)


def test_truncated_book_uses_only_comparable_levels_and_rejects_stale_data():
    book = TWSEOrderBookMetrics(1e5, lambda_decay=0)
    now = quote(time=2)
    now.ask_prices = np.array([101, 102])
    now.ask_volumes = np.array([100, 300])
    book.calculate_multi_level_ofi(now)
    for other in [quote(), quote(symbol="2330", time=3), quote(ask=99, time=3), quote(ask_size=-1, time=3),
                  quote(qty=float("inf"), time=3), replace(now, bid_volumes=np.array([]))]:
        with pytest.raises(ValueError):
            book.calculate_multi_level_ofi(other)
    assert book.calculate_multi_level_ofi(quote(time=3)) == (0, 0)
    assert book.calculate_stoikov_micro_price(now) == 100
    assert 99 < book.calculate_stoikov_micro_price(quote(ask_size=500)) < 100
    for bad in (quote(bid_size=0), quote(ask=98), replace(now, bid_prices=[], bid_volumes=[])):
        assert book.calculate_stoikov_micro_price(bad) is None


def test_vpin_preserves_partial_bucket_and_handles_quotes_and_large_blocks():
    book = TWSEOrderBookMetrics(5e6)
    assert book.bucket_size == 100_000
    assert book.update_vpin(100, 99_999.5, 1) is None
    assert book.current_bucket_filled == 99_999.5 and not book.bucket_imbalances
    assert book.update_vpin(100, 50_000, 0) is None
    assert book.update_vpin(100, 0, 1) is None
    for arg in [(100, float("inf"), -1), (100, 10, 2), (float("nan"), 1, 1)]:
        with pytest.raises(ValueError):
            book.update_vpin(*arg)
    assert book.current_bucket_filled == 99_999.5
    assert book.update_vpin(100, 1, -1) is None
    assert book.bucket_imbalances == [99_999] and book.current_bucket_sell == .5
    assert book.update_vpin(100, 100_000_000_000, 1) == 1
    assert len(book.bucket_imbalances) == 30 and book.current_bucket_buy == .5
    assert book.current_bucket_sell == 0 and book.current_bucket_filled == .5


@pytest.mark.parametrize("adv,decay", [(0, .1), (float('nan'), .1), (1e6, -1)])
def test_invalid_bucket_calibration_rejected(adv, decay):
    with pytest.raises(ValueError):
        TWSEOrderBookMetrics(adv, decay)


def test_replenishment_cannot_exceed_displayed_volume_consumed_at_the_print():
    detector = TWSEIcebergAndSpoofDetector(min_peak_size=20)
    before = quote()
    for side, price in [(-1, 99), (1, 101)]:
        traded = quote(price=price, qty=30, side=side, bid_size=180, ask_size=180, time=2)
        assert detector.inspect_iceberg_replenishment(before, traded) == 30
        assert detector.inspect_iceberg_replenishment(before, replace(traded, last_trade_price=100)) == 0
        assert detector.inspect_iceberg_replenishment(before, replace(traded, last_trade_volume=10)) == 0
    assert detector.hidden_volume_tracker == {99: 30, 101: 30}
    assert detector.inspect_iceberg_replenishment(before, quote(time=2)) == 0
    with pytest.raises(ValueError):
        detector.inspect_iceberg_replenishment(before, quote(time=2, symbol="2330"))
    assert detector.calculate_spoofing_risk_index(10, 20, 100) == 2
    assert detector.calculate_spoofing_risk_index(10, 20, 0) is None
    with pytest.raises(ValueError):
        TWSEIcebergAndSpoofDetector(min_peak_size=-1)


@pytest.mark.parametrize("current,previous,closing,ratio,triggered,schedule", [
    (103.5, 100, True, None, False, "13:30:00"),
    (96.5, 100, True, None, False, "13:30:00"),
    (103.51, 100, True, None, True, "13:33:00"),
    (9.65, 10, False, .299, False, "09:00:00"),
    (9.65, 10, False, .30, True, "09:02:00"),
    (9.65, 10, False, None, None, None),
    (9.64, 10, False, None, True, "09:02:00"),
    (0, 100, True, None, None, None),
    (100, 0, False, .4, True, "09:02:00"),
])
def test_final_minute_price_and_opening_quantity_thresholds(current, previous, closing, ratio, triggered, schedule):
    r = TWSEOpeningAuctionFilter().detect_volatility_interruption(
        current, previous, closing, opening_cancel_change_ratio=ratio,
    )
    assert r["triggered"] is triggered and r["scheduled_exec_time"] == schedule
    if not current or not previous:
        assert r["delta_pct"] is None


def test_auction_reference_and_cancellation_denominator_required():
    with pytest.raises(ValueError):
        TWSEOpeningAuctionFilter(prev_close=-1)
    with pytest.raises(ValueError):
        TWSEOpeningAuctionFilter().estimate_fair_opening_price(.01, .01, 100, .3)
    with pytest.raises(ValueError):
        TWSEOpeningAuctionFilter(prev_close=100).estimate_fair_opening_price(-2, .01, 100, .3)
    with pytest.raises(ValueError):
        TWSEOpeningAuctionFilter().detect_volatility_interruption(100, 99, False, opening_cancel_change_ratio=1.5)
