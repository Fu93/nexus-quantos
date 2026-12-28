# -*- coding: utf-8 -*-
"""Wave C (v2.1.0) verification tests:
- Bilingual 2K Chart Engine (lang='en' PNG + offline TradingView HTML5 + XSS escaping)
- Python 3.12 & 3.13 runtime_guard compatibility
- CLI subcommands (friction, oms-audit, oms --defense fail-closed)
- Version parity across app, middleware, pyproject.toml, and package.json
- Tracked Purged-CV ML provenance sidecar SHA-256 integrity
- Dead artifact removal & community profile presence
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_version_parity_v21():
    from api.middleware.security import APP_VERSION
    from fastapi.testclient import TestClient
    import app as app_mod

    assert APP_VERSION == "2.2.0"
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "2.2.0"
    pkg = json.loads((REPO_ROOT / "frontend" / "app" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "2.2.0"

    client = TestClient(app_mod.app)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"] == "2.2.0"


def test_runtime_guard_supports_py312_and_py313(monkeypatch):
    from core import runtime_guard

    res_current = runtime_guard.check_runtime()
    assert res_current["ok"] is True
    assert not res_current["blockers"]
    assert not any("Python" in w for w in res_current["warnings"])

    monkeypatch.setattr(runtime_guard.sys, "version_info", (3, 13, 2, "final", 0))
    res_313 = runtime_guard.check_runtime()
    assert res_313["ok"] is True
    assert not res_313["blockers"]
    assert not any("Python" in w for w in res_313["warnings"])

    monkeypatch.setattr(runtime_guard.sys, "version_info", (3, 11, 9, "final", 0))
    res_311 = runtime_guard.check_runtime()
    assert res_311["ok"] is False
    assert any("Python" in b for b in res_311["blockers"])


def test_chart_engine_english_mode_and_html_escape(tmp_path, monkeypatch):
    import pandas as pd

    import core.chart_engine as charts
    from core.chart_engine import InstitutionalChartEngine, _translate_en_tag
    from core.data_router import DataRouter

    assert _translate_en_tag("強勢共振買進 / 回踩積極做多") == "Strong Confluence Buy / Pullback Long"
    assert _translate_en_tag("放量突破起攻錨點") == "Volume Breakout Anchor"

    demo_cache = REPO_ROOT / "examples" / "demo_snapshot" / "price_cache"
    bars = pd.read_csv(demo_cache / "2330.csv").query("volume > 0")

    def frozen_bars(symbol, *args, **kwargs):
        if not str(symbol).startswith("2330"):
            raise RuntimeError(f"No frozen OHLCV for {symbol}")
        return tuple(bars[key].tolist() for key in ("date", "open", "high", "low", "close", "volume"))

    analyze = charts.UnifiedAssetEngine.analyze

    def labeled_card(engine):
        card = analyze(engine)
        assert card is not None
        card.symbol = "2330 Research & Development"
        return card

    monkeypatch.setattr(charts.ta, "fetch_ohlcv", frozen_bars)
    monkeypatch.setattr(DataRouter, "get_ohlcv", staticmethod(frozen_bars))
    monkeypatch.setattr(charts.UnifiedAssetEngine, "analyze", labeled_card)
    monkeypatch.setattr(charts, "FROZEN_DEMO", True)
    monkeypatch.setattr(charts, "PRICE_CACHE_DIR", demo_cache)

    eng = InstitutionalChartEngine(data_dir=str(demo_cache), output_dir=str(tmp_path))
    png_path = eng.generate_chart(
        "2330",
        days=90,
        dark=True,
        lang="en",
        output_filename="2330_en_test.png",
        html_filename="2330_en_test.html",
    )
    assert png_path is not None
    assert Path(png_path).exists() and Path(png_path).stat().st_size > 20_000

    html_file = tmp_path / "2330_en_test.html"
    assert html_file.exists()
    content = html_file.read_text(encoding="utf-8")
    assert '<html lang="en">' in content
    assert "<title>2330 Research &amp; Development |" in content
    assert f"<dt>Last price date</dt><dd>{bars.iloc[-1]['date']}</dd>" in content
    from PIL import Image
    with Image.open(png_path) as figure:
        plan = json.loads(figure.info["QuantOS"])["trade_plan"]
    assert plan["institutional_cost"] is None and "Inst. cost" not in content
    assert "20D volume-weighted typical price" in content
    if plan["stop_loss"]:
        assert f"Stop {plan['stop_loss']:.2f}" in content
    else:
        assert "Stop 0.00" not in content
    assert "Historical study · Entry rules apply" in content
    assert "Export 4K PNG" in content
    assert "Est. volume peak" in content and "A/D line" in content


def test_chart_api_accepts_lang_param():
    from fastapi.testclient import TestClient
    import app as app_mod

    client = TestClient(app_mod.app)
    resp = client.get("/api/terminal/chart/2330?days=90&dark=true&lang=en&format=meta")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get("code") == "2330"
    if payload.get("available"):
        assert payload.get("lang") == "en"
    else:
        assert payload.get("status") == "DATA_UNAVAILABLE"


def test_cli_friction_oms_audit_and_defense_fail_closed():
    r_fric = subprocess.run(
        [sys.executable, "main.py", "friction", "--market", "LSE", "--side", "BUY", "--price", "25", "--shares", "4000"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r_fric.returncode == 0, r_fric.stderr
    fric = json.loads(r_fric.stdout)
    assert fric["market"] == "LSE"
    assert fric["tax"] == pytest.approx(500.0)   # 0.50% SDRT on £100,000 notional
    assert fric["levy"] == pytest.approx(1.0)    # £1 PTM levy > £10,000
    assert fric["commission"] == pytest.approx(50.0)

    r_audit = subprocess.run(
        [sys.executable, "main.py", "oms-audit"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r_audit.returncode == 0, r_audit.stderr
    assert "chain_valid" in r_audit.stdout or "CHAIN_VALID" in r_audit.stdout or "OMS" in r_audit.stdout

    r_def = subprocess.run(
        [sys.executable, "main.py", "oms", "--defense", "2330"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r_def.returncode != 0


def test_ml_provenance_meta_tracked_and_verified():
    model_path = REPO_ROOT / "models" / "alpha_xgboost_v1.json"
    meta_path = REPO_ROOT / "models" / "alpha_xgboost_v1.meta.json"
    assert model_path.exists()
    assert meta_path.exists()

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    actual_sha = hashlib.sha256(model_path.read_bytes()).hexdigest()
    assert meta["model_sha256"] == actual_sha
    assert meta["cv_method"] == "CombinatorialPurgedCV"
    # No local machine absolute path leaked into tracked provenance
    src_dir = str(meta.get("source_price_dir", ""))
    assert not src_dir.lower().startswith("c:")
    assert "users" not in src_dir.lower()


def test_community_profile_and_dead_artifacts_removed():
    assert (REPO_ROOT / "CODE_OF_CONDUCT.md").exists()
    assert not (REPO_ROOT / "frontend" / "sw.js").exists()
    assert not (REPO_ROOT / "docs" / "assets" / "0050_sample_2k.png").exists()
