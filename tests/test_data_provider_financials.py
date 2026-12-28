"""Public data-provider observations and terminal descriptions must agree on the reporting cutoff."""
from dataclasses import asdict
import json
from pathlib import Path

import pytest

from api.services import terminal_security_service as descriptions
from core import data_provider as source, market_breadth_engine as breadth, taifex_macro_engine as tx
from core.data_provider import DataProvider
from core.db_helper import db_session
from core.decision_policy import dated_quarter_series

DAY = "2026-12-22"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(source, "DATA_DIR", tmp_path)
    monkeypatch.setattr(descriptions, "DATA_DIR", tmp_path)
    return tmp_path


def save(folder, name, value):
    (folder / f"{name}_monthly.json").write_text(json.dumps({"2330": value}), encoding="utf-8")


def summary(code="2330", day=DAY):
    value = DataProvider.get_financials(code, as_of_date=day)
    json.dumps(asdict(value), allow_nan=False)
    return value


def unavailable(result):
    assert all(value is None for key, value in asdict(result).items() if key not in ("code", "as_of"))


def test_empty_folder_does_not_generate_neutral_scores_or_market_data(folder):
    unavailable(summary())
    data = DataProvider.get_macro_summary(as_of_date=DAY)
    assert not data["is_valid"] and not data["breadth_available"] and not data["taifex_available"]
    for name in ("adr_pct", "breadth_regime", "taifex_oi", "pc_ratio", "macro_risk_mult", "card_macro_multiplier"):
        assert data[name] is None
    assert not list(folder.iterdir())


@pytest.mark.parametrize("day", ["", False, "2026-02-29", "2026-11-14junk", "20261114", "2026-11-14T12:00:00"])
def test_as_of_does_not_silently_truncate_or_fall_back(folder, day):
    with pytest.raises(ValueError, match="INVALID_AS_OF_DATE"):
        summary(day=day)
    with pytest.raises(ValueError, match="INVALID_AS_OF_DATE"):
        DataProvider.get_macro_summary(as_of_date=day)


def test_earnings_and_quality_share_filing_cutoffs_across_the_card_and_description(folder):
    records = [["2026-11", 0], ["2026-08", 7], ["2026-10", 9], ["2027-03", 1]]
    save(folder, "roe", records)
    save(folder, "piotroski", records)
    save(folder, "eps", [["2026Q3", 0], ["2026Q2", -5], ["2026Q4", 12]])
    for day, stamp, quarter, value, eps in (
        ("2026-11-13", "2026-08", "2026Q2", 7, -5),
        ("2026-11-14", "2026-11", "2026Q3", 0, 0),
    ):
        result = summary("2330.TW", day)
        assert (result.eps_quarter, result.annualized_eps) == (quarter, eps)
        assert result.roe_month == result.f_score_month == stamp
        assert result.roe_pct == result.f_score == value
        assert descriptions._dated_roe("2330", day) == (stamp, value)
        assert dated_quarter_series(records, day, fscore=True)[-1][1] == value
    assert summary(day="2026-08-13").roe_pct is None
    assert summary(day="2026-08-13").f_score is None


@pytest.mark.parametrize("score", [True, "5", 4.1, -1, 10, None, float("inf"), float("nan")])
def test_unmeasured_and_invalid_scores_stay_absent(folder, score):
    save(folder, "piotroski", [["2026-11", score]])
    assert summary().f_score is None


@pytest.mark.parametrize("data", [["2026-11", 5], [["2026-11", 0], ["2026-11", 1]], [None], {"f_score": 5}, 5])
def test_unlabelled_disputed_or_malformed_records_do_not_fill_in_missing_data(folder, data):
    for key in ("roe", "piotroski"):
        save(folder, key, data)
    unavailable(summary())


def test_cache_damage_does_not_mask_a_new_real_zero_or_leak_a_previous_result(folder):
    path = folder / "roe_monthly.json"
    for name in ("dividend", "piotroski", "roe", "eps", "revenue"):
        (folder / f"{name}_monthly.json").write_text('{"truncated')
    unavailable(summary())
    save(folder, "roe", [["2026-11", 0]])
    result = summary()
    assert result.roe_pct == 0
    result.roe_pct = 50
    assert summary().roe_pct == 0
    path.write_text("null")
    unavailable(summary())


def test_reported_zeroes_and_missing_months_have_different_growth_semantics(folder):
    rows = [{"ym": "2025-01", "revenue": 25}, {"ym": "2025-02", "revenue": 75},
            {"ym": "2026-01", "revenue": 0, "mom": None},
            {"ym": "2026-02", "revenue": 110, "mom": None, "yoy": 0}, {"ym": "2026-03", "revenue": 999}]
    save(folder, "revenue", rows)
    first = summary(day="2026-03-09")
    assert first.latest_rev_ym == "2026-01" and first.rev_mom_pct is None and first.rev_yoy_pct == -100
    second = summary(day="2026-03-10")
    assert second.latest_rev_ym == "2026-02"
    assert second.rev_mom_pct is None and second.rev_yoy_pct == 0 and second.rev_acc_yoy_pct == 10
    save(folder, "revenue", rows[1:])
    assert summary(day="2026-03-10").rev_acc_yoy_pct is None


def test_dated_snapshots_are_distinct_from_full_year_mean_price_yields(folder):
    save(folder, "dividend", {"2024": 5, "2025": 0, "2026": 20})
    save(folder, "divyield", {"2024": 2.33, "2026": 12.4})
    current = summary()
    assert current.cash_dividend_year == 2025 and current.cash_dividend == 0
    assert current.dividend_yield_pct is None and current.annual_mean_price_yield_pct is None
    prev = summary(day="2025-12-31")
    assert prev.cash_dividend_year == 2024 and prev.annual_mean_price_yield_pct == 2.33
    with db_session(folder / "market_data.db") as db:
        db.execute("CREATE TABLE market(code, pe, pb, yield_value, snapshot_date)")
        db.executemany("INSERT INTO market VALUES ('2330', ?, ?, ?, ?)", [
            (22.11, 3.2, 0., DAY), (99, 99, 9, "2026-12-23"),
        ])
    result = summary()
    assert (result.pe_ratio, result.pb_ratio, result.dividend_yield_pct) == (22.11, 3.2, 0)
    assert result.multiples_date == DAY and result.book_value_per_share is None
    assert summary(day="2026-12-21").multiples_date is None
    assert descriptions._dated_multiples("2330", DAY)["pe"] == 22.11
    with db_session(folder / "market_data.db") as db:
        db.execute("INSERT INTO market VALUES ('2330', 1, 1, 1, ?)", (DAY,))
    assert summary().pe_ratio is None


@pytest.mark.parametrize("symbol", ["0050", "00631L.TW", "2330.TW.TWO", "12345", "TEST"])
def test_funds_and_invalid_symbols_do_not_receive_an_issuer_score(folder, symbol):
    (folder / "piotroski_monthly.json").write_text(json.dumps({symbol: [["2026-11", 9]]}))
    unavailable(summary(symbol))


@pytest.mark.parametrize("market_day,derivatives_day", [(DAY, DAY), (DAY, "2026-12-21"), ("2026-12-21", DAY)])
def test_macro_status_requires_a_common_session_without_erasing_a_real_zero(folder, monkeypatch, market_day, derivatives_day):
    with db_session(folder / "institutional.db") as db:
        db.execute("CREATE TABLE unconnected(id)")
    calls = []

    def read_market(db_path, target_date):
        calls.append((Path(db_path), target_date))
        return dict(date=market_day, adr_pct=0., breadth_regime="BREADTH_BLEEDING")

    def read_derivatives(db_path, target_date):
        calls.append((Path(db_path), target_date))
        return dict(date=derivatives_day, foreign_tx_net_oi=0, pc_ratio=110., macro_risk_multiplier=1.05)

    monkeypatch.setattr(breadth, "get_latest_market_breadth", read_market)
    monkeypatch.setattr(tx, "get_latest_taifex_macro", read_derivatives)
    report = DataProvider.get_macro_summary(as_of_date=DAY)
    assert calls == [(folder / "institutional.db", DAY)] * 2
    assert report["is_valid"] == (market_day == derivatives_day == DAY)
    assert report["adr_pct"] == (0. if market_day == DAY else None)
    assert report["taifex_oi"] == (0 if derivatives_day == DAY else None)
    assert report["card_macro_multiplier"] == (1. if derivatives_day == DAY else None)
    assert report["macro_risk_mult"] == (1.05 if derivatives_day == DAY else None)


def test_console_does_not_claim_a_standalone_quarter_or_fake_a_comparison(folder, monkeypatch, capsys):
    from scripts import verify_live_data as check
    from core.pit_engine import PITFinancialService
    from core import pit_engine

    monkeypatch.setattr(pit_engine, "BASE_DIR", str(folder))
    monkeypatch.setattr(pit_engine, "DB_PATH", str(folder / "data/institutional.db"))
    monkeypatch.setattr(breadth, "get_latest_market_breadth", lambda: None)
    assert check.test_market_breadth() is False
    monkeypatch.setattr(PITFinancialService, "get_pit_valuation_profile", lambda code: {
        "as_of_date": DAY, "status": "PARTIAL", "pit_compliance": {"audit_note": "filing proxy"},
        "latest_pit_quarter": dict(quarter_str="2026Q3", eps=78.75, eps_ytd=78.75, eps_annualized=105),
    })
    check.test_pit_financials()
    monkeypatch.setattr(descriptions.TerminalSecurityService, "get_security_description",
                        lambda code: {"price_date": DAY, "current_price": None})
    assert check.test_security_financials() is False
    report = capsys.readouterr().out
    assert "累計 EPS 78.75" in report and "單季 EPS —" in report and "年化 EPS 105.00" in report
    assert "DATA_UNAVAILABLE" in report and "None" not in report
