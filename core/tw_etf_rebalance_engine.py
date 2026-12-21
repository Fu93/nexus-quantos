# -*- coding: utf-8 -*-
"""
core/tw_etf_rebalance_engine.py
Taiwan High-Dividend ETF Rebalancing, Passive Flow & Front-Running Engine
========================================================================================
依據台灣證券交易所、臺灣指數公司 (TIP) 與富時 (FTSE)、MSCI 官方編製規則：
1. 0056 (元大高股息): 富時臺灣高股息指數 (6月/12月審核, 預測未來 1 年現金殖利率前 50 檔, 單一上限 8%)
2. 00878 (國泰永續高股息): MSCI 臺灣 ESG 永續高股息 30 指數 (5月/11月審核, 0.25*近1年 + 0.75*近3年股利分數, BB 級以上 ESG)
3. 00919 (群益台灣精選高息): 臺灣精選高息指數 (5月宣告股利/12月前三季 EPS 年增率預估股利率, 日均成交額>=1億, ROE>0)
4. 00940 (元大台灣價值高息): 臺灣價值高息指數 (5月/11月審核, 市值前300大, 自由現金流收益率 FCF Yield + 殖利率 + 本益比綜合評分)
5. 被動買賣張數衝擊推導: Delta_Shares = (AUM * Delta_Weight) / Price
6. 審核前夕卡位與生效日最後一盤 (MOC 13:30 集合競價) 倒貨最優執行模型
"""

import math
from datetime import date, datetime
from typing import Dict, Any, List, Optional, Tuple


class TaiwanETFRebalanceEngine:
    """
    千億級高股息 ETF 換股預測與被動資金流向雷達
    """

    # 官方審核時間表與預估 AUM (億元新台幣)
    ETF_PROFILES = {
        "0056": {
            "name": "元大高股息",
            "index_name": "富時臺灣證券交易所臺灣高股息指數",
            "aum_ntd_billion": 350.0,
            "review_months": [6, 12],
            "constituent_count": 50,
            "single_stock_cap_pct": 8.0,
        },
        "00878": {
            "name": "國泰永續高股息",
            "index_name": "MSCI 臺灣 ESG 永續高股息精選 30 指數",
            "aum_ntd_billion": 320.0,
            "review_months": [5, 11],
            "constituent_count": 30,
            "single_stock_cap_pct": 8.0,
        },
        "00919": {
            "name": "群益台灣精選高息",
            "index_name": "臺灣精選高息指數",
            "aum_ntd_billion": 280.0,
            "review_months": [5, 12],
            "constituent_count": 30,
            "single_stock_cap_pct": 10.0,
        },
        "00940": {
            "name": "元大台灣價值高息",
            "index_name": "臺灣價值高息指數",
            "aum_ntd_billion": 170.0,
            "review_months": [5, 11],
            "constituent_count": 50,
            "single_stock_cap_pct": 8.0,
        },
    }

    @staticmethod
    def calculate_00878_dividend_score(
        yield_trailing_12m: float,
        yield_avg_3y: float
    ) -> float:
        """
        00878 (MSCI ESG 高股息) 股利分數官方權重公式:
        股利分數 = 0.25 * 近 12 個月年化股息殖利率 + 0.75 * 近 3 年平均年化股息殖利率
        """
        score = 0.25 * float(yield_trailing_12m) + 0.75 * float(yield_avg_3y)
        return round(score, 4)

    @staticmethod
    def calculate_00919_december_estimated_yield(
        last_year_dividend: float,
        nov_cutoff_price: float,
        eps_q1_q3_current_year: float,
        eps_q1_q3_prior_year: float
    ) -> Dict[str, Any]:
        """
        00919 每年 12 月審核期之「預估股利率」官方公式:
        預估股利率 = 股利率 * (1 + 累積前三季稅後純益成長率)
        其中:
          股利率 = 近 1 年現金股利 / 11 月審核截止日收盤價
          前三季 EPS 年增率 = (今年前三季 EPS - 去年前三季 EPS) / 去年前三季 EPS
        """
        if nov_cutoff_price <= 0 or eps_q1_q3_prior_year <= 0:
            return {"estimated_yield_pct": 0.0, "eps_growth_pct": 0.0, "base_yield_pct": 0.0}

        base_yield = float(last_year_dividend) / float(nov_cutoff_price)
        eps_growth = (float(eps_q1_q3_current_year) - float(eps_q1_q3_prior_year)) / float(eps_q1_q3_prior_year)
        # 成長率平滑約束 [-50%, +150%]
        effective_growth = max(-0.50, min(1.50, eps_growth))
        est_yield = base_yield * (1.0 + effective_growth)

        return {
            "base_yield_pct": round(base_yield * 100.0, 2),
            "eps_growth_pct": round(eps_growth * 100.0, 2),
            "estimated_yield_pct": round(est_yield * 100.0, 2)
        }

    @staticmethod
    def calculate_00940_fcf_yield_score(
        fcf_per_share: float,
        stock_price: float,
        dividend_yield: float,
        pe_ratio: float
    ) -> float:
        """
        00940 巴菲特自由現金流收益率綜合價值評分:
        Score = 0.50 * FCF Yield + 0.35 * Dividend Yield + 0.15 * (1 / PE)
        """
        if stock_price <= 0 or pe_ratio <= 0:
            return 0.0
        fcf_yield = float(fcf_per_share) / float(stock_price)
        pe_inv = 1.0 / max(5.0, float(pe_ratio))
        score = 0.50 * fcf_yield + 0.35 * float(dividend_yield) + 0.15 * pe_inv
        return round(score * 100.0, 3)

    @classmethod
    def estimate_passive_flow_impact(
        cls,
        etf_code: str,
        symbol: str,
        target_weight_pct: float,
        current_weight_pct: float,
        stock_price: float,
        adv_20d_shares: float,
        custom_aum_billion: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        精算被動規模買賣張數與流動性衝擊:
        Delta_Shares = (AUM * Delta_Weight) / Stock_Price
        """
        clean_etf = str(etf_code).replace(".TW", "").strip()
        prof = cls.ETF_PROFILES.get(clean_etf, cls.ETF_PROFILES["0056"])

        aum_ntd = (float(custom_aum_billion) if custom_aum_billion else prof["aum_ntd_billion"]) * 1_000_000_000.0
        delta_weight = (float(target_weight_pct) - float(current_weight_pct)) / 100.0
        px = max(1.0, float(stock_price))
        adv = max(100.0, float(adv_20d_shares))

        # 預計被動買賣金額與股數
        passive_notional_ntd = aum_ntd * delta_weight
        delta_shares = passive_notional_ntd / px
        delta_lots = delta_shares / 1000.0  # 台股張數

        # 衝擊天數比 (佔 20 日 ADV 比例)
        impact_ratio_adv = abs(delta_shares) / adv
        # 過渡期通常為 5~8 個交易日
        daily_absorption_ratio = (abs(delta_shares) / 5.0) / adv

        # 策略信號評定
        if delta_shares > 0 and impact_ratio_adv >= 3.0:
            signal = "STRONG_FRONT_RUN_BUY"
            desc = f"預計被動買盤高達 {abs(delta_lots):,.0f} 張 (達 {impact_ratio_adv:.1f} 日成交量)，具備確定性推升動能，建議提前 15~20 日卡位！"
        elif delta_shares < 0 and impact_ratio_adv >= 2.5:
            signal = "STRONG_FRONT_RUN_SHORT"
            desc = f"預計被動剔除倒貨達 {abs(delta_lots):,.0f} 張 (達 {impact_ratio_adv:.1f} 日成交量)，面臨沉重拋壓，建議提前放空或避險！"
        elif delta_shares > 0:
            signal = "MODERATE_BUY_FLOW"
            desc = f"常態被動權重調增約 {abs(delta_lots):,.0f} 張 (佔 ADV {impact_ratio_adv*100:.1f}%)"
        elif delta_shares < 0:
            signal = "MODERATE_SELL_FLOW"
            desc = f"常態被動權重調降約 {abs(delta_lots):,.0f} 張 (佔 ADV {impact_ratio_adv*100:.1f}%)"
        else:
            signal = "NEUTRAL"
            desc = "權重維持不變"

        return {
            "etf_code": clean_etf,
            "etf_name": prof["name"],
            "symbol": str(symbol),
            "stock_price": px,
            "current_weight_pct": current_weight_pct,
            "target_weight_pct": target_weight_pct,
            "delta_weight_pct": round(delta_weight * 100.0, 3),
            "passive_notional_ntd": round(passive_notional_ntd, 0),
            "delta_shares": round(delta_shares, 0),
            "delta_lots": round(delta_lots, 1),
            "impact_ratio_adv_days": round(impact_ratio_adv, 2),
            "daily_absorption_adv_pct": round(daily_absorption_ratio * 100.0, 1),
            "signal": signal,
            "action_guidance": desc,
            "exit_strategy": "於生效日當天 13:25~13:30 MOC (收盤集合競價) 伴隨被動買賣盤倒貨獲利了結"
        }

    @classmethod
    def get_upcoming_rebalance_schedule(cls, as_of_date: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        查詢當前最近即將到來的高股息 ETF 換股審核倒數時程表
        """
        ref_dt = datetime.strptime(as_of_date[:10], "%Y-%m-%d").date() if as_of_date else date.today()
        year = ref_dt.year
        curr_month = ref_dt.month

        schedules = []
        for code, prof in cls.ETF_PROFILES.items():
            for m in prof["review_months"]:
                # 審核基準日通常設在審核月中旬 (約 15~18 號)
                target_year = year if m >= curr_month else year + 1
                review_dt = date(target_year, m, 18)
                days_left = (review_dt - ref_dt).days
                if days_left >= 0:
                    schedules.append({
                        "etf_code": code,
                        "etf_name": prof["name"],
                        "index_name": prof["index_name"],
                        "aum_billion_ntd": prof["aum_ntd_billion"],
                        "review_month": f"{target_year}-{m:02d}",
                        "estimated_review_date": review_dt.strftime("%Y-%m-%d"),
                        "days_remaining": days_left,
                        "status": "IMMINENT_REVIEW" if days_left <= 30 else "UPCOMING"
                    })

        schedules.sort(key=lambda x: x["days_remaining"])
        return schedules
