"""Operator interface to the scheduled TW paper ledger, independent of the web demo."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from core.db_helper import get_db_connection
from core.decision_policy import last_closed_session
from taiwan_strategy.db import store
from taiwan_strategy.risk.portfolio_accounting import open_paper_account, reconstruct_portfolio_ledger


def status():
    """Do not create a database, migrate a table or refresh quotes during inspection."""
    path = Path(store.DB_FILE)
    result = {
        "mode": "SCHEDULED_PAPER", "status": "unfunded", "opening": None, "balance": None,
        "pending": 0, "reserved_cash": 0., "open_positions": 0, "closed": 0, "not_filled": 0,
        "cancelled": 0, "unresolved_orders": [], "as_of": last_closed_session(),
    }
    if not path.is_file():
        return result
    with closing(get_db_connection(path, readonly=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "paper_account" in tables:
            opening = conn.execute("SELECT opened, initial_cash FROM paper_account WHERE id=1").fetchone()
            if opening:
                result["opening"] = dict(opening)
        if "portfolio_equity" in tables:
            balance = conn.execute(
                """SELECT date, cash, market_value, total_equity, drawdown_pct FROM portfolio_equity
                   WHERE date<=? ORDER BY date DESC LIMIT 1""", (result["as_of"],),
            ).fetchone()
            if balance:
                result["balance"] = dict(balance)
        if "paper_card_orders" in tables:
            for row in conn.execute("SELECT stock_id,entry_day,state,reserved_cash,reason FROM paper_card_orders"):
                state = row["state"]
                if state == "PENDING":
                    result["pending"] += 1
                    result["reserved_cash"] += row["reserved_cash"]
                    if row["reason"] or row["entry_day"] <= result["as_of"]:
                        result["unresolved_orders"].append({
                            "code": row["stock_id"], "date": row["entry_day"], "reason": row["reason"] or "NEEDS_SETTLEMENT",
                        })
                elif state in ("NOT_FILLED", "CANCELLED"):
                    result[state.lower()] += 1
        if "trade_records" in tables:
            from taiwan_strategy.live.paper_trading import _resolve_signal_direction
            from taiwan_strategy.risk.portfolio_accounting import _calculate_trade_cost
            for row in conn.execute("SELECT * FROM trade_records"):
                if row["exit_price"] is not None:
                    result["closed"] += 1
                elif row["entry_price"] is not None:
                    result["open_positions"] += 1
                else:
                    result["pending"] += 1
                    pending = dict(row)
                    qty, value = pending.get("quantity"), pending.get("position_value")
                    if qty and value and result["reserved_cash"] is not None:
                        fee = _calculate_trade_cost(row["stock_id"], value / qty, qty,
                                                    is_sell=_resolve_signal_direction(row) < 0)
                        result["reserved_cash"] += value + fee
                    else:
                        result["reserved_cash"] = None
                    if row["date"] <= result["as_of"]:
                        result["unresolved_orders"].append({
                            "code": row["stock_id"], "date": row["date"], "reason": "UNCONFIRMED_FILL",
                        })
    if result["reserved_cash"] is not None:
        result["reserved_cash"] = round(result["reserved_cash"], 2)
    if result["opening"]:
        current = result["balance"] and result["balance"]["date"] == result["as_of"]
        result["status"] = "current" if current and not result["unresolved_orders"] else "needs_settlement"
    elif result["balance"] or result["open_positions"] or result["closed"] or result["pending"]:
        result["status"] = "legacy"
    return result


def settle():
    """First record fills, then mark remaining positions and roll cash forward."""
    from taiwan_strategy.live.paper_trading import update_paper_trade_exits

    previous = status()
    if previous["opening"] is None:
        return previous
    cutoff = previous["as_of"]
    closed = update_paper_trade_exits(cutoff)
    result = reconstruct_portfolio_ledger(as_of_date=cutoff)
    if not result["account_ready"]:
        raise ValueError(result["message"])
    return {**status(), "newly_closed": closed}


def command(args):
    try:
        if args.ledger_action == "open":
            open_paper_account(args.cash)
        value = settle() if args.ledger_action == "settle" else status()
        print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))
        return int(args.ledger_action == "settle" and value["status"] != "current")
    except (ValueError, TypeError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False))
        return 1
