"""
爬蟲模組 (Crawler)
===================
台股資料爬蟲，串接 TWSE（台灣證券交易所）與 MOPS（公開資訊觀測站）OpenAPI。

子模組：
- base: 爬蟲基底類別（HTTP 請求、限流、重試、User-Agent 輪替、HTML 解析）
- twse_crawler: 證交所爬蟲（日成交、三大法人、融資券）
- mops_crawler: 公開資訊觀測站爬蟲（月營收、財報）
- institutional_crawler: 三大法人個股買賣超爬蟲（外資/投信/自營商）

使用方式::

    from taiwan_strategy.crawler import TWSECrawler, MOPSCrawler

    twse = TWSECrawler()
    price = twse.fetch_daily_price("2330", "2024-01-01", "2024-08-01")

    mops = MOPSCrawler()
    revenue = mops.fetch_revenue("2330", 2024, 8)

與 strategy_v4_5.py / data_loader 的對應：
- fetch_daily_price → 取代 FinMind taiwan_stock_daily
- fetch_financial_report → 取代 FinMind taiwan_stock_financial_statement
- fetch_revenue → 取代 FinMind taiwan_stock_month_revenue
- fetch_all_institutional → 取代 FinMind taiwan_stock_institutional_investors
"""

from .base import BaseCrawler, CrawlConfig, USER_AGENTS
from .twse_crawler import TWSECrawler
from .mops_crawler import MOPSCrawler
from .institutional_crawler import InstitutionalCrawler

__all__ = [
    "BaseCrawler",
    "CrawlConfig",
    "USER_AGENTS",
    "TWSECrawler",
    "MOPSCrawler",
    "InstitutionalCrawler",
]
