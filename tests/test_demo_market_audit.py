"""Point-in-time notes and reruns for the 12-symbol public example."""
from decimal import Decimal
import json
from pathlib import Path

import pytest

from scripts import audit_demo_bars as audit


def stock_report():
    return {
        "date": "20251101", "stat": "OK", "title": "114年11月 0052 富邦科技 各日成交資訊",
        "fields": "日期 成交股數 成交金額 開盤價 最高價 最低價 收盤價 漲跌價差 成交筆數 註記".split(),
        "total": 2,
        "data": [
            ["114/11/17", "4,415,657", "1", "250.35", "252.05", "249.00", "249.00", "0.5", "123", ""],
            ["114/11/18", "12,055,630", "1", "247.85", "247.95", "243.20", "245.30", "-3.7", "321", ""],
        ],
    }


def test_two_early_conversions_are_the_only_expected_mismatches():
    sample = [r for r in audit.archive()["0052"] if r["date"] in ("2025-11-17", "2025-11-18")]
    observations = audit.parse_month(stock_report(), "0052", "202511")
    assert observations["2025-11-17"][-1] == 4415657
    report = audit.compare({"0052": sample}, {"0052": observations})
    assert report["bars"] == report["volume_differences"] == report["volume_difference_over_10pct"] == 2
    with pytest.raises(ValueError, match="changed"):
        audit.compare({"0052": sample[:1]}, {"0052": observations})
    sample[0]["close"] = "36"
    with pytest.raises(ValueError, match="Unexplained"):
        audit.compare({"0052": sample}, {"0052": observations})
    with pytest.raises(ValueError, match="Missing"):
        audit.compare({"0052": sample}, {"0052": {}})


@pytest.mark.parametrize("wrong", ["symbol", "month", "date", "row", "unit", "duplicate", "missing",
                                  "range", "nan", "fractional", "zero", "commas"])
def test_wrong_months_units_and_observations_are_refused(wrong):
    report = stock_report()
    if wrong == "symbol":
        report["title"] = "114年11月 00520 other"
    elif wrong == "month":
        report["date"] = "20251201"
    elif wrong == "date":
        report["data"][0][0] = "114/10/17"
    elif wrong == "row":
        report["data"][0].pop()
    elif wrong == "unit":
        report["fields"][1] = "成交張數"
    elif wrong == "duplicate":
        report["data"][0][0] = "114/11/18"
    elif wrong == "missing":
        report["data"].pop()
    elif wrong == "range":
        report["data"][1][4] = "232"
    else:
        report["data"][1][1] = {"nan": "NaN", "fractional": "100.3", "zero": "0", "commas": "2,34"}[wrong]
    with pytest.raises(ValueError):
        audit.parse_month(report, "0052", "202511")


def test_reuse_only_validated_files_and_never_fetch_implicitly(monkeypatch, tmp_path):
    sample = {"0052": [{"date": "2025-11-17"}]}
    monkeypatch.setattr(audit, "urlopen", lambda *a, **kw: pytest.fail("unexpected request"))
    with pytest.raises(ValueError, match="Missing"):
        audit.reports(tmp_path, sample)
    with pytest.raises(ValueError, match="disabled"):
        audit.reports(tmp_path, sample, True)
    with pytest.raises(ValueError, match="outside"):
        audit.reports(audit.demo.REPO_ROOT, sample)
    file = tmp_path / "0052_202511.json"
    file.write_text(json.dumps(stock_report()), encoding="utf-8")
    assert audit.reports(tmp_path, sample)["0052"]["2025-11-17"][0] == Decimal("250.35")
    file.write_text("{}")
    with pytest.raises(ValueError, match="Invalid monthly"):
        audit.reports(tmp_path, sample)


def test_corrected_ledger_matches_the_table_and_both_readmes():
    docs = Path(__file__).resolve().parents[1]
    bundle = (docs / "docs/site/case.js").read_text(encoding="utf-8")
    run = json.loads(bundle.split("window.QUANTOS_CASE = ", 1)[1].strip().removesuffix(";"))["run"]
    assert tuple(run[k] for k in ("candidates", "entries", "exits", "charges", "net")) == audit.EXPECTED["published"]
    article = (docs / "docs/DEMO_DATA.md").read_text(encoding="utf-8")
    page = (docs / "docs/site/index.html").read_text(encoding="utf-8")
    for label, (candidates, entries, exits, cost, net) in audit.EXPECTED.items():
        assert f"<td>{entries}</td><td>{net:,.2f}</td>" in page
        assert f"| {candidates} | {entries} | {exits} | {cost:,.2f} | {net:,.2f} |" in article.replace("**", "")
    for language in ("README.md", "README.zh-TW.md"):
        source = (docs / language).read_text(encoding="utf-8")
        assert "](docs/DEMO_DATA.md#replay-inputs-and-execution-assumptions)" in source
        assert "## Replay inputs and execution assumptions" in article
        assert f"{run['net']:,.2f}" in source and f"{run['charges']:,.2f}" in source
