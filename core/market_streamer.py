# -*- coding: utf-8 -*-
"""
core/market_streamer.py
Taiwan Institutional Level 2 Order Book & Real-Time Tick Streamer.
Compliant with Taiwan Stock Exchange (TWSE) tick size rules and 5-Bid/5-Ask DOM mechanics.

資料品質三態 (2026-10-17 校正; 舊註解與實作不符, 已誠實改寫):
  - LIVE: 盤中向 TWSE MIS 取得真實 5-Bid/5-Ask, 回應標記 is_live=True,
    data_quality="LIVE", source="TWSE_MIS_LIVE" (含 TTL 快取)。
  - SNAPSHOT: 非盤中/無網路時只回傳 EOD 收盤快照 (is_live=False,
    data_quality="OFF_HOURS_NO_LOB", source="EOD_SNAPSHOT"), 五檔為空,
    不以線性公式捏造。
  - SIMULATED: 任何合成/測試盤口。本模組不產生, 但以 snapshot_provenance()
    明確識別; 評分/訊號/下單消費端必須拒絕, 僅可在標示為模擬的預演路徑使用。
"""

import time
import json
import urllib.request
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field

# 2026-10-04 深度除錯修復:
#   _fetch_live_mis_snapshot 原本使用未定義的 urllib (NameError 被 except 吞掉),
#   即時 5-Bid/5-Ask 從未生效, 所有請求都退回模擬資料。修正 import 的同時加入
#   正/負向 TTL 快取:
#     - 正向 5 秒: 同一檔在快取期內不重複打 TWSE MIS。
#     - 負向 30 秒: 休市/無網路/回應無效時, 不讓每個請求都卡 3 秒逾時。
_MIS_CACHE_TTL_SEC = 5.0
_MIS_FAIL_TTL_SEC = 30.0


def get_twse_tick_size(price: float) -> float:
    """台灣證券交易所 (TWSE) 股價級距升降單位規則"""
    if price < 10.0:
        return 0.01
    elif price < 50.0:
        return 0.05
    elif price < 100.0:
        return 0.1
    elif price < 500.0:
        return 0.5
    elif price < 1000.0:
        return 1.0
    else:
        return 5.0


@dataclass
class Level2Quote:
    level: int
    price: float
    lots: int
    depth_pct: float


class TaiwanOrderBookL2:
    """
    台股最佳五檔買賣盤 (Level 2 DOM) 與逐筆成交微結構聚合器。
    開盤時段獲取 TWSE MIS 真實 5-Bid / 5-Ask 深度；
    非開盤或測試時段精確遵循台股升降單位、委買委賣五檔深度比例與累積買賣量差 (CVD)。
    """

    def __init__(self, code: str, initial_price: Optional[float] = None, prev_close: Optional[float] = None):
        self.code = code.replace('.TWO', '').replace('.TW', '').strip()
        self.is_custom_price = (initial_price is not None and initial_price > 0)
        if self.is_custom_price:
            self.current_price = float(initial_price)
            self.prev_close = float(prev_close or initial_price * 0.985)
            self.total_volume_lots = 0
            self.cumulative_cvd_lots = 0
        else:
            self.current_price = 0.0
            self.prev_close = 0.0
            self.total_volume_lots = 0
            self.cumulative_cvd_lots = 0
            self._load_eod_baseline()
            if prev_close is not None and prev_close > 0:
                self.prev_close = float(prev_close)
        self.recent_trades: List[Dict[str, Any]] = []
        self._order_flow_instance = None
        # MIS 即時快照快取 (見 _MIS_CACHE_TTL_SEC 說明)
        self._mis_cache_snap: Optional[Dict[str, Any]] = None
        self._mis_cache_at: float = 0.0
        self._mis_fail_at: float = 0.0
        self._init_history()

    @property
    def order_flow(self):
        """延遲載入微結構訂單流引擎，避免模組頂層循環依賴"""
        if self._order_flow_instance is None:
            from core.order_flow_engine import InstitutionalOrderFlowEngine
            self._order_flow_instance = InstitutionalOrderFlowEngine(self.code)
        return self._order_flow_instance

    def _init_history(self):
        # 遵循 100% Zero-Mock 原則：初始化時絕不虛構假成交紀錄
        self.recent_trades = []

    def _load_eod_baseline(self):
        """讀取本地快取之最新收盤行情作為定盤基準"""
        try:
            from core.data_provider import DataProvider
            kline = DataProvider.get_kline(self.code, days=5)
            if kline and kline.closes:
                self.current_price = float(kline.closes[-1])
                self.prev_close = float(kline.closes[-2]) if len(kline.closes) > 1 else self.current_price
                if kline.volumes:
                    self.total_volume_lots = int(kline.volumes[-1])
        except Exception:
            pass

    def next_tick(self) -> Dict[str, Any]:
        """產出即時盤口或最新快照。非開盤或查無即時報價時返回真實 EOD 定盤狀態。"""
        if not getattr(self, "is_custom_price", False):
            live_snap = self._fetch_live_mis_snapshot()
            if live_snap:
                return live_snap
            return self.get_snapshot()

        return self.get_snapshot()

    def _fetch_live_mis_snapshot(self) -> Optional[Dict[str, Any]]:
        """開盤時段向 TWSE MIS 查詢真實 5-Bid / 5-Ask 深度 (含 TTL 快取)。

        2026-10-04: 修正 urllib 未 import 造成的 NameError 靜默失敗, 並加入
        正/負向 TTL 快取; 休市或無網路時不重複發送請求。
        """
        now = time.monotonic()
        if self._mis_cache_snap is not None and (now - self._mis_cache_at) < _MIS_CACHE_TTL_SEC:
            return self._mis_cache_snap
        if self._mis_fail_at and (now - self._mis_fail_at) < _MIS_FAIL_TTL_SEC:
            return None
        try:
            from core.board_registry import guess_board
            board_prefix = "otc" if (".TWO" in self.code or guess_board(self.code) == ".TWO") else "tse"
            url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={board_prefix}_{self.code}.tw"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            msg_arr = data.get("msgArray", [])
            if not msg_arr:
                self._mis_fail_at = time.monotonic()
                return None
            item = msg_arr[0]
            from core.realtime_orderbook_engine import RealtimeOrderBookEngine
            engine = RealtimeOrderBookEngine()
            snap = engine.parse_mis_data(item)
            if not snap or not snap.bids or not snap.asks:
                self._mis_fail_at = time.monotonic()
                return None

            if snap.prev_close > 0:
                self.prev_close = snap.prev_close
            self.current_price = snap.match_price if snap.match_price > 0 else self.current_price
            bids = [{"level": i+1, "price": p, "lots": v} for i, (p, v) in enumerate(snap.bids[:5])]
            asks = [{"level": i+1, "price": p, "lots": v} for i, (p, v) in enumerate(snap.asks[:5])]
            max_lots = max(max((b["lots"] for b in bids), default=1), max((a["lots"] for a in asks), default=1), 1)
            for b in bids:
                b["depth_pct"] = round((b["lots"] / max_lots) * 100, 1)
            for a in asks:
                a["depth_pct"] = round((a["lots"] / max_lots) * 100, 1)

            tot_bid = sum(b["lots"] for b in bids)
            tot_ask = sum(a["lots"] for a in asks)
            tot_dom = tot_bid + tot_ask
            buy_press = round((tot_bid / max(tot_dom, 1)) * 100, 1)
            change_twd = round(self.current_price - self.prev_close, 2)
            change_pct = round((change_twd / self.prev_close) * 100, 2) if self.prev_close > 0 else 0.0

            limit_up_p = snap.limit_up if snap.limit_up > 0 else round(self.prev_close * 1.10, 2)
            limit_down_p = snap.limit_down if snap.limit_down > 0 else round(self.prev_close * 0.90, 2)

            last_trade = None
            if snap.match_price > 0:
                t_str = snap.match_time or time.strftime("%H:%M:%S")
                if not self.recent_trades or self.recent_trades[-1].get("time") != t_str or self.recent_trades[-1].get("price") != self.current_price:
                    direction = "UNCHANGED"
                    if self.recent_trades:
                        last_p = self.recent_trades[-1]["price"]
                        direction = "UPTICK" if self.current_price > last_p else ("DOWNTICK" if self.current_price < last_p else "UNCHANGED")
                    last_trade = {
                        "time": t_str,
                        "price": self.current_price,
                        "lots": snap.tick_volume if snap.tick_volume > 0 else 1,
                        "side": "BUY" if buy_press >= 50.0 else "SELL",
                        "direction": direction
                    }
                    self.recent_trades.append(last_trade)
                    if len(self.recent_trades) > 15:
                        self.recent_trades.pop(0)

            last_tick_item = last_trade or (self.recent_trades[-1] if self.recent_trades else {
                "time": snap.match_time or time.strftime("%H:%M:%S"),
                "price": self.current_price,
                "lots": snap.tick_volume if snap.tick_volume > 0 else 1,
                "side": "BUY" if buy_press >= 50.0 else "SELL",
                "direction": "UNCHANGED"
            })

            result = {
                "status": "success",
                "code": self.code,
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                "is_live": True,
                "is_simulated": False,
                "source": "TWSE_MIS_LIVE",
                "current_price": self.current_price,
                "prev_close": self.prev_close,
                "change_twd": change_twd,
                "change_pct": change_pct,
                "total_volume_lots": snap.cum_volume,
                "cumulative_cvd_lots": self.cumulative_cvd_lots,
                "bids": bids,
                "asks": asks,
                "total_bid_lots": tot_bid,
                "total_ask_lots": tot_ask,
                "buy_pressure_pct": buy_press,
                "sell_pressure_pct": round(100.0 - buy_press, 1),
                "limit_up_price": limit_up_p,
                "limit_down_price": limit_down_p,
                "last_tick": last_tick_item,
                "recent_trades": list(reversed(self.recent_trades)),
                "data_quality": "LIVE",
            }
            self._mis_cache_snap = result
            self._mis_cache_at = time.monotonic()
            return result
        except Exception:
            self._mis_fail_at = time.monotonic()
            return None

    def get_snapshot(self, last_tick: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """產出當前最佳五檔 (5-Bid / 5-Ask) 與深度結構"""
        if not getattr(self, "is_custom_price", False):
            live_snap = self._fetch_live_mis_snapshot()
            if live_snap:
                return live_snap

        if self.current_price <= 0:
            if self.prev_close > 0:
                self.current_price = self.prev_close
            else:
                return {
                    "status": "error",
                    "code": self.code,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "is_live": False,
                    "is_simulated": False,
                    "source": "UNAVAILABLE",
                    "market_status": "NO_DATA",
                    "data_quality": "UNINITIALIZED",
                    "current_price": 0.0,
                    "prev_close": 0.0,
                    "change_twd": 0.0,
                    "change_pct": 0.0,
                    "total_volume_lots": 0,
                    "cumulative_cvd_lots": 0,
                    "buy_pressure_pct": 50.0,
                    "bids": [],
                    "asks": [],
                    "recent_trades": []
                }

        # 嚴格遵循 Zero-Mock / Fail-Closed: 盤後或未接真實盤口時，深度為空，不以線性公式捏造
        change_twd = round(self.current_price - self.prev_close, 2)
        change_pct = round((change_twd / self.prev_close) * 100, 2) if self.prev_close > 0 else 0.0

        return {
            "status": "success",
            "code": self.code,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "is_live": False,
            "is_simulated": False,
            "source": "EOD_SNAPSHOT",
            "market_status": "OFF_HOURS",
            "data_quality": "OFF_HOURS_NO_LOB",
            "current_price": self.current_price,
            "prev_close": self.prev_close,
            "change_twd": change_twd,
            "change_pct": change_pct,
            "total_volume_lots": self.total_volume_lots,
            "cumulative_cvd_lots": self.cumulative_cvd_lots,
            "bids": [],
            "asks": [],
            "total_bid_lots": 0,
            "total_ask_lots": 0,
            "buy_pressure_pct": 0.0,
            "sell_pressure_pct": 0.0,
            "limit_up_price": round(self.prev_close * 1.10, 2) if self.prev_close > 0 else 0.0,
            "limit_down_price": round(self.prev_close * 0.90, 2) if self.prev_close > 0 else 0.0,
            "last_tick": last_tick or (self.recent_trades[-1] if self.recent_trades else None),
            "recent_trades": list(reversed(self.recent_trades))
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
    return snapshot_provenance(snap) in (PROVENANCE_LIVE, PROVENANCE_SNAPSHOT)


def is_trusted_book_snapshot(snap: Optional[Dict[str, Any]]) -> bool:
    """五檔可否用於 OFI/微結構：只接受帶非空買賣五檔的 LIVE 盤口。"""
    if snapshot_provenance(snap) != PROVENANCE_LIVE:
        return False
    return bool(snap.get("bids")) and bool(snap.get("asks"))


# Global registry of OrderBookL2 instances
_orderbooks: Dict[str, TaiwanOrderBookL2] = {}


def get_order_book(code: str, initial_price: Optional[float] = None) -> TaiwanOrderBookL2:
    clean_code = code.replace('.TWO', '').replace('.TW', '').strip()
    if clean_code not in _orderbooks:
        _orderbooks[clean_code] = TaiwanOrderBookL2(clean_code, initial_price=initial_price)
    return _orderbooks[clean_code]
