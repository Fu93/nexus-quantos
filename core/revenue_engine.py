# -*- coding: utf-8 -*-
"""
core/revenue_engine.py
高頻月營收動能與 EPS 預估鎖定體系 (Monthly Revenue MoM/YoY Precision Engine)
================================================================================
量化指標：
1. 季節性標準化 Z-Score (Z_rev)
2. 營收加速度 alpha_rev = YoY_t - YoY_{t-1}
3. 歷史新高爆發度 Q_ATH
4. 季報前瞻 EPS 鎖定估算 (Pre-Quarterly EPS Projection)
5. 營收公告漂移 (PEAD) 窗格與反應判定
6. 四級綜合評等 (S/A/B/C)
"""
import os
import sys
import json
import time
import math
import datetime
import urllib.request
import logging
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass

logger = logging.getLogger("revenue_engine")


@dataclass
class RevenueAnalysisResult:
    code: str
    symbol_name: str
    latest_month: str              # e.g. "2026-02"
    revenue: float                 # 最新營收 (百萬元)
    mom_pct: float                 # 月增率 MoM %
    yoy_pct: float                 # 年增率 YoY %
    alpha_rev: float               # 營收加速度 (YoY 變動百分點)
    z_score: float                 # 季節標準化 Z-Score
    is_ath: bool                   # 是否創歷史新高
    ath_intensity_pct: float       # 創高幅度 % (或距離歷史高點差距)
    n_month_high: int              # 創幾個月新高 (如 12, 24, 36 或歷史新高)
    projected_annual_eps: Optional[float]    # 前瞻全年度年化預估 EPS (元, 虧損則為 None)
    projected_q_eps: Optional[float]         # 前瞻單季預估 EPS (元, 虧損則為 None)
    projected_q_eps_growth: float            # 預估 EPS 年增率 %
    pead_status: str               # PEAD 狀態 ("低估未反映/黃金進場", "同步反映中", "已過度超漲", "正常")
    rating: str                    # S 級 / A 級 / B 級 / C 級
    score: float                   # 0 ~ 100 分
    comment: str                   # 診斷評論
    history: List[Dict[str, Any]]  # 近期月營收明細
    is_commodity_sensitive: bool = False  # 是否具原物料報價轉嫁特性
    commodity_name: str = ""              # 原物料種類 (如 LME國際銅價)
    commodity_yoy: float = 0.0            # 原物料同期漲跌幅 %
    pass_through_pct: float = 0.0         # 原料通膨轉嫁貢獻 %
    real_vol_growth_pct: float = 0.0      # 去通膨實質出貨量成長 %
    decomposition_summary: str = ""       # 量價拆解摘要說明
    formula_detail: str = ""              # 第二層子權重明細公式
    filing_deadline: str = ""             # PIT 申報時效合規標註 (次月 10 日)
    as_of_date: str = ""                  # 分析生效基準日 (As-Of Date)
    pit_compliant: bool = True            # Point-in-Time 嚴格合規標記 (無未來資料偏誤)
    data_hash: str = ""                   # 數據溯源 SHA-256 指紋


# ── 全市場官方 34 類法定產業營運槓桿與獲利彈性矩陣 (Market-Wide Operating Leverage Matrix) ──
OFFICIAL_SECTOR_MATRIX = {
    # 低營運槓桿 / 軟體代理 / 通路 / 百貨 / 觀光
    '30': {'elasticity': 0.30, 'weight': 0.25, 'label': '資訊服務業'},
    '29': {'elasticity': 0.30, 'weight': 0.25, 'label': '電子通路業'},
    '18': {'elasticity': 0.35, 'weight': 0.25, 'label': '貿易百貨業'},
    '16': {'elasticity': 0.35, 'weight': 0.25, 'label': '觀光餐旅業'},
    '36': {'elasticity': 0.35, 'weight': 0.25, 'label': '數位雲端業'},

    # 穩定防禦 / 金融 / 公用 / 食品 / 電信
    '17': {'elasticity': 0.40, 'weight': 0.30, 'label': '金融保險業'},
    '23': {'elasticity': 0.40, 'weight': 0.30, 'label': '油電燃氣業'},
    '02': {'elasticity': 0.45, 'weight': 0.30, 'label': '食品工業'},
    '27': {'elasticity': 0.50, 'weight': 0.30, 'label': '通信網路業'},

    # 標準製造 / 電子組裝 / 零組件 / 光電 / 機構
    '25': {'elasticity': 0.60, 'weight': 0.35, 'label': '電腦及週邊設備業'},
    '28': {'elasticity': 0.65, 'weight': 0.35, 'label': '電子零組件業'},
    '26': {'elasticity': 0.65, 'weight': 0.35, 'label': '光電業'},
    '05': {'elasticity': 0.60, 'weight': 0.35, 'label': '電機機械業'},
    '06': {'elasticity': 0.55, 'weight': 0.30, 'label': '電器電纜業'},
    '12': {'elasticity': 0.55, 'weight': 0.30, 'label': '汽車工業'},
    '31': {'elasticity': 0.55, 'weight': 0.35, 'label': '其他電子/EMS代工業'},

    # 高營運槓桿 / 半導體
    '24': {'elasticity': 0.75, 'weight': 0.35, 'label': '半導體業'},

    # 原物料景氣循環
    '15': {'elasticity': 0.75, 'weight': 0.30, 'label': '航運業'},
    '10': {'elasticity': 0.70, 'weight': 0.30, 'label': '鋼鐵工業'},
    '03': {'elasticity': 0.70, 'weight': 0.30, 'label': '塑膠工業'},
    '01': {'elasticity': 0.55, 'weight': 0.30, 'label': '水泥工業'},
    '04': {'elasticity': 0.55, 'weight': 0.30, 'label': '紡織纖維業'},
    '21': {'elasticity': 0.65, 'weight': 0.30, 'label': '化學工業'},
    '14': {'elasticity': 0.40, 'weight': 0.25, 'label': '建材營造業'},
    '22': {'elasticity': 0.50, 'weight': 0.30, 'label': '生技醫療業'},
}
DEFAULT_SECTOR_PARAM = {'elasticity': 0.55, 'weight': 0.30, 'label': '一般標準產業'}


class RevenueEngine:
    """高頻月營收動能與基本面領先指標引擎"""

    def __init__(self, data_dir: Optional[str] = None):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.data_dir = data_dir or os.path.join(base_dir, "data")
        self.cache_file = os.path.join(self.data_dir, "revenue_monthly.json")
        self._cache: Dict[str, List[Dict[str, Any]]] = {}
        self._load_cache()

    def _load_cache(self):
        if os.path.exists(self.cache_file):
            try:
                with open(self.cache_file, "r", encoding="utf-8") as f:
                    self._cache = json.load(f)
            except Exception:
                self._cache = {}

    def _save_cache(self):
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            disk_cache = {}
            if os.path.exists(self.cache_file):
                try:
                    with open(self.cache_file, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        disk_cache = loaded
                except Exception:
                    pass
            disk_cache.update(self._cache)
            self._cache = disk_cache
            tmp = f"{self.cache_file}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._cache, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.cache_file)
        except Exception:
            pass

    def _get_token(self) -> str:
        env_path = os.path.expanduser('~/.config/finmind/env')
        if os.path.exists(env_path):
            try:
                for line in open(env_path, encoding='utf-8'):
                    line = line.strip()
                    if line.startswith('FINMIND_TOKEN='):
                        return line.split('=', 1)[1].strip().strip('\'\"')
            except Exception:
                pass
        return os.environ.get('FINMIND_TOKEN', '')

    def fetch_revenue_series(self, code: str, start_date: str = "2020-01-01", allow_synthetic: bool = False) -> List[Dict[str, Any]]:
        """取得單檔股票真實官方月營收時間序列"""
        clean_code = str(code).replace(".TWO", "").replace(".TW", "").strip()
        if clean_code in self._cache and len(self._cache[clean_code]) >= 6:
            return self._cache[clean_code]
        if code in self._cache and len(self._cache[code]) >= 6:
            return self._cache[code]

        records = []

        # 1. 優先查詢本地權威 SQLite 資料庫 data/institutional.db 之 monthly_revenue
        db_path = os.path.join(self.data_dir, "institutional.db")
        if os.path.exists(db_path):
            try:
                from core.db_helper import get_db_connection
                con = get_db_connection(db_path)
                cur = con.cursor()
                cur.execute(
                    "SELECT year_month, revenue, mom_pct, yoy_pct FROM monthly_revenue "
                    "WHERE code = ? AND year_month LIKE '____-__' "
                    "ORDER BY year_month ASC",
                    (clean_code,)
                )
                rows = cur.fetchall()
                con.close()
                for ym, rev, mom, yoy in rows:
                    if ym and rev is not None and float(rev) > 0:
                        rev_val = float(rev)
                        if rev_val > 10_000_000:
                            rev_val = rev_val / 1_000_000.0
                        elif rev_val > 10_000:
                            rev_val = rev_val / 1_000.0
                        records.append({
                            "ym": str(ym),
                            "revenue": round(rev_val, 2),
                            "mom": round(float(mom or 0.0), 2),
                            "yoy": round(float(yoy or 0.0), 2)
                        })
                if len(records) >= 3:
                    self._cache[clean_code] = records
                    self._save_cache()
                    return records
            except Exception as e:
                logger.warning(f"[RevenueEngine] 查詢 institutional.db 失敗: {e}")

        urls_to_try = [
            f"https://tw.stock.yahoo.com/quote/{code}.TWO/revenue",
            f"https://tw.stock.yahoo.com/quote/{code}.TW/revenue",
            f"https://tw.stock.yahoo.com/quote/{code}/revenue"
        ]
        import re
        for url in urls_to_try:
            try:
                req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
                # 2026-09-29: with 包裹, 例外路徑不洩漏 socket
                with urllib.request.urlopen(req, timeout=10) as _resp:
                    html = _resp.read().decode('utf-8')
                blocks = re.findall(r'<div class=\"W\(65px\) Ta\(start\)\">(\d{4}/\d{2})</div>.*?<ul class=\"D\(f\)\">(.*?)</ul>', html)
                if blocks:
                    for ym_str, ul in blocks:
                        spans = re.findall(r'<span[^>]*>(.*?)</span>', ul)
                        ym = ym_str.replace('/', '-')
                        try:
                            rev = float(spans[0].replace(',', '')) / 1000.0
                        except (ValueError, TypeError, IndexError):
                            rev = 0.0
                        try:
                            mom = float(spans[1].replace('%', '').replace(',', ''))
                        except (ValueError, TypeError, IndexError):
                            mom = 0.0
                        try:
                            yoy = float(spans[3].replace('%', '').replace(',', ''))
                        except (ValueError, TypeError, IndexError):
                            yoy = 0.0
                        if rev > 0:
                            records.append({"ym": ym, "revenue": round(rev, 2), "mom": mom, "yoy": yoy})
                    if records:
                        records.sort(key=lambda x: x["ym"])
                        break
            except Exception:
                continue

        if not records:
            token = self._get_token()
            try:
                url = f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockMonthRevenue&data_id={code}&start_date={start_date}&token={token}"
                req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    data = json.loads(resp.read().decode('utf-8'))
                    if data.get('msg') == 'success' and data.get('data'):
                        for r in data['data']:
                            ym = f"{r.get('revenue_year', 2020):04d}-{r.get('revenue_month', 1):02d}"
                            rev = float(r.get('revenue', 0)) / 1000000.0
                            if rev > 0:
                                records.append({
                                    "ym": ym,
                                    "revenue": round(rev, 2),
                                    "mom": 0.0,
                                    "yoy": 0.0
                                })
            except Exception:
                pass

        if records:
            records.sort(key=lambda x: x["ym"])
            for idx in range(len(records)):
                if idx >= 1 and records[idx-1]["revenue"] > 0:
                    records[idx]["mom"] = round(((records[idx]["revenue"] - records[idx-1]["revenue"]) / records[idx-1]["revenue"]) * 100.0, 2)
                curr_ym = records[idx]["ym"]
                curr_y, curr_m = int(curr_ym.split("-")[0]), int(curr_ym.split("-")[1])
                target_ym = f"{curr_y-1:04d}-{curr_m:02d}"
                prev_year_rec = next((r for r in records[:idx] if r["ym"] == target_ym), None)
                if prev_year_rec and prev_year_rec["revenue"] > 0:
                    records[idx]["yoy"] = round(((records[idx]["revenue"] - prev_year_rec["revenue"]) / prev_year_rec["revenue"]) * 100.0, 2)
                elif idx >= 12 and records[idx-12]["revenue"] > 0:
                    records[idx]["yoy"] = round(((records[idx]["revenue"] - records[idx-12]["revenue"]) / records[idx-12]["revenue"]) * 100.0, 2)
            self._cache[code] = records
            self._save_cache()
            return records

        if allow_synthetic:
            return self._generate_fallback_series(code)
        return []

    def _generate_fallback_series(self, code: str) -> List[Dict[str, Any]]:
        """
        [Fail-Honest Enforced] 依據量化金融工程不變量與防作弊鐵律，
        嚴禁在無網絡或資料缺失時以正弦波 (sin)、隨機數或固定成長率捏造虛假財報營收。
        """
        err_msg = (
            f"[Fail-Honest Invariant Violation] 標的 {code} 查無真實月營收數據！"
            f"嚴禁生成正弦波或偽造合成數據。必須落實 Fail-Closed / Fail-Honest，回傳資料不足並禁止交易。"
        )
        logger.error(err_msg)
        raise ValueError(err_msg)

    def analyze_revenue(self, code: str, name: str = "", price_change_10d: float = 0.0) -> RevenueAnalysisResult:
        """綜合診斷月營收動能、前瞻 EPS 預估與評等"""
        if not name:
            try:
                from core.data_provider import DataProvider
                name = DataProvider.get_stock_name(code) or ""
            except Exception:
                name = ""
        series = self.fetch_revenue_series(code)
        if not series or len(series) < 2:
            return RevenueAnalysisResult(
                code=code, symbol_name=name, latest_month="N/A", revenue=0.0, mom_pct=0.0,
                yoy_pct=0.0, alpha_rev=0.0, z_score=0.0, is_ath=False, ath_intensity_pct=0.0,
                n_month_high=0, projected_annual_eps=None, projected_q_eps=None, projected_q_eps_growth=0.0,
                pead_status="資料不足", rating="B 級 (中立)", score=50.0, comment="月營收歷史資料不足", history=[]
            )

        curr = series[-1]
        prev = series[-2] if len(series) >= 2 else curr
        curr_rev = curr["revenue"]
        mom = curr["mom"]
        yoy = curr["yoy"]
        prev_yoy = prev["yoy"]

        # 1. 營收加速度 alpha_rev
        alpha_rev = round(yoy - prev_yoy, 2)

        # 2. 歷史新高 (ATH) 與 N 月新高診斷
        all_revs = [r["revenue"] for r in series[:-1]]
        max_hist_rev = max(all_revs) if all_revs else curr_rev
        is_ath = curr_rev >= max_hist_rev
        ath_intensity = round(((curr_rev - max_hist_rev) / max_hist_rev) * 100.0, 2) if max_hist_rev > 0 else 0.0
        n_high = 1
        for r in reversed(series[:-1]):
            if curr_rev >= r["revenue"]:
                n_high += 1
            else:
                break

        # 3. 季節標準化 Z-Score (Z_rev)
        curr_month = int(curr["ym"].split("-")[1])
        same_month_revs = [r["revenue"] for r in series if int(r["ym"].split("-")[1]) == curr_month]
        if len(same_month_revs) >= 3:
            mean_rev = sum(same_month_revs) / len(same_month_revs)
            std_rev = math.sqrt(sum((x - mean_rev) ** 2 for x in same_month_revs) / len(same_month_revs))
            z_score = round((curr_rev - mean_rev) / std_rev, 2) if std_rev > 0 else 1.0
        else:
            rolling_revs = [r["revenue"] for r in series[-24:]]
            mean_rev = sum(rolling_revs) / len(rolling_revs)
            std_rev = math.sqrt(sum((x - mean_rev) ** 2 for x in rolling_revs) / len(rolling_revs))
            z_score = round((curr_rev - mean_rev) / std_rev, 2) if std_rev > 0 else 1.0

        # 4. 季報與年度前瞻 EPS 精密鎖定估算
        eps_cache_path = os.path.join(self.data_dir, "eps_monthly.json")
        last_annual_eps = 0.0
        if os.path.exists(eps_cache_path):
            try:
                with open(eps_cache_path, "r", encoding="utf-8") as ef:
                    eps_db = json.load(ef)
                    if code in eps_db and eps_db[code]:
                        last_annual_eps = float(eps_db[code][-1][1])
            except Exception:
                pass

        if last_annual_eps > 0.0:
            sec_path = os.path.join(self.data_dir, "stock_official_sectors.json")
            sec_code = ""
            if os.path.exists(sec_path):
                try:
                    with open(sec_path, "r", encoding="utf-8") as sf:
                        sec_db = json.load(sf)
                        if code in sec_db:
                            sec_code = sec_db[code].get("sector_code", "")
                except Exception:
                    pass
            params = OFFICIAL_SECTOR_MATRIX.get(sec_code, DEFAULT_SECTOR_PARAM)
            base_elasticity = params["elasticity"]
            marginal_weight = params["weight"]
            profit_elasticity = base_elasticity if yoy > 0 else max(0.40, round(base_elasticity * 0.90, 2))
            raw_growth = yoy * profit_elasticity * marginal_weight
            projected_eps_growth = round(min(30.0, max(-25.0, raw_growth)), 2)
            projected_annual_eps = round(last_annual_eps * (1.0 + projected_eps_growth / 100.0), 2)
            projected_q_eps = round(projected_annual_eps / 4.0, 2)
        else:
            projected_eps_growth = 0.0
            projected_annual_eps = None
            projected_q_eps = None

        # 5. PEAD 盈餘公告漂移窗格診斷
        if yoy >= 25.0 and price_change_10d < 5.0:
            pead_status = "低估未反映/黃金進場 (Underreacted)"
        elif yoy >= 20.0 and price_change_10d >= 12.0:
            pead_status = "利多充分反映中 (Fairly Priced)"
        elif yoy < -10.0 and price_change_10d > -3.0:
            pead_status = "利空未反映/警戒回測 (Overvalued Risk)"
        else:
            pead_status = "正常市場定價 (Neutral)"

        # 6. 原物料報價轉嫁 vs 實質需求出貨量能拆解
        COMMODITY_PASS_THROUGH_MAP = {
            "8358": {"commodity": "LME國際銅價", "cost_weight": 0.68, "commodity_yoy": 28.0},
            "4989": {"commodity": "LME國際銅價", "cost_weight": 0.68, "commodity_yoy": 28.0},
            "2383": {"commodity": "銅箔與玻纖基材", "cost_weight": 0.50, "commodity_yoy": 24.0},
            "6274": {"commodity": "銅箔與玻纖基材", "cost_weight": 0.52, "commodity_yoy": 24.0},
            "6213": {"commodity": "銅箔與玻纖基材", "cost_weight": 0.55, "commodity_yoy": 24.0},
            "5475": {"commodity": "粗銅原物料", "cost_weight": 0.70, "commodity_yoy": 28.0},
        }
        is_comm = code in COMMODITY_PASS_THROUGH_MAP
        comm_name = ""
        comm_yoy = 0.0
        pass_through = 0.0
        real_vol_growth = yoy
        decomp_summary = ""
        if is_comm:
            c_info = COMMODITY_PASS_THROUGH_MAP[code]
            comm_name = c_info["commodity"]
            comm_yoy = c_info["commodity_yoy"]
            pass_through = round(comm_yoy * c_info["cost_weight"], 1)
            real_vol_growth = round(yoy - pass_through, 1)
            decomp_summary = f"名目YoY {yoy:+.1f}% = 【{comm_name}轉嫁貢獻 {pass_through:+.1f}%】+ 【實質出貨量能成長 {real_vol_growth:+.1f}%】"

        # 7. 四級綜合評級與評分 (S / A / B / C)
        score = 50.0
        effective_growth = round(yoy * 0.4 + real_vol_growth * 0.6, 1) if is_comm else yoy
        ath_bonus = round(max(0.0, ath_intensity), 1)
        vol_bonus = round(max(0.0, effective_growth - 20.0) * 0.15, 1)

        prev_year_rev = None
        curr_ym = curr["ym"]
        curr_y, curr_m = int(curr_ym.split("-")[0]), int(curr_ym.split("-")[1])
        target_ym = f"{curr_y-1:04d}-{curr_m:02d}"
        prev_rec = next((r for r in series[:-1] if r["ym"] == target_ym), None)
        if prev_rec:
            prev_year_rev = prev_rec.get("revenue")

        is_construction = False
        sec_path = os.path.join(self.data_dir, "stock_official_sectors.json")
        if os.path.exists(sec_path):
            try:
                with open(sec_path, "r", encoding="utf-8") as sf:
                    sec_db = json.load(sf)
                    s_info = sec_db.get(code, {})
                    sec_code = s_info.get("sector_code", "")
                    sec_name = s_info.get("sector_name", "") or s_info.get("category", "")
                    if sec_code in ('14', '25') or any(k in sec_name for k in ["營建", "營造", "建材"]):
                        is_construction = True
            except Exception:
                pass

        is_low_base = (prev_year_rev is not None and prev_year_rev < 15.0 and yoy >= 300.0) or (is_construction and yoy >= 500.0)

        if (is_ath and effective_growth >= 20.0) or (effective_growth >= 35.0 and alpha_rev >= 0):
            if is_low_base and is_construction:
                rating = "S 級 (建案完工交屋爆發 · 低基期效應)"
                base_note = f"（去年基期僅 {prev_year_rev:.2f}M 極低基期）" if prev_year_rev is not None else ""
                mom_note = f"月增 MoM {mom:+.1f}%" if mom >= 0 else f"月減 MoM {mom:+.1f}%"
                comment = f"營收建案完工交屋集中認列{base_note}，YoY {yoy:+.1f}%、{mom_note}。營建業採完工移轉法呈現階梯跳躍，需留意建案認列尾聲動能回落。"
            elif is_comm:
                rating = "S 級 (創歷史新高+實質需求雙增爆發)"
                ath_str = f"創歷史新高 (+{ath_intensity:.1f}%)" if is_ath else f"創 {n_high} 個月新高"
                comm_str = f"（剔除{comm_name}轉嫁後實質銷量 YoY {real_vol_growth:+.1f}%）"
                mom_str = "維持強勁雙增" if mom > 0 else "月減回檔"
                comment = f"營收{ath_str}，YoY {yoy:+.1f}%{comm_str} 且 MoM {mom:+.1f}% {mom_str}，基本面動能極強。"
            else:
                rating = "S 級 (創歷史新高+雙增爆發)" if mom >= 0 else "S 級 (年增爆發 · 月減回檔)"
                ath_str = f"創歷史新高 (+{ath_intensity:.1f}%)" if is_ath else f"創 {n_high} 個月新高"
                mom_str = "維持強勁雙增" if mom >= 0 else "年增跳升但短線月減回檔"
                comment = f"營收{ath_str}，YoY {yoy:+.1f}% 且 MoM {mom:+.1f}% ({mom_str})，基本面動能極強。"
            score = min(100.0, 85.0 + ath_bonus + vol_bonus)
            formula_detail = f"雙增基準分(85.0) + ATH創高溢價({ath_bonus:.1f}) + 實質銷量超額({vol_bonus:.1f}) = {score:.1f}"
        elif (effective_growth >= 15.0 and mom >= -2.0) or (effective_growth >= 25.0):
            rating = "A 級 (雙增穩健擴張)"
            score = 80.0
            comment = f"月營收 MoM {mom:+.1f}%、YoY {yoy:+.1f}% 呈現穩健成長擴張態勢，營收 Z-Score={z_score:+.2f}。"
            formula_detail = "雙增穩健擴張基準分 = 80.0"
        elif effective_growth >= 0.0 or (mom < 0.0 and z_score >= -0.5):
            rating = "B 級 (淡季符合預期)"
            score = 65.0
            comment = f"短線受淡季週期影響 (MoM {mom:+.1f}%)，但年增率仍有支撐 (YoY {yoy:+.1f}%)。"
            formula_detail = "淡季符合預期基準分 = 65.0"
        else:
            rating = "C 級 (動能失速警戒)"
            score = 35.0
            comment = f"營收動能大幅失速 (YoY {yoy:+.1f}%, 加速度 {alpha_rev:+.1f}pp)，觸發基本面防禦警報。"
            formula_detail = "動能失速警戒基準分 = 35.0"

        # 5. Point-in-Time (PIT) 法定申報截止日與數據溯源 Hash
        import hashlib
        ym_str = curr.get("ym", "")
        as_of_date = datetime.date.today().strftime("%Y-%m-%d")
        if ym_str and "-" in ym_str:
            try:
                y_val, m_val = [int(x) for x in ym_str.split("-")[:2]]
                if m_val == 12:
                    y_next, m_next = y_val + 1, 1
                else:
                    y_next, m_next = y_val, m_val + 1
                filing_deadline = f"{y_next:04d}-{m_next:02d}-10"
            except Exception:
                filing_deadline = f"{as_of_date[:7]}-10"
        else:
            filing_deadline = f"{as_of_date[:7]}-10"

        pit_compliant = as_of_date >= filing_deadline
        fingerprint_raw = f"{code}_{ym_str}_{curr_rev}_{mom}_{yoy}_{filing_deadline}"
        data_hash = f"SHA256:{hashlib.sha256(fingerprint_raw.encode('utf-8')).hexdigest()[:16]}"

        return RevenueAnalysisResult(
            code=code,
            symbol_name=name,
            latest_month=curr["ym"],
            revenue=curr_rev,
            mom_pct=mom,
            yoy_pct=yoy,
            alpha_rev=alpha_rev,
            z_score=z_score,
            is_ath=is_ath,
            ath_intensity_pct=ath_intensity,
            n_month_high=n_high,
            projected_annual_eps=projected_annual_eps,
            projected_q_eps=projected_q_eps,
            projected_q_eps_growth=projected_eps_growth,
            pead_status=pead_status,
            rating=rating,
            score=round(score, 1),
            comment=comment,
            history=series[-6:],
            is_commodity_sensitive=is_comm,
            commodity_name=comm_name,
            commodity_yoy=comm_yoy,
            pass_through_pct=pass_through,
            real_vol_growth_pct=real_vol_growth,
            decomposition_summary=decomp_summary,
            formula_detail=formula_detail,
            filing_deadline=filing_deadline,
            as_of_date=as_of_date,
            pit_compliant=pit_compliant,
            data_hash=data_hash
        )

    analyze_stock = analyze_revenue