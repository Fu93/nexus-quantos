"""Reconcile fixed-horizon forecasts to dated bars, separated from account events."""
from datetime import date, datetime, timedelta
import json
import sys
from types import SimpleNamespace

import pytest

from core import decision_policy, market_time, paths, prediction_settlement as review
from core.empirical_tracker import EmpiricalTracker, tw_round_trip_cost_pct
from core.position_advice import prediction_sessions


PUBLIC_CANDLES = review._crypto_4h
SIGNAL = date(2026, 12, 7)
DAYS = (SIGNAL, *prediction_sessions(SIGNAL))
NOW = datetime(2026, 12, 23, 16, tzinfo=review.TAIPEI)


def sample(symbol="2330.TW", **patch):
    return {
        "symbol": symbol, "timestamp": "2026-12-07 16:15:00", "date": SIGNAL.isoformat(),
        "settled": False, "plan_status": "ACTIVE", "price": 100., "confidence": 76,
        "action": "模擬做多觀察", **patch,
    }


def history():
    return {d: review.Bar(100, 107, 98, 100 if i == 0 else 100+i/2, 1000)
            for i, d in enumerate(DAYS)}


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(market_time, "market_now", lambda: NOW)
    monkeypatch.setattr(decision_policy, "last_closed_session", lambda: "2026-12-22")
    blocker = lambda *a, **kw: pytest.fail("prediction review cannot touch account risk or the public network")
    monkeypatch.setitem(sys.modules, "core.circuit_breaker", SimpleNamespace(CircuitBreaker=blocker))
    monkeypatch.setattr("core.crypto.fetcher._get", blocker)
    monkeypatch.setattr(review, "_crypto_4h", blocker)
    monkeypatch.setattr(EmpiricalTracker, "calculate_rolling_rank_ic_and_factor_weights", blocker)


@pytest.fixture
def market(monkeypatch):
    prices = {"2330.TW": history(), "^TWII": history()}
    calls = []

    def fetch(key):
        calls.append(key)
        return prices[key]

    monkeypatch.setattr(review, "_daily", fetch)
    return prices, calls


def make_ledger(folder, *rows):
    target = folder / "history.json"
    target.write_text(json.dumps(rows), encoding="utf8")
    return EmpiricalTracker(target)


def test_overnight_scan_uses_next_open_costs_and_exact_index_interval(tmp_path, market):
    prices, calls = market
    prices["^TWII"][DAYS[1]] = review.Bar(110, 126, 108, 125, 0)
    prices["^TWII"][DAYS[6]] = review.Bar(131, 135, 125, 132, 0)
    ledger = make_ledger(tmp_path, sample(timestamp="2026-12-08 08:59:59"))
    original = ledger.ledger_path.read_bytes()
    preview = ledger.auto_settle_ledger(persist=False)
    assert not preview["persisted"]
    assert ledger.records == json.loads(original) and ledger.ledger_path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [ledger.ledger_path]
    assert calls == ["2330.TW", "^TWII"]
    result, = preview["results"]
    assert result["fill_date"] == DAYS[1].isoformat() and result["exit_date"] == DAYS[6].isoformat()
    assert result["bar_count"] == 6 and result["entry_ref"] == 100 and result["exit_price"] == 103
    assert result["t1_return_pct"] == 1 and result["t3_return_pct"] == 2 and result["t5_return_pct"] == 3
    cost = 2.03 * .1425 + 1.03 * .3
    assert result["cost_pct"] == pytest.approx(cost, abs=1e-6)
    assert result["t5_net_return_pct"] == pytest.approx(3 - cost, abs=1e-6)
    assert result["benchmark_return_pct"] == 20
    assert result["t5_alpha_pct"] == pytest.approx(3 - cost - 20, abs=1e-6)
    commit = ledger.auto_settle_ledger()
    assert commit["results"] == preview["results"] and commit["persisted"]
    assert ledger.audit_predictions()["pools"]["tw_stock"]["matured_count"] == 1
    saved = ledger.ledger_path.read_bytes()
    calls.clear()
    assert ledger.auto_settle_ledger()["newly_settled"] == 0
    assert not calls and saved == ledger.ledger_path.read_bytes()


@pytest.mark.parametrize("action,low,high", [("BUY", 95, 99), ("SELL", 55, 62)])
def test_gap_over_zone_no_fill_or_sixth_day_lookahead(tmp_path, market, action, low, high):
    prices, calls = market
    for day in DAYS[1:6]:
        prices["2330.TW"][day] = review.Bar(70, 72, 68, 71, 1000)
    prices["2330.TW"][DAYS[6]] = review.Bar(70, 110, 50, 71, 1000)
    row = sample(action=action, entry_range=[low, high], t5_net_return_pct=10, mfe_pct=1, entry_ref=100)
    ledger = make_ledger(tmp_path, row)
    result = ledger.auto_settle_ledger()
    settled, = ledger.records
    assert settled["outcome"] == "ZONE_NOT_TOUCHED" and settled["exit_date"] == DAYS[5].isoformat()
    assert not set(settled) & {"entry_ref", "t5_net_return_pct", "exit_price", "fill_date", "mfe_pct"}
    assert result["newly_settled"] == 1 and calls == ["2330.TW"]
    assert ledger.audit_predictions()["pools"]["tw_stock"]["not_touched_count"] == 1


@pytest.mark.parametrize("action,band,entry", [
    ("BUY", [94, 99], 99), ("BUY", [98, 102], 100), ("SELL", [101, 108], 101),
    ("BUY", [101, 101], 101),
])
def test_fill_is_in_both_ranges_at_the_open_or_first_cross(tmp_path, market, action, band, entry):
    ledger = make_ledger(tmp_path, sample(action=action, entry_range=band))
    one, = ledger.auto_settle_ledger()["results"]
    assert one["entry_ref"] == entry and one["entry_mode"] == "zone_touch"
    assert one["at_open"] is (entry == 100)
    if entry != 100:
        assert one["benchmark_status"] == "INTRABAR_ENTRY"
        assert one["t5_alpha_pct"] is one["benchmark_return_pct"] is None


def test_delayed_touch_starts_an_independent_horizon_and_discards_pre_entry_high(tmp_path, market, monkeypatch):
    prices, _ = market
    prices["2330.TW"][DAYS[5]] = review.Bar(100, 119, 93, 95, 100)
    item = sample(entry_range=[92, 94], take_profit=111)
    ledger = make_ledger(tmp_path, item)
    monkeypatch.setattr(decision_policy, "last_closed_session", lambda: DAYS[9].isoformat())
    assert ledger.auto_settle_ledger()["pending_reasons"] == {"NOT_MATURE": 1}
    assert ledger.records == [item]
    monkeypatch.setattr(decision_policy, "last_closed_session", lambda: DAYS[10].isoformat())
    ledger.auto_settle_ledger()
    row, = ledger.records
    assert row["entry_ref"] == 94 and row["fill_date"] == DAYS[5].isoformat()
    assert row["exit_date"] == DAYS[10].isoformat()
    assert row["outcome"] == "T5_SETTLED" and row["mfe_pct"] == pytest.approx(13 / 94 * 100)
    assert row["mae_pct"] == pytest.approx(100 / 94)


@pytest.mark.parametrize("action,stop,target,sign", [("BUY", 99, 105, 1), ("SELL", 105, 99, -1)])
def test_barriers_do_not_replace_fixed_horizon_returns(tmp_path, market, action, stop, target, sign):
    ledger = make_ledger(tmp_path, sample(action=action, stop_loss=stop, take_profit=target))
    one, = ledger.auto_settle_ledger()["results"]
    assert one["outcome"] == "SL_HIT" and one["return_basis"] == "FIXED_HORIZON"
    assert one["exit_price"] == 103 and one["t5_return_pct"] == sign * 3
    assert one["t5_alpha_pct"] == pytest.approx(one["t5_net_return_pct"] - sign * 3)


def test_benchmark_has_no_fallback_and_tax_depends_on_instrument(tmp_path, market):
    prices, calls = market
    del prices["^TWII"][DAYS[1]]
    ledger = make_ledger(tmp_path, sample())
    one, = ledger.auto_settle_ledger()["results"]
    assert one["benchmark_return_pct"] is one["t5_alpha_pct"] is None
    assert one["benchmark_status"] == "MISSING_MATCHED_BENCHMARK"
    assert calls == ["2330.TW", "^TWII"]
    assert tw_round_trip_cost_pct("23301") == pytest.approx(.285)
    assert tw_round_trip_cost_pct("006208.TW") == pytest.approx(.385)


@pytest.mark.parametrize("patch,reason", [
    ({"updated_at": "2026-12-08 09:00:00"}, "INVALID_PREDICTION_TIME"),
    ({"timestamp": "2026-12-07 11:59:00"}, "INVALID_PREDICTION_TIME"),
    ({"timestamp": "2026-12-07"}, "INVALID_PREDICTION_TIME"),
    ({"updated_at": None}, "INVALID_PREDICTION_TIME"),
    ({"action": "觀望"}, "UNVERIFIED_PLAN"), ({"confidence": False}, "UNVERIFIED_PLAN"),
    ({"plan_status": "ON-HOLD"}, "UNVERIFIED_PLAN"), ({"entry_range": [99, 90]}, "INVALID_ENTRY_ZONE"),
    ({"settled": 0}, "UNVERIFIED_STATUS"), ({"price": 50}, "SIGNAL_CLOSE_MISMATCH"),
    ({"board": ".TWO"}, "AMBIGUOUS_BOARD"), ({"symbol": "ABC.TW"}, "UNKNOWN_TW_SYMBOL"),
    ({"symbol": "2330", "board": "TYPO"}, "UNKNOWN_BOARD"),
    ({"stop_loss": -2}, "INVALID_BARRIER"), ({"take_profit": 88}, "INVALID_BARRIER"),
])
def test_invalid_signal_is_reported_without_mutation(tmp_path, market, patch, reason):
    row = sample(**patch)
    ledger = make_ledger(tmp_path, row)
    result = ledger.auto_settle_ledger()
    assert not result["persisted"] and result["pending_reasons"] == {reason: 1}
    assert ledger.records == [row] and json.loads(ledger.ledger_path.read_bytes()) == [row]


@pytest.mark.parametrize("bad", [
    None, review.Bar(None, 103, 97, 101, 1000), review.Bar(102, 100, 101, 99, 1000),
    review.Bar(100, 105, 90, 104, 0), review.Bar(100, float("inf"), 95, 104, 1),
])
def test_missing_untraded_or_corrupt_sessions_never_fall_back_to_another_board(tmp_path, market, bad):
    prices, calls = market
    if bad is None:
        del prices["2330.TW"][DAYS[1]]
    else:
        prices["2330.TW"][DAYS[1]] = bad
    ledger = make_ledger(tmp_path, sample())
    assert not ledger.auto_settle_ledger()["results"] and calls == ["2330.TW"]
    assert not ledger.records[0]["settled"]


def test_repeated_observations_do_not_double_count_and_unknown_versions_are_immutable(tmp_path, market):
    ledger = make_ledger(tmp_path, sample(), sample("2330 公司"), sample("2317.TW", settled=True))
    result = ledger.auto_settle_ledger()
    assert result["pending_reasons"] == {"DUPLICATE_OBSERVATION": 2}
    assert result["total_settled"] == 1 and not result["persisted"]
    assert market[1] == []


def test_mid_review_revision_blocks_publication(tmp_path, market, monkeypatch):
    ledger = make_ledger(tmp_path, sample())
    original = review._daily

    def revised(key):
        ledger.ledger_path.write_text(json.dumps([sample(confidence=85)]))
        return original(key)

    monkeypatch.setattr(review, "_daily", revised)
    with pytest.raises(RuntimeError, match="PREDICTION_LEDGER_CONFLICT"):
        ledger.auto_settle_ledger()
    assert ledger.records == [sample()]
    assert EmpiricalTracker(ledger.ledger_path).records == [sample(confidence=85)]


def test_daily_adapter_checks_shape_order_and_exact_dates(monkeypatch):
    data = [[d.isoformat() for d in DAYS]] + [[100] * len(DAYS) for _ in range(5)]
    monkeypatch.setitem(sys.modules, "tw_technical", SimpleNamespace(fetch_ohlcv=lambda sym: data))
    assert review._daily("2330.TW")[SIGNAL] == review.Bar(100, 100, 100, 100, 100)
    data[0][1] = data[0][0]
    with pytest.raises(review.Unsettled, match="AMBIGUOUS_TRADING_DATES"):
        review._daily("2330.TW")
    data[0].pop()
    with pytest.raises(review.Unsettled, match="INCOMPLETE_PRICE_HISTORY"):
        review._daily("2330.TW")


@pytest.mark.parametrize("flag", ["QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"])
def test_offline_crypto_review_never_opens_public_requests(monkeypatch, tmp_path, flag):
    monkeypatch.setattr(review, "_crypto_4h", PUBLIC_CANDLES)
    monkeypatch.setenv(flag, "1")
    ledger = make_ledger(tmp_path, sample("CRYPTO:ETHUSDT", action="SELL"))
    assert ledger.auto_settle_ledger()["pending_reasons"] == {"OFFLINE_CRYPTO_HISTORY": 1}


def candles(start, n=35):
    rows = []
    for i in range(n):
        stamp = start + i * review.FOUR_HOURS
        rows.append([stamp, "100", "101", "64", str(100 - i), "28.5", stamp + review.FOUR_HOURS - 1])
    return rows


def test_crypto_review_requires_exact_complete_timestamped_exchange_bars(monkeypatch):
    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    start = review._crypto_start(sample("ETHUSDT"))
    assert review._taipei(start) == datetime(2026, 12, 7, 20, tzinfo=review.TAIPEI)
    series = candles(start)
    urls = []

    def reply(url):
        urls.append(url)
        return series

    monkeypatch.setattr("core.crypto.fetcher._get", reply)
    assert len(PUBLIC_CANDLES("ETHUSDT", start)) == 35
    assert urls == [f"https://fapi.binance.com/fapi/v1/klines?symbol=ETHUSDT&interval=4h&startTime={start}&limit=35"]
    series[-1][6] += 1
    with pytest.raises(review.Unsettled, match="AMBIGUOUS_CANDLE_TIMES"):
        PUBLIC_CANDLES("ETHUSDT", start)
    del series[1]
    with pytest.raises(review.Unsettled, match="AMBIGUOUS_CANDLE_TIMES"):
        PUBLIC_CANDLES("ETHUSDT", start)
    with pytest.raises(review.Unsettled, match="UNKNOWN_CRYPTO_SYMBOL"):
        PUBLIC_CANDLES("BTCUSDT&interval=1m", start)


def test_prefixed_short_forecast_uses_next_4h_open_and_thirty_completed_bars(tmp_path, monkeypatch):
    events = []

    def series(code, start):
        events.append((code, start))
        return {
            start+i*review.FOUR_HOURS: review.Bar(100, 101, 60, 99-i if code == "ETHUSDT" else 98, 128)
            for i in range(35)
        }

    monkeypatch.setattr(review, "_daily", lambda sym: pytest.fail("no Taiwan market fetch"))
    monkeypatch.setattr(review, "_crypto_4h", series)
    row = sample("CRYPTO:ETHUSDT", action="SELL")
    ledger = make_ledger(tmp_path, row)
    start = review._crypto_start(row)
    end = review._taipei(start + 30 * review.FOUR_HOURS)
    monkeypatch.setattr(market_time, "market_now", lambda: end - timedelta(milliseconds=1))
    assert ledger.auto_settle_ledger()["pending_reasons"] == {"NOT_MATURE": 1}
    assert not events
    monkeypatch.setattr(market_time, "market_now", lambda: end)
    result, = ledger.auto_settle_ledger()["results"]
    assert events == [("ETHUSDT", start), ("BTCUSDT", start)]
    assert result["side"] == "short" and result["bar_count"] == 30
    assert result["fill_at"] == "2026-12-07T20:00:00+08:00"
    assert result["exit_at"] == "2026-12-12T20:00:00+08:00"
    assert result["exit_price"] == 70 and result["t5_return_pct"] == 30
    assert result["t1_return_pct"] == 6 and result["t3_return_pct"] == 18
    assert result["t5_net_return_pct"] == 29.915
    assert result["benchmark_return_pct"] == -2 and result["t5_alpha_pct"] == 27.915
    assert ledger.audit_predictions()["pools"]["crypto_futures"]["matured_count"] == 1
    ledger.records[0]["bar_count"] = 29
    assert ledger.audit_predictions()["pools"]["crypto_futures"]["excluded_count"] == 1


def test_repeated_forecasts_share_the_same_cached_series(tmp_path, market):
    prices, calls = market
    prices["2330.TW"][DAYS[1]] = review.Bar(100, 103, 99, 100, 100)
    row = sample(date=DAYS[1].isoformat(), timestamp=DAYS[1].isoformat() + " 14:00:00")
    ledger = make_ledger(tmp_path, sample(), row)
    assert ledger.auto_settle_ledger()["newly_settled"] == 2
    assert calls == ["2330.TW", "^TWII"]


def test_public_history_unavailable_keeps_the_original_key(tmp_path, market, monkeypatch):
    def timeout(_):
        raise TimeoutError("private location")

    monkeypatch.setattr(review, "_daily", timeout)
    ledger = make_ledger(tmp_path, sample(board=".TW"))
    assert ledger.auto_settle_ledger()["pending_reasons"] == {"PRICE_HISTORY_UNAVAILABLE": 1}


def test_cli_preview_and_explicit_commit_are_distinct(tmp_path, market, capsys):
    import main

    store = make_ledger(tmp_path, sample(stop_loss=99, take_profit=105))
    raw = store.ledger_path.read_bytes()

    def render(**options):
        main.cmd_audit_performance(SimpleNamespace(ledger=str(store.ledger_path), **options))
        return capsys.readouterr().out

    out = json.loads(render(json=True))
    assert "preview" not in out and out["pools"]["tw_stock"]["pending_count"] == 1 and not market[1]
    data = json.loads(render(preview=True, json=True))
    assert data["preview"]["newly_settled"] == 1 and data["pools"]["tw_stock"]["pending_count"] == 1
    text = render(preview=True)
    assert "未寫入" in text and "先觸及停損" in text and "未納入試算" in text
    assert store.ledger_path.read_bytes() == raw
    committed = json.loads(render(settle=True, json=True))
    assert committed["settlement"]["persisted"] and committed["pools"]["tw_stock"]["matured_count"] == 1
    assert store.ledger_path.read_bytes() != raw
    with pytest.raises(SystemExit) as exc:
        main.cmd_audit_performance(SimpleNamespace(ledger=str(tmp_path / "absent"), json=True))
    assert exc.value.code == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PREDICTION_LEDGER_NOT_FOUND"


@pytest.mark.parametrize("patch", [
    {"entry_ref": 102}, {"exit_price": 104}, {"side": "short"}, {"cost_basis": "not_charged"},
    {"t5_alpha_pct": 33}, {"instrument": "2308.TW"}, {"settlement_version": 3},
    {"t5_return_pct": 50, "t5_net_return_pct": 50 - (2.03 * .1425 + 1.03 * .3)},
])
def test_tampered_calculations_cannot_become_net_return_labels(tmp_path, market, patch):
    ledger = make_ledger(tmp_path, sample())
    ledger.auto_settle_ledger()
    assert ledger.audit_predictions()["pools"]["tw_stock"]["matured_count"] == 1
    ledger.records[0].update(patch)
    assert ledger.audit_predictions()["pools"]["tw_stock"]["matured_count"] == 0


def test_independent_calendar_for_a_weekend_crypto_close(tmp_path, monkeypatch):
    monkeypatch.setattr(decision_policy, "last_closed_session", lambda: "2026-12-11")
    monkeypatch.setattr(market_time, "market_now", lambda: datetime(2026, 12, 12, 20, tzinfo=review.TAIPEI))

    def series(code, start):
        return {start + i * review.FOUR_HOURS: review.Bar(100, 110, 95, 103, 1) for i in range(30)}

    monkeypatch.setattr(review, "_crypto_4h", series)
    ledger = make_ledger(tmp_path, sample("BTCUSDT", action="BUY"))
    ledger.auto_settle_ledger()
    pools = ledger.audit_predictions()["pools"]
    assert pools["crypto_futures"]["as_of"] == "2026-12-12" and pools["crypto_futures"]["matured_count"] == 1
    assert pools["tw_stock"]["as_of"] == "2026-12-11"


def test_crypto_recorder_keeps_the_score_used_for_short_selection(tmp_path, monkeypatch):
    from core import empirical_tracker
    from core.crypto import recorder

    ledger = make_ledger(tmp_path)
    monkeypatch.setattr(recorder, "ENABLE_SHORT_ALPHA", True)
    monkeypatch.setattr(recorder, "notify_line", lambda *a: pytest.fail("unexpected notification"))
    monkeypatch.setattr(empirical_tracker, "EmpiricalTracker", lambda: ledger)
    signal = dict(symbol="ETHUSDT", price=100, main_dir="做空", short_score=88, score=42,
                  short_zone=dict(entry_low=99, entry_high=102, stop=105, target1=92))
    recorder.record_signals([signal], "test", db_path=str(tmp_path / "crypto.db"))
    point, = ledger.records
    assert point["symbol"] == "CRYPTO:ETHUSDT" and point["action"] == "SELL"
    assert point["confidence"] == point["base_score"] == 88


def test_clean_import_does_not_touch_the_account_and_sizing_still_checks_it():
    import subprocess

    probe = """
import os, sys
from types import SimpleNamespace
calls = []
class Breaker:
    def __init__(self):
        calls.append("opened")
    def check_pre_trade(self, equity, *, trade_type):
        calls.append(trade_type)
        return False, "blocked"

sys.modules["core.circuit_breaker"] = SimpleNamespace(CircuitBreaker=Breaker)
from core.crypto import fetcher, constants, risk_sizer
from pipelines import crypto_futures
assert not calls, calls
os.environ["ENABLE_CIRCUIT_BREAKER"] = "1"
assert risk_sizer.fixed_risk_size(100, 95) is None
assert risk_sizer.fixed_risk_size(100, 95) is None
assert calls == ["opened", "crypto", "crypto"], calls
"""
    subprocess.run([sys.executable, "-c", probe], check=True, timeout=45)
