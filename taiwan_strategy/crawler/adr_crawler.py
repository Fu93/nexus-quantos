import json
import logging
from typing import Optional, Dict, Any
from .base import BaseCrawler

logger = logging.getLogger("taiwan_strategy.crawler")

class ADRCrawler(BaseCrawler):
    """
    抓取美股 ADR 及費半指數 (SOX) 收盤資訊
    主源：yfinance
    備源：Yahoo Finance API (query1/query2)
    """
    
    # 台灣個股對應美股 ADR / 指數的 Ticker
    TICKER_MAP = {
        "2330": "TSM",
        "2303": "UMC",
        "3711": "ASX",
        "2412": "CHT",
        "SOX": "^SOX",
        "NVDA": "NVDA"
    }
    
    def fetch_adr_performance(self, stock_id: str) -> Optional[Dict[str, Any]]:
        """
        抓取美股收盤表現 (漲跌幅、收盤價)
        回傳: {"price": 420.0, "change_pct": 3.14} 或 None
        """
        ticker = self.TICKER_MAP.get(stock_id, stock_id)
        
        # Primary Source: yfinance library
        try:
            import yfinance as yf
            tk = yf.Ticker(ticker)
            finfo = tk.fast_info
            if finfo.previous_close and finfo.last_price:
                change_pct = ((finfo.last_price - finfo.previous_close) / finfo.previous_close) * 100.0
                logger.info(f"[yfinance] {ticker} ADR/指數: {finfo.last_price:.2f} ({change_pct:.2f}%)")
                return {
                    "price": finfo.last_price,
                    "change_pct": round(change_pct, 2)
                }
        except Exception as e:
            logger.warning(f"yfinance 抓取 {ticker} 失敗: {e}，嘗試備援方案")

        # Backup Source: raw Yahoo API
        url_primary = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
        url_backup = f"https://query2.finance.yahoo.com/v8/finance/chart/{ticker}"
        
        headers = {"User-Agent": self.config.user_agents[0]}
        
        for url in [url_primary, url_backup]:
            try:
                resp = self.get(url, headers=headers)
                if not resp or resp.status_code != 200:
                    continue
                    
                data = resp.json()
                result = data.get("chart", {}).get("result")
                if not result:
                    continue
                    
                meta = result[0].get("meta")
                if not meta:
                    continue
                    
                prev_close = meta.get("previousClose")
                current_price = meta.get("regularMarketPrice")
                
                if prev_close and current_price:
                    change_pct = ((current_price - prev_close) / prev_close) * 100.0
                    logger.info(f"[Raw API] {ticker} ADR/指數: {current_price} ({change_pct:.2f}%)")
                    return {
                        "price": current_price,
                        "change_pct": round(change_pct, 2)
                    }
            except Exception as e:
                logger.warning(f"從 {url} 抓取 {ticker} 失敗: {e}")
                
        logger.error(f"無法取得 {ticker} 的任何跨源 ADR 報價")
        return None
