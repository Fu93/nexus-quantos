"""Cross-venue branch history keeps public rankings and licensed share records distinct."""

import io
from threading import Event

import pytest
from pyarrow import Table, parquet

from core import broker_branch_pipeline as pipeline
from core import taiwan_board
from core import taiwan_branches as archive
from core.db_helper import db_session

DAY = "2026-12-24"
PREV = "2026-12-23"


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    for flag in ("QUANTOS_FROZEN_DEMO", "QUANTOS_OFFLINE", "QUANTOS_FINMIND_TOKEN"):
        monkeypatch.delenv(flag, raising=False)
    monkeypatch.setenv("QUANTOS_MARKET_DIR", str(tmp_path))
    monkeypatch.setattr(pipeline, "FROZEN_DEMO", False)
    monkeypatch.setattr(taiwan_board, "FROZEN_DEMO", False)
    monkeypatch.setattr(archive, "quote_day", lambda: DAY)
    monkeypatch.setattr(pipeline, "reporting_day", lambda: DAY)
    monkeypatch.setattr(archive.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        pipeline.requests, "get", lambda *a, **kw: pytest.fail("Unexpected network")
    )
    monkeypatch.setattr(
        archive,
        "session",
        lambda day: {
            "items": {
                "2330": {"board": "TSE", "amount": 600, "price": 10, "volume": 60},
                ("6488" if day == DAY else "1234"): {
                    "board": "OTC",
                    "amount": 200,
                    "price": 20,
                    "volume": 10,
                },
                "6789": {"board": "OTC", "amount": 0, "price": None, "volume": 0},
            }
        },
    )

    monkeypatch.setattr(archive, "esb_day", lambda day: {})
    return tmp_path / "market.db"


def short_page(code="2330", day=DAY):
    def half(branch, buy, sell):
        cells = "".join(f"<td>{x}</td>" for x in (buy, sell, abs(buy - sell), "10%"))
        return (
            f'<td><a href="?a={code}&b={branch}&BHID={branch}">Branch {branch}</a></td>'
            + cells
        )

    stamp = day.replace("-", "/")
    return (
        f"最後更新日：{stamp} 單位：張 var getYMD1 = '{stamp}'; var getYMD2 = '{stamp}';"
        + "<tr><td>買超券商</td></tr><tr>"
        + half(10, 3, 0)
        + half(20, 0, 4)
        + "</tr><tr>"
        + half(11, 1, 0)
        + "<td>&nbsp;</td>" * 5
        + "</tr>"
        + '<tr id="oScrollFoot"><td>合計買超張數</td><td colspan=4>4</td>'
        + "<td>合計賣超張數</td><td colspan=4>4</td></tr>"
    )


def test_published_short_list_requires_both_sides_and_footer(workspace):
    text = short_page()
    result = pipeline._dated_ranking("2330", text, DAY)
    assert not result.full_lists and result.buy_top15_sum == result.sell_top15_sum == 4
    engine = pipeline.BrokerBranchPipeline(workspace)
    engine._save_to_db("2330", DAY, result.top_buyers, result.top_sellers)
    assert not pipeline.ranking_history("2330", DAY, workspace)
    engine._save_to_db(
        "2330", DAY, result.top_buyers, result.top_sellers, source="test"
    )
    assert len(pipeline.ranking_history("2330", DAY, workspace)[0]["buyers"]) == 2
    for broken in (
        text.replace("&nbsp;", "", 1),
        text.replace("2330", "1234", 1),
        text.replace("合計賣超張數", ""),
        text.replace("<td>3</td>", "<td>0</td>", 1),
        text.replace("2026/12/24", "2026/12/23", 1),
        text.replace("colspan=4>4", "colspan=4>77"),
    ):
        with pytest.raises(ValueError):
            pipeline._dated_ranking("2330", broken, DAY)
    with db_session(workspace) as db:
        db.execute("DELETE FROM broker_branch_daily WHERE rank=2")
    assert not pipeline.ranking_history("2330", DAY, workspace)


def test_date_specific_roster_and_incremental_resume(workspace, monkeypatch):
    calls = []

    class Page:
        status_code = 200

    def get(url, **kwargs):
        code = url.split("?a=")[1].split("&")[0]
        date = url.split("&e=")[1].split("&")[0]
        assert url.endswith("&f=" + date) and not kwargs["allow_redirects"]
        calls.append((date, code))
        page = Page()
        page.content = short_page(code, date).encode("cp950")
        return page

    monkeypatch.setattr(pipeline.requests, "get", get)
    result = archive.sync_market(DAY, 2, db_path=workspace)
    assert calls == [(DAY, "2330"), (DAY, "6488"), (PREV, "2330"), (PREV, "1234")]
    assert result["saved"] == 4 and result["noPrice"] == 2 and result["done"] == 6
    assert (
        archive.sync_market(DAY, 2, db_path=workspace)["reused"] == 4
        and len(calls) == 4
    )
    selected = archive.sync_market(DAY, 2, symbols=["6488"], db_path=workspace)
    assert selected["reused"] == selected["notListed"] == 1
    assert not selected["failed"] and len(calls) == 4
    unknown = archive.sync_market(DAY, 2, symbols=["9999"], db_path=workspace)
    assert unknown["failed"] == 1 and unknown["notListed"] == 2
    for count in (0, 251, True):
        with pytest.raises(ValueError, match="INVALID_BRANCH_RANGE"):
            archive.share_history("6488", "OTC", DAY, db_path=workspace, limit=count)
    state = archive.coverage(DAY, 2, db_path=workspace)[0]["venues"]
    assert (
        state["OTC"]["covered"] == 1
        and state["TSE"]["full"] == 0
        and not state["ESB"]["ranked"]
    )
    stop = Event()
    stop.set()
    with pytest.raises(InterruptedError):
        archive.sync_market(DAY, 1, stop=stop, db_path=workspace)
    for day, n in [(DAY, 0), (DAY, 251), ("2026-12-28", 1), ("2026-12-20", 1)]:
        with pytest.raises(ValueError):
            archive.sync_market(day, n, db_path=workspace)


def test_market_job_stops_at_rate_limit(workspace, monkeypatch):
    calls = []

    def refused(*args, **kwargs):
        calls.append(args)
        return type("Response", (), {"status_code": 429})()

    monkeypatch.setattr(pipeline.requests, "get", refused)
    result = archive.sync_market(DAY, 1, db_path=workspace)
    assert result["rateLimited"] and not result["saved"] and len(calls) == 1
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    with pytest.raises(ValueError):
        archive.sync_market(DAY, 1, db_path=workspace)
    assert len(calls) == 1


def shares(code, broker, buy, sell, price=10.0):
    return {
        "date": DAY,
        "stock_id": code,
        "securities_trader_id": broker,
        "securities_trader": "Branch " + broker,
        "buy": buy,
        "sell": sell,
        "price": price,
    }


def test_share_file_balances_both_sides_and_never_becomes_lots(workspace, monkeypatch):
    monkeypatch.setattr(
        archive,
        "esb_day",
        lambda day: {"1260": {"board": "ESB", "price": 2, "volume": 11}},
    )
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    file = workspace.with_suffix(".parquet")
    rows = [
        shares("2330", "10", 20, 0),
        shares("2330", "10", 40, 0, 11.0),
        shares("2330", "20", 0, 60),
        shares("1260", "33T", 11, 0, 0.0),
        shares("1260", "44", 0, 11, 2.0),
        shares("6488", "45", 500, 0),
    ]
    parquet.write_table(Table.from_pylist(rows), file)
    result = archive.import_shares(DAY, file, db_path=workspace)
    assert result["saved"] == 2 and result["rejected"] == 1 and result["rows"] == 4
    assert archive.share_history("2330", "TSE", DAY, db_path=workspace)[0][
        "buyers"
    ] == [("Branch 10", 60)]
    assert not archive.share_history("2330", "TSE", PREV, db_path=workspace)
    assert not archive.share_history("2330", "OTC", DAY, db_path=workspace)
    assert not pipeline.ranking_history("2330", DAY, workspace)
    assert (
        archive.coverage(DAY, 1, db_path=workspace)[0]["venues"]["ESB"]["shares"] == 1
    )
    for bad in (
        [{**rows[0], "date": PREV}, *rows[1:]],
        [*rows[:2], rows[0], rows[2]],
        [{**rows[3], "securities_trader_id": "12"}, rows[4]],
    ):
        parquet.write_table(Table.from_pylist(bad), file)
        with pytest.raises(ValueError):
            archive.import_shares(DAY, file, db_path=workspace)
    assert len(archive.share_history("1260", "ESB", DAY, db_path=workspace)) == 1
    monkeypatch.setenv("QUANTOS_FROZEN_DEMO", "1")
    assert not archive.share_history("1260", "ESB", DAY, db_path=workspace)
    with pytest.raises(ValueError):
        archive.import_shares(DAY, file, db_path=workspace)


def test_licensed_object_token_never_follows_redirect(workspace, monkeypatch):
    from unittest.mock import MagicMock

    calls = []
    monkeypatch.setenv("QUANTOS_FINMIND_TOKEN", "not-real")

    def request(url, **kwargs):
        calls.append((url, kwargs))
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = 302 if len(calls) == 1 else 200
        response.headers = {
            "Location": "https://example.r2.cloudflarestorage.com/report"
        }
        response.iter_content.return_value = [b"PAR1"]
        return response

    monkeypatch.setattr(pipeline.requests, "get", request)
    archive._signed_download(DAY, io.BytesIO())
    assert calls[0][1]["headers"] == {"Authorization": "Bearer not-real"}
    assert calls[1][1]["headers"] == {} and not calls[1][1]["allow_redirects"]


def test_esb_report_requires_on_system_totals_and_case_sensitive_branch_codes(
    workspace, monkeypatch
):
    raw = """TITLE,買賣日報表
DATADATE,日期:115年12月24日
SUBTITLE,興櫃股票電腦議價點選系統交易
ALIGN,C,L,C,R,R,R
HEADER,證券代號,證券名稱,證券商代號,成交價,買進股數,賣出股數
BODY,1260 ,公司 ,123T,-,"1,010",-
BODY,1260,公司,456M,21,-,10
BODY,1260,公司,456m,20,-,"1,000"
SUBTITLE,興櫃股票系統外議價交易
BODY,1260,公司,456M,21,-,10
"""
    items = {
        "1260": {
            "name": "公司",
            "board": "ESB",
            "price": 20,
            "low": 20,
            "high": 21,
            "volume": 1010,
        }
    }
    for broken in (
        raw.replace("115", "114"),
        raw.replace("公司", "他家", 1),
        raw.replace("123T", "123M"),
        raw.replace("21", "22"),
        raw.replace("1,010", "1,011"),
        raw.replace("1,000", "100"),
        raw.replace("系統外", ""),
        raw.replace(",-,10\n", ",-,10\nBODY,1260,公司,456M,21,-,10\n"),
    ):
        with pytest.raises(ValueError):
            archive.parse_esb_shares(broken.encode("cp950"), DAY, items, {})
    monkeypatch.setattr(archive, "esb_day", lambda d: items)
    monkeypatch.setattr(archive, "_directory", lambda d: {"456M": "台北"})
    calls = []

    def fetch(stamp, *, table):
        assert table == bool(calls)
        calls.append(stamp)
        if len(calls) == 1:
            raise OSError("interrupted download")
        return raw.encode("cp950")

    monkeypatch.setattr(archive, "_fetch_esb", fetch)
    result = archive.sync_market(DAY, 1, emerging_only=True, db_path=workspace)
    assert result["saved"] == result["total"] == result["retries"] == 1
    report = archive.share_history("1260", "ESB", DAY, db_path=workspace)[0]
    assert report["count"] == 3 and report["sellers"] == [
        ("456m", -1000),
        ("台北 · 456M", -10),
    ]
    result = archive.sync_market(DAY, 1, symbols=["1260"], db_path=workspace)
    assert result["reused"] == 1 and calls == [DAY, DAY]
    assert not archive.share_history("1260", "TSE", DAY, db_path=workspace)
    with db_session(workspace) as db:
        db.execute(
            "UPDATE branch_shares SET sold=sold+1, bought=bought+1 WHERE branch='456M'"
        )
    assert not archive.share_history("1260", "ESB", DAY, db_path=workspace)
    assert not archive.coverage(DAY, 1, db_path=workspace)[0]["venues"]["ESB"][
        "covered"
    ]


def test_neutral_publication_requires_zero_both_totals(workspace):
    page = short_page()
    start = page.index("<tr>", page.index("買超券商"))
    label = '<td><a href="?a=2330&b=44&BHID=44">Branch 44</a></td>'
    neutral = (
        page[:start]
        + "<tr>"
        + label
        + "<td>50</td><td>50</td><td>0</td><td>0%</td>"
        + "<td>&nbsp;</td>" * 5
        + "</tr>"
        + page[page.index("<tr id=") :].replace("colspan=4>4", "colspan=4>0")
    )
    report = pipeline._dated_ranking("2330", neutral, DAY)
    pipeline.BrokerBranchPipeline(workspace)._save_to_db(
        "2330", DAY, report.top_buyers, [], source="test"
    )
    entry = pipeline.ranking_history("2330", DAY, workspace)[0]
    assert (
        entry["offset"] == [["Branch 44", 50]]
        and not entry["buyers"]
        and not entry["sellers"]
    )
    assert (
        archive.coverage(DAY, 1, db_path=workspace)[0]["venues"]["TSE"]["covered"] == 1
    )
    for broken in (
        neutral.replace("colspan=4>0", "colspan=4>1"),
        neutral.replace("0%", "1%"),
    ):
        with pytest.raises(ValueError):
            pipeline._dated_ranking("2330", broken, DAY)


def test_inverted_lots_require_exact_dual_confirmation_and_stay_display_only(
    workspace, monkeypatch
):
    html = short_page()

    def pair(qty):
        return f"<td>{qty}</td><td>0</td><td>{qty}</td>"

    page = html.replace(pair(3), pair(1)).replace(pair(1), pair(2), 1)
    # Two, then three. The original position is never silently re-sorted.
    page = page.replace(pair(1), pair(3))
    data = pipeline._publication_rows("2330", DAY, page)
    assert [r[6] for r in data if r[0] == "BUY"] == [2, 3]
    with pytest.raises(ValueError):
        pipeline._cross_check("2330", DAY, data, data[:-1])
    with pytest.raises(ValueError):
        pipeline._cross_check("2330", DAY, [], [])
    with pytest.raises(ValueError):
        pipeline._publication_rows(
            "2330", DAY, page.replace("colspan=4>4", "colspan=4>70")
        )
    engine = pipeline.BrokerBranchPipeline(workspace)
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        content = page.replace("Branch 11", "Different") if len(calls) == 2 else page
        return type(
            "Page", (), {"status_code": 200, "content": content.encode("cp950")}
        )()

    monkeypatch.setattr(pipeline.requests, "get", get)
    with pytest.raises(pipeline.RankingNotPublished):
        engine.sync_ranking("2330", DAY)
    assert not pipeline.ranking_history("2330", DAY, workspace)
    engine.sync_ranking("2330", DAY)
    (entry,) = pipeline.ranking_history("2330", DAY, workspace)
    assert entry["publicationOrder"] and [x[1] for x in entry["buyers"]] == [2, 3]
    assert not engine._load_from_db("2330", as_of_date=DAY).has_data
    assert (
        archive.coverage(DAY, 1, db_path=workspace)[0]["venues"]["TSE"]["disclosed"]
        == 1
    )
    engine.sync_ranking("2330", DAY)
    assert len(calls) == 4
    with db_session(workspace) as db:
        db.execute("UPDATE branch_disclosures SET yuanta='[]'")
    assert not pipeline.ranking_history("2330", DAY, workspace)


def test_esb_json_fallback_reconciles_date_schema_depth_and_share_volume(workspace):
    import json

    sheet = {
        "date": "115/12/24",
        "fields": [
            "證券代號",
            "證券名稱",
            "證券商代號",
            "成交價",
            "買進股數",
            "賣出股數",
        ],
        "title": "日統計",
        "title2": "買賣日報表",
        "subtitle": "興櫃股票電腦議價點選系統交易",
        "totalCount": 2,
        "data": [
            ["1260  ", "公司 ", "456m", "20 ", "1,000", "-"],
            ["1260", "公司", "456M", "20", "-", "1,000"],
        ],
    }
    outside = {**sheet, "subtitle": "興櫃股票系統外議價交易"}
    doc = {"date": "20261224", "stat": "ok", "tables": [sheet, outside]}
    raw = json.dumps(doc).encode()
    csv = archive._esb_table(raw, DAY)
    stocks = {"1260": {"name": "公司", "volume": 1000, "low": 19, "high": 20}}
    result = archive.parse_esb_shares(csv, DAY, stocks, {})
    assert result["1260"]["456m"][1:] == [1000, 0]
    assert result["1260"]["456M"][1:] == [0, 1000]
    with pytest.raises(ValueError):
        archive._esb_table(raw, PREV)
    for changes in [
        {"totalCount": 1},
        {"date": "115/12/23"},
        {"fields": sheet["fields"][::-1]},
        {"data": [None, None]},
    ]:
        bad = {**doc, "tables": [{**sheet, **changes}, outside]}
        with pytest.raises(ValueError):
            archive._esb_table(json.dumps(bad).encode(), DAY)
    stocks["1260"]["volume"] += 1
    with pytest.raises(ValueError, match="VOLUME_MISMATCH"):
        archive.parse_esb_shares(csv, DAY, stocks, {})
