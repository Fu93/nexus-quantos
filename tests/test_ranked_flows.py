"""Accounting identities and release boundaries for the desk's branch panels."""
from datetime import date, timedelta
from pathlib import Path
import shutil
from statistics import correlation

import pytest

from api.services.terminal_chip_service import TerminalChipService
from core.broker_chip import BrokerChipEngine
from core.broker_win_rate_engine import BrokerWinRateEngine
from core.db_helper import db_session
from core.margin_chip_engine import calculate_margin_liquidation_ladder
from core.trading_calendar import is_trading_day
from core.whale_syndicate_engine import WhaleSyndicateEngine


DAYS = [
    dt.isoformat() for offset in range(110)
    if is_trading_day(dt := date(2025, 1, 1) + timedelta(days=offset))
]


@pytest.fixture
def books(tmp_path, monkeypatch):
    engine = BrokerChipEngine(str(tmp_path))
    monkeypatch.setattr(engine.inst_mgr, "_sync_market_if_needed", lambda: None)
    # All fixtures use on-disk ranked reports, never the network fallback.
    monkeypatch.setattr(engine.branch_pipeline, "fetch_branch_details", engine.branch_pipeline._load_from_db)
    market = tmp_path / "market_data.db"
    prices = tmp_path / "institutional.db"
    with db_session(prices) as db:
        db.execute("CREATE TABLE daily_quotes (code TEXT, date TEXT, close REAL)")
    return engine, market, prices


def branch(db, name, sizes, *, rank=1, parent="1234", start=0):
    with db_session(db) as con:
        for day, net in zip(DAYS[start:], sizes):
            if net is None:
                continue
            con.execute(
                "INSERT INTO broker_branch_daily VALUES (?, '2330', ?, ?, ?, ?, ?, ?, ?, ?, 'local')",
                (day, "BUY" if net >= 0 else "SELL", rank, parent, name,
                 max(net, 0) + 7, max(-net, 0) + 7, net, abs(net) / 100),
            )


def prices(db, values):
    with db_session(db) as con:
        con.executemany("INSERT INTO daily_quotes VALUES ('2330', ?, ?)", zip(DAYS, values))


def test_one_day_with_fifteen_parent_ids_is_not_a_correlation(books):
    _, market, quotes = books
    for rank in range(1, 16):
        branch(market, f"A{rank}", [10], rank=rank, parent=str(rank))
        branch(market, f"B{rank}", [-9], rank=rank, parent=str(rank))
    prices(quotes, [None, 99, 123])
    study = WhaleSyndicateEngine(market, quotes)
    first = study.analyze_syndicate("2330.TWO")
    assert first["has_data"] and first["branch_count"] == 30
    assert first["trade_dates_analyzed"] == 1 and first["observed_net_lots"] == 15
    assert first["daily"] == [{
        "date": DAYS[0], "branches": 30, "net_buy_lots": 150, "net_sell_lots": 135, "net_lots": 15,
    }]
    assert first["reason"] == "INSUFFICIENT_PAIRED_OBSERVATIONS"
    assert first["members"] == [] and first["pair_screen"]["correlation"] is None
    for key in ("spot_price", "net_buy_weighted_close", "close_gap_pct", "has_pseudo_foreign",
                "syndicate_vwap", "total_inventory_lots", "holding_pct", "unrealized_pnl_pct", "lifecycle_phase"):
        assert first[key] is None
    # Same object must reflect a corrected or newly arrived quote.
    with db_session(quotes) as con:
        con.execute("UPDATE daily_quotes SET close = 110 WHERE date=?", (DAYS[0],))
    latest = study.analyze_syndicate("2330.TW")
    assert latest["spot_price"] == latest["net_buy_weighted_close"] == 110
    assert latest["close_gap_pct"] == 0


def test_only_common_rankings_enter_pair_and_screen(books, monkeypatch):
    import core.whales_screener as screener
    import core.whale_syndicate_engine as module

    _, market, quotes = books
    branch(market, "A", [10, -8, 90, 70, 40, 100000])
    branch(market, "B", [30, -4, 70, 90, 40, None], rank=2)
    branch(market, "C", [1] * 6, rank=3)  # constant, undefined r
    study = WhaleSyndicateEngine(market, quotes)
    assert not study.analyze_syndicate("2330", 5)["pair_available"]
    record = study.analyze_syndicate("2330", 6)
    pair = record["pair_screen"]
    assert pair["paired_dates"] == DAYS[:5] and pair["both_buying"] == 4
    assert pair["common_sessions"] == 5 and pair["comparable_pairs"] == 1
    assert pair["correlation"] == pytest.approx(correlation([10, -8, 90, 70, 40], [30, -4, 70, 90, 40]), abs=5e-6)
    assert [item["observations"] for item in record["members"]] == [6, 5]
    assert [item["name"] for item in record["members"]] == ["A", "B"]
    monkeypatch.setattr(screener, "MKT_DB_PATH", market)
    monkeypatch.setattr(module, "whale_syndicate_engine", study)
    rows = screener.WhalesScreenerEngine().scan_syndicates()
    assert len(rows) == 1 and rows[0]["code"] == "2330"
    assert rows[0]["price"] is None and rows[0]["price_date"] == DAYS[5]
    assert rows[0]["radar_score"] == round(pair["correlation"] * 100, 2)
    assert "unrealized_pnl_pct" not in rows[0]


@pytest.mark.parametrize("x,y", [
    ([1, 2, 3, 4, 5], [5, 4, 3, 2, 1]),
    ([50, 100, -3, -2, -1], [51, 101, -3, -2, -1]),
])
def test_inversely_correlated_or_too_few_joint_buys(books, x, y):
    _, market, quotes = books
    branch(market, "A", x)
    branch(market, "B", y, rank=2)
    r = WhaleSyndicateEngine(market, quotes).analyze_syndicate("2330")
    assert r["reason"] == "NO_MATCHING_PAIR" and r["pair_screen"]["comparable_pairs"] == 1
    assert not r["pair_available"]


def test_close_proxy_uses_buy_weights_and_requires_all_corresponding_prices(books):
    _, market, quotes = books
    branch(market, "A", [100, 300, -400])
    branch(market, "B", [-10000, -10, -20], rank=2)
    prices(quotes, [100, 120, 110])
    study = WhaleSyndicateEngine(market, quotes)
    r = study.analyze_syndicate("2330")
    assert r["net_buy_weighted_close"] == 115
    assert r["close_gap_pct"] == round((110 / 115 - 1) * 100, 3)
    assert study.analyze_syndicate("2330", 1)["net_buy_weighted_close"] is None
    with db_session(quotes) as db:
        db.execute("UPDATE daily_quotes SET close = 0 WHERE date=?", (DAYS[0],))
    assert study.analyze_syndicate("2330")["net_buy_weighted_close"] is None


@pytest.mark.parametrize("edit", [
    "UPDATE broker_branch_daily SET broker_name=' '",
    "UPDATE broker_branch_daily SET trade_date='2026-02-30'",
    "UPDATE broker_branch_daily SET buy_lots=-1",
    "UPDATE broker_branch_daily SET sell_lots=1.5",
    "UPDATE broker_branch_daily SET net_lots=3",
    "UPDATE broker_branch_daily SET net_lots=NULL",
    "UPDATE broker_branch_daily SET buy_lots=12, net_lots=5 WHERE rank=2",
])
def test_bad_or_conflicting_rows_fail_closed_and_exact_duplicates_do_not_double_count(books, edit):
    _, market, quotes = books
    branch(market, "A", [100])
    branch(market, "A", [100], rank=2)
    study = WhaleSyndicateEngine(market, quotes)
    assert study.analyze_syndicate("2330")["observed_net_lots"] == 100
    with db_session(market) as con:
        con.execute(edit)
    assert study.analyze_syndicate("2330")["reason"] == "INVALID_RANKINGS"
    assert BrokerWinRateEngine(market, quotes).analyze_stock_brokers("2330")["reason"] == "INVALID_HISTORY"


@pytest.mark.parametrize("limit", [0, 253, True, 1.5, "5"])
def test_invalid_selection_is_refused(books, limit):
    _, market, quotes = books
    with pytest.raises(ValueError):
        WhaleSyndicateEngine(market, quotes).analyze_syndicate("2330", limit)
    with pytest.raises(ValueError):
        BrokerWinRateEngine(market, quotes).analyze_stock_brokers("2330", limit)


def test_event_outcomes_require_complete_windows_and_normalize_the_sell_direction(books):
    _, market, quotes = books
    study = BrokerWinRateEngine(market, quotes)
    assert study.analyze_stock_brokers("2330")["reason"] == "NO_RANKINGS"
    branch(market, "A", [-40] * 7 + [-39, -50, -60])
    branch(market, "B", [50] * 7, rank=2)
    assert study.analyze_stock_brokers("2330")["reason"] == "NO_PRICES"
    prices(quotes, [100] * 5 + [90] * 5)
    result = study.analyze_stock_brokers("2330.TWO")
    assert result["completed_events"] == 10 and result["pending_events"] == 6
    assert result["last_price_date"] == DAYS[9]
    a, b = result["winner_brokers"][0], result["loser_brokers"][0]
    assert a["broker_name"] == "A" and a["wins"] == a["total_trades"] == 5
    assert a["avg_return_pct"] == 10 and a["total_net_lots"] == -200
    assert b["broker_name"] == "B" and b["win_rate_pct"] == 0 and b["avg_return_pct"] == -10
    assert not study.analyze_stock_brokers("2330", 4)["has_data"]
    with db_session(quotes) as db:
        db.executemany("INSERT INTO daily_quotes VALUES ('2330', ?, ?)", [(DAYS[10], 91), (DAYS[11], 92)])
    newer = study.analyze_stock_brokers("2330", 5)
    assert newer["profiles"][0]["first_event"] == DAYS[2]
    assert newer["profiles"][0]["last_outcome"] == DAYS[11]
    assert newer["profiles"][0]["wins"] == 3
    assert newer["pending_events"] == 2


@pytest.mark.parametrize("bad", [None, "bad", -1, 0, float("inf")])
def test_invalid_intervening_price_does_not_shorten_or_extend_the_observation(books, bad):
    _, market, quotes = books
    branch(market, "A", [500] * 6)
    prices(quotes, [100] * 5 + [bad] + [101] * 10)
    profile = BrokerWinRateEngine(market, quotes).analyze_stock_brokers("2330")
    assert profile["missing_price_events"] == 6 and profile["completed_events"] == 0
    assert not profile["has_data"]


def test_packaged_snapshot_reports_the_two_distinct_clocks(tmp_path):
    demo = Path(__file__).resolve().parents[1] / "examples/demo_snapshot"
    market = shutil.copyfile(demo / "market_data_demo.db", tmp_path / "m.db")
    quotes = shutil.copyfile(demo / "institutional_demo.db", tmp_path / "i.db")
    study = WhaleSyndicateEngine(market, quotes).analyze_syndicate("2330")
    assert study["branch_count"] == 30 and study["trade_dates"] == ["2026-12-18"]
    assert study["daily"][0]["net_buy_lots"] == 20823
    assert study["daily"][0]["net_sell_lots"] == 18273
    assert study["observed_net_lots"] == 2550 and not study["pair_available"]
    # The official DB has only 12/22. The demo additionally provides cached bars,
    # whose 12/18 close is verified separately through the running web app.
    assert study["spot_price"] is None and study["net_buy_weighted_close"] is None
    assert study["leaders"][0]["net_lots"] == 4219


def institutional_reports(books, sessions):
    _, _, prices = books
    with db_session(prices) as db:
        db.executemany(
            "INSERT INTO institutional_daily VALUES (?, '2330', 5000, 3000, 2000, 10000, 'local', 0, 2000)",
            [(day,) for day in sessions],
        )


def analyze(engine, n=60, *, volumes=None, dates=None, closes=None):
    values = closes if closes is not None else [100.0] * n
    return engine.analyze_chips(
        "2330", o=values, h=values, l=values, c=values,
        v=volumes if volumes is not None else [100000] * n,
        dates=dates if dates is not None else DAYS[:n],
    )


def test_institutional_denominator_uses_exact_five_days_not_all_sixty(books, monkeypatch):
    import core.broker_chip as module

    engine, market, _ = books
    institutional_reports(books, DAYS[:60])
    branch(market, "A", [120], start=59)
    branch(market, "B", [-30], start=59, rank=2)
    result = analyze(engine, volumes=[200000] * 55 + [100000] * 5)
    assert result.concentration_5d == result.concentration_1d == 10
    assert result.concentration_20d == round(200000 / 3500000 * 100, 2)
    assert result.foreign_conc_5d_pct == 5 and result.trust_conc_5d_pct == 3
    assert result.matched_inst_sessions == 20 and result.institutional_sessions == 60
    assert result.net_top15_diff == 90 and result.broker_breadth_diff is None
    assert result.vwap_sessions == 60 and result.score_coverage_pct == 100
    assert result.anchor_cost_60d == result.anchor_cost == 100
    assert not result.safety_grade and result.faction_purity is None
    monkeypatch.setattr(module, "BrokerChipEngine", lambda: engine)
    monkeypatch.setattr(engine, "analyze_chips", lambda code: result)
    details = TerminalChipService.get_chip_details("2330.TW")
    assert details["broker_breadth_diff"] is None
    assert details["concentration"]["top15_diff_lots"] == 90
    assert details["anchor_cost"]["cost_60d"] == 100
    assert details["chip_score"] == result.chip_score and details["safety_grade"] is None
    assert details["top_buyers"][0]["net_lots"] == 120
    assert details["top_sellers"][0]["sell_lots"] == 37
    assert details["top_buyers"][0]["vwap_cost"] is None
    assert details["scalper_alert"]["is_scalper_dominant"] is None


@pytest.mark.parametrize("reports,expected,coverage", [
    ([], 0, 50),
    (DAYS[18:20], 2, 75),
    (DAYS[:19], 0, 50),
    (DAYS[:17] + DAYS[18:20], 2, 75),
    (DAYS[20:21], 0, 50),
    (DAYS[:21], 20, 100),  # Ignore tomorrow and still use all twenty visible reports.
    (DAYS[:20], 20, 100),
])
def test_no_credit_for_missing_misaligned_or_future_reports(books, reports, expected, coverage):
    engine, _, _ = books
    institutional_reports(books, reports)
    result = analyze(engine, 20)
    assert result.matched_inst_sessions == expected
    assert result.score_coverage_pct == coverage
    assert result.is_inst_backed == (expected >= 5)
    assert ("concentration_institutional" in result.score_components_missing) == (expected < 5)
    assert (result.concentration_20d is not None) == (expected >= 20)


@pytest.mark.parametrize("n,volumes,closes,expected", [
    (19, None, None, 0), (20, None, None, 20), (59, None, None, 20), (60, None, None, 60),
    (60, [0] * 40 + [1] * 20, None, 20), (20, [0] * 20, None, 0),
    (20, [1] * 19, None, 0), (20, [-1] + [10] * 19, None, 0),
    (20, None, [101] * 19 + [float("nan")], 0),
])
def test_vwap_requires_full_valid_price_and_volume_window(books, n, volumes, closes, expected):
    result = analyze(books[0], n, volumes=volumes, closes=closes)
    assert result.vwap_sessions == expected
    assert ("cost_anchor" in result.score_components_missing) == (expected < 20)


def test_obv_diagnostic_is_invariant_to_observations_before_the_window(books):
    engine = books[0]
    tail = [100 - 0.02 * i for i in range(20)]
    assert analyze(engine, 20, closes=tail).is_distributing
    for prefix in ([90, 91, 92], [110, 109, 108]):
        result = analyze(engine, 23, closes=prefix + tail, volumes=[10000000] * 3 + [100000] * 20)
        assert result.is_distributing and "100.0%" in result.volume_structure_desc
    assert not analyze(engine, 20).is_distributing


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), 0, -1, True, "40"])
def test_missing_or_invalid_price_has_no_margin_scenario(bad):
    for spot, history in ((bad, [100.0]), (100.0, [bad])):
        result = calculate_margin_liquidation_ladder("2330.TW", spot, [DAYS[0]], history)
        assert result["stress_status"] == "DATA_UNAVAILABLE"
        assert result["mmr_pct"] is result["trigger_price_130"] is result["cost_observations"] is None
        assert result["current_price"] in (None, 100.0)


@pytest.mark.parametrize("price,band", [
    (105, "MMR_SAFE"), (90, "MMR_HEALTHY"), (84, "MMR_WATCH"),
    (78, "MARGIN_CALL_WARNING"), (77, "LIQUIDATION_CASCADE"),
])
def test_margin_ladder_is_an_explicit_close_mean_scenario(price, band):
    r = calculate_margin_liquidation_ladder("2330.TW", price, DAYS[:2], [90.0, 110.0])
    assert r["margin_cost"] == 100 and r["loan_ratio"] == 0.6
    assert r["trigger_price_130"] == 78 and r["stress_status"] == band
    assert r["mmr_pct"] == round(price / 60 * 100, 1)
    assert r["distance_to_call_pct"] == round((price - 78) / price * 100, 1)
    assert r["cost_observations"] == 2 and r["cost_start"] == DAYS[0] and r["cost_end"] == DAYS[1]
    assert r["vacuum_zone"] == (None, None) and "假設" in r["desc"]
    assert calculate_margin_liquidation_ladder("6488.TWO", price, DAYS[:2], [90, 110])["loan_ratio"] == 0.5
    assert calculate_margin_liquidation_ladder("2330.TW", price, DAYS[:2], [90])["mmr_pct"] is None
    assert calculate_margin_liquidation_ladder("2330.TW", price, DAYS[:2][::-1], [90, 100])["mmr_pct"] is None
