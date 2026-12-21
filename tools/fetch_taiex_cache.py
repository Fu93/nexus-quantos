# -*- coding: utf-8 -*-
"""產生 price_cache/TAIEX.csv（真實加權指數日線基準）。

資料源：Yahoo Finance chart API (^TWII)，TWSE 官方歷史端點在此環境不可用、
FinMind 未安裝時的唯一可用真實加權指數來源。

輸出格式（與 /api/performance 讀取契約一致）：
    date,close
    2025-01-02,22832.06
    ...

用法：
    python tools/fetch_taiex_cache.py [days]
"""
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import math
import requests

DEFAULT_LOOKBACK_DAYS = 520

TAIEX_PATH = "price_cache/TAIEX.csv"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5ETWII"


def fetch_taiex_history(days: int = DEFAULT_LOOKBACK_DAYS) -> list[tuple[str, float]]:
    """自 Yahoo 抓取 ^TWII 日線收盤，回傳 [(date_str, close)]。"""
    if isinstance(days, bool) or not isinstance(days, int) or days <= 0:
        raise ValueError("days must be a positive integer")
    period2 = int(time.time())
    period1 = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
    r = requests.get(
        CHART_URL,
        params={"period1": period1, "period2": period2, "interval": "1d", "events": "history"},
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=20,
    )
    r.raise_for_status()
    payload = r.json()
    chart = payload.get("chart") if isinstance(payload, dict) else None
    errors = chart.get("error") if isinstance(chart, dict) else None
    results = chart.get("result") if isinstance(chart, dict) else None
    if errors or not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise ValueError(f"Yahoo chart response has no usable result: {errors!r}")

    result = results[0]
    timestamps = result.get("timestamp")
    indicators = result.get("indicators")
    quote_list = indicators.get("quote") if isinstance(indicators, dict) else None
    quotes = quote_list[0] if isinstance(quote_list, list) and quote_list else None
    closes = quotes.get("close") if isinstance(quotes, dict) else None
    if not isinstance(timestamps, list) or not isinstance(closes, list):
        raise ValueError("Yahoo chart response is missing timestamp/close arrays")
    if len(timestamps) != len(closes):
        raise ValueError("Yahoo chart timestamp/close arrays have different lengths")

    rows_by_date = {}
    taipei_tz = timezone(timedelta(hours=8))
    for timestamp, raw_close in zip(timestamps, closes):
        if raw_close is None:
            continue
        try:
            close = float(raw_close)
            if not math.isfinite(close) or close <= 0:
                continue
            session_date = datetime.fromtimestamp(
                float(timestamp), tz=timezone.utc
            ).astimezone(taipei_tz).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        rows_by_date[session_date] = round(close, 2)
    return sorted(rows_by_date.items())


def main() -> int:
    days = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_LOOKBACK_DAYS
    rows = fetch_taiex_history(days)
    if not rows:
        print("[ERROR] 未取得任何 TAIEX 資料")
        return 1

    output_path = Path(TAIEX_PATH)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="", dir=output_path.parent,
            prefix=f".{output_path.name}.", suffix=".tmp", delete=False,
        ) as f:
            temp_path = Path(f.name)
            f.write("date,close\n")
            for day, close in rows:
                f.write(f"{day},{close}\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, output_path)
    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()

    print(f"[OK] 已寫入 {TAIEX_PATH}: {len(rows)} 筆交易日")
    print(f"  範圍: {rows[0][0]} ~ {rows[-1][0]}")
    print(f"  最新收盤: {rows[-1][1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
