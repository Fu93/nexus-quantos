"""Dated prices, capped exposures and a next-close holdout. No external quotes."""
import asyncio
import csv
from datetime import date
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys

import pytest

from core import cross_asset_orchestrator as model
from core.card_publication import CardSnapshot, scan_record
from core.risk_inputs import DEMO
from test_scan_handoff import DAY, sample


def report(symbols=None, **kwargs):
    obj = model.get_unified_portfolio_allocation(symbols, **kwargs)
    json.dumps(obj, allow_nan=False)
    return obj


def refused(data, reason=None):
    assert data["status"] == "DATA_UNAVAILABLE"
    assert data["allocations"] == [] and data["summary"] is data["evaluation"] is None
    assert not data["optimizer_ok"] and data["weights_source"] is None
    if reason:
        assert data["reason"] == reason


@pytest.fixture(scope="module")
def staged(tmp_path_factory):
    from scripts.seed_demo_snapshot import stage_inputs

    root = tmp_path_factory.mktemp("private")
    stage_inputs(root, bars_only=True)
    return root


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch, staged):
    monkeypatch.setattr(model.paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(model.paths, "RUNTIME_ROOT", tmp_path)
    monkeypatch.setattr(model.paths, "PRICE_CACHE_DIR", staged / "price_cache")
    monkeypatch.setattr(model, "last_closed_session", lambda: DAY)
    monkeypatch.setattr("core.risk_inputs.settled_session", lambda: date.fromisoformat(DAY))


def closes(code):
    with (DEMO / "price_cache" / f"{code}.csv").open(encoding="utf-8-sig") as stream:
        return {row["date"]: float(row["close"]) for row in csv.DictReader(stream)}


def test_demo_holdout_uses_earlier_weights_and_next_close_entry():
    d = report()
    assert d["weights_source"] == "hierarchical_risk_parity"
    assert d["end_date"] == "2026-12-18" and d["observations"] == 60
    assert d["summary"]["expected_annual_return_pct"] is d["summary"]["sharpe_ratio"] is None
    assert d["summary"]["cash_pct"] == pytest.approx(0)
    e = d["evaluation"]
    assert e["fit_through"] == "2026-11-19" and e["start_date"] == "2026-11-20"
    assert e["sessions"] == 20 and len(e["curve"]) == 21
    weights = e["weights_pct"]
    assert any(abs(weights[x["asset_id"]] - x["weight_pct"]) > 1 for x in d["allocations"])
    bars = {x["asset_id"]: closes(x["code"]) for x in d["allocations"]}
    index = closes("TAIEX")
    for row in e["curve"]:
        day = row["date"]
        moves = {key: obs[day] / obs[e["start_date"]] - 1 for key, obs in bars.items()}
        assert row["hrp_pct"] == pytest.approx(sum(w * moves[key] for key, w in weights.items()))
        assert row["equal_pct"] == pytest.approx(100 * statistics.mean(moves.values()))
        assert row["taiex_pct"] == pytest.approx(100 * (index[day] / index[e["start_date"]] - 1))
    assert e["curve"][-1]["hrp_pct"] == pytest.approx(4.36051, abs=.001)
    assert e["active_pp"] == pytest.approx(.73977, abs=.001)


def test_variance_budget_and_historical_tail_use_observed_daily_twd_returns():
    d = report(days=60, cap_pct=40)
    dates = sorted(day for day in closes("TAIEX") if d["start_date"] <= day <= d["end_date"])
    assert len(dates) == 61
    assets = d["allocations"]
    assert math.fsum(x["variance_share_pct"] for x in assets) == pytest.approx(100.)
    assert math.fsum(x["weight_pct"] for x in assets) == pytest.approx(100.)
    returns = []
    for asset in assets:
        bars = closes(asset["code"])
        series = [bars[b] / bars[a] - 1 for a, b in zip(dates, dates[1:])]
        assert asset["volatility_pct"] == pytest.approx(statistics.stdev(series) * 100 * math.sqrt(252))
        returns.append([x * asset["weight_pct"] for x in series])
    port = [sum(row) for row in zip(*returns)]
    summary = d["summary"]
    assert summary["portfolio_annual_vol_pct"] == pytest.approx(statistics.stdev(port) * math.sqrt(252))
    assert summary["tail_count"] == 3
    assert summary["cvar_95_daily_pct"] == pytest.approx(-statistics.mean(sorted(port)[:3]))
    assert d["risk_metrics"]["cvar_95_daily"] * 100 == pytest.approx(summary["cvar_95_daily_pct"])


def test_asset_cap_keeps_cash_and_equal_control_uses_the_same_cash():
    r = report("2330, TW:2603", cap_pct=20)
    assert r["summary"]["tw_equity_allocation_pct"] == pytest.approx(40)
    assert r["summary"]["cash_pct"] == r["evaluation"]["cash_pct"] == 60
    for row in r["evaluation"]["curve"]:
        assert row["equal_pct"] == pytest.approx(row["hrp_pct"])


def test_holdout_intervals_never_influence_starting_weights(monkeypatch):
    baseline = report()
    original = model.panel

    def changed(*args, **kw):
        p = original(*args, **kw)
        p.returns["2330"][60] = .3  # the waiting session before the entry close
        p.returns["2330"][61] = -.25
        return p

    monkeypatch.setattr(model, "panel", changed)
    altered = report()
    assert altered["evaluation"]["weights_pct"] == baseline["evaluation"]["weights_pct"]
    assert altered["evaluation"]["curve"][0] == baseline["evaluation"]["curve"][0]
    assert altered["evaluation"]["curve"][1] != baseline["evaluation"]["curve"][1]


@pytest.mark.parametrize("basket", [
    "", "TW:", "2330", "2330,2330", "2330,TW:2330", "A,B", "2330,../2317",
    "2330,2317,", "CRYPTO:BTCUSDT,2330", "CRYPTO:BTCUSDT:SHORT,CRYPTO:BTCUSDT:LONG",
    "CRYPTO:ETHUSDT:LONG,CRYPTO:BTCUSDT:SHORT", "2330,CRYPTO:BTCUSDT:LONG", "0010,2330",
    ",".join(str(i) for i in range(1000, 1025)),
])
def test_no_unpriced_sleeve_or_fallback(basket):
    refused(report(basket))


@pytest.mark.parametrize("kwargs", [
    {"cap_pct": 0}, {"cap_pct": True}, {"cap_pct": 101}, {"cap_pct": math.nan},
    {"days": 19}, {"days": None}, {"days": 253}, {"days": 30.1},
])
def test_invalid_limits(kwargs):
    refused(report(**kwargs))


@pytest.mark.parametrize("failure", ["invalid", "overweight", "nan", "infeasible", "zero", "exception"])
def test_solver_refusal_never_silently_generates_equal_weights(failure, monkeypatch):
    hrp = model.HierarchicalRiskParityOptimizer
    optimize = hrp.optimize

    def solve(self, **kwargs):
        result = optimize(self, **kwargs)
        if failure == "exception":
            raise RuntimeError("solver failed")
        if failure == "invalid":
            result.symbols = result.symbols[::-1]
        elif failure == "overweight":
            result.weights = [.5, .2, .2, .1]
        elif failure == "nan":
            result.weights[0] = math.nan
        elif failure == "infeasible":
            result.cash_weight = .2
        elif failure == "zero":
            result.weights, result.cash_weight = [0.] * 4, 1.
        return result

    monkeypatch.setattr(hrp, "optimize", solve)
    refused(report())


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setattr(model.paths, "PRICE_CACHE_DIR", tmp_path / "price_cache")
    monkeypatch.setattr(model.paths, "FROZEN_DEMO", False)
    folder = model.paths.PRICE_CACHE_DIR
    folder.mkdir()
    days = (sorted(day for day in closes("TAIEX") if day < DAY)[-90:] + [DAY])
    for j, name in enumerate(("2330", "2603", "TAIEX")):
        rows = [f"{d},{100+(i+j) % 5}" for i, d in enumerate(days)]
        rows[-1] = f"{days[-1]},101"
        (folder / f"{name}.csv").write_text("date,close\n" + "\n".join(rows) + "\n")
    return folder, days


def test_cards_must_be_current_active_verified_and_capped(local, tmp_path):
    refused(report(), "NO_SCAN")
    directory = tmp_path / "reports"
    directory.mkdir()
    source = directory / "latest_cards.json"
    source.write_text(json.dumps([{"code": "2330", "close": 0}, {"code": "2603", "alpha_score": 93}]))
    refused(report(), "NOT_ENOUGH_ACTIVE_CARDS")
    rows = [scan_record(sample(code), DAY) for code in ("2330", "2603")]
    CardSnapshot.publish(directory, rows)
    d = report()
    assert d["universe"] == "CURRENT_SCAN" and d["evaluation"] is None
    assert d["evaluation_reason"] == "UNIVERSE_SELECTED_AT_END"
    assert d["summary"]["cash_pct"] == pytest.approx(90)
    assert [x["weight_pct"] for x in d["allocations"]] == pytest.approx([5, 5])
    rows[0]["close"] = 999
    CardSnapshot.publish(directory, rows)
    refused(report(), "SCAN_CARD_MISMATCH")
    rows[0]["data_date"] = "2026-12-18"
    CardSnapshot.publish(directory, rows)
    refused(report(), "NOT_ENOUGH_ACTIVE_CARDS")
    rows[0] = scan_record(sample(), DAY)
    CardSnapshot.publish(directory, rows)
    path = local[0] / "2330.csv"
    path.write_text(path.read_text().replace(f"{DAY},101", f"{DAY},102"))
    refused(report(), "SCAN_CLOSE_MISMATCH")


@pytest.mark.parametrize("flaw", ["duplicate", "zero", "flat", "gap", "stale", "disjoint", "missing"])
def test_changing_history_invalidates_success_without_cache(local, flaw):
    folder, days = local
    assert report("2330,2603")["status"] == "success"
    path = folder / "2330.csv"
    lines = path.read_text().splitlines()
    if flaw == "duplicate":
        lines.append(lines[-1])
    elif flaw == "zero":
        lines[-1] = f"{days[-1]},0"
    elif flaw == "flat":
        lines[1:] = [f"{d},101" for d in days]
    elif flaw == "gap":
        lines.pop(-12)
    elif flaw == "stale":
        lines.pop()
    elif flaw == "disjoint":
        lines[1:] = [line.replace("2026-", "2021-") for line in lines[1:]]
    elif flaw == "missing":
        lines.clear()
    path.write_text("\n".join(lines))
    refused(report("2330,2603"))


def test_explicit_crypto_sleeve_requires_full_synchronized_twd_marks(local):
    folder, days = local
    name = "2330,CRYPTO:BTCUSDT:SHORT"
    refused(report(name), "MISSING_TWD_SLEEVE")
    path = folder / "BTCUSDT_SHORT_TWD.csv"
    lines = ["close_time,symbol,side,nav_twd"] + [
        f"{d}T13:30:00+08:00,BTCUSDT,SHORT,{90+i%7}" for i, d in enumerate(days)
    ]
    data = "\n".join(lines)
    path.write_text(data)
    r = report(name)
    crypto = r["allocations"][1]
    assert crypto["side"] == "SHORT" and crypto["score"] is crypto["close_price"] is None
    assert crypto["sleeve_nav_twd"] == 90 + (len(days) - 1) % 7
    assert r["summary"]["crypto_perp_allocation_pct"] == pytest.approx(40)
    assert r["summary"]["cash_pct"] == pytest.approx(20)
    # A short sleeve NAV is already directional. Applying the sign twice reverses P&L.
    last = r["evaluation"]["curve"][-1]
    assert last["hrp_pct"] == pytest.approx(40 * (101 / 100 - 1) + 40 * (96 / 90 - 1))
    for broken in (
        data.replace("13:30", "13:29"), data.replace("SHORT", "LONG"), data.replace("BTC", "ETH"),
        data.replace("nav_twd", "nav_usdt"), data + "\n" + lines[-1],
        data.replace(lines[-4] + "\n", ""), data.replace(lines[-1].split(",")[-1] + "\n", "nan\n"),
        data + "\n2026-12-22T13:30:00+08:00,BTCUSDT,SHORT,91",
    ):
        path.write_text(broken)
        refused(report(name))


def test_get_endpoint_preserves_refusals_and_disallows_stale_caches():
    from api.routers.market import get_unified_portfolio_route

    async def compare():
        return await asyncio.gather(get_unified_portfolio_route(), get_unified_portfolio_route("2330,2330"))

    ok, rejected = asyncio.run(compare())
    assert json.loads(ok.body)["status"] == "success"
    refused(json.loads(rejected.body), "DUPLICATE_ASSET")
    assert ok.headers["cache-control"] == rejected.headers["cache-control"] == "no-store"


def test_import_never_starts_an_allocation_poller(tmp_path):
    root = Path(__file__).resolve().parents[1]
    subprocess.run([
        sys.executable, "-c",
        "import sys, threading; sys.path.insert(0,sys.argv[1]); import core.cross_asset_orchestrator; "
        "assert not [t for t in threading.enumerate() if t.name == 'portfolio-refresh']",
        str(root),
    ], check=True, cwd=tmp_path, timeout=20)


def test_staged_server_uses_its_own_bars_and_adjusts_the_etf_only_once(paper_origin):
    from urllib.request import urlopen

    for query, end, change in [
        ("", "2026-12-18", 4.36051),
        ("?symbols=0050,0051,0052", "2026-10-22", -2.36465),
        ("?symbols=2330,2454,2317,2382", "2026-10-22", -5.74210),
        ("?symbols=2330,2454,2317,2382&cap_pct=30", "2026-10-22", -5.86195),
    ]:
        with urlopen(paper_origin + "/api/portfolio/unified" + query, timeout=20) as response:
            report = json.load(response)
        assert report["status"] == "success" and report["source"] == "demo_csv"
        assert report["end_date"] == end
        assert report["evaluation"]["curve"][-1]["hrp_pct"] == pytest.approx(change, abs=.001)
    with urlopen(paper_origin + "/api/crypto/signals", timeout=20) as response:
        assert json.load(response)["reason"] == "NO_DEMO_CRYPTO_HISTORY"
