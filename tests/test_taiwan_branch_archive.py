"""Keep name-only public snapshots out of rank-based signals and off remote routes."""

import hashlib
import json
import zipfile

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from api.routers import market
from core import taiwan_board as board
from core import taiwan_branch_archive as archive
from core import taiwan_history as history

DAY = "2026-12-24"
PREV = "2026-12-23"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANTOS_MARKET_DIR", str(tmp_path))
    monkeypatch.setattr(board, "FROZEN_DEMO", False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.setattr(archive, "quote_day", lambda: DAY)
    source = tmp_path / "src.zip"
    with zipfile.ZipFile(source, "w") as z:
        z.writestr(
            archive.PREFIX + "index.csv", "日期,檔數\n2026/12/24,2\n2026/12/23,1\n"
        )
        z.writestr(
            archive.PREFIX + "2026/1223/23.csv", "代號,分點,買進,賣出\n2308,東,1,2\n"
        )
        z.writestr(
            archive.PREFIX + "2026/1224/23.csv",
            "代號,分點,買進,賣出\n2330,北,10,5\n2330,南,5,10\n2308,東,8,2\n",
        )
    with zipfile.ZipFile(tmp_path / "history-v1.zip", "w") as z:
        z.writestr("days", json.dumps({"regular": [DAY, PREV]}))
        z.writestr(
            "2330",
            json.dumps(
                {
                    DAY: ["TSE", 1, 1, 1, 1, 15100, 15100, None],
                    PREV: ["OTC", 1, 1, 1, 1, 100, 100, None],
                }
            ),
        )
    monkeypatch.setattr(
        archive, "SHA256", hashlib.sha256(source.read_bytes()).hexdigest()
    )
    return source


def test_publication_requires_pinned_archive_and_atomic_generation(setup, monkeypatch):
    out = setup.parent / archive.INDEX
    out.write_bytes(b"prior")
    with pytest.raises(ValueError, match="OFFLINE"):
        archive.import_archive()
    monkeypatch.setattr(archive, "SHA256", "bad-digest")
    with pytest.raises(ValueError, match="UNVERIFIED"):
        archive.import_archive(setup)
    assert out.read_bytes() == b"prior"


def test_branch_lots_bind_to_priced_venue_day_and_never_replace_rankings(
    setup, monkeypatch
):
    with (
        zipfile.ZipFile(setup) as src,
        zipfile.ZipFile(setup.parent / "history-v1.zip") as prices,
        zipfile.ZipFile(setup.parent / archive.INDEX, "w") as out,
    ):
        stats = archive._pack(src, prices, out, [DAY], None)
    assert stats == {"source": 2, "noPrice": 1, "saved": 1}
    bar = {"date": DAY, "board": "TSE", "price": 1, "volume": 15100}
    record = {"bars": [bar]}
    report = archive.reports("2330", record, set())
    assert report == [
        {"date": DAY, "board": "TSE", "rows": [["北", 10, 5], ["南", 5, 10]]}
    ]
    assert not archive.reports("2330", record, {DAY})
    assert not archive.reports("2308", record, set())
    for changes in (
        {"board": "OTC"},
        {"price": None},
        {"volume": 15999},
        {"date": PREV},
    ):
        assert not archive.reports("2330", {"bars": [{**bar, **changes}]}, set())
    assert archive.reports("2330", {"previous": [bar]}, set()) == report
    monkeypatch.setattr(archive, "quote_day", lambda: PREV)
    assert not archive.reports("2330", record, set())


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [["A", 0, 0]],
        [["A", False, 1]],
        [["A", 1, -1]],
        [["A", 4, 0], ["A", 0, 4]],
        [["A", 21, 0]],
        [["A", 0, 21]],
        [[str(i), 1, 0] for i in range(16)],
        [["\t", 1, 0]],
    ],
)
def test_invalid_lots_rejected(rows):
    assert not archive._valid(rows, 20000)


def test_file_depth_and_prefix_are_checked(setup):
    file = archive.PREFIX + "2026/1224/23.csv"
    with zipfile.ZipFile(setup) as src, pytest.raises(ValueError, match="COUNT"):
        archive._parse_day(src, [file], 3)
    with zipfile.ZipFile(setup, "a") as src:
        bad = file.replace("23.csv", "22.csv")
        src.writestr(bad, src.read(file))
        with pytest.raises(ValueError, match="IDENTITY"):
            archive._parse_day(src, [bad], 2)


def test_trends_no_network_or_market_splicing(setup, monkeypatch):
    rows = {"2330": {"board": "TSE"}}
    monkeypatch.setattr(
        market, "_taiwan_universe", lambda: ({"date": DAY}, None, [], rows)
    )
    assert market.taiwan_trends("2330")["series"]["2330"] == [None] * 19 + [1]
    for invalid in ("2330,2330", "0000", ",".join(str(n) for n in range(15))):
        with pytest.raises(HTTPException):
            market.taiwan_trends(invalid)
    monkeypatch.setattr(board, "FROZEN_DEMO", True)
    assert not history.trends({"2330": "TSE"}, DAY)


def test_name_archive_localhost_only(setup, monkeypatch):
    monkeypatch.setattr(
        market,
        "_taiwan_universe",
        lambda: ({"date": DAY}, None, [], {"2330": {"board": "TSE", "name": "A"}}),
    )
    monkeypatch.setattr(archive, "reports", lambda *a: [{"date": DAY}])

    def request(ip):
        return Request(
            {
                "type": "http",
                "client": (ip, 1234),
                "scheme": "http",
                "path": "/",
                "headers": [(b"host", b"localhost")],
            }
        )

    assert "archivedBranches" not in market.taiwan_history(
        "2330", 1, request("192.0.2.1")
    )
    assert market.taiwan_history("2330", 1, request("127.0.0.1"))[
        "archivedBranches"
    ] == [{"date": DAY}]


def test_verified_local_import_can_be_cancelled_without_losing_existing_file(setup):
    from threading import Event

    path = setup.parent / archive.INDEX
    stats = archive.import_archive(setup)
    assert stats["saved"] == 1
    prior = path.read_bytes()
    stop = Event()
    with pytest.raises(InterruptedError):
        archive.import_archive(setup, progress=lambda *_: stop.set(), stop=stop)
    assert prior == path.read_bytes()


def test_download_job_for_archive_reports_separate_counts(setup, monkeypatch):
    from core import taiwan_coverage

    monkeypatch.delenv("QUANTOS_OFFLINE")

    def run(*, progress, stop):
        assert not stop.is_set()
        progress(1, DAY, 750)
        return {"saved": 750}

    monkeypatch.setattr(archive, "import_archive", run)
    jobs = taiwan_coverage.Downloads()
    jobs.state = {
        "kind": "branch-archive",
        "status": "running",
        "done": 0,
        "total": 0,
        "failed": 0,
    }
    jobs._run("branch-archive", board.root())
    result = jobs.read()
    assert result["status"] == "complete" and result["archived"] == 750
    assert result["done"] == result["total"] == 1


def test_only_gaps_skip_matched_volume_and_venue(setup, monkeypatch):
    from core import taiwan_branches as branches

    archive.import_archive(setup)
    monkeypatch.delenv("QUANTOS_OFFLINE")
    monkeypatch.setattr(branches, "quote_day", lambda: DAY)
    row = {"board": "TSE", "price": 1, "volume": 15100, "amount": 15100}
    monkeypatch.setattr(branches, "session", lambda day: {"items": {"2330": row}})
    result = branches.sync_market(
        DAY, 1, symbols=["2330"], db_path=setup.parent / "db", gaps_only=True
    )
    assert result["archived"] == 1 and result["saved"] == result["failed"] == 0
    row["volume"] = 15101
    assert archive.covered(DAY, {"2330": row}) == set()
