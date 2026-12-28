"""The public, daily and cached statement paths must agree on what was measured."""
from datetime import date
import json

import pytest

from core import fundamentals_backfill as bulk, quarterly_quality as quality, valuation_tracker
from core.decision_policy import dated_quarter_series
from core.mops_fundamentals import merge_quality_file
from core.valuation_tracker import PiotroskiFScoreCalculator as calc
from pipelines import fetch_piotroski as scores, fetch_roe_finmind as returns

PARENT = "EquityAttributableToOwnersOfParent"
CASH = "CashFlowsFromOperatingActivities"


@pytest.fixture
def tables(monkeypatch):
    monkeypatch.setattr("core.market_time.market_today", lambda: date(2026, 12, 24))
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)

    def table(**fields):
        result = []
        for key, values in fields.items():
            for day, value in zip(("2026-03-31", "2026-06-30", "2026-09-30"), values, strict=True):
                result.append({"stock_id": "2317", "type": key, "date": day, "value": value})
        return list(reversed(result))

    return [
        table(IncomeAfterTaxes=[6, 8, 10], EquityAttributableToOwnersOfParent=[4, 5, 6],
              Revenue=[90, 100, 110], GrossProfit=[30, 40, 50]),
        table(Equity=[300, 350, 400], EquityAttributableToOwnersOfParent=[100, 150, 200],
              CurrentAssets=[50, 60, 70], CurrentLiabilities=[50, 50, 50], OrdinaryShare=[30, 30, 30],
              TotalAssets=[500, 510, 520], LongtermBorrowings=[1, 0, 0]),
        table(CashFlowsFromOperatingActivities=[40, 50, 47], NetCashInflowFromOperatingActivities=[40, 50, 47]),
    ]


def providers(monkeypatch, tables):
    def fake(name, code, *args, **kwargs):
        assert code == "2317"
        return dict(zip(("TaiwanStockFinancialStatements", "TaiwanStockBalanceSheet",
                         "TaiwanStockCashFlowsStatement"), tables, strict=True))[name]

    monkeypatch.setattr(bulk, "_finmind", fake)
    monkeypatch.setattr(returns, "_finmind", fake)
    monkeypatch.setattr(scores, "_finmind", fake)


def test_every_statement_path_uses_same_profit_and_single_quarter_cash(monkeypatch, tables):
    providers(monkeypatch, tables)
    roe, fs = bulk.build_series(*tables)
    assert roe == [("2026-08", 16.0), ("2026-11", 13.714)]
    assert fs == [("2026-08", 9), ("2026-11", 6)]
    assert returns.get_roe_series("2317") == roe
    assert scores.get_fscore("2317.TW", use_cache=False) == fs
    assert bulk.fetch_code("2317", pause=0)["roe"] == roe
    result = calc.calculate_from_statements(*tables)
    assert [(m, score) for m, score, _ in result] == fs
    for month, n, checks in result:
        assert len(checks) == 9 and sum(checks.values()) == n
    assert {k for k, passed in result[-1][2].items() if not passed} == {
        "positive_ocf", "accruals_quality", "lower_leverage"
    }
    rows = quality.from_finmind(*tables)
    assert [x["cashflow"]["operating_cash_flow"] for x in rows] == [40, 10, -3]


def test_do_not_mix_parent_and_group_or_infer_income(tables):
    fin, bal, _ = tables
    fin[:] = [r for r in fin if r["type"] != PARENT]
    assert bulk.build_series(*tables)[0] == []
    bal[:] = [r for r in bal if r["type"] != PARENT]
    assert bulk.build_series(*tables)[0] == [("2026-08", 9.846), ("2026-11", 10.667)]
    assert all(r.basis == "total" for r in quality.metrics(quality.from_finmind(*tables)))


@pytest.mark.parametrize("value", [None, True, "9", float("inf"), float("nan"), -1])
def test_invalid_liquidity_and_borrowings_do_not_become_zero(tables, value):
    next(r for r in tables[1] if r["type"] == "LongtermBorrowings" and r["date"] == "2026-06-30")["value"] = value
    assert bulk.build_series(*tables) == ([("2026-08", 16.0), ("2026-11", 13.714)], [])
    assert calc.calculate_from_statements(*tables) == []


@pytest.mark.parametrize("field", ["Revenue", "OrdinaryShare", "CurrentLiabilities", "TotalAssets"])
def test_zero_denominators_are_not_scorable(tables, field):
    next(r for data in tables for r in data if r["type"] == field and r["date"] == "2026-06-30")["value"] = 0
    assert not bulk.build_series(*tables)[1]


@pytest.mark.parametrize("bad", ["2026-05-31", "2026-06-29", "2025-12-31", "2026-06-30Z", "2027-06-30"])
def test_missing_quarter_is_never_bridged(tables, bad):
    for rows in tables:
        for r in rows:
            if r["date"] == "2026-06-30":
                r["date"] = bad
    roe, fs = bulk.build_series(*tables)
    assert not roe and not fs


def test_cash_alias_disagreement_does_not_depend_on_input_order(tables):
    next(r for r in tables[2] if r["type"] == CASH and r["date"] == "2026-06-30")["value"] = 500
    for _ in range(2):
        roe, scores = bulk.build_series(*tables)
        assert len(roe) == 2 and not scores
        tables[2].reverse()


def test_missing_ytd_predecessor_and_january_reset(tables):
    fin, bal, cf = tables
    cf[:] = [r for r in cf if r["date"] != "2026-06-30"]
    assert not bulk.build_series(*tables)[1]
    for data in tables:
        data.extend([{**e, "date": "2025-12-31"} for e in data if e["date"] == "2026-09-30"])
    rows = quality.from_finmind(fin, bal, cf)
    assert rows[0]["cashflow"]["operating_cash_flow"] is None
    assert rows[1]["cashflow"]["operating_cash_flow"] == 40
    assert quality.metrics(rows)[0].checks["positive_ocf"] is True


@pytest.mark.parametrize("other", ["2330", "", None])
def test_wrong_or_missing_network_issuer_cannot_be_scored(monkeypatch, tables, other):
    providers(monkeypatch, tables)
    tables[1][0]["stock_id"] = other
    assert not calc.calculate_from_statements(*tables)
    assert not bulk.fetch_code("2317", pause=0)["roe"]
    assert not scores.get_fscore("2317", use_cache=False)
    assert not returns.get_roe_series("2317")


@pytest.mark.parametrize(("day", "last"), [
    ("2026-01-01", (2025, 3)), ("2026-03-30", (2025, 3)), ("2026-03-31", (2025, 4)),
    ("2026-05-14", (2025, 4)), ("2026-05-15", (2026, 1)), ("2026-08-13", (2026, 1)),
    ("2026-08-14", (2026, 2)), ("2026-11-13", (2026, 2)), ("2026-11-14", (2026, 3)),
])
def test_publication_boundary_moves_on_the_deadline(monkeypatch, tables, day, last):
    monkeypatch.setattr("core.market_time.market_today", lambda: date.fromisoformat(day))
    assert bulk._latest_published_quarter() == last[0] * 4 + last[1] - 1
    obs = bulk.build_series(*tables)[0]
    assert len(obs) == (2 if last == (2026, 3) else 1 if last == (2026, 2) else 0)


@pytest.mark.parametrize("bad", [5.9, True, -1, 10, "3", [], None])
def test_cached_measurement_must_be_an_integer_in_range(monkeypatch, tmp_path, tables, bad):
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    path = tmp_path / "piotroski_monthly.json"
    monkeypatch.setattr(valuation_tracker, "DATA_DIR", str(tmp_path))
    path.write_text(json.dumps({"2317": [["2026-11", bad], ["2026-03", 8], ["2026-06", 6]]}))
    assert scores.get_fscore("2317", cache_path=path) == [("2026-03", 8)]
    assert calc.get_latest_fscore("2317") is None
    path.write_text(json.dumps({"2317": [["2026-11", 0], ["2027-03", 9]]}))
    assert calc.get_latest_fscore("2317") == 0


def test_cache_dispute_is_not_last_writer_wins(tmp_path):
    records = [["2026-11", 4], ["2026-11", 3]]
    for series in (records, list(reversed(records))):
        assert dated_quarter_series(series, "2026-11-14", fscore=True) == []
        assert dated_quarter_series(series, "2026-11-14") == []
    path = tmp_path / "history.json"
    path.write_text('{"2317":[["2026-03", 7]],"2330":[["2026-03", 9]]}')
    assert merge_quality_file(path, {"2317": [("2026-08", 4)]}) == 1
    expected = path.read_bytes()
    assert json.loads(expected) == {"2317": [["2026-03", 7], ["2026-08", 4]], "2330": [["2026-03", 9]]}
    with pytest.raises(ValueError, match="不一致"):
        merge_quality_file(path, {"2317": [("2026-03", 6)]})
    assert path.read_bytes() == expected
    path.write_bytes(b"{")
    with pytest.raises(ValueError):
        merge_quality_file(path, {"2317": [("2026-03", 6)]})
    assert path.read_bytes() == b"{"


@pytest.mark.parametrize("flag", ["QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"])
def test_offline_skip_provider_before_reading_token(monkeypatch, flag):
    monkeypatch.setenv(flag, "1")
    monkeypatch.setattr(bulk, "_token", lambda: pytest.fail("unexpected token lookup"))
    assert not returns.get_roe_series("2317")
    assert not scores.get_fscore("2317", use_cache=False)
    assert not bulk._finmind("TaiwanStockBalanceSheet", "2317", "2026-01-01")

    from pipelines import daily_refresh_fund as daily
    monkeypatch.setattr(daily.subprocess, "run", lambda *a, **kw: pytest.fail("launched provider"))
    assert daily._yf_fetch("2317") is None
