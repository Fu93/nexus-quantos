"""Sampled public cash-market quotes. No generated trades, sides or book levels."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import date
import json
import logging
import math
import os
import re
import threading
import time
from typing import Any, Dict, Optional
import urllib.request

from core.market_time import market_now
from core.quote_observations import (
    MAX_AGE_SEC, MAX_SAMPLES, fresh, market_open, observed_flow, spread_ticks, top_of_book,
)
from core.tick_mesh import get_tick_size

logger = logging.getLogger(__name__)
_MIS_CACHE_TTL_SEC = 5.0
_MIS_FAIL_TTL_SEC = 30.0
_EOD_CACHE_TTL_SEC = 60.0


def get_twse_tick_size(price: float) -> float:
    """Backward-compatible ordinary equity tick."""
    return get_tick_size(price)


@dataclass
class Level2Quote:
    level: int
    price: float
    lots: int
    depth_pct: float


def _code(symbol):
    code = symbol.strip().upper().removesuffix(".TWO").removesuffix(".TW")
    if not re.fullmatch(r"[A-Z0-9]{4,6}", code):
        raise ValueError("Invalid cash-market symbol")
    return code


def _price(p):
    return type(p) in (int, float) and math.isfinite(p) and 0 < p < 1e12


def _changes(price, ref):
    if not _price(price) or not _price(ref):
        return {"change_twd": None, "change_pct": None}
    return {"change_twd": round(price - ref, 2), "change_pct": round((price / ref - 1) * 100, 2)}


def _public_quote(code):
    from core.board_registry import guess_board
    from core.realtime_orderbook_engine import RealtimeOrderBookEngine

    markets = ("otc", "tse") if guess_board(code) == ".TWO" else ("tse", "otc")
    channels = "%7C".join(f"{market}_{code}.tw" for market in markets)
    url = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=" + channels
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=3) as response:
        data = json.load(response)
    if not isinstance(data, dict) or data.get("rtcode") != "0000":
        return None
    parser = RealtimeOrderBookEngine()
    matches = []
    now = market_now()
    for item in data.get("msgArray", []):
        if not isinstance(item, dict) or item.get("ex") not in markets:
            continue
        snap = parser.parse_mis_data(item)
        if fresh(snap, code, now):
            matches.append((snap, item["ex"]))
    return matches[0] if len(matches) == 1 else None


def _level_data(snap):
    bids, asks = snap.bids, snap.asks
    b_total, a_total = sum(q for _, q in bids), sum(q for _, q in asks)
    largest = max((q for _, q in bids + asks), default=None)

    def levels(side):
        return [{"level": i, "price": p, "lots": q, "depth_pct": round(q / largest * 100, 1)}
                for i, (p, q) in enumerate(side, 1)]

    paired = bool(bids and asks)
    values = {"bids": levels(bids), "asks": levels(asks), "total_bid_lots": b_total if bids else None,
              "total_ask_lots": a_total if asks else None, "depth_available": paired,
              "buy_pressure_pct": None, "sell_pressure_pct": None, "book_imbalance": None,
              "microprice": None, "mid_price": None, "spread": None, "spread_ticks": None, "spread_bps": None}
    if paired:
        (bid, bq), (ask, aq) = bids[0], asks[0]
        mid = (bid + ask) / 2
        buy_pct = round(100 * b_total / (b_total + a_total), 1)
        values.update({
            "buy_pressure_pct": buy_pct, "sell_pressure_pct": round(100 - buy_pct, 1),
            "book_imbalance": (b_total - a_total) / (b_total + a_total),
            "microprice": round((bid * aq + ask * bq) / (bq + aq), 6), "mid_price": round(mid, 4),
            "spread": round(ask - bid, 2), "spread_ticks": spread_ticks(snap.symbol, bid, ask),
            "spread_bps": round(10000 * (ask - bid) / mid, 2),
        })
    return values


class TaiwanOrderBookL2:
    """Isolate the daily fallback, polled book and any explicit tick replay."""

    def __init__(self, code: str, initial_price: float | None = None, prev_close: float | None = None):
        self.code = _code(code)
        if initial_price is not None and not _price(initial_price):
            raise ValueError("Invalid initial price")
        if prev_close is not None and not _price(prev_close):
            raise ValueError("Invalid reference price")
        self.is_custom_price = initial_price is not None
        self.current_price = initial_price
        self.prev_close = prev_close
        self._provided_ref = prev_close
        self.total_volume_lots = self.cumulative_cvd_lots = None
        self._eod_date = self._eod_shares = None
        self._eod_read_at = None
        self._eod_stale = False
        self._lock = threading.RLock()
        self._order_flow_instance = None
        self._mis_cache_at = self._mis_fail_at = None
        self._reset_samples()

    def _reset_samples(self):
        self.recent_trades = []
        self._quotes = []
        self._mis_cache_snap = self._last_quote = self._last_board = None

    @property
    def order_flow(self):
        """A book poll alone cannot supply tick CVD."""
        with self._lock:
            if self._order_flow_instance is None:
                from core.order_flow_engine import InstitutionalOrderFlowEngine
                self._order_flow_instance = InstitutionalOrderFlowEngine(self.code)
            return self._order_flow_instance

    def _load_eod_baseline(self, now):
        from core.data_provider import DataProvider

        if self.is_custom_price:
            return
        ts = time.monotonic()
        if self._eod_read_at is not None and ts - self._eod_read_at < _EOD_CACHE_TTL_SEC:
            return
        self._eod_read_at = ts
        self.current_price = self.prev_close = self.total_volume_lots = None
        self._eod_date = self._eod_shares = None
        self._eod_stale = False
        try:
            data = DataProvider.get_kline(self.code, days=5)
            if data is None:
                return
            closes = getattr(data, "raw_closes", None) or data.closes
            rows = []
            for day, price, volume in zip(data.dates, closes, data.volumes, strict=True):
                if (type(volume) not in (float, int) or not math.isfinite(volume)
                        or volume < 0 or int(volume) != volume):
                    raise ValueError("Invalid share count")
                if volume == 0:
                    continue
                session = date.fromisoformat(day)
                if (session > now.date() or session.isoformat() != day or (rows and day <= rows[-1][0])
                        or not _price(price)):
                    raise ValueError("Invalid daily observation")
                rows.append((day, price, int(volume)))
            if rows:
                self._eod_date, self.current_price, self._eod_shares = rows[-1]
                self.total_volume_lots = self._eod_shares / 1000
                self.prev_close = self._provided_ref or (rows[-2][1] if len(rows) > 1 else None)
                self._eod_stale = bool(getattr(data, "is_stale", False))
        except (AttributeError, ValueError, TypeError, OSError, OverflowError) as exc:
            logger.debug("EOD snapshot rejected for %s: %s", self.code, exc)

    def _observe(self, snap, board):
        previous = self._last_quote
        if previous:
            gap = snap.timestamp - previous.timestamp
            if (previous.data_date != snap.data_date or self._last_board != board or gap > MAX_AGE_SEC):
                self._reset_samples()
                previous = None
            elif (gap < 0 or snap.cum_volume < previous.cum_volume
                    or (gap == 0 and snap != previous)):
                raise ValueError("Ambiguous exchange sequence")
            elif gap == 0:
                return self._mis_cache_snap

        if snap.bids and snap.asks:
            self._quotes.append(top_of_book(snap))
            del self._quotes[:-MAX_SAMPLES]
        else:
            self._quotes.clear()

        # MIS can repeat the same match over several book changes. A snapshot
        # reveals neither every intervening trade nor the initiating party.
        last_trade = None
        if snap.tick_volume:
            key = (snap.match_time, snap.match_price, snap.tick_volume, snap.cum_volume)
            if self.recent_trades and key == self.recent_trades[-1][0]:
                last_trade = self.recent_trades[-1][1]
            elif previous is None or snap.cum_volume > previous.cum_volume:
                if previous and snap.tick_volume > snap.cum_volume - previous.cum_volume:
                    raise ValueError("Trade exceeds the observed volume change")
                direction = None
                if self.recent_trades:
                    prev_price = self.recent_trades[-1][1]["price"]
                    direction = ("UPTICK" if snap.match_price > prev_price else
                                 "DOWNTICK" if snap.match_price < prev_price else "UNCHANGED")
                last_trade = {"time": snap.match_time, "price": snap.match_price, "lots": snap.tick_volume,
                              "side": None, "direction": direction}
                self.recent_trades.append((key, last_trade))
                del self.recent_trades[:-15]

        self._last_quote, self._last_board = snap, board
        return {
            "status": "success", "code": self.code, "board": board, "is_live": True, "is_simulated": False,
            "source": "TWSE_MIS_LIVE", "data_quality": "LIVE", "market_status": "OPEN",
            "timestamp": f"{snap.data_date} {snap.quote_time}", "data_date": snap.data_date,
            "match_time": snap.match_time, "quote_time": snap.quote_time, "update_ms": snap.update_ms,
            "timestamp_ms": round(snap.timestamp * 1000), "timezone": "Asia/Taipei",
            "current_price": snap.match_price, "prev_close": snap.prev_close,
            "total_volume_lots": snap.cum_volume, "cumulative_cvd_lots": None,
            "limit_up_price": snap.limit_up, "limit_down_price": snap.limit_down,
            "last_tick": last_trade, "recent_trades": [t for _, t in reversed(self.recent_trades)],
            "trade_coverage": "sampled", "best_quotes": list(self._quotes),
            **_changes(snap.match_price, snap.prev_close), **_level_data(snap), **observed_flow(self._quotes),
        }

    def _fetch_live_mis_snapshot(self, now):
        if self.is_custom_price or not market_open(now):
            self._reset_samples()
            self._mis_fail_at = None
            return None
        ts = time.monotonic()
        if (self._mis_cache_snap and ts - self._mis_cache_at < _MIS_CACHE_TTL_SEC
                and fresh(self._last_quote, self.code, now)):
            return deepcopy(self._mis_cache_snap)
        if self._mis_fail_at is not None and ts - self._mis_fail_at < _MIS_FAIL_TTL_SEC:
            return None
        try:
            result = _public_quote(self.code)
            if result and fresh(result[0], self.code, market_now()):
                self._mis_cache_snap = self._observe(*result)
                self._mis_cache_at = time.monotonic()
                self._mis_fail_at = None
                return deepcopy(self._mis_cache_snap)
        except (OSError, TypeError, ValueError, LookupError, OverflowError) as exc:
            logger.debug("Public quote unavailable for %s: %s", self.code, exc)
        self._reset_samples()
        self._mis_fail_at = time.monotonic()
        return None

    def next_tick(self) -> dict[str, Any]:
        return self.get_snapshot()

    def get_snapshot(self, last_tick=None) -> dict[str, Any]:
        """Return detached data. Never attach a caller's trade to a daily close."""
        with self._lock:
            now = market_now()
            live = self._fetch_live_mis_snapshot(now)
            if live:
                return live
            self._load_eod_baseline(now)
            priced = self.current_price is not None
            frozen = os.getenv("QUANTOS_FROZEN_DEMO") == "1"
            return {
                "status": "success" if priced else "DATA_UNAVAILABLE",
                "reason": "NO_SNAPSHOT_DEPTH" if priced else "NO_DATA",
                "code": self.code, "is_live": False, "is_simulated": False,
                "frozen": frozen, "data_date": self._eod_date, "timestamp": self._eod_date,
                "timezone": "Asia/Taipei", "source": "EOD_SNAPSHOT" if priced else "UNAVAILABLE",
                "price_origin": "CALLER" if self.is_custom_price else "DAILY_CLOSE" if priced else None,
                "market_status": "FROZEN" if frozen else "NO_LIVE_BOOK" if market_open(now) else "OFF_HOURS",
                "data_quality": "OFF_HOURS_NO_LOB" if priced else "UNINITIALIZED", "is_stale": self._eod_stale,
                "current_price": self.current_price, "prev_close": self.prev_close,
                "total_volume_shares": self._eod_shares, "total_volume_lots": self.total_volume_lots,
                "cumulative_cvd_lots": None, "limit_up_price": None, "limit_down_price": None,
                "depth_available": False, "bids": [], "asks": [], "best_quotes": [],
                "total_bid_lots": None, "total_ask_lots": None, "buy_pressure_pct": None,
                "sell_pressure_pct": None, "last_tick": None, "recent_trades": [],
                "spread": None, "microprice": None, "spread_ticks": None,
                **_changes(self.current_price, self.prev_close), **observed_flow([]),
            }
# ── 盤口來源分類 (真實 / 快照 / 模擬) ─────────────────────────────────────
# 評分、訊號與下單路徑只能接受 LIVE (需要五檔) 或 SNAPSHOT (僅價格)；
# SIMULATED 一律拒絕並記錄，避免合成盤口以真實身份進入決策。
PROVENANCE_LIVE = "LIVE"
PROVENANCE_SNAPSHOT = "SNAPSHOT"
PROVENANCE_SIMULATED = "SIMULATED"
PROVENANCE_UNAVAILABLE = "UNAVAILABLE"

_SIMULATED_QUALITIES = {"SIMULATED", "SYNTHETIC", "MOCK", "FAKE"}
_SNAPSHOT_QUALITIES = {"OFF_HOURS_NO_LOB", "EOD_SNAPSHOT"}


def snapshot_provenance(snap: Optional[Dict[str, Any]]) -> str:
    """將盤口快照歸類為 LIVE / SNAPSHOT / SIMULATED / UNAVAILABLE。

    以 data_quality 與 is_live 為權威；source 內含 SIMULATED 字樣亦視為模擬。
    無法辨識的一律視為 UNAVAILABLE（fail closed），不得當成真實資料。
    """
    if not isinstance(snap, dict):
        return PROVENANCE_UNAVAILABLE
    quality = str(snap.get("data_quality") or "").upper()
    source = str(snap.get("source") or "").upper()
    if snap.get("is_simulated") is True or quality in _SIMULATED_QUALITIES or "SIMULATED" in source:
        return PROVENANCE_SIMULATED
    if snap.get("is_live") is True and quality == "LIVE":
        return PROVENANCE_LIVE
    if quality in _SNAPSHOT_QUALITIES or source == "EOD_SNAPSHOT":
        return PROVENANCE_SNAPSHOT
    return PROVENANCE_UNAVAILABLE


def is_trusted_price_snapshot(snap: Optional[Dict[str, Any]]) -> bool:
    """價格可否作為決策輸入：只接受真實盤口或真實 EOD 快照。"""
    return (snapshot_provenance(snap) in (PROVENANCE_LIVE, PROVENANCE_SNAPSHOT)
            and _price(snap.get("current_price")) and not snap.get("is_stale")
            and snap.get("price_origin") != "CALLER")


def is_trusted_book_snapshot(snap: Optional[Dict[str, Any]]) -> bool:
    """五檔可否用於 OFI/微結構：只接受帶非空買賣五檔的 LIVE 盤口。"""
    if snapshot_provenance(snap) != PROVENANCE_LIVE or not is_trusted_price_snapshot(snap):
        return False
    return bool(snap.get("bids")) and bool(snap.get("asks"))


# Global registry of OrderBookL2 instances
_orderbooks: dict[str, TaiwanOrderBookL2] = {}
_books_lock = threading.Lock()


def get_order_book(code: str, initial_price: Optional[float] = None) -> TaiwanOrderBookL2:
    symbol = _code(code)
    if initial_price is not None:
        return TaiwanOrderBookL2(symbol, initial_price=initial_price)
    with _books_lock:
        if symbol not in _orderbooks:
            _orderbooks[symbol] = TaiwanOrderBookL2(symbol)
        return _orderbooks[symbol]
