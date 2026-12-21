# -*- coding: utf-8 -*-
"""
core/tw_mandatory_recall_engine.py
Taiwan Equity Mandatory Short Recall & True Squeeze Engine (台股融券強制回補與逼空引擎)
========================================================================================
嚴格依據台灣證券法規與交易制度：
1. 《公司法》第165條第3項：股東常會開會前 60 日內，停止股票過戶 (Book Closure Period)。
2. 《證券商辦理有價證券買賣融資融券業務操作辦法》第76條：融券人應於停止過戶日前第六個營業日前，還券了結。
3. 融券停賣期間：融券最後回補日前 5 個營業日起暫停融券賣出。
4. 除權除息停止過戶：融券最後回補日同樣為停止過戶日前第六個營業日。
5. 信用融券 (Margin Short) vs 借券賣出 (SBL Short) 之制度非對稱性：
   - 融券有法規強制回補義務，時間到期引發剛性軋空買盤 (Squeeze)；
   - 借券賣出多為外資法人，無股東會/除權息法規回補義務 (以權益補償 Manufactured Dividends 代替)。
"""

from datetime import date, datetime, timedelta
from typing import Dict, Any, List, Optional, Tuple


def _is_trading_day(d: date) -> bool:
    """判斷是否為交易日 (調用 trading_calendar 完整日曆，支援補班與國定假日)"""
    try:
        from core.trading_calendar import is_trading_day
        return is_trading_day(d)
    except Exception:
        return d.weekday() < 5


def add_trading_days(start_date: date, n: int) -> date:
    """
    向前或向後偏移 n 個營業日 (Trading Days Offset)
    若 n > 0 往後算，n < 0 往前算
    """
    curr = start_date
    step = 1 if n >= 0 else -1
    remaining = abs(n)
    while remaining > 0:
        curr += timedelta(days=step)
        if _is_trading_day(curr):
            remaining -= 1
    return curr


class TaiwanMandatoryRecallEngine:
    """
    台股股東會與除權息融券最後回補日曆推導與逼空量化引擎
    """

    @classmethod
    def derive_agm_recall_schedule(cls, agm_date_str: str) -> Dict[str, Any]:
        """
        推導股東常會之關鍵融券回補日曆：
        - agm_date: 股東常會開會日 (D_AGM)
        - book_closure_start: 停止過戶起始日 (D_BOS = D_AGM - 60 calendar days)
        - last_recall_date: 融券最後回補日 (D_cover = D_BOS - 6 trading days)
        - halt_short_selling_date: 暫停融券賣出起始日 (D_halt = D_cover - 5 trading days)
        """
        try:
            agm_dt = datetime.strptime(str(agm_date_str).strip()[:10], "%Y-%m-%d").date()
        except Exception as e:
            raise ValueError(f"無效的股東常會日期格式: {agm_date_str} (預期 YYYY-MM-DD)") from e

        # 1. 依公司法第165條：開會前60日停止過戶 (日曆天)
        bos_dt = agm_dt - timedelta(days=60)

        # 2. 依操作辦法第76條：停止過戶日前第六個營業日前還券了結
        # 融券最後回補日 D_cover
        last_recall_dt = add_trading_days(bos_dt, -6)

        # 3. 暫停融券賣出起始日 (最後回補日前5個營業日)
        halt_short_dt = add_trading_days(last_recall_dt, -5)

        # 4. 現貨股東常會最後買進日 (過戶基準 T+2: bos_dt 往前推 2 個交易日)
        last_spot_buy_for_agm = add_trading_days(bos_dt, -2)

        return {
            "agm_date": agm_dt.strftime("%Y-%m-%d"),
            "event_type": "ANNUAL_GENERAL_MEETING",
            "book_closure_start_date": bos_dt.strftime("%Y-%m-%d"),
            "last_recall_date": last_recall_dt.strftime("%Y-%m-%d"),
            "halt_short_selling_date": halt_short_dt.strftime("%Y-%m-%d"),
            "last_spot_buy_for_voting": last_spot_buy_for_agm.strftime("%Y-%m-%d"),
            "regulatory_basis": "公司法第165條(停過60日歷天)及證券商辦理融資融券操作辦法第76條(停過前6營業日回補)"
        }

    @classmethod
    def derive_ex_dividend_recall_schedule(cls, ex_dividend_record_date_str: str) -> Dict[str, Any]:
        """
        推導除權息之關鍵融券回補日曆：
        - ex_dividend_record_date: 除權息停止過戶起始日 (D_BOS_div)
        - last_recall_date: 融券最後回補日 (D_cover = D_BOS_div - 6 trading days)
        - halt_short_selling_date: 暫停融券賣出起始日 (D_halt = D_cover - 5 trading days)
        """
        try:
            bos_dt = datetime.strptime(str(ex_dividend_record_date_str).strip()[:10], "%Y-%m-%d").date()
        except Exception as e:
            raise ValueError(f"無效的除權息停止過戶日格式: {ex_dividend_record_date_str} (預期 YYYY-MM-DD)") from e

        last_recall_dt = add_trading_days(bos_dt, -6)
        halt_short_dt = add_trading_days(last_recall_dt, -5)

        return {
            "book_closure_start_date": bos_dt.strftime("%Y-%m-%d"),
            "event_type": "EX_DIVIDEND_OR_RIGHTS",
            "last_recall_date": last_recall_dt.strftime("%Y-%m-%d"),
            "halt_short_selling_date": halt_short_dt.strftime("%Y-%m-%d"),
            "regulatory_basis": "證券商辦理融資融券操作辦法第76條(除權息停止過戶前6營業日回補)"
        }

    @classmethod
    def calculate_true_squeeze_index(
        cls,
        symbol: str,
        margin_short_balance_shares: float,
        sbl_short_balance_shares: float,
        free_float_shares: float,
        adv_20d_shares: float,
        last_recall_date_str: str,
        as_of_date_str: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        計算真實逼空指數 (True Squeeze Index) 與軋空脆弱性：
        拆解融券 (Margin Short) 與借券 (SBL) 的非對稱性，僅融券受強制回補剛性約束。
        """
        ref_dt = datetime.strptime(as_of_date_str[:10], "%Y-%m-%d").date() if as_of_date_str else date.today()
        recall_dt = datetime.strptime(last_recall_date_str[:10], "%Y-%m-%d").date()

        # 計算剩餘交易日 (Days To Cover)
        curr = ref_dt
        days_to_cover = 0
        if recall_dt >= ref_dt:
            while curr < recall_dt:
                curr += timedelta(days=1)
                if _is_trading_day(curr):
                    days_to_cover += 1
        else:
            days_to_cover = 0

        margin_short = max(0.0, float(margin_short_balance_shares))
        sbl_short = max(0.0, float(sbl_short_balance_shares))
        float_shares = max(1000.0, float(free_float_shares))
        adv = max(100.0, float(adv_20d_shares))

        # 融券佔自由流通盤比例 (%)
        margin_short_float_pct = (margin_short / float_shares) * 100.0
        # 融券需幾日 ADV 消化 (Days to Liquidate)
        margin_short_coverage_days = margin_short / adv

        # 借券賣出佔流通盤比例 (無強制回補義務)
        sbl_float_pct = (sbl_short / float_shares) * 100.0

        # 真實逼空指數 (True Squeeze Index, TSI)
        # TSI = (融券佔流通盤比率 / 每日換手率) * (1 / max(1, 剩餘回補日))
        daily_turnover_rate = adv / float_shares
        effective_days = max(1, days_to_cover)
        tsi = (margin_short / (float_shares * daily_turnover_rate)) * (10.0 / effective_days)
        tsi_score = round(min(100.0, max(0.0, tsi * 10.0)), 2)

        # 軋空階段判定
        if days_to_cover == 0:
            regime = "EXPIRED"
            desc = "已過最後回補日或已完成回補"
        elif days_to_cover <= 3 and margin_short_coverage_days >= 1.5:
            regime = "IMMINENT_SHORT_COVER_CASCADE"
            desc = f"距離最後回補僅剩 {days_to_cover} 個營業日，融券餘額高達 {margin_short_coverage_days:.1f} 日成交量，面臨極限無差別市價軋空踩踏！"
        elif days_to_cover <= 10 and margin_short_float_pct >= 5.0:
            regime = "HIGH_SQUEEZE_RISK"
            desc = f"倒數 {days_to_cover} 營業日，融券佔流通盤 {margin_short_float_pct:.1f}%，主力極易發動嘎空攻擊"
        elif days_to_cover <= 20 and margin_short_coverage_days >= 2.0:
            regime = "ACCUMULATING_SQUEEZE"
            desc = f"回補窗口倒數 {days_to_cover} 日，空單部位擁擠，逼空能量累積中"
        else:
            regime = "NORMAL"
            desc = "融券水位健康或距回補日尚遠，無逼空風險"

        return {
            "symbol": str(symbol),
            "as_of_date": ref_dt.strftime("%Y-%m-%d"),
            "last_recall_date": recall_dt.strftime("%Y-%m-%d"),
            "days_to_cover_trading_days": days_to_cover,
            "margin_short_balance_shares": margin_short,
            "sbl_short_balance_shares": sbl_short,
            "margin_short_float_pct": round(margin_short_float_pct, 2),
            "sbl_float_pct": round(sbl_float_pct, 2),
            "margin_short_coverage_days": round(margin_short_coverage_days, 2),
            "true_squeeze_index": tsi_score,
            "squeeze_regime": regime,
            "comment": desc,
            "institutional_note": "借券賣出(SBL)無股東會/除權息法規回補義務，逼空剛性買盤100%源自信用交易融券(Margin Short)"
        }
