# -*- coding: utf-8 -*-
"""
core/realtime_orderbook_engine.py
台股盤中微觀五檔委託簿與逐筆撮合即時分析引擎 (Real-time L2 Order Book & Tick Engine)
===================================================================================
深度解析台灣證交所/櫃買中心 MIS 即時報價之五檔買賣簿 (Level 2 Order Book) 與成交量，
實現高精度微觀特徵提取：
1. 五檔委託失衡指標 (Order Book Imbalance, OBI):
      OBI = (Total_Bid_Vol - Total_Ask_Vol) / (Total_Bid_Vol + Total_Ask_Vol) in [-1.0, 1.0]
2. 盤口巨量牆 (Phantom Walls): 識別某檔掛單量 >= 均量 3 倍之異常壓盤或托盤
3. 跨快照抽單偵測 (Spoofing & Cancel Order Detection): 
      若買一/買二巨單於價格逼近時憑空消失，且成交量增量 Delta V 遠小於掛單量，即判定假大單撤單！
4. 微觀 1-Tick 限價單實質排隊/穿價驗證 (Microscopic 1-Tick Depth Check)
"""

import math
import re
import time
from datetime import datetime, time as clock_time
from zoneinfo import ZoneInfo
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional, Tuple

@dataclass
class OrderBookSnapshot:
    symbol: str
    match_price: float
    tick_volume: Optional[int]  # 當筆撮合成交量 (張)
    cum_volume: int            # 當日累計成交量 (張)
    bids: List[Tuple[float, int]]  # [(price, lots), ...] 買一到買五 (降序)
    asks: List[Tuple[float, int]]  # [(price, lots), ...] 賣一到賣五 (升序)
    match_time: str
    timestamp: float = field(default_factory=time.time)
    prev_close: float = 0.0
    open_price: Optional[float] = None
    high_price: Optional[float] = None
    low_price: Optional[float] = None
    limit_up: Optional[float] = None
    limit_down: Optional[float] = None
    quote_time: str = ""
    data_date: str = ""
    update_ms: Optional[int] = None

@dataclass
class OrderBookAnalysis:
    symbol: str
    match_price: float
    obi: float                 # Order Book Imbalance (-1.0 ~ +1.0)
    dw_obi: float = 0.0        # 距離衰減加權失衡率 (Distance-Weighted OBI: 1/k 加權)
    bid_depth_total: int = 0   # 五檔買單總張數
    ask_depth_total: int = 0   # 五檔賣單總張數
    spread: float = 0.0        # 賣一 - 買一 價差 (元)
    spread_ticks: int = 1      # 價差跳動檔數
    is_wide_spread: bool = False # 是否處於流動性斷層 (>2 ticks)
    phantom_walls: List[Dict[str, Any]] = field(default_factory=list) # 巨量盤口牆明細
    spoofing_cancels: List[Dict[str, Any]] = field(default_factory=list) # 假大單抽單告警
    fill_assessment: Dict[str, Any] = field(default_factory=dict) # 1-Tick 撮合評估
    verdict: str = ""          # 盤口一句話微觀總結

class RealtimeOrderBookEngine:
    """盤中五檔委託簿微觀結構與假單穿透引擎"""

    def __init__(self, wall_threshold_ratio: float = 3.0, min_wall_lots: int = 50):
        self.wall_threshold_ratio = wall_threshold_ratio
        self.min_wall_lots = min_wall_lots
        self.prev_snapshots: Dict[str, OrderBookSnapshot] = {}

    def parse_mis_data(self, mis_item: Dict[str, Any]) -> Optional[OrderBookSnapshot]:
        """Decode the reported trade and positional price/lot pairs from TWSE MIS."""
        from core.tick_mesh import is_valid_tick_price, tw_tick_flags

        try:
            code = mis_item["c"].strip().upper()
            if not re.fullmatch(r"[A-Z0-9]{4,6}", code):
                return None
            flags = tw_tick_flags(code)

            def optional(raw):
                return raw in (None, "", "-")

            def number(raw, *, lots=False):
                if isinstance(raw, bool) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", str(raw)):
                    raise ValueError("Missing or invalid observation")
                v = float(raw)
                if not (math.isfinite(v) and 0 < v < 1e12):
                    raise ValueError("Invalid quote")
                if lots:
                    if not v.is_integer():
                        raise ValueError("Fractional board lots")
                    return int(v)
                if not is_valid_tick_price(v, **flags):
                    raise ValueError("Off-grid price")
                return v

            def series(raw):
                if optional(raw):
                    return []
                return raw.removesuffix("_").split("_")

            def side(prices, sizes, sign):
                out = []
                px, qty = series(prices), series(sizes)
                if len(px) > 5:
                    raise ValueError("Unexpected MIS depth")
                for i, (p, q) in enumerate(zip(px, qty, strict=True)):
                    if optional(p) and optional(q):
                        continue
                    price, lots = number(p), number(q, lots=True)
                    if len(out) != i or (out and (price - out[-1][0]) * sign <= 0):
                        raise ValueError("Depth has gaps or invalid ordering")
                    out.append((price, lots))
                return out

            bids = side(mis_item.get("b"), mis_item.get("g"), -1)
            asks = side(mis_item.get("a"), mis_item.get("f"), 1)
            if bids and asks and bids[0][0] >= asks[0][0]:
                return None
            # z='-' on a book-only update. Only a separately reported trade
            # may provide the last price. pz and y are not executions.
            quote_time = mis_item["t"]
            if optional(mis_item.get("z")):
                trade = mis_item["trade"]
                price, qty, match_time = number(trade["z"]), trade.get("v"), trade["t"]
            else:
                price, qty, match_time = number(mis_item["z"]), mis_item.get("tv"), quote_time
            size = None if optional(qty) or qty in ("0", "0.0", 0) else number(qty, lots=True)
            volume = number(mis_item["v"], lots=True)
            if (size is not None and size > volume) or isinstance(qty, bool):
                return None
            ref = number(mis_item["y"])
            day = str(mis_item["d"])
            if (not re.fullmatch(r"\d{8}", day)
                    or any(not re.fullmatch(r"\d\d:\d\d:\d\d", s) for s in (quote_time, match_time))):
                return None
            stamp = datetime.strptime(day + quote_time, "%Y%m%d%H:%M:%S").replace(tzinfo=ZoneInfo("Asia/Taipei"))
            if not clock_time(9) <= clock_time.fromisoformat(match_time) <= stamp.time() <= clock_time(13, 30):
                return None
            # A 13:30 close can have a 14:30 tlong. Never re-date an old
            # trade or turn an after-hours refresh into a fresh market quote.
            ms = None
            if not optional(mis_item.get("tlong")):
                raw_ms = mis_item["tlong"]
                if not re.fullmatch(r"[0-9]{13}", str(raw_ms)):
                    return None
                ms = int(raw_ms)
                update = datetime.fromtimestamp(ms / 1000, stamp.tzinfo)
                if update.date() != stamp.date() or update < stamp:
                    return None
                if ms // 1000 == int(stamp.timestamp()):
                    stamp = update
            op, hi, lo, up, down = [
                None if optional(mis_item.get(k)) else number(mis_item[k]) for k in ("o", "h", "l", "u", "w")
            ]
            if ((hi is not None and max(price, op or price) > hi)
                    or (lo is not None and min(price, op or price) < lo)
                    or (up is not None and max(price, hi or price) > up)
                    or (down is not None and min(price, lo or price) < down)):
                return None
            return OrderBookSnapshot(
                symbol=code, match_price=price, tick_volume=size, cum_volume=volume,
                bids=bids, asks=asks, match_time=match_time, timestamp=stamp.timestamp(),
                prev_close=ref, update_ms=ms, open_price=op, high_price=hi, low_price=lo,
                limit_up=up, limit_down=down, quote_time=quote_time, data_date=stamp.date().isoformat(),
            )
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
            return None

    def analyze_orderbook(self, snapshot: OrderBookSnapshot,
                           entry_limit_price: Optional[float] = None) -> OrderBookAnalysis:
        sym = snapshot.symbol
        price = snapshot.match_price
        bids = snapshot.bids
        asks = snapshot.asks

        total_bid_vol = sum(v for _, v in bids)
        total_ask_vol = sum(v for _, v in asks)

        denom = total_bid_vol + total_ask_vol
        obi = (total_bid_vol - total_ask_vol) / denom if denom > 0 else 0.0
        obi = round(obi, 3)

        # 距離衰減加權失衡率 (Distance-Weighted OBI: 1/k 加權)
        dw_bid_vol = sum(v / idx for idx, (_, v) in enumerate(bids, 1))
        dw_ask_vol = sum(v / idx for idx, (_, v) in enumerate(asks, 1))
        dw_denom = dw_bid_vol + dw_ask_vol
        dw_obi = (dw_bid_vol - dw_ask_vol) / dw_denom if dw_denom > 0 else 0.0
        dw_obi = round(dw_obi, 3)

        best_bid = bids[0][0] if bids else price
        best_ask = asks[0][0] if asks else price
        spread = round(best_ask - best_bid, 4) if (best_ask >= best_bid and bids and asks) else 0.0

        from core.tick_mesh import get_tick_size
        t_size = get_tick_size(price)
        spread_ticks = int(round(spread / t_size)) if t_size > 0 else 1
        is_wide_spread = spread_ticks > 2

        phantom_walls = []
        mean_bid_vol = total_bid_vol / len(bids) if bids else 1
        mean_ask_vol = total_ask_vol / len(asks) if asks else 1

        for idx, (p, v) in enumerate(bids, 1):
            if v >= self.min_wall_lots and v >= mean_bid_vol * self.wall_threshold_ratio:
                phantom_walls.append({
                    "side": "BID",
                    "level": f"Buy{idx}",
                    "price": p,
                    "lots": v,
                    "ratio_to_mean": round(v / mean_bid_vol, 1),
                    "desc": f"買{idx} 浮現龐大護盤牆 ({v}張，達五檔均量{v/mean_bid_vol:.1f}x)"
                })

        for idx, (p, v) in enumerate(asks, 1):
            if v >= self.min_wall_lots and v >= mean_ask_vol * self.wall_threshold_ratio:
                phantom_walls.append({
                    "side": "ASK",
                    "level": f"Sell{idx}",
                    "price": p,
                    "lots": v,
                    "ratio_to_mean": round(v / mean_ask_vol, 1),
                    "desc": f"賣{idx} 浮現異常壓盤牆 ({v}張，達五檔均量{v/mean_ask_vol:.1f}x)"
                })

        spoofing_cancels = []
        prev = self.prev_snapshots.get(sym)
        if prev:
            vol_delta = max(0, snapshot.cum_volume - prev.cum_volume)
            for p_bid_p, p_bid_v in prev.bids:
                if p_bid_v >= self.min_wall_lots and p_bid_v >= (sum(v for _, v in prev.bids) / len(prev.bids)) * self.wall_threshold_ratio:
                    curr_vol_at_p = next((v for p, v in bids if abs(p - p_bid_p) < 1e-4), 0)
                    lots_lost = p_bid_v - curr_vol_at_p
                    if lots_lost >= p_bid_v * 0.5 and vol_delta < lots_lost * 0.4:
                        spoofing_cancels.append({
                            "type": "BID_SPOOFING_CANCEL",
                            "price": p_bid_p,
                            "canceled_lots": lots_lost,
                            "period_trades": vol_delta,
                            "desc": f"[警報]【假大單護盤抽單 (Bid Spoofing Cancel)】買方在 {p_bid_p:.2f} 抽單 {lots_lost}張！(期間實際成交僅 {vol_delta}張，大單憑空撤銷！)"
                        })

            for p_ask_p, p_ask_v in prev.asks:
                if p_ask_v >= self.min_wall_lots and p_ask_v >= (sum(v for _, v in prev.asks) / len(prev.asks)) * self.wall_threshold_ratio:
                    curr_vol_at_p = next((v for p, v in asks if abs(p - p_ask_p) < 1e-4), 0)
                    lots_lost = p_ask_v - curr_vol_at_p
                    if lots_lost >= p_ask_v * 0.5 and vol_delta < lots_lost * 0.4:
                        spoofing_cancels.append({
                            "type": "ASK_SPOOFING_CANCEL",
                            "price": p_ask_p,
                            "canceled_lots": lots_lost,
                            "period_trades": vol_delta,
                            "desc": f"[守護]【假壓盤抽單 (Ask Spoofing Cancel)】賣方在 {p_ask_p:.2f} 撤銷壓盤 {lots_lost}張！(壓制結束，可能迎來拉抬)"
                        })

        self.prev_snapshots[sym] = snapshot

        fill_assessment = {"is_executable": False, "status": "NO_ENTRY_LIMIT"}
        if entry_limit_price and entry_limit_price > 0:
            if best_ask > 0 and best_ask <= entry_limit_price:
                fill_assessment = {
                    "is_executable": True,
                    "status": "IMMEDIATE_FILL",
                    "desc": f"現行賣一價 ({best_ask:.2f}) <= 建議限價 ({entry_limit_price:.2f})，限價買單具備實質穿價成交條件！"
                }
            elif best_bid > 0 and abs(best_bid - entry_limit_price) < 1e-4:
                fill_assessment = {
                    "is_executable": False,
                    "status": "QUEUE_AT_BID1",
                    "desc": f"建議限價 ({entry_limit_price:.2f}) 貼平買一價，買單排在隊尾，未達 1-Tick 實質穿價深度，有踏空風險。"
                }
            elif entry_limit_price < best_bid:
                fill_assessment = {
                    "is_executable": False,
                    "status": "PENDING_PULLBACK",
                    "desc": f"建議限價 ({entry_limit_price:.2f}) 低於買一價 ({best_bid:.2f})，需耐心等待回踩。"
                }
            else:
                fill_assessment = {
                    "is_executable": True,
                    "status": "CROSS_SPREAD_FILL",
                    "desc": f"建議限價高於賣一價，可實質吃單成交。"
                }

        verdict_parts = []
        if obi > 0.40:
            verdict_parts.append(f"[買盤強勁] 買盤深度強烈佔優 (OBI: +{obi:.2f})")
        elif obi < -0.40:
            verdict_parts.append(f"[賣壓沉重] 賣壓沉重壓制 (OBI: {obi:.2f})")
        else:
            verdict_parts.append(f"[盤口均衡] 買賣五檔相對均衡 (OBI: {obi:+.2f})")

        if abs(dw_obi - obi) >= 0.25:
            if dw_obi > obi:
                verdict_parts.append(f"[近端偏多] 近檔買盤集聚 (DW-OBI: {dw_obi:+.2f} > 原OBI: {obi:+.2f})")
            else:
                verdict_parts.append(f"[近端虛單防範] 遠端灌水虛胖，近檔承接力弱 (DW-OBI: {dw_obi:+.2f} < 原OBI: {obi:+.2f})")

        if is_wide_spread:
            verdict_parts.append(f"[價差擴張] 買賣價差擴張至 {spread_ticks} 檔 (流動性斷層)")
        if phantom_walls:
            verdict_parts.append(f"發現 {len(phantom_walls)} 處巨量盤口牆")
        if spoofing_cancels:
            verdict_parts.append(f"[抽單告警] 觸發 {len(spoofing_cancels)} 起盤中抽單告警！")

        verdict = " ｜ ".join(verdict_parts)

        return OrderBookAnalysis(
            symbol=sym,
            match_price=price,
            obi=obi,
            dw_obi=dw_obi,
            bid_depth_total=total_bid_vol,
            ask_depth_total=total_ask_vol,
            spread=spread,
            spread_ticks=spread_ticks,
            is_wide_spread=is_wide_spread,
            phantom_walls=phantom_walls,
            spoofing_cancels=spoofing_cancels,
            fill_assessment=fill_assessment,
            verdict=verdict
        )

