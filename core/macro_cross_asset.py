# -*- coding: utf-8 -*-
"""
core/macro_cross_asset.py
================================================================================
台版彭博終端：跨市場全球宏觀傳導與盤前跳空預警引擎 (Global Macro Spillover Engine)
================================================================================
本模組為 Nexus QuantOS 注入彭博終端級的全球宏觀洞察：
1. 全球資產雷達 (Global Cross-Asset Radar):
   - 費城半導體 (SOXX / ^SOX) 隔夜動能
   - 那斯達克 (QQQ) 科技股風險偏好
   - 美元指數 (DXY) 與 美元兌台幣 (USDTWD=X) 匯率資金流
   - 恐慌指數 (^VIX) 與 美債10年期殖利率 (^TNX)
2. 台積電 ADR 折溢價率 (TSM ADR Arbitrage Premium):
   - 公式: (TSM_USD * USDTWD / 5) vs 2330_TWD
   - 精確衡量外資隔夜定價態度與台股權王溢價空間
3. 台股早盤開盤跳空預估 (TWSE Pre-market Gap Forecast):
   - 結合台積電權重貢獻與半導體隔夜傳導，預估加權指數開盤點位與波動區間
4. 宏觀風險偏好乘數 (Global Risk-On / Risk-Off Multiplier):
   - 供部位管理與防禦閘門動態調整總資金曝險
================================================================================
"""

import os
import sys
import json
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime, timezone, timedelta

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_FILE = os.path.join(DATA_DIR, "macro_cross_asset.json")

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


@dataclass
class MacroAssetQuote:
    symbol: str
    name: str
    latest_close: float
    prev_close: float
    change_pct: float
    updated_at: str


@dataclass
class MacroRadarResult:
    timestamp: str
    risk_regime: str                     # "RISK_ON", "NEUTRAL", "RISK_OFF"
    risk_multiplier: float               # 0.5 ~ 1.25 (部位調節乘數)
    tsm_adr_price: float                 # 美元 (e.g. 175.5)
    tw_2330_price: float                 # 台幣 (e.g. 985.0)
    usdtwd_rate: float                   # 匯率 (e.g. 32.15)
    adr_equivalent_twd: float            # ADR換算台幣價
    adr_premium_pct: float               # 溢價率 % (正為溢價，負為折價)
    twse_gap_point_est: float            # 預估加權指數開盤跳空點數 (e.g. +145.0)
    twse_gap_range: Tuple[float, float]  # 預估點位區間 (low, high)
    quotes: Dict[str, Dict[str, Any]]
    commentary: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "risk_regime": self.risk_regime,
            "risk_multiplier": self.risk_multiplier,
            "tsm_adr_price": round(self.tsm_adr_price, 2),
            "tw_2330_price": round(self.tw_2330_price, 2),
            "usdtwd_rate": round(self.usdtwd_rate, 4),
            "adr_equivalent_twd": round(self.adr_equivalent_twd, 2),
            "adr_premium_pct": round(self.adr_premium_pct, 2),
            "twse_gap_point_est": round(self.twse_gap_point_est, 1),
            "twse_gap_range": [round(self.twse_gap_range[0], 1), round(self.twse_gap_range[1], 1)],
            "quotes": self.quotes,
            "commentary": self.commentary
        }


class MacroCrossAssetEngine:
    """全球跨市場宏觀傳導與盤前預測引擎"""

    TRACKED_SYMBOLS = {
        "TSM": "台積電 ADR",
        "SOXX": "費城半導體 ETF",
        "QQQ": "那斯達克 100 ETF",
        "SPY": "標普 500 ETF",
        "USDTWD=X": "美元/台幣匯率",
        "^VIX": "CBOE 恐慌指數",
        "^TNX": "美債 10年期殖利率",
        "DX-Y.NYB": "美元指數 DXY"
    }

    def __init__(self, timeout: float = 6.0):
        self.timeout = timeout

    def _fetch_quote(self, symbol: str) -> Optional[MacroAssetQuote]:
        """抓取單一美股/宏觀資產最新兩日收盤"""
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=5d"
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                d = json.load(r)
            res = d["chart"]["result"][0]
            ts = res.get("timestamp", [])
            q = res["indicators"]["quote"][0]
            closes = [x for x in q.get("close", []) if x is not None]
            if len(closes) < 2:
                return None
            c_latest = float(closes[-1])
            c_prev = float(closes[-2])
            chg = ((c_latest - c_prev) / c_prev) * 100.0 if c_prev > 0 else 0.0
            dt_str = datetime.fromtimestamp(ts[-1], timezone.utc).strftime("%Y-%m-%d")
            return MacroAssetQuote(
                symbol=symbol,
                name=self.TRACKED_SYMBOLS.get(symbol, symbol),
                latest_close=round(c_latest, 4),
                prev_close=round(c_prev, 4),
                change_pct=round(chg, 2),
                updated_at=dt_str
            )
        except Exception:
            return None

    def analyze(self, tw_2330_price: Optional[float] = None, force_refresh: bool = False) -> MacroRadarResult:
        """
        執行全球宏觀跨資產綜合診斷
        """
        # 優先檢查既有新鮮快取 (30 分鐘內有效)，避免每次重複打 8 個外部 HTTP 請求
        if not force_refresh and os.path.exists(CACHE_FILE):
            try:
                mtime = os.path.getmtime(CACHE_FILE)
                if (time.time() - mtime) < 1800:
                    with open(CACHE_FILE, "r", encoding="utf-8") as f:
                        cdata = json.load(f)
                    if cdata and cdata.get("quotes") and len(cdata["quotes"]) >= 4:
                        return MacroRadarResult(
                            timestamp=cdata.get("timestamp", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                            risk_regime=cdata.get("risk_regime", "NEUTRAL"),
                            risk_multiplier=cdata.get("risk_multiplier", 1.0),
                            tsm_adr_price=cdata.get("tsm_adr_price", 0.0),
                            tw_2330_price=tw_2330_price or cdata.get("tw_2330_price", 0.0),
                            usdtwd_rate=cdata.get("usdtwd_rate", 0.0),
                            adr_equivalent_twd=cdata.get("adr_equivalent_twd", 0.0),
                            adr_premium_pct=cdata.get("adr_premium_pct", 0.0),
                            twse_gap_point_est=cdata.get("twse_gap_point_est", 0.0),
                            twse_gap_range=tuple(cdata.get("twse_gap_range", [-35.0, 35.0])),
                            quotes=cdata.get("quotes", {}),
                            commentary=cdata.get("commentary", [])
                        )
            except Exception:
                pass

        quotes_dict: Dict[str, Dict[str, Any]] = {}
        for sym, name in self.TRACKED_SYMBOLS.items():
            q = self._fetch_quote(sym)
            if q:
                quotes_dict[sym] = {
                    "name": q.name,
                    "close": q.latest_close,
                    "prev": q.prev_close,
                    "change_pct": q.change_pct,
                    "date": q.updated_at
                }

        # 網路離線或外部服務受阻時之安全兜底
        if not quotes_dict and os.path.exists(CACHE_FILE):
            try:
                with open(CACHE_FILE, "r", encoding="utf-8") as f:
                    cdata = json.load(f)
                if cdata and cdata.get("quotes"):
                    return MacroRadarResult(
                        timestamp=cdata.get("timestamp", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                        risk_regime=cdata.get("risk_regime", "NEUTRAL"),
                        risk_multiplier=cdata.get("risk_multiplier", 1.0),
                        tsm_adr_price=cdata.get("tsm_adr_price", 0.0),
                        tw_2330_price=tw_2330_price or cdata.get("tw_2330_price", 0.0),
                        usdtwd_rate=cdata.get("usdtwd_rate", 0.0),
                        adr_equivalent_twd=cdata.get("adr_equivalent_twd", 0.0),
                        adr_premium_pct=cdata.get("adr_premium_pct", 0.0),
                        twse_gap_point_est=cdata.get("twse_gap_point_est", 0.0),
                        twse_gap_range=tuple(cdata.get("twse_gap_range", [-35.0, 35.0])),
                        quotes=cdata.get("quotes", {}),
                        commentary=cdata.get("commentary", [])
                    )
            except Exception:
                pass

        # 1. 取得台積電台股現價 (若未提供則從本地快取或 DataProvider 取得)
        if tw_2330_price is None or tw_2330_price <= 0:
            try:
                from core.data_provider import DataProvider
                k = DataProvider.get_kline("2330", days=5)
                tw_2330_price = float(k.latest_close) if k and k.latest_close else 0.0
            except Exception:
                tw_2330_price = 0.0

        # 2. 計算台積電 ADR 溢價率 (1 TSM ADR = 5 股 2330)
        tsm_q = quotes_dict.get("TSM")
        fx_q = quotes_dict.get("USDTWD=X")
        tsm_price = float(tsm_q["close"]) if tsm_q and tsm_q.get("close") else 0.0
        fx_rate = float(fx_q["close"]) if fx_q and fx_q.get("close") else 0.0

        if tsm_price > 0 and fx_rate > 0 and tw_2330_price and tw_2330_price > 0:
            adr_equiv_twd = round((tsm_price * fx_rate) / 5.0, 2)
            adr_premium_pct = round(((adr_equiv_twd - tw_2330_price) / tw_2330_price) * 100.0, 2)
        else:
            adr_equiv_twd = 0.0
            adr_premium_pct = 0.0

        # 3. 評估全市場風險偏好 (Risk Regime)
        sox_chg = quotes_dict.get("SOXX", {}).get("change_pct", 0.0)
        qqq_chg = quotes_dict.get("QQQ", {}).get("change_pct", 0.0)
        vix_lvl = quotes_dict.get("^VIX", {}).get("close", 0.0)

        # 評分體系: 半導體權重高
        macro_score = 50.0 + (sox_chg * 6.0) + (qqq_chg * 4.0)
        if vix_lvl > 0:
            if vix_lvl < 15.0:
                macro_score += 10.0
            elif vix_lvl > 22.0:
                macro_score -= 15.0
            elif vix_lvl > 28.0:
                macro_score -= 30.0

        if macro_score >= 60.0:
            risk_regime = "RISK_ON"
            risk_multiplier = 1.15
        elif macro_score <= 40.0:
            risk_regime = "RISK_OFF"
            risk_multiplier = 0.70
        else:
            risk_regime = "NEUTRAL"
            risk_multiplier = 1.00

        # 4. 預估台股加權指數早盤開盤跳空點數
        # 台積電權重約佔加權指數 36% (每漲跌 1 元約影響大盤 8.2 點)
        # 台積電隔夜傳導預估漲跌點數
        tsm_chg_pct = tsm_q.get("change_pct", 0.0) if tsm_q else 0.0
        exp_2330_delta_twd = tw_2330_price * (tsm_chg_pct / 100.0) * 0.75  # 考量折溢價吸收折減
        twse_point_from_tsmc = exp_2330_delta_twd * 8.2

        # 非台積電大盤成分股傳導 (由 QQQ / SPY 驅動)
        other_market_driver = (qqq_chg * 0.5 + sox_chg * 0.5) * 45.0
        twse_gap_est = twse_point_from_tsmc + other_market_driver

        bound1 = twse_gap_est * 0.75 - 35.0
        bound2 = twse_gap_est * 1.25 + 35.0
        gap_low = min(bound1, bound2)
        gap_high = max(bound1, bound2)

        # 5. 生成專業機構操盤手解碼
        commentary = []
        if adr_premium_pct > 15.0:
            commentary.append(f"[極強溢價] 台積電 ADR 溢價率達 +{adr_premium_pct:.1f}% (折合台幣 ${adr_equiv_twd:.1f})，外資隔夜定價極度強勢，具備顯著套利推升動能。")
        elif adr_premium_pct < 0.0:
            commentary.append(f"[警示折價] 台積電 ADR 出現折價 ({adr_premium_pct:.1f}%)，國際資金對半導體定價偏保守，早盤防開高受阻。")
        else:
            commentary.append(f"[常態溢價] 台積電 ADR 處於健康溢價區間 (+{adr_premium_pct:.1f}%)，折合台幣約 ${adr_equiv_twd:.1f} 元。")

        if sox_chg >= 1.5:
            commentary.append(f"[半導體多動能] 費半隔夜大漲 +{sox_chg:.2f}%，主流電子半導體族群盤前具備強烈群聚吸金效應。")
        elif sox_chg <= -1.5:
            commentary.append(f"[半導體承壓] 費半重挫 {sox_chg:.2f}%，科技電子鏈早盤預期面臨承壓回踩，嚴禁早盤盲目追高。")

        if vix_lvl > 22.0:
            commentary.append(f"[波動率警戒] 美股恐慌指數 VIX 升至 {vix_lvl:.1f} (高於 20 警戒線)，全球宏觀避險情緒升溫，部位建議調降至 {risk_multiplier:.2f}x。")
        else:
            commentary.append(f"[波動平穩] 恐慌指數 VIX 保持在 {vix_lvl:.1f} 低波動安康區，宏觀流動性平穩。")

        result = MacroRadarResult(
            timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            risk_regime=risk_regime,
            risk_multiplier=risk_multiplier,
            tsm_adr_price=tsm_price,
            tw_2330_price=tw_2330_price,
            usdtwd_rate=fx_rate,
            adr_equivalent_twd=adr_equiv_twd,
            adr_premium_pct=adr_premium_pct,
            twse_gap_point_est=twse_gap_est,
            twse_gap_range=(gap_low, gap_high),
            quotes=quotes_dict,
            commentary=commentary
        )

        # 持久化快取
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(result.to_dict(), f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        return result


# 全域單例與快捷入口
_MACRO_ENGINE: Optional[MacroCrossAssetEngine] = None

def get_macro_cross_asset_summary(force_refresh: bool = False) -> Dict[str, Any]:
    """快捷入口：取得全球跨市場宏觀雷達摘要資料字典"""
    global _MACRO_ENGINE
    if _MACRO_ENGINE is None:
        _MACRO_ENGINE = MacroCrossAssetEngine()
    res = _MACRO_ENGINE.analyze(force_refresh=force_refresh)
    return res.to_dict()
