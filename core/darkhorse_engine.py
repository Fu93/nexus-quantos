# -*- coding: utf-8 -*-
"""
core/darkhorse_engine.py
黑馬股爆發雷達引擎 (Dark Horse Breakout Radar Engine)
================================================================================
從 5 大維度挖掘潛在黑馬股：
1. 族群掩護與補漲落差 (Gap_lead: 所屬族群排名前40% 且領頭羊已拉開差距)
2. 低檔基期與安全折價 (Base_discount: 距離MA60 < 8% 且60日相對位階 <= 45%)
3. 主力籌碼隱密吃貨 (Chip_stealth: 5日集中度正、主力成本墊高、外資大買)
4. 基本面/營收轉機 (Turnaround_rev: 營收加速度 alpha_rev > 0 與 F-Score/ROE)
5. 結構壓縮與突破 (Coil_vcp: VCP < 0.75 波動收縮完畢 與 SMC Order Block守護)
"""

import os
import sys
import json
import math
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)


@dataclass
class DarkHorseResult:
    code: str
    name: str
    price: float
    sector_name: str
    sector_rank: int
    sector_total: int
    sector_leader_name: str
    sector_leader_pct: float
    catchup_gap_pct: float
    base_pos_60d: float
    dist_ma60_pct: float
    chip_concentration_5d: float
    anchor_cost: float
    anchor_cost_dev_pct: float
    dominant_faction: str
    vcp_ratio: float
    rev_yoy_pct: float
    rev_alpha: float
    rev_rating: str
    fscore: int
    estimated_upside_pct: float
    rr_ratio: float
    score: float
    tier: str
    action_verdict: str
    dimension_scores: Dict[str, float]

    @property
    def total_score(self) -> float:
        return self.score

    @property
    def status(self) -> str:
        return self.tier


class DarkHorseEngine:
    """黑馬股挖掘與多維度評估引擎 (100% 零 Emoji 嚴謹輸出)"""

    def __init__(self, data_dir: Optional[str] = None):
        self.data_dir = data_dir or os.path.join(BASE_DIR, "data")
        self._name_map: Dict[str, Any] = {}
        self._fscore_map: Dict[str, Any] = {}
        self._load_meta()

    def _load_meta(self):
        name_map_path = os.path.join(self.data_dir, "name_map.json")
        if os.path.exists(name_map_path):
            try:
                with open(name_map_path, "r", encoding="utf-8") as f:
                    self._name_map = json.load(f)
            except Exception:
                self._name_map = {}

        fs_path = os.path.join(self.data_dir, "piotroski_monthly.json")
        if os.path.exists(fs_path):
            try:
                with open(fs_path, "r", encoding="utf-8") as f:
                    self._fscore_map = json.load(f)
            except Exception:
                self._fscore_map = {}

    def _get_stock_info(self, code: str) -> Dict[str, Any]:
        info = self._name_map.get(str(code), {})
        if isinstance(info, str):
            return {"name": info, "code": code}
        return info

    def analyze_darkhorse(self, code: str) -> Optional[DarkHorseResult]:
        """單檔黑馬股深度評估"""
        import tw_technical as ta
        from core.sector_engine import SectorEngine
        from core.broker_chip import BrokerChipEngine
        from core.revenue_engine import RevenueEngine

        clean_code = str(code).upper().replace(".TWO", "").replace(".TW", "").strip()
        info = self._get_stock_info(clean_code)
        name = info.get("name", clean_code)

        # 抓取 K 線數據
        d, o, h, l, c, v = [], [], [], [], [], []
        try:
            import scanner as sc
            pref_board = sc.board_of(clean_code)
        except Exception:
            pref_board = ".TWO" if str(clean_code).startswith(("5", "6", "8")) else ".TW"
        other_board = ".TW" if pref_board == ".TWO" else ".TWO"
        boards_to_try = [pref_board, other_board]
        for b_try in boards_to_try:
            try:
                sym = f"{clean_code}{b_try}"
                d, o, h, l, c, v = ta.fetch_ohlcv(sym)
                if len(c) >= 30:
                    break
            except Exception:
                continue

        c = ta.clean(c)
        if len(c) < 30:
            return None

        n = len(c)
        price = float(c[-1])
        # 2026-09-29 修復(debug-deep8): 舊碼缺欄時以「收盤冒充開盤/高低、常數 1000 冒充
        #   成交量」直接餵 BrokerChipEngine — concentration/anchor_cost/主力成本全是
        #   假數據, s_chip(權重0.25)憑空捏造。缺成交量 → 誠實跳過籌碼維度(記 0 分),
        #   其餘欄位以收盤填充僅影響形狀(風險低)。
        _chip_ok = len(v) >= n and any((x or 0) > 0 for x in v[-n:])
        o = o[-n:] if len(o) >= n else c[:]
        h = h[-n:] if len(h) >= n else c[:]
        l = l[-n:] if len(l) >= n else c[:]
        v = v[-n:] if len(v) >= n else [0.0] * n

        # 1. 族群維度 (Sector Gap)
        sec_engine = SectorEngine()
        matched_secs = sec_engine.get_stock_sectors(clean_code)
        sector_name = "未分類"
        sector_rank = 15
        total_secs = 30
        leader_name = "同族指標"
        leader_pct = 0.0
        catchup_gap = 0.0
        s_sector = 50.0

        if matched_secs:
            sec_info = matched_secs[0]
            sector_name = sec_info.get("name", "主流族群")
            sector_rank = sec_info.get("rank", 10)
            total_secs = sec_info.get("total_sectors", 28)
            leader_name = sec_info.get("leader", {}).get("name", "龍頭股")
            leader_pct = float(sec_info.get("leader", {}).get("pct", 0.0))

            my_20d_ret = ((c[-1] - c[-min(20, n)]) / c[-min(20, n)]) * 100.0 if n >= 20 else 0.0
            catchup_gap = max(0.0, leader_pct - my_20d_ret)

            # 族群排名前段 + 有補漲差距 → 高分
            rank_score = max(0.0, 100.0 - (sector_rank / max(1, total_secs)) * 100.0)
            gap_score = min(100.0, catchup_gap * 4.0)
            s_sector = rank_score * 0.6 + gap_score * 0.4

        # 2. 低檔基期維度 (Base Discount)
        ma60 = sum(c[-min(60, n):]) / min(60, n)
        dist_ma60 = ((price - ma60) / ma60) * 100.0
        lookback_60 = min(60, n)
        min_l_60 = min(l[-lookback_60:])
        max_h_60 = max(h[-lookback_60:])
        pos_60d = ((price - min_l_60) / max(0.01, (max_h_60 - min_l_60))) * 100.0

        # 基期低 (pos_60d <= 45%) 且未偏離均線過遠 (-5% <= dist_ma60 <= 10%)
        s_base = 50.0
        if pos_60d <= 35.0:
            s_base = 90.0
        elif pos_60d <= 50.0:
            s_base = 75.0
        elif pos_60d <= 70.0:
            s_base = 55.0
        else:
            s_base = 35.0

        if -5.0 <= dist_ma60 <= 8.0:
            s_base += 10.0
        s_base = min(100.0, max(0.0, s_base))

        # 3. 籌碼維度 (Chip Stealth)
        # 2026-09-29 修復(debug-deep8): 無真實成交量時誠實跳過(0 分), 不再拿假數據算
        #   主力成本 — inst_cost 缺失時下方 stop_price 已退回 price*0.93 防守位。
        if not _chip_ok:
            chip_res = None
            c5 = c20 = 0.0
            inst_cost = 0.0
            cost_dev = 0.0
            faction = ""
        else:
            chip_engine = BrokerChipEngine(self.data_dir)
            chip_res = chip_engine.analyze_chips(clean_code, o, h, l, c, v, dates=d)
            if (not chip_res.is_inst_backed or chip_res.concentration_5d is None
                    or chip_res.concentration_20d is None or chip_res.vwap_sessions < 20):
                return None
            c5 = chip_res.concentration_5d
            c20 = chip_res.concentration_20d
            inst_cost = float(chip_res.anchor_cost)
            cost_dev = float(chip_res.deviation_pct)
            faction = chip_res.dominant_faction

        s_chip = 0.0 if not _chip_ok else 50.0
        if _chip_ok:
            if c5 > 5.0 and c20 > 0.0:
                s_chip = 85.0
            elif c5 > 0.0:
                s_chip = 70.0
            elif c5 < -5.0:
                s_chip = 30.0

            if -3.0 <= cost_dev <= 5.0:
                s_chip += 15.0
        s_chip = min(100.0, max(0.0, s_chip))

        # 4. 營收轉機維度 (Turnaround Revenue)
        rev_engine = RevenueEngine()
        rev_res = rev_engine.analyze_revenue(clean_code)
        if rev_res.score is None:
            return None
        rev_yoy = float(rev_res.yoy_pct)
        rev_alpha = float(rev_res.alpha_rev)
        rev_rating = rev_res.rating

        fs_val = self._fscore_map.get(clean_code, 5)
        # 2026-09-29 修復(debug-deep8): JSON 回讀的數值常是 float(6.0) — str(6.0).isdigit()
        #   = False → fscore 恆回退 5, F-Score 加減分全失效。改 try-float 轉換。
        try:
            fscore = int(fs_val.get("f_score", 5)) if isinstance(fs_val, dict) else int(float(fs_val))
        except (TypeError, ValueError):
            fscore = 5

        s_rev = 50.0
        if rev_alpha > 5.0:
            s_rev = 85.0
        elif rev_alpha > 0.0:
            s_rev = 70.0
        elif rev_yoy > 20.0:
            s_rev = 75.0
        elif rev_yoy < -15.0:
            s_rev = 30.0

        if fscore >= 7:
            s_rev += 15.0
        elif fscore <= 3:
            s_rev -= 15.0
        s_rev = min(100.0, max(0.0, s_rev))

        # 5. 結構壓縮維度 (Coil VCP)
        if n >= 20:
            recent_range = max(h[-5:]) - min(l[-5:])
            hist_range = max(h[-20:]) - min(l[-20:])
            vcp_ratio = recent_range / max(0.01, hist_range)
        else:
            vcp_ratio = 0.8

        s_vcp = 50.0
        if vcp_ratio < 0.45:
            s_vcp = 95.0
        elif vcp_ratio < 0.65:
            s_vcp = 80.0
        elif vcp_ratio < 0.85:
            s_vcp = 60.0
        else:
            s_vcp = 40.0

        # 綜合總分計算
        total_score = (
            s_sector * 0.25 +
            s_base * 0.20 +
            s_chip * 0.25 +
            s_rev * 0.15 +
            s_vcp * 0.15
        )
        total_score = round(total_score, 1)

        # 盈虧比與補漲試算
        # 2026-09-29 修復(debug-deep8): 主力成本(inst_cost)常高於現價(黑馬條件本就偏好
        #   貼近成本), stop=inst_cost*0.95 可能「高於現價」→ 多單停損在上方(語意錯誤),
        #   risk 被 max(0.01,·) 壓成 1分錢 → rr 爆表數百倍(實測可達 1500)。停損價必須
        #   低於現價, 不成立時退回 price*0.93 防守位。
        stop_price = round(max(inst_cost * 0.95, price * 0.93), 2)
        if stop_price >= price:
            stop_price = round(price * 0.93, 2)
        target_price = round(price * (1.0 + max(0.10, catchup_gap * 0.01 + 0.08)), 2)
        risk = max(0.01, price - stop_price)
        reward = max(0.01, target_price - price)
        rr = round(reward / risk, 2)
        est_upside = round(((target_price - price) / price) * 100.0, 1)

        # 評級與結論
        if total_score >= 80.0:
            tier = "[AAA級] (強勢潛伏黑馬)"
            action_verdict = f"[主升起跑+低檔吃貨] 所屬【{sector_name}】領頭羊已拉開空間，基期位階僅 {pos_60d:.0f}%，主力成本 {inst_cost:.2f} 形成下檔保護，預估補漲空間 +{est_upside:.1f}%，建議分批布局。"
        elif total_score >= 70.0:
            tier = "[AA級] (蓄勢待發黑馬)"
            action_verdict = f"[整理末端待發動] 距離季線 {dist_ma60:+.1f}%，VCP壓縮比 {vcp_ratio:.2f} 已收斂完畢，靜待帶量突破進場。"
        elif total_score >= 60.0:
            tier = "[A級] (觀察名單黑馬)"
            action_verdict = f"[低檔築底觀察中] 基本面與營收轉機明朗，但在量能溫和階段，可列入核心追蹤自選。"
        else:
            tier = "[一般] (條件未齊)"
            action_verdict = "[動能不足] 缺乏主力實質吃貨或基期未至安全區，暫維持觀望。"

        return DarkHorseResult(
            code=clean_code,
            name=name,
            price=round(price, 2),
            sector_name=sector_name,
            sector_rank=sector_rank,
            sector_total=total_secs,
            sector_leader_name=leader_name,
            sector_leader_pct=round(leader_pct, 1),
            catchup_gap_pct=round(catchup_gap, 1),
            base_pos_60d=round(pos_60d, 1),
            dist_ma60_pct=round(dist_ma60, 1),
            chip_concentration_5d=round(c5, 1),
            anchor_cost=round(inst_cost, 2),
            anchor_cost_dev_pct=round(cost_dev, 1),
            dominant_faction=faction,
            vcp_ratio=round(vcp_ratio, 2),
            rev_yoy_pct=round(rev_yoy, 1),
            rev_alpha=round(rev_alpha, 1),
            rev_rating=rev_rating,
            fscore=fscore,
            estimated_upside_pct=est_upside,
            rr_ratio=rr,
            score=total_score,
            tier=tier,
            action_verdict=action_verdict,
            dimension_scores={
                "sector": round(s_sector, 1),
                "chip": round(s_chip, 1),
                "revenue": round(s_rev, 1),
                "base": round(s_base, 1),
                "vcp": round(s_vcp, 1)
            }
        )

    def scan_universe_darkhorses(
        self,
        universe_codes: Optional[List[str]] = None,
        min_score: float = 60.0
    ) -> List[DarkHorseResult]:
        """全市場黑馬股海選雷達"""
        if not universe_codes:
            try:
                from core.securities_master import SecuritiesMaster
                master_codes = SecuritiesMaster.get().all_codes()
                if master_codes:
                    universe_codes = master_codes[:60]
            except Exception:
                pass
            if not universe_codes:
                universe_codes = [
                    '3363', '3081', '4979', '6442', '4991', '3163', '3450', '3374',
                    '6415', '6907', '3035', '3443', '3661', '2454', '2330', '2303',
                    '5347', '3711', '3017', '3324', '8996', '2382', '6669', '2317',
                    '3231', '2356', '2376', '2603', '2609', '2615', '2002', '1301', '1303'
                ]

        results = []
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = [executor.submit(self.analyze_darkhorse, c) for c in universe_codes]
            for f in futures:
                try:
                    res = f.result()
                    if res and res.score >= min_score:
                        results.append(res)
                except Exception:
                    continue

        results.sort(key=lambda x: x.score, reverse=True)
        return results

    evaluate_stock = analyze_darkhorse
