#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
intraday_watchdog.py
台股盤中微觀守護巡檢器 (Intraday Real-time Watchdog Daemon)
專為盤中 09:00 ~ 13:30 即時檢驗「量縮回踩承接 vs 爆量摜破逆向選擇熔斷」

核心功能:
1. 雙軌實時報價 (TWSE 官方 MIS 即時連線 + Yahoo Finance 自動備援)
2. 日內動態量能投影 (Projected Volume Pace = 日內預估量 / 5日均量)
3. 微觀狀態機五態判別:
   - [就位] 良性回踩就位 (量縮承接，無大戶倒貨，按計畫掛單)
   - [熔斷] 逆向選擇熔斷 (支撐區遭爆量長黑摜破，即刻撤單避險)
   - [停損] 結構硬停損破位 (宣告假說失效，無條件停損)
   - [達陣] 波段目標達陣 (啟動停利分批出場)
   - [等待] 區間外等待 (現價追高盈虧比狹窄，禁止追買)
4. 終端即時儀表板與離線全情境模擬 (--mock)
"""

import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import sys
import os
import re
import time
import json
import argparse
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional, Tuple

if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from core.unified_engine import UnifiedAssetEngine
from core.signals import MarketType
from core.realtime_orderbook_engine import RealtimeOrderBookEngine, OrderBookSnapshot

# ANSI 終端彩色常數
COLOR_RESET = "\033[0m"
COLOR_BOLD = "\033[1m"
COLOR_RED = "\033[91m"
COLOR_GREEN = "\033[92m"
COLOR_YELLOW = "\033[93m"
COLOR_BLUE = "\033[94m"
COLOR_MAGENTA = "\033[95m"
COLOR_CYAN = "\033[96m"
COLOR_GRAY = "\033[90m"

def get_default_watchlist() -> List[str]:
    """優先讀取最新決策卡 reports/latest_cards.json，不存在時使用核心觀察池"""
    cards_path = os.path.join(BASE_DIR, "reports", "latest_cards.json")
    if os.path.exists(cards_path):
        try:
            mtime = os.path.getmtime(cards_path)
            age_hours = (time.time() - mtime) / 3600.0
            # 若決策卡產出超過 24 小時（週一則放寬至 72 小時），提醒使用者盤前更新
            is_monday = (datetime.now().weekday() == 0)
            threshold_hours = 72.0 if is_monday else 24.0
            if age_hours > threshold_hours:
                print(f"{COLOR_YELLOW}[提示] 決策卡檔案 latest_cards.json 產出於 {age_hours:.1f} 小時前，建議盤前先執行 python main.py scan 或 analyze 更新！{COLOR_RESET}")
            with open(cards_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            codes = [str(x.get("code")).strip() for x in data if x.get("code")]
            if codes:
                return codes[:8]
        except Exception:
            pass
    return ["3037", "8112", "3090", "6415", "2356"]

DEFAULT_WATCHLIST = get_default_watchlist()


class RealtimeQuoteEngine:
    """雙軌實時報價與五檔委託簿獲取引擎 (TWSE MIS 官方直連 + Yahoo Finance 備援)"""

    @staticmethod
    def get_quotes(codes: List[str]) -> Dict[str, Dict[str, Any]]:
        results = {}
        ob_engine = RealtimeOrderBookEngine()
        # 1. 嘗試 TWSE 官方 MIS 查詢
        try:
            ex_ch_list = []
            for c in codes:
                clean = c.upper().replace(".TWO", "").replace(".TW", "").strip()
                ex_ch_list.append(f"tse_{clean}.tw")
                ex_ch_list.append(f"otc_{clean}.two")

            url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={'|'.join(ex_ch_list)}&json=1&delay=0"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=5) as r:
                data = json.load(r)
            
            for item in data.get("msgArray", []):
                code = item.get("c", "").strip()
                if not code:
                    continue
                z_str = item.get("z", "-")
                y_str = item.get("y", "0")
                h_str = item.get("h", "-")
                l_str = item.get("l", "-")
                v_str = item.get("v", "0")
                
                prev_close = float(y_str) if y_str and y_str != "-" else 0.0
                price = float(z_str) if z_str and z_str != "-" else prev_close
                high = float(h_str) if h_str and h_str != "-" else price
                low = float(l_str) if l_str and l_str != "-" else price
                cum_vol = float(v_str) if v_str and v_str != "-" else 0.0
                
                name = item.get("n", code)
                t_str = item.get("t", "")
                
                ob_snap = ob_engine.parse_mis_data(item)

                if price > 0:
                    results[code] = {
                        "code": code,
                        "name": name,
                        "price": price,
                        "prev_close": prev_close,
                        "change": price - prev_close,
                        "change_pct": ((price - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0,
                        "high": high,
                        "low": low,
                        "volume": cum_vol,
                        "match_time": t_str,
                        "orderbook_snapshot": ob_snap,
                        "source": "TWSE_MIS"
                    }
        except Exception:
            pass

        # 2. 對於缺少或失敗的代碼，走 Yahoo Finance 備援
        for c in codes:
            clean = c.upper().replace(".TWO", "").replace(".TW", "").strip()
            if clean in results and results[clean]["price"] > 0:
                continue
            for sfx in [".TW", ".TWO"]:
                try:
                    sym = clean + sfx
                    y_url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=1d"
                    req = urllib.request.Request(y_url, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=5) as r:
                        yd = json.load(r)["chart"]["result"][0]["meta"]
                    
                    p = yd.get("regularMarketPrice") or 0.0
                    prev_c = yd.get("chartPreviousClose") or yd.get("previousClose") or p
                    vol_shares = yd.get("regularMarketVolume") or 0.0
                    h = yd.get("regularMarketDayHigh") or p
                    l = yd.get("regularMarketDayLow") or p
                    
                    if p > 0:
                        results[clean] = {
                            "code": clean,
                            "name": yd.get("shortName", clean),
                            "price": float(p),
                            "prev_close": float(prev_c),
                            "change": float(p - prev_c),
                            "change_pct": ((p - prev_c) / prev_c * 100.0) if prev_c > 0 else 0.0,
                            "high": float(h),
                            "low": float(l),
                            "volume": float(vol_shares / 1000.0),
                            "match_time": datetime.now().strftime("%H:%M:%S"),
                            "source": "YAHOO_API"
                        }
                        break
                except Exception:
                    continue

        return results


class IntradayVolumeProjector:
    """日內動態量能投影模型"""

    @staticmethod
    def calc_volume_pace(cum_volume_lots: float, avg_5d_vol_lots: float, mock_time: Optional[datetime] = None) -> Tuple[float, float]:
        # 2026-09-29 修復(debug-deep8): 盤時刻必須用台北時間(UTC+8) — 舊碼用本機時鐘,
        #   本機為 Europe/London, 台北盤中(09:00-13:30)對應本機 01:00-05:30,
        #   cur_min < open_min 恆成立 → time_ratio=1.0 → 爆量投影被壓成零放大,
        #   核心的「爆量摜破熔斷」警報在真實盤中永不觸發。
        now = mock_time or datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
        cur_min = now.hour * 60 + now.minute
        open_min = 9 * 60       # 09:00
        close_min = 13 * 60 + 30 # 13:30
        total_market_mins = 270.0

        if cur_min < open_min or cur_min >= close_min:
            time_ratio = 1.0
        else:
            time_ratio = max(0.08, (cur_min - open_min) / total_market_mins)

        projected_vol = cum_volume_lots / time_ratio if time_ratio > 0 else cum_volume_lots
        pace_ratio = (projected_vol / avg_5d_vol_lots) if avg_5d_vol_lots > 0 else 1.0

        return round(projected_vol, 1), round(pace_ratio, 2)


class IntradayWatchdog:
    """盤中微觀守護巡檢主引擎"""

    def __init__(self, codes: Optional[List[str]] = None, mock: bool = False):
        self.codes = codes if codes is not None else DEFAULT_WATCHLIST
        self.mock = mock
        self.plans: Dict[str, Dict[str, Any]] = {}
        self.ob_engine = RealtimeOrderBookEngine()
        self._load_trade_plans()

    def _load_trade_plans(self):
        import tw_technical as ta
        for code in self.codes:
            clean = code.strip()
            try:
                engine = UnifiedAssetEngine(code=clean, market=MarketType.TW_STOCK)
                card = engine.analyze()
                if not card:
                    continue
                
                v_lots = []
                for sfx in [".TW", ".TWO"]:
                    try:
                        dates, o, h, l, c, v = ta.fetch_ohlcv(clean + sfx)
                        if v and len(v) >= 5:
                            v_clean = [x or 0 for x in v]
                            # 2026-09-29 修復(debug-deep9): Yahoo 歷史日量=股, 一律 /1000 轉張
                            #   — 舊碼 >50000 才除的啟發式對日量 5001~49999 股的薄量股虛大
                            #   千倍 → pace_ratio≈0 恆判「量縮良性」。
                            v_lots = [x / 1000.0 for x in v_clean]
                            break
                    except Exception:
                        continue
                # 2026-09-29 修復(debug-deep9): 歷史抓不到時不再捏造 1000 張基準 —
                #   avg=0 → calc_volume_pace 回 pace_ratio=1.0(中性), 誠實於無基準。
                avg_5d_lots = sum(v_lots[-5:]) / 5.0 if len(v_lots) >= 5 else 0.0
                
                plan_status = card.raw_data.get("plan_status", "") if card.raw_data else ""
                pos_sizing = card.raw_data.get("position_sizing", "") if card.raw_data else ""
                
                self.plans[clean] = {
                    "code": clean,
                    "symbol": card.symbol,
                    "entry_low": card.entry_range[0] if card.entry_range else 0.0,
                    "entry_high": card.entry_range[1] if card.entry_range else 0.0,
                    "entry_mid": (card.entry_range[0] + card.entry_range[1]) / 2.0 if card.entry_range else 0.0,
                    "stop_loss": card.stop_loss or 0.0,
                    "take_profit": card.take_profit or 0.0,
                    "rr_limit": card.rr_limit or 1.5,
                    "rr_market": card.rr_market or 1.0,
                    "plan_status": plan_status,
                    "position_sizing": pos_sizing,
                    "avg_5d_vol_lots": avg_5d_lots,
                    "confidence": card.confidence
                }
            except Exception as e:
                continue

    def inspect_stock(self, quote: Dict[str, Any], mock_scenario: Optional[str] = None) -> Dict[str, Any]:
        code = quote["code"]
        plan = self.plans.get(code)
        if not plan:
            return {"code": code, "state": "NO_PLAN", "desc": "無已登錄交易計畫"}

        # 2026-09-29 修復(debug-deep8): 缺報價(NO_DATA)不進狀態機 — 寧可誠實標「等待資料」,
        #   不可拿 0 價/0 量產生假的就位/熔斷判決。
        if quote.get("source") == "NO_DATA":
            return {"code": code, "state": "NO_DATA", "state_label": "[等待] 報價不可用",
                    "desc": "即時報價取得失敗(TWSE/Yahoo), 本輪不判狀態",
                    "action_guide": "檢查網路/報價源; 資料恢復前所有狀態判決暫停",
                    "is_alert": False, "color": "",
                    "price": 0.0, "name": plan["symbol"], "change_pct": 0.0,
                    "entry_range": (plan["entry_low"], plan["entry_high"]),
                    "stop_loss": plan["stop_loss"], "take_profit": plan["take_profit"],
                    "pace_ratio": 0.0, "source": "NO_DATA", "match_time": quote.get("match_time", "")}

        price = quote["price"]
        cum_vol = quote["volume"]
        avg_5d = plan["avg_5d_vol_lots"]
        
        mock_t = None
        if self.mock and mock_scenario:
            mock_t = datetime(2026, 9, 10, 10, 30, 0) # 模擬盤中 10:30
            if mock_scenario == "adverse_selection":
                price = plan["entry_low"] * 0.995
                quote["high"] = plan["entry_high"]
                cum_vol = avg_5d * 0.75 # 盤中 10:30 爆量
            elif mock_scenario == "clean_pullback":
                price = plan["entry_mid"]
                quote["high"] = plan["entry_mid"]
                cum_vol = avg_5d * 0.18 # 盤中 10:30 量縮
            elif mock_scenario == "stop_loss":
                price = plan["stop_loss"] * 0.99
                quote["high"] = plan["entry_high"]
                cum_vol = avg_5d * 0.4
            elif mock_scenario == "take_profit":
                price = plan["take_profit"] * 1.005
                quote["high"] = price
                cum_vol = avg_5d * 0.4
            elif mock_scenario == "premature_surge":
                price = plan["entry_mid"]
                quote["high"] = plan["take_profit"] * 1.02
                cum_vol = avg_5d * 0.5
            elif mock_scenario == "spoofing_cancel":
                price = plan["entry_mid"]
                quote["high"] = plan["entry_mid"]
                cum_vol = avg_5d * 0.25

        proj_vol, pace_ratio = IntradayVolumeProjector.calc_volume_pace(cum_vol, avg_5d, mock_time=mock_t)

        e_low = plan["entry_low"]
        e_high = plan["entry_high"]
        e_mid = plan["entry_mid"]
        sl = plan["stop_loss"]
        tp = plan["take_profit"]

        day_high = quote.get("high", price)

        # ── 五檔委託簿微觀結構與假單穿透 ──
        ob_snap = quote.get("orderbook_snapshot")
        if self.mock and mock_scenario:
            # 僅在顯式單元測試/模擬情境中合成高精度五檔
            b_base = 50 if mock_scenario == "adverse_selection" else 150
            a_base = 300 if mock_scenario == "adverse_selection" else 80
            if mock_scenario == "spoofing_cancel":
                b_base = 35
                a_base = 180
                # 植入前一刻 800 張巨額護盤大單
                self.ob_engine.prev_snapshots[code] = OrderBookSnapshot(
                    symbol=code,
                    match_price=price,
                    tick_volume=10,
                    cum_volume=int(cum_vol) - 15,
                    bids=[(round(price, 2), 850)] + [(round(price - 0.05 * i, 2), 40) for i in range(1, 5)],
                    asks=[(round(price + 0.05 * (i + 1), 2), 70) for i in range(5)],
                    match_time="10:29:55"
                )

            ob_snap = OrderBookSnapshot(
                symbol=code,
                match_price=price,
                tick_volume=max(5, int(cum_vol * 0.005)),
                cum_volume=int(cum_vol),
                bids=[(round(price - 0.05 * i, 2), max(10, b_base - 10 * i)) for i in range(5)],
                asks=[(round(price + 0.05 * (i + 1), 2), max(10, a_base + 15 * i)) for i in range(5)],
                match_time=datetime.now().strftime("%H:%M:%S")
            )
        elif not ob_snap:
            # 實盤真實環境：無 L2 深度數據時誠實為 None，嚴禁憑空發明五檔掛單
            ob_snap = None

        ob_res = None
        if ob_snap:
            ob_res = self.ob_engine.analyze_orderbook(ob_snap, entry_limit_price=e_high if e_high > 0 else e_mid)

        # 嚴謹且完備的微觀狀態分類 (Hierarchical State Classification)
        # 1. 盤中假大單抽單熔斷 (Spoofing Cancellation Priority)
        if ob_res and ob_res.spoofing_cancels:
            state = "SPOOFING_CANCEL_ALERT"
            state_label = "[熔斷] 假單撤單出逃"
            color = COLOR_RED
            action_guide = f"委託簿突發特定主力抽單：{ob_res.spoofing_cancels[0]['desc']} 誘多護盤假象破滅，掛單即刻撤銷熔斷！"
            is_alert = True
        elif tp > 0 and day_high >= tp and price < tp:
            state = "EXPIRED_TARGET_HIT"
            state_label = "[失效] 未踩先噴作廢"
            color = COLOR_RED
            action_guide = f"盤中曾高見 {day_high:.2f} 越過目標價 {tp:.2f}！多頭動能已提前釋放，後續拉回視為主力派發，嚴禁接刀！"
            is_alert = True
        elif sl > 0 and price < sl:
            state = "STOP_LOSS_BREACHED"
            state_label = "[停損] 結構停損破位"
            color = COLOR_RED
            action_guide = f"現價已跌破硬止損線 {sl:.2f}！交易假說被市場證偽，持倉者無條件執行停損離場，嚴禁凹單！"
            is_alert = True
        elif tp > 0 and price >= tp:
            state = "TAKE_PROFIT_REACHED"
            state_label = "[達陣] 波段目標達陣"
            color = COLOR_CYAN
            action_guide = f"現價觸及首選目標價 {tp:.2f}！建議分批鎖定獲利，或啟動移動追蹤停利保護戰果。"
            is_alert = True
        elif e_low > 0 and price > e_high:
            state = "WAIT_PULLBACK"
            state_label = "[等待] 區間上方等待"
            color = COLOR_GRAY
            action_guide = f"現價高於進場區間上緣 (距中軸 {((price-e_mid)/e_mid*100):+.1f}%)，市價追高 RR 狹窄，嚴守紀律等待回踩。"
            is_alert = False
        elif e_low > 0 and e_low <= price <= e_high:
            if pace_ratio >= 1.4:
                state = "ADVERSE_SELECTION_ALERT"
                state_label = "[熔斷] 逆向選擇熔斷"
                color = COLOR_RED
                action_guide = f"支撐區遭異常爆量下殺 (預估量擴張至 {pace_ratio:.2f}x 5MAV)！觸發逆向選擇熔斷，即刻撤單，嚴禁接刀！"
                is_alert = True
            elif ob_res and ob_res.obi < -0.40 and pace_ratio >= 0.9:
                state = "OBI_HEAVY_SELL_ALERT"
                state_label = "[警報] 五檔賣壓壓境"
                color = COLOR_YELLOW
                action_guide = f"五檔買賣嚴重失衡 (OBI: {ob_res.obi:+.2f})，賣盤深度遠大於買盤！暫緩進場，防範回踩轉摜破！"
                is_alert = True
            elif pace_ratio <= 0.85:
                state = "IN_ZONE_CLEAN"
                state_label = "[就位] 良性量縮回踩"
                color = COLOR_GREEN
                action_guide = f"已就位支撐區間 [{e_low:.2f}~{e_high:.2f}]，量能良性萎縮 ({pace_ratio:.2f}x)，浮額清洗，可按計畫限價掛單！"
                is_alert = False
            else:
                state = "IN_ZONE_NEUTRAL"
                state_label = "[換手] 支撐區間換手"
                color = COLOR_YELLOW
                action_guide = f"已在支撐區間內，量能常態換手 ({pace_ratio:.2f}x)，等待 1分K 實體紅棒企穩後再行介入。"
                is_alert = False
        elif e_low > 0 and sl <= price < e_low:
            if pace_ratio >= 1.2:
                state = "ADVERSE_BREAK_ALERT"
                state_label = "[熔斷] 爆量摜破支撐"
                color = COLOR_RED
                action_guide = f"跌破進場下緣 {e_low:.2f} 伴隨異常放量 ({pace_ratio:.2f}x)！觸發破位熔斷，嚴禁接刀，等待止損或籌碼沉澱！"
                is_alert = True
            else:
                state = "BREAK_WATCH"
                state_label = "[觀察] 跌破區間觀察"
                color = COLOR_YELLOW
                action_guide = f"現價跌破進場下緣 {e_low:.2f}，距止損線 {sl:.2f} 僅 {((price-sl)/price*100):.1f}%，嚴密防範破位！"
                is_alert = True
        else:
            state = "NORMAL_HOVER"
            state_label = "[常態] 區間常態運行"
            color = COLOR_YELLOW
            action_guide = f"現價處常態運行區間，觀察多週期均線支撐力道。"
            is_alert = False

        return {
            "code": code,
            "name": quote.get("name", plan.get("symbol", code)),
            "price": price,
            "change_pct": quote.get("change_pct", 0.0),
            "cum_vol": cum_vol,
            "projected_vol": proj_vol,
            "pace_ratio": pace_ratio,
            "entry_range": (e_low, e_high),
            "stop_loss": sl,
            "take_profit": tp,
            "state": state,
            "state_label": state_label,
            "color": color,
            "action_guide": action_guide,
            "is_alert": is_alert,
            "plan_status": plan["plan_status"],
            "position_sizing": plan["position_sizing"],
            "obi": ob_res.obi if ob_res else 0.0,
            "dw_obi": ob_res.dw_obi if ob_res else 0.0,
            "ob_verdict": ob_res.verdict if ob_res else "常態五檔",
            "spread_ticks": ob_res.spread_ticks if ob_res else 1,
            "source": quote.get("source", "UNKNOWN"),
            "match_time": quote.get("match_time", "")
        }

    def run_cycle(self, mock_scenario: Optional[str] = None) -> List[Dict[str, Any]]:
        quotes = RealtimeQuoteEngine.get_quotes(list(self.plans.keys()))
        cycle_results = []
        for code in self.plans:
            if code in quotes:
                q = quotes[code]
            else:
                # 2026-09-29 修復(debug-deep8): 缺報價不再偽造現價/量餵狀態機 — 舊碼用
                #   「進場中價+5日均量」跑完整五態判別, 斷網時每輪輸出基於捏造數據的
                #   [熔斷]/[就位] 假警報(監控失效偽裝成市場警報)。改明確標記等待資料。
                q = {
                    "code": code, "name": self.plans[code]["symbol"], "price": 0.0,
                    "change_pct": 0.0, "volume": 0.0,
                    "source": "NO_DATA", "match_time": datetime.now().strftime("%H:%M:%S")
                }
            item = self.inspect_stock(q, mock_scenario=mock_scenario)
            cycle_results.append(item)
        return cycle_results

    def print_dashboard(self, results: List[Dict[str, Any]]):
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print("\n" + "=" * 106)
        print(f"  [台股盤中微觀五檔與守護巡檢看板 (Intraday Watchdog L2 + DW-OBI)]  {now_str}")
        print("=" * 106)
        print(f"{'標的':<14} {'現價':>8} {'漲跌%':>7} {'進場區間':>18} {'止損/目標':>17} {'量能比':>7} {'五檔OBI(DW)':>14} {'微觀狀態':<12}")
        print("-" * 106)

        alerts_to_show = []

        for r in results:
            er_str = f"{r['entry_range'][0]:.1f}~{r['entry_range'][1]:.1f}" if r['entry_range'][0] > 0 else "N/A"
            sl_tp_str = f"{r['stop_loss']:.1f} / {r['take_profit']:.1f}" if r['stop_loss'] > 0 else "N/A"
            pace_str = f"{r['pace_ratio']:.2f}x"
            chg_str = f"{r['change_pct']:+.2f}%"
            sym_disp = f"{r['code']} {r['name'][:4]}"
            
            obi_val = r.get('obi', 0.0)
            dw_val = r.get('dw_obi', 0.0)
            obi_str = f"{obi_val:>+5.2f}({dw_val:>+5.2f})"
            if abs(dw_val - obi_val) >= 0.25:
                r["is_alert"] = True

            st_color = r.get("color", "")
            disp_line = (
                f"{sym_disp:<14} {r['price']:>8.1f} {chg_str:>7} {er_str:>18} "
                f"{sl_tp_str:>17} {pace_str:>7} {obi_str:>14} {st_color}{r['state_label']}{COLOR_RESET}"
            )
            print(disp_line)

            if r.get("is_alert") or "[就位]" in r["state_label"] or "[熔斷]" in r["state_label"] or "[警報]" in r["state_label"]:
                alerts_to_show.append(r)

        print("-" * 106)
        if alerts_to_show:
            print(f"【當前即時戰術指引與風控警報】:")
            for a in alerts_to_show:
                print(f"  • [{a['code']} {a['name']}] -> {a['action_guide']}")
                if a.get("ob_verdict"):
                    print(f"    ↳ 盤口五檔: {a['ob_verdict']}")
                if a.get("position_sizing") and ("ACTIVE" in a["plan_status"] or "DEFENSIVE" in a["plan_status"]):
                    clean_sizing = re.sub(r'[\U00010000-\U0010ffff\u2190-\u21ff\u2600-\u27bf]', '', str(a['position_sizing'])).strip()
                    print(f"    ↳ {COLOR_GRAY}{clean_sizing}{COLOR_RESET}")
        else:
            print("  • 當前所有標的運行於安全常態區間，無極端爆量摜破或破位警報。")
        print("=" * 102)


def main():
    parser = argparse.ArgumentParser(description="台股盤中微觀守護巡檢器 (Intraday Watchdog)")
    parser.add_argument("--codes", type=str, help="守護標的代碼 (逗號分隔，例: 3037,8112,3090,6415)")
    parser.add_argument("--loop", action="store_true", help="常駐循環巡檢模式")
    parser.add_argument("--interval", type=int, default=30, help="常駐巡檢輪詢間隔 (秒，預設 30 秒)")
    parser.add_argument("--mock", action="store_true", help="啟用非盤中情境模擬測試模式")
    parser.add_argument("--scenario", type=str, choices=["clean_pullback", "adverse_selection", "stop_loss", "take_profit", "spoofing_cancel"],
                        help="模擬情境選擇 (clean_pullback=良性量縮回踩, adverse_selection=逆向選擇爆量摜破, spoofing_cancel=盤中抽單出逃)")
    parser.add_argument("--notify", action="store_true", help="若觸發熔斷或就位警報，自動發送 Telegram/LINE 通知")
    args = parser.parse_args()

    codes_list = [c.strip() for c in args.codes.split(",")] if args.codes else None

    watchdog = IntradayWatchdog(codes=codes_list, mock=args.mock)

    if not args.loop:
        results = watchdog.run_cycle(mock_scenario=args.scenario)
        watchdog.print_dashboard(results)
        if args.notify:
            alerts = [r for r in results if r.get("is_alert")]
            _push_watchdog_alerts(alerts)
    else:
        print(f"[啟動] 盤中微觀守護巡檢器啟動中... 每 {args.interval} 秒輪詢一次 (按 Ctrl+C 結束)")
        # 2026-09-29 修復(debug-deep8): (a) --loop 之前完全忽略 --notify → 常駐模式永不
        #   推送警報(能刷屏不報警); (b) 迴圈內任何非鍵盤例外會直接殺死守護進程, 盤中
        #   無聲死亡無 rc/無日誌。改: 每輪有警報就推送 + 單輪例外記錄後繼續下一輪。
        while True:
            try:
                results = watchdog.run_cycle(mock_scenario=args.scenario)
                watchdog.print_dashboard(results)
                if args.notify:
                    alerts = [r for r in results if r.get("is_alert")]
                    if alerts:
                        _push_watchdog_alerts(alerts)
            except KeyboardInterrupt:
                print("\n[停止] 盤中微觀守護巡檢器已停止。")
                break
            except Exception as e:
                import traceback
                print(f"[警告] 巡檢輪例外(將於下輪重試): {e}\n{traceback.format_exc()[-500:]}")
            time.sleep(args.interval)


def _push_watchdog_alerts(alerts):
    """把警報列表推送 LINE/Telegram(共用於單發與常駐模式)。
    含 cooldown 機制: 同標的 10 分鐘內不重複推送, 防常駐模式洗頻。"""
    if not alerts:
        return
    # cooldown: 同 code+state 10 分鐘內不重複推送
    now = time.time()
    if not hasattr(_push_watchdog_alerts, '_last'):
        _push_watchdog_alerts._last = {}
    _cd = _push_watchdog_alerts._last
    COOLDOWN_SEC = 600  # 10 分鐘
    filtered = []
    for a in alerts:
        key = f"{a.get('code')}:{a.get('state_label','')}"
        if key in _cd and (now - _cd[key]) < COOLDOWN_SEC:
            continue  # 冷卻中, 跳過
        _cd[key] = now
        filtered.append(a)
    # 清理過期 key(防記憶體無限增長)
    expired = [k for k, t in _cd.items() if (now - t) > COOLDOWN_SEC * 3]
    for k in expired:
        del _cd[k]
    if not filtered:
        return
    try:
        import crypto_futures as cf
        lines = [f"【盤中微觀守護警報】"]
        for a in filtered:
            lines.append(f"• {a['code']} {a['name']} ({a.get('price', 0):.1f}): {a['state_label']}")
            lines.append(f"  ↳ {a['action_guide']}")
        cf.push_summary("\n".join(lines))
    except Exception:
        pass


if __name__ == "__main__":
    main()
