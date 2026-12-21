# -*- coding: utf-8 -*-
"""
core/whales_screener.py
台股全市場主力異動與大戶穿透批次掃描引擎 (Market-wide Whales & Smart Money Screener)
================================================================================
量化審計與盤後穿透協議：
1. 嚴格基於真實盤後數據庫 (data/institutional.db, data/market_data.db) 向量化/索引批次查詢
2. 零寫死標的，全自動動態掃描上市櫃 2,000+ 檔標的
3. 提供五大主力實戰雷達：
   - ACCUMULATION: 【集保大戶偷吃貨·散戶籌碼沉澱】
   - SCALPER: 【隔日沖鎖死·次日開高嚴防倒貨】
   - MARGIN_CASCADE: 【融資斷頭清洗·超跌撿屍機會】
   - SHORT_SQUEEZE: 【極度軋空引爆·券資比飆高】
   - GEO_INSIDER: 【地緣神秘分點·內線爆量吃貨】
   - MASTER: 【全市場綜合主力動能榜】
4. 內建記憶體線程安全 TTL 快取，避免前端重複高頻查詢時產生重複 DB I/O。
"""

import os
import re
import math
import time
import sqlite3
import threading
import concurrent.futures
from typing import Dict, List, Any, Optional
from pathlib import Path

from core.securities_master import SecuritiesMaster
from core.broker_chip import INSTITUTIONAL_WHALE_DIRECTORY
from core.db_helper import get_db_connection

REPO_ROOT = Path(__file__).resolve().parent.parent
INST_DB_PATH = REPO_ROOT / "data" / "institutional.db"
MKT_DB_PATH = REPO_ROOT / "data" / "market_data.db"

# 台灣非台北核心之地緣特徵鄉鎮與科技聚落關鍵字
REGIONAL_KEYWORDS = [
    "新竹", "竹科", "竹北", "竹南", "湖口",
    "台南", "善化", "安南", "永康", "新營",
    "台中", "豐原", "大甲", "彰化", "員林", "虎尾",
    "桃園", "中壢", "平鎮", "楊梅", "八德",
    "高雄", "楠梓", "岡山", "屏東",
    "花蓮", "宜蘭", "羅東", "苗栗", "嘉義"
]


class WhalesScreenerEngine:
    _instance = None
    _lock = threading.Lock()
    _cache_ttl = 120.0  # 2 分鐘快取
    _last_scan_time = 0.0
    _cached_result: Optional[Dict[str, Any]] = None

    @classmethod
    def get(cls) -> "WhalesScreenerEngine":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        self.master = SecuritiesMaster.get()
        self._scalper_keywords = self._init_scalper_keywords()

    def _init_scalper_keywords(self) -> List[str]:
        keywords = []
        for k, v in INSTITUTIONAL_WHALE_DIRECTORY.items():
            if v.get("type") == "SCALPER":
                name = v.get("name", "")
                prefix = v.get("prefix", "")
                suffix = v.get("suffix", "")
                if name:
                    keywords.append(name)
                if prefix and suffix:
                    keywords.append(f"{prefix}{suffix}")
        return list(set(keywords))

    def _get_latest_quotes_map(self, conn: sqlite3.Connection) -> Dict[str, float]:
        """批次取得全市場最新收盤價字典"""
        cur = conn.cursor()
        cur.execute("SELECT max(date) FROM daily_quotes")
        row = cur.fetchone()
        latest_date = row[0] if row else None
        if not latest_date:
            return {}

        cur.execute("SELECT code, close FROM daily_quotes WHERE date = ?", (latest_date,))
        price_map = {}
        for r in cur.fetchall():
            if r[0] and r[1] is not None:
                price_map[str(r[0]).strip()] = float(r[1])
        return price_map

    def scan_accumulation(self, min_whale_diff: float = 0.2, limit: int = 30) -> List[Dict[str, Any]]:
        """
        1. 【大戶偷吃貨雷達】(ACCUMULATION)
        篩選條件：
        - 集保千張大戶比率 (large_1000_ratio) 週增加 >= min_whale_diff
        - 散戶比率 (retail_10_ratio) 減少或維持低檔，股東總人數下降
        - 排除非普通股 ETF / 權證，聚焦流動標的
        - 計算主力吸籌綜合得分 (Whale Accumulation Score)
        """
        if not INST_DB_PATH.exists():
            return []

        conn = get_db_connection(INST_DB_PATH)
        try:
            cur = conn.cursor()
            cur.execute("SELECT DISTINCT date FROM tdcc_distribution ORDER BY date DESC LIMIT 2")
            dates = [r[0] for r in cur.fetchall()]
            if len(dates) < 2:
                return []

            curr_d, prev_d = dates[0], dates[1]
            price_map = self._get_latest_quotes_map(conn)

            query = """
            SELECT c.stock_id, c.large_1000_ratio, p.large_1000_ratio,
                   c.retail_10_ratio, p.retail_10_ratio, c.total_shareholders, p.total_shareholders,
                   c.large_400_ratio, p.large_400_ratio
            FROM tdcc_distribution c
            JOIN tdcc_distribution p ON c.stock_id = p.stock_id AND p.date = ?
            WHERE c.date = ? AND c.large_1000_ratio > p.large_1000_ratio
            """
            rows = cur.execute(query, (prev_d, curr_d)).fetchall()
        finally:
            conn.close()

        results = []
        for r in rows:
            sid, c_1000, p_1000, c_ret, p_ret, c_sh, p_sh, c_400, p_400 = r
            clean_id = str(sid).strip()
            if not re.match(r'^\d{4}$', clean_id):
                continue

            diff_1000 = (c_1000 or 0.0) - (p_1000 or 0.0)
            diff_ret = (c_ret or 0.0) - (p_ret or 0.0)
            diff_sh = (c_sh or 0) - (p_sh or 0)
            diff_400 = (c_400 or 0.0) - (p_400 or 0.0)

            if diff_1000 < min_whale_diff:
                continue
            if diff_ret > 0.4:
                continue

            sec = self.master.lookup(clean_id)
            name = sec.name if sec else clean_id
            sector = sec.sector if (sec and sec.sector) else "一般產業"
            curr_price = price_map.get(clean_id, 0.0)

            # 量化得分: 千張大戶增加權重 + 散戶離場權重 + 絕對持股水平 + 總人數減少權重
            score = (
                (diff_1000 * 20.0) +
                (max(0.0, -diff_ret) * 15.0) +
                ((c_1000 or 0.0) * 0.25) +
                (min(15.0, max(0.0, -diff_sh) / 50.0))
            )

            results.append({
                "code": clean_id,
                "name": name,
                "sector": sector,
                "price": curr_price,
                "whale_1000_ratio": round(c_1000 or 0.0, 2),
                "diff_whale_1000": round(diff_1000, 2),
                "retail_ratio": round(c_ret or 0.0, 2),
                "diff_retail": round(diff_ret, 2),
                "diff_shareholders": diff_sh,
                "total_shareholders": c_sh or 0,
                "whale_400_ratio": round(c_400 or 0.0, 2),
                "diff_whale_400": round(diff_400, 2),
                "radar_score": round(score, 1),
                "tag": "ACCUMULATION",
                "tag_label": "大戶吃貨",
                "verdict": "【集保大戶偷偷吃貨·散戶籌碼沉澱】",
                "tactics": f"千張大戶 1 週增持 {diff_1000:+.2f}%, 散戶減持 {abs(diff_ret):.2f}%, 籌碼加速往特定人集中。"
            })

        results.sort(key=lambda x: x["radar_score"], reverse=True)
        return results[:limit]

    def scan_scalpers(self, limit: int = 30) -> List[Dict[str, Any]]:
        """
        2. 【隔日沖倒貨排雷名單】(SCALPER)
        篩選條件：
        - 針對各檔標的之最新交易日券商分點買賣資料
        - 買超前 5 名分點命中知名隔日沖券商 (凱基台北、元大土城永寧、富邦建國、凱基松山等)
        - 隔日沖券商合計買超比率 >= 10% 或買超張數 >= 200 張
        - 標註次日早盤開高倒貨風險
        """
        if not MKT_DB_PATH.exists():
            return []

        conn = get_db_connection(MKT_DB_PATH)
        try:
            cur = conn.cursor()
            query = """
            SELECT b.code, b.broker_id, b.broker_name, b.buy_lots, b.sell_lots, b.net_lots, b.ratio_pct, b.trade_date
            FROM broker_branch_daily b
            INNER JOIN (
                SELECT code, MAX(trade_date) as max_date
                FROM broker_branch_daily
                GROUP BY code
            ) m ON b.code = m.code AND b.trade_date = m.max_date
            WHERE b.direction = 'BUY'
            ORDER BY b.code, b.ratio_pct DESC
            """
            rows = cur.execute(query).fetchall()
        finally:
            conn.close()

        grouped: Dict[str, List[Any]] = {}
        for r in rows:
            c = str(r[0]).strip()
            if c not in grouped:
                grouped[c] = []
            grouped[c].append(r)

        results = []
        for code, b_list in grouped.items():
            if not re.match(r'^\d{4}$', code):
                continue

            scalper_matches = []
            trade_date = b_list[0][7] if b_list else ""

            for b in b_list:
                b_name = b[2] or ""
                b_lots = b[3] or 0
                b_ratio = b[6] or 0.0

                is_scalper = False
                for kw in self._scalper_keywords:
                    if kw in b_name or (kw[:2] in b_name and kw[-2:] in b_name):
                        is_scalper = True
                        break

                if is_scalper and b_lots > 0:
                    scalper_matches.append({
                        "name": b_name,
                        "lots": b_lots,
                        "ratio": b_ratio
                    })

            if scalper_matches:
                total_lots = sum(m["lots"] for m in scalper_matches)
                total_ratio = sum(m["ratio"] for m in scalper_matches)

                if total_ratio >= 1.0 or total_lots >= 300:
                    sec = self.master.lookup(code)
                    sec_name = sec.name if sec else code
                    sector = sec.sector if (sec and sec.sector) else "一般產業"

                    # 倒貨風險分數: 百分比佔比權重 + 張數平方根權重 (兼顧中小型高佔比與權值股特大單)
                    risk_score = round(min(100.0, (total_ratio * 2.5) + min(50.0, math.sqrt(total_lots) * 2.0)), 1)
                    broker_desc = "、".join([f"{m['name']}({m['lots']}張/{m['ratio']}%)" for m in scalper_matches[:3]])

                    results.append({
                        "code": code,
                        "name": sec_name,
                        "sector": sector,
                        "trade_date": trade_date,
                        "scalper_brokers": broker_desc,
                        "total_scalper_lots": total_lots,
                        "scalper_ratio_pct": round(total_ratio, 2),
                        "radar_score": risk_score,
                        "tag": "SCALPER",
                        "tag_label": "隔日沖示警",
                        "verdict": "【隔日沖鎖死·次日開高嚴防倒貨】",
                        "tactics": f"隔日沖大舉掃貨 {total_lots} 張 (佔比 {total_ratio:.1f}%)；次日 09:00~09:20 嚴禁開高追價，持股者逢高宜調節。"
                    })

        results.sort(key=lambda x: x["radar_score"], reverse=True)
        return results[:limit]

    def scan_margin_liquidation(self, limit: int = 30) -> List[Dict[str, Any]]:
        """
        3. 【融資斷頭清洗·超跌撿屍名單】(MARGIN_CASCADE)
        篩選條件：
        - 估計融資維持率 MMR <= 140%，尤其 MMR < 130% 追繳線與 < 120% 斷頭處分線
        - 或近 1 日融資單日劇烈停損大減 (margin_diff < -200 張)
        - 浮額出清竭盡，尋找超跌反彈第一時間介入點
        """
        if not INST_DB_PATH.exists():
            return []

        conn = get_db_connection(INST_DB_PATH)
        try:
            cur = conn.cursor()
            cur.execute("SELECT max(date) FROM margin_daily")
            latest_d = cur.fetchone()[0]
            if not latest_d:
                return []

            price_map = self._get_latest_quotes_map(conn)

            query = """
            SELECT stock_id, stock_name, margin_balance, margin_diff, short_balance, short_margin_ratio
            FROM margin_daily
            WHERE date = ? AND margin_balance >= 300
            """
            rows = cur.execute(query, (latest_d,)).fetchall()
        finally:
            conn.close()

        from core.margin_chip_engine import calculate_margin_liquidation_ladder

        results = []
        for r in rows:
            sid, sname, m_bal, m_diff, s_bal, short_ratio = r
            clean_id = str(sid).strip()
            if not re.match(r'^\d{4}$', clean_id):
                continue

            curr_price = price_map.get(clean_id, 0.0)
            if curr_price <= 0:
                continue

            ladder = calculate_margin_liquidation_ladder(clean_id, curr_price)
            mmr = ladder.get("mmr_pct")
            if mmr is None:
                continue

            if mmr <= 142.0 or (m_diff and m_diff < -200):
                sec = self.master.lookup(clean_id)
                name = sec.name if sec else (sname or clean_id)
                sector = sec.sector if (sec and sec.sector) else "一般產業"

                opportunity_score = round(max(0.0, 166.7 - mmr) * 1.4 + (max(0.0, -(m_diff or 0)) / 30.0), 1)

                if mmr < 125.0:
                    verdict = "【融資斷頭出清·黃金超跌撿屍點】"
                elif mmr < 133.0:
                    verdict = "【逼近130%追繳線·融資多殺多】"
                else:
                    verdict = "【融資浮額快速清洗·籌碼沉澱】"

                results.append({
                    "code": clean_id,
                    "name": name,
                    "sector": sector,
                    "price": curr_price,
                    "mmr_pct": mmr,
                    "trigger_price_130": ladder.get("trigger_price_130", 0.0),
                    "price_120_dump": ladder.get("price_120_dump", 0.0),
                    "distance_to_call_pct": ladder.get("distance_to_call_pct", 0.0),
                    "margin_balance": m_bal,
                    "margin_diff": m_diff or 0,
                    "radar_score": opportunity_score,
                    "tag": "MARGIN_CASCADE",
                    "tag_label": "斷頭撿屍",
                    "verdict": verdict,
                    "tactics": f"維持率 {mmr:.1f}%, 追繳觸發價 {ladder.get('trigger_price_130', 0):.2f}, 融資單日減 {abs(m_diff or 0)} 張, 融資多殺多已進入深水區。"
                })

        results.sort(key=lambda x: x["radar_score"], reverse=True)
        return results[:limit]

    def scan_short_squeeze(self, min_short_ratio: float = 20.0, limit: int = 30) -> List[Dict[str, Any]]:
        """
        4. 【極度軋空引爆名單】(SHORT_SQUEEZE)
        篩選條件：
        - 券資比 (short_margin_ratio) >= min_short_ratio (通常 >= 20%~60%)
        - 融券餘額 >= 150 張，空方具實質停損回補推升動能
        - 計算軋空潛力分數 (Squeeze Intensity Score)
        """
        if not INST_DB_PATH.exists():
            return []

        conn = get_db_connection(INST_DB_PATH)
        try:
            cur = conn.cursor()
            cur.execute("SELECT max(date) FROM margin_daily")
            latest_d = cur.fetchone()[0]
            if not latest_d:
                return []

            price_map = self._get_latest_quotes_map(conn)

            query = """
            SELECT stock_id, stock_name, margin_balance, margin_diff, short_balance, short_diff, short_margin_ratio
            FROM margin_daily
            WHERE date = ? AND short_margin_ratio >= ? AND short_balance >= 150
            ORDER BY short_margin_ratio DESC
            """
            rows = cur.execute(query, (latest_d, min_short_ratio)).fetchall()
        finally:
            conn.close()

        results = []
        for r in rows:
            sid, sname, m_bal, m_diff, s_bal, s_diff, short_ratio = r
            clean_id = str(sid).strip()
            if not re.match(r'^\d{4}$', clean_id):
                continue

            curr_price = price_map.get(clean_id, 0.0)
            sec = self.master.lookup(clean_id)
            name = sec.name if sec else (sname or clean_id)
            sector = sec.sector if (sec and sec.sector) else "一般產業"

            sr = float(short_ratio or 0.0)
            squeeze_score = round(sr * 1.5 + (min(1000, s_bal or 0) / 40.0) + (max(0, s_diff or 0) * 0.15), 1)

            verdict = f"【券資比高達 {sr:.1f}%·暴力軋空引爆警戒】" if sr >= 35.0 else f"【券資比 {sr:.1f}%·空方嚴重套牢】"

            results.append({
                "code": clean_id,
                "name": name,
                "sector": sector,
                "price": curr_price,
                "short_ratio_pct": round(sr, 2),
                "short_balance": s_bal or 0,
                "short_diff": s_diff or 0,
                "margin_balance": m_bal or 0,
                "radar_score": squeeze_score,
                "tag": "SHORT_SQUEEZE",
                "tag_label": "軋空爆發",
                "verdict": verdict,
                "tactics": f"券資比高達 {sr:.1f}%, 融券在券 {s_bal} 張；一旦股價放量創高，空方將被迫不計代價市價回補。"
            })

        results.sort(key=lambda x: x["radar_score"], reverse=True)
        return results[:limit]

    def scan_geo_insiders(self, limit: int = 30) -> List[Dict[str, Any]]:
        """
        5. 【地緣神秘分點·內線爆量吃貨名單】(GEO_INSIDER)
        篩選條件：
        - 非台北總部的二線地緣鄉鎮/科技聚落分點 (如新竹、竹科、善化、中壢、虎尾、彰化等)
        - 進入該標的買超前 3 名，且單日買超張數 >= 150 張或買超佔比 >= 5%
        - 捕捉特定董監地緣大戶或消息面領先買盤
        """
        if not MKT_DB_PATH.exists():
            return []

        conn = get_db_connection(MKT_DB_PATH)
        try:
            cur = conn.cursor()
            query = """
            SELECT b.code, b.broker_id, b.broker_name, b.buy_lots, b.sell_lots, b.net_lots, b.ratio_pct, b.trade_date
            FROM broker_branch_daily b
            INNER JOIN (
                SELECT code, MAX(trade_date) as max_date
                FROM broker_branch_daily
                GROUP BY code
            ) m ON b.code = m.code AND b.trade_date = m.max_date
            WHERE b.direction = 'BUY' AND b.rank <= 3
            ORDER BY b.code, b.rank ASC
            """
            rows = cur.execute(query).fetchall()
        finally:
            conn.close()

        results = []
        for r in rows:
            code = str(r[0]).strip()
            if not re.match(r'^\d{4}$', code):
                continue

            b_name = r[2] or ""
            buy_lots = r[3] or 0
            ratio_pct = r[6] or 0.0
            trade_date = r[7] or ""

            # 比對地緣關鍵字 (排除台北與總公司常規席位)
            matched_geo = None
            for kw in REGIONAL_KEYWORDS:
                if kw in b_name and "總公司" not in b_name and "台北" not in b_name:
                    matched_geo = kw
                    break

            if matched_geo and (buy_lots >= 150 or ratio_pct >= 5.0):
                sec = self.master.lookup(code)
                name = sec.name if sec else code
                sector = sec.sector if (sec and sec.sector) else "一般產業"

                geo_score = round(min(100.0, ratio_pct * 3.0 + (buy_lots / 30.0)), 1)

                results.append({
                    "code": code,
                    "name": name,
                    "sector": sector,
                    "trade_date": trade_date,
                    "geo_location": matched_geo,
                    "geo_broker": b_name,
                    "buy_lots": buy_lots,
                    "ratio_pct": round(ratio_pct, 2),
                    "radar_score": geo_score,
                    "tag": "GEO_INSIDER",
                    "tag_label": "地緣神秘買盤",
                    "verdict": f"【{matched_geo}地緣神秘分點進駐·異常吃貨】",
                    "tactics": f"特定分點「{b_name}」高居買超前席，買超 {buy_lots} 張 (佔比 {ratio_pct:.1f}%)，具備強烈地緣大戶佈局特徵。"
                })

        results.sort(key=lambda x: x["radar_score"], reverse=True)
        return results[:limit]

    def scan_cb_synergy(self, limit: int = 25) -> List[Dict[str, Any]]:
        """
        6. 【可轉債現貨聯動與套利雷達】(CB_SYNERGY)
        篩選條件：
        - 突破 130% 強迫贖回線或逼近強贖目標 (8% 以內)
        - 負溢價 (折價) 套利機會 (CPR < -1.5%)
        - 保底價不對稱買點 (CB <= 105.0)
        - 零 EMOJI 合規
        """
        from core.cb_arbitrage_engine import cb_arbitrage_engine
        raw_list = cb_arbitrage_engine.scan_market_wide_cb_radar()
        results = []
        for cb in raw_list:
            code = cb.get("underlying_code", "")
            sec = self.master.lookup(code)
            name = sec.name if sec else cb.get("underlying_name", code)
            sector = sec.sector if (sec and sec.sector) else "一般產業"

            results.append({
                "code": code,
                "name": name,
                "sector": sector,
                "cb_code": cb.get("cb_code", ""),
                "cb_name": cb.get("cb_name", ""),
                "conversion_price": cb.get("conversion_price", 0.0),
                "cb_market_price": cb.get("cb_market_price", 0.0),
                "spot_price": cb.get("spot_price", 0.0),
                "parity_price": cb.get("parity_price", 0.0),
                "cpr_pct": cb.get("cpr_pct", 0.0),
                "call_trigger_price": cb.get("call_trigger_price", 0.0),
                "dist_to_call_pct": cb.get("dist_to_call_pct", 0.0),
                "state": cb.get("state", ""),
                "state_label": cb.get("state_label", ""),
                "radar_score": cb.get("synergy_score", 0.0),
                "tag": "CB_SYNERGY",
                "tag_label": cb.get("state_label", "可轉債聯動"),
                "verdict": f"【{cb.get('state_label')}·{cb.get('cb_name')}】",
                "tactics": cb.get("tactics_note", "")
            })

        results.sort(key=lambda x: x["radar_score"], reverse=True)
        return results[:limit]

    def scan_syndicates(self, limit: int = 25) -> List[Dict[str, Any]]:
        """
        7. 【主力合謀集團與操盤生命週期雷達】(SYNDICATE)
        掃描全市場具備顯著主力合謀鎖碼、假外資過水或處於拉抬/派發階段之標的。
        零 EMOJI 合規。
        """
        if not MKT_DB_PATH.exists():
            return []

        from core.whale_syndicate_engine import whale_syndicate_engine
        conn = get_db_connection(MKT_DB_PATH, readonly=True)
        scan_pool = max(10, min(25, limit + 2))
        try:
            cur = conn.cursor()
            cur.execute("""
            SELECT code, SUM(buy_lots) as total_vol
            FROM broker_branch_daily
            GROUP BY code
            ORDER BY total_vol DESC
            LIMIT ?
            """, (scan_pool,))
            top_codes = [r[0] for r in cur.fetchall() if r[0] and re.match(r'^\d{4}$', str(r[0]))]
        finally:
            conn.close()

        results = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(whale_syndicate_engine.analyze_syndicate, code, 10) for code in top_codes]
            for fut in futures:
                syn = fut.result()
                if not syn.get("has_data") or syn.get("syndicate_member_count", 0) == 0:
                    continue

                code = syn.get("stock_id", "")
                score = min(100.0, max(40.0, 50.0 + (syn.get("holding_pct", 0.0) * 8.0) + abs(syn.get("unrealized_pnl_pct", 0.0) * 1.2)))
                results.append({
                    "code": code,
                    "name": syn.get("name", code),
                    "sector": syn.get("sector", "一般產業"),
                    "price": syn.get("spot_price", 0.0),
                    "syndicate_name": syn.get("syndicate_name", "主力陣營"),
                    "syndicate_type": syn.get("syndicate_type", ""),
                    "syndicate_member_count": syn.get("syndicate_member_count", 0),
                    "total_inventory_lots": syn.get("total_inventory_lots", 0),
                    "holding_pct": syn.get("holding_pct", 0.0),
                    "syndicate_vwap": syn.get("syndicate_vwap", 0.0),
                    "unrealized_pnl_pct": syn.get("unrealized_pnl_pct", 0.0),
                    "lifecycle_phase": syn.get("lifecycle_phase", ""),
                    "phase_label": syn.get("phase_label", ""),
                    "has_pseudo_foreign": syn.get("has_pseudo_foreign", False),
                    "radar_score": round(score, 1),
                    "tag": "SYNDICATE",
                    "tag_label": syn.get("phase_label", "集團鎖碼"),
                    "verdict": f"【{syn.get('syndicate_name')}·{syn.get('phase_label')}】",
                    "tactics": syn.get("tactics_guidance", "")
                })

        results.sort(key=lambda x: x["radar_score"], reverse=True)
        return results[:limit]

    def scan_all_radars(self, limit_per_radar: int = 25) -> Dict[str, Any]:
        """一站式掃描全市場七大雷達，含 TTL 快取機制"""
        now = time.time()
        with self._lock:
            if self._cached_result and (now - self._last_scan_time < self._cache_ttl):
                return self._cached_result

        t0 = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
            f_acc = pool.submit(self.scan_accumulation, limit_per_radar)
            f_scalper = pool.submit(self.scan_scalpers, limit_per_radar)
            f_margin = pool.submit(self.scan_margin_liquidation, limit_per_radar)
            f_squeeze = pool.submit(self.scan_short_squeeze, limit_per_radar)
            f_geo = pool.submit(self.scan_geo_insiders, limit_per_radar)
            f_cb = pool.submit(self.scan_cb_synergy, limit_per_radar)
            f_syn = pool.submit(self.scan_syndicates, limit_per_radar)

            acc_list = f_acc.result()
            scalper_list = f_scalper.result()
            margin_list = f_margin.result()
            squeeze_list = f_squeeze.result()
            geo_list = f_geo.result()
            cb_list = f_cb.result()
            syn_list = f_syn.result()

        # 彙整全市場 Top 熱點 Master 榜
        master_list = []
        for itm in acc_list[:7]:
            master_list.append(dict(itm, radar_source="大戶吃貨"))
        for itm in scalper_list[:7]:
            master_list.append(dict(itm, radar_source="隔日沖排雷"))
        for itm in syn_list[:7]:
            master_list.append(dict(itm, radar_source="集團鎖碼"))
        for itm in squeeze_list[:7]:
            master_list.append(dict(itm, radar_source="極度軋空"))
        for itm in geo_list[:7]:
            master_list.append(dict(itm, radar_source="地緣買盤"))
        for itm in margin_list[:7]:
            master_list.append(dict(itm, radar_source="斷頭撿屍"))
        for itm in cb_list[:7]:
            master_list.append(dict(itm, radar_source="可轉債套利"))

        master_list.sort(key=lambda x: x.get("radar_score", 0.0), reverse=True)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        result = {
            "status": "SUCCESS",
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "elapsed_ms": elapsed_ms,
            "counts": {
                "accumulation": len(acc_list),
                "scalper": len(scalper_list),
                "margin_cascade": len(margin_list),
                "short_squeeze": len(squeeze_list),
                "geo_insider": len(geo_list),
                "cb_synergy": len(cb_list),
                "syndicate": len(syn_list),
                "master": len(master_list)
            },
            "master_radar": master_list[:limit_per_radar],
            "accumulation_radar": acc_list,
            "scalper_radar": scalper_list,
            "margin_cascade_radar": margin_list,
            "short_squeeze_radar": squeeze_list,
            "geo_insider_radar": geo_list,
            "cb_synergy_radar": cb_list,
            "syndicate_radar": syn_list
        }

        with self._lock:
            self._cached_result = result
            self._last_scan_time = now

        return result
