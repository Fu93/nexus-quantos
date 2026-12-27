#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
core/taifex_fetcher.py
台灣期交所 (TAIFEX) 台指期夜盤行情極速抓取模組
===================================================
特性：
1. 零成本、免付費、免 API Key、無反爬蟲阻擋
2. 毫秒級延遲 (典型延遲 300ms ~ 2000ms)
3. 晨間 08:30 精準鎖定清晨 05:00 收盤之夜盤行情
4. 具備多重備援機制：
   - 主通道：期交所行情資訊網站 (TAIFEX MIS API - getQuoteList)
   - 備援通道：期交所每日盤後交易行情網頁 (futDailyMarketReport)
"""

import json
import math
import re
import ssl
import time
import urllib.parse
import urllib.request
from datetime import date, time as clock, timedelta

from core.market_time import market_now

# 啟用標準 TLS 憑證驗證（嚴禁 CERT_NONE 繞過）
_SSL_CTX = ssl.create_default_context()

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
}


def _number(value):
    """The provider uses a dash or a blank for unavailable observations."""
    cleaned = str(value).replace(",", "").replace("▲", "+").replace("▼", "-").strip()
    try:
        number = float(cleaned)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _reference(close, change):
    if change is None or close - change <= 0:
        return None
    return close - change


def fetch_tx_night_mis(timeout=6):
    """
    主通道：從期交所 MIS API 抓取台指期夜盤 (MarketType=1) 最新快照
    """
    url = "https://mis.taifex.com.tw/futures/api/getQuoteList"
    payload = json.dumps({"MarketType": "1", "SymbolType": "F"}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            **_HEADERS,
            "Content-Type": "application/json",
        },
        method="POST",
    )

    t0 = time.time()
    with urllib.request.urlopen(req, context=_SSL_CTX, timeout=timeout) as resp:
        elapsed = round((time.time() - t0) * 1000, 1)
        data = json.loads(resp.read().decode("utf-8"))

    quote_list = data.get("RtData", {}).get("QuoteList", [])
    if not quote_list:
        raise ValueError("TAIFEX MIS returned empty QuoteList")

    # 篩選台指期 (TX / TXF) 且有成交量之合約
    tx_quotes = []
    for item in quote_list:
        sym = item.get("SymbolID", "")
        # 大台指合約以 TX 開頭，且排除組合價差單 TXF-P 等
        if re.fullmatch(r"TXF[A-Z0-9]*|TX[0-9]{6}", sym):
            vol = _number(item.get("CTotalVolume"))
            last = _number(item.get("CLastPrice"))
            if vol and vol > 0 and last and last > 0:
                tx_quotes.append((int(vol), item))

    if not tx_quotes:
        raise ValueError("No active TX contracts found in TAIFEX MIS QuoteList")

    # 按成交量降序排序，取最大量者即為主力當月合約 (Front-Month Contract)
    tx_quotes.sort(key=lambda x: x[0], reverse=True)
    best_vol, top = tx_quotes[0]

    close_p = _number(top["CLastPrice"])
    diff_p = _number(top.get("CDiff"))
    pct_p = _number(top.get("CDiffRate"))
    amp_p = _number(top.get("CAmpRate"))
    high_p = _number(top.get("CHighPrice"))
    low_p = _number(top.get("CLowPrice"))
    open_p = _number(top.get("COpenPrice"))
    ctime = top.get("CTime", "")
    cdate = top.get("CDate", "")

    # 格式化時間 HH:MM:SS
    formatted_time = f"{ctime[:2]}:{ctime[2:4]}:{ctime[4:6]}" if len(ctime) >= 6 else ctime

    return {
        "status": "OK",
        "symbol": top.get("SymbolID"),
        "name": "台指期近月夜盤",
        "close": close_p,
        "reference_price": _reference(close_p, diff_p),
        "diff": diff_p,
        "pct": pct_p,
        "amp": amp_p,
        "open": open_p,
        "high": high_p,
        "low": low_p,
        "volume": best_vol,
        "close_date": cdate,
        "close_time": formatted_time,
        "source": "TAIFEX_MIS_API",
        "latency_ms": elapsed,
    }


def fetch_tx_night_report_fallback(timeout=8):
    """
    備援通道：從期交所每日盤後交易行情網頁 (futDailyMarketReport) 擷取
    """
    t0 = time.time()
    today = market_now()
    candidates = [
        today.strftime("%Y/%m/%d"),
        (today - timedelta(days=1)).strftime("%Y/%m/%d"),
        (today - timedelta(days=2)).strftime("%Y/%m/%d"),
        (today - timedelta(days=3)).strftime("%Y/%m/%d"),
    ]

    for qdate in candidates:
        url = "https://www.taifex.com.tw/cht/3/futDailyMarketReport"
        form_data = urllib.parse.urlencode({
            "queryType": "2",
            "marketCode": "1",  # 1 為盤後/夜盤
            "commodity_id": "TX",
            "queryDate": qdate,
        }).encode("utf-8")

        req = urllib.request.Request(
            url,
            data=form_data,
            headers=_HEADERS,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, context=_SSL_CTX, timeout=timeout) as resp:
                elapsed = round((time.time() - t0) * 1000, 1)
                html = resp.read().decode("utf-8", errors="ignore")

            rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.DOTALL)
            tx_rows = []
            for r in rows:
                if "TX" in r:
                    cols = [
                        re.sub(r"<[^>]+>", "", c).strip()
                        for c in re.findall(r"<td[^>]*>(.*?)</td>", r, re.DOTALL)
                    ]
                    if len(cols) >= 8 and cols[0] == "TX":
                        tx_rows.append(cols)

            if tx_rows:
                r0 = tx_rows[0]
                close_p = _number(r0[5])
                if not close_p or close_p < 0:
                    continue
                diff_p = _number(r0[6])
                pct_p = _number(r0[7].replace("%", ""))
                open_p, high_p, low_p = (_number(value) for value in r0[2:5])
                amp_p = (round((high_p - low_p) / open_p * 100.0, 2)
                         if open_p and high_p is not None and low_p is not None else None)

                return {
                    "status": "OK",
                    "symbol": f"TX_{r0[1]}",
                    "name": "台指期近月夜盤 (報表備援)",
                    "close": close_p,
                    "reference_price": _reference(close_p, diff_p),
                    "diff": diff_p,
                    "pct": pct_p,
                    "amp": amp_p,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "volume": _number(r0[8]) if len(r0) > 8 else None,
                    "close_date": qdate.replace("/", ""),
                    "close_time": None,
                    "source": "TAIFEX_REPORT_HTML",
                    "latency_ms": elapsed,
                }
        except Exception:
            continue

    raise RuntimeError("TAIFEX Report Fallback failed for all candidate dates")


def matching_night_session(spot_day, night):
    """Match an overnight TX observation to the underlying Taiwan day session."""
    try:
        spot = date.fromisoformat(spot_day)
        stamp = date.fromisoformat(str(night["close_date"]))
        if night.get("close_time"):
            at = clock.fromisoformat(str(night["close_time"]))
            if at >= clock(15):
                return stamp == spot
            if at <= clock(5):
                return stamp == spot + timedelta(days=1)
            return False
        # The official after-hours daily report uses the next business date.
        from core.trading_calendar import next_trading_day
        return night.get("source") == "TAIFEX_REPORT_HTML" and stamp == next_trading_day(spot)
    except (KeyError, ValueError, TypeError, OverflowError):
        return False


def get_tx_night_session(timeout=6):
    """
    統一對外入口：優先調用 MIS API，失敗自動切換至期交所報表備援
    回傳語意：
      - 成功取得夜盤快照: {"status": "OK", ...}
      - MIS 失敗、報表備援成功: {"status": "OK", ..., "fallback_reason": "..."}
      - 兩者皆失敗: {"status": "ERROR", "error": "..."}
    呼叫端約定：status != "OK" 時不應把 close/diff/pct 當真實夜盤資料使用。
    """
    from core.data_router import _offline
    if _offline():
        return {"status": "ERROR", "error": "OFFLINE_MARKET_DATA"}
    try:
        res = fetch_tx_night_mis(timeout=timeout)
        if res.get("status") == "OK":
            return res
    except Exception as e_mis:
        try:
            res_fb = fetch_tx_night_report_fallback(timeout=timeout + 2)
            res_fb["fallback_reason"] = f"MIS failed: {e_mis}"
            return res_fb
        except Exception as e_fb:
            return {
                "status": "ERROR",
                "error": f"Both MIS and Report failed (MIS: {e_mis}, Report: {e_fb})",
            }


if __name__ == "__main__":
    import sys
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    print("測試台指期夜盤行情抓取...")
    res = get_tx_night_session()
    print(json.dumps(res, indent=2, ensure_ascii=False))
