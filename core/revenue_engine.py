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
import hashlib
import os
import json
import math
import re
import tempfile
import urllib.parse
import urllib.request
import logging
from typing import Dict, Any, List, Optional
from dataclasses import dataclass
from pathlib import Path

from core.paths import FROZEN_DEMO
from core.pit_engine import PointInTimeCalendar
from core.revenue_history import finite, local_history, normalize_series, prior_month, report_date

logger = logging.getLogger("revenue_engine")


@dataclass
class RevenueAnalysisResult:
    code: str
    symbol_name: str
    latest_month: str              # e.g. "2026-02"
    revenue: Optional[float]                 # 最新營收 (百萬元)
    mom_pct: Optional[float]                 # 月增率 MoM %
    yoy_pct: Optional[float]                 # 年增率 YoY %
    alpha_rev: Optional[float]               # 營收加速度 (YoY 變動百分點)
    z_score: Optional[float]                 # 季節標準化 Z-Score
    is_ath: Optional[bool]                   # 是否創歷史新高
    ath_intensity_pct: Optional[float]       # 創高幅度 % (或距離歷史高點差距)
    n_month_high: Optional[int]              # 創幾個月新高 (如 12, 24, 36 或歷史新高)
    projected_annual_eps: Optional[float]    # 前瞻全年度年化預估 EPS (元, 虧損則為 None)
    projected_q_eps: Optional[float]         # 前瞻單季預估 EPS (元, 虧損則為 None)
    projected_q_eps_growth: Optional[float]            # 預估 EPS 年增率 %
    pead_status: Optional[str]               # 價格反應 (需要可比的十日報酬)
    rating: Optional[str]                    # S 級 / A 級 / B 級 / C 級
    score: Optional[float]                   # 0 ~ 100 分
    comment: str                   # 診斷評論
    history: List[Dict[str, Any]]  # 近期月營收明細
    is_commodity_sensitive: bool = False  # 是否具原物料報價轉嫁特性
    commodity_name: str = ""              # 原物料種類 (如 LME國際銅價)
    commodity_yoy: Optional[float] = None            # 原物料同期漲跌幅 %
    pass_through_pct: Optional[float] = None         # 原料通膨轉嫁貢獻 %
    real_vol_growth_pct: Optional[float] = None      # 去通膨實質出貨量成長 %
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
        self.data_dir = data_dir or os.path.join(os.getenv("QUANT_HOME") or base_dir, "data")
        self.cache_file = os.path.join(self.data_dir, "revenue_monthly.json")

    def _save_download(self, code: str, series: list[dict]) -> None:
        """Update only this symbol. A failed read must leave the prior file intact."""
        if FROZEN_DEMO:
            return
        path = Path(self.cache_file)
        temp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if not isinstance(cache, dict):
                return
            cache[code] = series
            with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
                temp = Path(f.name)
                json.dump(cache, f, ensure_ascii=False, indent=1, allow_nan=False)
            os.replace(temp, path)
        except (OSError, ValueError) as exc:
            logger.warning("Could not update monthly revenue cache: %s", exc)
        finally:
            if temp:
                temp.unlink(missing_ok=True)

    def _get_token(self) -> str:
        env_path = Path.home() / ".config" / "finmind" / "env"
        if env_path.is_file():
            try:
                for line in env_path.read_text(encoding="utf-8").splitlines():
                    if line.strip().startswith("FINMIND_TOKEN="):
                        return line.split("=", 1)[1].strip().strip("'\"")
            except (OSError, UnicodeError):
                logger.debug("Optional financial data configuration unavailable")
        return os.environ.get("FINMIND_TOKEN", "")

    def fetch_revenue_series(
        self, code: str, start_date: str = "2020-01-01", allow_synthetic: bool = False,
    ) -> List[Dict[str, Any]]:
        """Monthly NT$ millions, including partial histories when that is all we have."""
        clean = str(code).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        local = local_history(clean, self.data_dir)
        if (local or FROZEN_DEMO or os.environ.get("QUANTOS_OFFLINE") == "1"
                or not re.fullmatch(r"[0-9]{4,6}[A-Z]?", clean)):
            return local

        records = []
        for suffix in (".TWO", ".TW", ""):
            try:
                req = urllib.request.Request(
                    f"https://tw.stock.yahoo.com/quote/{clean}{suffix}/revenue",
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                with urllib.request.urlopen(req, timeout=10) as response:
                    html = response.read().decode("utf-8")
                blocks = re.findall(r'<div class="W\(65px\) Ta\(start\)">(\d{4}/\d{2})</div>.*?<ul class="D\(f\)">(.*?)</ul>', html)
                for month, row in blocks:
                    values = [finite(v.replace(",", "").replace("%", "")) for v in re.findall(r"<span[^>]*>(.*?)</span>", row)]
                    if values and values[0] is not None:
                        records.append({
                            "ym": month.replace("/", "-"), "revenue": values[0] / 1000,
                            "mom": values[1] if len(values) > 1 else None,
                            "yoy": values[3] if len(values) > 3 else None,
                        })
                if records:
                    break
            except (OSError, ValueError):
                continue

        if not records:
            params = urllib.parse.urlencode({
                "dataset": "TaiwanStockMonthRevenue", "data_id": clean,
                "start_date": start_date, "token": self._get_token(),
            })
            try:
                req = urllib.request.Request(
                    f"https://api.finmindtrade.com/api/v4/data?{params}", headers={"User-Agent": "Mozilla/5.0"},
                )
                with urllib.request.urlopen(req, timeout=8) as response:
                    payload = json.load(response)
                if isinstance(payload, dict) and payload.get("msg") == "success":
                    for row in payload.get("data") or []:
                        if not isinstance(row, dict) or str(row.get("stock_id", clean)) != clean:
                            continue
                        revenue = finite(row.get("revenue"))
                        if revenue is not None:
                            records.append({
                                "ym": f"{row.get('revenue_year')}-{str(row.get('revenue_month')).zfill(2)}",
                                "revenue": revenue / 1_000_000,
                            })
            except (OSError, TypeError, ValueError):
                logger.debug("Monthly revenue download unavailable for %s", clean)

        series = normalize_series(records, report_date(self.data_dir))
        if series:
            self._save_download(clean, series)
            return series
        if allow_synthetic:
            return self._generate_fallback_series(clean)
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

    def analyze_revenue(
        self, code: str, name: str = "", price_change_10d: Optional[float] = None,
        *, as_of_date: Optional[str] = None,
    ) -> RevenueAnalysisResult:
        """綜合診斷月營收動能、前瞻 EPS 預估與評等"""
        if not name:
            try:
                from core.data_provider import DataProvider
                name = DataProvider.get_stock_name(code) or ""
            except Exception:
                name = ""
        as_of_date = report_date(self.data_dir, as_of_date)
        series = normalize_series(self.fetch_revenue_series(code), as_of_date)
        latest = series[-1] if series else {}
        month = latest.get("ym")
        deadline = PointInTimeCalendar.get_revenue_deadline(month) if month else ""
        result = RevenueAnalysisResult(
            code=code, symbol_name=name, latest_month=month or "N/A",
            revenue=latest.get("revenue"), mom_pct=latest.get("mom"), yoy_pct=latest.get("yoy"),
            alpha_rev=None, z_score=None, is_ath=None, ath_intensity_pct=None, n_month_high=None,
            projected_annual_eps=None, projected_q_eps=None, projected_q_eps_growth=None,
            pead_status=None, rating=None, score=None, comment="月營收歷史資料不足",
            history=series[-12:], filing_deadline=deadline, as_of_date=as_of_date,
            pit_compliant=bool(month and deadline <= as_of_date),
        )
        if not series:
            return result
        raw = json.dumps([code, deadline, series], separators=(",", ":"), sort_keys=True)
        result.data_hash = "SHA256:" + hashlib.sha256(raw.encode()).hexdigest()[:16]
        current, mom, yoy = result.revenue, result.mom_pct, result.yoy_pct

        # The filing being compared must not enter its own baseline.
        history = series[:-1]
        comparable = [r["revenue"] for r in history if r["ym"][-2:] == month[-2:]]
        if len(comparable) < 3:
            comparable = [r["revenue"] for r in history[-24:]]
        if len(comparable) >= 2:
            mean = sum(comparable) / len(comparable)
            std = math.sqrt(sum((value - mean) ** 2 for value in comparable) / len(comparable))
            if std > 0:
                result.z_score = round((current - mean) / std, 2)
        if not history or history[-1]["ym"] != prior_month(month):
            return result
        previous = history[-1]
        if yoy is not None and previous["yoy"] is not None:
            result.alpha_rev = round(yoy - previous["yoy"], 2)
        max_revenue = max(r["revenue"] for r in history)
        result.is_ath = current >= max_revenue
        if max_revenue > 0:
            result.ath_intensity_pct = round((current / max_revenue - 1) * 100, 2)
        result.n_month_high = 1
        for row in reversed(history):
            if row["ym"] != prior_month(month, result.n_month_high) or current < row["revenue"]:
                break
            result.n_month_high += 1
        if mom is None or result.alpha_rev is None:
            return result

        # Annualized EPS observations are dated. Ignore newer quarters and
        # never infer a loss, flat growth or a PEAD window from an absent input.
        eps_path = Path(self.data_dir) / "eps_monthly.json"
        sectors_path = Path(self.data_dir) / "stock_official_sectors.json"
        annual_eps = {}
        sector = {}
        if eps_path.is_file():
            try:
                eps_db = json.loads(eps_path.read_text(encoding="utf-8"))
                for item in eps_db.get(code, []):
                    if not isinstance(item, list) or len(item) != 2:
                        continue
                    label, value = str(item[0]), finite(item[1])
                    if re.fullmatch(r"\d{4}Q[1-4]", label) and value is not None:
                        cutoff = PointInTimeCalendar.get_quarterly_deadline(int(label[:4]), int(label[-1]))
                        if cutoff <= as_of_date:
                            annual_eps[label] = value
            except (AttributeError, TypeError, ValueError, OSError):
                logger.warning("Unreadable quarterly EPS history for %s", code)
        if sectors_path.is_file():
            try:
                item = json.loads(sectors_path.read_text(encoding="utf-8")).get(code)
                if isinstance(item, dict):
                    sector = item
            except (AttributeError, ValueError, OSError):
                logger.warning("Sector parameters unavailable for %s", code)
        sector_code = sector.get("sector_code", "")
        if annual_eps and (eps := annual_eps[max(annual_eps)]) > 0:
            params = OFFICIAL_SECTOR_MATRIX.get(sector_code, DEFAULT_SECTOR_PARAM)
            elasticity = params["elasticity"] if yoy > 0 else max(0.40, round(params["elasticity"] * 0.90, 2))
            growth = round(min(30.0, max(-25.0, yoy * elasticity * params["weight"])), 2)
            result.projected_q_eps_growth = growth
            result.projected_annual_eps = round(eps * (1.0 + growth / 100.0), 2)
            result.projected_q_eps = round(result.projected_annual_eps / 4.0, 2)
        change = finite(price_change_10d)
        if change is not None:
            if yoy >= 25.0 and change < 5.0:
                result.pead_status = "營收成長快於股價反應 (Underreacted)"
            elif yoy >= 20.0 and change >= 12.0:
                result.pead_status = "股價同步上升 (Price advanced)"
            elif yoy < -10.0 and change > -3.0:
                result.pead_status = "營收下滑，價格反應較小 (Revenue decline)"
            else:
                result.pead_status = "無顯著背離 (Neutral)"

        # Use reported growth only. A fixed copper price or input-cost weight
        # cannot establish actual sales volumes for a company or month.
        sector_name = sector.get("sector_name") or sector.get("category") or ""
        construction = sector_code in ("14", "25") or any(k in sector_name for k in ("營建", "營造", "建材"))
        prior = next((r for r in history if r["ym"] == prior_month(month, 12)), None)
        low_base = construction and (yoy >= 500 or (prior and prior["revenue"] < 15 and yoy >= 300))
        if (result.is_ath and yoy >= 20) or (yoy >= 35 and result.alpha_rev >= 0):
            high_bonus = max(0.0, result.ath_intensity_pct or 0.0)
            growth_bonus = round(max(0, yoy - 20) * 0.15, 1)
            result.score = min(100.0, round(85 + high_bonus + growth_bonus, 1))
            result.rating = "S 級 (留意營建業低基期)" if low_base else "S 級 (高成長)"
            result.formula_detail = f"min(100, 85 + {high_bonus:.2f} + {growth_bonus:.1f}) = {result.score:.1f}"
        elif (yoy >= 15 and mom >= -2) or yoy >= 25:
            result.rating, result.score = "A 級 (年增擴張)", 80.0
        elif yoy >= 0 or (mom < 0 and result.z_score is not None and result.z_score >= -0.5):
            result.rating, result.score = "B 級 (動能平穩)", 65.0
        else:
            result.rating, result.score = "C 級 (成長放緩)", 35.0
        if not result.formula_detail:
            result.formula_detail = f"{result.rating} = {result.score:.1f}"
        result.comment = f"{month} 月增 {mom:+.1f}%，年增 {yoy:+.1f}%，年增率較前月變化 {result.alpha_rev:+.1f} 個百分點。"
        if low_base:
            result.comment += "營建業認列時點與去年基期可能放大增幅。"
        return result

    analyze_stock = analyze_revenue