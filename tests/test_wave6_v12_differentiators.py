# -*- coding: utf-8 -*-
"""
tests/test_wave6_v12_differentiators.py
================================================================================
End-to-end verification tests for Wave 6 (v1.2.0) Top-1% Institutional Quant
Differentiators:
  - Pillar 6A: Pluggable Global MarketSpec Registry (TWSE / LSE / US / BINANCE_PERP)
               + Friction Engine + FastAPI `/api/market/specs` & `/api/market/friction_quote`
  - Pillar 6B: Deterministic SHA-256 Hash-Chained OMS Audit Journal
               + FastAPI `/api/terminal/oms/audit_journal`
  - Pillar 6C: Hierarchical Risk Parity (Lopez de Prado 2016)
               + `BlackLittermanOptimizer.optimize(objective="HRP")`
               + `TerminalPortfolioService.optimize_portfolio` side-by-side `hrp_comparison`
  - Pillar 6D: Reproducible Purged-CV ML Training Pipeline (`tools/train_alpha_model.py`)
               + Sidecar Model Provenance & Staleness Guard (`alpha_model.model_capability`)
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.hrp_optimizer import HierarchicalRiskParityOptimizer
from core.institutional_friction_engine import TaiwanFrictionEngine
from core.market_spec import (
    MARKET_REGISTRY,
    evaluate_cross_market_cost,
    get_market_spec,
    list_market_specs,
)
from core.portfolio_optimizer import BlackLittermanOptimizer


# ---------------------------------------------------------------------------
# Pillar 6A: Global Pluggable MarketSpec Registry & API
# ---------------------------------------------------------------------------

def test_market_spec_registry_statutory_fees():
    specs = {s["code"] for s in list_market_specs()}
    assert {"TWSE", "LSE", "US", "BINANCE_PERP"}.issubset(specs)

    # TWSE equity sell carries 0.30% securities transaction tax; ETF carries 0.10%
    tw_eq_sell = evaluate_cross_market_cost("TWSE", 1000.0, 1000, is_sell=True)
    assert math.isclose(tw_eq_sell["tax"], 3000.0, rel_tol=1e-6)

    tw_etf_sell = evaluate_cross_market_cost("TWSE", 180.0, 1000, is_sell=True, is_etf=True)
    assert math.isclose(tw_etf_sell["tax"], 180.0, rel_tol=1e-6)

    # LSE buy > GBP 10,000 incurs 0.50% SDRT + GBP 1.00 PTM levy; sell incurs GBP 1.00 PTM, 0 SDRT
    lse_buy = evaluate_cross_market_cost("LSE", 25.0, 4000, is_sell=False)
    assert lse_buy["currency"] == "GBP"
    assert math.isclose(lse_buy["tax"], 500.0, rel_tol=1e-6)
    assert math.isclose(lse_buy["levy"], 1.0, rel_tol=1e-6)

    lse_sell = evaluate_cross_market_cost("LSE", 25.0, 4000, is_sell=True)
    assert math.isclose(lse_sell["tax"], 0.0, abs_tol=1e-9)
    assert math.isclose(lse_sell["levy"], 1.0, rel_tol=1e-6)

    # US sell incurs SEC Section 31 fee + FINRA TAF (capped at $8.30); buy has 0 regulatory tax
    us_buy = evaluate_cross_market_cost("US", 200.0, 500, is_sell=False)
    assert us_buy["tax"] == 0.0
    assert us_buy["levy"] == 0.0

    us_sell = evaluate_cross_market_cost("US", 200.0, 500, is_sell=True)
    assert (us_sell["tax"] + us_sell["levy"]) > 0.0
    assert us_sell["tick_size"] == 0.01

    # US sub-$1 tick size obeys RegNMS Rule 612 ($0.0001)
    assert get_market_spec("US").tick_size(0.75) == 0.0001

    # Binance Perpetual USDT-M VIP0 taker fee = 5 bps, maker fee = 2 bps
    perp = TaiwanFrictionEngine().evaluate_market_order_cost(
        market="BINANCE_PERP", price=50000.0, shares=2.0, is_sell=True
    )
    assert math.isclose(perp["statutory_bps"], 5.0, rel_tol=1e-4)
    perp_maker = evaluate_cross_market_cost("BINANCE_PERP", 50000.0, 2.0, is_sell=False, is_maker=True)
    assert math.isclose(perp_maker["statutory_bps"], 2.0, rel_tol=1e-4)


def test_market_spec_unknown_market_fails_closed():
    with pytest.raises(ValueError):
        get_market_spec("UNKNOWN_EXCHANGE")


def test_api_market_specs_and_friction_quote():
    from app import app

    client = TestClient(app)
    r_specs = client.get("/api/market/specs")
    assert r_specs.status_code == 200
    payload = r_specs.json()
    assert len(payload["markets"]) == len(MARKET_REGISTRY)

    r_quote = client.get(
        "/api/market/friction_quote",
        params={"market": "LSE", "side": "BUY", "price": 25.0, "shares": 4000},
    )
    assert r_quote.status_code == 200
    q = r_quote.json()["data"]
    assert q["market"] == "LSE"
    assert math.isclose(q["tax"], 500.0, rel_tol=1e-6)
    assert math.isclose(q["levy"], 1.0, rel_tol=1e-6)

    r_bad = client.get(
        "/api/market/friction_quote",
        params={"market": "MARS_EX", "side": "BUY", "price": 100.0, "shares": 10},
    )
    assert r_bad.status_code == 400


# ---------------------------------------------------------------------------
# Pillar 6B: Hash-Chained OMS Audit Journal API
# ---------------------------------------------------------------------------

def test_api_terminal_oms_audit_journal_endpoint():
    from app import app

    client = TestClient(app)
    resp = client.get("/api/terminal/oms/audit_journal?limit=25")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "success"
    data = payload["data"]
    assert data["chain_valid"] is True
    assert "head_hash" in data


# ---------------------------------------------------------------------------
# Pillar 6C: Hierarchical Risk Parity (Lopez de Prado 2016)
# ---------------------------------------------------------------------------

def _sample_correlated_returns():
    # Two tightly correlated semiconductor-like series + two defensive/uncorrelated series
    r_semi_a = [0.02 * math.sin(i * 0.31) + 0.004 * math.cos(i * 0.7) for i in range(90)]
    r_semi_b = [0.019 * math.sin(i * 0.31 + 0.05) + 0.003 * math.sin(i * 1.1) for i in range(90)]
    r_def_a = [0.006 * math.cos(i * 0.19) for i in range(90)]
    r_def_b = [-0.007 * math.sin(i * 0.13) + 0.002 * math.cos(i * 0.5) for i in range(90)]
    return ["2330", "2454", "2412", "2881"], [r_semi_a, r_semi_b, r_def_a, r_def_b]


def test_hrp_optimizer_invariants_and_diversification():
    syms, rets = _sample_correlated_returns()
    hrp = HierarchicalRiskParityOptimizer.from_returns(
        symbols=syms,
        historical_returns=rets,
        linkage_method="single",
    )
    res = hrp.optimize(max_single_weight=0.45)

    assert len(res.weights) == len(syms)
    assert math.isclose(sum(res.weights), 1.0, abs_tol=1e-5)
    assert all(0.0 <= w <= 0.45 + 1e-6 for w in res.weights)
    assert set(res.ordered_symbols) == set(syms)
    assert res.diversification_ratio >= 1.0
    assert res.effective_n >= 1.0

    # Lower-volatility defensive assets should receive more weight than high-vol correlated semis
    w_map = dict(zip(res.symbols, res.weights))
    assert (w_map["2412"] + w_map["2881"]) > (w_map["2330"] + w_map["2454"])


def test_black_litterman_optimizer_supports_hrp_objective():
    syms, rets = _sample_correlated_returns()
    bl = BlackLittermanOptimizer(
        symbols=syms,
        historical_returns=rets,
        market_caps=[50e12, 2e12, 1e12, 1e12],
        confidence_scores=[80.0, 75.0, 60.0, 62.0],
    )
    res = bl.optimize(objective="HRP", max_single_weight=0.40)
    assert res.objective == "HRP"
    assert res.solver_name.startswith("hrp_")
    assert math.isclose(sum(res.weights), 1.0, abs_tol=1e-4)
    assert max(res.weights) <= 0.40 + 1e-5


def test_hrp_fails_closed_on_invalid_inputs():
    with pytest.raises(ValueError):
        HierarchicalRiskParityOptimizer.from_returns(["2330"], [[0.01] * 20])
    with pytest.raises(ValueError):
        HierarchicalRiskParityOptimizer.from_returns(["2330", "2454"], [[0.01, float("nan")] * 5, [0.01] * 10])


# ---------------------------------------------------------------------------
# Pillar 6D: Reproducible Purged-CV ML Training & Provenance Guard
# ---------------------------------------------------------------------------

def test_purged_cv_panel_and_provenance_reader_offline(tmp_path: Path, monkeypatch):
    """Runs in lean CI environments without optional .[ml] xgboost installed."""
    import pandas as pd
    from core.anti_overfitting import CombinatorialPurgedCV
    from taiwan_strategy.ml import alpha_model
    from tools.train_alpha_model import build_training_panel, load_price_panel

    demo_dir = Path(__file__).resolve().parent.parent / "examples" / "demo_snapshot" / "price_cache"
    panel = load_price_panel(demo_dir, max_symbols=6)
    assert len(panel) >= 4

    dataset = build_training_panel(panel, horizon_days=10, stride_days=5)
    assert len(dataset) >= 80
    assert {"stock_id", "date", "label_end_date", "target", "ret_5d", "ret_20d"}.issubset(dataset.columns)

    event_times = pd.to_datetime(dataset["date"]).astype("int64").to_numpy()
    label_end_times = pd.to_datetime(dataset["label_end_date"]).astype("int64").to_numpy()
    folds = list(CombinatorialPurgedCV(n_splits=4, n_test_splits=1, embargo_pct=0.02).split(event_times, label_end_times))
    assert len(folds) >= 3
    for tr_idx, te_idx in folds:
        assert len(tr_idx) > 0 and len(te_idx) > 0
        # Verify strict disjointness between purged train set and test set
        assert set(tr_idx.tolist()).isdisjoint(set(te_idx.tolist()))

    # Verify sidecar provenance reader handles valid fresh metadata, stale metadata, and missing metadata
    tmp_meta = tmp_path / "alpha_test.meta.json"
    monkeypatch.setattr(alpha_model, "MODEL_META_PATH", tmp_meta)

    missing_prov = alpha_model._read_model_provenance()
    assert missing_prov["meta_present"] is False
    assert missing_prov["stale_warning"] is True

    from datetime import datetime, timezone

    tmp_meta.write_text(
        json.dumps(
            {
                "cv_method": "CombinatorialPurgedCV",
                "train_start": "2025-11-26",
                "train_end": "2026-12-07",
                "trained_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "n_samples": 1357,
                "oos_rank_ic_mean": 0.041,
                "feature_schema": ["ret_5d", "ret_20d"],
            }
        ),
        encoding="utf-8",
    )
    valid_prov = alpha_model._read_model_provenance(stale_threshold_days=180)
    assert valid_prov["meta_present"] is True
    assert valid_prov["cv_method"] == "CombinatorialPurgedCV"
    assert valid_prov["oos_rank_ic_mean"] == 0.041
    assert valid_prov["stale_warning"] is False


def test_purged_cv_training_pipeline_full_xgboost(tmp_path: Path, monkeypatch):
    pytest.importorskip("xgboost")
    from taiwan_strategy.ml import alpha_model
    from tools.train_alpha_model import run_purged_cv_training

    demo_dir = Path(__file__).resolve().parent.parent / "examples" / "demo_snapshot" / "price_cache"
    tmp_model = tmp_path / "alpha_test.json"
    tmp_meta = tmp_path / "alpha_test.meta.json"

    report = run_purged_cv_training(
        price_dir=demo_dir,
        horizon_days=10,
        stride_days=5,
        n_splits=4,
        n_test_splits=1,
        embargo_pct=0.02,
        min_samples=80,
        save_artifacts=True,
        model_path=tmp_model,
        meta_path=tmp_meta,
    )
    assert report["cv_method"] == "CombinatorialPurgedCV"
    assert report["cpcv_folds_evaluated"] >= 2
    assert report["saved"] is True
    assert tmp_model.is_file()
    assert tmp_meta.is_file()
    assert isinstance(report["model_sha256"], str) and len(report["model_sha256"]) == 64

    # Verify alpha_model.model_capability() reads sidecar provenance accurately
    monkeypatch.setattr(alpha_model, "MODEL_PATH", tmp_model)
    monkeypatch.setattr(alpha_model, "MODEL_META_PATH", tmp_meta)
    alpha_model._CAPABILITY_CACHE["key"] = None
    cap = alpha_model.model_capability()
    assert cap["available"] is True
    assert cap["provenance"]["meta_present"] is True
    assert cap["provenance"]["cv_method"] == "CombinatorialPurgedCV"
    assert cap["provenance"]["stale_warning"] is False

    # Verify missing provenance metadata sets honest stale_warning=True without faking
    tmp_meta.unlink()
    alpha_model._CAPABILITY_CACHE["key"] = None
    cap_no_meta = alpha_model.model_capability()
    assert cap_no_meta["available"] is True
    assert cap_no_meta["provenance"]["meta_present"] is False
    assert cap_no_meta["provenance"]["stale_warning"] is True
