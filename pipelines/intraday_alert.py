#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / intraday_alert.py
「盤中進場區即時提醒」— 在 09:55 / 12:25 掃描過去 5 天信號，
若現價已落入（或接近）進場區，立即 LINE 推送。

原則：
  - 只推「到進場區」或「接近進場區 2% 內」的信號 (at_zone / near_zone)
  - 已跌破止損的一律提醒 (stopped)
  - 若無任何動態，靜默不推（減少雜訊）
  - 每個信號加上到達狀態與進場區的距離%

用法:
  python3 intraday_alert.py              # 掃描推播（有動態才推）
  python3 intraday_alert.py --force      # 強制推播（即使無信號）
  python3 intraday_alert.py --dry-run    # 只印不推

系統排程建議 (Windows 工作排程器):
  09:55 交易日 -> python intraday_alert.py
  12:25 交易日 -> python intraday_alert.py
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, datetime

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

LOOKBACK_DAYS = 5


def main():
    args = sys.argv[1:]
    force = "--force" in args
    dry_run = "--dry-run" in args

    # 支援台灣時區 (UTC+8) 盤中時間判定
    tw_tz = datetime.timezone(datetime.timedelta(hours=8))
    now = datetime.datetime.now(tw_tz)
    weekday = now.weekday()   # 0=Mon ... 4=Fri
    if weekday >= 5 and not force:
        print(f"[{now:%H:%M}] 非交易日，靜默退出")
        return 0

    hour = now.hour
    if not force and not (9 <= hour <= 13):
        print(f"[{now:%H:%M}] 盤外時段 (台股 09:00~13:30)，靜默退出")
        return 0

    # 掃描信號
    try:
        import signal_log
        tr = signal_log.track_recent_signals(
            days=LOOKBACK_DAYS, limit=20, regimes=None
        )
    except Exception as e:
        print(f"[ERROR] track_recent_signals 失敗: {e}")
        return 1

    at_zone   = tr.get("at_zone", [])
    near_zone = tr.get("near_zone", [])
    stopped   = tr.get("stopped", [])
    total_n   = tr.get("n", 0)

    has_alert = at_zone or near_zone or stopped

    if not has_alert and not force:
        print(f"[{now:%H:%M}] 無到達進場區信號 (共追蹤 {total_n} 筆)，靜默退出")
        return 0

    # 組訊息 (UI/UX 最佳化: 清晰層級與行動指引)
    lines = []
    lines.append(f"【盤中進場區即時提醒】 {now.strftime('%m-%d %H:%M')}")
    lines.append(f"[統計] 追蹤過去 {LOOKBACK_DAYS} 天共 {total_n} 筆信號動態")
    lines.append("─────────────────────────")

    if not has_alert:
        lines.append("[中立] 目前無任何信號到達進場區或止損線")
    else:
        if at_zone:
            lines.append(f"【已達進場區】({len(at_zone)} 檔) — 建議依計畫掛限價單：")
            for x in at_zone:
                gap = x.get("gap_pct", 0)
                gap_str = f" (距中位 {gap:+.1f}%)" if gap else ""
                lines.append(
                    f"  • {x['code']} 現價 {x['price']}"
                    f" [{x['entry_low']} ~ {x['entry_high']}]{gap_str}"
                    f" | 止損 {x['stop']} ({x['record_date']})"
                )
        if near_zone:
            lines.append(f"[時間] 【接近進場區 ≤2%】({len(near_zone)} 檔) — 請預作準備：")
            for x in near_zone:
                gap = x.get("gap_pct", 0)
                lines.append(
                    f"  • {x['code']} 現價 {x['price']}"
                    f"  買區上緣 {x['entry_high']}"
                    f" (距 {gap:+.1f}%) ({x['record_date']})"
                )
        if stopped:
            lines.append(f"[停止] 【跌破止損】({len(stopped)} 檔) — 結構破位請嚴守紀律：")
            for x in stopped:
                lines.append(
                    f"  • {x['code']} 現價 {x['price']}"
                    f" < 止損 {x['stop']} ({x['record_date']})"
                )

    lines.append("─────────────────────────")
    lines.append("[提示] 完整分析: python main.py analyze <代碼>")

    msg = "\n".join(lines)
    if len(msg) > 3900:
        msg = msg[:3850] + "\n\n...(訊息過長，已截斷)"
    print(msg)

    if dry_run:
        print("\n[dry-run] 不實際推送 LINE")
        return 0

    try:
        from crypto_futures import notify_line
        ok = notify_line(msg, max_len=3900)
        print(f"\n   LINE 推送: {'成功' if ok else '失敗'} ({len(msg)} 字元)")
    except Exception as e:
        print(f"\n   LINE 推送失敗: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
