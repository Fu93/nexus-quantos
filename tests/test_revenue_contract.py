"""Revenue observations retain the same units and dates through each consumer."""
from datetime import date
import io
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from app import app
from api.services.terminal_financial_service import TerminalFinancialService
from core import analyst_consensus_engine as estimates
from core import market_data_sync, pit_engine, revenue_engine, revenue_history
from core.data_provider import DataProvider
from core.db_helper import db_session
from core.revenue_engine import RevenueEngine
from core.revenue_history import local_history, normalize_series, prior_month

SOURCE = Path(__file__).resolve().parents[1] / "examples" / "demo_snapshot"


@pytest.fixture()
def data(tmp_path, monkeypatch):
    folder = tmp_path / "data"
    folder.mkdir()
    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    monkeypatch.setattr(pit_engine, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(pit_engine, "DB_PATH", str(folder / "institutional.db"))
    monkeypatch.setattr(estimates, "DATA_DIR", str(folder))
    monkeypatch.setattr(estimates, "MARKET_DB_FILE", str(folder / "market_data.db"))
    monkeypatch.setattr(estimates, "REVENUE_FILE", str(folder / "revenue_monthly.json"))
    monkeypatch.setattr(revenue_engine, "FROZEN_DEMO", True)
    monkeypatch.setattr(revenue_history, "market_today", lambda: date(2026, 12, 22))
    monkeypatch.setattr(DataProvider, "get_stock_name", lambda code: code)
    monkeypatch.setattr(DataProvider, "get_kline", lambda *a, **kw: None)
    return folder


def write_history(folder, rows):
    (folder / "revenue_monthly.json").write_text(json.dumps({"2330": rows}), encoding="utf-8")


def row(month, amount, mom=None, yoy=None):
    return {"ym": month, "revenue": amount, "mom": mom, "yoy": yoy}


def test_snapshot_agrees_across_all_readers_even_with_a_stale_cache(data):
    shutil.copyfile(SOURCE / "institutional_demo.db", data / "institutional.db")
    shutil.copyfile(SOURCE / "market_data_demo.db", data / "market_data.db")
    write_history(data, [row("2026-11", 561.91), row("2026-12", 1)])
    before = (data / "revenue_monthly.json").read_bytes()
    series = RevenueEngine().fetch_revenue_series("2330.TW")
    assert len(series) == 1 and series[0]["revenue"] == pytest.approx(561906.54)
    pit = pit_engine.PITFinancialService.get_pit_revenue_history("2330", "2026-12-10")
    assert not pit_engine.PITFinancialService.get_pit_revenue_history("2330", "2026-12-09")
    assert pit[0]["revenue_million"] == series[0]["revenue"]
    client = TestClient(app)
    for path in ["analyst_consensus", "revenue_radar", "revenue_radar", "analyst_consensus"]:
        response = client.get(f"/api/terminal/{path}/2330")
        assert response.status_code == 200
        body = response.json()
        if path == "revenue_radar":
            assert body["available"] and not body["score_available"]
            assert body["history"][0]["ma_3m"] is None and body["history"][0]["pit_compliant"]
            assert body["yoy_pct"] == 63.53 and body["mom_pct"] == -4.26
            assert body["score"] is body["rating"] is body["alpha_rev"] is body["z_score"] is None
            assert body["revenue"] == body["revenue_million"] == pit[0]["revenue_million"]
        else:
            item = body["consensus"]
            assert item["period"] == "2026-11"
            assert item["actual_revenue"] == pit[0]["revenue_million"]
            assert item["expected_revenue"] is item["surprise_pct"] is item["surprise_category"] is None
            assert item["rating_consensus"] is None and not item["has_formal_coverage"]
            assert "561,906.54" in item["comment"] and "561,906.54" in item["comment_en"]
    assert (data / "revenue_monthly.json").read_bytes() == before


@pytest.mark.parametrize("thousands", [0, 1, 100, 9999, 10000, 10001, 561906540, 1500000000])
def test_provider_converts_thousands_once_no_issuer_size_heuristic(data, monkeypatch, thousands):
    sample = {
        "公司代號": "2330", "資料年月": "11511", "營業收入-當月營收": f"{thousands:,}",
        "營業收入-去年當月營收": "2,000",
    }
    monkeypatch.setattr(market_data_sync, "_http_json", lambda url, tpex: [] if tpex else [sample])
    sync = market_data_sync.MarketDataSync.__new__(market_data_sync.MarketDataSync)
    result, n, other = sync._fetch_revenue_rows()
    assert (n, other) == (1, 0)
    assert result[0]["revenue"] == thousands / 1000
    assert result[0]["yoy"] == pytest.approx((thousands / 2000 - 1) * 100)
    assert result[0]["mom"] is None
    write_history(data, result)
    pit = pit_engine.PITFinancialService.get_pit_revenue_history("2330", "2026-12-22")
    assert pit[0]["revenue_million"] == thousands / 1000 and pit[0]["mom_pct"] is None


def test_month_end_missing_periods_nonfinite_values_and_zero_are_distinct(data):
    write_history(data, [
        row("2025-12", 200), row("2025-01", 75), row("2026-01", 150), row("2026-04", 0),
        row("2026-13", 900), row("2026-09", None), row("2026-05", "nan"), None, 123,
    ])
    assert prior_month("2026-01") == "2025-12"
    assert prior_month("2026-01", 13) == "2024-12"
    result = local_history("2330", data, as_of="2026-05-10")
    assert len(result) == 4
    assert result[-2]["mom"] == -25 and result[-2]["yoy"] == 100
    assert result[-1]["revenue"] == 0 and result[-1]["mom"] is None
    assert RevenueEngine().analyze_revenue("2330").score is None
    assert all(x["ma_3m"] is None for x in TerminalFinancialService.get_revenue_radar("2330")["history"])
    assert pit_engine.PITFinancialService.get_pit_revenue_history("2330", months=0) == []
    assert not normalize_series([row("2025-12", 1)], "2026-01-09")
    assert len(normalize_series([row("2025-12", 1)], "2026-01-10")) == 1


def test_prior_only_model_is_invariant_to_the_announced_number(data):
    rows = [row("2026-08", 100), row("2026-09", 200), row("2026-10", 300), row("2026-11", 999)]
    write_history(data, rows)
    engine = estimates.AnalystConsensusEngine()
    for actual in (0, 230, 999, 1_500_000):
        result = engine.evaluate_stock_consensus("2330", override_actual_revenue=actual)
        assert result["expected_revenue"] == 230 and result["model_method"] == "PRIOR_THREE_MONTHS"
        assert result["actual_revenue"] == actual
        assert result["surprise_pct"] == pytest.approx(round((actual / 230 - 1) * 100, 2))
        assert result["current_price"] is result["target_median"] is None
    rows.pop(1)
    write_history(data, rows)
    result = engine.evaluate_stock_consensus("2330")
    assert result["expected_revenue"] is result["surprise_pct"] is None
    with pytest.raises(ValueError):
        engine.evaluate_stock_consensus("2330", override_actual_revenue=float("nan"))


def test_seasonal_baseline_uses_actual_previous_year_and_caps_growth(data):
    rows = [row("2025-11", 180)] + [row(f"2026-{m:02d}", 250, 2, 500) for m in (8, 9, 10)]
    write_history(data, rows + [row("2026-11", 360, 3, 100)])
    result = estimates.get_consensus_card("2330", current_price=100)
    assert result["model_method"] == "PRIOR_YEAR_TREND" and result["expected_revenue"] == 360
    assert result["surprise_category"] == "IN_LINE" and result["surprise_pct"] == 0
    assert result["expected_eps_fy"] is result["target_median"] is None


@pytest.mark.parametrize("yoy,grade", [(55, "S"), (16, "A"), (3, "B"), (-8, "C")])
def test_ratings_need_observed_growth_and_the_z_score_excludes_the_filing(data, yoy, grade):
    write_history(data, [row("2026-09", 80, 2, 10), row("2026-10", 100, 25, 10), row("2026-11", 115, 15, yoy)])
    (data / "eps_monthly.json").write_text(json.dumps({"2330": [["2026Q3", 8], ["2026Q4", 800]]}))
    result = RevenueEngine().analyze_revenue("2330")
    assert result.rating.startswith(grade) and result.alpha_rev == yoy - 10
    assert result.z_score == 2.5 and result.n_month_high == 3
    assert result.pead_status is None
    assert result.projected_annual_eps < 12 and result.projected_q_eps is not None
    assert result.commodity_yoy is result.pass_through_pct is result.real_vol_growth_pct is None
    assert RevenueEngine().analyze_revenue("2330", price_change_10d=0).pead_status is not None
    table = TerminalFinancialService.get_revenue_radar("2330")
    assert table["score_available"] and table["score"] == result.score
    assert [r["ma_3m"] for r in table["history"]] == [98.33, None, None]


def test_frozen_boundary_prevents_network_and_future_filings(data, monkeypatch):
    monkeypatch.setattr(revenue_history, "FROZEN_DEMO", True)
    monkeypatch.setattr(revenue_engine.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("network"))
    (data / "DEMO_SNAPSHOT.json").write_text('{"as_of_date":"2026-12-09"}')
    write_history(data, [row("2026-11", 0, 0, 0)])
    assert not local_history("2330", data, as_of="2028-01-01")
    assert not RevenueEngine().fetch_revenue_series("2330")
    assert estimates.get_consensus_card("2330")["actual_revenue"] is None
    report = TerminalFinancialService.get_revenue_radar("2330")
    assert report["status"] == "DATA_UNAVAILABLE" and report["score"] is None
    assert not report["history"] and not report["available"]


def test_flat_history_has_no_standardized_move_or_synthetic_cost_data(data):
    write_history(data, [row(f"2026-{i:02d}", 100, 0, 0) for i in (7, 8, 9, 10)])
    report = RevenueEngine().analyze_revenue("2330")
    assert report.z_score is None and report.alpha_rev == 0 and report.score is not None


def test_provider_fallback_validates_month_code_and_units(data, monkeypatch):
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setattr(revenue_engine, "FROZEN_DEMO", False)
    monkeypatch.setattr(RevenueEngine, "_get_token", lambda self: "")
    payload = {"msg": "success", "data": [
        {"stock_id": "2454", "revenue_year": 2026, "revenue_month": 9, "revenue": 1},
        {"stock_id": "2330", "revenue_year": 2026, "revenue_month": 10, "revenue": 12_345_000},
        {"stock_id": "2330", "revenue_year": 2026, "revenue_month": 11, "revenue": 24_690_000},
    ]}
    monkeypatch.setattr(revenue_engine.urllib.request, "urlopen", lambda req, timeout: io.BytesIO(
        json.dumps(payload).encode() if "finmindtrade" in req.full_url else b""
    ))
    with db_session(str(data / "institutional.db")) as con:
        con.execute("CREATE TABLE unrelated (a INT)")
    actual = RevenueEngine().fetch_revenue_series("2330")
    assert len(actual) == 2 and actual[-1]["revenue"] == 24.69
    assert actual[-1]["mom"] == 100 and actual[-1]["yoy"] is None
    assert local_history("2330", data) == actual


@pytest.mark.parametrize("records", [[], [row("2026-11", 0)], [row("2026-10", 10, 0, 4), row("2026-11", 12, 20, 20)]])
def test_cli_handles_missing_partial_and_complete_disclosures(records, data, capsys):
    import main
    write_history(data, records)
    for code in ("2330", ""):
        args = SimpleNamespace(code=code, top=2)
        main.cmd_revenue(args)
        main.cmd_consensus(args)
    out = capsys.readouterr().out
    assert "2330" in out and "None" not in out and "nan" not in out
    assert "—" in out and "未接入分析師研報" in out
    if not records:
        assert "DATA_UNAVAILABLE" in out and "0.00%" not in out
