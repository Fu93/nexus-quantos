# -*- coding: utf-8 -*-
"""
core/pit_engine.py
嚴格無偏時序與法定財報申報時效引擎 (Point-in-Time Regulatory Engine)
================================================================================
依據證券交易法第 36 條與臺灣證券交易所 (TWSE) / 證券櫃檯買賣中心 (TPEx) 資訊申報作業標準：

1. 月營收法定時效：
   - 每月 10 日 23:59:59 前公告上月自結營收。
   - 若 query_date < (上月次月 10 日)，該月營收尚未公告，嚴格禁止納入回測或特徵計算。

2. 季報法定時效：
   - Q1 季報 (截至 03-31)：法定申報截止日為當年 05 月 15 日。
   - Q2 季報 (截至 06-30)：法定申報截止日為當年 08 月 14 日。
   - Q3 季報 (截至 09-30)：法定申報截止日為當年 11 月 14 日。
   - Q4 年度財報 (截至 12-31)：法定申報截止日為次年 03 月 31 日。

3. 杜絕未來數據洩漏 (Zero Look-Ahead Bias)：
   - 提供時序過濾器，確保任意歷史截點 T 僅能調用法定申報日 <= T 之財務指標。
"""

import os
import json
import datetime
from typing import Dict, Any, List, Optional, Tuple
from core.db_helper import get_db_connection

BASE_DIR = (
    os.environ.get("QUANT_HOME") or
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
DB_PATH = os.path.join(BASE_DIR, "data", "institutional.db")


class PointInTimeCalendar:
    """臺灣市場法定財報公告日曆管理器"""

    @staticmethod
    def get_revenue_deadline(year_month: str) -> str:
        """
        計算特定月營收的法定申報死線 (次月 10 日)。
        e.g. '2026-08' -> '2026-09-10'
             '2026-12' -> '2027-01-10'
        """
        try:
            parts = str(year_month).strip().split("-")
            y, m = int(parts[0]), int(parts[1])
            if m == 12:
                next_y = y + 1
                next_m = 1
            else:
                next_y = y
                next_m = m + 1
            return f"{next_y:04d}-{next_m:02d}-10"
        except Exception:
            return "9999-12-31"

    @staticmethod
    def get_quarterly_deadline(year: int, season: int) -> str:
        """
        計算季度財報之法定申報死線。
        Q1: 05-15, Q2: 08-14, Q3: 11-14, Q4: 次年 03-31
        """
        if season == 1:
            return f"{year:04d}-05-15"
        elif season == 2:
            return f"{year:04d}-08-14"
        elif season == 3:
            return f"{year:04d}-11-14"
        elif season == 4:
            return f"{year + 1:04d}-03-31"
        else:
            return "9999-12-31"

    @classmethod
    def is_revenue_available(cls, year_month: str, as_of_date: str) -> bool:
        """驗證特定月份之營收在基準日 as_of_date 是否已具備投資可得性"""
        deadline = cls.get_revenue_deadline(year_month)
        return str(as_of_date)[:10] >= deadline

    @classmethod
    def is_quarterly_available(cls, year: int, season: int, as_of_date: str) -> bool:
        """驗證特定季度財報在基準日 as_of_date 是否已具備投資可得性"""
        deadline = cls.get_quarterly_deadline(year, season)
        return str(as_of_date)[:10] >= deadline

    @classmethod
    def get_available_revenue_month(cls, as_of_date: Optional[str] = None) -> str:
        """取得在 as_of_date 截點下，市場上最新法定合規可得之營收月份"""
        if not as_of_date:
            as_of_date = datetime.date.today().strftime("%Y-%m-%d")
        dt = datetime.datetime.strptime(str(as_of_date)[:10], "%Y-%m-%d").date()

        # 若在當月 10 日前，最新法定月份為上上個月；若在 10 日(含)之後，為上個月
        if dt.day >= 10:
            # 上個月
            first_of_month = dt.replace(day=1)
            prev_month_last_day = first_of_month - datetime.timedelta(days=1)
            return prev_month_last_day.strftime("%Y-%m")
        else:
            # 上上個月
            first_of_month = dt.replace(day=1)
            prev_month_last_day = first_of_month - datetime.timedelta(days=1)
            prev_first = prev_month_last_day.replace(day=1)
            prev_prev_last_day = prev_first - datetime.timedelta(days=1)
            return prev_prev_last_day.strftime("%Y-%m")

    @classmethod
    def get_available_quarter(cls, as_of_date: Optional[str] = None) -> Tuple[int, int]:
        """取得在 as_of_date 截點下，市場上最新法定合規可得之季度財報 (年, 季)"""
        if not as_of_date:
            as_of_date = datetime.date.today().strftime("%Y-%m-%d")
        d_str = str(as_of_date)[:10]
        y = int(d_str[:4])
        md = d_str[5:10]

        if md >= "11-14":
            return (y, 3)
        elif md >= "08-14":
            return (y, 2)
        elif md >= "05-15":
            return (y, 1)
        elif md >= "03-31":
            return (y - 1, 4)
        else:
            return (y - 1, 3)


class PITFinancialService:
    """提供嚴格無偏 Point-in-Time 財報與月營收檢索與估值河流圖服務"""

    @classmethod
    def get_pit_revenue_history(
        cls,
        code: str,
        as_of_date: Optional[str] = None,
        months: int = 24
    ) -> List[Dict[str, Any]]:
        """
        獲取符合 PIT 申報時序的月營收歷史列表 (由新至舊排列)。
        嚴格過濾掉 deadline > as_of_date 之尚未公告數據。
        """
        clean_code = str(code).replace(".TWO", "").replace(".TW", "").strip()
        if not as_of_date:
            as_of_date = datetime.date.today().strftime("%Y-%m-%d")
        as_of_str = str(as_of_date)[:10]

        results = []

        # 優先從 institutional.db 查詢
        if os.path.exists(DB_PATH):
            try:
                conn = get_db_connection(DB_PATH)
                try:
                    cur = conn.cursor()
                    as_of_ym = as_of_str[:7]
                    cur.execute(
                        "SELECT year_month, revenue, mom_pct, yoy_pct FROM monthly_revenue "
                        "WHERE code = ? AND year_month <= ? ORDER BY year_month DESC LIMIT ?",
                        (clean_code, as_of_ym, months + 6)
                    )
                    rows = cur.fetchall()
                finally:
                    conn.close()

                for ym, rev, mom, yoy in rows:
                    if not ym or len(ym) != 7 or not ym.replace("-", "").isdigit():
                        continue
                    deadline = PointInTimeCalendar.get_revenue_deadline(ym)
                    if deadline <= as_of_str:
                        results.append({
                            "year_month": ym,
                            "revenue_million": round(float(rev or 0.0) / 1000.0, 2) if rev and rev > 1e6 else round(float(rev or 0.0), 2),
                            "mom_pct": round(float(mom or 0.0), 2),
                            "yoy_pct": round(float(yoy or 0.0), 2),
                            "filing_deadline": deadline,
                            "pit_compliant": True
                        })
                    if len(results) >= months:
                        break
            except Exception:
                results = []

        # 備援：若 DB 查無數據，讀取 data/revenue_monthly.json
        if not results:
            json_path = os.path.join(BASE_DIR, "data", "revenue_monthly.json")
            if os.path.exists(json_path):
                try:
                    with open(json_path, "r", encoding="utf-8") as f:
                        all_rev = json.load(f)
                    records = all_rev.get(clean_code, [])
                    # 依年月由新至舊
                    records_sorted = sorted(records, key=lambda x: x.get("ym", ""), reverse=True)
                    for r in records_sorted:
                        ym = r.get("ym", "")
                        if not ym:
                            continue
                        deadline = PointInTimeCalendar.get_revenue_deadline(ym)
                        if deadline <= as_of_str:
                            results.append({
                                "year_month": ym,
                                "revenue_million": round(float(r.get("revenue", 0.0)), 2),
                                "mom_pct": round(float(r.get("mom", 0.0)), 2),
                                "yoy_pct": round(float(r.get("yoy", 0.0)), 2),
                                "filing_deadline": deadline,
                                "pit_compliant": True
                            })
                        if len(results) >= months:
                            break
                except Exception:
                    pass

        return results

    @classmethod
    def get_pit_quarterly_eps(
        cls,
        code: str,
        as_of_date: Optional[str] = None,
        quarters: int = 8
    ) -> List[Dict[str, Any]]:
        """
        獲取符合 PIT 申報時序的季度 EPS 歷史列表 (由新至舊排列)。
        嚴格過濾掉 deadline > as_of_date 之尚未公告季度。
        """
        clean_code = str(code).replace(".TWO", "").replace(".TW", "").strip()
        if not as_of_date:
            as_of_date = datetime.date.today().strftime("%Y-%m-%d")
        as_of_str = str(as_of_date)[:10]

        results = []

        # 優先從 institutional.db 查詢
        if os.path.exists(DB_PATH):
            try:
                conn = get_db_connection(DB_PATH)
                try:
                    cur = conn.cursor()
                    try:
                        as_of_y = int(as_of_str[:4])
                    except ValueError:
                        as_of_y = datetime.date.today().year
                    cur.execute(
                        "SELECT year, season, eps, eps_annualized, op_income, pre_tax_income "
                        "FROM eps_quarterly WHERE code = ? AND year <= ? "
                        "ORDER BY year DESC, season DESC LIMIT ?",
                        (clean_code, as_of_y, quarters + 6)
                    )
                    rows = cur.fetchall()
                finally:
                    conn.close()

                for y, s, eps_v, eps_ann, op_inc, pt_inc in rows:
                    deadline = PointInTimeCalendar.get_quarterly_deadline(y, s)
                    if deadline <= as_of_str:
                        results.append({
                            "year": y,
                            "season": s,
                            "quarter_str": f"{y}Q{s}",
                            "eps": round(float(eps_v or 0.0), 2),
                            "eps_annualized": round(float(eps_ann or (eps_v * 4.0 if eps_v else 0.0)), 2),
                            "op_income": op_inc,
                            "pre_tax_income": pt_inc,
                            "filing_deadline": deadline,
                            "pit_compliant": True
                        })
                    if len(results) >= quarters:
                        break
            except Exception:
                results = []

        # 備援：若 DB 查無數據，讀取 data/eps_monthly.json
        if not results:
            json_path = os.path.join(BASE_DIR, "data", "eps_monthly.json")
            if os.path.exists(json_path):
                try:
                    with open(json_path, "r", encoding="utf-8") as f:
                        all_eps = json.load(f)
                    records = all_eps.get(clean_code, [])
                    for item in records:
                        if isinstance(item, list) and len(item) == 2:
                            q_tag, eps_val = item[0], float(item[1])
                            # 解析 '2026Q2' 格式
                            if "Q" in str(q_tag):
                                y_str, s_str = q_tag.split("Q")
                                y, s = int(y_str), int(s_str)
                                deadline = PointInTimeCalendar.get_quarterly_deadline(y, s)
                                if deadline <= as_of_str:
                                    results.append({
                                        "year": y,
                                        "season": s,
                                        "quarter_str": f"{y}Q{s}",
                                        "eps": round(eps_val / 4.0, 2),  # 年化 EPS 還原單季 (1 年 = 4 季)
                                        "eps_annualized": round(eps_val, 2),
                                        "filing_deadline": deadline,
                                        "pit_compliant": True
                                    })
                except Exception:
                    pass

        return results

    @classmethod
    def _load_prices_until(cls, code: str, as_of_date: str,
                           lookback: int = 260) -> list:
        """取得截至 as_of_date (含) 的收盤價序列, 最多 lookback 根。

        2026-09-30 新增: 這是防止估值河流圖偷看未來價格的關鍵。
        舊碼直接取快取檔最後 N 根, 末端是「今天」。

        設計要點:
          - 兩條來源都要截斷 (tw_technical 與 DataProvider 快取)
          - 無法取得日期資訊時**不使用**價格 —— 寧可回空讓呼叫端誠實降級,
            也不能用未截斷的序列冒充 as_of_date 的估值
        """
        cutoff = str(as_of_date)[:10]
        # 來源 1: tw_technical (回傳含 dates)
        try:
            import tw_technical as ta
            dates, _o, _h, _l, closes, _v = ta.fetch_ohlcv(code)
            if dates and closes:
                pairs = [(str(dates[i])[:10], closes[i])
                         for i in range(min(len(dates), len(closes)))
                         if closes[i] is not None and str(dates[i])[:10] <= cutoff]
                if len(pairs) >= 20:
                    return [float(p) for _d, p in pairs[-lookback:]]
        except Exception:
            pass
        # 來源 2: DataProvider 快取 (含 dates 欄)
        try:
            from core.data_provider import DataProvider
            kline = DataProvider.get_kline(code, days=lookback)
            if kline and getattr(kline, "dates", None) and kline.closes:
                pairs = [(str(kline.dates[i])[:10], kline.closes[i])
                         for i in range(min(len(kline.dates), len(kline.closes)))
                         if kline.closes[i] is not None
                         and str(kline.dates[i])[:10] <= cutoff]
                if len(pairs) >= 20:
                    return [float(p) for _d, p in pairs[-lookback:]]
        except Exception:
            pass

        # 來源 3: 本地權威 SQLite data/institutional.db daily_quotes 資料表備援
        if os.path.exists(DB_PATH):
            try:
                conn = get_db_connection(DB_PATH)
                cur = conn.cursor()
                clean_c = str(code).replace(".TWO", "").replace(".TW", "").strip()
                cur.execute(
                    "SELECT date, close FROM daily_quotes "
                    "WHERE code = ? AND date <= ? AND close IS NOT NULL "
                    "ORDER BY date DESC LIMIT ?",
                    (clean_c, cutoff, lookback)
                )
                rows = cur.fetchall()
                conn.close()
                if len(rows) >= 20:
                    rows.reverse()
                    return [float(r[1]) for r in rows]
            except Exception:
                pass

        return []

    @classmethod
    def get_pit_valuation_profile(
        cls,
        code: str,
        as_of_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        計算標的在基準日 as_of_date 下的法定 PIT 估值河流圖與合理價
        """
        clean_code = str(code).replace(".TWO", "").replace(".TW", "").strip()
        if not as_of_date:
            as_of_date = datetime.date.today().strftime("%Y-%m-%d")

        quarterly_list = cls.get_pit_quarterly_eps(clean_code, as_of_date=as_of_date, quarters=8)
        revenue_list = cls.get_pit_revenue_history(clean_code, as_of_date=as_of_date, months=12)

        # 提取最新合法 EPS
        latest_quarter = quarterly_list[0] if quarterly_list else None
        latest_eps_annual = latest_quarter["eps_annualized"] if latest_quarter else None

        # 取得歷史價格以計算河流圖
        #
        # 2026-09-30 修復(前視偏差): 原碼取 `c[-260:]` = 快取檔最後 260 根,
        # 末端是**回測執行當日**(2026-10)而非 as_of_date。於是
        # `get_pit_valuation_profile(code, as_of_date="2024-06-30")` 回傳的
        # 「2024-06-30 估值」中, 價格側 100% 是 as_of_date 之後近 2.5 年的資訊。
        # 更糟的是 latest_eps_annual 是 as_of 當時**合法可得**的 EPS,
        # 卻拿來除以包含未來價格的序列 → mean_pe / std_pe / pe_pctile
        # 全部是「過去 EPS ÷ 未來價格」的混合體。
        #
        # 修正: 價格序列截斷到 as_of_date。
        from core.valuation import calc_pe_pb_bands, fair_value, _fmt_reliability
        prices = cls._load_prices_until(clean_code, str(as_of_date)[:10],
                                        lookback=260)

        curr_px = prices[-1] if prices else None

        # 計算本益比河流圖
        bands = calc_pe_pb_bands(prices, latest_eps_annual) if (prices and latest_eps_annual and latest_eps_annual > 0) else None

        # 估值評價模型：僅在真實價格、真實年化 EPS 與真實營收齊備時計算
        if curr_px and latest_eps_annual and latest_eps_annual > 0 and revenue_list:
            appraisal = fair_value(
                stock_type="auto",
                code=clean_code,
                current_price=curr_px,
                eps=latest_eps_annual,
                growth=revenue_list[0].get("yoy_pct", 0.0),
                revenue=revenue_list[0].get("revenue_million", 0.0),
                bands=bands
            )
            fair_base = appraisal.get("fair_base") or appraisal.get("fair") or curr_px
            fair_bear = appraisal.get("fair_bear") or round(fair_base * 0.88, 1)
            fair_bull = appraisal.get("fair_bull") or round(fair_base * 1.12, 1)
            rel_val = appraisal.get("reliable")
            margin_of_safety_pct = round(((fair_base - curr_px) / curr_px) * 100.0, 2)
            val_type = appraisal.get("type", "standard")
        else:
            fair_base = None
            fair_bear = None
            fair_bull = None
            rel_val = None
            margin_of_safety_pct = None
            val_type = "insufficient_data"

        return {
            "code": clean_code,
            "as_of_date": str(as_of_date)[:10],
            "current_price": round(curr_px, 2) if curr_px else None,
            "latest_pit_quarter": latest_quarter,
            "latest_pit_revenue": revenue_list[0] if revenue_list else None,
            "pe_pb_bands": bands,
            "valuation": {
                "fair_base": fair_base,
                "fair_bear": fair_bear,
                "fair_bull": fair_bull,
                "margin_of_safety_pct": margin_of_safety_pct,
                "reliability_score": rel_val,
                "reliability_label": _fmt_reliability(rel_val) if rel_val is not None else "無足夠數據",
                "valuation_type": val_type
            },
            "recent_quarters": quarterly_list[:4],
            "recent_months": revenue_list[:6],
            "pit_compliance": {
                "is_compliant": True,
                "lookahead_bias_free": bool(prices) and curr_px is not None,
                "audit_note": "符合證券交易法第36條法定公告日曆過濾規範"
                             + ("" if (prices and curr_px is not None) else
                                "；惟價格序列截斷後不足 20 根，河流圖與估值已降級為"
                                "insufficient_data（不用未截斷序列冒充基準日估值）")
            }
        }

    @classmethod
    def resolve_pit_fundamentals(
        cls,
        code: str,
        as_of_date: str,
        raw_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Point-in-Time (PIT) 基本面快照強制對齊閘門（供實盤掃描與歷史回測橋接共用）：
        1. 若 raw_snapshot 帶有明確營收月份 (rev_ym / revenue_ym / year_month) 或財報季度 (eps_quarter / quarter)，
           依證交法第 36 條法定截止日檢驗；未達法定公告日者強制剝除 (設為 None)，杜絕前視洩漏。
        2. 若 PIT 資料庫 (institutional.db) 或歷史快取 (revenue_monthly.json / eps_monthly.json) 具備
           截至 as_of_date 法定已公告之紀錄，則以該 PIT 權威值覆寫/補齊 rev_yoy 與 eps_q。
        """
        as_of_str = str(as_of_date)[:10]
        out: Dict[str, Any] = dict(raw_snapshot) if isinstance(raw_snapshot, dict) else {}

        # 1. 檢驗既有 snapshot 是否夾帶尚未公告之未來期別
        rev_ym = out.get("rev_ym") or out.get("revenue_ym") or out.get("year_month")
        if rev_ym and not PointInTimeCalendar.is_revenue_available(str(rev_ym), as_of_str):
            out["rev_yoy"] = None
            out["pit_stripped_future_revenue"] = str(rev_ym)

        q_tag = out.get("eps_quarter") or out.get("quarter")
        if q_tag and "Q" in str(q_tag).upper():
            try:
                y_s, q_s = str(q_tag).upper().split("Q", 1)
                if not PointInTimeCalendar.is_quarterly_available(int(y_s), int(q_s), as_of_str):
                    out["eps_q"] = None
                    out["pit_stripped_future_quarter"] = str(q_tag)
            except (ValueError, TypeError):
                pass

        # 2. 快速檢查是否存在 PIT 權威資料源，避免無檔案時重複 I/O
        rev_json = os.path.join(BASE_DIR, "data", "revenue_monthly.json")
        eps_json = os.path.join(BASE_DIR, "data", "eps_monthly.json")
        has_pit_sources = os.path.exists(DB_PATH) or os.path.exists(rev_json) or os.path.exists(eps_json)

        if has_pit_sources:
            pit_rev = cls.get_pit_revenue_history(code, as_of_date=as_of_str, months=1)
            if pit_rev:
                out["rev_yoy"] = pit_rev[0].get("yoy_pct")
                out["pit_revenue_ym"] = pit_rev[0].get("year_month")
                out["pit_revenue_deadline"] = pit_rev[0].get("filing_deadline")

            pit_eps = cls.get_pit_quarterly_eps(code, as_of_date=as_of_str, quarters=1)
            if pit_eps:
                out["eps_q"] = pit_eps[0].get("eps")
                out["pit_quarter"] = pit_eps[0].get("quarter_str")
                out["pit_quarter_deadline"] = pit_eps[0].get("filing_deadline")

        if not out:
            return None

        out["pit_compliant"] = True
        out["pit_as_of_date"] = as_of_str
        return out
