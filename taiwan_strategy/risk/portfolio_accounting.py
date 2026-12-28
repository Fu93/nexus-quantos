"""
taiwan_strategy/risk/portfolio_accounting.py
============================================
負責重構與計算虛擬交易帳本的資金流動、持倉市值及每日總權益。

採用 Event Sourcing 概念，從 trade_records 的歷史成交及平倉紀錄，
結合 price_cache 的每日價格與 TAIEX 交易日曆，重建每日資金帳目。
"""

from collections import defaultdict
import math
import re
import logging
import sqlite3
import pandas as pd
from pathlib import Path
from typing import Dict, Any, List, Optional
from datetime import date

from taiwan_strategy.db.store import get_connection

logger = logging.getLogger("twquant.risk.portfolio_accounting")
from core.trading_calendar import is_trading_day, next_trading_day
from core.trading_constants import (
    STATUTORY_COMMISSION_RATE,
    SWING_TAX_RATE,
    BROKER_MIN_COMMISSION_TWD,
    DEFAULT_BROKER_DISCOUNT,
    sell_tax_rate,
    commission_rate,
)

# 交易成本設定 (維持相容性 alias，內部全面調用 SSOT 函式)
BUY_FEE = STATUTORY_COMMISSION_RATE * DEFAULT_BROKER_DISCOUNT
SELL_FEE = STATUTORY_COMMISSION_RATE * DEFAULT_BROKER_DISCOUNT
SELL_TAX = SWING_TAX_RATE

def _calculate_trade_cost(sid: str, price: float, qty: int, is_sell: bool, is_day_trade: bool = False) -> float:
    """計算真實摩擦成本（含券商折讓、單筆低消 20 元與 ETF 0.1% 優惠證交稅，單一事實來源）"""
    notional = price * qty
    if notional <= 0:
        return 0.0
    tax = notional * sell_tax_rate(code=sid, is_day_trade=is_day_trade) if is_sell else 0.0
    comm = max(BROKER_MIN_COMMISSION_TWD, notional * commission_rate())
    return comm + tax


def _get_trading_dates(price_cache_dir: Path) -> List[str]:
    """從 TAIEX.csv 讀取所有交易日，排序後回傳"""
    taiex_file = price_cache_dir / "TAIEX.csv"
    if not taiex_file.exists():
        # 若找不到 TAIEX，改找其他 csv 取日期的聯集
        all_dates = set()
        # 2026-10-20: Path.glob 回傳的是迭帶器，舊碼對它切[:5] 直接 TypeError，
        #   於是「找不到 TAIEX.csv」的備援路徑根本不是備援而是硬崩。
        for f in sorted(price_cache_dir.glob("*.csv")):
            try:
                df = pd.read_csv(f)
                if "date" in df.columns:
                    all_dates.update(df["date"].astype(str).tolist())
                else:
                    logger.warning("[ledger] %s 缺少 date 欄，跳過", f.name)
            except Exception as exc:
                # 2026-10-20 (靜默失效 BUILD): 舊碼裸 pass，壞檔直接從交易日曆消失，
                # 而帳本重達的迴圈會因此少跑幾天（部位/市值靜默落後）。
                logger.warning("[ledger] 讀取 %s 失敗，該檔日期不納入交易日曆: %s: %s",
                               f.name, type(exc).__name__, exc)
        return sorted(list(all_dates))
    
    try:
        df = pd.read_csv(taiex_file)
        if "date" in df.columns:
            return sorted(df["date"].astype(str).str[:10].unique().tolist())
        logger.warning("[ledger] %s 缺少 date 欄，交易日曆無法建立", taiex_file.name)
    except Exception as exc:
        # 回傳空清單會讓 reconstruct_portfolio_ledger 明確回報「無可用交易日曆」，
        # 但原因必須留在日誌裡，否則只看到一句沒有上下文的錯誤。
        logger.warning("[ledger] 讀取 %s 失敗: %s: %s", taiex_file.name, type(exc).__name__, exc)
    return []


def _cash_amount(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _session(day):
    result = date.fromisoformat(str(day))
    if str(day) != result.isoformat() or not is_trading_day(result):
        raise ValueError(f"INVALID_TRADING_SESSION {day}")
    return result


def open_paper_account(initial_cash, *, day=None, db_file=None):
    """Explicit, one-time opening balance. Never reset a pre-existing ledger."""
    from core.decision_policy import last_closed_session
    from taiwan_strategy.db.store import init_database

    cutoff = last_closed_session()
    day = _session(day or cutoff).isoformat()
    if day > cutoff or not _cash_amount(initial_cash) or round(initial_cash, 2) != initial_cash:
        raise ValueError("INVALID_OPENING_BALANCE")
    init_database(db_file)
    with get_connection(db_file) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if any(conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
               for table in ("paper_account", "trade_records", "portfolio_equity")):
            raise ValueError("EXISTING_PAPER_LEDGER")
        conn.execute("INSERT INTO paper_account(id,opened,initial_cash) VALUES(1,?,?)", (day, initial_cash))
        conn.execute("""INSERT INTO portfolio_equity(date,cash,market_value,total_equity,drawdown_pct)
                        VALUES(?,?,0,?,0)""", (day, initial_cash, initial_cash))
    return {"opened": day, "initial_cash": initial_cash}


def _marks(code, directory, cutoff):
    """Read once per symbol. Withhold marks from mismatched or repeated observations."""
    if not re.fullmatch(r"[A-Za-z0-9]{1,16}", code):
        raise ValueError("INVALID_PAPER_SYMBOL")
    path = directory / f"{code}.csv"
    if path.exists():
        prices = pd.read_csv(path, dtype={"stock_id": str})
    else:
        from core.data_loader import get_price_cached
        prices = get_price_cached(code, offline=True)
    if prices is None or not {"date", "close"} <= set(prices):
        return {}
    result = {}
    for row in prices.to_dict("records"):
        day = str(row["date"])[:10]
        if day > cutoff:
            continue
        price = row["close"]
        if (day in result or str(row.get("stock_id", code)) != code or not _cash_amount(price)):
            result[day] = None
        else:
            result[day] = float(price)
    return result


def _events(trades, legs_by_trade, cutoff):
    """Construct events from recorded fills only. Do not create or resize a trade during replay."""
    entries = defaultdict(list)
    exits = defaultdict(list)
    pending = 0
    unresolved = []
    for record in trades:
        tid, day = record["id"], record["date"]
        if not day or day > cutoff:
            continue
        if record["entry_price"] is None:
            if record["exit_price"] is not None or legs_by_trade.get(tid):
                raise ValueError(f"EXIT_WITHOUT_ENTRY {tid}")
            pending += 1
            continue
        qty = record.get("quantity")
        if not _cash_amount(qty) or int(qty) != qty:
            unresolved.append(tid)
            continue
        _session(day)
        if not _cash_amount(record["entry_price"]):
            raise ValueError(f"INVALID_ENTRY_PRICE {tid}")
        entries[day].append(record)
        legs = legs_by_trade.get(tid) or []
        final = record.get("exit_date")
        if bool(final) != (record.get("exit_price") is not None):
            raise ValueError(f"INCOMPLETE_EXIT {tid}")
        if not legs and final:
            legs = [dict(date=final, quantity=qty, price=record["exit_price"])]
        sold, proceeds, previous = 0, 0., day
        for leg in legs:
            if leg["date"] > cutoff:
                break
            _session(leg["date"])
            shares, price = leg["quantity"], leg["price"]
            if (leg["date"] < previous or not _cash_amount(shares) or int(shares) != shares
                    or sold + shares > qty or not _cash_amount(price)):
                raise ValueError(f"INVALID_EXIT_LEG {tid}")
            sold += shares
            proceeds += shares * price
            previous = leg["date"]
            exits[previous].append((tid, int(shares), price))
        if final and final <= cutoff:
            if (sold != qty or previous != final or not _cash_amount(record["exit_price"])
                    or not math.isclose(proceeds / qty, record["exit_price"], abs_tol=1e-7)):
                raise ValueError(f"INCONSISTENT_EXIT {tid}")
        elif sold == qty:
            raise ValueError(f"UNRECONCILED_EXIT {tid}")
    return entries, exits, pending, unresolved


def _replay(initial, start, cutoff, entries, exits, directory):
    """Reserve entries before releasing the proceeds of same-day exits."""
    cash = peak = float(initial)
    positions = {}
    marks = {}
    history = []
    current = _session(start)
    while current.isoformat() <= cutoff:
        day = current.isoformat()
        for row in entries[day]:
            sid = row["stock_id"]
            direction = -1 if any((row[key] or 0) < 0 for key in ("short", "mid", "long")) else 1
            qty, price = int(row["quantity"]), row["entry_price"]
            if any(x[0] == sid for x in positions.values()):
                raise ValueError(f"OVERLAPPING_POSITIONS {sid} {day}")
            cash -= qty * price + _calculate_trade_cost(sid, price, qty, is_sell=direction == -1)
            if cash < -1e-7:
                raise ValueError(f"NEGATIVE_CASH {day}")
            positions[row["id"]] = (sid, qty, price, direction)

        for tid, sold, price in exits[day]:
            sid, qty, entry, direction = positions[tid]
            cash += sold * (entry + direction * (price - entry))
            cash -= _calculate_trade_cost(sid, price, sold, is_sell=direction == 1)
            if sold == qty:
                del positions[tid]
            else:
                positions[tid] = (sid, qty - sold, entry, direction)

        mv = 0.
        for sid, qty, entry, direction in positions.values():
            if sid not in marks:
                marks[sid] = _marks(sid, directory, cutoff)
            close = marks[sid].get(day)
            if close is None:
                raise ValueError(f"MISSING_CLOSE {sid} {day}")
            mv += qty * (entry + direction * (close - entry))
        equity = cash + mv
        if not math.isfinite(equity):
            raise ValueError(f"INVALID_EQUITY {day}")
        peak = max(peak, equity)
        drawdown = 100 * (peak - equity) / peak
        history.append((day, round(cash, 2), round(mv, 2), round(round(cash, 2) + round(mv, 2), 2), round(drawdown, 4)))
        current = next_trading_day(current)
    return history
def reconstruct_portfolio_ledger(initial_capital: Optional[float] = None, db_file=None, *,
                                 as_of_date=None, price_cache_dir=None) -> Dict[str, Any]:
    """Rebuild only the requested range from fills and dated closes.

    An explicit initial_capital is for replaying an older ledger without
    opening metadata. A scheduled account must have been funded explicitly.
    """
    from core.decision_policy import last_closed_session

    directory = Path(price_cache_dir or "price_cache")
    latest = last_closed_session()
    if initial_capital is not None and not _cash_amount(initial_capital):
        raise ValueError("INVALID_OPENING_BALANCE")
    try:
        with get_connection(db_file) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            account = (conn.execute("SELECT opened,initial_cash FROM paper_account WHERE id=1").fetchone()
                       if "paper_account" in tables else None)
            if account and initial_capital is not None and initial_capital != account["initial_cash"]:
                raise ValueError("OPENING_BALANCE_MISMATCH")
            if not account and initial_capital is None:
                return {"status": "unfunded", "account_ready": False, "message": "未設定紙上帳戶的起始本金"}
            if as_of_date is None and not account:
                dates = [day for day in _get_trading_dates(directory) if day <= latest]
                if not dates:
                    raise ValueError("MISSING_LEDGER_CALENDAR")
                as_of_date = max(dates)
            cutoff = _session(as_of_date or latest).isoformat()
            if cutoff > latest:
                raise ValueError("UNSETTLED_SESSION")
            trades = [dict(r) for r in conn.execute("SELECT * FROM trade_records ORDER BY date,id")]
            legs = defaultdict(list)
            if "paper_exit_legs" in tables:
                for leg in conn.execute("SELECT * FROM paper_exit_legs ORDER BY trade_id, sequence"):
                    legs[leg["trade_id"]].append(dict(leg))
            entries, exits, pending, unresolved = _events(trades, legs, cutoff)
            summary = {"total_records": sum(map(len, entries.values())), "pending": pending, "unresolved": unresolved}
            if unresolved or (not account and not entries):
                return {"status": "success" if not entries else "error", "account_ready": False, **summary,
                        "message": "沒有完整的已成交紀錄" if not entries else "缺少實際成交股數，未更新帳本"}
            start = account["opened"] if account else min(entries)
            capital = account["initial_cash"] if account else initial_capital
            if not _cash_amount(capital) or start > cutoff or (entries and min(entries) < start):
                raise ValueError("INVALID_ACCOUNT_PERIOD")
            history = _replay(capital, start, cutoff, entries, exits, directory)
            if not history or history[-1][0] != cutoff:
                raise ValueError("MISSING_SETTLED_MARK")
            conn.executemany(
                """INSERT INTO portfolio_equity (date,cash,market_value,total_equity,drawdown_pct)
                   VALUES (?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET
                   cash=excluded.cash, market_value=excluded.market_value,
                   total_equity=excluded.total_equity, drawdown_pct=excluded.drawdown_pct""",
                history,
            )
        return {"status": "success", "account_ready": True, "as_of_date": cutoff,
                "days_processed": len(history), "final_cash": history[-1][1], "final_equity": history[-1][3],
                "max_drawdown": max(row[4] for row in history), **summary}
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        logger.warning("Ledger replay stopped: %s", exc)
        return {"status": "error", "account_ready": False, "message": str(exc)}
