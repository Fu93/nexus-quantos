"""One session, ordered execution quantities, prevailing quotes only."""
from dataclasses import replace
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from core.order_flow_engine import InstitutionalOrderFlowEngine
from core.twse_tmp_parser import TWSETMPParser


@pytest.fixture
def flow():
    return InstitutionalOrderFlowEngine("2603.TW", volume_unit="shares")


def test_unattributed_is_not_an_initiating_buy_or_sell(flow):
    s = flow.get_order_flow_snapshot()
    assert s["status"] == "DATA_UNAVAILABLE" and s["reason"] == "NO_TICK_DATA"
    assert s["classified_fraction"] is s["cumulative_cvd"] is None
    for t, v in ((100, 170), (101, 50)):
        tick = flow.process_tick(t, 250, v)
        assert tick.direction == 0 and tick.aggressor_type == "UNKNOWN"
        assert tick.cvd_after is tick.micro_price is tick.spread is None
    bar = flow.close_current_bar(101)
    assert bar.total_vol == bar.unknown_vol == bar.levels[0].unknown_vol == 220
    assert bar.total_delta is bar.levels[0].delta is None
    assert not bar.levels[0].ask_vol and not bar.levels[0].bid_vol
    assert flow.close_current_bar(101) is None
    assert flow.process_tick(102, 250.5, 50).aggressor_type == "UPTICK"
    assert flow.process_tick(103, 249.5, 110).aggressor_type == "DOWNTICK"
    s = flow.get_order_flow_snapshot()
    assert s["total_volume"] == 380 and s["classified_volume"] == 160
    assert s["classified_fraction"] == pytest.approx(160 / 380)
    assert s["cumulative_cvd"] == -60 and s["direction_is_estimate"]
    assert s["timestamp_us"] == 103 and s["completed_bar_count"] == 1
    assert s["micro_price"] is s["best_ask"] is s["best_bid"] is s["spread"] is None


def test_midpoint_then_tick_rule_and_true_zero_delta(flow):
    flow.update_book_depth([(249, 3)], [(251, 1)])
    midpoint = flow.process_tick(1, 250, 2)
    assert midpoint.direction == 0 and midpoint.micro_price == 250.5 and midpoint.spread == 2
    assert flow.process_tick(2, 249, 40).aggressor_type == "QUOTE_BID"
    assert flow.process_tick(3, 250, 10).aggressor_type == "UPTICK"
    assert flow.process_tick(3, 250, 10).aggressor_type == "CARRY"
    assert flow.process_tick(4, 251, 20).aggressor_type == "QUOTE_ASK"
    flow.update_book_depth([], [(251, 1)])
    snap = flow.get_order_flow_snapshot()
    assert snap["micro_price"] is snap["spread"] is snap["best_bid"] is snap["best_ask"] is None
    assert snap["buy_volume"] == snap["sell_volume"] == 40
    assert snap["cumulative_cvd"] == 0 and snap["unknown_volume"] == 2
    bar = flow.close_current_bar(5)
    assert bar.total_vol == 82 and bar.total_delta == 0
    assert bar.poc_price == 249 and (bar.value_area_low, bar.value_area_high) == (249, 250)
    assert (bar.open, bar.high, bar.low, bar.close) == (250, 251, 249, 251)
    assert sum(r.total_vol for r in bar.levels) == bar.total_vol


def test_price_relationship_has_priority_over_last_move(flow):
    flow.update_book_depth([(249, 3)], [(251, 1)])
    assert flow.process_tick(1, 251, 3).direction == 1
    # Inside the spread and closer to the offer, despite falling from the last price.
    assert flow.process_tick(2, 250.5, 3).direction == 1
    assert flow.process_tick(3, 249.5, 3).direction == -1
    bar = flow.close_current_bar(3)
    assert bar.poc_price is bar.value_area_high is bar.value_area_low is None
    assert not any(level.is_poc for level in bar.levels)


@pytest.mark.parametrize("args", [
    (0, 250, 100), (1, 250, 100), (3.5, 250, 10), (True, 250, 100),
    (3, -1, 10), (3, 250.2, 10), (3, True, 10), (3, float("nan"), 10), (3, float("inf"), 10),
    (3, 250, 0), (3, 250, -1), (3, 250, 1.5), (3, 250, True), (3, 250, "100"),
])
def test_bad_tick_cannot_partially_mutate_totals(flow, args):
    flow.process_tick(2, 250, 10)
    snapshot = flow.get_order_flow_snapshot()
    with pytest.raises(ValueError):
        flow.process_tick(*args)
    assert flow.get_order_flow_snapshot() == snapshot
    with pytest.raises(ValueError):
        flow.close_current_bar(1)
    flow.close_current_bar(5)
    with pytest.raises(ValueError):
        flow.process_tick(5, 250, 100)


@pytest.mark.parametrize("bad_book", [
    ([(251, 10)], [(250, 1)]), ([(251, 1)], [(251, 1)]), ([(249, 0)], [(251, 1)]),
    ([(249.8, 1)], [(251, 1)]), ([(249, 1)], [(251, float("inf"))]),
])
def test_malformed_book_invalidates_previous_quote(flow, bad_book):
    flow.update_book_depth([(249, 3)], [(251, 1)])
    with pytest.raises(ValueError):
        flow.update_book_depth(*bad_book)
    assert flow.process_tick(1, 251, 3).direction == 0
    assert flow.compute_micro_price() is None


def replay(seq=1, ts=10, cumulative=10, price=250, volume=10, **kwargs):
    payload = TWSETMPParser.pack_format_6(
        "2603", ts, price, volume, cumulative, [(249, 4)], [(250, 4)], seq_num=seq, **kwargs
    )
    packet, offset = TWSETMPParser.parse_format_6(payload)
    assert offset == len(payload)
    return packet


def test_quote_released_after_match_cannot_classify_that_execution(flow):
    assert flow.process_tmp_format_6(replay()).direction == 0
    assert flow.compute_micro_price() == 249.5
    assert flow.process_tmp_format_6(replay(seq=2, cumulative=20)).aggressor_type == "QUOTE_ASK"
    # 10 missing shares break the previous quote/tick continuity.
    assert flow.process_tmp_format_6(replay(seq=3, cumulative=40, price=249)).direction == 0
    snap = flow.get_order_flow_snapshot()
    assert snap["unknown_volume"] == 20 and snap["unobserved_packet_volume"] == 10
    assert snap["total_volume"] == 30 and snap["cumulative_cvd"] == 10


def test_invalid_or_replayed_packets_are_atomic(flow):
    one = replay()
    two = replay(seq=2, ts=11, cumulative=20)
    flow.process_tmp_format_6(one)
    snap = flow.get_order_flow_snapshot()
    for invalid in (
        one, replace(two, symbol="2330"), replace(two, is_halt=True),
        replace(two, is_volatility_interruption=True), replace(two, is_continuous=False),
        replace(two, cumulative_volume=19), replace(two, match_time_us=9, cumulative_volume=30),
        replace(two, match_price=250.03), replace(two, match_volume=0),
    ):
        with pytest.raises(ValueError):
            flow.process_tmp_format_6(invalid)
        assert flow.get_order_flow_snapshot() == snap
    assert flow.process_tmp_format_6(two).direction == 1


@pytest.mark.parametrize("prices,stack", [
    ([49.99, 50, 50.05, 50.10], True), ([49.99, 50, 50.10, 50.15], False),
])
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_only_adjacent_etf_price_levels_form_stacks(prices, stack, side):
    flow = InstitutionalOrderFlowEngine("0050")
    for i, price in enumerate(prices):
        # Each level receives both bid and offer executions. Quotes can be several ticks apart.
        flow.update_book_depth([(price, 10)], [(51, 10)])
        flow.process_tick(i + 1, price, 20 if side == "sell" else 1)
        flow.update_book_depth([(49, 10)], [(price, 10)])
        flow.process_tick(i + 1, price, 20 if side == "buy" else 1)
    bar = flow.close_current_bar(5)
    assert bar.stacked_buy_imbalances == ([prices[-1]] if stack and side == "buy" else [])
    assert bar.stacked_sell_imbalances == ([prices[-2]] if stack and side == "sell" else [])


def test_rollover_is_bounded_and_does_not_reset_session(flow):
    for t in range(1, 1003):
        flow.process_tick(t, 250.5 if t % 2 else 250, 10)
        flow.close_current_bar(t)
    s = flow.get_order_flow_snapshot()
    assert s["total_volume"] == 10020 and s["cumulative_cvd"] == -10
    assert s["tick_count"] == s["completed_bar_count"] == 1002
    assert s["recent_tick_count"] == len(flow.completed_bars) == 1000


@pytest.mark.parametrize("symbol,opts", [
    ("", {}), ("2603", {"imbalance_ratio": 0}), ("2603", {"imbalance_ratio": float("nan")}),
    ("2603", {"volume_unit": "TWD"}),
])
def test_invalid_stream_configuration(symbol, opts):
    with pytest.raises(ValueError):
        InstitutionalOrderFlowEngine(symbol, **opts)


def test_endpoint_never_substitutes_zero_cvd_for_missing_ticks(monkeypatch, flow):
    from app import app
    from core import market_streamer

    monkeypatch.setattr(market_streamer, "get_order_book", lambda code: SimpleNamespace(order_flow=flow))
    client = TestClient(app)
    uri = "/api/terminal/orderflow/2603"
    result = client.get(uri).json()
    assert result["status"] == "DATA_UNAVAILABLE" and result["reason"] == "NO_TICK_DATA"
    assert result["order_flow"] is None
    flow.process_tick(100, 250, 100)
    result = client.get(uri).json()
    assert result["status"] == "success" and result["order_flow"]["cumulative_cvd"] is None
    flow.process_tick(101, 250.50, 500)
    result = client.get(uri).json()
    assert result["order_flow"]["cumulative_cvd"] == 500
    assert result["order_flow"]["unknown_volume"] == 100
    assert client.get("/api/terminal/orderflow/2330").json()["status"] == "DATA_UNAVAILABLE"


def test_value_area_expands_below_a_unique_peak_and_keeps_unknown_shares(flow):
    from core.order_flow_engine import get_twse_tick_size

    assert get_twse_tick_size(250) == 0.5
    flow.process_tick(1, 249, 15)
    flow.process_tick(2, 249.5, 35)
    flow.process_tick(3, 250, 50)
    bar = flow.close_current_bar(3)
    assert bar.poc_price == 250
    assert (bar.value_area_low, bar.value_area_high) == (249.5, 250)
    assert bar.total_vol == 100 and bar.unknown_vol == 15 and bar.total_delta == 85


def test_corrupt_truncated_wrong_type_or_invalid_depth_replay_is_rejected():
    from core.twse_tmp_parser import HEADER_SIZE

    data = TWSETMPParser.pack_format_6("2603", 3, 250, 2, 10, [(249.5, 3)], [(250, 1)])
    frame = TWSETMPParser.parse_format_6
    assert frame(data + data, len(data))[1] == 2 * len(data)
    assert frame(data, -1) is None
    assert frame(data[:2]) is frame(data[:-2]) is None
    assert TWSETMPParser.parse_format_1(data) is None
    for idx in (3, 5, HEADER_SIZE, HEADER_SIZE+14, len(data) - 1):
        changed = bytearray(data)
        changed[idx] ^= 0x80
        assert frame(changed) is None
    # Quantities are paired with the price at that exact depth.
    changed = bytearray(data)
    begin = HEADER_SIZE + 6 + 8 + 1 + 4*3
    changed[begin+4:begin+8] = bytes(4)
    assert frame(changed) is None
    changed = bytearray(data)
    changed[begin+40:begin+44] = changed[begin:begin+4]
    assert frame(changed) is None


@pytest.mark.parametrize("invalid", [
    {"symbol": "2300001"}, {"symbol": "bad."}, {"match_time_us": 0},
    {"match_price": 1.001}, {"match_price": float("inf")}, {"match_volume": 0.1},
    {"match_volume": 13}, {"seq_num": 0}, {"bids": [(250, 3)]},
    {"asks": [(250, 1), (249.5, 3)]}, {"asks": [(251+i, 5) for i in range(6)]},
])
def test_replay_writer_refuses_to_round_or_truncate_invalid_matches(invalid):
    params = dict(symbol="2603", match_time_us=3, match_price=250, match_volume=2,
                  cumulative_volume=10, bids=[(249.5, 3)], asks=[(250, 1)])
    with pytest.raises(ValueError):
        TWSETMPParser.pack_format_6(**{**params, **invalid})
