"""Period and unit integrity from a T21 CSV to a local screening decision."""
import csv
from datetime import date
from io import BytesIO, StringIO
import json
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest

import main
from core import exchange_quotes, market_data_sync as sync, revenue_archive as archive
from core.db_helper import db_session
from core.revenue_engine import RevenueEngine
from core.revenue_history import local_history


def csv_file(*rows, fields=archive.FIELDS):
    stream = StringIO(newline="")
    csv.writer(stream, quoting=csv.QUOTE_ALL).writerows([fields, *rows])
    return stream.getvalue().encode("utf-8-sig")


def issuer(code="2330", ym="115/11", revenue="1250", prior="1000", annual="500", mom="25", yoy="150"):
    return ["115/12/27", ym, code, "樣本", "半導體業", revenue, prior, annual, mom, yoy, "", "", "", "一行,\n兩行"]


@pytest.fixture(autouse=True)
def small(monkeypatch):
    for name in ("QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(archive, "MIN_ISSUERS", 1)
    monkeypatch.setattr(archive, "market_today", lambda: date(2026, 12, 27))
    monkeypatch.setattr(archive.time, "sleep", lambda *a: None)
    monkeypatch.setattr(archive.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("network"))


def test_units_and_zero_or_negative_bases_survive_an_explicit_dated_read():
    sample = csv_file(issuer(), issuer("6488", revenue="-80", prior="-100", annual="0", mom="20", yoy=""),
                      issuer("2317", revenue="0", prior="0", annual="200", mom="", yoy="-100"))
    data = archive.parse_report(sample, "2026-11")
    assert data["2330"] == {"code": "2330", "name": "樣本", "industry": "半導體業", "exported": "2026-12-27",
                            "ym": "2026-11", "revenue": 1.25, "mom": 25., "yoy": 150.}
    assert data["6488"]["revenue"] == -.08 and data["6488"]["mom"] == 20 and data["6488"]["yoy"] is None
    assert data["2317"]["revenue"] == 0 and data["2317"]["mom"] is None and data["2317"]["yoy"] == -100


@pytest.mark.parametrize("bad", [
    b"", b"page unavailable\n", csv_file() + b'"broken\n', csv_file(issuer())[:-1], csv_file(),
    csv_file(issuer()[:-1]), csv_file(issuer(), issuer()), csv_file(issuer(), fields=archive.FIELDS[::-1]),
    csv_file(issuer("=2330")), csv_file(issuer(ym="115/12")), csv_file(issuer(ym="1/115/11")),
    csv_file(issuer(prior="0")), csv_file(issuer(annual="550")), csv_file(issuer(yoy="NaN")),
    csv_file(issuer(mom="")), csv_file(issuer(revenue="2.3")), csv_file(issuer(revenue="")),
    csv_file(["115/11/30", *issuer()[1:]]), csv_file(["", *issuer()[1:]]),
])
def test_any_malformed_statement_invalidates_the_batch(bad):
    with pytest.raises((ValueError, csv.Error)):
        archive.parse_report(bad, "2026-11")


def test_first_missing_market_cannot_be_promoted_by_a_plausible_prefix(monkeypatch):
    monkeypatch.setattr(archive, "MIN_ISSUERS", 2)
    with pytest.raises(ValueError, match="SHORT_REPORT"):
        archive.parse_report(csv_file(issuer()), "2026-11")


def test_months_are_selected_by_filing_deadline_and_round_trip_the_public_form(monkeypatch):
    requests, delays = [], []
    monkeypatch.setattr(archive.time, "sleep", delays.append)

    def download(request, timeout):
        body = parse_qs(request.data.decode())
        name = body["fileName"][0]
        board = body["filePath"][0].split("/")[2]
        assert request.full_url == archive.URL and request.get_method() == "POST" and timeout <= 40
        assert body["step"] == ["9"] and body["functionName"] == ["show_file2"]
        requests.append((board, name))
        year, month = name[:-4].split("_")[1:]
        response = BytesIO(csv_file(issuer("2330" if board == "sii" else "6488", f"{year}/{month}")))
        response.status = 200
        return response
    monkeypatch.setattr(archive.urllib.request, "urlopen", download)
    rows, n, m = archive.fetch_months("2026-02-09", 2)
    assert n == m == 2 and len(rows) == 4 and min(delays) >= 2
    assert requests == [(b, f"t21sc03_114_{i}.csv") for i in (12, 11) for b in ("sii", "otc")]
    assert archive.fetch_months("2026-02-10", 1)[0][0]["ym"] == "2026-01"
    assert requests[-1] == ("otc", "t21sc03_115_1.csv")


@pytest.mark.parametrize("flag", ["QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"])
def test_no_download_for_offline_or_historical_workspace(flag, monkeypatch):
    monkeypatch.setenv(flag, "1")
    with pytest.raises(ValueError, match="OFFLINE"):
        archive.fetch_months("2026-12-24", 3)


@pytest.mark.parametrize("day,months", [
    ("2026-12-28", 1), ("2026-12-24", 0), ("2026-12-24", True),
    ("2026-12-24", 25), ("20261224", 2), ("invalid", 2),
])
def test_bad_cutoff_or_size_fails_before_network(day, months):
    with pytest.raises(ValueError):
        archive.fetch_months(day, months)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "DATA_DIR", str(tmp_path))
    db = tmp_path / "institutional.db"
    service = sync.MarketDataSync(str(db), str(tmp_path / "other.db"))
    monkeypatch.setattr(sync, "MarketDataSync", lambda: service)
    monkeypatch.setattr(exchange_quotes, "quote_day", lambda d: d or "2026-12-24")
    return service


def cli(**kwargs):
    main.cmd_sync(SimpleNamespace(**{"type": "revenue", "months": 2, "date": None, **kwargs}))


@pytest.mark.parametrize("failure", ["network", "duplicate", "wrong_period"])
def test_partial_or_overlapping_reports_do_not_modify_the_earlier_data(
        workspace, failure, tmp_path, monkeypatch, capsys):
    def fetch(board, period):
        if board == "otc" and period == "2026-10":
            if failure == "network":
                raise OSError("source unavailable")
            if failure == "duplicate":
                return csv_file(issuer("2330", "115/10"))
            return csv_file(issuer("6488", "115/11"))
        return csv_file(issuer("2330" if board == "sii" else "6488", "115/" + period[-2:]))
    monkeypatch.setattr(archive, "_fetch", fetch)
    path = tmp_path / "revenue_monthly.json"
    path.write_text('{"2330": []}')
    with db_session(workspace.db_path) as db:
        db.execute("INSERT INTO monthly_revenue VALUES ('2330','2026-10',8.1,1,2)")
    with pytest.raises(SystemExit) as failed:
        cli()
    stdout = capsys.readouterr().out
    assert failed.value.code == 1 and "2026-10" in stdout and "[OK]" not in stdout
    assert path.read_text() == '{"2330": []}'
    with db_session(workspace.db_path, readonly=True) as db:
        assert db.execute("SELECT * FROM monthly_revenue").fetchall() == [("2330", "2026-10", 8.1, 1, 2)]


@pytest.mark.parametrize("bad", [dict(months=25), dict(months=0), dict(codes="2330"), dict(limit=1)])
def test_cli_rejects_a_partial_market_before_connecting(bad):
    with pytest.raises(SystemExit) as failed:
        cli(**bad)
    assert failed.value.code == 2


def test_cli_adds_historical_inputs_and_respects_the_earlier_cutoff(workspace, tmp_path, monkeypatch, capsys):
    def fetch(board, period):
        code = "2330" if board == "sii" else "6488"
        if period == "2026-10":
            return csv_file(issuer(code, "115/10", "1000", "800", "800", "25", "25"))
        assert period == "2026-11"
        return csv_file(issuer(code))

    monkeypatch.setattr(archive, "_fetch", fetch)
    for _ in range(2):
        cli(date="2026-12-24")
        out = capsys.readouterr().out
        assert "入庫 4 筆" in out and "修訂" in out
    data = json.loads((tmp_path / "revenue_monthly.json").read_text())
    assert len(data["2330"]) == len(data["6488"]) == 2
    assert local_history("2330", tmp_path, as_of="2026-12-09")[0]["ym"] == "2026-10"
    engine = RevenueEngine(str(tmp_path))
    monkeypatch.setattr(engine, "fetch_revenue_series", lambda code: local_history(code, tmp_path, as_of="2026-12-24"))
    assert engine.analyze_revenue("2330", as_of_date="2026-12-09").score is None
    result = engine.analyze_revenue("2330", as_of_date="2026-12-10")
    assert result.alpha_rev == 125. and result.score is not None


def test_offline_revenue_never_attempts_a_fallback_or_looks_for_a_token(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.setattr(RevenueEngine, "_get_token", lambda *a: pytest.fail("looked for a token"))
    assert RevenueEngine(str(tmp_path)).fetch_revenue_series("2330") == []


def test_invalid_target_never_starts_download(monkeypatch):
    def bad_day(*args):
        raise ValueError("SESSION_NOT_CLOSED")
    monkeypatch.setattr(exchange_quotes, "quote_day", bad_day)
    with pytest.raises(SystemExit) as failed:
        cli(date="2026-12-28")
    assert failed.value.code == 2
