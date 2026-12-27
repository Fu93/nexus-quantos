"""Check the risk CLI on independently recomputed returns and deliberately broken portfolios."""
import csv
import json
import math
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from core import risk_inputs
from core.portfolio_review import describe, review
from core.risk_inputs import DEMO, weights

ROOT = Path(__file__).resolve().parents[1]


def demo(spec="2330:0.3,2603:30%", **kwargs):
    return review(spec, source="demo", **kwargs)


def test_bundle_risk_agrees_with_independent_covariance_regression_and_nav():
    result = demo()
    assert result["source"] == "demo_csv" and result["cash_weight"] == pytest.approx(.40)
    assert result["start"] == "2026-09-21" and result["end"] == "2026-12-21"
    assert result["last_observations"]["2603"] == "2026-12-21"
    raw = []
    for symbol in ("2330", "2603", "TAIEX"):
        with (DEMO / "price_cache" / f"{symbol}.csv").open(encoding="utf-8-sig") as stream:
            raw.append({row["date"]: float(row["close"]) for row in csv.DictReader(stream)
                        if float(row.get("volume", "1")) > 0})
    raw[2]["2026-12-21"] = 39520.69  # Independently checked against TWSE MI_INDEX.
    dates = sorted(set.intersection(*(set(x) for x in raw)))[-61:]
    assert [r["date"] for r in result["series"]] == dates
    levels = np.array([[m[d] for d in dates] for m in raw])
    returns = np.diff(levels, axis=1) / levels[:, :-1]
    mkt = returns[2]
    vector = np.array([.3, .3])
    portfolio = vector @ returns[:2]
    beta, intercept = np.polyfit(mkt, portfolio, 1)
    m = result["metrics"]
    assert m["beta"] == pytest.approx(beta)
    assert m["daily_intercept_pct"] == pytest.approx(intercept * 100)
    assert m["r_squared"] == pytest.approx(np.corrcoef(portfolio, mkt)[0, 1] ** 2)
    assert m["down_beta"] == pytest.approx(np.polyfit(mkt[mkt < 0], portfolio[mkt < 0], 1)[0])
    assert m["up_beta"] == pytest.approx(np.polyfit(mkt[mkt > 0], portfolio[mkt > 0], 1)[0])
    cov = np.cov(returns[:2], ddof=1)
    vol = np.sqrt(vector @ cov @ vector)
    expected = vol * np.sqrt(252) * 100
    assert m["annual_volatility_pct"] == pytest.approx(expected)
    contrib = vector * (cov @ vector) / vol * 100 * np.sqrt(252.)
    assert [x["risk_contribution_pp"] for x in result["holdings"]] == pytest.approx(contrib)
    assert sum(x["variance_share_pct"] for x in result["holdings"]) == pytest.approx(100)
    assert sum(x["risk_contribution_pp"] for x in result["holdings"]) == pytest.approx(expected)
    nav = np.r_[100., 100. * np.cumprod(1 + portfolio)]
    assert [r["portfolio"] for r in result["series"]] == pytest.approx(nav)
    assert m["drawdown_pct"] == pytest.approx(np.min(nav / np.maximum.accumulate(nav) - 1.) * 100)
    assert m["tail_mean_pct"] == pytest.approx(100 * np.sort(portfolio)[:3].mean())
    assert m["return_pct"] == pytest.approx(nav[-1] - 100)
    assert result["style_scenario"]["status"] == "SCENARIO"
    assert result["style_scenario"]["covariance"] == "DEFAULT_FACTOR_COV"
    assert {row["roe_month"] for row in result["holdings"]} == {"2026-11"}
    assert "2026-12-22" in describe(result)
    assert result["holdings"][0]["close_twd"] == 2195


def test_cash_scales_risk_and_contract_counts_are_separate_scenarios():
    full = demo("2603,2330")
    partial = demo()
    for key in ("annual_volatility_pct", "beta", "beta_exposure_twd", "daily_volatility_pct"):
        assert partial["metrics"][key] == pytest.approx(full["metrics"][key] * .60)
    assert [s["short_contracts"] for s in partial["short_scenarios"]] == [0, 0, 1]
    for h in partial["short_scenarios"]:
        assert 0 <= h["remaining_exposure_twd"] < h["unit_notional_twd"]
        assert h["short_contracts"] * h["unit_notional_twd"] + h["remaining_exposure_twd"] == pytest.approx(
            partial["metrics"]["beta_exposure_twd"])
    tiny = demo(capital=1000)
    assert all(row["short_contracts"] == 0 for row in tiny["short_scenarios"])


def test_dates_are_common_and_a_fixed_cutoff_never_uses_later_classifications_or_filings():
    result = demo("2317,2330,2454")
    assert result["end"] == "2026-12-21"
    assert all(row["roe_month"] == "2026-11" for row in result["holdings"])
    dated = demo("2330,2454", as_of="2026-10-22")
    assert not dated["sectors"] and dated["unclassified_weight"] == 1
    assert all(day == "2026-10-22" for day in dated["last_observations"].values())
    assert all(row["roe_month"] == "2026-08" for row in dated["holdings"])
    assert demo("2317,2330", as_of="2026-12-18")["end"] == "2026-12-18"
    with pytest.raises(ValueError, match="MISSING_CLOSE_ON_2026-12-22"):
        demo("2317,2330", as_of="2026-12-22")
    with pytest.raises(ValueError, match="INVALID_OR_UNSETTLED"):
        demo(as_of="2026-12-19")
    fund = demo("0050")
    assert fund["style_scenario"]["missing"] == {"0050": ["roe_pct"]}
    assert fund["metrics"]["annual_volatility_pct"] > 0
    assert "roe_pct" in describe(fund)


@pytest.mark.parametrize("invalid", [
    "", " ", ",", "2330,", "null", "../2330", "^TWII", "2330,2330", "2330:half", "2330:0",
    "2330:nan", "2330:True", "2330:inf", "2330:-1,2603:2", "2330:101%", "2330:25%,2603",
    "2330:40%,2603:.601", "2330:50,2603:50", "2330::", "2330:1e-3", "2330:.", "2330:0,2603:0",
])
def test_invalid_positions_are_never_replaced_or_rescaled(invalid):
    with pytest.raises(ValueError):
        weights(invalid)
    assert weights("2330:30%, 2603:.2") == {"2330": .3, "2603": .2}


@pytest.mark.parametrize("key, invalid", [
    ("capital", 0), ("capital", True), ("capital", float("inf")), ("capital", -1),
    ("capital", float("nan")), ("days", 19), ("days", True), ("days", 1251), ("days", 40.5),
    ("prices_dir", "/tmp"), ("as_of", "not an ISO date"),
])
def test_invalid_request_never_starts_a_report(key, invalid):
    with pytest.raises(ValueError):
        demo(**{key: invalid})


def _copy_csv(tmp_path, symbol, mutate=None):
    with (DEMO / "price_cache" / f"{symbol}.csv").open(encoding="utf-8-sig") as stream:
        data = list(csv.DictReader(stream))
    if mutate:
        mutate(data)
    with (tmp_path / f"{symbol}.csv").open("w", encoding="utf-8", newline="") as stream:
        out = csv.DictWriter(stream, fieldnames=data[0].keys())
        out.writeheader()
        out.writerows(data)


def test_local_panel_is_all_or_nothing_even_with_a_complete_demo_available(tmp_path, monkeypatch):
    _copy_csv(tmp_path, "2330")
    _copy_csv(tmp_path, "TAIEX")
    monkeypatch.setattr(risk_inputs, "_cached", lambda *a: pytest.fail("unexpected fallback"))
    with pytest.raises(ValueError, match="2603"):
        review("2330,2603", prices_dir=tmp_path)
    result = review("2330", prices_dir=tmp_path)
    assert result["source"] == "local_csv"
    assert result["end"] == "2026-12-18"
    assert result["metrics"] == demo("2330", as_of=result["end"])["metrics"]
    assert result["unclassified_weight"] == 1 and result["style_scenario"]["status"] == "DATA_UNAVAILABLE"


@pytest.mark.parametrize("mutate", [
    lambda rows: rows.pop(-9),
    lambda rows: rows.insert(-2, rows[-3].copy()),
    lambda rows: rows[-5].update({"volume": "0"}),
    lambda rows: rows[-2].update({"volume": "-10"}),
    lambda rows: rows[-4].update({"close": "nan"}),
    lambda rows: rows[-7].update({"date": "2026-10-01T10:00"}),
    lambda rows: rows[-2].update({"close": "0"}),
])
def test_corrupt_history_or_a_gap_cannot_manufacture_a_daily_return(tmp_path, mutate):
    _copy_csv(tmp_path, "2330", mutate)
    _copy_csv(tmp_path, "TAIEX")
    with pytest.raises(ValueError, match="PRICE_HISTORY"):
        review("2330", prices_dir=tmp_path)


def test_cli_is_read_only_and_outputs_one_machine_readable_result(tmp_path):
    env = {**os.environ, "QUANT_HOME": str(tmp_path), "QUANTOS_OFFLINE": "1", "PYTHONUTF8": "1"}

    def cli(*args):
        run = subprocess.run([sys.executable, str(ROOT / "main.py"), "risk", *args, "--json"], cwd=tmp_path,
                             env=env, capture_output=True, text=True, timeout=60)
        assert "Traceback" not in run.stderr
        return run.returncode, json.loads(run.stdout)

    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "latest_cards.json").write_text('[{"code":"2330"}]')
    assert cli() == (2, {"status": "INVALID_INPUT", "error": "PORTFOLIO_REQUIRED"})
    status, invalid = cli("2330", "--portfolio", "2603")
    assert status == 2 and invalid["status"] == "INVALID_INPUT"
    status, missing = cli("2330", "--prices-dir", str(tmp_path))
    assert status == 1 and missing["status"] == "DATA_UNAVAILABLE" and "metrics" not in missing
    status, data = cli("--portfolio", "2603:30%,2330:30%", "--source", "demo")
    assert status == 0 and len(data["series"]) == 61 and math.isclose(data["cash_weight"], .4)
    assert [p.name for p in reports.iterdir()] == ["latest_cards.json"]


@pytest.mark.parametrize("params", [
    ["2603", "--source", "demo"], ["2603", "--prices-dir", str(DEMO / "price_cache")], [],
])
def test_risk_never_runs_global_data_refresh_even_with_network_enabled(params, monkeypatch, capsys):
    import main
    from core import market_data_sync

    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setattr(market_data_sync, "MarketDataSync", lambda: pytest.fail("Unexpected market refresh"))
    monkeypatch.setattr(sys, "argv", ["quantos", "risk", *params, "--json"])
    if params:
        main.main()
        assert json.loads(capsys.readouterr().out)["status"] == "OK"
    else:
        with pytest.raises(SystemExit) as err:
            main.main()
        assert err.value.code == 2


@pytest.mark.parametrize("command", [
    ["risk", "2330", "--source", "demo", "--json"],
    ["risk", "2330", "--prices-dir", str(DEMO / "price_cache"), "--json"],
    ["hrp", "--symbols", "2330,2603,2454,2317", "--source", "demo", "--max-weight", "0.3"],
])
def test_explicit_history_does_not_create_any_runtime_folders(command, tmp_path):
    env = {**os.environ, "QUANT_HOME": str(tmp_path), "QUANTOS_OFFLINE": "1", "PYTHONUTF8": "1"}
    subprocess.run([sys.executable, str(ROOT / "main.py"), *command], cwd=tmp_path,
                   env=env, check=True, capture_output=True, text=True, timeout=60)
    assert not list(tmp_path.iterdir())
