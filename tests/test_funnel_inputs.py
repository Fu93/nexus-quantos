"""Each screen has one date, one instrument per price and a measured denominator."""

from datetime import date, datetime
from io import BytesIO
import json
import math

import pytest

from core import funnel_screener as fs, institutional_flows
from core.db_helper import db_session
from core.trading_calendar import previous_trading_day

DAY = "2026-12-21"


def candidate(code="2330", **changes):
    item = fs.FunnelCandidate(code, code, ".TW", 100., 4., 1_000_000, 99_000_000, data_date=DAY)
    for key, value in changes.items():
        setattr(item, key, value)
    return item


def bars(*, stock=True, rows=60):
    days = [date.fromisoformat(DAY)]
    while len(days) < rows:
        days.append(previous_trading_day(days[-1]))
    closes = [90.] * (rows-1) + [100.] if stock else [100.] * (rows-1) + [103.]
    return ([d.isoformat() for d in reversed(days)], closes[:], [v+1 for v in closes],
            [v-1 for v in closes], closes, [500_000] * (rows-1) + [1_000_000])


def save(path, values):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(values), encoding="utf-8")


def cache(path, values, **extra):
    save(path, {**dict(zip(("dates", "o", "h", "l", "c", "v"), values, strict=True)), **extra})


@pytest.fixture
def screen(tmp_path, monkeypatch):
    monkeypatch.setattr(fs, "last_closed_session", lambda: DAY)
    monkeypatch.setattr(institutional_flows, "market_now", lambda: datetime(2026, 12, 21, 16))
    monkeypatch.setattr(fs.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("Offline network call"))
    return fs.InstitutionalFunnelScreener(str(tmp_path))


def test_skip_network_even_with_empty_or_bad_local_store(screen, tmp_path):
    assert screen.tier1_full_market_universe() == {}
    assert not list(tmp_path.iterdir())
    screen.database.write_text("malformed")
    assert screen.tier1_full_market_universe() == {}
    assert screen.warnings and "行情不可用" in screen.warnings[-1]


def test_price_changes_use_previous_close_and_undated_or_disputed_rows_cannot_pass(screen, monkeypatch):
    def quotes(req, **kwargs):
        if "tpex.org.tw" in req.full_url:
            row = {"Date": "1151221", "SecuritiesCompanyCode": "6488", "CompanyName": "A",
                   "TradingShares": "1,000,000", "TransactionAmount": "98,500,000",
                   "Close": "99", "Change": "-1"}
            return BytesIO(json.dumps([row, {**row, "SecuritiesCompanyCode": "6123"}]).encode())
        return BytesIO(b"headers\n"
                       b"20261221,2330,A,800000,84000000,,,,105,+5\n"
                       b"20261221,2603,B,800000,84000000,,,,105,X\n"
                       b"20261222,2317,C,800000,84000000,,,,105,+5\n"
                       b"20261218,2408,D,800000,84000000,,,,105,+5\n"
                       b"20261221,6123,E,800000,84000000,,,,105,+5\n"
                       b"20261221,2454,F,0,0,,,,305,0\n"
                       b"20261221,2382,G,1.2,0,,,,220,0\n"
                       b"20261221,0050,H,800000,84000000,,,,105,+5\n"
                       b"notaday,2881,I,800000,84000000,,,,105,+5\n")

    monkeypatch.setenv("QUANTOS_OFFLINE", "0")
    monkeypatch.setattr(fs.urllib.request, "urlopen", quotes)
    result = screen.tier1_full_market_universe()
    assert set(result) == {"2330", "6488", "2603", "2881"}
    assert result["2330"].change_pct == 5.0 and result["6488"].change_pct == -1.0
    assert result["2603"].change_pct is None and result["6488"].board == ".TWO"
    screen.eps_data = {code: [["2026Q3", 1.1]] for code in result}
    assert {c.code for c in screen.tier2_liquidity_and_solvency_filter(result)} == {"2330", "6488", "2603"}
    assert "報價" in result["2881"].rejection_reason


def test_local_volume_receipt_board_and_turnover_proxy(screen, tmp_path):
    with db_session(screen.database) as db:
        db.execute("CREATE TABLE daily_quotes(code, date, close, volume)")
        db.executemany("INSERT INTO daily_quotes VALUES (?,?,?,?)", [
            ("2330", DAY, 100., 950000), ("6488", DAY, 400., 100000), ("2201", DAY, 20., 600000),
            ("2330", "2026-12-22", 500., 2_000_000),
        ])
        db.execute("CREATE TABLE margin_daily(stock_id,market,date)")
        db.executemany("INSERT INTO margin_daily VALUES (?,?,?)", [("2330", "TWSE", DAY), ("6488", "TPEX", DAY)])
        db.execute("CREATE TABLE daily_quote_sessions(date,volume_unit,listed_count,otc_count)")
        db.execute("INSERT INTO daily_quote_sessions VALUES (?, 'shares', 1, 1)", (DAY,))
    screen.eps_data = {s: [["2026Q3", 1.1]] for s in ["2330", "6488", "2201"]}
    for count, unit in ((1, "shares"), (2, "lots")):
        with db_session(screen.database) as db:
            db.execute("UPDATE daily_quote_sessions SET listed_count=?, volume_unit=?", (count, unit))
        with pytest.raises(RuntimeError, match="股數單位"):
            screen.tier2_liquidity_and_solvency_filter(screen.tier1_full_market_universe())
    with db_session(screen.database) as db:
        db.execute("UPDATE daily_quote_sessions SET volume_unit='shares'")
    pool = screen.tier1_full_market_universe()
    assert pool["2330"].close == 100 and pool["2330"].change_pct is None
    assert pool["6488"].trade_value == 40_000_000 and pool["6488"].trade_value_basis == "close_x_shares"
    assert pool["6488"].board == ".TWO" and not pool["2201"].board
    assert [c.code for c in screen.tier2_liquidity_and_solvency_filter(pool)] == ["2330"]
    assert "成交額" in pool["6488"].rejection_reason and "上市櫃" in pool["2201"].rejection_reason
    screen.name_map = {"2330": {"board": ".TWO"}}
    assert not screen.tier1_full_market_universe()["2330"].board


def test_historical_ytd_precedence_missing_eps_negative_or_undated_data(screen):
    screen.eps_data = {"2330": [["2026Q3", 1], ["2026Q4", -1]],
                       "2603": [["2026Q3", 1]], "2454": [["2026Q2", 1], ["2026Q4", 2]],
                       "2382": [["2026Q3", math.nan]], "6488": [1, 3]}
    with db_session(screen.database) as db:
        db.execute("CREATE TABLE eps_quarterly(code,year,season,eps,eps_annualized)")
        db.executemany("INSERT INTO eps_quarterly VALUES (?,?,?,?,?)", [
            ("2603", 2026, 3, -5, 1.1), ("2308", 2026, 3, 3.14, 4.15), ("2308", 2026, 4, -10, -10),
        ])
    pool = {code: candidate(code) for code in [*screen.eps_data, "2308", "3008"]}
    passing = screen.tier2_liquidity_and_solvency_filter(pool)
    assert [(c.code, c.eps_latest, c.eps_basis) for c in passing] == [("2330", 1, "annualized"), ("2308", 3.14, "ytd")]
    assert "不為正" in pool["2603"].rejection_reason and pool["2603"].eps_latest == -5
    assert all(pool[k].eps_latest is None for k in ("2454", "2382", "6488", "3008"))
    assert screen.tier2_liquidity_and_solvency_filter({"2603": pool["2603"]}) == []
    with pytest.raises(RuntimeError, match="2026Q3 EPS"):
        screen.tier2_liquidity_and_solvency_filter({"2454": pool["2454"]})


def test_trend_has_prior_volume_exact_benchmark_and_no_lookahead(screen, tmp_path):
    cache(tmp_path / "tw_cache/2330_TW.json", bars(), sym="2330.TW")
    cache(tmp_path / "tw_cache/TWII_index.json", bars(stock=False))
    screen.rev_data = {"2330": [{"ym": "2026-11", "revenue": 105, "yoy": -4}, {"ym": "2026-12", "revenue": 45, "yoy": 888}]}
    with db_session(screen.database) as db:
        db.execute("CREATE TABLE monthly_revenue(code, year_month, revenue, yoy_pct)")
        db.executemany("INSERT INTO monthly_revenue VALUES ('2330',?,?,?)",
                       [("2026-11", 125, None), ("2025-11", 100, None), ("2026-12", 300, 100)])
        db.execute("CREATE TABLE institutional_daily(code,trade_date,foreign_net,trust_net,dealer_net,total_net)")
        db.executemany("INSERT INTO institutional_daily VALUES ('2330',?,100000,5,0,100005)",
                       [(d,) for d in [*bars()[0][-5:], "2026-12-22"]])
    item, = screen.tier3_alpha_momentum_trigger([candidate()])
    assert item.ma20 == 90.5 and item.ma60 == pytest.approx(90 + 10/60)
    assert item.vol_ratio_5d == 2
    assert item.rs_5d == pytest.approx(100 * (100/90-1) - 3)
    assert item.inst_5d_lots == 500.025 and item.rev_yoy == 25 and item.revenue_month == "2026-11"
    assert item.measured_points == 110 and item.alpha_score == pytest.approx(90.2, abs=.1)
    assert list(item.returns) == bars()[0][-40:]


@pytest.mark.parametrize("bad", ["stale", "short", "hole", "close", "missing", "board", "zero", "wrong_day"])
def test_moving_average_cannot_use_a_proxy_or_contradict_quote(bad, screen, tmp_path):
    values = bars(rows=59 if bad == "short" else 60)
    meta = {}
    if bad == "stale":
        values = bars(rows=61)
        for column in values:
            column.pop()
    elif bad == "hole":
        values[0][23] = values[0][22]
    elif bad == "close":
        values[4][-1] = 99
    elif bad == "missing":
        values[4][-15] = None
    elif bad == "board":
        meta = {"sym": "2330.TWO"}
    elif bad == "zero":
        values[-1][-3] = 0
    cache(tmp_path / "tw_cache/2330_TW.json", values, **meta)
    item = candidate(data_date="2026-12-18" if bad == "wrong_day" else DAY)
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        screen.tier3_alpha_momentum_trigger([item])
    assert item.ma60 is item.ma20 is None and item.rejection_reason


def test_missing_optional_factors_do_not_add_points_or_change_tie_order(screen, tmp_path):
    index = bars(stock=False)
    for column in index:
        column.pop(-2)
    cache(tmp_path / "tw_cache/TWII_index.json", index)
    for code in ("2330", "1101", "2454"):
        cache(tmp_path / f"tw_cache/{code}_TW.json", bars())
    screen.rev_data = {"1101": [{"ym": "2026-10", "revenue": 1, "yoy": 100}]}
    pool = [candidate(code) for code in ("2330", "1101", "2454")]
    finalists = screen.tier3_alpha_momentum_trigger(pool, max_workers=3)
    assert [x.code for x in finalists] == ["1101", "2330", "2454"]
    for x in finalists:
        assert x.rev_yoy is x.inst_5d_lots is x.rs_5d is None
        assert x.alpha_score == 43.6 and x.measured_points == 55


def test_zero_or_no_score_is_a_complete_result_if_observations_exist(screen, tmp_path):
    cache(tmp_path / "tw_cache/2330_TW.json", bars(stock=False))
    assert screen.tier3_alpha_momentum_trigger([candidate(close=103)])  # volume surge
    values = bars()
    values[-1][-1] = 100
    cache(tmp_path / "tw_cache/2330_TW.json", values)
    assert screen.tier3_alpha_momentum_trigger([candidate()]) == []


def test_same_day_conflict_between_official_reports_is_quarantined(screen, monkeypatch):
    monkeypatch.setattr(screen, "_online", lambda: {"2330": candidate(), "6488": candidate("6488")})
    monkeypatch.setattr(screen, "_local_quotes", lambda: {
        "2330": candidate(close=99.5), "6488": candidate("6488", board=".TWO")})
    assert screen.tier1_full_market_universe() == {}
    assert set(screen.disputed) == {"2330", "6488"}


def test_repeat_analysis_cannot_reuse_prior_technical_points(screen, tmp_path):
    path = tmp_path / "tw_cache/2330_TW.json"
    cache(path, bars())
    item, = screen.tier3_alpha_momentum_trigger([candidate()])
    assert item.returns and item.ma60
    cache(path, bars(rows=59))
    with pytest.raises(RuntimeError, match="DATA_UNAVAILABLE"):
        screen.tier3_alpha_momentum_trigger([item])
    assert not item.returns and item.ma60 is None and item.alpha_score == 0
