"""Read the MACD timeline from a user's chosen closing session."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from core import technical_replay as replay
from core.data_router import DataRouter


def demo(**kwargs):
    return replay.macd_study("2603", source="demo", **kwargs)


def test_key_bar_confirmation_and_entry_are_three_different_observations():
    setup, confirmed, filled = (demo(as_of=f"2026-05-0{n}") for n in (5, 6, 7))
    assert setup["setup_events"][-1]["event"] == "pending"
    assert "仍待" in replay.describe_macd(setup)
    assert setup["pending_order"] is None
    event = confirmed["setup_events"][-1]
    assert event["key_date"] == "2026-05-05" and event["date"] == "2026-05-06"
    assert event["event"] == "confirmed" and event["close"] > event["key_high"]
    assert event["volume"] >= 1.2 * event["volume_ma20"]
    assert confirmed["pending_order"] == "BUY" and "尚待" in replay.describe_macd(confirmed)
    assert confirmed["open_position"] is None and confirmed["equity_curve"][-1]["shares"] == 0
    assert filled["open_position"]["entry_time"] == "2026-05-07"
    assert filled["equity_curve"][-1]["shares"] == 340 and filled["closed_net_twd"] == 0
    assert filled["equity_curve"][:-1] == confirmed["equity_curve"]
    assert confirmed["equity_curve"][:-1] == setup["equity_curve"]
    full = demo()
    assert full["trade_count"] == 3 and full["closed_net_twd"] == -13985.92
    assert full["equity_curve"][-1]["total_equity"] == 986014.08
    assert {x["event"] for x in full["setup_events"]} == {
        "pending", "confirmed", "expired", "invalidated", "invalidated_volume_trap",
    }


def test_tiny_account_logs_the_failed_open_but_never_an_execution():
    report = demo(as_of="2026-05-07", capital=10.)
    failed, = report["rejections"]
    assert failed["date"] == "2026-05-07" and failed["confirmation_time"] == "2026-05-06"
    assert failed["reason"] == "insufficient_cash_or_risk_budget"
    assert report["trade_count"] == 0 and report["profit_factor"] is None
    assert report["equity_curve"][-1]["total_equity"] == 10.


@pytest.mark.parametrize("rule", list("abcde"))
def test_verified_split_is_used_only_for_warmup(rule):
    report = replay.macd_study("0052.TW", source="demo", rule=rule)
    assert report["symbol"] == "0052" and report["strategy_id"] == "strategy_" + rule
    assert report["split_adjustment"]["resumed"] < report["start_date"]
    assert report["assumptions"]["sell_tax_rate"] == .001
    assert all(t["entry_time"] > report["start_date"] for t in report["trades"])
    json.dumps(report, allow_nan=False)


def test_cache_scope_and_unavailable_history(monkeypatch):
    data = replay.demo_bars("2603")
    def cached(self, symbol, *, force_source):
        assert symbol == "2603.TW" and force_source == "TERTIARY"
        return data
    monkeypatch.setattr(DataRouter, "get_ohlcv", cached)
    r = replay.macd_study("2603.TW", source="local")
    assert r["source"] == "local" and r["trades"] == demo()["trades"]
    data[2][-1] = 271.11
    with pytest.raises(ValueError, match="INVALID_EXECUTION_PRICE"):
        replay.macd_study("2603.TW", source="local")
    assert replay.macd_study("2603.TW", source="local", as_of="2026-05-06")["pending_order"] == "BUY"
    data[0][3] = data[0][2]
    with pytest.raises(ValueError, match="MISSING_OR_DUPLICATE_SESSION"):
        replay.macd_study("2603.TW", source="local")


@pytest.mark.parametrize("kwargs", [
    {"rule": "x"}, {"as_of": "2026-12-20"}, {"as_of": "2026-12-24"},
    {"as_of": "2026-01-02"}, {"capital": 0}, {"capital": .001}, {"capital": float("nan")},
])
def test_unverified_study_cannot_return_flat_performance(kwargs):
    with pytest.raises(ValueError):
        demo(**kwargs)


def test_local_absence_or_foreign_currency_never_falls_back_to_demo(monkeypatch):
    monkeypatch.setattr(DataRouter, "get_ohlcv", lambda *a, **kw: None)
    with pytest.raises(ValueError, match="NO_LOCAL_HISTORY"):
        replay.macd_study("2603", source="local")
    for symbol in ("00625K", "00625K.TW", "00888C.TWO"):
        with pytest.raises(ValueError, match="UNSUPPORTED_QUOTE_CURRENCY"):
            replay.macd_study(symbol, source="local")


def test_command_has_one_parseable_output_and_fails_on_missing_exchange(tmp_path):
    def cli(symbol):
        return subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "main.py"),
                               "macd", symbol, "--source", "demo", "--json"], cwd=tmp_path,
                              capture_output=True, text=True, timeout=45)
    good = cli("2412")
    assert good.returncode == 0
    report = json.loads(good.stdout)
    assert report["open_position"]["position_size"] == 281
    assert report["equity_curve"][-1]["total_equity"] == 1003331.07
    assert "281 股" in replay.describe_macd(report)
    bad = cli("2603.TWO")
    assert bad.returncode == 1 and json.loads(bad.stdout) == {
        "status": "DATA_UNAVAILABLE", "reason": "MISSING_DEMO_SYMBOL",
    }
    assert not list(tmp_path.iterdir())
