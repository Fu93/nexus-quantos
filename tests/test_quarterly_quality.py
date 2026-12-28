"""Verify the issuer, period and ownership basis before quarterly data enters a score."""
from copy import deepcopy
from datetime import date
import json
from types import SimpleNamespace

import pytest

import main
from core import exchange_quotes, market_time, mops_fundamentals as m
from core.decision_policy import dated_quarter_series

DAY = "2026-12-24"


def table(kind, quarter=3, report="C", code="2317"):
    end = f"115年{quarter*3:02d}月{(31,30,30,31)[quarter-1]}日"
    label = end if kind == "balance" else "115年01月01日至" + end
    records = {
        "balance": [
            ("資產總額", "1,000"), ("流動資產合計", "340"), ("流動負債合計", "170"),
            ("長期借款", 40 - quarter), ("普通股股本", "50"), ("權益總額", 700),
            ("歸屬於母公司業主之權益合計", 500),
        ],
        "income": [
            ("營業收入合計", quarter * 200), ("營業毛利（毛損）", quarter * 120),
            ("營業毛利（毛損）淨額", quarter * 115), ("本期淨利（淨損）", quarter * 25),
            ("母公司業主（淨利∕損）", quarter * 18),
        ],
        "cashflow": [("營業活動之淨現金流入（流出）", quarter * 30)],
    }
    rows = "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in records[kind])
    return (f'<a href="?step=1&CO_ID={code}&SYEAR=2026&SSEASON={quarter}&REPORT_ID={report}">XBRL</a>'
            f"<table class='hasBorder'><tr><th>民國115年第{quarter}季</tr>"
            "<tr><th>單位：新台幣仟元</tr>"
            f"<tr><th>會計項目</th><th>{label}</th></tr><tr><td></td><th>金額</th></tr>"
            f"{rows}</table>")


@pytest.fixture
def staged(monkeypatch, tmp_path):
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    monkeypatch.setattr(m, "ROE_PATH", str(tmp_path / "roe_monthly.json"))
    monkeypatch.setattr(m, "FS_PATH", str(tmp_path / "piotroski_monthly.json"))
    monkeypatch.setattr(exchange_quotes, "quote_day", lambda d: d or DAY)
    monkeypatch.setattr(market_time, "market_today", lambda: date.fromisoformat(DAY))
    monkeypatch.setattr(m.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("live request"))
    monkeypatch.setattr(m.time, "sleep", lambda *a: None)

    def fetch(code, board, y, q, kind, **kw):
        assert (code, board, y) == ("2317", "sii", 2026)
        return m._verified_statement(table(kind, q), code, y, q, kind)

    monkeypatch.setattr(m, "_fetch_rows", fetch)
    return tmp_path


@pytest.mark.parametrize("old,new", [
    ("CO_ID=2317", "CO_ID=2330"), ("SSEASON=3", "SSEASON=2"), ("SYEAR=2026", "SYEAR=2025"),
    ("民國115年第3季", "民國115年第2季"), ("新台幣仟元", "新台幣元"),
    ("115年01月01日", "115年07月01日"), ("115年09月30日", "115年06月30日"),
    ("會計項目", "其他"), ("REPORT_ID=C", "REPORT_ID=Z"),
])
def test_misidentified_statements_never_supply_current_amounts(old, new):
    doc = table("income")
    assert m._verified_statement(doc, "2317", 2026, 3, "income")
    assert not m._verified_statement(doc.replace(old, new), "2317", 2026, 3, "income")


@pytest.mark.parametrize("value", ["1,00", "(−3)", "(-4)", "NaN", "inf", "", "--", True, "5%"])
def test_non_amounts_are_missing(value):
    assert m._num(value) is None
    assert m._num(0) == 0 and m._num("(1,209)") == -1209


def test_wrong_scope_missing_amount_columns_and_unknown_issuers_abort(staged, monkeypatch):
    def fetch(code, board, year, q, kind, **kw):
        return m._verified_statement(table(kind, q, "A" if kind == "cashflow" else "C"),
                                     code, year, q, kind)
    monkeypatch.setattr(m, "_fetch_rows", fetch)
    assert m.fetch_quarter("2317", 2026, 3) is None
    assert m.fetch_quarter("0050", 2026, 3) is None
    assert m.fetch_quarter("9999", 2026, 3) is None
    assert m._board("6488") == "otc"
    doc = table("balance").replace("<th>金額</th>", "<th>%</th>")
    assert not m._parse_statement(m._table_rows(doc), 2026, "balance")


def test_consolidated_profit_for_fscore_and_parent_profit_for_roe(staged):
    reports = [m.fetch_quarter("2317", 2026, q) for q in (1, 2, 3)]
    single = m._derive_single_quarters(reports)
    assert single[2]["income"] == {"net_income": 25, "parent_profit": 18, "gross_profit": 120, "revenue": 200}
    assert single[2]["cashflow"]["operating_cash_flow"] == 30
    roe, scores = m.build_records(reports)
    assert roe == [("2026-08", 14.4), ("2026-11", 14.4)]  # 18 / 500 x 4, not 25 / 500 x 4.
    assert scores == [("2026-08", 5), ("2026-11", 5)]
    assert not m.build_records([reports[0], reports[-1]])[0]
    with pytest.raises(ValueError, match="DUPLICATE"):
        m.build_records(reports + [reports[0]])
    broken = deepcopy(reports)
    del broken[1]["income"]["parent_profit"]
    assert m.build_records(broken) == ([], scores)
    broken = deepcopy(reports)
    broken[1]["balance"]["equity_basis"] = "total"
    assert not m.build_records(broken)[0]
    del reports[2]["balance"]["long_term_borrowings"]
    assert m.build_records(reports) == (roe, scores[:1])


@pytest.mark.parametrize("day,last", [
    ("2026-02-28", (2025, 3)), ("2026-03-30", (2025, 3)), ("2026-03-31", (2025, 4)),
    ("2026-05-14", (2025, 4)), ("2026-05-15", (2026, 1)), ("2026-08-14", (2026, 2)),
    ("2026-11-13", (2026, 2)), ("2026-11-14", (2026, 3)),
])
def test_period_selection_includes_the_ytd_predecessor_at_actual_cutoffs(day, last):
    periods = m.recent_periods(date.fromisoformat(day))
    assert periods[-1] == last
    indices = [year * 4 + season for year, season in periods]
    assert indices == list(range(indices[0], indices[-1] + 1))
    assert len(periods) == (3 if last[1] == 3 else 4)


def cli(**args):
    main.cmd_sync(SimpleNamespace(**{"type": "quality", "codes": "2317", "limit": None, "date": None, **args}))


def test_cli_merge_is_idempotent_and_cannot_change_a_preexisting_period(staged, capsys):
    cli()
    assert "14.400%" in capsys.readouterr().out
    r, f = staged / "roe_monthly.json", staged / "piotroski_monthly.json"
    assert dated_quarter_series(json.loads(r.read_text())["2317"], DAY)[-1] == ((2026, 3), 14.4)
    assert dated_quarter_series(json.loads(f.read_text())["2317"], DAY, fscore=True)[-1] == ((2026, 3), 5)
    before = r.stat().st_mtime_ns, f.stat().st_mtime_ns
    cli()
    assert before == (r.stat().st_mtime_ns, f.stat().st_mtime_ns)
    r.write_text("{}")
    f.write_text('{"2317":[["2026-11", 7]]}')
    with pytest.raises(SystemExit) as failed:
        cli()
    assert failed.value.code == 1 and "不一致" in capsys.readouterr().err
    assert r.read_text() == "{}" and json.loads(f.read_text())["2317"][0][1] == 7


@pytest.mark.parametrize("damaged", ["{", "[]", '{"2317":"abc"}', '{"2317":[["2026-11", 5],["2026-11", 7]]}'])
def test_damaged_cache_is_never_replaced_with_a_partial_history(staged, damaged):
    f = staged / "piotroski_monthly.json"
    f.write_text(damaged)
    with pytest.raises(ValueError):
        m.sync_quality("2317", DAY, progress=lambda *a: None)
    assert not (staged / "roe_monthly.json").exists() and f.read_text() == damaged


@pytest.mark.parametrize("bad", [{"codes": None}, {"codes": "0050"}, {"limit": 1}, {"months": 3}])
def test_invalid_cli_options_fail_without_io(bad, monkeypatch):
    monkeypatch.setattr(m, "sync_quality", lambda *a, **kw: pytest.fail("should not download"))
    with pytest.raises(SystemExit) as error:
        cli(**bad)
    assert error.value.code == 2


def test_offline_and_missing_quarter_are_never_advertised_as_success(staged, monkeypatch):
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    with pytest.raises(ValueError, match="OFFLINE"):
        m.sync_quality("2317", DAY)
    monkeypatch.delenv("QUANTOS_OFFLINE")
    with pytest.raises(ValueError, match="INVALID_CUTOFF"):
        m.sync_quality("2317", "2026-12-25")
    monkeypatch.setattr(m, "_fetch_rows", lambda *a, **k: None)
    with pytest.raises(ValueError, match="Q1"):
        m.sync_quality("2317", DAY)
    assert not any(staged.glob("*.json"))


def test_import_retains_only_a_reproducible_three_quarter_comparison(staged):
    from core.quarterly_quality import verified_details

    m.sync_quality("2317", DAY)
    path = staged / "quality_filings" / "2317" / "2026Q3.json"
    stamp = path.stat().st_mtime_ns
    m.sync_quality("2317", DAY)
    assert path.stat().st_mtime_ns == stamp
    assert m.quarterly_inputs(staged, "2317", "2026-11-13") is None
    assert m.quarterly_inputs(staged, "2330", DAY) is None
    rows = m.quarterly_inputs(staged, "2317", DAY)
    assert [x["cashflow"]["operating_cash_flow"] for x in rows] == [30, 30, 30]

    def check(values, **kw):
        args = dict(code="2317", as_of=DAY, roe=14.4, previous=14.4, fscore=5)
        return verified_details(values, **{**args, **kw})

    original = check(rows)
    assert original["unit"] == "TWD_THOUSANDS" and original["basis"] == "parent"
    assert original["profit"] == 18 and original["beginning"] == original["ending"] == 500
    tests = original["checks"]
    assert sum(item[2] for item in tests.values()) == 5 and len(tests) == 9
    assert tests["positive_ocf"] == [30, 0, True] and tests["accruals_quality"] == [30, 25, True]
    assert tests["no_dilution"] == [50, 50, True] and tests["higher_liquidity"] == [2, 2, False]
    assert tests["lower_leverage"] == [37, 38, True]
    for change in ({"code": "2330"}, {"as_of": "2026-11-13"}, {"fscore": 4},
                   {"previous": 14.41}, {"roe": None}, {"fscore": True}):
        assert check(rows, **change) is None
    for change in ({"code": "2330"}, {"scope": "B"}, {"source": "unknown"}, {"year": 2027},
                   {"season": True}, {"balance": {}}, {"income": None}, {"cashflow": {}}):
        assert check(rows[:-1] + [{**rows[-1], **change}]) is None
    assert check(rows[:2]) is None
    rows[0]["balance"]["equity"] = 700
    assert check(rows) is None


def test_changed_issuer_units_or_filing_never_overwrites_or_leaks_into_a_card(staged):
    m.sync_quality("2317", DAY)
    path = staged / "quality_filings" / "2317" / "2026Q3.json"
    original = json.loads(path.read_text())
    changed = deepcopy(original)
    changed["quarters"][1]["code"] = "2330"
    for value in ({**original, "unit": "TWD"}, changed, {"quarters": "bad"}):
        path.write_text(json.dumps(value))
        assert m.quarterly_inputs(staged, "2317", DAY) is None
        with pytest.raises(ValueError, match="不一致"):
            m.sync_quality("2317", DAY)
        assert json.loads(path.read_text()) == value
    original["quarters"][0]["private_notes"] = "must never reach the browser"
    path.write_text(json.dumps(original))
    rows = m.quarterly_inputs(staged, "2317", DAY)
    assert rows and "private_notes" not in json.dumps(rows)


def test_local_statement_check_is_read_only_and_does_not_fall_back_to_provider(staged, monkeypatch):
    from core import mops_fundamentals as source
    assert source.local_quality(staged, ["2317"], DAY) == {}
    source.sync_quality("2317", DAY)
    monkeypatch.setattr(source, "_fetch_rows", lambda *a, **kw: pytest.fail("network"))
    original = {p: p.read_bytes() for p in staged.rglob("*.json")}
    result = source.local_quality(staged, ["2317", "2330"], DAY)
    assert result == {"2317": {"roe": 14.4, "checks": 5}}
    expanded = source.local_quality(staged, ["2317", "2330"], DAY, include_details=True)
    details = expanded["2317"].pop("details")
    assert expanded == {"2317": {**result["2317"], "issuer": "2317", "period": "2026Q3",
                                 "as_of": DAY, "previous_roe": 14.4}}
    checks = details.pop("checks")
    assert details == {"source": "MOPS", "basis": "parent", "unit": "TWD_THOUSANDS",
                       "profit": 18, "beginning": 500, "ending": 500}
    assert len(checks) == 9 and sum(v[2] for v in checks.values()) == 5
    assert checks["no_dilution"] == [50, 50, True]
    assert checks["roa_improving"] == [0.025, 0.025, False]
    assert checks["accruals_quality"] == [30, 25, True]
    assert source.local_quality(staged, ["2317"], "2026-11-13") == {}
    assert {p: p.read_bytes() for p in staged.rglob("*.json")} == original
    for content in ('{"2317":[["2026-11",4]]}', "{", "[]"):
        (staged / "piotroski_monthly.json").write_text(content)
        assert source.local_quality(staged, ["2317"], DAY) == {}
        assert source.local_quality(staged, ["2317"], DAY, include_details=True) == {}
