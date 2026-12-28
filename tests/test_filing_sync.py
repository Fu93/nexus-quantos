"""Public filing downloads must agree across the CLI, cache and freshness checks."""
import json
from types import SimpleNamespace

import pytest

from core import daily_data_chain as chain
from core import market_data_sync as sync
from core.db_helper import db_session


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "DATA_DIR", str(tmp_path))
    service = sync.MarketDataSync(str(tmp_path / "reports.db"), str(tmp_path / "market.db"))
    monkeypatch.setattr(sync, "MarketDataSync", lambda: service)
    monkeypatch.setattr(service, "_tracked_codes", lambda: {"2330": ".TW", "6488": ".TWO"})
    return service


def payload(otc):
    code = "6488" if otc else "2330"
    return {"公司代號": code, "SecuritiesCompanyCode": code, "年度": "115", "Year": "2026",
            "季別": "03", "基本每股盈餘（元）": "0.00", "基本每股盈餘": "(1.50)",
            "資料年月": "2026/11" if otc else "11511", "營業收入-當月營收": "0" if otc else "1,500"}


def cli(topic, **kwargs):
    from main import cmd_sync
    cmd_sync(SimpleNamespace(type=topic, date=None, **kwargs))


@pytest.mark.parametrize("topic,table", [("eps", "eps_quarterly"), ("revenue", "monthly_revenue")])
@pytest.mark.parametrize("down,error", [
    ("both", "BOTH_SOURCES_EMPTY"), ("otc", "TPEX_EMPTY"), ("listed", "TWSE_EMPTY"),
    ("repeat", "DUPLICATE"), ("error", "connection lost"),
])
def test_failed_report_preserves_database_and_cache(topic, table, down, error, source, tmp_path, monkeypatch, capsys):
    def response(url, tpex=False):
        if down == "error":
            raise OSError("connection lost")
        if down == "both" or down == ("otc" if tpex else "listed"):
            return None
        return [payload(tpex)] * (2 if down == "repeat" else 1)

    path = tmp_path / f"{topic}_monthly.json"
    path.write_bytes(b"{}")
    monkeypatch.setattr(sync, "_http_json", response)
    with pytest.raises(SystemExit) as failed:
        cli(topic)
    output = capsys.readouterr().out
    assert failed.value.code == 1 and error in output and "[OK]" not in output and "[完成]" not in output
    with db_session(source.db_path) as db:
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert path.read_bytes() == b"{}"


@pytest.mark.parametrize("topic,task,period", [
    ("eps", "official_eps", "2026Q3"), ("revenue", "monthly_revenue", "2026-11"),
])
@pytest.mark.parametrize("broken", ["write", "syntax", "structure", "issuer"])
def test_db_only_write_is_never_called_fresh(topic, task, period, broken, source, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sync, "_http_json", lambda url, tpex=False: [payload(tpex)])
    path = tmp_path / f"{topic}_monthly.json"
    original = {"write": b"{}", "syntax": b"{", "structure": b"[]", "issuer": b'{"6488":{}}'}[broken]
    path.write_bytes(original)
    write = sync._atomic_write_json
    if broken == "write":
        monkeypatch.setattr(sync, "_atomic_write_json", lambda *a, **kw: False)

    with pytest.raises(SystemExit) as failed:
        cli(topic)
    output = capsys.readouterr().out
    assert failed.value.code == 1 and "PROJECTION_WRITE_FAILED" in output and "[OK]" not in output
    run = chain._sync_eps if topic == "eps" else chain._sync_monthly_revenue
    report = run(source, period)
    assert report["latest"] == period and report["status"] == "error" and report["last_sync"] is None
    for name in ("sync_institutional_chips", "sync_daily_quotes", "sync_dividends"):
        monkeypatch.setattr(source, name, lambda **kw: {})
    assert source.auto_sync_if_needed()[task] == -1
    assert not chain._last_sync(source.db_path, task)
    assert path.read_bytes() == original
    path.write_bytes(b"{}")
    monkeypatch.setattr(sync, "_atomic_write_json", write)
    assert source.auto_sync_if_needed()[task] == 2
    assert chain._last_sync(source.db_path, task)
    assert source.auto_sync_if_needed()[task] == 0
    capsys.readouterr()
    cli(topic)
    output = capsys.readouterr().out
    assert period in output and "[OK]" in output and "入庫 2 筆" in output
    values = json.loads(path.read_text(encoding="utf-8"))
    if topic == "eps":
        assert values == {"2330": [[period, 0]], "6488": [[period, -2]]}
    else:
        assert values["6488"] == [{"ym": period, "revenue": 0}]
        assert values["2330"] == [{"ym": period, "revenue": 1.5}]


def test_malformed_revenue_cannot_become_a_real_code_month_or_amount(source, monkeypatch):
    junk = [None, "unexpected", {}, {"公司代號": "x2330"}, {"資料年月": "11513"},
            {"資料年月": "1151105"}, {"資料年月": "116-0"}, {"營業收入-當月營收": "10?"}]
    rows = [payload(False) | row if isinstance(row, dict) else row for row in junk]
    monkeypatch.setattr(sync, "_http_json", lambda url, tpex=False: rows if not tpex else [])
    items, n, other = source._fetch_revenue_rows()
    assert (n, other) == (1, 0) and items[0]["revenue"] == 1.5
