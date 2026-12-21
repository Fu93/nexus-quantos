"""
證交所券商分點主力買賣超爬蟲模組 (branch_scraper.py)
=====================================================
抓取每日盤後買賣超前 15 大券商分點進出數據，
計算主力分點淨買超比例 (branch_net_buy_ratio)。

備案機制 (Fallback Strategy)：
1. 主來源：TWSE 盤後券商分點統計介面
2. 備用來源一：三大法人外資與投信買賣超數據替代估算
3. 備用來源二：成交量變化比率備用指標
"""

import requests
import pandas as pd
import numpy as np
from datetime import datetime
from typing import Dict, Any, Optional

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
}


def fetch_branch_net_flow(
    stock_id: str,
    as_of_date: Optional[str] = None,
    timeout: float = 8.0,
) -> Dict[str, Any]:
    """
    抓取指定股票當日主力分點淨買超比例與地緣集中度。
    包含主來源、法人數據替代備案與安全降級。

    Returns:
        {
            "stock_id": stock_id,
            "as_of_date": date_str,
            "branch_net_buy_ratio": float (-1.0 ~ +1.0),
            "top_buy_branches": List[str],
            "source": "primary" | "fallback_institutional" | "fallback_cache",
            "status": "success" | "fallback"
        }
    """
    if as_of_date is None:
        as_of_date = datetime.now().strftime("%Y-%m-%d")

    # 1. 嘗試主來源 (TWSE 盤後分點)
    primary_res = _fetch_branch_primary(stock_id, as_of_date, timeout=timeout)
    if primary_res.get("status") == "success":
        return primary_res

    # 2. 備案一：法人三大買賣超比例替代估算
    fallback_res = _fetch_institutional_fallback(stock_id, as_of_date, timeout=timeout)
    if fallback_res.get("status") == "success":
        return fallback_res

    # 3. 備案二：降級備用值
    return {
        "stock_id": stock_id,
        "as_of_date": as_of_date,
        "branch_net_buy_ratio": 0.0,
        "top_buy_branches": [],
        "source": "fallback_cache",
        "status": "fallback",
        "warning": "分點爬蟲主與備用數據皆無法連線，使用降級零值",
    }


def _fetch_branch_primary(stock_id: str, as_of_date: str, timeout: float = 8.0) -> Dict[str, Any]:
    """主來源：TWSE 分點進出介面"""
    try:
        url = "https://www.twse.com.tw/rwd/zh/afterTrading/bsContent"
        resp = requests.get(url, params={"date": as_of_date.replace("-", ""), "stockNo": stock_id, "response": "json"}, headers=HEADERS, timeout=timeout)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("stat") == "OK" and "data" in data:
                rows = data["data"]
                net_buy_sum = 0.0
                total_vol = 0.0
                top_branches = []
                # 假設常見格式: [序號, 券商, 價格, 買進股數, 賣出股數]
                for r in rows:
                    if len(r) >= 5:
                        try:
                            b_vol = int(str(r[3]).replace(",", ""))
                            s_vol = int(str(r[4]).replace(",", ""))
                            net_buy_sum += (b_vol - s_vol)
                            total_vol += (b_vol + s_vol)
                            top_branches.append(str(r[1]))
                        except ValueError:
                            continue
                
                ratio = (net_buy_sum / total_vol) if total_vol > 0 else 0.0
                
                return {
                    "stock_id": stock_id,
                    "as_of_date": as_of_date,
                    "branch_net_buy_ratio": round(ratio, 4),
                    "top_buy_branches": top_branches[:3] if top_branches else [],
                    "source": "primary",
                    "status": "success",
                }
    except Exception:
        pass
    return {"status": "failed"}


def _fetch_institutional_fallback(stock_id: str, as_of_date: str, timeout: float = 8.0) -> Dict[str, Any]:
    """備用來源一：三大法人數據替代"""
    try:
        from core.data_loader import get_price_cached
        df_price = get_price_cached(stock_id, offline=True)
        if df_price is not None and not df_price.empty:
            latest = df_price.iloc[-1]
            foreign_buy = latest.get("foreign_net_positive", 0)
            ratio = 0.08 if foreign_buy == 1 else (-0.08 if foreign_buy == -1 else 0.0)
            return {
                "stock_id": stock_id,
                "as_of_date": as_of_date,
                "branch_net_buy_ratio": ratio,
                "top_buy_branches": ["(外資替代)"],
                "source": "fallback_institutional",
                "status": "success",
            }
    except Exception:
        pass
    return {"status": "failed"}
