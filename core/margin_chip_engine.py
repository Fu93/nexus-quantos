# -*- coding: utf-8 -*-
"""
core/margin_chip_engine.py
Institutional Margin & Short Sale (資券籌碼) and Securities Borrowing & Lending (SBL 借券賣出) Engine.
"""
from datetime import date
import math
from pathlib import Path
import sqlite3
from typing import Dict, Any, List, Optional

from core.db_helper import db_session
from core.margin_history import DB_PATH, _percent
from core.market_time import market_now
from core.revenue_history import report_date
from core.signal_lifecycle import SignalLifecycleEngine
from core.trading_calendar import is_trading_day, previous_trading_day


def calculate_margin_liquidation_ladder(
    stock_id: str,
    current_price: Optional[float],
    dates: Optional[List[str]] = None,
    closes: Optional[List[float]] = None
) -> Dict[str, Any]:
    """
    計算台股信用交易融資清算階梯與追繳維持率壓力模型 (Margin Liquidation Ladder)
    保留研究情境的假設成數（上市 60%、上櫃 50%），實際成數依個股與契約而異。
    """
    is_tpex = False
    clean_id = stock_id.upper().replace(".TWO", "").replace(".TW", "").strip()
    if ".TWO" in stock_id.upper():
        is_tpex = True
    elif ".TW" in stock_id.upper():
        is_tpex = False
    else:
        from core.board_registry import guess_board
        is_tpex = (guess_board(clean_id) == ".TWO")

    loan_ratio = 0.50 if is_tpex else 0.60

    if closes is None:
        from core.data_provider import DataProvider
        cached = DataProvider.get_cached_close_series(clean_id)
        if cached:
            dates, closes = cached

    def valid_price(value):
        return type(value) in (float, int) and math.isfinite(value) and 0 < value < 1e12

    if (not valid_price(current_price) or not closes or not all(map(valid_price, closes))
            or (dates and (len(dates) != len(closes)
                           or any(a >= b for a, b in zip(dates, dates[1:]))))):
        return {
            'stock_id': clean_id,
            'market_board': 'TPEx' if is_tpex else 'TWSE',
            'loan_ratio': loan_ratio,
            'current_price': current_price if valid_price(current_price) else None,
            'cost_observations': None,
            'margin_cost': None,
            'loan_per_share': None,
            'mmr_pct': None,
            'price_140_watch': None,
            'trigger_price_130': None,
            'price_120_dump': None,
            'vacuum_zone': (None, None),
            'distance_to_call_pct': None,
            'stress_status': 'DATA_UNAVAILABLE',
            'status_label': '【無歷史K棒資料】',
            'desc': '缺少歷史收盤價，無法估算融資持倉均價成本與維持率。',
            'risk_mult': 1.0,
            'cost_source': 'DATA_UNAVAILABLE'
        }

    # A price scenario only. Daily closing prices do not reveal the loan book,
    # collateral, individual broker terms, margin calls or forced sales.
    margin_cost = math.fsum(closes) / len(closes)
    cost_source = "HISTORICAL_KLINE_MA"
    loan_per_share = margin_cost * loan_ratio
    mmr_pct = (current_price / loan_per_share) * 100.0
    price_140_watch = loan_per_share * 1.40
    trigger_price_130 = loan_per_share * 1.30
    price_120_dump = loan_per_share * 1.20
    distance_to_call_pct = ((current_price - trigger_price_130) / current_price) * 100.0

    # Keep the old codes for machine consumers, use only numerical bands for display.
    if mmr_pct >= 166.7:
        stress_status, status_label, risk_mult = "MMR_SAFE", "≥ 166.7%", 1.0
    elif mmr_pct >= 150.0:
        stress_status, status_label, risk_mult = "MMR_HEALTHY", "150% – < 166.7%", 1.0
    elif mmr_pct >= 140.0:
        stress_status, status_label, risk_mult = "MMR_WATCH", "140% – < 150%", 0.7
    elif mmr_pct >= 130.0:
        stress_status, status_label, risk_mult = "MARGIN_CALL_WARNING", "130% – < 140%", 0.5
    else:
        stress_status, status_label, risk_mult = "LIQUIDATION_CASCADE", "< 130%", 0.0
    desc = (
        f"依 {len(closes)} 筆收盤均價及假設融資成數 {loan_ratio:.0%} 計算，"
        f"模型維持率為 {mmr_pct:.1f}%，130% 對應股價為 {trigger_price_130:.2f} 元。"
        "個別帳戶擔保品與實際融資條件未知，無法推論追繳或處分時間。"
    )

    return {
        'stock_id': clean_id,
        'market_board': 'TPEx' if is_tpex else 'TWSE',
        'loan_ratio': loan_ratio,
        'current_price': current_price,
        'margin_cost': margin_cost,
        'cost_observations': len(closes),
        'cost_start': dates[0] if dates else None,
        'cost_end': dates[-1] if dates else None,
        'loan_per_share': loan_per_share,
        'mmr_pct': round(mmr_pct, 1),
        'price_140_watch': price_140_watch,
        'trigger_price_130': trigger_price_130,
        'price_120_dump': price_120_dump,
        'vacuum_zone': (None, None),
        'distance_to_call_pct': round(distance_to_call_pct, 1),
        'stress_status': stress_status,
        'status_label': status_label,
        'desc': desc,
        'risk_mult': risk_mult,
        'cost_source': cost_source
    }

calc_margin_stress_model = calculate_margin_liquidation_ladder


def _quantity(value, *, signed=False):
    if (type(value) in (int, float) and math.isfinite(value) and abs(value) <= 10**16
            and value == int(value) and (value >= 0 or signed)):
        return int(value)
    return None


def _change(row, key):
    balance = _quantity(row.get(key + "_balance"))
    value = _quantity(row.get(key + "_diff"), signed=True)
    return value if value is not None and balance is not None and value <= balance else None


def _lending(row, observed):
    """Old files inserted four zeroes without a lending observation."""
    if not observed or any(observed.get(k) != row.get(k) for k in ("market", "updated_at")):
        return None
    keys = ("previous_shares", "sold_shares", "returned_shares", "adjustment_shares",
            "balance_shares", "next_limit_shares", "short_shares")
    values = [_quantity(observed.get(k), signed=k == "adjustment_shares") for k in keys]
    if None in values or _quantity(row.get("short_balance")) is None:
        return None
    previous, sold, returned, adjustment, balance, limit, short = values
    if previous + sold - returned + adjustment != balance or row["short_balance"] * 1000 != short:
        return None
    return {"balance": balance, "diff": balance - previous, "sell": sold, "limit": limit}


def _history(code, db_path, cutoff):
    if not Path(db_path).is_file():
        return [], {}
    with db_session(db_path, readonly=True, row_factory=True) as db:
        db.execute("BEGIN")
        rows = [dict(row) for row in db.execute("""
            SELECT * FROM margin_daily WHERE stock_id = ? AND date <= ? ORDER BY date DESC LIMIT 5
        """, (code, cutoff))]
        loans = {}
        if rows and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sbl_daily'").fetchone():
            loans = {row["date"]: dict(row) for row in db.execute("""
                SELECT * FROM sbl_daily WHERE stock_id = ? AND date BETWEEN ? AND ?
            """, (code, rows[-1]["date"], rows[0]["date"]))}
    return rows, loans


def _rolling(rows, dates, key, periods):
    if (len(dates) < periods or any(previous_trading_day(newer) != older
                                   for newer, older in zip(dates, dates[1:periods]))):
        return None
    values = [row.get(key) for row in rows[:periods]]
    return sum(values) if all(value is not None for value in values) else None


def get_stock_margin_profile(
    stock_id: str, db_path=None, *, as_of_date=None
) -> Optional[Dict[str, Any]]:
    """Read dated board lots. Keep missing changes and unverified SBL data absent."""
    code = str(stock_id).strip().upper().removesuffix(".TWO").removesuffix(".TW")
    path = Path(db_path or DB_PATH)
    try:
        closed = SignalLifecycleEngine.last_closed_session(market_now())
        boundary = report_date(path.parent, closed)
        cutoff = min(date.fromisoformat(str(as_of_date)).isoformat(), boundary) if as_of_date is not None else boundary
        rows, loans = _history(code, path, cutoff)
        if not rows:
            return None
        days = [date.fromisoformat(r["date"]) for r in rows]
        if not is_trading_day(days[0]) or days[0].isoformat() != rows[0]["date"]:
            return None
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError):
        return None

    for row in rows:
        loan = _lending(row, loans.get(row["date"]))
        row["margin_diff"], row["short_diff"] = _change(row, "margin"), _change(row, "short")
        row["sbl_diff_shares"] = loan["diff"] if loan else None
    entry = rows[0]
    loan = _lending(entry, loans.get(entry["date"]))
    margin, short = [_quantity(entry.get(k + "_balance")) for k in ("margin", "short")]
    if margin is None and short is None:
        return None
    margin_limit, short_limit = [_quantity(entry.get(k + "_limit")) for k in ("margin", "short")]
    ratio = _percent(short, margin) if short is not None else None
    note = entry.get("note")
    note = note.strip() if isinstance(note, str) else None
    m_change, s_change = entry["margin_diff"], entry["short_diff"]
    flags = {
        "is_short_suspended": "X!", "is_margin_suspended": "O!",
        "is_trading_suspended": "!", "is_allocated": "@%",
    }
    info = {
        "stock_id": code, "date": entry["date"], "market": entry.get("market"), "history_count": len(rows),
        "as_of_date": cutoff, "unit": "lots", "margin_balance": margin, "short_balance": short,
        "margin_diff": m_change, "short_diff": s_change, "short_margin_ratio": ratio,
        "margin_limit": margin_limit, "short_limit": short_limit,
        "margin_utilization": _percent(margin, margin_limit) if margin is not None else None,
        "short_utilization": _percent(short, short_limit) if short is not None else None,
        "sbl_verified": loan is not None, "sbl_utilization": None,
        "note": note, "note_applies_to": "NEXT_SESSION" if note is not None else None,
        **{k: any(c in note for c in chars) if note is not None else None for k, chars in flags.items()},
        "suspension_reason": None, "is_short_squeeze": None, "squeeze_intensity": None,
        "retail_overhang": None, "sbl_pressure": None,
        "regime_desc": (f"融資餘額變化 {m_change:+,} 張，融券餘額變化 {s_change:+,} 張。"
                        if m_change is not None and s_change is not None else None),
    }
    for key in ("balance", "diff", "sell", "limit"):
        info["sbl_" + key + "_shares"] = loan[key] if loan else None
        info["sbl_" + key] = loan[key] / 1000 if loan else None
    for n in (3, 5):
        for key in ("margin_diff", "short_diff", "sbl_diff"):
            value = _rolling(rows, days, key + ("_shares" if key == "sbl_diff" else ""), n)
            info[f"{key}_{n}d"] = value / 1000 if key == "sbl_diff" and value is not None else value
    return info


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 < value <= 1e16


def average_daily_shares(dates, volumes, session):
    """Return the prior 20-session mean through the supplied close, in shares."""
    if dates is None or volumes is None or len(dates) != len(volumes) or len(dates) < 20:
        return None
    try:
        window = [date.fromisoformat(str(d)) for d in dates[-20:]]
        if (window[-1].isoformat() != session or not is_trading_day(window[-1])
                or any(previous_trading_day(b) != a for a, b in zip(window, window[1:]))
                or not all(_positive(x) for x in volumes[-20:])):
            return None
    except (ValueError, TypeError):
        return None
    return math.fsum(volumes[-20:]) / 20


def calc_short_squeeze_model(
    symbol: str,
    current_price: Optional[float],
    dates: Optional[List[str]] = None,
    closes: Optional[List[float]] = None,
    volumes: Optional[List[float]] = None,
    db_path=None,
) -> Optional[Dict[str, Any]]:
    """Ratio scenario. Outstanding shares divided by volume are not a recall forecast."""
    if not dates:
        return None
    day = str(dates[-1])
    prof = get_stock_margin_profile(symbol, db_path=db_path, as_of_date=day)
    if not prof or prof["date"] != day:
        return None
    short, sbl = prof["short_balance"], prof["sbl_balance"]
    adv = average_daily_shares(dates, volumes, day)
    total = short + sbl if short is not None and sbl is not None else None
    days = total * 1000 / adv if total is not None and adv else None
    ratio = prof["short_margin_ratio"]
    score = position = None
    if (closes and len(closes) == len(dates) and len(dates) >= 20 and _positive(current_price)
            and current_price == closes[-1] and all(_positive(x) for x in closes[-20:])):
        low, high = min(closes[-20:]), max(closes[-20:])
        if high > low:
            position = (current_price - low) / (high - low) * 100
    if ratio is not None and days is not None and position is not None:
        # Preserve the historical scenario weights, without imputing a volume or price percentile.
        raw = min(100, ratio * 2) * .40 + min(100, days * 10) * .40 + position * .20
        score = round(raw)
    return {
        "symbol": symbol, "date": day, "status": "SCENARIO" if score is not None else "PARTIAL",
        "ssi": score, "days_to_cover": days, "total_short_lots": total,
        "short_balance": short, "sbl_balance": sbl, "short_margin_ratio": ratio,
        "adv_lots": adv / 1000 if adv is not None else None, "price_location_pct": position,
        "label": "券資比、餘額相對日均量與價格區間的情境分數" if score is not None else "缺少同日餘額或完整行情",
    }


def sync_margin_data(db_path: str = DB_PATH, trade_date=None) -> int:
    """Write one requested date or the last five sessions. Propagate any failed import."""
    from core.margin_history import backfill, sync_session
    if trade_date is not None:
        return sync_session(db_path, trade_date)
    return backfill(5, db_path)


def get_margin_status(code: str, db_path=None, *, as_of_date=None) -> Optional[Dict[str, Any]]:
    """Return only observed balances and full five-session changes."""
    profile = get_stock_margin_profile(code, db_path=db_path, as_of_date=as_of_date)
    if profile is None:
        return None
    return {
        "date": profile["date"], "margin_balance": profile["margin_balance"],
        "margin_change_5d": profile["margin_diff_5d"], "short_balance": profile["short_balance"],
        "short_change_5d": profile["short_diff_5d"], "history_count": profile["history_count"],
    }
