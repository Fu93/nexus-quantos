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

import time
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional, Tuple

@dataclass
class OrderBookSnapshot:
    symbol: str
    match_price: float
    tick_volume: int           # 當筆撮合成交量 (張)
    cum_volume: int            # 當日累計成交量 (張)
    bids: List[Tuple[float, int]]  # [(price, lots), ...] 買一到買五 (降序)
    asks: List[Tuple[float, int]]  # [(price, lots), ...] 賣一到賣五 (升序)
    match_time: str
    timestamp: float = field(default_factory=time.time)
    prev_close: float = 0.0
    open_price: float = 0.0
    high_price: float = 0.0
    low_price: float = 0.0
    limit_up: float = 0.0
    limit_down: float = 0.0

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
        try:
            code = mis_item.get("c", "").strip()
            if not code:
                return None

            z_str = mis_item.get("z", "0")
            y_str = mis_item.get("y", "0")
            v_str = mis_item.get("v", "0")
            tv_str = mis_item.get("tv", "0")
            t_str = mis_item.get("t", "") or mis_item.get("%", "")

            # TWSE MIS 若為盤中委託簿變更而非最新撮合，z 會是 '-'，真實最新成交價與量置於 trade 字典
            trade_obj = mis_item.get("trade")
            if (not z_str or z_str == "-") and isinstance(trade_obj, dict):
                trade_z = trade_obj.get("z")
                if trade_z and trade_z != "-":
                    z_str = str(trade_z)
                if (not tv_str or tv_str == "-") and "v" in trade_obj:
                    tv_str = str(trade_obj.get("v", "0"))
                if (not t_str or t_str == "-") and "t" in trade_obj:
                    t_str = str(trade_obj.get("t", ""))

            # 若仍為 '-'，檢視試撮參考價 pz
            if not z_str or z_str == "-":
                pz_str = mis_item.get("pz")
                if pz_str and pz_str != "-":
                    z_str = str(pz_str)

            prev_close = float(y_str) if y_str and y_str != "-" else 0.0

            match_price = 0.0
            if z_str and z_str != "-":
                try:
                    match_price = float(z_str)
                except (ValueError, TypeError):
                    match_price = prev_close
            else:
                match_price = prev_close

            cum_volume = int(float(v_str)) if v_str and v_str != "-" else 0
            tick_vol = int(float(tv_str)) if tv_str and tv_str != "-" else 0

            # 法定漲跌停與今日開高低 (防禦 MIS 缺鍵、空值、橫線或 "0" 字串導致價格歸零)
            def _parse_pos_float(val, fallback):
                if val and val != "-":
                    try:
                        v = float(val)
                        return v if v > 0.0 else fallback
                    except (ValueError, TypeError):
                        pass
                return fallback

            from core.tick_mesh import floor_to_tick, ceil_to_tick
            raw_up = floor_to_tick(prev_close * 1.10) if prev_close > 0 else 0.0
            raw_down = ceil_to_tick(prev_close * 0.90) if prev_close > 0 else 0.0

            limit_up = _parse_pos_float(mis_item.get("u"), raw_up)
            limit_down = _parse_pos_float(mis_item.get("w"), raw_down)
            open_price = _parse_pos_float(mis_item.get("o"), 0.0)
            high_price = _parse_pos_float(mis_item.get("h"), match_price)
            low_price = _parse_pos_float(mis_item.get("l"), match_price)

            b_str = mis_item.get("b", "")
            g_str = mis_item.get("g", "")
            bids = []
            if b_str and g_str:
                b_prices = [float(x) for x in b_str.strip("_").split("_") if x and x != "-"]
                b_vols = [int(float(x)) for x in g_str.strip("_").split("_") if x and x != "-"]
                for p, v in zip(b_prices, b_vols):
                    if p > 0 and v > 0:
                        bids.append((p, v))

            a_str = mis_item.get("a", "")
            f_str = mis_item.get("f", "")
            asks = []
            if a_str and f_str:
                a_prices = [float(x) for x in a_str.strip("_").split("_") if x and x != "-"]
                a_vols = [int(float(x)) for x in f_str.strip("_").split("_") if x and x != "-"]
                for p, v in zip(a_prices, a_vols):
                    if p > 0 and v > 0:
                        asks.append((p, v))

            return OrderBookSnapshot(
                symbol=code,
                match_price=match_price,
                tick_volume=tick_vol,
                cum_volume=cum_volume,
                bids=bids,
                asks=asks,
                match_time=t_str,
                timestamp=time.time(),
                prev_close=prev_close,
                open_price=open_price,
                high_price=high_price,
                low_price=low_price,
                limit_up=limit_up,
                limit_down=limit_down
            )
        except Exception:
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

