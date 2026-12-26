"""
三大法人爬蟲 (Institutional Investors Crawler)
================================================
取得三大法人個股買賣超資料：
1. 外資及陸資（Foreign investors）
2. 投信（Investment trust）
3. 自營商（Dealer，含自行買賣與避險）

資料來源：TWSE T86 報表（全市場每日三大法人買賣超）。
本模組在此基礎上提供「個股歷史」視角的查詢，依日期區間逐日抓取並過濾。

與 strategy_v4_5.py 的對應：
- 取代 data_loader.get_fundamentals_raw 的 holders 部分（FinMind
  taiwan_stock_institutional_investors），輸出可與 holders_cache.csv 相容。
- foreign_net_positive 旗標可由 foreign_net 是否 > 0 推導。

輸出欄位（fetch_all_institutional）：
    date, stock_id, stock_name,
    foreign_net, trust_net, dealer_net, dealer_hedge_net, total_net
    （單位：股數，正=買超，負=賣超）
"""

from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List

import pandas as pd

from core.market_time import market_now
from core.trading_calendar import has_calendar_coverage, is_trading_day

from .base import BaseCrawler, CrawlConfig, logger
from .twse_crawler import TWSECrawler


class InstitutionalCrawler(BaseCrawler):
    """
    三大法人（外資 / 投信 / 自營商）買賣超爬蟲。

    內部以 :class:`TWSECrawler` 抓取 T86 全市場報表，再過濾個股。
    可共用同一 session 以提升連線效率。

    使用方式::

        crawler = InstitutionalCrawler()
        df = crawler.fetch_all_institutional("2330", "2024-07-01", "2024-08-01")
        foreign = crawler.fetch_foreign_investors("2330", "2024-07-01")
    """

    def __init__(
        self,
        config: Optional[CrawlConfig] = None,
        twse_crawler: Optional[TWSECrawler] = None,
    ) -> None:
        super().__init__(config=config)
        # 複用傳入的 TWSECrawler，或建立新的（共享 config 設定）
        self._twse: TWSECrawler = twse_crawler or TWSECrawler(config=self.config)

    # ------------------------------------------------------------------
    # 公開方法 — 個股歷史
    # ------------------------------------------------------------------
    def fetch_all_institutional(
        self,
        stock_id: str,
        start_date: str,
        end_date: Optional[str] = None,
    ) -> pd.DataFrame:
        """
        取得個股三大法人每日買賣超（外資 + 投信 + 自營商）。

        依日期區間逐日抓取 T86 報表，過濾出指定股票後合併。
        非交易日（週末或國定假日）T86 不回傳資料，自動跳過。

        Args:
            stock_id: 股票代號（如 "2330"）
            start_date: 起始日期（YYYY-MM-DD）
            end_date: 結束日期（YYYY-MM-DD），預設為今天

        Returns:
            DataFrame，欄位：date, stock_id, stock_name,
            foreign_net, trust_net, dealer_net, dealer_hedge_net, total_net。
            失敗時回傳空 DataFrame。
        """
        if not stock_id:
            return pd.DataFrame()

        dates = self._iter_trading_days(start_date, end_date)
        if not dates:
            return pd.DataFrame()

        frames: List[pd.DataFrame] = []
        for date_str in dates:
            daily = self._twse.fetch_institutional_daily(date_str)
            if daily.empty:
                continue
            code = str(stock_id).strip().upper().removesuffix(".TW")
            row = daily[daily["stock_id"].astype(str) == code]
            if not row.empty:
                frames.append(row)

        if not frames:
            return pd.DataFrame()

        result = pd.concat(frames, ignore_index=True)
        result = result.drop_duplicates(subset="date").sort_values("date")
        return result.reset_index(drop=True)

    def fetch_foreign_investors(
        self,
        stock_id: str,
        start_date: str,
        end_date: Optional[str] = None,
    ) -> pd.DataFrame:
        """
        取得個股外資（及陸資）每日買賣超。

        Args:
            stock_id: 股票代號
            start_date: 起始日期（YYYY-MM-DD）
            end_date: 結束日期（YYYY-MM-DD），預設為今天

        Returns:
            DataFrame，欄位：date, stock_id, foreign_net。
            正值=買超，負值=賣超（單位：股數）。
        """
        df = self.fetch_all_institutional(stock_id, start_date, end_date)
        if df.empty:
            return pd.DataFrame()
        return df[["date", "stock_id", "foreign_net"]].reset_index(drop=True)

    def fetch_investment_trust(
        self,
        stock_id: str,
        start_date: str,
        end_date: Optional[str] = None,
    ) -> pd.DataFrame:
        """
        取得個股投信每日買賣超。

        Args:
            stock_id: 股票代號
            start_date: 起始日期（YYYY-MM-DD）
            end_date: 結束日期（YYYY-MM-DD），預設為今天

        Returns:
            DataFrame，欄位：date, stock_id, trust_net。
            正值=買超，負值=賣超（單位：股數）。
        """
        df = self.fetch_all_institutional(stock_id, start_date, end_date)
        if df.empty:
            return pd.DataFrame()
        return df[["date", "stock_id", "trust_net"]].reset_index(drop=True)

    def fetch_dealer(
        self,
        stock_id: str,
        start_date: str,
        end_date: Optional[str] = None,
    ) -> pd.DataFrame:
        """
        取得個股自營商每日買賣超（自行買賣 + 避險合計）。

        Args:
            stock_id: 股票代號
            start_date: 起始日期（YYYY-MM-DD）
            end_date: 結束日期（YYYY-MM-DD），預設為今天

        Returns:
            DataFrame，欄位：date, stock_id, dealer_net, dealer_hedge_net。
            正值=買超，負值=賣超（單位：股數）。
        """
        df = self.fetch_all_institutional(stock_id, start_date, end_date)
        if df.empty:
            return pd.DataFrame()
        return df[["date", "stock_id", "dealer_net", "dealer_hedge_net"]].reset_index(
            drop=True
        )

    # ------------------------------------------------------------------
    # 公開方法 — 全市場單日
    # ------------------------------------------------------------------
    def fetch_institutional_daily(
        self,
        date: str,
    ) -> pd.DataFrame:
        """
        取得全市場三大法人單日買賣超（委派 TWSECrawler）。

        Args:
            date: 查詢日期（YYYY-MM-DD）

        Returns:
            DataFrame，欄位同 TWSECrawler.fetch_institutional_daily。
            失敗時回傳空 DataFrame。
        """
        return self._twse.fetch_institutional_daily(date)

    # ------------------------------------------------------------------
    # 衍生指標
    # ------------------------------------------------------------------
    def calc_foreign_net_positive(
        self,
        stock_id: str,
        start_date: str,
        end_date: Optional[str] = None,
    ) -> Optional[bool]:
        """
        判斷外資在區間內是否淨買超（對應 strategy_v4_5 的 foreign_net_positive）。

        Args:
            stock_id: 股票代號
            start_date: 起始日期
            end_date: 結束日期

        Returns:
            True=外資淨買超, False=外資淨賣超, None=無資料
        """
        df = self.fetch_foreign_investors(stock_id, start_date, end_date)
        if df.empty:
            return None
        expected = self._iter_trading_days(start_date, end_date)
        if df["date"].dt.strftime("%Y-%m-%d").tolist() != expected or df["foreign_net"].isna().any():
            return None
        return bool(df["foreign_net"].sum() > 0)

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------
    @staticmethod
    def _iter_trading_days(
        start_date: str,
        end_date: Optional[str] = None,
    ) -> List[str]:
        """
        產生日期區間內的交易日（排除週末與休市日）。

        2026-10-26: 休市日由交易日曆判定（config/trading_calendar.json），
        不再只排除週末 —— 實測 2026-10-23 是週五休市，舊碼卻把它排進
        同步區間，對沒有開盤的日期發 T86 請求。日曆未覆蓋的年度退週末規則。

        Args:
            start_date: 起始日期（YYYY-MM-DD）
            end_date: 結束日期（YYYY-MM-DD），預設為今天

        Returns:
            工作日日期字串列表（YYYY-MM-DD）
        """
        try:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d")
            end_dt = (
                datetime.strptime(end_date, "%Y-%m-%d")
                if end_date
                else datetime.strptime(market_now().strftime("%Y-%m-%d"), "%Y-%m-%d")
            )
        except ValueError as exc:
            logger.error("日期格式錯誤（需 YYYY-MM-DD）: %s", exc)
            return []

        if start_dt > end_dt:
            return []

        days: List[str] = []
        current = start_dt
        while current <= end_dt:
            # 2026-10-26: 舊碼只排除週末，於是 2026-10-23（週五休市）也被列入排程，
            #   每次同步都對一個沒有開盤的日期發 T86 請求（必定空結果）。
            #   日曆不認識的年度保留舊的週末規則，避免默默丟棄歷史區間。
            day = current.date()
            keep = is_trading_day(day) if has_calendar_coverage(day) else day.weekday() < 5
            if keep:
                days.append(day.strftime("%Y-%m-%d"))
            current += timedelta(days=1)
        return days
