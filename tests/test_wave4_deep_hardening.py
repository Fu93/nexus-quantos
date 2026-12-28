# -*- coding: utf-8 -*-
"""
Wave 4 Deep Hardening Regression Suite (Post-Audit Round-2).

Guards every critical quant math, PIT, risk-gate, TLS security, static-mount,
and Demo Snapshot honesty fix landed in Wave 4.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_zero_active_tls_verification_bypasses_repo_wide():
    """No production Python module may disable TLS cert verification or hostname checks."""
    offenders = []
    for folder in ("core", "api", "taiwan_strategy", "pipelines", "tools"):
        base = REPO_ROOT / folder
        if not base.exists():
            continue
        for py in base.rglob("*.py"):
            for lineno, line in enumerate(py.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if re.search(r"verify_mode\s*=\s*ssl\.CERT_NONE|check_hostname\s*=\s*False", stripped):
                    offenders.append(f"{py.relative_to(REPO_ROOT)}:{lineno}: {stripped}")
    assert not offenders, f"Active TLS bypasses found: {offenders}"


def test_zero_private_openclaw_paths_in_repo():
    """No public repo module may shell out to ~/.openclaw private workspace paths."""
    offenders = []
    for folder in ("core", "api", "taiwan_strategy", "pipelines", "tools", "scripts"):
        base = REPO_ROOT / folder
        if not base.exists():
            continue
        for py in base.rglob("*.py"):
            text = py.read_text(encoding="utf-8", errors="replace")
            if ".openclaw" in text:
                offenders.append(str(py.relative_to(REPO_ROOT)))
    assert not offenders, f"Private workspace path leaked in: {offenders}"


def test_two_sided_statutory_taiwan_futures_tax():
    """Taiwan Futures Transaction Tax Act Art. 2 levies 0.002% on BOTH buy and sell legs."""
    from core.institutional_friction_engine import TaiwanFrictionEngine, InstrumentType
    from core.trading_constants import INDEX_FUTURES_TAX_RATE

    assert TaiwanFrictionEngine.calculate_transaction_tax(InstrumentType.INDEX_FUTURES, is_sell=False) == INDEX_FUTURES_TAX_RATE
    assert TaiwanFrictionEngine.calculate_transaction_tax(InstrumentType.INDEX_FUTURES, is_sell=True) == INDEX_FUTURES_TAX_RATE

    eng = TaiwanFrictionEngine()
    cost = eng.evaluate_order_cost(
        instrument=InstrumentType.INDEX_FUTURES,
        is_sell=False,
        price=22000.0,
        shares=200.0,
        adv_shares=100_000.0,
        daily_vol=0.015,
    )
    # 1-contract futures commission must be ~NT$50 (not 0.1425% equity rate = NT$6,270)
    assert cost["commission"] <= 200.0
    assert cost["tax"] == pytest.approx(22000.0 * 200.0 * INDEX_FUTURES_TAX_RATE, rel=1e-4)


def test_circuit_breaker_and_drawdown_guard_fail_closed_on_nan():
    """NaN or negative equity must never bypass CircuitBreaker or DrawdownGuard."""
    from core.circuit_breaker import CircuitBreaker
    from taiwan_strategy.risk.drawdown_control import DrawdownGuard

    cb = CircuitBreaker()
    ok, _reason = cb.check_pre_trade(float("nan"))
    assert ok is False
    force_close, _r2 = cb.check_position(-100.0, float("nan"))
    assert force_close is True

    dg = DrawdownGuard(peak_equity=1_000_000.0, current_equity=1_000_000.0)
    state = dg.update(float("nan"))
    assert state == "HALTED"
    assert dg.can_open_new is False


def test_regulatory_guardrail_fails_closed_when_db_missing(tmp_path):
    """Missing institutional.db must return DATA_UNAVAILABLE (fail-closed), never NORMAL."""
    from core.regulatory_guardrail import check_regulatory_risk

    res = check_regulatory_risk("2330", db_path=str(tmp_path / "nonexistent.db"))
    assert res["status"] == "DATA_UNAVAILABLE"
    assert res["is_disqualified"] is True
    assert res["risk_multiplier"] == 0.0


def test_margin_chip_3d_short_diff_uses_diff_column_not_cumulative_balance(tmp_path):
    """Use real rows whose changes and balances have very different totals."""
    from core.db_helper import db_session
    from core.margin_chip_engine import get_stock_margin_profile

    path = tmp_path / "margin.db"
    with db_session(path) as db:
        db.execute("CREATE TABLE margin_daily(date, stock_id, short_balance, short_diff)")
        db.executemany("INSERT INTO margin_daily VALUES (?, '2330', ?, ?)", [
            ("2026-12-18", 500, 100), ("2026-12-21", 508, 8),
            ("2026-12-22", 503, -5), ("2026-12-23", 507, 4),
        ])
    profile = get_stock_margin_profile("2330", path, as_of_date="2026-12-23")
    assert profile["short_diff_3d"] == 7
    assert profile["short_diff_5d"] is None


def test_backtest_position_has_regime_at_entry_field():
    """Position dataclass must define regime_at_entry so T1_pullback_limit stop-out never raises AttributeError."""
    from taiwan_strategy.backtest.engine import Position

    pos = Position(
        stock_id="2330",
        entry_date="2026-01-05",
        entry_price=1000.0,
        shares=1000,
        entry_value=1_000_000.0,
        stop_price=950.0,
        trailing_stop=0.0,
        position_sizing_mult=1.0,
        regime_at_entry="bull",
    )
    assert pos.regime_at_entry == "bull"


def test_unified_engine_staged_entry_never_bypasses_disposition_or_cb():
    """staged_entry guard in core/unified_engine.py must block DISPOSITION, is_cb, and regime_mult <= 0."""
    src = (REPO_ROOT / "core" / "unified_engine.py").read_text(encoding="utf-8")
    assert "(not is_disqualified_reg)" in src
    assert "(not is_cb)" in src
    assert "(regime_mult > 0)" in src
    assert "or confidence >= 75.0" not in src


def test_barra_eigenfactor_adjustment_compresses_top_eigenvalue_and_expands_bottom():
    """Barra GEM3 eigenfactor adjustment must compress rank-1 (largest) and expand rank-K (smallest)."""
    from core.barra_risk_model import BarraRiskModel

    rng = np.random.default_rng(42)
    f_rets = rng.normal(0.0, 0.01, size=(120, 6))
    model = BarraRiskModel()
    cov_no_adj = model.compute_shrunk_covariance(f_rets, enable_eigenfactor_adj=False)
    cov_adj = model.compute_shrunk_covariance(f_rets, enable_eigenfactor_adj=True)
    eig_raw = np.sort(np.linalg.eigvalsh(cov_no_adj))[::-1]
    eig_adj = np.sort(np.linalg.eigvalsh(cov_adj))[::-1]
    # Ratio of largest to smallest eigenvalue (condition number) should narrow, not explode
    assert (eig_adj[0] / eig_adj[-1]) < (eig_raw[0] / eig_raw[-1])


def test_cpcv_embargo_excludes_post_test_bar_and_pbo_supports_two_configs():
    """CombinatorialPurgedCV embargo must start at c_indices[-1] + 1; PBO midrank must work for N=2."""
    from core.anti_overfitting import CombinatorialPurgedCV, ProbabilityOfBacktestOverfitting

    cpcv = CombinatorialPurgedCV(n_splits=4, n_test_splits=1, embargo_pct=0.05)
    t = np.arange(40)
    for train_idx, test_idx in cpcv.split(t, t):
        end_bar = int(test_idx[-1])
        if end_bar + 1 < 40:
            assert (end_bar + 1) not in set(train_idx)

    rng = np.random.default_rng(7)
    good = rng.normal(0.01, 0.005, size=60)
    bad = rng.normal(-0.01, 0.005, size=60)
    res = ProbabilityOfBacktestOverfitting.calculate_pbo(np.column_stack([good, bad]), n_splits=4, n_test_splits=1)
    assert res["pbo"] == 0.0
    assert res["is_overfit"] is False


def test_static_mount_blocks_frontend_app_source_exposure():
    """/static/{path} must serve allowlisted terminal assets and refuse frontend/app/src source files."""
    from fastapi.testclient import TestClient
    import app as app_mod

    client = TestClient(app_mod.app)
    r_ok = client.get("/static/shared.css")
    assert r_ok.status_code == 200
    assert r_ok.headers.get("x-content-type-options") == "nosniff"
    assert r_ok.headers.get("x-frame-options") == "SAMEORIGIN"

    r_blocked = client.get("/static/app/src/App.tsx")
    assert r_blocked.status_code == 404
    r_pkg = client.get("/static/app/package.json")
    assert r_pkg.status_code == 404


def test_report_health_recognizes_frozen_demo_snapshot_marker(tmp_path):
    """When data/DEMO_SNAPSHOT.json is present, build_report_health evaluates against frozen as_of_date cleanly."""
    from api.services.report_health_service import build_report_health

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "DEMO_SNAPSHOT.json").write_text(
        json.dumps({
            "mode": "FROZEN_HISTORICAL_DEMO_SNAPSHOT",
            "as_of_date": "2026-12-22",
            "source": "examples/demo_snapshot/",
        }),
        encoding="utf-8",
    )
    (data_dir / "daily_chain_report.json").write_text(
        json.dumps({
            "target_date": "2026-12-22",
            "overall_status": "ok",
            "generated_at": "2026-12-22T17:55:00",
            "degraded_domains": [],
            "domains": [{"domain": "calendar", "status": "ok", "latest": "2026-12-22"}],
        }),
        encoding="utf-8",
    )
    (data_dir / "fundamentals_status.json").write_text(
        json.dumps({
            "status": "complete",
            "reason": "COMPLETE",
            "generated_at": "2026-12-22T17:54:38",
            "universe_size": 12,
            "both_covered": 12,
            "missing_both": 0,
            "coverage_pct": 100.0,
        }),
        encoding="utf-8",
    )
    report = build_report_health(tmp_path)
    assert report["ok"] is True
    assert report["stale"] is False
    assert report["snapshot_mode"]["is_demo"] is True
    assert report["snapshot_mode"]["as_of_date"] == "2026-12-22"
