#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / fetch_roe_finmind.py
從 FinMind 抓取季度 ROE (Phase 1 資料預備 — FinMind 免費版)
================================================================
量化規範框架:
  - 用 FinMind TaiwanStockFinancialStatements (免費, 需 token)
  - 淨利(IncomeAfterTaxes) + 權益(EquityAttributableToOwnersOfParent) 算 ROE
  - 公告日對齊(防前視偏差): 財報期 + 次季末(台股 Q1財報5月中公告, 保守用5月底)
  - 輸出每月末「真正可用」的 ROE 時間序列

用法: python3 fetch_roe_finmind.py [--codes 2330,2454,..] [--out data/roe_monthly.json]
token: 讀 ~/.config/finmind/env
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, json, re, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

def _load_token():
    p = os.path.expanduser("~/.config/finmind/env")
    if os.path.exists(p):
        with open(p) as f:
            for line in f:
                m = re.match(r"FINMIND_TOKEN=(.+)", line.strip())
                if m:
                    return m.group(1).strip().strip("'\"").strip()
    return os.environ.get("FINMIND_TOKEN", "")

TOKEN = _load_token()

def _finmind(dataset, code, start_date, retries=2):
    """抓 FinMind 資料(帶token)。"""
    if not TOKEN:
        raise RuntimeError("FINMIND_TOKEN 未設定")
    url = (f"https://api.finmindtrade.com/api/v4/data?dataset={dataset}"
           f"&data_id={code}&start_date={start_date}&token={TOKEN}")
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            r = json.loads(urllib.request.urlopen(req, timeout=25).read())
            if r.get("msg") == "success":
                return r.get("data", [])
            raise RuntimeError(f"FinMind 回傳 {r.get('msg')}, status={r.get('status')}")
        except Exception:
            if attempt < retries:
                time.sleep(1.0 + attempt)
            else:
                raise

# ── 公告日對齊: 財報期 → 真正可用月(保守: 次季末) ──
def _available_month(report_date):
    """
    依財報期給「保守可用的月份」(YYYY-MM)。
    台股財報公告期限:
      Q1(03-31) → 5/15 前 → 可用於 5月底(05)
      Q2(06-30) → 8/14 前 → 可用於 8月底(08)
      Q3(09-30) → 11/14前 → 可用於 11月底(11)
      Q4(12-31) → 次年 3/31 前 → 可用於 次年 3月底(03)
    """
    y = int(report_date[:4]); m = int(report_date[5:7]); q = (m - 1) // 3 + 1
    if q == 4:
        return f"{y + 1:04d}-03"
    nm = q * 3 + 2  # Q1->05, Q2->08, Q3->11
    return f"{y:04d}-{nm:02d}"

def get_roe_series(code, start_date="2018-01-01"):
    """
    抓單一股票全季財報, 算出每季 ROE(年化), 依公告日對齊到可用月。
    注意: 淨利用 FinancialStatements 的 IncomeAfterTaxes,
          權益用 BalanceSheet 的 EquityAttributableToOwnersOfParent(兩端點欄位對應不同!).
    回傳 [(available_ym, roe_value), ...] 從舊到新。
    """
    # 淨利(期間數) — FinancialStatements
    fin = _finmind("TaiwanStockFinancialStatements", code, start_date)
    # 權益(時點數) — BalanceSheet
    bal = _finmind("TaiwanStockBalanceSheet", code, start_date)
    inc = {x["date"]: x["value"] for x in fin if x["type"] == "IncomeAfterTaxes"}
    # 權益欄位名稱因公司而異: 優先母權益, 缺則 fallback 到總權益(Equity)
    _eq_raw = {x["date"]: x["value"] for x in bal if x["type"] == "EquityAttributableToOwnersOfParent"}
    if not _eq_raw:
        _eq_raw = {x["date"]: x["value"] for x in bal if x["type"] == "Equity"}
    eq = _eq_raw
    # 依財報期排序, 算 ROE = 季度淨利*4 / 平均權益(年化)
    periods = sorted(set(inc.keys()) & set(eq.keys()))
    out = []
    for i, p in enumerate(periods):
        if i == 0: continue  # 需前一季權益算平均
        prev = periods[i - 1]
        ni = inc[p]
        e_now = eq[p]; e_prev = eq.get(prev)
        if not e_now or not e_prev or e_now <= 0 or e_prev <= 0:
            continue
        avg_eq = (e_now + e_prev) / 2
        q_roe = ni / avg_eq * 100
        annual = q_roe * 4        # 年化 ROE
        av_ym = _available_month(p)
        out.append((av_ym, round(annual, 3)))
    return out

def main(args=None):
    if args is None:
        args = sys.argv[1:]
    try:
        pool = json.load(open("data/universe_100.json"))
        codes = [s["code"] for s in pool]
    except Exception:
        codes = ["2330"]
    if "--codes" in args:
        i = args.index("--codes")
        codes = [c.strip() for c in args[i + 1].split(",") if c.strip()]
    out_path = "data/roe_monthly.json"
    if "--out" in args:
        out_path = args[args.index("--out") + 1]

    print(f"FinMind ROE 抓取 | {len(codes)} 檔 | 公告日對齊 | 年化ROE")
    if not TOKEN:
        print("[WARN] 無 FINMIND_TOKEN, 中止"); return

    all_roe = {}
    ok = 0
    for code in codes:
        try:
            series = get_roe_series(code)
            if series:
                all_roe[code] = series
                ok += 1
                print(f"  {code}: {len(series)} 季ROE (最新{series[-1][0]}={series[-1][1]}%)")
            else:
                print(f"  {code}: 無資料")
        except Exception as e:
            print(f"  {code}: 失敗 {str(e)[:60]}")
        time.sleep(0.9)

    os.makedirs("data", exist_ok=True)
    # 合併模式: 保留既有資料(不同代碼), 新增/更新本次代碼
    prev = {}
    if os.path.exists(out_path) and os.path.getsize(out_path)>0:
        try:
            with open(out_path, "r", encoding="utf-8") as f_in:
                prev = json.load(f_in)
        except (json.JSONDecodeError, ValueError, OSError, KeyError): prev = {}
    prev.update(all_roe)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(prev, f, ensure_ascii=False)
    print(f"\n[OK] 完成: 本次{ok}檔 + 既有{len(prev)-ok}檔 = 共{len(prev)}檔, 存 {out_path}")

if __name__ == "__main__":
    main()
