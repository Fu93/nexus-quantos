import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os
import sys
from datetime import datetime, timedelta
import pandas as pd
from pathlib import Path

# 加入系統路徑以便匯入
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from taiwan_strategy.db.store import get_connection
from taiwan_strategy.crawler.adr_crawler import ADRCrawler
import requests

# 跨進程進度回報（供後端 /api/task/status 顯示真實進度）
from core.task_progress import report_progress

def get_latest_trading_date() -> str:
    """取得最近一個交易日的日期 (YYYY-MM-DD)"""
    import sqlite3
    with get_connection() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT MAX(date) as latest FROM trade_records").fetchone()
        if row and row["latest"]:
            return row["latest"]
    return datetime.now().strftime("%Y-%m-%d")

def generate_premarket_brief():
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] 開始執行盤前 ADR 微調早報...")
    report_progress(5, "啟動", "開始盤前 ADR 早報", task_name="premarket")
    
    as_of_date = get_latest_trading_date()
    print(f"  撈取基準日: {as_of_date}")
    
    with get_connection() as conn:
        import sqlite3
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM trade_records WHERE date = ?", (as_of_date,)
        ).fetchall()
        
    trades = [dict(r) for r in rows]
    if not trades:
        print("  查無最新持倉訂單，略過早報。")
        report_progress(100, "完成", "無持倉訂單，跳過", task_name="premarket")
        return
        
    print(f"  共找到 {len(trades)} 筆最新入選訂單。")
    report_progress(15, "撈取訂單", f"共 {len(trades)} 筆入選訂單", task_name="premarket")
    
    crawler = ADRCrawler()
    
    # 抓取 SOX 與 NVDA (情緒代理指標)
    report_progress(22, "情緒指標", "抓取 SOX 與 NVDA...", task_name="premarket")
    sox_data = crawler.fetch_adr_performance("SOX")
    nvda_data = crawler.fetch_adr_performance("NVDA")
    
    sox_change = sox_data["change_pct"] if sox_data else 0.0
    nvda_change = nvda_data["change_pct"] if nvda_data else 0.0
    
    # 計算代理漲跌幅 (取 SOX 與 NVDA 平均，若缺一則取單一)
    if sox_data and nvda_data:
        proxy_change = (sox_change + nvda_change) / 2.0
    else:
        proxy_change = sox_change or nvda_change
        
    global_all_failed = (sox_data is None and nvda_data is None)
    
    adjustments = []
    
    for trade in trades:
        stock_id = trade["stock_id"]
        industry = trade.get("industry", "")
        # 基準信心值: 優先使用原始 confidence，避免重複執行時微調累加漂移
        base_conf = trade.get("confidence") if trade.get("confidence") is not None else trade.get("confidence_effective", 0.0)
        old_conf = float(base_conf)
        new_conf = old_conf
        adj_reason = ""
        adr_str = ""
        symbol_icon = "[OK]"
        
        if global_all_failed:
            continue
            
        # 1. 檢查是否有獨立 ADR
        adr_data = None
        if stock_id in crawler.TICKER_MAP and stock_id not in ["SOX", "NVDA"]:
            adr_data = crawler.fetch_adr_performance(stock_id)
            
        if adr_data:
            adr_change = adr_data["change_pct"]
            adr_ticker = crawler.TICKER_MAP[stock_id]
            adr_str = f"{adr_ticker} ADR {'+' if adr_change>0 else ''}{adr_change}%"
            
            if adr_change > 3.0:
                new_conf = min(100, old_conf + 10)
                adj_reason = "強勢連動"
                symbol_icon = "[STRONG]"
            elif adr_change >= 1.5:
                new_conf = min(100, old_conf + 5)
                adj_reason = "溫和提升"
                symbol_icon = "[OK]"
            elif adr_change < -3.0:
                new_conf = max(0, old_conf - 15)
                adj_reason = "建議觀望或降低部位"
                symbol_icon = "[ALERT]"
            elif adr_change <= -1.5:
                new_conf = max(0, old_conf - 5)
                adj_reason = "開盤可能承壓"
                symbol_icon = "[WARN]"
        else:
            # 2. 如果沒有獨立 ADR，但屬於電子/半導體類股，參考 SOX/NVDA 代理指標
            if "半導體" in industry or "電子" in industry:
                adr_str = f"半導體情緒 {'+' if proxy_change>0 else ''}{proxy_change:.1f}%"
                if proxy_change > 3.0:
                    new_conf = min(100, old_conf + 5)
                    adj_reason = "情緒代理(強勢)"
                    symbol_icon = "[STRONG]"
                elif proxy_change >= 1.5:
                    new_conf = min(100, old_conf + 2.5)
                    adj_reason = "情緒代理(溫和)"
                    symbol_icon = "[OK]"
                elif proxy_change < -3.0:
                    new_conf = max(0, old_conf - 7.5)
                    adj_reason = "情緒代理(極弱)"
                    symbol_icon = "[ALERT]"
                elif proxy_change <= -1.5:
                    new_conf = max(0, old_conf - 2.5)
                    adj_reason = "情緒代理(承壓)"
                    symbol_icon = "[WARN]"
                
        if new_conf != old_conf or adr_data:
            adjustments.append({
                "stock_id": stock_id,
                "name": trade["name"],
                "old_conf": old_conf,
                "new_conf": new_conf,
                "reason": adj_reason or "雜訊範圍不調整",
                "adr_str": adr_str,
                "icon": symbol_icon
            })
            
            if new_conf != old_conf:
                with get_connection() as conn:
                    conn.execute(
                        "UPDATE trade_records SET confidence_effective = ? WHERE id = ?",
                        (new_conf, trade["id"])
                    )
                
    # 同步更新 CSV (讓今日訊號戰情室也能顯示)
    if adjustments:
        report_progress(70, "同步CSV", f"更新 {len(adjustments)} 筆信心值", task_name="premarket")
        try:
            output_dir = Path("output")
            if output_dir.exists():
                csvs = sorted(output_dir.glob("daily_short_signals_*.csv"), reverse=True)
                if csvs:
                    latest_csv = csvs[0]
                    df = pd.read_csv(latest_csv)
                    for adj in adjustments:
                        mask = df["stock_id"].astype(str) == str(adj["stock_id"])
                        df.loc[mask, "confidence_effective"] = adj["new_conf"]
                    df.to_csv(latest_csv, index=False)
                    print(f"  同步更新 CSV 成功: {latest_csv.name}")
        except Exception as e:
            print(f"  同步更新 CSV 失敗: {e}")
                
    # 產出 Telegram 報告
    report_progress(85, "報告", "產生盤前早報...", task_name="premarket")
    lines = [
        f"[PRE-MARKET] [ADR 快訊] {datetime.now():%Y-%m-%d %H:%M}",
        f"美股收盤：費半 {'+' if sox_change>0 else ''}{sox_change}% / NVDA {'+' if nvda_change>0 else ''}{nvda_change}%",
        ""
    ]
    
    if global_all_failed:
        lines.append("[ALERT] 今日 ADR 資料無法取得，請手動確認美股收盤。系統保留昨日原始信心値。")
    elif adjustments:
        lines.append("昨日訊號狀態更新：")
        
        down_count = 0
        up_count = 0
        for adj in adjustments:
            if adj['new_conf'] < adj['old_conf']: down_count += 1
            if adj['new_conf'] > adj['old_conf']: up_count += 1
            
            reason_str = f"({adj['reason']})" if adj['new_conf'] != adj['old_conf'] else ""
            lines.append(f"{adj['icon']} {adj['stock_id']} {adj['name']} | {adj['adr_str']} | 信心 {adj['old_conf']} -> {adj['new_conf']} {reason_str}")
            
        lines.append("")
        if down_count > up_count and proxy_change < -1.5:
            lines.append("整體建議：半導體族群承壓，降低開盤積極度，等待盤中止穩再進場。")
        elif up_count > down_count and proxy_change > 1.5:
            lines.append("整體建議：美股半導體情緒強勢，可適度提高開盤參與度。")
        else:
            lines.append("整體建議：美股波動平穩，依照原定策略與信心值執行。")
    else:
        lines.append("[OK] 今日無須微調信心値。")
        
    msg = "\n".join(lines)
    print("\n--- Telegram 內容預覽 ---")
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("utf-8", "ignore").decode("cp950", "ignore"))
    print("-------------------------\n")
    
    # 發送通知
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    if token and chat_id:
        try:
            url = f"https://api.telegram.org/bot{token}/sendMessage"
            # 2026-10-11 修復(audit-script / 網路韌性): 舊碼 requests.post 未帶 timeout，
            #   網路抖動時可無限阻塞盤前排程（其他推播點均已帶 timeout）。
            requests.post(
                url,
                json={"chat_id": chat_id, "text": msg, "parse_mode": "Markdown"},
                timeout=15,
            )
            print("  早報發送完成！")
        except Exception as e:
            print(f"  Telegram 發送失敗: {e}")
    else:
        print("  尚未設定 Telegram Token / Chat ID，跳過推播。")

    report_progress(100, "完成", "盤前早報完成", task_name="premarket")

if __name__ == "__main__":
    generate_premarket_brief()
