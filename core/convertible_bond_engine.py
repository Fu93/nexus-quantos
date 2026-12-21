# -*- coding: utf-8 -*-
"""
core/convertible_bond_engine.py
================================================================================
台灣可轉換公司債 (Taiwan Convertible Bond, CB) 追蹤與評價套利引擎
================================================================================
量化原理與法人評價體系：
1. 轉換價值 (Parity):
   Parity = (100.0 / 轉換價格) * 標的現價
2. 轉換溢價率 (Conversion Premium %):
   Premium % = [(CB市價 - Parity) / Parity] * 100%
   - 折價 (Premium % < 0%): 存在可轉債折價套利空間 (買進CB + 融券鎖定放空現股)。
   - 溢價 (Premium % > 0%): 支付期權時間價值與下檔債底保護。
3. 純債價值底價 (Bond Floor):
   以賣回價格 (Put Price) 與賣回日 (Put Date) 為基準，依據發行公司信用評等之折現率折現。
4. 可轉債類型歸屬：
   - 股性型 (Equity-like / High Delta): 標的強勢大漲，Parity >> 100，CB 貼近股價波動。
   - 債性型 (Bond-like / Floor Protected): 標的深跌，Parity << 100，CB 緊貼票面與債底。
   - 平衡型 (Hybrid / Convexity): 攻守兼備，具備最佳非對稱凸性 (Convexity)。
5. 輸出符合機構級終端規範，零 Emoji 裝飾。
"""

import os
import sys
import json
from typing import Dict, Any, List, Optional
from datetime import datetime, date

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
CB_FILE = os.path.join(DATA_DIR, "taiwan_convertible_bonds.json")

# 台灣信用評等對應之基本無風險利率 + 信用利差 (基點 bps)
CREDIT_SPREAD_MAP = {
    "twAAA": 0.0170,  # 1.70%
    "twAA+": 0.0185,
    "twAA": 0.0195,
    "twAA-": 0.0210,
    "twA+": 0.0235,
    "twA": 0.0255,
    "twA-": 0.0280,
    "twBBB+": 0.0330,
    "twBBB": 0.0380,
    "無擔保": 0.0300
}


class ConvertibleBondEngine:
    """台灣可轉換公司債 (CB) 機構級量化追蹤與套利評價引擎"""

    def __init__(self, data_file: Optional[str] = None):
        self.data_file = data_file or CB_FILE
        self._cb_registry: List[Dict[str, Any]] = []
        self._load_registry()

    def _load_registry(self):
        if os.path.exists(self.data_file):
            try:
                with open(self.data_file, "r", encoding="utf-8") as f:
                    self._cb_registry = json.load(f)
            except Exception:
                self._cb_registry = []
        else:
            self._cb_registry = []

    def get_all_bonds(self) -> List[Dict[str, Any]]:
        return self._cb_registry

    def _get_underlying_spot_price(self, underlying_code: str) -> float:
        """動態讀取標的現貨即時或最新收盤價"""
        clean_code = str(underlying_code).replace(".TWO", "").replace(".TW", "").strip()
        try:
            from core.data_provider import DataProvider
            kline = DataProvider.get_kline(clean_code, days=5)
            if kline and len(kline.closes) > 0:
                return float(kline.closes[-1])
        except Exception:
            pass
        return 0.0

    def _resolve_cb_market_price(self, cb_code: str, parity: float, bond_floor: float, recorded_price: float) -> Optional[float]:
        """
        若已有記錄的真實 CB 市價則優先使用；若無記錄或為零，則返回 None（絕不以 max(Parity, Bond Floor) 假造市價導致折溢價率人為歸零）。
        """
        if recorded_price and recorded_price > 0:
            return round(recorded_price, 2)
        return None

    def evaluate_bond(self, cb_item: Dict[str, Any], spot_price: Optional[float] = None) -> Dict[str, Any]:
        """
        對單一可轉換公司債進行機構級評價、轉換價值、溢價率與套利指標計算
        """
        cb_code = str(cb_item.get("cb_code", "")).strip()
        cb_name = str(cb_item.get("cb_name", "")).strip()
        underlying_code = str(cb_item.get("underlying_code", "")).strip()
        underlying_name = str(cb_item.get("underlying_name", "")).strip()
        conv_price = float(cb_item.get("conversion_price") or 0.0)
        raw_cb_px = cb_item.get("cb_market_price")
        cb_mkt_price = float(raw_cb_px) if (raw_cb_px is not None and float(raw_cb_px) > 0) else 0.0
        put_price = float(cb_item.get("put_price", 100.0))
        next_put_date_str = str(cb_item.get("next_put_date", ""))
        maturity_date_str = str(cb_item.get("maturity_date", ""))
        credit_rating = str(cb_item.get("credit_rating", "twA"))
        is_secured = bool(cb_item.get("is_secured", False))
        issue_size_m = float(cb_item.get("total_issue_size_m", 0.0))

        # 1. 取得現貨價格
        if spot_price is None or spot_price <= 0:
            spot_price = self._get_underlying_spot_price(underlying_code)
            if spot_price <= 0:
                spot_price = 0.0

        # 2. 轉換價值 (Parity)
        parity = round((100.0 / conv_price) * spot_price, 2) if conv_price > 0 else 0.0

        # 3. 到期與賣回天數
        today = date.today()
        days_to_put = 365
        days_to_maturity = 1000
        if next_put_date_str:
            try:
                p_date = datetime.strptime(next_put_date_str, "%Y-%m-%d").date()
                days_to_put = max(1, (p_date - today).days)
            except Exception:
                pass
        if maturity_date_str:
            try:
                m_date = datetime.strptime(maturity_date_str, "%Y-%m-%d").date()
                days_to_maturity = max(1, (m_date - today).days)
            except Exception:
                pass

        # 4. 純債價值底價 (Bond Floor) 折現
        discount_rate = CREDIT_SPREAD_MAP.get(credit_rating, 0.0250)
        years_to_put = days_to_put / 365.25
        bond_floor = round(put_price / ((1.0 + discount_rate) ** years_to_put), 2)

        # 5. 市場報價校準與溢價率 (Premium %)
        resolved_cb_px = self._resolve_cb_market_price(cb_code, parity, bond_floor, cb_mkt_price)
        if resolved_cb_px is not None and parity > 0:
            cb_mkt_price = resolved_cb_px
            premium_pct = round(((cb_mkt_price - parity) / parity) * 100.0, 2)
            premium_diff = round(cb_mkt_price - parity, 2)
        else:
            cb_mkt_price = resolved_cb_px
            premium_pct = None
            premium_diff = None

        # 6. 每張可換現股數 (Conversion Ratio)
        shares_per_bond = round(100_000.0 / conv_price, 0) if conv_price > 0 else 0

        # 7. 屬性判定與套利機會評等
        if premium_pct is None or cb_mkt_price is None:
            category = "NO_MARKET_PRICE"
            category_label = "無即時市價"
            arbitrage_flag = False
            net_arb_pct = 0.0
        elif premium_pct <= -0.50:
            category = "DISCOUNT_ARBITRAGE"
            category_label = "折價套利機會"
            arbitrage_flag = True
            # 法人扣除摩擦成本 (借券+手續費+稅約 0.40%) 之淨套利利潤
            net_arb_pct = round(abs(premium_pct) - 0.40, 2)
        elif parity >= 130.0 and premium_pct <= 6.0:
            category = "HIGH_DELTA_EQUITY"
            category_label = "強勢股性追漲"
            arbitrage_flag = False
            net_arb_pct = 0.0
        elif parity <= 90.0 and cb_mkt_price <= 108.0:
            category = "BOND_FLOOR_DEFENSE"
            category_label = "債底防禦保本"
            arbitrage_flag = False
            net_arb_pct = 0.0
        else:
            category = "HYBRID_CONVEXITY"
            category_label = "非對稱凸性平衡"
            arbitrage_flag = False
            net_arb_pct = 0.0

        # 8. 賣回年化收益率 (Put YTM %)
        if cb_mkt_price and cb_mkt_price > 0 and years_to_put > 0:
            put_ytm = round((((put_price / cb_mkt_price) ** (1.0 / years_to_put)) - 1.0) * 100.0, 2)
        else:
            put_ytm = 0.0

        return {
            "cb_code": cb_code,
            "cb_name": cb_name,
            "underlying_code": underlying_code,
            "underlying_name": underlying_name,
            "conversion_price": conv_price,
            "cb_market_price": cb_mkt_price,
            "spot_price": round(spot_price, 2),
            "parity": parity,
            "premium_pct": premium_pct,
            "premium_diff": premium_diff,
            "bond_floor": bond_floor,
            "shares_per_bond": int(shares_per_bond),
            "next_put_date": next_put_date_str,
            "days_to_put": days_to_put,
            "maturity_date": maturity_date_str,
            "days_to_maturity": days_to_maturity,
            "credit_rating": credit_rating,
            "is_secured": is_secured,
            "category": category,
            "category_label": category_label,
            "arbitrage_flag": arbitrage_flag,
            "net_arbitrage_yield_pct": net_arb_pct,
            "put_ytm_pct": put_ytm,
            "total_issue_size_m": issue_size_m
        }

    def get_cbs_for_underlying(self, code: str) -> List[Dict[str, Any]]:
        """取得特定標的現股之所有關聯可轉換公司債評價"""
        clean_code = str(code).replace(".TWO", "").replace(".TW", "").strip()
        matched = [b for b in self._cb_registry if str(b.get("underlying_code")).strip() == clean_code]
        spot = self._get_underlying_spot_price(clean_code)
        return [self.evaluate_bond(b, spot) for b in matched]

    def get_market_cb_dashboard(self) -> Dict[str, Any]:
        """產生全市場可轉換公司債全景監控看板與套利雷達"""
        evaluated = []
        for b in self._cb_registry:
            u_code = str(b.get("underlying_code")).strip()
            spot = self._get_underlying_spot_price(u_code)
            evaluated.append(self.evaluate_bond(b, spot))

        # 排序：優先呈現有折價套利空間者，次之依流動性與凸性排序
        evaluated.sort(key=lambda x: (not x["arbitrage_flag"], x["premium_pct"]))

        arb_opportunities = [x for x in evaluated if x["arbitrage_flag"]]
        equity_like = [x for x in evaluated if x["category"] == "HIGH_DELTA_EQUITY"]
        floor_defense = [x for x in evaluated if x["category"] == "BOND_FLOOR_DEFENSE"]

        return {
            "status": "success",
            "as_of_date": datetime.now().strftime("%Y-%m-%d"),
            "total_tracked_cbs": len(evaluated),
            "arbitrage_count": len(arb_opportunities),
            "equity_like_count": len(equity_like),
            "floor_defense_count": len(floor_defense),
            "bonds": evaluated,
            "arbitrage_opportunities": arb_opportunities
        }
