"""Public quote replay and no-network boundaries for the paper desk."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from io import BytesIO
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from core import market_streamer as ms
from core.data_provider import DataProvider
from core.quote_observations import observed_flow, spread_ticks
from core.realtime_orderbook_engine import RealtimeOrderBookEngine


TPE = ZoneInfo("Asia/Taipei")
NOW = datetime(2026, 12, 24, 11, 10, 5, tzinfo=TPE)


def item(at=NOW, **kwargs):
    fields = {
        "ex": "tse", "c": "2330", "d": at.strftime("%Y%m%d"), "t": at.strftime("%H:%M:%S"),
        "tlong": str(int(at.timestamp() * 1000)), "y": "2065.0000", "v": "13512", "tv": "1664",
        "z": "2120.0000", "b": "2115_2110_2105_2100_2095_", "g": "95_273_470_387_287_",
        "a": "2120_2125_2130_2135_2140_", "f": "306_188_487_503_492_",
        "o": "2100", "l": "2095", "h": "2140", "u": "2270", "w": "1860",
    }
    return {**fields, **kwargs}


class Tape:
    def __init__(self, monkeypatch):
        self.calls = []
        self.now = NOW
        self.events = [item()]
        self.rc = "0000"
        self.bars = SimpleNamespace(
            dates=["2026-12-22", "2026-12-23", "2026-12-24"],
            closes=[1900, 1920, 0], raw_closes=[1995, 2065, 0], volumes=[1234, 13512123, 0],
        )
        monkeypatch.setattr(ms.urllib.request, "urlopen", self.download)
        monkeypatch.setattr(ms, "market_now", lambda: self.now)
        monkeypatch.setattr(DataProvider, "get_kline", lambda code, days: self.bars)
        monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
        monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
        self.book = ms.TaiwanOrderBookL2("2330.TW")

    def download(self, request, timeout):
        assert timeout <= 3
        self.calls.append(request.full_url)
        if self.events is None:
            raise TimeoutError("No public data")
        return BytesIO(json.dumps({"rtcode": self.rc, "msgArray": self.events}).encode())

    def step(self, seconds=5, **changes):
        self.now += timedelta(seconds=seconds)
        self.events = [item(self.now, **changes)]
        self.book._mis_cache_at = self.book._mis_fail_at = -100
        return self.book.next_tick()


@pytest.fixture
def tape(monkeypatch):
    return Tape(monkeypatch)


def test_capture_preserves_close_and_later_update_without_relabeling_it_live(tape):
    close = NOW.replace(hour=13, minute=30, second=0)
    info = item(close, tlong="1798093800000")
    snap = RealtimeOrderBookEngine().parse_mis_data(info)
    assert snap.timestamp == close.timestamp() and snap.update_ms == (close.timestamp()+3600) * 1000
    assert snap.match_price == 2120 and snap.tick_volume == 1664
    assert sum(q for _, q in snap.bids) == 1512 and sum(q for _, q in snap.asks) == 1976
    tape.events = [info]
    tape.now = close
    assert not tape.book.next_tick()["is_live"]
    tape.now = close + timedelta(hours=1)
    assert not tape.book.next_tick()["is_live"]
    assert len(tape.calls) == 1


@pytest.mark.parametrize("changes", [
    {"z": "-", "pz": "2120"}, {"z": "-", "trade": {"z": "2105"}}, {"z": "nan"},
    {"h": "2110"}, {"l": "2140"}, {"w": "2125"}, {"u": "2110"}, {"z": "2119.50"},
    {"y": "0"}, {"t": "13:30:60"}, {"t": "25:15:10"}, {"d": "20260230"}, {"c": ""},
    {"v": "-1"}, {"v": "1.5"}, {"tv": "15000"}, {"tv": True}, {"tv": "2.5"},
    {"g": "95_-_470_387_287_"}, {"g": "95_470_387_287_"}, {"f": "0_1_1_1_2_"},
    {"a": "2120_2125_2130_2125_2140_"}, {"a": "2115_2125_2130_2135_2140_"},
    {"b": "2115_2120_2105_2100_2095_"}, {"b": "2115_2110_2110_2100_2095_"},
    {"b": "2115_2110_2105_2100_2095_2090_"}, {"a": "-", "f": "123"},
    {"b": "2115_-_2105_2100_2095_", "g": "95_-_470_387_287_"},
    {"tlong": "garbage"}, {"tlong": str(int(NOW.timestamp()*1000)-5000)},
])
def test_price_and_size_must_pair_in_the_same_slot(changes):
    assert RealtimeOrderBookEngine().parse_mis_data(item(**changes)) is None


@pytest.mark.parametrize("when", [
    NOW.replace(day=26), NOW.replace(hour=8), NOW.replace(hour=14),
    NOW.replace(month=10, day=9), NOW.replace(year=2055),
])
def test_no_public_poll_on_closures_or_unknown_calendar(tape, when):
    tape.now = when
    result = tape.book.next_tick()
    assert not tape.calls and not result["is_live"]
    assert not result["bids"] and not result["asks"] and not result["recent_trades"]


@pytest.mark.parametrize("setting", ["QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"])
def test_frozen_or_offline_data_never_opens_public_connection(tape, monkeypatch, setting):
    monkeypatch.setenv(setting, "1")
    snap = tape.book.get_snapshot(last_tick={"price": 999})
    assert not tape.calls and not snap["is_live"] and snap["last_tick"] is None
    assert snap["source"] == "EOD_SNAPSHOT" and snap["data_date"] == "2026-12-23"
    assert snap["total_volume_lots"] == 13512.123 and snap["total_volume_shares"] == 13512123
    assert snap["current_price"] == 2065 and snap["prev_close"] == 1995
    for key in ("buy_pressure_pct", "sell_pressure_pct", "ofi", "cumulative_cvd_lots",
                "total_ask_lots", "total_bid_lots", "limit_up_price", "limit_down_price"):
        assert snap[key] is None


@pytest.mark.parametrize("events", [
    None, [], [item(), item()], [item(c="2603")], [item(ex="other")], [item(NOW - timedelta(days=1))],
    [item(NOW + timedelta(seconds=1))], [item(NOW - timedelta(seconds=31))],
    [item(z="-", trade={"z": "2120", "t": "11:09:30", "v": 100})],
])
def test_stale_ambiguous_or_missing_quote_is_never_live(tape, events):
    tape.events = events
    snap = tape.book.next_tick()
    assert not snap["is_live"] and snap["source"] == "EOD_SNAPSHOT"
    assert not tape.book.next_tick()["best_quotes"] and len(tape.calls) == 1


def test_many_viewers_share_fetch_and_cannot_mutate_each_others_book(tape):
    with ThreadPoolExecutor(max_workers=8) as pool:
        snapshots = list(pool.map(lambda _: tape.book.next_tick(), range(16)))
    result = snapshots[0]
    assert len(tape.calls) == 1 and "tse_2330.tw" in tape.calls[0] and "otc_2330.tw" in tape.calls[0]
    assert result["is_live"] and result["timestamp"] == "2026-12-24 11:10:05"
    assert result["current_price"] == 2120 and result["total_volume_lots"] == 13512
    assert result["total_bid_lots"] == 1512 and result["total_ask_lots"] == 1976
    assert result["buy_pressure_pct"] == 43.3 and result["sell_pressure_pct"] == 56.7
    assert result["microprice"] == pytest.approx((2115 * 306 + 2120 * 95) / 401)
    assert result["spread_ticks"] == 1 and result["spread"] == 5
    assert result["book_imbalance"] == pytest.approx((1512 - 1976) / (1512 + 1976))
    assert result["ofi"] is result["cumulative_cvd_lots"] is result["last_tick"]["side"] is None
    assert len(result["recent_trades"]) == 1 and len(result["best_quotes"]) == 1
    result["bids"].clear()
    result["best_quotes"][0]["bid_price_1"] = 999
    result["recent_trades"][0]["lots"] = 7
    assert snapshots[1] == tape.book.get_snapshot()
    assert snapshots[1]["bids"][0]["price"] == 2115 and snapshots[1]["recent_trades"][0]["lots"] == 1664
    assert tape.book.order_flow.get_order_flow_snapshot()["status"] == "DATA_UNAVAILABLE"


def test_duplicate_book_changes_and_incomplete_trade_records(tape):
    first = tape.book.next_tick()
    assert tape.step(0) == first
    update = tape.step(z="-", tv="-", trade={"z": "2120.0000", "v": 1664, "t": "11:10:05"},
                       g="105_273_470_387_287_", f="301_188_487_503_492_")
    assert update["ofi"] == 15 and update["ofi_intervals"] == 1
    assert update["cum_ofi"] == 15 and len(update["recent_trades"]) == 1
    assert update["match_time"] == "11:10:05" and update["quote_time"] == "11:10:10"
    missing = tape.step(tv="-", v="13520")
    assert missing["last_tick"] is None and len(missing["recent_trades"]) == 1
    assert missing["ofi"] == -15 and missing["cum_ofi"] == 0
    actual = tape.step(tv="10", v="13530", z="2125")
    assert actual["last_tick"]["direction"] == "UPTICK" and actual["last_tick"]["side"] is None
    assert actual["last_tick"]["lots"] == 10 and len(actual["recent_trades"]) == 2
    # No inference over a stale interval.
    gap = tape.step(seconds=31, v="15530")
    assert gap["ofi"] is None and gap["ofi_intervals"] == 0
    assert len(gap["recent_trades"]) == 1 and gap["last_tick"]["direction"] is None


@pytest.mark.parametrize("invalid", [
    {"seconds": 0, "g": "96_273_470_387_287_"}, {"seconds": -5}, {"v": "13511"},
    {"v": "13513", "tv": "2"}, {"z": "-", "trade": None},
])
def test_bad_continuation_clears_prices_and_breaks_flow(tape, invalid):
    assert tape.book.next_tick()["is_live"]
    result = tape.step(**invalid)
    assert not result["is_live"] and result["current_price"] == 2065
    assert not result["bids"] and not result["recent_trades"] and result["ofi"] is None
    assert tape.step()["ofi"] is None


def test_one_sided_limit_book_has_no_false_pressure_or_spread(tape):
    assert tape.book.next_tick()["is_live"]
    snap = tape.step(a="-", f="-", v="15530")
    assert ms.is_trusted_price_snapshot(snap) and not ms.is_trusted_book_snapshot(snap)
    assert snap["ofi"] is snap["spread"] is snap["microprice"] is snap["buy_pressure_pct"] is None
    assert snap["bids"] and not snap["asks"] and not snap["best_quotes"]
    assert tape.step(v="17530")["ofi"] is None


def test_valid_quote_expires_immediately_at_close_or_on_network_failure(tape):
    tape.now = NOW.replace(hour=13, minute=29, second=59)
    tape.events = [item(tape.now)]
    assert tape.book.next_tick()["is_live"]
    tape.now += timedelta(seconds=2)
    assert not tape.book.next_tick()["is_live"] and len(tape.calls) == 1
    tape.now = NOW
    assert tape.step()["is_live"]
    tape.book._mis_cache_at = -100
    tape.events = None
    failed = tape.book.next_tick()
    assert not failed["is_live"] and failed["recent_trades"] == []
    assert failed["current_price"] == 2065


@pytest.mark.parametrize("bad", ["future", "nonpositive", "length", "empty", "duplicate", "fraction"])
def test_invalid_eod_never_becomes_a_neutral_price(tape, bad):
    tape.events = None
    if bad == "future":
        tape.bars.dates[1] = "2030-01-02"
    if bad == "nonpositive":
        tape.bars.raw_closes[1] = 0
    if bad == "length":
        tape.bars.dates.pop()
    if bad == "duplicate":
        tape.bars.dates[1] = tape.bars.dates[0]
    if bad == "fraction":
        tape.bars.volumes[1] = 0.5
    if bad == "empty":
        tape.bars = None
    snap = tape.book.next_tick()
    assert snap["status"] == "DATA_UNAVAILABLE" and snap["current_price"] is None
    assert not ms.is_trusted_price_snapshot(snap)
    assert snap["change_twd"] is snap["change_pct"] is snap["total_volume_lots"] is None


def test_explicit_price_cannot_seed_shared_public_book(tape, monkeypatch):
    monkeypatch.setattr(ms, "_orderbooks", {})
    custom = ms.get_order_book("2330", initial_price=2020)
    assert custom.get_snapshot()["prev_close"] is None and not tape.calls
    assert not ms.is_trusted_price_snapshot(custom.get_snapshot())
    public = ms.get_order_book("2330.TW")
    assert public is ms.get_order_book("2330") and public is not custom
    assert public.next_tick()["current_price"] == 2120
    assert public.order_flow is public.order_flow
    with pytest.raises(ValueError):
        ms.get_order_book("2330", initial_price=float("nan"))
    with pytest.raises(ValueError):
        ms.TaiwanOrderBookL2("2330", prev_close=-1)
    with pytest.raises(ValueError):
        ms.get_order_book("2330!?")


@pytest.mark.parametrize("sym,bid,ask,n", [
    ("2330", 49.95, 50.2, 3), ("2603", 99.9, 101, 3), ("2603", 499.5, 502, 3),
    ("2330", 999, 1010, 3), ("0050", 49.99, 50.10, 3), ("0050", 90, 90.05, 1),
    ("2330", 2000, 2000, None), ("2330", 2110, 2121, None),
])
def test_spreads_count_actual_price_increments(sym, bid, ask, n):
    assert spread_ticks(sym, bid, ask) == n


def test_cont_flow_all_price_changes_and_missing_intervals():
    rows = [
        {"timestamp_ms": (i + 1) * 1000, "bid_price_1": bid, "bid_volume_1": bq,
         "ask_price_1": ask, "ask_volume_1": aq}
        for i, (bid, bq, ask, aq) in enumerate([
            (100, 11, 101, 12), (100.5, 15, 102, 14), (100, 20, 101, 10), (100, 19, 101, 8),
        ])
    ]
    assert observed_flow(rows[:1])["ofi"] is None
    assert observed_flow(rows[:2])["ofi"] == 27
    assert observed_flow(rows[:3])["ofi"] == -25
    assert observed_flow(rows)["ofi"] == 1 and observed_flow(rows)["cum_ofi"] == 3
    for patch in ({"timestamp_ms": 0}, {"timestamp_ms": 3000}, {"timestamp_ms": 40000},
                  {"bid_price_1": 101}, {"ask_volume_1": 1.1}, {"bid_price_1": float("nan")}):
        with pytest.raises(ValueError):
            observed_flow(rows[:-1] + [{**rows[-1], **patch}])


def test_failed_exchange_response_has_no_depth_or_price_attribution(tape):
    tape.rc = "9999"
    result = tape.book.next_tick()
    assert not result["is_live"] and result["depth_available"] is False
    assert ms.snapshot_provenance(None) == ms.PROVENANCE_UNAVAILABLE
    assert ms.get_twse_tick_size(99.9) == 0.1
