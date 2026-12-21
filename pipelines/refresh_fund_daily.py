#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / refresh_fund_daily.py
台股財務每日補抓+覆蓋檢查 (純 Python, 不經 LLM, 不吃 deepseek)
================================================================
串起: 覆蓋檢查 → 補抓 → 再檢查 → LINE 回報 (取代原先 OpenClaw agentTurn job)

2026-10-18: 覆蓋率改讀 core.fundamental_coverage（全市場 name_map.json），
不再用 1,800 這個估計值，也不再因為 universe_100 補齊就宣稱「資料庫完整」。
全市場未達 100% 時一律標 [PARTIAL] 並附原因（例如 FinMind token 未設定）。

用法: python3 refresh_fund_daily.py
系統 crontab: 交易日 17:30 (台股收盤後)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import datetime
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 排程/Windows console 可能是 cp950；覆蓋率摘要含中文與箭頭，不能讓 print 直接崩潰。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

from core.fundamental_coverage import (  # noqa: E402
    compute_and_write_status,
    format_status,
    is_complete,
)


def notify_line(text):
    try:
        from line_config import LINE_CHANNEL_ID, LINE_CHANNEL_SECRET, LINE_USER_ID
        # 換 token (LINE Messaging API client_credentials 不支援, 用官網建議的 channel access token)
        # 這裡改用靜態 channel access token 方式(若有存)或走短暫式
        # 簡化: 直接走 crypto_futures.notify_line(已實作動態續期)
        sys.path.insert(0, BASE)
        import crypto_futures as cf
        return cf.notify_line(text)
    except Exception as e:
        print(f"LINE推送失敗: {e}")
        return False


def run(cmd, timeout=600):
    try:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        env = dict(os.environ, PYTHONIOENCODING=f"{enc}:replace")
        r = subprocess.run([sys.executable] + cmd, cwd=BASE, capture_output=True,
                           text=True, timeout=timeout, encoding=enc, errors="replace",
                           env=env)
        return (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return f"執行失敗: {e}\n"


def check_fund_coverage():
    """相容舊介面：回傳 (ROE缺, F-Score缺, ROE有, F-Score有)，分母為全市場。"""
    st = compute_and_write_status(run_scope="full")
    return st.get("missing_roe", 0), st.get("missing_fscore", 0), \
        st.get("roe_covered", 0), st.get("fscore_covered", 0)


def main():
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [f"[{now}] 台股財務補抓+覆蓋檢查"]

    # 1. 檢查：以全市場 tracked universe 為分母，不把 universe_100 當全部。
    before = compute_and_write_status(run_scope="full")
    lines.append("補抓前: " + format_status(before))

    # 2. 補抓（全市場）。沒有憑證時 daily_refresh_fund 會直接回報 [PARTIAL]，
    #    不會偽裝成功；這裡仍保留輸出供 LINE 回報。
    if not is_complete(before):
        out = run(["pipelines/daily_refresh_fund.py", "--full", "--mops-limit", "10"], timeout=7200)
        lines.append(out.strip()[-1200:])
    else:
        lines.append("[OK] 全市場基本面已完整，無需補抓")

    # 3. 再檢查
    after = compute_and_write_status(run_scope="full")
    lines.append("補抓後: " + format_status(after))

    # 4. 結論：只有全市場 truly complete 才說完整。
    if is_complete(after):
        lines.append("[OK] 全市場基本面完整，所有 tracked 股票皆有 ROE 與 F-Score")
    else:
        lines.append(
            f"[PARTIAL] 全市場仍未完整: {after.get('missing_both', 0)} 檔缺基本面 "
            f"({after.get('both_covered', 0)}/{after.get('universe_size', 0)})"
        )
        lines.append(f"原因: {after.get('reason') or 'UNKNOWN'}")

    msg = "\n".join(lines)
    print(msg)
    notify_line(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
