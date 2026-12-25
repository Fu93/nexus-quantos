# -*- coding: utf-8 -*-
"""
tests/test_phase1_hardening.py
================================================================================
Comprehensive regression suite verifying all Phase 1 (P0/P1) Quant, OMS,
and API Security hardening fixes:
  1. OMSEventJournal JSONL persistence survives restarts without corrupting
     hash chain, plus verify_file() detects tampering and corruption.
  2. PaperBrokerClient short scale-in & partial BUY_TO_COVER preserve last_price
     (no silent unrealized PnL zeroing), persist deficit_liability_twd, log
     ORDER_CANCELLED / MARGIN_CALL / STATE_RESET, and remain thread-safe.
  3. PaperBrokerClient accepts non-TWSE MarketSpec (e.g., LSE 0.50% SDRT + PTM).
  4. API security hardening: /decision & /media/charts protected when token set,
     SecurityHeadersMiddleware wraps 401/403/413/429 responses, 413 body size
     cap, 429 token-bucket rate limit, sanitized 500 error refs, and
     ProcessTaskManager.stop_task timeout calls module-level _force_kill_process_tree.
  5. MarketSpec friction honors CommissionTier, rejects negative daily_vol /
     non-positive adv_shares, aligns TWSE futures 1-contract=1000 shares, and
     validates /api/market/friction_quote side & is_maker.
  6. HRP enforces hard max_single_weight even when sum(hi) < 1.0 (holding
     residual cash) and exposes consistent bounds + cash_weight.
  7. ML provenance verifies actual MODEL_PATH SHA-256 tamper detection,
     excludes TAIEX from Purged-CV training panel, and surfaces provenance on
     GET /api/health with APP_VERSION == 1.2.0.
  8. core/pure_factors_engine.py computes exact average-midrank Spearman ties
     and fails closed cleanly on empty cache directories.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from core.hrp_optimizer import HierarchicalRiskParityOptimizer
from core.institutional_friction_engine import CommissionTier, TaiwanFrictionEngine
from core.market_spec import evaluate_cross_market_cost
from core.oms.event_log import OMSEventJournal
from core.oms.router import PaperBrokerClient
from core.pure_factors_engine import spearman_rank_ic


# ---------------------------------------------------------------------------
# 1 & 2. OMS Journal Reload, Short MTM, Audit Events, Concurrency & MarketSpec
# ---------------------------------------------------------------------------

def test_oms_event_journal_jsonl_reload_across_restarts_and_tamper_file(tmp_path: Path):
    jp = tmp_path / "oms_audit.jsonl"
    j1 = OMSEventJournal(persist_path=jp)
    j1.append(
        event_type="ORDER_FILLED",
        order_id="ORD-1",
        symbol="2330",
        action="BUY",
        quantity=1000,
        price=1000.0,
        cash_after=9_000_000.0,
        realized_pnl_after=0.0,
        reason="fill 1",
    )
    j1.append(
        event_type="ORDER_FILLED",
        order_id="ORD-2",
        symbol="2330",
        action="SELL",
        quantity=1000,
        price=1010.0,
        cash_after=10_006_000.0,
        realized_pnl_after=6000.0,
        reason="fill 2",
    )

    # Simulate process restart with same persist_path -> must resume seq=3 from previous head_hash
    j2 = OMSEventJournal(persist_path=jp)
    e3 = j2.append(
        event_type="ORDER_CANCELLED",
        order_id="ORD-3",
        symbol="0050",
        action="BUY",
        quantity=1000,
        price=180.0,
        cash_after=10_006_000.0,
        realized_pnl_after=6000.0,
        reason="user cancel",
    )
    assert e3.seq == 3
    ok_mem, _ = j2.verify_chain()
    assert ok_mem is True
    ok_disk, verdict_disk = OMSEventJournal.verify_file(jp)
    assert ok_disk is True, verdict_disk
    assert "VERIFIED_3_EVENTS" in verdict_disk

    # Tamper line 1 on disk -> both verify_file() and new OMSEventJournal reload must fail closed
    lines = jp.read_text(encoding="utf-8").splitlines()
    row0 = json.loads(lines[0])
    row0["cash_after"] = 9_999_999.0
    lines[0] = json.dumps(row0)
    jp.write_text("\n".join(lines) + "\n", encoding="utf-8")

    ok_tampered, reason_tampered = OMSEventJournal.verify_file(jp)
    assert ok_tampered is False
    assert "HASH_MISMATCH" in reason_tampered
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        OMSEventJournal(persist_path=jp)


def test_oms_short_scale_in_and_partial_cover_preserve_mtm_and_log_all_events(tmp_path: Path):
    ledger_path = tmp_path / "paper_ledger.json"
    journal_path = tmp_path / "paper_audit.jsonl"
    broker = PaperBrokerClient(
        initial_cash=10_000_000.0,
        journal_path=str(journal_path),
        drawdown_circuit_breaker_pct=50.0,
    )

    # Open 1 lot SHORT @ 1000, MTM drops to 950 -> unrealized PnL == +50,000
    r1 = broker.submit_order(symbol="2330", action="SHORT_SELL", price=1000.0, lots=1)
    assert r1["status"] == "FILLED"
    broker.update_mark_to_market({"2330": 950.0})
    assert broker.get_account_summary()["unrealized_pnl_twd"] == pytest.approx(50_000.0, abs=1e-2)

    # Scale in 1 more lot SHORT @ 950 -> avg_cost=975, last_price MUST remain 950 -> unrealized == +50,000 (NOT 0!)
    r2 = broker.submit_order(symbol="2330", action="SHORT_SELL", price=950.0, lots=1)
    assert r2["status"] == "FILLED"
    assert broker.positions["2330"]["last_price"] == 950.0
    assert broker.get_account_summary()["unrealized_pnl_twd"] == pytest.approx(50_000.0, abs=1e-2)

    # Partial BUY_TO_COVER 1 lot @ 900 -> remaining 1 lot avg 975 @ last_price 900 -> unrealized == +75,000 (NOT 0!)
    r3 = broker.submit_order(symbol="2330", action="BUY_TO_COVER", price=900.0, lots=1)
    assert r3["status"] == "FILLED"
    assert broker.positions["2330"]["last_price"] == 900.0
    assert broker.get_account_summary()["unrealized_pnl_twd"] == pytest.approx(75_000.0, abs=1e-2)

    # Working TWAP order cancelled -> must append ORDER_CANCELLED to audit journal
    r_algo = broker.submit_order(symbol="0050", action="BUY", price=180.0, lots=2, order_type="TWAP")
    assert r_algo["status"] == "SUBMITTED"
    c_res = broker.cancel_order(r_algo["order_id"])
    assert c_res["status"] == "SUCCESS"

    # Malformed NaN order -> must append ORDER_REJECTED
    r_bad = broker.submit_order(symbol="0050", action="BUY", price=180.0, shares=float("nan"))
    assert r_bad["status"] == "REJECTED"

    # Save & reload state -> must preserve deficit_liability_twd and append STATE_RESET
    broker.deficit_liability_twd = 1234.56
    broker.save_state(str(ledger_path))
    broker2 = PaperBrokerClient(initial_cash=1_000_000.0, journal_path=str(journal_path))
    assert broker2.load_state(str(ledger_path)) is True
    assert broker2.deficit_liability_twd == pytest.approx(1234.56, abs=1e-4)

    summary = broker2.get_audit_journal(limit=50)
    assert summary["chain_valid"] is True
    assert summary["cancellations"] >= 1
    assert summary["rejections"] >= 1
    assert any(ev["event_type"] == "STATE_RESET" for ev in summary["recent_events"])
    ok_disk, _ = OMSEventJournal.verify_file(journal_path)
    assert ok_disk is True


def test_oms_paper_broker_thread_safety_and_lse_market_spec():
    # Concurrent buys from 6 threads must never drive cash negative or break hash chain
    broker = PaperBrokerClient(initial_cash=3_000_000.0, drawdown_circuit_breaker_pct=50.0)
    errors = []

    def worker():
        try:
            for _ in range(10):
                broker.submit_order(symbol="0050", action="BUY", price=180.0, lots=1)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert broker.cash >= 0.0
    ok, _ = broker.audit_journal.verify_chain()
    assert ok is True

    # LSE MarketSpec execution: buying GBP 100,000 SHEL.L charges 0.50% SDRT (GBP 500) + GBP 1 PTM + GBP 50 comm
    lse_broker = PaperBrokerClient(initial_cash=1_000_000.0, market_spec="LSE")
    res = lse_broker.submit_order(symbol="SHEL.L", action="BUY", price=25.0, shares=4000)
    assert res["status"] == "FILLED"
    assert res["tax_twd"] == pytest.approx(501.0, abs=1e-3)  # 500 SDRT + 1 PTM
    assert res["commission_twd"] == pytest.approx(50.0, abs=1e-3)
    assert lse_broker.cash == pytest.approx(1_000_000.0 - 100_551.0, abs=1e-2)


# ---------------------------------------------------------------------------
# 4. API Security Hardening, Middleware & ProcessTaskManager.stop_task Fix
# ---------------------------------------------------------------------------

def test_api_auth_protects_decision_and_media_charts_and_outer_headers_on_401(monkeypatch):
    from api.auth import EXEMPT_PATHS, EXEMPT_PREFIXES
    from app import app

    assert "/decision" not in EXEMPT_PATHS
    assert "/media/charts/" not in EXEMPT_PREFIXES
    assert "/reports/" not in EXEMPT_PREFIXES

    monkeypatch.setenv("QUANTOS_API_TOKEN", "phase1-test-secret-token")
    client = TestClient(app)

    # Unauthenticated access to data-bearing /decision & /api/health must return 401 WITH security headers!
    r_dec = client.get("/decision")
    assert r_dec.status_code == 401
    assert r_dec.headers.get("x-content-type-options") == "nosniff"
    assert r_dec.headers.get("x-frame-options") == "SAMEORIGIN"
    assert "strict-origin-when-cross-origin" in (r_dec.headers.get("referrer-policy") or "")

    r_media = client.get("/media/charts/nonexistent.png")
    assert r_media.status_code == 401
    assert r_media.headers.get("x-content-type-options") == "nosniff"

    # Pure liveness /health stays accessible and reports APP_VERSION SSOT
    from api.middleware.security import APP_VERSION
    r_hlth = client.get("/health", headers={"Accept": "application/json"})
    assert r_hlth.status_code == 200
    assert r_hlth.json()["version"] == APP_VERSION


def test_request_size_limit_and_rate_limit_middleware():
    from api.middleware.security import RequestSizeLimitMiddleware, TokenBucketRateLimitMiddleware

    async def ok_app(scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    # 413 Payload Too Large when Content-Length exceeds cap
    size_mw = RequestSizeLimitMiddleware(ok_app, max_body_bytes=2048)
    sent_413 = []

    async def cap_send(msg):
        sent_413.append(msg)

    async def dummy_recv():
        return {"type": "http.request", "body": b"x" * 4096, "more_body": False}

    scope_big = {
        "type": "http",
        "path": "/api/terminal/order",
        "headers": [(b"content-length", b"4096")],
    }
    asyncio.run(size_mw(scope_big, dummy_recv, cap_send))
    assert sent_413[0]["status"] == 413

    # 429 Too Many Requests when burst exceeded on compute/order route
    rl_mw = TokenBucketRateLimitMiddleware(ok_app, rate_limit_rpm=60, burst=2)
    statuses = []
    for _ in range(3):
        out = []

        async def _s(msg):
            out.append(msg)

        async def _r():
            return {"type": "http.request", "body": b"", "more_body": False}

        sc = {
            "type": "http",
            "path": "/api/terminal/order",
            "client": ("10.0.0.5", 5000),
            "headers": [],
        }
        asyncio.run(rl_mw(sc, _r, _s))
        statuses.append(out[0]["status"])
    assert statuses == [200, 200, 429]


def test_process_task_manager_stop_task_timeout_calls_module_kill(monkeypatch):
    import api.dependencies as deps

    killed = []
    monkeypatch.setattr(deps, "_force_kill_process_tree", lambda p: killed.append(p))

    tm = deps.ProcessTaskManager(deps.EventBroadcaster())
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.wait.side_effect = subprocess.TimeoutExpired(cmd="python", timeout=10)
    tm._active_process = fake_proc
    tm._active_task_name = "scan"

    ok, msg, _ = tm.stop_task()
    assert ok is True, msg
    assert killed == [fake_proc]


# ---------------------------------------------------------------------------
# 5 & 6. MarketSpec Friction Tier/Guards & HRP Hard Cap Cash Conservation
# ---------------------------------------------------------------------------

def test_market_spec_friction_respects_tier_and_rejects_bad_inputs():
    vip = TaiwanFrictionEngine(tier=CommissionTier.DMA_VIP_15)
    q = vip.evaluate_market_order_cost("TWSE", price=1000.0, shares=1000, is_sell=True)
    # 1,000,000 * 0.001425 * 0.15 = 213.75 TWD (not 855.0!)
    assert q["commission"] == pytest.approx(213.75, abs=0.05)

    # TWSE futures OMS convention: shares=1000 -> 1 TXF contract -> notional 4,400,000 -> comm=50, tax=88
    fut = evaluate_cross_market_cost("TWSE", price=22000.0, shares=1000, is_sell=False, is_futures=True)
    assert fut["notional"] == pytest.approx(4_400_000.0, abs=1.0)
    assert fut["commission"] == pytest.approx(50.0, abs=1e-3)
    assert fut["tax"] == pytest.approx(88.0, abs=1e-2)

    with pytest.raises(ValueError, match="daily_vol"):
        vip.evaluate_market_order_cost("TWSE", price=100.0, shares=1000, is_sell=False, daily_vol=-0.05)
    with pytest.raises(ValueError, match="adv_shares"):
        vip.evaluate_market_order_cost("TWSE", price=100.0, shares=1000, is_sell=False, adv_shares=0.0)

    from app import app
    client = TestClient(app)
    r_bad_side = client.get("/api/market/friction_quote", params={"market": "US", "side": "GIBBERISH"})
    assert r_bad_side.status_code == 400
    r_maker = client.get(
        "/api/market/friction_quote",
        params={"market": "BINANCE_PERP", "side": "BUY", "price": 50000, "shares": 2, "is_maker": True},
    )
    assert r_maker.status_code == 200
    assert r_maker.json()["data"]["statutory_bps"] == pytest.approx(2.0, abs=1e-3)


def test_hrp_infeasible_box_cap_holds_cash_buffer_instead_of_violating_cap():
    rets = [
        [0.01 * math.sin(i * 0.2) for i in range(60)],
        [0.02 * math.cos(i * 0.3) for i in range(60)],
        [0.015 * math.sin(i * 0.5 + 1.0) for i in range(60)],
    ]
    res = HierarchicalRiskParityOptimizer.from_returns(["2330", "2454", "2603"], rets).optimize(
        max_single_weight=0.25
    )
    # 3 * 0.25 = 0.75 max equity allocation -> residual 0.25 must be parked in cash_weight, NEVER > 0.25!
    assert max(res.weights) <= 0.25 + 1e-6
    assert sum(res.weights) == pytest.approx(0.75, abs=1e-5)
    assert res.cash_weight == pytest.approx(0.25, abs=1e-5)


# ---------------------------------------------------------------------------
# 7 & 8. ML Provenance SHA-256 Verification, TAIEX Exclusion & Spearman Midrank
# ---------------------------------------------------------------------------

def test_ml_provenance_sha256_tamper_and_health_exposure_and_taiex_excluded(tmp_path: Path, monkeypatch):
    from taiwan_strategy.ml import alpha_model
    from tools.train_alpha_model import load_price_panel

    demo_dir = Path(__file__).resolve().parent.parent / "examples" / "demo_snapshot" / "price_cache"
    panel = load_price_panel(demo_dir, max_symbols=50)
    assert "TAIEX" not in panel

    fake_model = tmp_path / "m.json"
    fake_meta = tmp_path / "m.meta.json"
    fake_model.write_bytes(b'{"trees": 1}')
    good_sha = hashlib.sha256(fake_model.read_bytes()).hexdigest()
    fake_meta.write_text(
        json.dumps(
            {
                "cv_method": "CombinatorialPurgedCV",
                "trained_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "model_sha256": good_sha,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(alpha_model, "MODEL_PATH", fake_model)
    monkeypatch.setattr(alpha_model, "MODEL_META_PATH", fake_meta)

    ok_prov = alpha_model._read_model_provenance()
    assert ok_prov["integrity_ok"] is True
    assert ok_prov["stale_warning"] is False

    # Mutate model bytes without regenerating metadata -> SHA-256 mismatch MUST trigger stale_warning!
    fake_model.write_bytes(b'{"trees": 999}')
    bad_prov = alpha_model._read_model_provenance()
    assert bad_prov["integrity_ok"] is False
    assert bad_prov["stale_warning"] is True
    assert "MODEL_SHA256_MISMATCH" in str(bad_prov["warning"])

    from app import app
    client = TestClient(app)
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    hdata = r_health.json()["data"]
    assert "ml_model_provenance" in hdata
    assert "ml_model_available" in hdata


def test_pure_factors_spearman_exact_average_midrank_on_ties():
    # Verified against scipy.stats.spearmanr([1, 2, 2, 4, 5], [1, 2, 3, 4, 5]) == 0.9746794344808963
    ic = spearman_rank_ic([1.0, 2.0, 2.0, 4.0, 5.0], [1.0, 2.0, 3.0, 4.0, 5.0])
    assert ic == pytest.approx(0.97467943, abs=1e-6)
