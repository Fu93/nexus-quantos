"""Market-wide observations never become order inputs or fresh quotes by fallback."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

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
