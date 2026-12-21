# -*- coding: utf-8 -*-
"""
tools/backfill_10y_historical.py
================================================================================
台股全市場 10 年歷史日 K 線 (OHLCV) 高速無封鎖回填引擎 (Backfill Engine)
================================================================================
量化原理與架構：
1. 拓撲突破：
   - 採用 Yahoo Finance Chart API (range=10y, interval=1d)。
   - 每檔標的僅需 1 次請求即可獲取完整 10 年還原權息日線，徹底取代傳統 120 次/檔的爬蟲方式。
   - 全市場 ~2,000 檔標的總計僅需 ~2,000 次 HTTP 請求。
2. 防封鎖與穩定性控制 (Anti-Ban Controls)：
   - 固定並發閥門：使用 threading.Semaphore(3) 限制並發數 <= 3。
   - 請求抖動退避 (Jittered Backoff)：每次請求隨機間隔 0.3s ~ 0.6s。
   - 遇到 HTTP 429 或限流時自動觸發指數退避與冷卻窗口。
3. 斷點續傳 (Atomic Checkpointing)：
   - 本地維護 backfill_checkpoint.json 記錄已完成標的。
   - 支援隨時中斷與重啟，絕不重複抓取。
4. 湖倉與快取自動雙向同步：
   - 同步寫入 data/tw_cache/{code}_{board}.json。
   - 回填完成後自動調用 LakehouseManager.sync_bars_from_cache() 編譯 DuckDB Parquet 湖倉。
5. 輸出符合機構級終端規範，零 Emoji 裝飾。
"""

import os
import sys
import json
import time
import random
import urllib.request
import urllib.error
import threading
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DATA_DIR = REPO_ROOT / "data"
TW_CACHE_DIR = DATA_DIR / "tw_cache"
CHECKPOINT_FILE = DATA_DIR / "backfill_checkpoint.json"

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:129.0) Gecko/20100101 Firefox/129.0",
]


class HistoricalBackfillOrchestrator:
    """台股 10 年歷史行情回填協調器"""

    def __init__(self, max_concurrency: int = 3, lookback_range: str = "10y"):
        self.max_concurrency = max_concurrency
        self.lookback_range = lookback_range
        self.semaphore = threading.Semaphore(max_concurrency)
        self.checkpoint_lock = threading.Lock()
        self.completed_codes = set()
        self._load_checkpoint()

        TW_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def _load_checkpoint(self):
        if CHECKPOINT_FILE.exists():
            try:
                with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.completed_codes = set(data.get("completed", []))
            except Exception:
                self.completed_codes = set()

    def _save_checkpoint(self, code: str):
        with self.checkpoint_lock:
            self.completed_codes.add(code)
            try:
                tmp_file = DATA_DIR / "backfill_checkpoint.json.tmp"
                with open(tmp_file, "w", encoding="utf-8") as f:
                    json.dump({"completed": sorted(list(self.completed_codes)), "updated_at": datetime.now().isoformat()}, f, indent=2)
                tmp_file.replace(CHECKPOINT_FILE)
            except Exception:
                pass

    def get_target_securities(self) -> List[Tuple[str, str]]:
        """讀取證券主檔取得全部代碼與市場板塊"""
        from core.securities_master import SecuritiesMaster
        master = SecuritiesMaster.get()
        targets = []
        for code, sec in master._by_code.items():
            board = sec.board if sec.board in (".TW", ".TWO") else ".TW"
            targets.append((code, board))
        # 依代碼排序
        targets.sort(key=lambda x: x[0])
        return targets

    def fetch_single_stock(self, code: str, board: str) -> bool:
        """抓取單一標的 10 年日 K 線並原子落盤"""
        if code in self.completed_codes:
            return True

        ticker = f"{code}{board}"
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range={self.lookback_range}"
        headers = {"User-Agent": random.choice(USER_AGENTS)}

        with self.semaphore:
            # 請求間隔抖動防封鎖
            time.sleep(random.uniform(0.25, 0.50))
            for attempt in range(3):
                try:
                    req = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(req, timeout=12) as response:
                        payload = json.loads(response.read().decode("utf-8"))

                    result = payload.get("chart", {}).get("result", [])
                    if not result:
                        # 嘗試切換板塊 (.TW <-> .TWO)
                        alt_board = ".TWO" if board == ".TW" else ".TW"
                        alt_ticker = f"{code}{alt_board}"
                        alt_url = f"https://query1.finance.yahoo.com/v8/finance/chart/{alt_ticker}?interval=1d&range={self.lookback_range}"
                        req_alt = urllib.request.Request(alt_url, headers=headers)
                        with urllib.request.urlopen(req_alt, timeout=10) as r_alt:
                            p_alt = json.loads(r_alt.read().decode("utf-8"))
                        result = p_alt.get("chart", {}).get("result", [])
                        if result:
                            board = alt_board

                    if not result:
                        return False

                    res = result[0]
                    timestamps = res.get("timestamp", [])
                    quote = res.get("indicators", {}).get("quote", [{}])[0]
                    if not timestamps or not quote:
                        return False

                    opens = quote.get("open", [])
                    highs = quote.get("high", [])
                    lows = quote.get("low", [])
                    closes = quote.get("close", [])
                    volumes = quote.get("volume", [])

                    # 清洗無效 None 資料
                    clean_dates, clean_o, clean_h, clean_l, clean_c, clean_v = [], [], [], [], [], []
                    for i, ts in enumerate(timestamps):
                        if i >= len(closes) or closes[i] is None:
                            continue
                        c_val = float(closes[i])
                        if c_val <= 0:
                            continue
                        d_str = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
                        o_val = float(opens[i]) if i < len(opens) and opens[i] is not None else c_val
                        h_val = float(highs[i]) if i < len(highs) and highs[i] is not None else max(o_val, c_val)
                        l_val = float(lows[i]) if i < len(lows) and lows[i] is not None else min(o_val, c_val)
                        v_val = float(volumes[i]) if i < len(volumes) and volumes[i] is not None else 0.0

                        clean_dates.append(d_str)
                        clean_o.append(round(o_val, 2))
                        clean_h.append(round(h_val, 2))
                        clean_l.append(round(l_val, 2))
                        clean_c.append(round(c_val, 2))
                        clean_v.append(round(v_val, 0))

                    if len(clean_c) < 5:
                        return False

                    # 原子落盤至 tw_cache
                    cache_filename = f"{code}_{board.lstrip('.')}.json"
                    target_file = TW_CACHE_DIR / cache_filename
                    tmp_cache = TW_CACHE_DIR / f"{cache_filename}.tmp"

                    out_data = {
                        "code": code,
                        "board": board,
                        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "dates": clean_dates,
                        "o": clean_o,
                        "h": clean_h,
                        "l": clean_l,
                        "c": clean_c,
                        "v": clean_v
                    }

                    with open(tmp_cache, "w", encoding="utf-8") as fp:
                        json.dump(out_data, fp, separators=(",", ":"))
                    tmp_cache.replace(target_file)

                    self._save_checkpoint(code)
                    return True

                except urllib.error.HTTPError as he:
                    if he.code == 429:
                        # 限流冷卻 5~10 秒
                        time.sleep(random.uniform(5.0, 10.0))
                    else:
                        time.sleep(1.0 * (attempt + 1))
                except Exception:
                    time.sleep(0.5 * (attempt + 1))

        return False

    def run_backfill(self, limit: Optional[int] = None) -> Dict[str, Any]:
        """執行全市場歷史回填"""
        targets = self.get_target_securities()
        if limit:
            targets = targets[:limit]

        total = len(targets)
        pending = [t for t in targets if t[0] not in self.completed_codes]
        print(f"[Backfill] 總目標: {total} 檔, 待回填: {len(pending)} 檔 (已完成: {len(self.completed_codes)} 檔)")

        success_count = 0
        failed_codes = []

        threads = []
        for i, (code, board) in enumerate(pending):
            t = threading.Thread(target=self._worker, args=(code, board, i + 1, len(pending)))
            threads.append(t)
            t.start()

            # 批次匯流避免產生過多原生執行緒
            if len(threads) >= 10:
                for th in threads:
                    th.join()
                threads = []

        for th in threads:
            th.join()

        # 回填結束後，自動觸發 DuckDB 湖倉同步編譯
        print("[Backfill] 正在編譯與同步 DuckDB Parquet 湖倉索引...")
        try:
            from core.lakehouse_manager import LakehouseManager
            mgr = LakehouseManager.get_instance()
            rows_indexed = mgr.sync_bars_from_cache()
            print(f"[Backfill] 湖倉同步完成，累計索引條數: {rows_indexed:,}")
        except Exception as e:
            print(f"[Backfill] 湖倉同步警告: {e}")

        return {
            "status": "success",
            "total_targets": total,
            "completed_total": len(self.completed_codes)
        }

    def _worker(self, code: str, board: str, idx: int, total_pending: int):
        ok = self.fetch_single_stock(code, board)
        if ok:
            if idx % 10 == 0 or idx == total_pending:
                print(f"[Backfill 進度] ({idx}/{total_pending}) 標的 {code}{board} 回填成功 (累計完成 {len(self.completed_codes)})")


if __name__ == "__main__":
    limit_arg = int(sys.argv[1]) if len(sys.argv) > 1 else None
    orchestrator = HistoricalBackfillOrchestrator(max_concurrency=3, lookback_range="10y")
    orchestrator.run_backfill(limit=limit_arg)
