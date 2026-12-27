import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import csv
from datetime import date, timedelta

from core.market_time import market_now
from core.signal_lifecycle import SignalLifecycleEngine

from core.trading_calendar import get_trading_days
from core.paths import DAILY_SCAN_DIR
from core.short_picks import generate_top_picks, persist_short_signals
from taiwan_strategy.facade import scan_market

def auto_backfill(lookback_days: int = 30):
    print(f"[{market_now():%Y-%m-%d %H:%M:%S}] 啟動自動歷史補跑 (Auto Backfill)...")
    print(f"[{market_now():%Y-%m-%d %H:%M:%S}] 檢查過去 {lookback_days} 天資料...")

    end_date = date.fromisoformat(SignalLifecycleEngine.last_closed_session(market_now()))
    start_date = end_date - timedelta(days=lookback_days)

    trading_days = get_trading_days(start_date, end_date)

    missing_dates = []
    for t_day in trading_days:
        date_str_compact = t_day.strftime("%Y%m%d")
        csv_path = DAILY_SCAN_DIR / f"daily_short_signals_{date_str_compact}.csv"

        if not csv_path.exists():
            missing_dates.append(t_day)

    if not missing_dates:
        print(f"[{market_now():%Y-%m-%d %H:%M:%S}] 過去 {lookback_days} 天的掃描報告皆已存在，無需補跑。")
        return

    print(f"[{market_now():%Y-%m-%d %H:%M:%S}] 發現 {len(missing_dates)} 天缺失資料: {[d.strftime('%Y-%m-%d') for d in missing_dates]}")

    for missing_date in missing_dates:
        date_str = missing_date.strftime("%Y-%m-%d")
        date_str_compact = missing_date.strftime("%Y%m%d")
        print(f"[{market_now():%Y-%m-%d %H:%M:%S}] 正在進行 {date_str} 的歷史訊號回推 (scan_market)...")

        try:
            results = scan_market(as_of_date=date_str, ignore_regime=True, offline=True)

            if results:
                saved_path = persist_short_signals(results, date_str=date_str_compact)
                if saved_path:
                    with saved_path.open(encoding="utf-8-sig", newline="") as source:
                        saved = sum(1 for _ in csv.DictReader(source))
                    print(f"[{market_now():%Y-%m-%d %H:%M:%S}] {date_str} 補跑完成，儲存 {saved} 筆短線訊號至 {saved_path.name}")
                    covered = generate_top_picks(date_str_compact)
                    if covered:
                        print(f"{date_str} 有營收或單季 EPS 評分依據的候選另存於 {covered.name}")
                else:
                    print(f"[{market_now():%Y-%m-%d %H:%M:%S}] {date_str} 掃描資料無效或日期不符，未儲存短線訊號。")
            else:
                print(f"[{market_now():%Y-%m-%d %H:%M:%S}] {date_str} 無法產出訊號，可能當日無資料。")

        except Exception as e:
            print(f"[{market_now():%Y-%m-%d %H:%M:%S}] {date_str} 補跑失敗: {e}")
            import traceback
            traceback.print_exc()

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Auto Backfill Missing Scan Reports")
    parser.add_argument("--lookback", type=int, default=30, help="Lookback days to check for missing reports")
    args = parser.parse_args()

    auto_backfill(lookback_days=args.lookback)
