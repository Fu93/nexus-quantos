"""Bridge an approved scan to a simulated next-session opening order.

A reservation is separate from a fill. The order is eligible only at the
observed opening print inside the approved interval. Use one fixed stop
and the final target. Staggered what-if scenarios do not change this order.
"""
from __future__ import annotations

from datetime import date
import json
import math
from pathlib import Path
import sqlite3

import pandas as pd

from core.card_publication import CardSnapshot, restore_scan_card
from core.decision_policy import last_closed_session, scan_rejection
from core.market_time import market_now
from core.sanity_arbitration import SanityArbitrationGateway
from core.tick_mesh import get_tick_size
from core.trading_calendar import is_trading_day, next_trading_day
from core.trading_friction import TradingFrictionEngine
from taiwan_strategy.db import store
from taiwan_strategy.db.schema import TABLE_SCHEMAS
from taiwan_strategy.live import paper_trading as paper
from taiwan_strategy.risk.portfolio_accounting import _calculate_trade_cost


def _size(conn, session, card, price, *, order=None):
    capacity = paper._paper_capacity(conn, session, exclude_card=order["id"] if order else None)
    if not capacity:
        return None
    equity, invested, cash = capacity
    code = card.symbol.split()[0]
    plan = card.raw_data["plan"]
    ticks = plan["exit_slippage_ticks"]
    slippage = .5 * get_tick_size(price) + ticks * get_tick_size(card.stop_loss)
    quantity, loss, _ = paper._size_paper_position(
        account_equity=equity, current_invested_capital=invested, stock_id=code,
        entry_price=price, stop_price=card.stop_loss, slippage_per_share=slippage,
        risk_pct=min(.005, plan["account_risk_pct"] / 100),
        max_position_pct=plan["max_allocation_pct"] / 100, cash_limit=cash,
        quantity_limit=order["quantity"] if order else None,
    )
    if quantity < 1:
        return None
    costs = TradingFrictionEngine.calculate_net_rr(
        price, card.stop_loss, card.take_profit, shares=quantity, code=code,
        slippage_ticks_entry=.5, slippage_ticks_exit=ticks,
    )
    # The sample lot used in the scan can have much lower fees per share.
    if not math.isfinite(costs.net_rr) or costs.net_rr < 1.5:
        return None
    principal = round(price * quantity, 2)
    cash = principal + _calculate_trade_cost(code, price, quantity, is_sell=False)
    return quantity, principal, cash, loss


def _busy(conn, code, day):
    return conn.execute(
        "SELECT 1 FROM trade_records WHERE stock_id=? AND (date=? OR exit_price IS NULL) LIMIT 1",
        (code, day),
    ).fetchone() is not None


def _cancel(conn, key, reason):
    conn.execute("UPDATE paper_card_orders SET state='CANCELLED',reason=? WHERE id=? AND state='PENDING'",
                 (reason, key))


def queue_scan(snapshot: CardSnapshot, session: str, regime: str):
    """Replace the pending shortlist for this close in one SQLite transaction."""
    signal_day = date.fromisoformat(session)
    if session != last_closed_session() or not is_trading_day(signal_day):
        raise ValueError("STALE_SCAN_SESSION")
    entry_day = next_trading_day(signal_day)
    now = market_now()
    if now.date() > entry_day or (now.date() == entry_day and now.hour >= 9):
        return {"status": "TOO_LATE", "queued": 0, "cancelled": 0}
    profile = {"多頭": "bull", "空頭": "bear", "盤整": "sideway", "震盪": "sideway"}.get(regime)
    snapshot.require_current()
    if not Path(store.DB_FILE).is_file():
        return {"status": "NO_ACCOUNT", "queued": 0, "cancelled": 0}
    with store.get_connection() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(TABLE_SCHEMAS["paper_card_orders"])
        previous = {r["stock_id"]: r for r in conn.execute(
            "SELECT * FROM paper_card_orders WHERE state='PENDING'"
        )}
        rows = {}
        for row in snapshot.cards:
            if row["track_type"] == "ACTIVE" and profile:
                card = SanityArbitrationGateway.arbitrate(restore_scan_card(row, session))
                if not scan_rejection(card, session, code=row["code"]):
                    rows[row["code"]] = (json.dumps(row, ensure_ascii=False, allow_nan=False), card)
        cancelled = 0
        for code, existing in tuple(previous.items()):
            if existing["session"] == session and (
                    code not in rows or rows[code][0] != existing["card_json"] or profile != existing["regime"]):
                _cancel(conn, existing["id"], "SUPERSEDED_SCAN")
                previous.pop(code)
                cancelled += 1
        result = {"status": "OK", "queued": 0, "retained": 0, "cancelled": cancelled, "blocked": []}
        if not profile:
            result["status"] = "UNAVAILABLE_REGIME"
        elif not paper._paper_capacity(conn, session):
            result["status"] = "NO_BALANCE"
        else:
            for code, (source, card) in rows.items():
                if code in previous:
                    result["retained"] += 1
                    continue
                amounts = _size(conn, session, card, card.entry_range[1])
                if not amounts or _busy(conn, code, entry_day.isoformat()):
                    result["blocked"].append(code)
                    continue
                plan = card.raw_data.get("staged_exit") or {}
                max_bars = (plan.get("time_stop") or {}).get("max_bars")
                if not max_bars:
                    _, max_bars = paper._resolve_stop_params("long", profile, None)
                if type(max_bars) is not int or max_bars < 1:
                    result["blocked"].append(code)
                    continue
                conn.execute(
                    """INSERT INTO paper_card_orders
                       (session,entry_day,stock_id,card_json,state,quantity,reserved_value,reserved_cash,
                        risk_at_stop,stop,target,regime,max_sessions)
                       VALUES(?,?,?,?,'PENDING',?,?,?,?,?,?,?,?)""",
                    (session, entry_day.isoformat(), code, source, *amounts,
                     card.stop_loss, card.take_profit, profile, max_bars),
                )
                result["queued"] += 1
        snapshot.require_current()
        return result


def fill_pending(conn, as_of_date):
    """Use the exact day and price basis. A missing bar can be supplied later."""
    pending = conn.execute(
        """SELECT * FROM paper_card_orders WHERE entry_day <= ? AND state='PENDING'
           ORDER BY entry_day,id""", (as_of_date,),
    ).fetchall()
    filled = 0
    for order in pending:
        code, day, key = order["stock_id"], order["entry_day"], order["id"]
        session = order["session"]
        record = json.loads(order["card_json"])
        card = restore_scan_card(record, session)
        if (scan_rejection(card, session, code=code) or order["stop"] != card.stop_loss
                or order["target"] != card.take_profit or next_trading_day(date.fromisoformat(session)).isoformat() != day):
            _cancel(conn, key, "INVALID_PLAN")
            continue
        if _busy(conn, code, day):
            _cancel(conn, key, "EXISTING_POSITION")
            continue
        prices = paper.get_price_cached(code, offline=True)
        opening = paper._observed_open(code, day, prices)
        if opening is None:
            conn.execute("UPDATE paper_card_orders SET reason='MISSING_OPEN' WHERE id=?", (key,))
            continue
        dates = pd.to_datetime(prices["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        prior = prices[dates == session]
        if (len(prior) != 1 or paper._finite_positive(prior.iloc[0].get("close")) != card.price
                or str(prior.iloc[0].get("stock_id", code)) != code):
            conn.execute("UPDATE paper_card_orders SET reason='UNVERIFIED_BASIS' WHERE id=?", (key,))
            continue
        if not card.entry_range[0] <= opening <= card.entry_range[1]:
            conn.execute("UPDATE paper_card_orders SET state='NOT_FILLED',reason='OPEN_OUTSIDE_ZONE' WHERE id=?", (key,))
            continue
        amounts = _size(conn, session, card, opening, order=order)
        if not amounts:
            _cancel(conn, key, "BUDGET_OR_REWARD_RISK")
            continue
        qty, principal, _, risk = amounts
        raw = card.raw_data
        factors = (raw.get("evidence") or {}).get("scores") or {}
        tid = store.append_trade(conn, {
            "date": day, "stock_id": code, "name": record["name"], "industry": raw.get("industry"),
            "fund_score": factors.get("fundamental"), "confidence": card.confidence,
            "confidence_effective": card.confidence, "short": 0, "mid": 0, "long": 1,
            "quantity": qty, "position_value": principal, "risk_budget": round(risk, 2),
            "entry_price": opening, "atr_at_entry": raw["atr"], "stop_multiplier": None,
            "regime_at_entry": order["regime"], "max_hold_days": order["max_sessions"],
        })
        conn.execute("UPDATE paper_card_orders SET state='FILLED',reason=NULL,trade_id=? WHERE id=?", (tid, key))
        filled += 1
    return filled
