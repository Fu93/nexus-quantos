"""Dated price and turnover references for the desk.

All weights use disclosed flows or reported share volume. The module's legacy
names are retained for clients. Neither daily bars nor aggregate net buying
identify individual accounts, current positions, realized P&L or future orders.
"""
from __future__ import annotations

from datetime import date
import logging
import math
from numbers import Real
from pathlib import Path
import sqlite3
from typing import Any

from core.db_helper import db_session
from core.paths import DATA_DIR


logger = logging.getLogger(__name__)
DB_PATH = DATA_DIR / "institutional.db"
MIN_DECAY_BARS = 5
GROUPS = ("trust", "foreign", "dealer_prop")


def _number(value: object) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def _positive(value: object) -> bool:
    return _number(value) and value > 0


def _day(value: str) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _valid_calendar(days, length: int) -> bool:
    return bool(days) and len(days) == length and all(map(_day, days)) and all(
        a < b for a, b in zip(days, days[1:])
    )


def _valid_bars(highs, lows, closes, volumes) -> bool:
    if not closes or any(not data or len(data) != len(closes) for data in (highs, lows, volumes)):
        return False
    return all(
        all(map(_positive, (high, low, close))) and low <= close <= high and _number(vol) and vol >= 0
        for high, low, close, vol in zip(highs, lows, closes, volumes, strict=True)
    )


def _share_snapshot(symbol: str, db_path, as_of: str | None) -> tuple[str | None, float | None]:
    """TDCC sync stores thousands of shares (lots), irrespective of company size."""
    if not Path(db_path).is_file() or (as_of is not None and not _day(as_of)):
        return None, None
    code = symbol.strip().upper().split(".")[0]
    try:
        with db_session(db_path, readonly=True) as db:
            row = db.execute(
                """SELECT date, total_shares FROM tdcc_distribution
                   WHERE stock_id = ? AND date <= ? ORDER BY date DESC LIMIT 1""",
                (code, as_of or "9999-12-31"),
            ).fetchone()
        if row and _day(row[0]) and _positive(row[1]):
            # Preserve sub-lot inventory from the current TDCC file.
            shares = round(row[1] * 1000)
            if shares > 0 and shares / 1000 == row[1]:
                return row[0], row[1]
    except (OSError, sqlite3.Error) as exc:
        logger.debug("TDCC totals unavailable for %s: %s", code, exc)
    return None, None


def get_total_shares_from_tdcc(symbol: str, db_path=DB_PATH, as_of: str | None = None) -> float | None:
    """Return the most recent disclosed lot count at or before as_of."""
    return _share_snapshot(symbol, db_path, as_of)[1]


def calc_turnover_decay_cost(highs, lows, closes, volumes, total_shares_lots: float | None = None,
                             half_life_turnover: float = 0.60, volume_in_lots: bool = False) -> dict[str, Any]:
    """Weight typical prices by volume and turnover *after* each observation.

    A single, dated TDCC denominator is held fixed throughout the calculation.
    The default half-life is 60% turnover. This is a reference price only.
    """
    if not _positive(half_life_turnover):
        raise ValueError("half_life_turnover must be positive and finite")
    info = {
        "decayed_vwap": None, "deviation_pct": None, "total_shares_lots": None,
        "cumulative_turnover_pct": None, "turnover_cycles": None,
        "half_life_turnover": half_life_turnover, "observations": 0,
        "status": "DATA_UNAVAILABLE",
    }
    if not _valid_bars(highs, lows, closes, volumes):
        return {**info, "reason": "INVALID_BARS"}
    if not _positive(total_shares_lots):
        return {**info, "reason": "MISSING_TDCC_TOTAL"}
    info["total_shares_lots"] = total_shares_lots
    if sum(vol > 0 for vol in volumes) < MIN_DECAY_BARS:
        return {**info, "reason": "INSUFFICIENT_VOLUME_HISTORY"}

    running, weighted, weights = 0.0, [], []
    for i in range(len(closes) - 1, -1, -1):
        lots = volumes[i] if volume_in_lots else volumes[i] / 1000
        if not lots:
            continue
        typical = (highs[i] + lows[i] + closes[i]) / 3
        weight = lots * 2 ** (-running / half_life_turnover)
        weighted.append(typical * weight)
        weights.append(weight)
        running += lots / total_shares_lots
    average = math.fsum(weighted) / math.fsum(weights)
    return {
        **info, "status": "SUCCESS", "reason": None, "observations": len(weights),
        "decayed_vwap": round(average, 2),
        "deviation_pct": round((closes[-1] / average - 1) * 100, 1),
        "cumulative_turnover_pct": round(running * 100, 1), "turnover_cycles": round(running, 2),
    }


def calc_winner_trapped_ratio(highs, lows, closes, volumes, current_price: float,
                              lookback_bars: int = 120) -> dict[str, Any]:
    """Estimate the fraction of recent volume at or below the reference price.

    Volume is uniform over each bar's high-low range, including flat bars as
    point masses. Repeated turnover counts multiple times. The mean uses HLC3.
    """
    if type(lookback_bars) is not int or lookback_bars <= 0:
        raise ValueError("lookback_bars must be a positive integer")
    unavailable = {
        "winner_ratio_pct": None, "trapped_ratio_pct": None, "avg_holder_cost": None,
        "avg_unrealized_pnl_pct": None, "status": "DATA_UNAVAILABLE",
        "status_label": "成交量分布資料不足", "desc": "需要正成交量及完整的同日高低收盤價。",
        "observations": 0, "lookback_bars": lookback_bars, "volume_shares": None,
    }
    if not _positive(current_price) or not _valid_bars(highs, lows, closes, volumes):
        return unavailable
    below, weighted, volume = [], [], []
    for i in range(max(0, len(closes) - lookback_bars), len(closes)):
        high, low, close, vol = highs[i], lows[i], closes[i], volumes[i]
        if not vol:
            continue
        if current_price >= high:
            fraction = 1.0
        elif current_price <= low:
            fraction = 0.0
        else:
            fraction = (current_price - low) / (high - low)
        below.append(vol * fraction)
        weighted.append((high + low + close) / 3 * vol)
        volume.append(vol)
    if not volume:
        return unavailable
    total = math.fsum(volume)
    share = round(math.fsum(below) / total * 100, 1)
    avg = math.fsum(weighted) / total
    return {
        "winner_ratio_pct": share, "trapped_ratio_pct": round(100 - share, 1),
        "avg_holder_cost": round(avg, 2), "avg_unrealized_pnl_pct": round((current_price / avg - 1) * 100, 1),
        "status": "VOLUME_DISTRIBUTION", "status_label": "日線成交量估算",
        "observations": len(volume), "lookback_bars": lookback_bars, "volume_shares": total,
        "desc": f"假設每日成交量在最高與最低價間均勻分布，估計 {share:g}% 成交量位於參考價以下或相等。",
    }


def calc_segmented_institutional_costs(symbol: str, dates, highs, lows, closes, volumes,
                                       current_price: float, db_path=DB_PATH) -> dict[str, Any]:
    """HLC3 weighted by each group's positive daily net share flow.

    No inferred short positions, subsequent ownership, or quarter-end trading
    plans. Only exact dates with both a price and a report may contribute.
    """
    result = {
        "matched_reports": 0, "first_report": None, "last_report": None,
        "trust_radar": None, "has_margin_cost": False, "margin_cost": None,
        "margin_pnl_pct": None, "method": "POSITIVE_NET_BUY_HLC3",
    }
    for key in GROUPS:
        result.update({
            f"has_{key}_cost": False, f"{key}_cost": None, f"{key}_price_gap_pct": None,
            f"{key}_net_buy_lots": None, f"{key}_buy_dates": 0,
            f"{key}_active_lots": None, f"{key}_pnl_pct": None,
        })
    result["report_source"] = None
    if (not _positive(current_price) or not _valid_calendar(dates, len(closes))
            or not _valid_bars(highs, lows, closes, volumes)):
        return result
    code = symbol.upper().strip().split(".")[0]
    # The branch reader uses market_data.db. The institutional snapshot may be
    # on a later date. Choose one source that actually overlaps these bars.
    # Never add the two sources together or reach outside a custom directory.
    paths = [Path(db_path)]
    if Path(db_path) == DB_PATH:
        paths.insert(0, DB_PATH.with_name("market_data.db"))
    reports = {}
    overlap = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            with db_session(path, readonly=True) as db:
                rows = db.execute(
                    """SELECT trade_date, trust_net, foreign_net, dealer_prop_net
                       FROM institutional_daily WHERE code = ? AND trade_date BETWEEN ? AND ?""",
                    (code, dates[0], dates[-1]),
                ).fetchall()
        except (OSError, sqlite3.Error) as exc:
            logger.debug("Net flow history unavailable for %s: %s", code, exc)
            continue
        reports = {r[0]: r[1:] for r in rows}
        if len(reports) != len(rows):
            return result
        overlap = [i for i, day in enumerate(dates) if day in reports and volumes[i] > 0]
        if overlap:
            result["report_source"] = "BRANCH_REPORTS" if path.name == "market_data.db" else "INSTITUTIONAL"
            break
    if not overlap:
        return result
    result.update({
        "matched_reports": len(overlap), "first_report": dates[overlap[0]], "last_report": dates[overlap[-1]],
    })
    for column, key in enumerate(GROUPS):
        pairs = [
            ((highs[i] + lows[i] + closes[i]) / 3, reports[dates[i]][column])
            for i in overlap if _positive(reports[dates[i]][column])
        ]
        if not pairs:
            continue
        shares = math.fsum(weight for _, weight in pairs)
        reference = math.fsum(value * weight for value, weight in pairs) / shares
        result.update({
            f"has_{key}_cost": True, f"{key}_cost": round(reference, 2),
            f"{key}_net_buy_lots": shares / 1000, f"{key}_buy_dates": len(pairs),
            f"{key}_price_gap_pct": round((current_price / reference - 1) * 100, 2),
        })
    return result


def calc_cost_resonance_band(cost_candidates: dict[str, float], current_price: float,
                             tolerance_pct: float = 0.025) -> dict[str, Any]:
    """Find a group of references whose full high/low spread fits tolerance.

    Maximize count, then minimize relative spread, then distance to spot. A
    lone observation cannot form a cluster. The center has no predictive role.
    """
    if not _number(tolerance_pct) or not 0 <= tolerance_pct < 1:
        raise ValueError("tolerance_pct must be a fraction from zero up to one")
    prices = sorted((p, key) for key, p in cost_candidates.items() if _positive(p))
    result = {
        "resonance_level": "NONE", "label": "缺少相近的價格參考",
        "cluster_range": None, "cluster_center": None, "density_count": 0,
        "magnet_pull_pct": None, "clustered_names": [], "candidate_count": len(prices),
        "tolerance_pct": tolerance_pct * 100, "desc": "至少需要兩筆在設定價差內的參考值。",
    }
    if not _positive(current_price):
        return result
    winner = None
    for start, (low, _) in enumerate(prices):
        for stop in range(start + 1, len(prices)):
            high = prices[stop][0]
            width = (high - low) / low
            if width > tolerance_pct and not math.isclose(width, tolerance_pct, rel_tol=1e-12):
                break
            group = prices[start:stop + 1]
            center = math.fsum(p for p, _ in group) / len(group)
            score = (-len(group), width, abs(center - current_price))
            if winner is None or score < winner[0]:
                winner = (score, group, center)
    if not winner:
        return result
    _, cluster, center = winner
    count = len(cluster)
    return {
        **result, "resonance_level": "CLUSTER",
        "label": f"{count} 項參考價接近",
        "cluster_range": (round(cluster[0][0], 2), round(cluster[-1][0], 2)),
        "cluster_center": round(center, 2), "density_count": count,
        "clustered_names": [name for _, name in cluster],
        "magnet_pull_pct": round((current_price / center - 1) * 100, 1),
        "desc": f"{count} 項參考價的最高與最低差距不超過 {tolerance_pct:.1%}，可能使用相同資料。",
    }


def analyze_institutional_cost_profile(symbol: str, dates, highs, lows, closes, volumes,
                                       avwap_cost: float | None = None, poc_cost: float | None = None,
                                       margin_cost: float | None = None, db_path=DB_PATH,
                                       *, lookback_bars: int = 120) -> dict[str, Any]:
    """Dated references. Missing observations never become a quote or a zero gain."""
    usable = _valid_calendar(dates, len(closes or [])) and _valid_bars(highs, lows, closes, volumes)
    if not usable:
        dates, highs, lows, closes, volumes = [], [], [], [], []
    spot = closes[-1] if usable else None
    cutoff = dates[-1] if usable else None
    tdcc_date, lots = _share_snapshot(symbol, db_path, cutoff) if usable else (None, None)
    decay = calc_turnover_decay_cost(highs, lows, closes, volumes, total_shares_lots=lots)
    decay.update({"tdcc_date": tdcc_date, "start_date": dates[0] if dates else None, "end_date": cutoff})
    distribution = calc_winner_trapped_ratio(highs, lows, closes, volumes, spot, lookback_bars)
    distribution["start_date"] = dates[-min(len(dates), distribution["lookback_bars"])] if dates else None
    distribution["end_date"] = cutoff
    segments = calc_segmented_institutional_costs(symbol, dates, highs, lows, closes, volumes, spot, db_path)
    candidates = {}
    if decay["decayed_vwap"] is not None:
        candidates["TURNOVER"] = decay["decayed_vwap"]
    if len(closes) >= 20 and min(volumes[-20:]) > 0:
        candidates["SMA20"] = round(math.fsum(closes[-20:]) / 20, 2)
    if usable:
        for key, price in (("AVWAP", avwap_cost), ("POC", poc_cost), ("MARGIN_MODEL", margin_cost)):
            if _positive(price):
                candidates[key] = round(price, 2)
        if "MARGIN_MODEL" in candidates:
            segments.update({"has_margin_cost": True, "margin_cost": candidates["MARGIN_MODEL"]})
        for key in GROUPS:
            if segments[f"has_{key}_cost"]:
                candidates[f"{key.upper()}_POSITIVE_NET"] = segments[f"{key}_cost"]
    return {
        "symbol": symbol, "as_of": cutoff, "current_price": spot, "curr_price": spot,
        "status": "SUCCESS" if distribution["winner_ratio_pct"] is not None else "DATA_UNAVAILABLE",
        "decay_cost": decay, "winner_trapped": distribution, "segmented_costs": segments,
        "resonance_band": calc_cost_resonance_band(candidates, spot), "cost_candidates": candidates,
    }
