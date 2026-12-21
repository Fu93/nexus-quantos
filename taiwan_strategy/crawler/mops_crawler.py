"""
公開資訊觀測站爬蟲 (MOPS Crawler)
===================================
串接 MOPS（https://mops.twse.com.tw/）取得：
1. 月營收（每月營業收入彙總表）
2. 財務報表（簡明財務報表，季報/年報）

API 特性：
- 多為表單 POST（application/x-www-form-urlencoded）
- 回傳 HTML，需以 BeautifulSoup 解析表格
- 年份使用民國年（如 113 代表 2024 年）
- 季別為 01（第一季）、02（第二季/半年報）、03（第三季）、04（第四季/年報）

與 strategy_v4_5.py 的對應：
- fetch_revenue → 取代 data_loader 的 taiwan_stock_month_revenue（FinMind 來源）
- fetch_financial_report → 取代 taiwan_stock_financial_statement（FinMind 來源）
- 輸出可與 finance_cache.csv / revenue_cache.csv 相容
"""

from datetime import datetime
from typing import Optional, Dict, Any, List

import pandas as pd

from .base import BaseCrawler, CrawlConfig, logger


# ====================== MOPS 端點 ======================
#: 每月營業收入彙總表（月營收）
MOPS_REVENUE_URL: str = "https://mops.twse.com.tw/mops/web/t21sc04"

#: 簡明財務報表（季報/年報）
MOPS_FINANCIAL_URL: str = "https://mops.twse.com.tw/mops/web/t163sb01"


class MOPSCrawler(BaseCrawler):
    """
    公開資訊觀測站（MOPS）爬蟲。

    使用方式::

        crawler = MOPSCrawler()
        rev = crawler.fetch_revenue("2330", 2024, 8)
        fin = crawler.fetch_financial_report("2330", 2024, 1)
    """

    def __init__(self, config: Optional[CrawlConfig] = None) -> None:
        super().__init__(config=config)

    # ------------------------------------------------------------------
    # 公開方法
    # ------------------------------------------------------------------
    def fetch_revenue(
        self,
        stock_id: str,
        year: int,
        month: int,
    ) -> pd.DataFrame:
        """
        取得個股月營收。

        對應 MOPS t21sc04「每月營業收入彙總表」。

        Args:
            stock_id: 股票代號（如 "2330"）
            year: 西元年（如 2024），內部轉為民國年
            month: 月份（1-12）

        Returns:
            DataFrame，欄位：stock_id, year, month, revenue, revenue_prev_month,
            revenue_last_year, mom_growth, yoy_growth, cumulative_revenue,
            cumulative_revenue_last_year, cumulative_yoy_growth。
            失敗時回傳空 DataFrame。
        """
        if not stock_id or not (1 <= month <= 12):
            return pd.DataFrame()

        roc_year = self._ad_to_roc(year)
        form = self._build_form(
            co_id=str(stock_id),
            year=roc_year,
            month=f"{month:02d}",
        )
        resp = self.post(MOPS_REVENUE_URL, data=form)
        if resp is None:
            return pd.DataFrame()

        soup = self.parse_html(resp.text)
        if soup is None:
            return pd.DataFrame()

        return self._parse_revenue_table(soup, stock_id, year, month)

    def fetch_financial_report(
        self,
        stock_id: str,
        year: int,
        season: int,
    ) -> pd.DataFrame:
        """
        取得個股簡明財務報表（季報/年報）。

        對應 MOPS t163sb01「簡明財務報表」。

        Args:
            stock_id: 股票代號（如 "2330"）
            year: 西元年（如 2024），內部轉為民國年
            season: 季別（1-4），4 為年報

        Returns:
            DataFrame，欄位：stock_id, year, season, item, amount。
            item 為會計科目（如「營業收入」「每股盈餘（EPS）」等）。
            失敗時回傳空 DataFrame。
        """
        if not stock_id or not (1 <= season <= 4):
            return pd.DataFrame()

        roc_year = self._ad_to_roc(year)
        form = self._build_form(
            co_id=str(stock_id),
            year=roc_year,
            season=f"{season:02d}",
        )
        resp = self.post(MOPS_FINANCIAL_URL, data=form)
        if resp is None:
            return pd.DataFrame()

        soup = self.parse_html(resp.text)
        if soup is None:
            return pd.DataFrame()

        return self._parse_financial_table(soup, stock_id, year, season)

    # ------------------------------------------------------------------
    # 表單建構
    # ------------------------------------------------------------------
    @staticmethod
    def _build_form(
        co_id: str,
        year: Optional[str] = None,
        season: Optional[str] = None,
        month: Optional[str] = None,
    ) -> Dict[str, str]:
        """
        建構 MOPS 表單資料。

        MOPS POST 表單的固定欄位：
        - encodeURIComponent: 1（告知伺服器參數已編碼）
        - step: 1（查詢步驟）
        - firstin: 1（首次進入旗標）
        - off: 1（分頁偏移）
        - queryName: co_id（以股票代號查詢）
        - inputType: co_id（輸入類型）
        - TYPEK: all（所有市場）
        - isnew: true（取最新資料）

        Args:
            co_id: 股票代號
            year: 民國年字串（如 "113"）
            season: 季別字串（如 "01"）
            month: 月份字串（如 "08"）

        Returns:
            表單資料字典
        """
        form: Dict[str, str] = {
            "encodeURIComponent": "1",
            "step": "1",
            "firstin": "1",
            "off": "1",
            "queryName": "co_id",
            "inputType": "co_id",
            "TYPEK": "all",
            "isnew": "true",
            "co_id": co_id,
        }
        if year is not None:
            form["year"] = year
        if season is not None:
            form["season"] = season
        if month is not None:
            form["month"] = month
        return form

    # ------------------------------------------------------------------
    # 表格解析
    # ------------------------------------------------------------------
    def _parse_revenue_table(
        self,
        soup: "Any",
        stock_id: str,
        year: int,
        month: int,
    ) -> pd.DataFrame:
        """
        解析 MOPS 月營收 HTML 表格。

        t21sc04 報表典型欄位順序：
        公司代號, 公司名稱, 當月營收, 上月營收, 去年當月營收,
        月增率(%), 年增率(%), 當月累計營收, 去年累計營收, 累計年增率(%)

        MOPS 表格特性：表頭與資料列交錯，資料列的公司代號為純數字。

        Args:
            soup: BeautifulSoup 物件
            stock_id: 股票代號
            year: 西元年
            month: 月份

        Returns:
            DataFrame，失敗時回傳空 DataFrame
        """
        rows_2d = self.parse_table(soup, table_index=0)
        if not rows_2d:
            logger.info("MOPS 月營收表格為空 — stock_id=%s", stock_id)
            return pd.DataFrame()

        # 找到目標股票的資料列（第一欄為公司代號）
        target = str(stock_id)
        data_row: Optional[List[str]] = None
        for row in rows_2d:
            if len(row) >= 3 and row[0].strip() == target:
                data_row = row
                break

        if data_row is None:
            logger.info("MOPS 月營收找不到股票 %s 的資料列", stock_id)
            return pd.DataFrame()

        # 解析各欄位（清除逗號與百分號）
        def _num(idx: int) -> float:
            if idx >= len(data_row):
                return 0.0
            return MOPSCrawler._clean_number(data_row[idx])

        record = {
            "stock_id": target,
            "year": year,
            "month": month,
            "revenue": _num(2),
            "revenue_prev_month": _num(3),
            "revenue_last_year": _num(4),
            "mom_growth": _num(5),
            "yoy_growth": _num(6),
            "cumulative_revenue": _num(7),
            "cumulative_revenue_last_year": _num(8),
            "cumulative_yoy_growth": _num(9),
        }
        return pd.DataFrame([record])

    def _parse_financial_table(
        self,
        soup: "Any",
        stock_id: str,
        year: int,
        season: int,
    ) -> pd.DataFrame:
        """
        解析 MOPS 簡明財務報表 HTML 表格。

        t163sb01 報表結構：每列為一個會計科目，欄位為
        [會計項目, 本期金額, 上期金額, ...（可能多期間比較）]。

        MOPS 表格特性：表頭列包含「會計項目」字樣，資料列為各科目數值。

        Args:
            soup: BeautifulSoup 物件
            stock_id: 股票代號
            year: 西元年
            season: 季別

        Returns:
            DataFrame，欄位：stock_id, year, season, item, amount。
            失敗時回傳空 DataFrame。
        """
        rows_2d = self.parse_table(soup, table_index=0)
        if not rows_2d:
            logger.info("MOPS 財報表格為空 — stock_id=%s", stock_id)
            return pd.DataFrame()

        records: List[Dict[str, Any]] = []
        for row in rows_2d:
            # 跳過表頭列（包含「會計項目」或全為標題）
            if not row or any("會計項目" in cell or "科目" in cell for cell in row[:1]):
                continue
            # 第一欄為會計科目名稱，至少需兩欄才有數值
            if len(row) < 2:
                continue
            item_name = row[0].strip()
            if not item_name:
                continue
            # 第二欄為本期金額（最新一期）
            amount = self._clean_number(row[1])
            records.append(
                {
                    "stock_id": str(stock_id),
                    "year": year,
                    "season": season,
                    "item": item_name,
                    "amount": amount,
                }
            )

        if not records:
            logger.info("MOPS 財報無可解析資料列 — stock_id=%s", stock_id)
            return pd.DataFrame()

        return pd.DataFrame(records)

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------
    @staticmethod
    def _ad_to_roc(ad_year: int) -> str:
        """
        西元年轉民國年字串。

        Args:
            ad_year: 西元年（如 2024）

        Returns:
            民國年字串（如 "113"）
        """
        return str(ad_year - 1911)

    @staticmethod
    def _clean_number(value: Any) -> float:
        """
        清理 MOPS 數值字串並轉為 float。

        MOPS 數字特性：
        - 含千分位逗號（如 "1,234,567"）
        - 百分比帶 % 符號
        - 缺值為空白、"--" 或 "不適用"

        Args:
            value: 原始值

        Returns:
            轉換後的 float，缺值回傳 0.0
        """
        if value is None:
            return 0.0
        s = str(value).strip().replace(",", "").replace("\u3000", "")
        # 移除百分號（營收成長率），數值本身已為百分比
        s = s.replace("%", "").replace(" ", "")
        if s in ("", "--", "---", "不適用", "N/A", "NA"):
            return 0.0
        try:
            return float(s)
        except ValueError:
            return 0.0
