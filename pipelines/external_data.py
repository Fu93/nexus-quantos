#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
台股/加密 外部資料整合 (twstock-technical / external_data.py)
純 urllib 實作, 零外部相依。

提供兩個外部資料源, 補強 analyze.py / tw_technical.py:
  1. FinMind 即時行情快照(約10秒更新): 開高低收 + 五檔買賣價量 + 漲跌幅 + 量比
  2. FinMind 財報(季): EPS/毛利/淨利/營收, 作為基本面備援

Token 從環境變數讀取 (不寫死在程式碼):
  export FINMIND_TOKEN="你的token"

若未設 token, 函式優雅降級回傳 None + 提示, 不崩潰。
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, json, urllib.request, urllib.parse

BASE = "https://api.finmindtrade.com/api/v4"

def _token():
    t = os.environ.get("FINMIND_TOKEN", "").strip()
    return t or None

def _get(path, params, token):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Authorization": f"Bearer {token}",
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)

# ─────────── 即時行情快照 ───────────
def realtime_snapshot(stock_id):
    """回傳 dict 或 None。需要 FINMIND_TOKEN (Sponsor 功能)。"""
    tok = _token()
    if not tok:
        return None
    try:
        d = _get("/taiwan_stock_tick_snapshot",
                 {"data_id": stock_id}, tok)
        rows = d.get("data") or []
        if not rows:
            return None
        r = rows[0]
        return {
            "stock_id": r.get("stock_id"),
            "date": r.get("date"),
            "open": r.get("open"),
            "high": r.get("high"),
            "low": r.get("low"),
            "close": r.get("close"),
            "change_price": r.get("change_price"),
            "change_rate": r.get("change_rate"),
            "volume": r.get("volume"),
            "total_volume": r.get("total_volume"),
            "volume_ratio": r.get("volume_ratio"),
            "buy_price": r.get("buy_price"),
            "buy_volume": r.get("buy_volume"),
            "sell_price": r.get("sell_price"),
            "sell_volume": r.get("sell_volume"),
            "average_price": r.get("average_price"),
        }
    except Exception:
        return None

# ─────────── 財報(季) ───────────
def financial_statement(stock_id, start_date=None):
    """回傳 dict: 最新一季的 EPS/毛利/淨利/營收, 或 None。"""
    tok = _token()
    if not tok:
        return None
    try:
        p = {"dataset": "TaiwanStockFinancialStatements",
             "data_id": stock_id}
        # 沒給 start_date 時預設取近 2 年, 避免 API 回傳過多/分頁問題
        if start_date:
            p["start_date"] = start_date
        else:
            from datetime import date, timedelta
            p["start_date"] = (date.today()-timedelta(days=730)).strftime("%Y-%m-%d")
        d = _get("/data", p, tok)
        rows = d.get("data") or []
        if not rows:
            return None
        # 依日期分組, 取最新一季
        by_date = {}
        for r in rows:
            by_date.setdefault(r["date"], []).append(r)
        latest = max(by_date.keys())
        rec = {r["type"]: r["value"] for r in by_date[latest]}
        def v(key):
            return rec.get(key)
        out = {"date": latest, "stock_id": stock_id}
        out["EPS"] = v("EPS")
        out["Revenue"] = v("Revenue")          # 營業收入
        out["GrossProfit"] = v("GrossProfit")  # 毛利
        out["IncomeAfterTaxes"] = v("IncomeAfterTaxes")  # 本期淨利
        return out
    except Exception:
        return None

# ─────────── 主程式(測試) ───────────
if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("用法: python3 external_data.py 2330|6907 [--rt|--fin]"); sys.exit(1)
    sid = sys.argv[1]
    mode = sys.argv[2] if len(sys.argv) > 2 else "--both"
    if not _token():
        print("[WARN] 未設定 FINMIND_TOKEN 環境變數。請先: export FINMIND_TOKEN=你的token")
        print("   (免費取得: https://finmindtrade.com/ 註冊後在個人頁面複製 token)")
        sys.exit(0)
    if mode in ("--rt", "--both"):
        rt = realtime_snapshot(sid)
        if rt:
            print(f"[即時快照] {rt['stock_id']} {rt['date']}")
            print(f"  最新 {rt['close']}  開 {rt['open']} 高 {rt['high']} 低 {rt['low']}")
            print(f"  漲跌 {rt['change_price']} ({rt['change_rate']}%)  量比 {rt['volume_ratio']}")
            print(f"  買五檔 {rt['buy_price']}x{rt['buy_volume']}  賣五檔 {rt['sell_price']}x{rt['sell_volume']}")
        else:
            print("[即時快照] 無資料(可能需要 Sponsor 權限)")
    if mode in ("--fin", "--both"):
        fin = financial_statement(sid)
        if fin:
            print(f"[財報] {fin['stock_id']} 最新季 {fin['date']}")
            print(f"  EPS {fin['EPS']}  營收 {fin['Revenue']}  毛利 {fin['GrossProfit']}  稅後淨利 {fin['IncomeAfterTaxes']}")
        else:
            print("[財報] 無資料")
