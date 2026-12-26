# -*- coding: utf-8 -*-
"""Dated TWSE/TPEx restrictions and historical turnover for the DISP view."""

from datetime import date
import math
import os
import sqlite3
from typing import Dict, Any, List, Optional

from core.db_helper import db_session
from core.regulatory_guardrail import (
    DB_PATH, SYMBOL, regulatory_snapshot, resolve_regulatory_risk, session_day,
)


class DisposalStockEngine:
    """Only exchange notices establish the terms of an auction."""

    def __init__(self, db_path=None):
        self.db_path = db_path or DB_PATH

    def _resolve_stock_name(self, clean_code, fallback_name=None):
        from core.securities_master import SecuritiesMaster

        sec = SecuritiesMaster.get().lookup(clean_code)
        if sec and sec.name:
            return sec.name
        return fallback_name.strip() if fallback_name and "\ufffd" not in fallback_name else clean_code

    def _get_db_disposal(self, clean_code, as_of_date=None):
        """Legacy raw-record inspection. A raw row alone cannot establish current status."""
        if not os.path.isfile(self.db_path):
            return None
        try:
            with db_session(self.db_path, readonly=True, row_factory=True) as db:
                row = db.execute("""
                    SELECT date, stock_id, stock_name, status, disposition_type, period, reason, market
                    FROM regulatory_status WHERE stock_id=? AND date<=? ORDER BY date DESC LIMIT 1
                """, (clean_code, session_day(as_of_date))).fetchone()
                return dict(row) if row else None
        except (sqlite3.Error, OSError, ValueError):
            return None

    def _snapshot(self, as_of_date):
        try:
            return regulatory_snapshot(self.db_path, as_of_date)
        except (sqlite3.Error, OSError, ValueError):
            return {"active": {}, "coverage": "DATA_UNAVAILABLE", "as_of_date": None, "fetched_at": None}

    def _describe(self, code, snapshot):
        risk = resolve_regulatory_risk(code, snapshot)
        state, day = risk["status"], risk["as_of_date"]
        restricted = state == "DISPOSITION"
        minutes = risk.get("interval_minutes") if restricted else None
        end = risk.get("end_date") if restricted else None
        days = (date.fromisoformat(end) - date.fromisoformat(day)).days if end else None
        mode = f"{minutes}_MIN_CALL_AUCTION" if minutes else None
        return {
            "symbol": risk["stock_id"], "name": self._resolve_stock_name(risk["stock_id"], risk.get("stock_name")),
            "status": state, "as_of_date": day, "coverage": risk["coverage"],
            "fetched_at": risk["fetched_at"], "market": risk.get("market"), "notices": risk["notices"],
            "is_disposed": None if state == "DATA_UNAVAILABLE" else restricted,
            "disposal_level": risk.get("disposal_level") if restricted else (0 if state == "NORMAL" else None),
            "interval_minutes": minutes, "matching_mode": mode, "announced_on": risk.get("announced_on"),
            "pre_collection_desc": None, "pre_collection_threshold_lots": None,
            "pre_collection_cumulative_lots": None, "financing_restricted": None, "shorting_restricted": None,
            "start_date": risk.get("start_date") if restricted else None, "end_date": end,
            "days_remaining": days, "days_unit": "calendar", "liquidity_drop_pct": None,
            "reason": risk["reason"], "comment": risk["reason"],
            "data_source": "EXCHANGE_REGULATORY_DB" if risk["coverage"] != "DATA_UNAVAILABLE" else None,
        }

    def get_disposal_status(self, symbol: str, as_of_date=None) -> Dict[str, Any]:
        return self._describe(symbol, self._snapshot(as_of_date))

    def get_market_snapshot(self, as_of_date=None):
        snapshot = self._snapshot(as_of_date)
        rows = [self._describe(code, snapshot) for code, items in sorted(snapshot["active"].items())
                if items[0]["status"] == "DISPOSITION"]
        return {k: snapshot[k] for k in ("as_of_date", "coverage", "fetched_at")} | {
            "disposals": rows, "count": len(rows) if snapshot["coverage"] != "DATA_UNAVAILABLE" else None,
        }

    def get_all_active_disposals(self, as_of_date=None) -> List[Dict[str, Any]]:
        return self.get_market_snapshot(as_of_date)["disposals"]

    def calculate_amii_and_slippage(self, symbol, order_size_lots, is_buy=True, as_of_date=None):
        """Preserve the route's keys, withhold execution estimates lacking auction prints.

        Daily bars support an order/ADV scenario and an Amihud observation.
        They cannot measure order queue depth or the price of a future match.
        """
        from core.data_provider import DataProvider
        from core.market_microstructure_engine import calc_amihud_illiquidity

        clean = str(symbol).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        if (not SYMBOL.fullmatch(clean) or type(order_size_lots) not in (int, float)
                or not 0 < order_size_lots <= 1e9 or int(order_size_lots) != order_size_lots):
            raise ValueError("Expected a valid security code and a positive whole number of lots")
        day = session_day(as_of_date)
        base = {
            "symbol": clean, "order_size_lots": order_size_lots, "action": "BUY" if is_buy else "SELL",
            "expected_execution_price": None, "slippage_twd": None, "slippage_pct": None,
            "amii_imbalance_bps": None, "risk_tier": None, "daily_auction_cycles": None,
            "auction_data_status": "NO_AUCTION_TRADES", "as_of_date": day,
        }
        unavailable = dict(base, status="DATA_UNAVAILABLE", error=f"No valid price history for {clean}")
        prices, _ = DataProvider._load_cached_kline(clean, [".TW", ".TWO"])
        if not isinstance(prices, dict):
            return unavailable
        series = [prices.get(k) for k in ("dates", "h", "l", "c", "v")]
        if not all(isinstance(seq, list) for seq in series) or len({len(seq) for seq in series}) != 1:
            return unavailable
        try:
            dates = [date.fromisoformat(str(d)).isoformat() for d in series[0]]
        except ValueError:
            return unavailable
        if any(a >= b for a, b in zip(dates, dates[1:])):
            return unavailable
        end = sum(d <= day for d in dates)
        if end < 21:
            return unavailable
        high, low, close, volume = [s[end - 21:end] for s in series[1:]]
        liquidity = calc_amihud_illiquidity(high, low, close, volume)
        if liquidity["samples"] != 20:
            return unavailable
        adv_lots = math.fsum(volume[1:]) / 20 / 1000
        if adv_lots <= 0 or not math.isfinite(adv_lots):
            return unavailable
        return dict(
            base, status="PARTIAL", benchmark_price=close[-1], price_date=dates[end - 1],
            adv_lots=adv_lots, order_share_pct=order_size_lots / adv_lots * 100,
            amihud_pct_per_100m=liquidity["illiq_ratio"], samples=liquidity["samples"],
        )


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _positive(value):
    return _finite(value) and value > 0


class DisposalWarningStateMachine:
    """Optional threshold scenarios. Neither a disclosure nor a calibrated forecast."""

    @staticmethod
    def evaluate_attention_conditions(
        price_series: List[float], volume_series: List[float],
        high_series: Optional[List[float]] = None, low_series: Optional[List[float]] = None,
        day_trade_volumes: Optional[List[float]] = None, total_shares_outstanding: Optional[float] = None,
        benchmark_6d_return: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Return observed screens without substituting a share count or index move."""
        unavailable = dict(status="DATA_UNAVAILABLE", is_attention_triggered=None, attention_reasons=[],
                           attention_score=None, metrics={})
        if len(price_series) < 7 or len(price_series) != len(volume_series) or not all(
            _positive(x) for x in price_series[-61:] + volume_series[-6:]
        ):
            return unavailable
        last = price_series[-1]
        moves = {n: last / price_series[-n - 1] - 1 if len(price_series) > n else None for n in (6, 30, 60)}
        reasons = []
        measured = score = 0.
        if _finite(benchmark_6d_return):
            measured += .35
            relative = moves[6] - benchmark_6d_return
            if moves[6] >= .32 and relative >= .20:
                reasons.append(f"6日累積漲幅達 {moves[6]:.1%}，高於大盤 {relative:.1%}")
                score += .35
        if moves[60] is not None or (moves[30] is not None and moves[30] >= 1):
            measured += .25
            if moves[30] >= 1 or moves[60] >= 1.3:
                reasons.append("達到長期價格變化門檻")
                score += .25
        turnover = six = day_ratio = amplitude = None
        if _positive(total_shares_outstanding):
            measured += .20
            turnover = volume_series[-1] / total_shares_outstanding
            six = math.fsum(volume_series[-6:]) / total_shares_outstanding
            if turnover >= .1 and six >= .5:
                reasons.append(f"週轉率過高，當日 {turnover:.1%}，六日合計 {six:.1%}")
                score += .20
        if day_trade_volumes and len(day_trade_volumes) >= 6 and all(
            _finite(x) and 0 <= x <= y for x, y in zip(day_trade_volumes[-6:], volume_series[-6:])
        ):
            measured += .15
            day_ratio = day_trade_volumes[-1] / volume_series[-1]
            if day_ratio >= .6 and math.fsum(day_trade_volumes[-6:]) / math.fsum(volume_series[-6:]) >= .6:
                reasons.append("當沖占比達 60%")
                score += .15
        if (high_series and low_series and _positive(low_series[-1]) and _positive(high_series[-1])
                and low_series[-1] <= last <= high_series[-1]):
            measured += .05
            amplitude = (high_series[-1] - low_series[-1]) / price_series[-2]
            if amplitude >= .15:
                reasons.append(f"單日振幅達 {amplitude:.1%}")
                score += .05

        def pct(x):
            return round(x * 100, 2) if x is not None else None

        complete = math.isclose(measured, 1)
        return {
            "status": "SCENARIO" if complete else "PARTIAL", "observed_weight": round(measured, 3),
            "is_attention_triggered": True if reasons else (False if complete else None),
            "attention_score": round(score, 3) if measured else None, "attention_reasons": reasons,
            "metrics": {
                **{f"return_{n}d_pct": pct(move) for n, move in moves.items()},
                "turnover_1d_pct": pct(turnover), "turnover_6d_pct": pct(six),
                "day_trade_ratio_1d_pct": pct(day_ratio), "amplitude_1d_pct": pct(amplitude),
            },
        }

    @staticmethod
    def evaluate_disposal_escalation_risk(
        consecutive_warning_days: int,
        warning_days_in_last_10: int,
        warning_days_in_last_30: int,
        current_disposal_level: int = 0
    ) -> Dict[str, Any]:
        """Compare counts against a research rule. Only an official notice establishes terms."""
        counts = (consecutive_warning_days, warning_days_in_last_10, warning_days_in_last_30)
        if (not all(type(value) is int and value >= 0 for value in counts)
                or not min(consecutive_warning_days, 10) <= warning_days_in_last_10 <= 10
                or not max(warning_days_in_last_10, min(consecutive_warning_days, 30)) <= warning_days_in_last_30 <= 30
                or type(current_disposal_level) is not int or current_disposal_level not in (0, 1, 2)):
            raise ValueError("Inconsistent warning history")
        triggers = []
        is_escalation_likely = False
        target_level = current_disposal_level

        if consecutive_warning_days >= 5:
            triggers.append(f"連續 {consecutive_warning_days} 個營業日列為注意股票")
            is_escalation_likely = True
        elif warning_days_in_last_10 >= 6:
            triggers.append(f"最近 10 個營業日內有 {warning_days_in_last_10} 日列為注意股票")
            is_escalation_likely = True
        elif warning_days_in_last_30 >= 12:
            triggers.append(f"最近 30 個營業日內有 {warning_days_in_last_30} 日列為注意股票")
            is_escalation_likely = True

        if is_escalation_likely:
            if current_disposal_level == 0:
                target_level = 1
            else:
                target_level = 2

        return {
            "status": "SCENARIO", "is_escalation_likely": is_escalation_likely,
            "current_level": current_disposal_level, "predicted_next_level": target_level,
            "disposal_probability_pct": None, "matching_cycle_minutes": None,
            "pre_collection_requirement": None, "triggers": triggers,
            "comment": "次數篩選僅供觀察，處置期間、撮合頻率及預收條件以公告為準。",
        }


class DisposalUnfreezeDynamics:
    """Intraday sell-volume and price-location statistic. Requires aligned signed trades."""

    @staticmethod
    def calculate_dump_index(
        trade_volumes: List[float],
        trade_prices: List[float],
        tick_directions: List[int],
        high_30m: float,
        low_30m: float,
        vwap_30m: float
    ) -> Dict[str, Any]:
        if (not trade_volumes or not len(trade_volumes) == len(trade_prices) == len(tick_directions)
                or not all(_positive(x) for x in (high_30m, low_30m, vwap_30m))
                or not low_30m <= vwap_30m <= high_30m or high_30m == low_30m
                or any(not _positive(v) or not _positive(px) or not low_30m <= px <= high_30m
                       or not _finite(d) or d not in (-1, 1) for v, px, d in zip(trade_volumes, trade_prices, tick_directions))):
            return {"dump_index": None, "regime": "DATA_UNAVAILABLE", "action_recommendation": None}

        sell_vol = math.fsum(v for v, d in zip(trade_volumes, tick_directions) if d < 0)
        sell_pressure_ratio = sell_vol / math.fsum(trade_volumes)
        price_drop_ratio = (high_30m - vwap_30m) / (high_30m - low_30m)
        dump_index = round(sell_pressure_ratio * price_drop_ratio, 4)
        if dump_index >= .6:
            regime = "HIGH_VOLUME_DUMP"
        elif dump_index <= .25 and price_drop_ratio < .3:
            regime = "MOMENTUM_TAKEOVER_RALLY"
        else:
            regime = "NEUTRAL_REBALANCE"

        return {
            "dump_index": dump_index,
            "sell_pressure_ratio": round(sell_pressure_ratio, 3),
            "price_drop_ratio": round(price_drop_ratio, 3),
            "regime": regime,
            "action_recommendation": None
        }

