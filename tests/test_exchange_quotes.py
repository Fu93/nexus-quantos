"""Contracts for paired daily close publication and raw-bar updates."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import json
import sqlite3

import pytest

from core import exchange_quotes as ex, market_data_sync as sync
from core.db_helper import db_session

DAY = "2026-12-22"
BAR = {"o": 2165, "h": 2180, "l": 2135, "c": 2145, "v": 23705444, "board": ".TW"}


def listed():
    return {"stat": "OK", "date": "20261222", "type": "ALLBUT0999", "tables": [
        {"title": "115年12月22日 每日收盤行情(全部(不含權證))",
         "fields": "證券代號 證券名稱 成交股數 成交筆數 成交金額 開盤價 最高價 最低價 收盤價".split(),
         "data": [
             ["2330", "台積電", "23,705,444", "82,779", "51,000,000,000", "2,165", "2,180", "2,135", "2,145"],
             ["00631L", "ETF", "100", "1", "1,000", "10.00", "10", "10", "10"],
             ["9900", "No quote", "50", "2", "50", "--", "--", "--", "--"],
         ]},
        {"title": "115年12月22日 大盤統計資訊",
         "fields": ["成交統計", "成交金額(元)", "成交股數(股)", "成交筆數"],
         "data": [["7.認購(售)權證", "100", "6", "3"], ["總計(1~15)", "1", "23,705,600", "82,785"]]},
        {"title": "115年12月22日 價格指數(臺灣證券交易所)", "fields": ["指數", "收盤指數"],
         "data": [["發行量加權股價指數", "38,667.49"]]},
    ]}


def otc():
    fields = "代號 名稱 收盤 漲跌 開盤 最高 最低 均價 成交股數 成交金額(元) 成交筆數".split()
    return {"stat": "ok", "date": "20261222", "tables": [
        {"title": "上櫃股票行情", "date": "115/12/22", "totalCount": 3, "fields": fields.copy(),
         "totalTradingShares": "10,825,250", "totalTranscations": "18,498",
         "data": [
             ["6488", "環球晶", "550.00", "-19.00", "583", "583", "544", "564.79",
              "10,825,229", "6,113,998,356", "18,496"],
             ["00950B", "ETF", "1", "0", "1", "1", "1", "1", "2,000", "2,000", "10"],
             ["000012", "Warrant", "---", "---", "---", "---", "---", "---", "0", "0", "0"],
         ]},
        {"title": "管理股票", "totalCount": "1", "fields": fields,
         "data": [["4415", "台原", "---", "---", "---", "---", "---", "4.43", "21", "93", "2"]]},
    ]}


def cache(*dates):
    return {"dates": list(dates), "n": len(dates), "updated_at": "old",
            **{k: [10] * len(dates) for k in "ohlcv"}}


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setattr(ex, "market_now", lambda: datetime(2026, 12, 24, 16))
    monkeypatch.setattr(sync, "TW_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    return sync.MarketDataSync(str(tmp_path / "quotes.db"), str(tmp_path / "market.db"))


def test_both_boards_count_all_trades_but_exclude_missing_prices_and_managed_stocks():
    prices, index = ex.parse_twse(listed(), DAY)
    assert set(prices) == {"2330", "00631L"} and prices["2330"] == BAR
    assert index == 38667.49
    prices = ex.parse_tpex(otc(), DAY)
    assert set(prices) == {"6488", "00950B"}
    assert prices["6488"] == {"o": 583, "h": 583, "l": 544, "c": 550, "v": 10825229, "board": ".TWO"}


@pytest.mark.parametrize("path,bad", [
    (["date"], "20261221"), (["type"], "ALL"), (["stat"], "fail"),
    (["tables", 0, "title"], "115年12月21日 每日收盤行情(不含權證)"),
    (["tables", 0, "data", 0, 6], "1,310.00"), (["tables", 0, "data", 0, 8], "NaN"),
    (["tables", 0, "data", 0, 6], "--"), (["tables", 0, "data", 0, 5], "2,16.5"),
    (["tables", 0, "data", 0, 3], "24,000,000"), (["tables", 0, "data", 0, 2], "-1"),
    (["tables", 0, "data", 0, 2], "23705.444"), (["tables", 0, "data", 1, 0], "2330"),
    (["tables", 0, "data", 0, 0], "2330.TW"), (["tables", 0, "data", 0], ["2330"]),
    (["tables", 0, "fields", 2], "成交張數"), (["tables", 1, "data", 1, 2], "23,705,599"),
    (["tables", 1, "data", 1, 3], "82,786"), (["tables", 1, "fields", 2], "成交張數"),
    (["tables", 2, "data", 0, 1], "--"), (["tables", 2, "title"], "指數"),
    (["tables", 2, "fields", 1], "開盤指數"), (["tables", 2, "data", 0, 1], "0"),
])
def test_bad_twse_report(path, bad):
    payload = listed()
    obj = payload
    for key in path[:-1]:
        obj = obj[key]
    obj[path[-1]] = bad
    with pytest.raises(ValueError):
        ex.parse_twse(payload, DAY)


@pytest.mark.parametrize("table,key,bad", [
    (0, "date", "115/12/21"), (0, "totalCount", 4), (0, "totalTradingShares", "10,825,229"),
    (0, "totalTranscations", "18,496"), (0, "fields", []), (0, "data", []),
    (1, "totalCount", "0"), (1, "data", None), (1, "title", "other"),
])
def test_bad_tpex_report(table, key, bad):
    payload = otc()
    payload["tables"][table][key] = bad
    with pytest.raises(ValueError):
        ex.parse_tpex(payload, DAY)


def test_settlement_cutoff_weekend_roc_and_invalid_sessions(monkeypatch):
    monkeypatch.setattr(ex, "market_now", lambda: datetime(2026, 12, 22, 13, 59))
    assert ex.quote_day() == "2026-12-21"
    with pytest.raises(ValueError, match="SESSION_NOT_CLOSED"):
        ex.quote_day(DAY)
    monkeypatch.setattr(ex, "market_now", lambda: datetime(2026, 12, 22, 14))
    assert ex.quote_day() == ex.quote_day("1151222") == ex.quote_day("20261222") == DAY
    for bad in ["2026/12/22", "", "2026-12-20", "2026-13-55", "2001-02-19", "2026-12-23"]:
        with pytest.raises(ValueError):
            ex.quote_day(bad)
    monkeypatch.setattr(ex, "market_now", lambda: datetime(2026, 12, 26, 9))
    assert ex.quote_day() == "2026-12-24"


def test_publish_pair_idempotent_on_same_day_without_relabelling_later_cache(service, tmp_path, monkeypatch):
    requests = []

    def get(url, **kwargs):
        requests.append((url, kwargs.get("tpex", False)))
        return otc() if kwargs.get("tpex") else listed()

    path = tmp_path / "2330_TW.json"
    path.write_text(json.dumps(cache("2026-12-21", "2026-12-23")))
    monkeypatch.setattr(sync, "_http_json", get)
    expected = []
    monkeypatch.setattr(service, "sync_index_history",
                        lambda d, **kw: expected.append((d, kw["expected_close"])))
    for _ in range(2):
        result = service.sync_daily_quotes(DAY)
        assert result["total_updated"] == 4 and result["updated_cache_files"] == 1
        assert result["index_updated"] and not result["index_issue"] and not result["cache_issues"]
    assert all("date=2026/12/22" in url if tp else "date=20261222" in url for url, tp in requests)
    assert expected == [(DAY, 38667.49)] * 2
    doc = json.loads(path.read_text())
    assert doc["dates"] == ["2026-12-21", DAY, "2026-12-23"] and doc["n"] == 3
    assert doc["v"] == [10, 23705444, 10] and doc["updated_at"] == "old"
    with db_session(service.db_path) as db:
        assert db.execute("SELECT count(*) FROM daily_quotes").fetchone() == (4,)
        assert db.execute("SELECT volume FROM daily_quotes WHERE code='6488'").fetchone() == (10825229,)
        assert db.execute("SELECT date,listed_count,otc_count,volume_unit FROM daily_quote_sessions").fetchall() == [
            (DAY, 2, 2, "shares")
        ]


def test_offline_bad_second_source_and_rollback_do_not_publish(service, monkeypatch, tmp_path):
    path = tmp_path / "2330_TW.json"
    original = json.dumps(cache("2026-12-21"))
    path.write_text(original)
    monkeypatch.setattr(sync.urllib.request, "urlopen", lambda *_a, **_kw: pytest.fail("offline"))
    with pytest.raises(ValueError):
        service.sync_daily_quotes(DAY)
    monkeypatch.setattr(sync, "_http_json", lambda url, **kw: None if kw.get("tpex") else listed())
    with pytest.raises(ValueError, match="market report"):
        service.sync_daily_quotes(DAY)
    with db_session(service.db_path) as db:
        db.execute("""CREATE TRIGGER reject_otc BEFORE INSERT ON daily_quotes WHEN NEW.code='6488'
                      BEGIN SELECT RAISE(ABORT, 'bad row'); END""")
    monkeypatch.setattr(sync, "_http_json", lambda url, **kw: otc() if kw.get("tpex") else listed())
    with pytest.raises(sqlite3.IntegrityError):
        service.sync_daily_quotes(DAY)
    assert path.read_text() == original
    with db_session(service.db_path) as db:
        assert db.execute("SELECT count(*) FROM daily_quotes").fetchone() == (0,)


def test_no_duplicate_ownership_or_silent_mixing_with_a_previous_revision(service):
    quotes, _ = ex.parse_twse(listed(), DAY)
    other = ex.parse_tpex(otc(), DAY)
    for bad in [{}, quotes, {"6488": BAR}, {"2444": dict(BAR, board=".TWO", v=False)}]:
        with pytest.raises(ValueError):
            ex.publish(service.db_path, DAY, quotes, bad)
    ex.publish(service.db_path, DAY, quotes, other)
    with pytest.raises(ValueError, match="Conflicting existing"):
        ex.publish(service.db_path, DAY, {"2330": BAR}, other)


def test_partial_result_discloses_each_cache_issue_and_index_failure(service, monkeypatch, tmp_path):
    monkeypatch.setattr(sync, "_http_json", lambda url, **kw: otc() if kw.get("tpex") else listed())
    for fname, payload in {"2330_TWO": {}, "6488_TWO": cache("2026-12-21"),
                           "00950B_TWO": {"sym": "2330.TW"}, "00631L_TW": None}.items():
        (tmp_path / f"{fname}.json").write_text(json.dumps(payload))
    result = service.sync_daily_quotes(DAY)
    assert result["index_updated"] is False and "offline" in result["index_issue"]
    assert result["updated_cache_files"] == 1 and result["cache_issues"] == {
        "2330_TWO.json": "BOARD_MISMATCH", "00950B_TWO.json": "SYMBOL_MISMATCH",
        "00631L_TW.json": "INVALID_CACHE",
    }
    assert json.loads((tmp_path / "6488_TWO.json").read_text())["v"] == [10, 10825229]
    monkeypatch.setattr(sync, "_atomic_write_json", lambda *a, **kw: False)
    assert service.sync_daily_quotes(DAY)["cache_issues"]["6488_TWO.json"] == "CACHE_WRITE_FAILED"


@pytest.mark.parametrize("change,reason", [
    ({"o": []}, "MISALIGNED"), ({"v": [None]}, "INVALID_HISTORICAL"),
    ({"o": [True]}, "INVALID_HISTORICAL"), ({"l": [11]}, "INVALID_HISTORICAL"),
    ({"dates": ["2026-12-18"]}, "NON_ADJACENT"), ({"dates": ["2026-12-24"]}, "NON_ADJACENT"),
    ({"dates": ["02.04"]}, "INVALID_DATE"), ({"dates": ["20261221"]}, "UNORDERED"),
    ({"adj_factors": [1.0]}, "UNSUPPORTED_SERIES"), ({"volume_unit": "lots"}, "UNSUPPORTED_BASIS"),
    ({"adjusted": True}, "UNSUPPORTED_BASIS"), ({"volume_basis": "archived_provider"}, "UNSUPPORTED_BASIS"),
    ({"price_basis": "post_split_units"}, "UNSUPPORTED_BASIS"),
])
def test_merge_rejects_unknown_or_broken_history_without_editing_input(change, reason):
    original = {**cache("2026-12-21"), **change}
    copy = deepcopy(original)
    with pytest.raises(ValueError, match=reason):
        ex.merge_cache(original, DAY, BAR)
    assert original == copy


def test_only_a_matching_observation_repairs_a_missing_bar():
    old = cache(DAY)
    old["c"][0] = None
    assert ex.merge_cache(old, DAY, BAR)["c"] == [2145]
    for bad in [dict(BAR, h=100), dict(BAR, c=float("nan")), dict(BAR, v=2.5)]:
        with pytest.raises(ValueError, match="INVALID_QUOTE"):
            ex.merge_cache(old, DAY, bad)
    with pytest.raises(ValueError, match="INVALID_DATE"):
        ex.merge_cache(old, "2026-12-25", BAR)


def test_report_with_no_complete_prices_or_oversized_amount():
    payload = listed()
    for row in payload["tables"][0]["data"]:
        row[5:9] = ["--"] * 4
    with pytest.raises(ValueError, match="No valid bars"):
        ex.parse_twse(payload, DAY)
    payload["tables"][0]["data"][0][2] = "1000000000000000000"
    with pytest.raises(ValueError, match="out of range"):
        ex.parse_twse(payload, DAY)


@pytest.mark.parametrize("issue,message", [
    ({"index_issue": "no index"}, "INDEX_UPDATE_FAILED"),
    ({"cache_issues": {"2330_TW.json": "INVALID_HISTORICAL_BAR"}}, "QUOTE_CACHE_INCOMPLETE"),
])
def test_partial_success_never_suppresses_the_next_refresh(service, monkeypatch, issue, message):
    from core import daily_data_chain as chain
    detail = dict(twse_count=2, tpex_count=2, total_updated=4, trade_date=DAY, **issue)
    monkeypatch.setattr(service, "sync_daily_quotes", lambda *args: detail)
    for name in ["sync_institutional_chips", "sync_monthly_revenue", "sync_official_eps", "sync_dividends"]:
        monkeypatch.setattr(service, name, lambda **kw: {"total_updated": 1})
    monkeypatch.setattr(service, "_dividend_priority_codes", lambda n: [])
    monkeypatch.setattr(service, "_tracked_codes", lambda: {"2330": ".TW"})
    result = chain._sync_daily_quotes(service, DAY, DAY)
    assert result["error"] == message and result["status"] == "error"
    assert service.auto_sync_if_needed()["daily_quotes"] == -1
    with db_session(service.db_path) as db:
        assert not db.execute("SELECT * FROM sync_log WHERE task='daily_quotes'").fetchall()
    detail.update(index_issue=None, cache_issues={})
    assert service.auto_sync_if_needed()["daily_quotes"] == 4
    assert service.auto_sync_if_needed()["daily_quotes"] == 0


@pytest.mark.parametrize("bad,reason", [
    ({"symbol": "2454.TW"}, "SYMBOL_MISMATCH"), ({"board": ".TWO"}, "BOARD_MISMATCH"),
])
def test_renewing_one_bar_cannot_certify_a_different_instrument(service, tmp_path, bad, reason):
    original = {**cache("2026-12-21"), **bad}
    path = tmp_path / "2330_TW.json"
    path.write_text(json.dumps(original))
    issues = {}
    assert service._apply_quotes_to_tw_cache({"2330": BAR}, DAY, issues=issues) == 0
    assert issues == {path.name: reason}
    assert json.loads(path.read_text()) == original


@pytest.mark.parametrize("problem", ["0", "1,2", "4e8", "-100", "", True])
def test_requested_turnover_cannot_be_inferred_from_the_close(problem):
    tw = listed()
    tw["tables"][0]["data"][0][4] = problem
    ot = otc()
    ot["tables"][0]["data"][0][9] = problem
    for parse, payload in [(ex.parse_twse, tw), (ex.parse_tpex, ot)]:
        with pytest.raises(ValueError):
            parse(payload, DAY, details=True)


@pytest.mark.parametrize("tamper", ["stamp", "volume", "close", "invalid", "older_format", "board"])
def test_same_receipt_turnover_changes_the_liquidity_test_only_with_verified_inputs(
        service, tmp_path, monkeypatch, tamper):
    from core import funnel_screener as fs

    monkeypatch.setattr(fs, "last_closed_session", lambda: DAY)
    screener = fs.InstitutionalFunnelScreener(str(tmp_path))
    screener.database = Path(service.db_path)
    screener.eps_data = {"6488": [["2026Q3", 1.2]], "2330": [["2026Q3", 2.3]]}
    prices, _ = ex.parse_twse(listed(), DAY, details=True)
    stock = ex.parse_tpex(otc(), DAY, details=True)
    stock["6488"].update(v=55_000, amount=30_100_000)
    assert prices["2330"]["amount"] == 51_000_000_000 and stock["6488"]["name"] == "環球晶"
    ex.publish(service.db_path, DAY, prices, stock)
    universe = screener._local_quotes()
    item = universe["6488"]
    assert item.trade_value_basis == "exchange" and item.trade_value == 30_100_000
    assert item.board == ".TWO" and item.name == "環球晶"
    assert {c.code for c in screener.tier2_liquidity_and_solvency_filter(universe)} == {"2330", "6488"}

    if tamper == "older_format":
        ex.publish(service.db_path, DAY, prices, ex.parse_tpex(otc(), DAY))
    elif tamper == "board":
        screener.name_map = {"6488": {"board": ".TW"}}
    else:
        change = {"stamp": "observed_at='other'", "volume": "volume=1234", "close": "close=380",
                  "invalid": "amount=-1"}[tamper]
        with db_session(service.db_path) as db:
            db.execute(f"UPDATE daily_quote_details SET {change} WHERE code='6488'")
    universe = screener._local_quotes()
    if tamper == "board":
        assert not universe["6488"].board
    else:
        assert universe["6488"].trade_value_basis != "exchange"
    assert [c.code for c in screener.tier2_liquidity_and_solvency_filter(universe)] == ["2330"]


def _breadth_exchanges():
    doc = listed()
    doc["tables"].append({
        "title": "漲跌證券數合計", "fields": ["類型", "整體市場", "股票"],
        "data": [["上漲(漲停)", "1,941(34)", "1(1)"], ["下跌(跌停)", "9,879(235)", "0(0)"],
                 ["持平", "344", "0"], ["未成交", "28,145", "1"], ["無比價", "2,571", "0"]],
    })
    other = otc()
    first = other["tables"][0]
    # Correct the ETF's trade count and include stock, warrant and preferred share examples.
    first["data"][1][10] = "1"
    for symbol, change in (("7547", "+6.70"), ("7402", "-3.70"), ("740201", "+0.1"), ("8349A", "+2.00"),
                           ("1234", "0.00"), ("1235", "除息"), ("1236", "除權息")):
        row = first["data"][0].copy()
        row[0], row[3], row[8], row[10] = symbol, change, "100", "1"
        first["data"].append(row)
    first.update(totalCount=len(first["data"]), totalTradingShares="10,825,850", totalTranscations="18,504")
    return doc, other


def test_exchange_breadth_preserves_7xxx_stocks_and_excludes_uncomparable_changes(monkeypatch):
    from core import market_breadth_engine as mb
    docs = _breadth_exchanges()
    requests = []

    def report(url, tpex=False, **kwargs):
        requests.append(url)
        return docs[int(tpex)]

    monkeypatch.setattr(sync, "_http_json", report)
    assert mb.fetch_twse_breadth("115/12/22") == dict(
        date=DAY, advance=1, decline=0, flat=0, limit_up=1, limit_down=0, error=None, excluded=1,
    )
    assert mb.fetch_tpex_breadth(DAY) == dict(
        date=DAY, advance=1, decline=2, flat=1, error=None, excluded=2,
    )
    assert "MI_INDEX" in requests[0] and "date=20261222" in requests[0]
    assert "dailyQuotes" in requests[1] and "date=2026/12/22" in requests[1]


@pytest.mark.parametrize("mutation", [
    lambda t: t["fields"].reverse(),
    lambda t: t["data"].append(t["data"][0]),
    lambda t: t["data"].pop(),
    lambda t: t["data"][0].__setitem__(2, "1(2)"),
    lambda t: t["data"][0].__setitem__(2, "1(0) remainder"),
    lambda t: t["data"][0].__setitem__(2, "2,500(4)"),
    lambda t: t["data"][0].__setitem__(2, "9,1(0)"),
    lambda t: t["data"][3].__setitem__(2, None),
])
def test_damaged_twse_stock_column_is_never_partial(mutation):
    doc, _ = _breadth_exchanges()
    mutation(doc["tables"][-1])
    with pytest.raises(ValueError):
        ex.twse_breadth(doc, DAY)


@pytest.mark.parametrize("value", ["nan", "-inf", "1,1.1 ", "—", "", None, "+10%", "1e2", "+12.00%", True])
def test_bad_change_is_neither_flat_nor_an_excuse_to_drop_a_stock(value):
    _, report = _breadth_exchanges()
    report["tables"][0]["data"][0][3] = value
    with pytest.raises(ValueError, match="TPEX_BREADTH_CHANGE"):
        ex.tpex_breadth(report, DAY)


def test_same_day_breadth_requires_reconcilable_full_quotes():
    doc, report = _breadth_exchanges()
    doc["tables"][1]["data"][-1][2] = "20"
    report["tables"][0]["totalTradingShares"] = "999"
    for parser, source in ((ex.twse_breadth, doc), (ex.tpex_breadth, report)):
        with pytest.raises(ValueError, match="reconcile"):
            parser(source, DAY)
