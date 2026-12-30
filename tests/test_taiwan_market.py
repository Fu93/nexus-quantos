"""Market-wide observations never become order inputs or fresh quotes by fallback."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from test_exchange_quotes import DAY, listed, otc
from test_sampled_market_quotes import NOW, item

from api.routers import market
from core import exchange_quotes
from core import taiwan_board as board
from core import taiwan_tape as feed


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("QUANTOS_MARKET_DIR", str(tmp_path))
    for key in ("QUANTOS_FROZEN_DEMO", "QUANTOS_OFFLINE", "QUANTOS_FUGLE_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(board, "FROZEN_DEMO", False)
    for mod in (board, feed, exchange_quotes):
        monkeypatch.setattr(mod, "market_now", lambda: NOW)
    monkeypatch.setattr(board, "board", board.Board())
    monkeypatch.setattr(feed, "tape", feed.Tape())
    monkeypatch.setattr(board.requests, "get", lambda *a, **k: pytest.fail("unexpected network"))


def test_batch_transport_obeys_offline_flag_and_redirect_policy(monkeypatch):
    calls = []

    def get(url, **options):
        calls.append((url, options))
        return SimpleNamespace(status_code=200, content=b'{"rtcode":"0000"}')

    client = SimpleNamespace(get=get)
    assert board.download(feed.MIS, client=client, timeout=18) == {"rtcode": "0000"}
    assert calls == [(feed.MIS, dict(headers={}, timeout=(7, 18), allow_redirects=False))]
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    with pytest.raises(ValueError, match="OFFLINE"):
        board.download(feed.MIS, client=client)
    assert len(calls) == 1


def pair():
    tw = listed()
    tab = tw["tables"][0]
    tab["fields"] += ["漲跌(+/-)", "漲跌價差"]
    for row in tab["data"]:
        row += ["<p style= color:green>-</p>", "20.00"]
    return tw, otc()


def esb():
    return {
        "SecuritiesCompanyCode": "1260",
        "CompanyName": "富味鄉",
        "Date": "1151224",
        "Time": "100100",
        "LatestPrice": "29.50",
        "Highest": "30.70",
        "Lowest": "29.50",
        "PreviousAveragePrice": "29.58",
        "TransactionVolume": "17003",
    }


def test_exchange_day_includes_untraded_rows_and_refuses_cross_board_collisions():
    tw, other = pair()
    data = board.parse_pair(tw, other, DAY)
    rows = data["items"]
    assert rows["2330"]["delta"] == -20 and rows["6488"]["delta"] == -19
    assert rows["9900"]["price"] is rows["9900"]["delta"] is None
    assert rows["6488"]["volume"] == 10825229 and data["taiex"] == 38667.49
    tw["tables"][0]["data"][0][9] = "<p>X</p>"
    assert board.parse_pair(tw, other, DAY)["items"]["2330"]["delta"] is None
    other["tables"][0]["data"][0][0] = "2330"
    with pytest.raises(ValueError, match="AMBIGUOUS"):
        board.parse_pair(tw, other, DAY)


def test_one_sided_report_never_published(monkeypatch):
    tw, other = pair()
    other["date"] = "20261221"
    monkeypatch.setattr(board, "download", lambda url, **_: tw if url.startswith(board.TWSE) else other)
    with pytest.raises(ValueError):
        board.session(DAY, fetch=True)
    assert not list(board.root().glob("*.gz"))


def test_offline_older_cache_has_real_dates_and_frozen_is_sealed(monkeypatch):
    board.save(board.root() / (DAY + ".json.gz"), pair())
    board.save(board.root() / "esb.json.gz", [esb()])
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    data = json.loads(market.taiwan_market().body)
    assert data["date"] == DAY and data["offline"] and "OLD_CLOSE" in data["errors"]
    assert data["esb"] == "2026-12-24T10:01:00"
    hist = market.taiwan_history("6488")["bars"]
    assert hist[-1]["price"] == 550 and all(b["price"] is None for b in hist[:-1])
    assert json.loads(market.taiwan_quotes("6488").body)["quotes"] == {}
    for bad in ("6488,6488", "6488%7Ctse_2330.tw", "0000", "2330," * 20):
        with pytest.raises(HTTPException):
            market.taiwan_quotes(bad)
    monkeypatch.setenv("QUANTOS_FROZEN_DEMO", "1")
    assert json.loads(market.taiwan_market().body)["items"] == []
    with pytest.raises(ValueError):
        board.download(board.ESB)


@pytest.mark.parametrize(
    "changes",
    [
        {"LatestPrice": "NaN"},
        {"Highest": "28"},
        {"Date": "1151228"},
        {"TransactionVolume": "0"},
        {"SecuritiesCompanyCode": "0000.tw"},
    ],
)
def test_bad_emerging_prices_and_identities(changes):
    with pytest.raises(ValueError):
        board.emerging([{**esb(), **changes}], NOW)


def test_emerging_zero_is_not_a_price():
    row = esb()
    assert board.emerging([row], NOW)["items"]["1260"]["delta"] == -0.08
    row.update(LatestPrice="0", Highest="0", Lowest="0", TransactionVolume="0")
    assert board.emerging([row], NOW)["items"]["1260"]["price"] is None


@pytest.mark.parametrize(
    "events",
    [
        [item(), item()],
        [item(ex="otc")],
        [item(z="-")],
        [item(NOW - timedelta(seconds=31))],
        [item(NOW + timedelta(seconds=1))],
    ],
)
def test_no_ambiguous_future_stale_or_indicative_quotes(events):
    assert not feed.parse_mis({"rtcode": "0000", "msgArray": events}, {"2330": {"board": "TSE"}}, NOW)


def test_tabs_share_one_batch_rotate_priority_and_expire(monkeypatch):
    tape = feed.Tape()
    calls = []

    def mis(url, **kwargs):
        calls.append(url)
        return {"rtcode": "0000", "msgArray": [item()]}

    monkeypatch.setattr(feed, "download", mis)
    items = {str(c): {"board": "OTC"} for c in range(6000, 6261)}
    items.update({"2330": {"board": "TSE"}, "1260": {"board": "ESB"}})
    with ThreadPoolExecutor(8) as pool:
        pages = list(pool.map(lambda _: tape.read(items, ["2330"], DAY), range(8)))
    assert len(calls) == 1 and "1260" not in calls[0]
    assert all(p["quotes"]["2330"]["price"] == 2120 for p in pages)
    for _ in range(2):
        tape.next = 0
        tape.read(items, ["2330"], DAY)
    assert tape.checked == set(items) - {"1260"}
    assert all(u.startswith(feed.MIS + "tse_2330.tw") and u.count(".tw%7C") < 120 for u in calls)
    monkeypatch.setattr(feed, "market_now", lambda: NOW + timedelta(seconds=31))
    assert not tape.read(items, [], DAY)["quotes"]
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    assert not tape.read(items, [], DAY)["active"] and len(calls) == 3


def snapshot():
    return {
        "market": "TSE",
        "time": NOW.strftime("%H%M%S"),
        "date": NOW.date().isoformat(),
        "data": [
            {
                "symbol": "2330",
                "closePrice": 2120,
                "lastPrice": 2090,
                "openPrice": 2100,
                "highPrice": 2140,
                "lowPrice": 2095,
                "change": 55,
                "tradeVolume": 13512,
                "lastUpdated": int(NOW.timestamp() * 1_000_000),
            }
        ],
    }


def test_bulk_excludes_trial_ticks_wrong_market_and_stale_clock():
    items = {"2330": {"board": "TSE"}}
    doc = snapshot()
    assert feed.parse_snapshot(doc, "TSE", items, NOW)["2330"]["price"] == 2120
    with pytest.raises(ValueError):
        feed.parse_snapshot(doc, "OTC", items, NOW)
    with pytest.raises(ValueError):
        feed.parse_snapshot(doc, "TSE", items, NOW + timedelta(seconds=31))
    for value in (None, True, -1, float("nan"), 8000):
        doc["data"][0]["closePrice"] = value
        assert not feed.parse_snapshot(doc, "TSE", items, NOW)


def test_bulk_failure_is_visible_and_no_key_or_broker_material_returned(monkeypatch):
    monkeypatch.setenv("QUANTOS_FUGLE_API_KEY", "fixture")

    def get(url, **kwargs):
        assert kwargs["key"] == "fixture" and url.startswith(feed.FUGLE)
        if "/TSE?" in url:
            return snapshot()
        raise ValueError("fixture")

    monkeypatch.setattr(feed, "download", get)
    result = feed.Tape().read({"2330": {"board": "TSE"}}, [], DAY)
    assert "fixture" not in json.dumps(result) and result["quotes"]["2330"]["price"] == 2120
    assert set(result["errors"]) == {"FUGLE_OTC", "FUGLE_TIB", "FUGLE_ESB"}


def filings():
    return board.project_reports(
        [
            [{"Date": "1151222", "Code": "2330", "PEratio": "20.5", "DividendYield": "2", "PBratio": "7.5"}],
            [{"出表日期": "1151223", "公司代號": "2330", "產業別": "24", "地址": "omit"}],
            [
                {
                    "Date": "1151222",
                    "SecuritiesCompanyCode": "6488",
                    "PriceEarningRatio": "N/A",
                    "PriceBookRatio": "1.90",
                    "YieldRatio": "0.00",
                }
            ],
            [
                {"Date": "1151223", "SecuritiesCompanyCode": "6488", "SecuritiesIndustryCode": "24"},
                {"Date": "1151223", "SecuritiesCompanyCode": "3718", "SecuritiesIndustryCode": "05"},
            ],
        ]
    )


def test_display_classifications_keep_separate_dates_and_do_not_impute_missing_multiples():
    docs = filings()
    assert "omit" not in json.dumps(docs)
    ratios = board.valuations(DAY, docs)
    assert ratios["3718"]["sector"] == "電機機械" and "pe" not in ratios["3718"]
    assert ratios["6488"]["pe"] is None and ratios["6488"]["yield"] == 0
    assert ratios["2330"]["sector"] == "半導體業" and ratios["2330"]["classified"] == "2026-12-23"
    original = board.parse_pair(*pair(), DAY)
    assert board.enrich(original, ratios)["items"]["2330"]["valuation"]["pe"] == 20.5
    assert "valuation" not in original["items"]["2330"]
    ratios["2330"]["venue"] = "OTC"
    ratios["6488"]["date"] = "2026-12-23"
    assert not any("valuation" in r for r in board.enrich(original, ratios)["items"].values())


@pytest.mark.parametrize(
    "index,field,value",
    [(0, "Date", "1151221"), (1, "出表日期", "1151225"), (2, "PriceBookRatio", "NaN"), (3, "Date", "bad")],
)
def test_reject_wrong_dates_or_malformed_valuation(index, field, value):
    docs = filings()
    docs[index][0][field] = value
    with pytest.raises(ValueError):
        board.valuations(DAY, docs)


def test_persisted_valuations_are_not_strategy_inputs(monkeypatch):
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.setattr(board, "quote_day", lambda: DAY)
    board.save(board.root() / (DAY + ".json.gz"), pair())
    board.save(board.root() / (DAY + "-ratios.json.gz"), filings())
    rows = json.loads(market.taiwan_market().body)["items"]
    assert next(r for r in rows if r["code"] == "6488")["valuation"]["pb"] == 1.9
    assert "valuation" not in market.taiwan_history("6488")["bars"][-1]


def test_delayed_trade_is_separate_from_fresh_quotes_and_carries_no_book(monkeypatch):
    items = {"2330": {"board": "TSE"}}
    doc = {"rtcode": "0000", "msgArray": [item(NOW - timedelta(seconds=50))]}
    monkeypatch.setattr(feed, "download", lambda *args, **kwargs: doc)
    tape = feed.Tape()
    result = tape.read(items, [], DAY)
    assert result["quotes"] == {}
    prior = result["earlier"]["2330"]
    assert prior["time"] == "11:09:15" and prior["price"] == 2120
    assert not {"bid", "ask"}.intersection(prior)
    monkeypatch.setattr(feed, "market_now", lambda: NOW + timedelta(seconds=251))
    assert tape.read(items, [], DAY)["earlier"] == {}
    for tick in (
        item(NOW + timedelta(seconds=1)),
        item(NOW - timedelta(days=1)),
        item(z="-"),
        item(NOW - timedelta(seconds=301)),
    ):
        assert not feed.parse_mis({"rtcode": "0000", "msgArray": [tick]}, items, NOW, include_recent=True)


def test_failed_batch_retries_same_queue_in_smaller_page(monkeypatch):
    items = {str(c): {"board": "TSE"} for c in range(2300, 2520)}
    tape = feed.Tape()
    requests = []

    def fetch(url, timeout):
        assert timeout == 12
        requests.append(url.removeprefix(feed.MIS).split("%7C"))
        if len(requests) == 1:
            raise TimeoutError()
        return {"rtcode": "0000", "msgArray": [item()]}

    monkeypatch.setattr(feed, "download", fetch)
    assert tape.read(items, ["2330"], DAY)["errors"] == ["MIS_UNAVAILABLE"]
    assert not tape.checked
    tape.next = 0
    second = tape.read(items, ["2330"], DAY)
    assert second["quotes"]["2330"]["price"] == 2120
    assert len(requests[0]) == 120 and requests[1] == requests[0][:60]
    assert second["checked"] == 60 and not second["errors"]


def test_quote_reader_does_not_wait_or_resurrect_after_offline(monkeypatch):
    from threading import Event

    started, release, finished = Event(), Event(), Event()
    calls = []
    t = feed.Tape()
    sample = t._sample

    def observe(*args):
        try:
            sample(*args)
        finally:
            finished.set()

    def wait(url, **kwargs):
        calls.append(url)
        started.set()
        assert release.wait(5)
        return {"rtcode": "0000", "msgArray": [item()]}

    monkeypatch.setattr(t, "_sample", observe)
    monkeypatch.setattr(feed, "download", wait)
    rows = {"2330": {"board": "TSE"}}
    try:
        first = t.read(rows, ["2330"], DAY, background=True)
        assert first["sampling"] and started.wait(2)
        t.next = 0
        for _ in range(12):
            assert t.read(rows, [], DAY, background=True)["sampling"]
        assert len(calls) == 1
        monkeypatch.setenv("QUANTOS_OFFLINE", "1")
        assert not t.read(rows, [], DAY, background=True)["active"]
    finally:
        release.set()
    assert finished.wait(2)
    assert not t.quotes and not t.checked and t.last_success is None


def test_exponential_backoff_recovers_and_preserves_only_valid_trades(monkeypatch):
    t = feed.Tape()
    rows = {"2330": {"board": "TSE"}}
    ok = {"rtcode": "0000", "msgArray": [item()]}
    monkeypatch.setattr(feed, "download", lambda *a, **k: ok)
    assert t.read(rows, [], DAY)["quotes"]
    monkeypatch.setattr(feed, "market_now", lambda: NOW + timedelta(seconds=31))

    def fail(*a, **k):
        raise TimeoutError()

    monkeypatch.setattr(feed, "download", fail)
    for n, delay in enumerate([5, 10, 20, 30, 30], 1):
        t.next = 0
        s = t.read(rows, [], DAY)
        assert s["failures"] == n and s["retryIn"] == delay
        assert not s["quotes"] and "bid" not in s["earlier"]["2330"]
    t.next = 0
    monkeypatch.setattr(feed, "download", lambda *a, **k: ok)
    assert not t.read(rows, [], DAY)["failures"]


def test_bulk_outage_falls_back_to_mis_without_forwarding_key(monkeypatch):
    monkeypatch.setenv("QUANTOS_FUGLE_API_KEY", "test-secret")

    def request(url, **kwargs):
        if url.startswith(feed.FUGLE):
            assert kwargs["key"] == "test-secret"
            raise TimeoutError()
        assert url == feed.MIS + "tse_2330.tw" and "key" not in kwargs
        return {"rtcode": "0000", "msgArray": [item()]}

    monkeypatch.setattr(feed, "download", request)
    result = feed.Tape().read({"2330": {"board": "TSE"}, "1260": {"board": "ESB"}}, [], DAY)
    assert result["fallback"] and result["quotes"]["2330"]["source"] == "MIS"
    assert "FUGLE_TSE" in result["errors"] and "test-secret" not in json.dumps(result)


def esb_daily():
    from core.taiwan_history import FIELDS

    return {
        "stat": "ok",
        "date": DAY.replace("-", ""),
        "tables": [
            {
                "date": "115/12/22",
                "fields": FIELDS,
                "subtitle": "日行情表(電腦議價點選成交)",
                "data": [
                    [
                        "1260",
                        "富味鄉",
                        "-",
                        "-",
                        "29.77",
                        "29.58",
                        "-",
                        "-",
                        "30.70",
                        "29.50",
                        "29.50",
                        "17,003",
                        "506,142",
                        "9",
                    ]
                ],
                "totalCount": 1,
                "summary": [["合計"] + [""] * 10 + ["17003", "506142", "9"]],
            }
        ],
    }


def test_dated_index_and_esb_report_require_real_observations(monkeypatch):
    from core import taiwan_history as h

    board.save(board.root() / (DAY + ".json.gz"), pair())
    board.save(board.root() / (DAY + "-des010.json.gz"), esb_daily())
    board.save(board.root() / "esb.json.gz", [esb()])
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    assert h.build_index(DAY) == {"regular": 1, "ESB": 1}
    result = market.taiwan_history("1260", 250)
    assert len(result["bars"]) == 250 and result["verified"] == 1
    assert result["bars"][0]["gap"] == "MISSING_REPORT"
    bar = result["bars"][-1]
    assert bar["price"] == 29.50 and bar["average"] == 29.77 and bar.get("open") is None
    assert market.taiwan_history("6488", 120)["bars"][-1]["price"] == 550
    assert h.history("1260", "OTC", DAY, 1)["bars"][-1]["price"] is None
    with pytest.raises(HTTPException):
        market.taiwan_history("1260", 251)
    for field, bad in (("date", "115/12/23"), ("totalCount", 3), ("summary", [["合計"] + ["0"] * 13])):
        doc = esb_daily()
        doc["tables"][0][field] = bad
        with pytest.raises(ValueError):
            h.parse_daily(doc, DAY)
    monkeypatch.setenv("QUANTOS_FROZEN_DEMO", "1")
    with pytest.raises(ValueError):
        h.history("6488", "OTC", DAY, 21)


def test_statements_validate_identity_venue_and_period(monkeypatch):
    from core import taiwan_statements as f

    monkeypatch.setattr(f, "market_now", lambda: NOW)
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    board.save(board.root() / (DAY + ".json.gz"), pair())
    text = """<h2>上市公司第三季資料</h2>單位：新台幣仟元
    <tr class='tblHead'><th>公司<br>代號</th><th>公司名稱</th><th>資產總計</th><th>負債總計</th><th>權益總計</th></tr>
    <tr class='even'><td>2330</td><td>台積電</td><td>1,234</td><td>234</td><td>1,000</td></tr>"""
    rows, bad = f.parse_report(text, "TSE", "2026Q3", "balance")
    assert not bad and rows["2330"]["fields"]["資產總計"] == 1234
    for invalid in ("1,233", "1,234,0", "--", "NaN"):
        with pytest.raises(ValueError):
            f.parse_report(text.replace("1,234", invalid), "TSE", "2026Q3", "balance")
    for invalid in (text.replace("上市", "上櫃"), text.replace("第三季", "第二季"), text + text):
        with pytest.raises(ValueError):
            f.parse_report(invalid, "TSE", "2026Q3", "balance")
    report = {"rows": rows, "form": "balance", "period": "2026Q3", "venue": "TSE"}
    for p in ("2026Q2", "2026Q3"):
        board.save(board.root() / f"TSE-{p}-balance.json.gz", report)
    data = market.taiwan_statements("2330")
    assert [r["period"] for r in data["reports"]] == ["2026Q3"]
    assert set(data["reports"][0]["forms"]) == {"balance"}
    assert market.taiwan_statements("00631L")["status"] == "NOT_APPLICABLE"
    with pytest.raises(HTTPException):
        market.taiwan_statements("../2330")
    with pytest.raises(ValueError):
        f.sync(1)


def test_priority_lane_cannot_regress_quotes_or_cursor(monkeypatch):
    from threading import Event

    t = feed.Tape()
    waiting, release, finished, quick = Event(), Event(), Event(), Event()
    rows = {str(n): {"board": "TSE"} for n in range(2300, 2520)}
    calls = []
    sample = t._sample

    def observe(*args):
        try:
            sample(*args)
        finally:
            (finished if len(args[1]) > 8 else quick).set()

    def fetch(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            waiting.set()
            assert release.wait(5)
            tick = item(NOW - timedelta(seconds=10))
        else:
            tick = item()
        return {"rtcode": "0000", "msgArray": [tick]}

    monkeypatch.setattr(t, "_sample", observe)
    monkeypatch.setattr(feed, "download", fetch)
    try:
        t.read(rows, ["2330"], DAY, background=True)
        assert waiting.wait(2)
        t.worker.started -= 6
        t.next = 0
        t.read(rows, ["2330"], DAY, background=True)
        assert quick.wait(2)
        assert t.read(rows, ["2330"], DAY, background=True)["quotes"]["2330"]["time"] == "11:10:05"
        assert not t.checked and calls[1].startswith(feed.MIS + "tse_2330.tw&json=1&delay=0&_=")
    finally:
        release.set()
    assert finished.wait(2)
    assert len(calls) == 2 and len(t.checked) == 48
    assert t.quotes["2330"]["time"] == "11:10:05"


def test_cash_identity_and_disclosed_supplement_never_override_filing(monkeypatch):
    from core import taiwan_statements as f

    monkeypatch.setattr(f, "market_now", lambda: NOW)
    cash = {
        "期初現金及約當現金餘額": 50,
        "本期現金及約當現金增加（減少）數": -10,
        "期末現金及約當現金餘額": 39,
    }
    with pytest.raises(ValueError):
        f._check("cash", cash)
    cash["期末現金及約當現金餘額"] = 40
    doc = {
        "name": "測試",
        "filename": "202611_1260_B031.pdf",
        "period": "2026Q2",
        "sha256": "f" * 64,
        "pages": {"income": 3, "cash": 4, "balance": 5},
        "forms": {
            "cash": cash,
            "income": {"基本每股盈餘（元）": -0.2},
            "balance": {"資產總計": 100, "負債總計": 30, "權益總計": 70},
        },
    }
    board.save(board.root() / "ESB-prospectus.json.gz", {"1260": doc})
    assert f.issuer("1260", "ESB", "測試")["reports"][0]["source"] == "PROSPECTUS_DRAFT"
    assert not f.issuer("1260", "ESB", "不同公司")["reports"]
    board.save(
        board.root() / "ESB-2026Q3-cash.json.gz",
        {"venue": "ESB", "form": "cash", "period": "2026Q3", "rows": {"1260": {"fields": cash}}},
    )
    (report,) = f.issuer("1260", "ESB", "測試")["reports"]
    assert report["period"] == "2026Q3" and "source" not in report


def test_monthly_transfer_requires_unique_name_and_code(monkeypatch):
    from core import taiwan_statements as f

    monkeypatch.setattr(f, "market_now", lambda: NOW)
    row = {
        "公司代號": "2330",
        "公司名稱": "測試",
        "出表日期": "1151217",
        "資料年月": "11511",
        "營業收入-當月營收": "1,234",
        "營業收入-去年當月營收": "--",
    }
    data = f.parse_monthly([row], NOW.date())
    assert data["2330"]["prior"] is None
    board.save(board.root() / "ESB-monthly.json.gz", data)
    assert f.issuer("2330", "TSE", "測試")["monthlyBoard"] == "ESB"
    assert not f.issuer("2330", "TSE", "不同公司")["monthly"]
    board.save(board.root() / "PUB-monthly.json.gz", data)
    assert not f.issuer("2330", "TSE", "測試")["monthly"]
    with pytest.raises(ValueError):
        f.parse_monthly([row, row], NOW.date())
    with pytest.raises(ValueError):
        f.parse_monthly([{**row, "出表日期": "1151231"}], NOW.date())


def test_coverage_counts_indexed_days_and_complete_issuer_intersections(monkeypatch):
    from core import taiwan_coverage as dc
    from core import taiwan_history as history

    monkeypatch.setattr(dc, "market_now", lambda: NOW)
    board.save(board.root() / (DAY + ".json.gz"), pair())
    board.save(board.root() / (DAY + "-des010.json.gz"), esb_daily())
    history.build_index(DAY)
    for form in dc.filings.FORMS:
        doc = {"venue": "TSE", "period": "2026Q3", "form": form, "rows": {"2330": {}, form: {}}}
        board.save(board.root() / f"TSE-2026Q3-{form}.json.gz", doc)
        board.save(board.root() / f"TSE-2026Q2-{form}.json.gz", doc)
    board.save(
        board.root() / "TSE-monthly.json.gz", {"2330": {"month": "2026-11"}, "old": {"month": "2026-10"}}
    )
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    data = json.loads(market.taiwan_coverage().body)
    assert data["locked"] and data["days"] == 250
    for venue in ("regular", "ESB"):
        assert data["history"][venue]["through"] == DAY
        assert len(data["history"][venue]["missing"]) == 249
    assert data["quarters"][0]["TSE"] == 1
    assert data["quarters"][1]["TSE"] is None
    assert data["months"]["TSE"] == {"month": "2026-11", "count": 1}
    (board.root() / "history-v1.zip").write_bytes(b"broken")
    assert dc.coverage()["history"]["ESB"]["count"] == 0
    monkeypatch.setenv("QUANTOS_FROZEN_DEMO", "1")
    assert dc.coverage() == {"locked": True}


def local_request(
    client="127.0.0.1", host="127.0.0.1:8501", origin="http://127.0.0.1:8501", header="QuantOS"
):
    from starlette.requests import Request

    return Request(
        {
            "type": "http",
            "scheme": "http",
            "server": ("127.0.0.1", 8501),
            "client": (client, 12345),
            "path": "/",
            "query_string": b"",
            "headers": [
                (b"host", host.encode()),
                (b"origin", origin.encode()),
                (b"x-requested-with", header.encode()),
            ],
        }
    )


def test_downloads_local_only(monkeypatch):
    for request in (
        local_request(client="192.0.2.1"),
        local_request(origin="null"),
        local_request(host="example.org", origin="http://example.org"),
        local_request(header=""),
    ):
        with pytest.raises(HTTPException) as err:
            market.taiwan_download("history", request)
        assert err.value.status_code == 403
    with pytest.raises(HTTPException) as err:
        market.taiwan_download("bad", local_request())
    assert err.value.status_code == 422
    for flag in ("QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"):
        monkeypatch.setenv(flag, "1")
        with pytest.raises(HTTPException) as err:
            market.taiwan_download("recent", local_request())
        assert err.value.status_code == 403
        monkeypatch.delenv(flag)


def test_download_single_worker_and_stop(monkeypatch):
    import threading

    from core import taiwan_coverage as dc

    entered, release = threading.Event(), threading.Event()
    threads = []

    def sync(days, progress):
        threads.append(threading.current_thread())
        assert len(days) == 21
        progress(days[0], 0)
        entered.set()
        release.wait(4)
        progress(days[1], 0)
        pytest.fail("stop must be observed before the next report")

    monkeypatch.setattr(dc, "downloads", dc.Downloads())
    monkeypatch.setattr(dc, "sync_days", sync)
    assert market.taiwan_download("recent", local_request())["total"] == 43
    try:
        assert entered.wait(3)
        with pytest.raises(HTTPException) as err:
            market.taiwan_download("statements", local_request())
        assert err.value.status_code == 409
        assert market.taiwan_download("stop", local_request())["status"] == "stopping"
    finally:
        release.set()
        for thread in threads:
            thread.join(3)
    assert json.loads(market.taiwan_downloads().body)["status"] == "stopped"


@pytest.mark.parametrize("failure", [True, False])
def test_statement_job_completion_and_cooldown(monkeypatch, failure):
    import threading

    from core import taiwan_coverage as dc

    entered = threading.Event()
    threads = []

    def sync(count, progress):
        threads.append(threading.current_thread())
        entered.set()
        assert count == 8
        progress("ESB", 0)
        if failure:
            raise ValueError("INCOMPLETE_STATEMENTS")

    jobs = dc.Downloads()
    monkeypatch.setattr(dc.filings, "sync", sync)
    jobs.start("statements")
    assert entered.wait(3)
    with pytest.raises(RuntimeError):
        jobs.start("recent")
    for thread in threads:
        thread.join(3)
    result = jobs.read()
    assert result["status"] == ("partial" if failure else "complete")
    assert result["failed"] == int(failure)
    if not failure:
        assert result["done"] == result["total"]


@pytest.mark.parametrize("wrong", [{"d": "20261223"}, {"c": "1101"}, {"ex": "otc"}])
def test_mis_wrong_session_or_channel_retries_without_marking_success(monkeypatch, wrong):
    tape = feed.Tape()
    doc = {"rtcode": "0000", "msgArray": [item(**wrong)]}
    monkeypatch.setattr(feed, "download", lambda *a, **k: doc)
    instruments = {"2330": {"board": "TSE"}}
    result = tape.read(instruments, ["2330"], DAY)
    assert result["errors"] == ["MIS_UNAVAILABLE"]
    assert not result["lastSuccess"] and result["checked"] == 0
    doc["msgArray"] = [item(NOW - timedelta(minutes=10))]
    tape.next = 0
    quiet = tape.read(instruments, [], DAY)
    assert quiet["lastSuccess"] and not quiet["quotes"] and quiet["checked"] == 1


def test_repeated_timeouts_reduce_priority_batch_and_recover(monkeypatch):
    tape = feed.Tape()
    codes = [str(n) for n in range(2330, 2530)]
    items = {code: {"board": "TSE"} for code in codes}
    sizes = []

    def fetch(url, timeout):
        sizes.append(url.count(".tw%7C") + 1)
        if len(sizes) < 5:
            raise TimeoutError
        return {"rtcode": "0000", "msgArray": [item()]}

    monkeypatch.setattr(feed, "download", fetch)
    for _ in range(5):
        tape.next = 0
        result = tape.read(items, codes[:20], DAY)
    assert sizes == [120, 60, 30, 15, 8]
    assert not result["errors"] and tape.batch_size == 24
    assert result["quotes"]["2330"]["price"] == 2120


def test_indexed_chart_checks_report_board_and_frozen_workspace(monkeypatch):
    from api.services.local_history import imported_securities
    from core import data_provider
    from core import taiwan_history as prices

    monkeypatch.setattr(data_provider, "TW_CACHE_DIR", str(board.root() / "empty"))
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    board.save(board.root() / (DAY + ".json.gz"), pair())
    prices.build_index(DAY)
    observed = prices.indexed_kline("6488")
    assert observed.board == ".TWO" and observed.closes == [550] and observed.latest_date == DAY
    assert prices.indexed_kline("6488.TW") is None
    assert imported_securities(preferred="6488")["items"][0]["closes"] == [550]
    original = prices._series
    days, rows = original(board.root() / "history-v1.zip", 0, "6488", "regular")
    for change in ({"board": "TSE"}, {"price": 551}, {"volume": 0}):
        invalid = {DAY: {**rows[DAY], **change}}
        monkeypatch.setattr(prices, "_series", lambda *args, bad=invalid: (days, bad))
        assert prices.indexed_kline("6488") is None
    monkeypatch.setattr(prices, "_series", original)
    monkeypatch.setenv("QUANTOS_FROZEN_DEMO", "1")
    assert prices.indexed_kline("6488") is None
    assert not imported_securities(preferred="6488")["items"]


def test_indexed_chart_stops_at_missing_session(monkeypatch):
    from core import taiwan_history as prices

    board.save(board.root() / (DAY + ".json.gz"), pair())
    prices.build_index(DAY)
    _, entries = prices._series(board.root() / "history-v1.zip", 0, "6488", "regular")
    days = list(board.dates(DAY, 4))
    rows = {days[i]: entries[DAY] for i in (0, 1, 3)}
    monkeypatch.setattr(prices, "_series", lambda *a: (set(days), rows))
    assert prices.indexed_kline("6488").dates == days[1::-1]


def test_terminal_monthly_report_is_opt_in_unscored_and_excluded_from_demo(monkeypatch):
    from api.routers import terminal
    from core import taiwan_statements as filings

    empty = {"status": "DATA_UNAVAILABLE", "reason": "NO_REVENUE_HISTORY"}
    monkeypatch.setattr(terminal.TerminalFinancialService, "get_revenue_radar", lambda c: empty)
    monkeypatch.setattr(filings, "market_now", lambda: NOW)
    month = {"month": "2026-11", "published": "2026-12-17", "name": "台積電", "revenue": 561906541}
    board.save(board.root() / "TSE-monthly.json.gz", {"2330": month})
    read = terminal.get_terminal_revenue_radar_route
    assert json.loads(read("2330").body) == empty
    result = json.loads(read("2330", include_reports=True).body)
    assert result["report"]["monthly"] == month and not result["score_available"]
    assert result["score"] is None and result["basis"] == "MOPS_REPORTS"
    monkeypatch.setenv("QUANTOS_FROZEN_DEMO", "1")
    assert json.loads(read("2330", include_reports=True).body) == empty


def test_market_segments_keep_esb_prices_out_of_current_closes(monkeypatch):
    from core import taiwan_history as prices

    days = list(board.dates(DAY, 4))
    records = {days[0]: {"board": "TSE", "price": 17, "name": "公司-創"},
               days[1]: {"board": "TSE", "price": None, "name": "公司-創"}}
    monkeypatch.setattr(prices, "session", lambda d: {"items": {"2330": records[d]} if d in records else {}})
    old = {"board": "ESB", "price": 10, "average": 9, "name": "公司"}
    monkeypatch.setattr(prices, "esb_day", lambda d: {"2330": old} if d == days[2] else {})
    prices.build_index(DAY)
    data = prices.history("2330", "TSE", DAY, 4, name="公司-創")
    assert [b.get("gap") for b in data["bars"]] == ["NOT_IN_REPORT", "OTHER_VENUE", "NO_TRADE_RECORD", None]
    assert data["bars"][1]["price"] is None
    assert data["previous"][0]["average"] == 9 and data["previous"][0]["date"] == days[2]
    assert not prices.history("2330", "TSE", DAY, 4, name="其他")["previous"]
    assert prices._same_issuer("2072", "TSE", "世紀能源", "2026-03-25", "ESB", "世紀風電")
    assert not prices._same_issuer("2072", "TSE", "世紀能源", "2026-03-26", "ESB", "世紀風電")


def test_prelisting_month_does_not_mask_new_filing(monkeypatch):
    from core import taiwan_statements as f

    monkeypatch.setattr(f, "market_now", lambda: NOW)
    saved = {"ESB-listed": {"7979": {"listed": "2026-12-18", "name": "測試"}},
             "ESB-monthly": {"1234": {"month": "2026-11", "published": "2026-12-10"}}}
    monkeypatch.setattr(f, "_get", lambda name: saved.get(name, {}))
    page = f.issuer("7979", "ESB", "測試")
    assert page["monthlyStatus"] == "BEFORE_LISTING" and page["monthly"] is None
    assert page["trackFrom"] == "2026-12" and page["lastMonthChecked"] == "2026-11"
    saved["PUB-monthly"] = {"7979": {"name": "測試", "month": "2026-11", "published": "2026-12-17", "revenue": 0}}
    page = f.issuer("7979", "ESB", "測試")
    assert page["monthlyStatus"] == "REPORTED" and page["monthly"]["revenue"] == 0
    assert page["monthlyBoard"] == "PUB" and page["trackFrom"] is None


def test_priority_recovers_during_sweep_backoff(monkeypatch):
    from types import SimpleNamespace

    t = feed.Tape()
    calls = []
    rows = {str(n): {"board": "TSE"} for n in range(2300, 2510)}

    def request(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            raise TimeoutError()
        return {"rtcode": "0000", "msgArray": [item()]}

    monkeypatch.setattr(feed, "download", request)
    monkeypatch.setattr(feed, "Thread", lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args)))
    t.read({}, [], DAY, background=True)
    t.failures = 2

    def read():
        return t.read(rows, ["2330"], DAY, background=True)

    assert read()["sweepRetryIn"] == 20
    assert not read()["quotes"] and len(calls) == 1
    t.next = 0
    assert read()["quotes"]["2330"]["price"] == 2120
    assert t.failures == 3 and not t.checked
    t.next = 0
    assert read()["quotes"] and len(calls) == 3 and not t.checked
    assert all("delay=0&_=" in url for url in calls)


def test_branch_job_resumes_per_date_and_reports_partial(monkeypatch):
    from core import broker_branch_pipeline as branches
    from core import taiwan_coverage as dc

    jobs = dc.Downloads()
    calls = []
    days = list(board.dates(DAY, 5))

    class TestArchive:
        def sync_ranking(self, symbol, day):
            calls.append((symbol, day))
            if day == days[2]:
                raise ValueError("partial")

    monkeypatch.setattr(branches, "BrokerBranchPipeline", TestArchive)
    monkeypatch.setattr(dc, "quote_day", lambda: DAY)
    monkeypatch.setattr(jobs.cancel, "wait", lambda delay: False)
    jobs.state = {"kind": "branches", "status": "running", "total": 5, "done": 0, "failed": 0}
    jobs._run("branches", board.root(), "2330")
    result = jobs.read()
    assert result["status"] == "partial" and result["pending"] == [days[2]]
    assert result["done"] == 5 and result["failed"] == 1
    assert calls == [("2330", d) for d in days]
    monkeypatch.setattr(market, "_taiwan_universe", lambda: (None, None, [], {"1234": {"board": "ESB"}}))
    for bad in ("", "1234", "../2330"):
        with pytest.raises(HTTPException) as exc:
            market.taiwan_download("branches", local_request(), bad)
        assert exc.value.status_code == 422


def test_proxy_errors_do_not_leak_details(monkeypatch):
    def denied(*args, **kwargs):
        raise feed.ProxyError("private network details")

    monkeypatch.setattr(feed, "download", denied)
    state = feed.Tape().read({"2330": {"board": "TSE"}}, ["2330"], DAY)
    assert state["errors"] == ["MIS_PROXY_ERROR"]
    assert "private" not in json.dumps(state)


def test_interrupted_cache_rebuilds_once_without_blocking_tabs(monkeypatch):
    from threading import Event

    from core import taiwan_history as h

    days = list(board.dates(DAY, 6))
    for day in days:
        (board.root() / (day + ".json.gz")).touch()
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    started, release = Event(), Event()
    calls = []
    original = h._build_index

    def block(*args, **kwargs):
        calls.append(1)
        started.set()
        assert release.wait(8)
        return original(*args, **kwargs)

    def load(day):
        if day not in days:
            raise ValueError("no report")
        return {"items": {"2330": {"board": "TSE", "name": "測試", "price": 12}}}

    monkeypatch.setattr(h, "session", load)
    monkeypatch.setattr(h, "_build_index", block)
    try:
        for _ in range(2):
            page = h.history("2330", "TSE", DAY, 6, background=True)
            assert started.wait(2)
            assert page["rebuilding"] and page["verified"] == 3
            assert page["bars"][0]["gap"] == "INDEX_PENDING"
            assert page["bars"][-1]["price"] == 12
    finally:
        release.set()
        h._repairing.join(5)
    page = h.history("2330", "TSE", DAY, 6, background=True)
    assert page["verified"] == 6 and not page["rebuilding"]
    assert calls == [1]


def cn_record(code="2330", age=3, **values):
    symbol = f"TWS:{code}:STOCK"
    return {
        "200010": code, "0": symbol, "800013": symbol,
        "200007": int(NOW.timestamp()) - age,
        "6": 2120, "12": 2140, "13": 2095, "19": 2100, "21": 2110,
        "11": 10, "200013": 75, "200067": 158_000_000, **values,
    }


def test_cn_quote_validates_market_units_timestamp_and_ambiguity():
    requested = {"2330": {"board": "TSE"}, "6488": {"board": "OTC"}, "1260": {"board": "ESB"}}

    def parse(*rows):
        return feed.parse_cnyes({"statusCode": 200, "data": list(rows)}, requested, NOW)

    observed = parse(cn_record(), cn_record("6488", age=31), cn_record("1260"))
    assert set(observed) == {"2330", "6488"}
    assert observed["2330"]["volume"] == 75 and observed["2330"]["time"] == "11:10:02"
    assert "bid" not in observed["2330"] and observed["2330"]["timeBasis"] == "quote"
    for bad in (cn_record(age=-1), cn_record(age=301), cn_record("9999"), cn_record("1260"),
                cn_record(**{"800013": "TWS:2317:STOCK"}), cn_record(**{"0": "TWS:1234:STOCK"}),
                cn_record(**{"200013": 75000}), cn_record(**{"200067": float("nan")}),
                cn_record(**{"11": 5}), cn_record(**{"19": False}), cn_record(**{"12": 2000})):
        with pytest.raises(ValueError):
            parse(bad)
    assert set(parse(cn_record(), cn_record(), cn_record("6488"))) == {"6488"}


def test_independent_public_feed_recovers_and_rejects_old_books(monkeypatch):
    from types import SimpleNamespace

    tape = feed.Tape(multisource=True)
    rows = {str(c): {"board": "TSE"} for c in range(2300, 2910)}
    calls = []

    def request(url, **kwargs):
        calls.append(url)
        if url.startswith(feed.CNYES):
            assert "key" not in kwargs
            assert url.count("TWS:") == 300 and url.startswith(feed.CNYES + "TWS:2330:STOCK")
            return {"statusCode": 200, "data": [cn_record()]}
        raise TimeoutError()

    monkeypatch.setattr(feed, "download", request)
    monkeypatch.setattr(feed, "Thread", lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args)))
    monkeypatch.setenv("QUANTOS_CNYES", "1")
    first = tape.read(rows, ["2330"], DAY, background=True)
    assert first["failures"] == 1 and first["liveBySource"] == {"cnYES": 1}
    quote = first["quotes"]["2330"]
    assert quote["source"] == "cnYES"
    tape._merge({"2330": {**quote, "source": "MIS", "time": "11:10:01", "bid": [[2115, 1]]}})
    tape._merge({"2330": {**quote, "time": "11:10:04"}})
    assert tape.quotes["2330"] == quote
    assert tape.read(rows, ["2330"], DAY, background=True)["quotes"] and len(calls) == 2
    tape.public.next = 0
    tape.read(rows, ["2330"], DAY, background=True)
    assert len(calls) == 3 and calls[0] != calls[2]
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    assert not tape.read(rows, ["2330"], DAY, background=True)["quotes"] and len(calls) == 3


def test_public_feed_failure_cannot_break_mis_or_cross_offline_boundary(monkeypatch):
    from threading import Event

    tape = feed.Tape(multisource=True)
    rows = {"2330": {"board": "TSE"}}
    started, release, done = Event(), Event(), Event()
    monkeypatch.setenv("QUANTOS_CNYES", "1")

    def request(url, **kwargs):
        if url.startswith(feed.CNYES):
            started.set()
            assert release.wait(5)
            return {"statusCode": 200, "data": [cn_record()]}
        return {"rtcode": "0000", "msgArray": [item()]}

    monkeypatch.setattr(feed, "download", request)
    original = feed.PublicQuotes._run

    def run(*args):
        try:
            original(*args)
        finally:
            done.set()

    monkeypatch.setattr(feed.PublicQuotes, "_run", run)
    try:
        tape.read(rows, ["2330"], DAY, background=True)
        assert started.wait(2)
        monkeypatch.setenv("QUANTOS_OFFLINE", "1")
        assert not tape.read(rows, [], DAY, background=True)["active"]
    finally:
        release.set()
    assert done.wait(2)
    assert not tape.quotes and not tape.public.success


def test_branch_share_reports_local_only_and_previous_issuer_dates(monkeypatch):
    from core import taiwan_branches, taiwan_history

    day = "2026-12-24"
    rows = {"4565": {"name": "Issuer", "board": "OTC"}}
    monkeypatch.setattr(market, "_taiwan_universe", lambda: ({"date": day}, None, [], rows))
    monkeypatch.setattr(taiwan_history, "history", lambda *a, **kw: {
        "bars": [{"date": day}, {"date": "2026-12-16"}],
        "previous": [{"board": "ESB", "date": "2026-12-16"}]
    })
    calls = []

    def shares(code, venue, through, *, limit):
        assert limit == 21
        calls.append(venue)
        return [{"date": "2026-12-16"}, {"date": "2026-12-17"}] if venue == "ESB" else [{"date": day}, {"date":"2025-12-31"}]

    monkeypatch.setattr(taiwan_branches, "share_history", shares)
    for request in [None, local_request(client="192.0.2.10"), local_request(host="example.org")]:
        data = market.taiwan_history("4565", request=request)
        assert not {"shareReports", "previousShareReports"} & data.keys()
    assert not calls
    local = market.taiwan_history("4565", request=local_request())
    assert calls == ["OTC", "ESB"]
    assert local["shareReports"] == [{"date": day}]
    assert local["previousShareReports"] == [{"date": "2026-12-16"}]


def test_snapshot_retries_shrink_and_prioritize_across_tabs(monkeypatch):
    from types import SimpleNamespace

    tape = feed.Tape(multisource=True)
    rows = {str(code): {"board": "TSE"} for code in range(2300, 2910)}
    batches = []

    def request(url, **kwargs):
        batch = url.removeprefix(feed.CNYES).split(",")
        batches.append(batch)
        if len(batches) <= 2:
            raise TimeoutError()
        return {"statusCode": 200, "data": [cn_record()]}

    monkeypatch.setattr(feed, "download", request)
    monkeypatch.setattr(feed, "Thread", lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args)))
    now = feed.time.monotonic()
    tape.public.start(tape, rows, ["2330"], now)
    tape.public.start(tape, rows, ["2599"], now + 1)
    assert len(batches) == 1
    for step in (6, 12, 18):
        tape.public.start(tape, rows, ["2330"], now + step)
    assert [len(b) for b in batches] == [300, 150, 75, 300]
    assert all("TWS:2599:STOCK" in b for b in batches[1:])
    assert all(b[0] == "TWS:2330:STOCK" for b in batches)
    assert tape.public.failures == 0 and "2330" in tape.quotes


@pytest.mark.parametrize(("job", "code", "esb"), [
    ("branch-year", None, False),
    ("branch-esb-year", None, True),
    ("branch-symbol-year", "1260", False),
])
def test_full_year_market_jobs_use_requested_scope(monkeypatch, job, code, esb):
    from core import taiwan_coverage as dc

    jobs = dc.Downloads()
    jobs.state = {"kind": job, "status": "running", "done": 0, "failed": 0, "total": 0}
    calls = []

    def sync(day, count, *, progress, stop, emerging_only, symbols):
        calls.append((day, count, emerging_only, symbols))
        return {"failed": 0, "total": 250, "done": 250}

    monkeypatch.setattr(dc.branches, "sync_market", sync)
    monkeypatch.setattr(dc, "quote_day", lambda: DAY)
    jobs._run(job, board.root(), code)
    assert jobs.read()["status"] == "complete"
    assert calls == [(DAY, 250, esb, [code] if code else None)]
