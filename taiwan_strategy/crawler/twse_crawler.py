"""
台灣證券交易所爬蟲 (TWSE Crawler)
===================================
串接 TWSE OpenAPI（https://www.twse.com.tw/）取得：
1. 個股日成交資訊（開高低收量）
2. 三大法人每日買賣超（全市場）
3. 融資融券餘額（個股）

API 特性：
- 回傳 JSON（response=json 參數）
- 日期格式為民國年（如 113/08/15），需轉換為西元
- 數字含千分位逗號，需清除
- stat 欄位為 "OK" 表示成功，其餘為錯誤訊息

與 strategy_v4_5.py 的對應：
- fetch_daily_price → 取代 data_loader._fetch_price_range（FinMind 來源）
- 輸出欄位與 price_cache/*.csv 相容：date, open, high, low, close, volume
"""

import re
from datetime import datetime
from typing import Optional, Dict, Any, List

import pandas as pd

from .base import BaseCrawler, CrawlConfig, logger


# ====================== TWSE OpenAPI 端點 ======================
#: 個股日成交資訊（開高低收量）
TWSE_STOCK_DAY_URL: str = "https://www.twse.com.tw/exchangeReport/STOCK_DAY"

#: 三大法人每日買賣超（全市場個股）
TWSE_T86_URL: str = "https://www.twse.com.tw/fund/T86"

#: 融資融券餘額（個股）
TWSE_MARGIN_URL: str = "https://www.twse.com.tw/exchangeReport/MI_5MARGIN"


class TWSECrawler(BaseCrawler):
    """
    台灣證券交易所（TWSE）爬蟲。

    使用方式::

        crawler = TWSECrawler()
        df = crawler.fetch_daily_price("2330", "2024-01-01", "2024-08-01")
        inst = crawler.fetch_institutional_daily("2024-08-01")
        margin = crawler.fetch_margin_trading("2330", "2024-08-01")
    """

    def __init__(self, config: Optional[CrawlConfig] = None) -> None:
        super().__init__(config=config)

    # ------------------------------------------------------------------
    # 公開方法
    # ------------------------------------------------------------------
    def fetch_daily_price(
        self,
        stock_id: str,
        start_date: str,
        end_date: Optional[str] = None,
    ) -> pd.DataFrame:
        """
        取得個股日成交資訊（開高低收量）。

        TWSE STOCK_DAY API 一次回傳一個月份，本方法會依月份分段抓取，
        合併後依日期區間過濾。

        Args:
            stock_id: 股票代號（如 "2330"）
            start_date: 起始日期（YYYY-MM-DD）
            end_date: 結束日期（YYYY-MM-DD），預設為今天

        Returns:
            DataFrame，欄位：date, stock_id, open, high, low, close, volume。
            失敗時回傳空 DataFrame。
        """
        if not stock_id:
            return pd.DataFrame()

        try:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d")
            end_dt = datetime.strptime(end_date, "%Y-%m-%d") if end_date else datetime.now()
        except ValueError as exc:
            logger.error("日期格式錯誤（需 YYYY-MM-DD）: %s", exc)
            return pd.DataFrame()

        month_list = self._iter_months(start_dt, end_dt)
        frames: List[pd.DataFrame] = []

        for year, month in month_list:
            params = {
                "response": "json",
                "date": f"{year}{month:02d}01",
                "stockNo": str(stock_id),
            }
            payload = self._fetch_json(TWSE_STOCK_DAY_URL, params)
            if payload is None:
                continue
            df = self._parse_stock_day(payload, stock_id)
            if not df.empty:
                frames.append(df)

        if not frames:
            return pd.DataFrame()

        result = pd.concat(frames, ignore_index=True)
        result = result.drop_duplicates(subset="date").sort_values("date")
        # 依日期區間過濾
        mask = (result["date"] >= pd.to_datetime(start_date)) & (
            result["date"] <= pd.to_datetime(end_dt.strftime("%Y-%m-%d"))
        )
        return result.loc[mask].reset_index(drop=True)

    def fetch_institutional_daily(
        self,
        date: str,
    ) -> pd.DataFrame:
        """
        取得三大法人每日買賣超（全市場個股）。

        對應 TWSE T86 報表，回傳各股外資、投信、自營商買賣超股數。

        Args:
            date: 查詢日期（YYYY-MM-DD）

        Returns:
            DataFrame，欄位：date, stock_id, stock_name,
            foreign_net, trust_net, dealer_net, dealer_hedge_net, total_net。
            失敗時回傳空 DataFrame。
        """
        date_str = self._to_twse_date(date)
        if date_str is None:
            return pd.DataFrame()

        params = {
            "response": "json",
            "date": date_str,
            "selectType": "ALL",
        }
        payload = self._fetch_json(TWSE_T86_URL, params)
        if payload is None:
            return pd.DataFrame()

        return self._parse_t86(payload, date)

    def fetch_margin_trading(
        self,
        stock_id: str,
        date: str,
    ) -> pd.DataFrame:
        """
        取得個股融資融券餘額。

        對應 TWSE MI_5MARGIN 報表。

        Args:
            stock_id: 股票代號
            date: 查詢日期（YYYY-MM-DD）

        Returns:
            DataFrame，欄位：date, stock_id, stock_name,
            margin_buy, margin_sell, margin_balance, margin_limit,
            short_buy, short_sell, short_balance, short_limit, note。
            失敗時回傳空 DataFrame。
        """
        if not stock_id:
            return pd.DataFrame()
        date_str = self._to_twse_date(date)
        if date_str is None:
            return pd.DataFrame()

        params = {
            "response": "json",
            "date": date_str,
            "stockNo": str(stock_id),
        }
        payload = self._fetch_json(TWSE_MARGIN_URL, params)
        if payload is None:
            return pd.DataFrame()

        return self._parse_margin(payload, stock_id, date)

    # ------------------------------------------------------------------
    # JSON 取得
    # ------------------------------------------------------------------
    def _fetch_json(
        self,
        url: str,
        params: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """
        取得 JSON 回應並做基本檢查。

        Args:
            url: API 端點
            params: 查詢參數

        Returns:
            解析後的 dict，失敗時回傳 None
        """
        resp = self.get(url, params=params)
        if resp is None:
            return None
        try:
            data = resp.json()
        except ValueError as exc:
            logger.error("JSON 解析失敗 (%s): %s", url, exc)
            return None

        # TWSE 用 stat 欄位表示狀態，"OK" 為成功
        stat = str(data.get("stat", ""))
        if stat and stat != "OK":
            # 2026-10-03 (debug): 帶上查詢參數定位失敗標的（STOCK_DAY 常見為無效代號/非交易日）
            qs = "&".join(f"{k}={v}" for k, v in params.items()) if params else ""
            logger.info("TWSE 回應非 OK（%s?%s）: %s", url, qs, stat)
            # stat 不為 OK 時通常 data 為空，仍回傳讓呼叫端判斷
        return data

    # ------------------------------------------------------------------
    # 解析方法
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_stock_day(
        payload: Dict[str, Any],
        stock_id: str,
    ) -> pd.DataFrame:
        """
        解析 STOCK_DAY 回應。

        原始欄位順序：
        日期, 成交股數, 成交金額, 開盤價, 最高價, 最低價, 收盤價, 漲跌價差, 成交筆數
        """
        rows = payload.get("data")
        if not rows:
            return pd.DataFrame()

        records: List[Dict[str, Any]] = []
        for row in rows:
            try:
                # row = [日期, 成交股數, 成交金額, 開盤, 最高, 最低, 收盤, 漲跌, 成交筆數]
                date = TWSECrawler._roc_to_ad(row[0])
                if date is None:
                    continue
                records.append(
                    {
                        "date": date,
                        "stock_id": str(stock_id),
                        "open": TWSECrawler._to_float(row[3]),
                        "max": TWSECrawler._to_float(row[4]),
                        "min": TWSECrawler._to_float(row[5]),
                        "close": TWSECrawler._to_float(row[6]),
                        "volume": TWSECrawler._to_float(row[1]),
                    }
                )
            except (IndexError, ValueError) as exc:
                logger.debug("STOCK_DAY 欄位解析失敗: %s (%s)", row, exc)
                continue

        df = pd.DataFrame(records)
        if not df.empty:
            df["date"] = pd.to_datetime(df["date"])
        return df

    @staticmethod
    def _parse_t86(
        payload: Dict[str, Any],
        date: str,
    ) -> pd.DataFrame:
        """
        解析三大法人買賣超（T86）回應。

        原始欄位順序（selectType=ALL）：
        證券代號, 議券名稱,
        外陸資買進股數, 外陸資賣出股數, 外陸資買賣超股數,
        投信買進股數, 投信賣出股數, 投信買賣超股數,
        自營商買進(自行), 自營商賣出(自行), 自營商買賣超(自行),
        自營商買進(避險), 自營商賣出(避險), 自營商買賣超(避險),
        三大法人買賣超股數
        """
        rows = payload.get("data")
        if not rows:
            return pd.DataFrame()

        date_ts = pd.to_datetime(date)
        records: List[Dict[str, Any]] = []
        for row in rows:
            try:
                records.append(
                    {
                        "date": date_ts,
                        "stock_id": str(row[0]).strip(),
                        "stock_name": str(row[1]).strip(),
                        "foreign_net": TWSECrawler._to_float(row[4]),
                        "trust_net": TWSECrawler._to_float(row[7]),
                        "dealer_net": TWSECrawler._to_float(row[10]),
                        "dealer_hedge_net": TWSECrawler._to_float(row[13]),
                        "total_net": TWSECrawler._to_float(row[14]),
                    }
                )
            except (IndexError, ValueError) as exc:
                logger.debug("T86 欄位解析失敗: %s (%s)", row, exc)
                continue

        return pd.DataFrame(records)

    @staticmethod
    def _parse_margin(
        payload: Dict[str, Any],
        stock_id: str,
        date: str,
    ) -> pd.DataFrame:
        """
        解析融資融券（MI_5MARGIN）回應。

        原始欄位順序：
        股票代號, 股票名稱,
        融資買進, 融資賣出, 融資現金償還, 融資前日餘額, 融資今日餘額, 融資限額,
        融券買進, 融券賣出, 融券現券償還, 融券前日餘額, 融券今日餘額, 融券限額,
        資券相抵額度, 註記
        """
        rows = payload.get("data")
        if not rows:
            return pd.DataFrame()

        date_ts = pd.to_datetime(date)
        records: List[Dict[str, Any]] = []
        for row in rows:
            try:
                records.append(
                    {
                        "date": date_ts,
                        "stock_id": str(stock_id),
                        "stock_name": str(row[1]).strip(),
                        "margin_buy": TWSECrawler._to_float(row[2]),
                        "margin_sell": TWSECrawler._to_float(row[3]),
                        "margin_balance": TWSECrawler._to_float(row[5]),
                        "margin_limit": TWSECrawler._to_float(row[6]),
                        "short_buy": TWSECrawler._to_float(row[7]),
                        "short_sell": TWSECrawler._to_float(row[8]),
                        "short_balance": TWSECrawler._to_float(row[11]),
                        "short_limit": TWSECrawler._to_float(row[12]),
                        "note": str(row[14]).strip() if len(row) > 14 else "",
                    }
                )
            except (IndexError, ValueError) as exc:
                logger.debug("MI_5MARGIN 欄位解析失敗: %s (%s)", row, exc)
                continue

        return pd.DataFrame(records)

    # ------------------------------------------------------------------
    # 日期 / 數值工具
    # ------------------------------------------------------------------
    @staticmethod
    def _to_twse_date(date_str: str) -> Optional[str]:
        """
        將西元日期（YYYY-MM-DD）轉為 TWSE 日期格式（YYYYMMDD）。

        Args:
            date_str: 西元日期字串

        Returns:
            YYYYMMDD 字串，格式錯誤時回傳 None
        """
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d")
            return dt.strftime("%Y%m%d")
        except ValueError as exc:
            logger.error("日期格式錯誤（需 YYYY-MM-DD）: %s", exc)
            return None

    @staticmethod
    def _roc_to_ad(roc_date: str) -> Optional[str]:
        """
        將民國年日期（如 "113/08/15"）轉為西元日期字串（YYYY-MM-DD）。

        Args:
            roc_date: 民國年日期字串

        Returns:
            YYYY-MM-DD 字串，解析失敗回傳 None
        """
        try:
            parts = re.split(r"[/\-]", str(roc_date).strip())
            if len(parts) != 3:
                return None
            roc_year = int(parts[0])
            ad_year = roc_year + 1911
            return f"{ad_year}-{int(parts[1]):02d}-{int(parts[2]):02d}"
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _to_float(value: Any) -> float:
        """
        將字串數值轉為 float，清除千分位逗號與空白。

        TWSE 數字常帶有逗號（如 "1,234,567"）與全形空白，
        並以 "--" 或 "" 表示缺值。

        Args:
            value: 原始值

        Returns:
            轉換後的 float，缺值回傳 0.0
        """
        if value is None:
            return 0.0
        s = str(value).strip().replace(",", "").replace("\u3000", "").replace(" ", "")
        if s in ("", "--", "---", "N/A"):
            return 0.0
        try:
            return float(s)
        except ValueError:
            return 0.0

    @staticmethod
    def _iter_months(start: datetime, end: datetime) -> List[tuple]:
        """
        產生 start 至 end 之間的 (西元年, 月) 列表。

        Args:
            start: 起始日期
            end: 結束日期

        Returns:
            [(year, month), ...] 列表
        """
        months: List[tuple] = []
        year, month = start.year, start.month
        while (year, month) <= (end.year, end.month):
            months.append((year, month))
            month += 1
            if month > 12:
                month = 1
                year += 1
        return months
