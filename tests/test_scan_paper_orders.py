"""An isolated five-stage receipt, simulated next-session fill and terminal settlement."""
from datetime import datetime
from pathlib import Path
import sys

import pandas as pd
import pytest

from core import decision_policy, regulatory_guardrail
from core.card_publication import CardSnapshot, scan_record
from core.signals import DecisionCard, MarketRegime, MarketType, SignalDirection
from core.trading_friction import TradingFrictionEngine
from pipelines import dashboard
from taiwan_strategy.db import store
from taiwan_strategy.live import card_orders, paper_trading
from taiwan_strategy.risk.portfolio_accounting import open_paper_account, reconstruct_portfolio_ledger


DAY, ENTRY = "2026-12-21", "2026-12-22"


def record(approved=True):
    rr = TradingFrictionEngine.calculate_net_rr(100, 95, 118, code="2330").net_rr
    card = DecisionCard(
        symbol="2330 台積電", market=MarketType.TW_STOCK, regime=MarketRegime.BULL,
        direction=SignalDirection.LONG, price=101., action="模擬做多觀察", confidence=84.,
        entry_range=(99., 100.), stop_loss=95., take_profit=118., rr_ratio=rr, rr_limit=rr,
        raw_data={
            "board": ".TW", "atr": 1.2, "data_date": DAY, "base_score": 91.,
            "evidence": {"scores": {"fundamental": 0}}, "staged_exit": {"time_stop": {"max_bars": 7}},
            "plan_status": "ACTIVE", "plan": {
                "status": "ACTIVE", "entry_allowed": approved, "account_risk_pct": .33,
                "max_allocation_pct": 5., "as_of": DAY, "last_closed_session": DAY,
                "net_rr_at_limit": rr, "exit_slippage_ticks": .5, "reasons": [],
            },
        },
    )
    return scan_record(card, DAY)


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setattr(regulatory_guardrail, "check_regulatory_risk", lambda *a, **kw: {"status":"NORMAL"})
    monkeypatch.setattr(decision_policy, "last_closed_session", lambda: DAY)
    monkeypatch.setattr(card_orders, "market_now", lambda: datetime(2026,12,21,18))
    monkeypatch.setattr(card_orders, "last_closed_session", lambda: DAY)
    monkeypatch.setattr(dashboard, "last_closed_session", lambda: DAY)
    monkeypatch.setattr(dashboard, "pwd", str(tmp_path))
    monkeypatch.setattr(store, "DB_FILE", tmp_path/"private.db")
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    open_paper_account(1e6, day=DAY)
    return tmp_path / "reports"


def queued(book, *rows):
    return card_orders.queue_scan(CardSnapshot.publish(book, list(rows)), DAY, "多頭")


def table(name):
    import sqlite3
    with store.get_connection() as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(f"SELECT * FROM {name}")]


def prices(monkeypatch, *, open_price=100, prior=101):
    frame = pd.DataFrame([
        dict(date=DAY, open=100, low=98, high=103, close=prior),
        dict(date=ENTRY, open=open_price, low=90, high=110, close=105),
        dict(date="2026-12-23", open=100, low=99, high=120, close=110),
    ])
    monkeypatch.setattr(paper_trading, "get_price_cached", lambda code, offline: frame)
    monkeypatch.setattr(decision_policy, "last_closed_session", lambda: ENTRY)


def test_no_trade_from_reservation_then_entry_day_stop_and_cash_reconciliation(book, monkeypatch):
    assert queued(book, record())["queued"] == 1
    assert queued(book, record())["retained"] == 1
    reservation, = table("paper_card_orders")
    assert table("trade_records") == []
    assert reservation["quantity"] == 500
    assert reservation["reserved_value"] < reservation["reserved_cash"] < 50100
    assert reservation["risk_at_stop"] <= 3300
    assert reservation["stop"] == 95 and reservation["target"] == 118
    prices(monkeypatch, open_price=99.5)
    assert paper_trading.update_paper_trade_exits(ENTRY) == 1
    assert paper_trading.update_paper_trade_exits(ENTRY) == 0
    order, = table("paper_card_orders")
    fill, = table("trade_records")
    assert order["state"] == "FILLED" and order["trade_id"] == fill["id"]
    assert fill["quantity"] == 500 and fill["entry_price"] == 99.5 and fill["max_hold_days"] == 7
    assert fill["fund_score"] == 0 and fill["lgbm_conf"] is fill["xgb_conf"] is fill["lz_pred"] is None
    assert fill["confidence"] == 84 and fill["atr_at_entry"] == 1.2
    assert fill["exit_price"] == 95 and fill["exit_date"] == ENTRY
    result = reconstruct_portfolio_ledger(as_of_date=ENTRY)
    net = fill["pnl_pct"]/100 * 99.5*500
    assert result["final_equity"] == pytest.approx(1e6 + net, abs=.01)


@pytest.mark.parametrize("opening,prior,status,reason", [
    (98,101,"NOT_FILLED","OPEN_OUTSIDE_ZONE"), (101,101,"NOT_FILLED","OPEN_OUTSIDE_ZONE"),
    (None,101,"PENDING","MISSING_OPEN"), (100,96,"PENDING","UNVERIFIED_BASIS"),
])
def test_no_fill_on_gap_missing_quote_or_price_revision(book, monkeypatch, opening, prior, status, reason):
    assert queued(book, record())["queued"] == 1
    prices(monkeypatch, open_price=opening, prior=prior)
    assert paper_trading.update_paper_trade_exits(ENTRY) == 0
    order, = table("paper_card_orders")
    assert order["state"] == status and order["reason"] == reason
    assert table("trade_records") == []


@pytest.mark.parametrize("new_rows", [[], [record(False)]])
def test_empty_or_withdrawn_shortlist_cancels_same_session_pending_order(book, new_rows, monkeypatch):
    assert queued(book, record())["queued"] == 1
    assert queued(book, *new_rows)["cancelled"] == 1
    prices(monkeypatch)
    assert paper_trading.update_paper_trade_exits(ENTRY) == 0
    assert table("paper_card_orders")[0]["state"] == "CANCELLED"
    assert not table("trade_records")


def test_stricter_cash_regulatory_and_clock_gates(book, monkeypatch):
    with store.get_connection() as conn:
        conn.execute("UPDATE portfolio_equity SET cash=500")
    assert queued(book, record())["blocked"] == ["2330"]  # four shares cannot cover minimum commissions
    with store.get_connection() as conn:
        conn.execute("UPDATE portfolio_equity SET cash=100000")
    monkeypatch.setattr(regulatory_guardrail, "check_regulatory_risk", lambda *a, **kw: {"status":"DISPOSITION"})
    assert queued(book, record())["queued"] == 0 and table("paper_card_orders") == []
    monkeypatch.setattr(card_orders, "market_now", lambda: datetime(2026,12,22,9))
    assert queued(book, record())["status"] == "TOO_LATE"


def test_dashboard_ignores_ambiguous_output_and_does_not_rerun_analysis(monkeypatch, book):
    import ops

    def child(cmd, timeout):
        assert "--codes" in cmd and "--force" in cmd
        receipt = Path(cmd[cmd.index("--receipt")+1])
        assert not receipt.exists()
        CardSnapshot.publish(book, []).acknowledge(receipt, regime="盤整", session=DAY)
        return "[優選]#1 標的: 2603", 0

    monkeypatch.setattr(sys, "argv", ["dashboard", "--codes", "2330", "--force"])
    monkeypatch.setattr(ops, "setup_log", lambda name: None)
    monkeypatch.setattr(ops, "archive", lambda *a, **k: None)
    monkeypatch.setattr(ops, "record_run", lambda *a: None)
    monkeypatch.setattr(dashboard, "run", child)
    monkeypatch.setattr("core.unified_engine.UnifiedAssetEngine", lambda **k: pytest.fail("unexpected second scan"))
    queued(book, record())
    assert dashboard.main().cards == []
    assert table("paper_card_orders")[0]["state"] == "CANCELLED"


@pytest.mark.parametrize("kind", ["failed", "missing", "replaced"])
def test_child_failure_missing_receipt_or_superseding_scan_blocks_dashboard(monkeypatch, book, kind):
    original = CardSnapshot.publish(book, [record()])

    def child(cmd, timeout):
        if kind == "replaced":
            original.acknowledge(Path(cmd[-1]), regime="多頭", session=DAY)
            CardSnapshot.publish(book, [])
        return "[優選]#1 標的: 2330", int(kind == "failed")

    monkeypatch.setattr(dashboard, "run", child)
    with pytest.raises((ValueError, RuntimeError, FileNotFoundError)):
        dashboard._run_scan(["pipeline"])
    assert table("paper_card_orders") == [] and table("trade_records") == []
