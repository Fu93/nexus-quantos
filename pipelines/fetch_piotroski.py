#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / fetch_piotroski.py
Piotroski F-Score 抓取與計算 (外部研究 策略B)
================================================================
9 項會計品質打分(0-9), 升級 ROE 防禦過濾, 避開「ROE被借貸/增發灌水」。
資料: FinMind (損益 FinancialStatements + 資產負債 BalanceSheet + 現金流 CashFlows)
公告日對齊(防前視): 財報期+次季末

9 項:
  1 正ROA(淨利>0) 2 正OCF(營運現金流>0) 3 ROA改善 4 OCF>淨利(應計品質)
  5 降槓桿(長期借款降) 6 流動性升(流動比升) 7 不增發(股本未增) 8 毛利改善 9 資產周轉升

輸出: data/piotroski_monthly.json {code: [(ym, fscore), ...]}
用法: python3 fetch_piotroski.py [--codes a,b,c] [--out path]
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, json, time, urllib.request
from collections import defaultdict
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

def _offline():
    return os.getenv("QUANTOS_FROZEN_DEMO") == "1" or os.getenv("QUANTOS_OFFLINE") == "1"


def _token():
    if _offline():
        return ""
    env_path = os.path.expanduser("~/.config/finmind/env")
    try:
        with open(env_path, encoding="utf-8") as stream:
            for record in stream:
                line = record.strip()
                if line.startswith("FINMIND_TOKEN="):
                    return line.split("=", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return os.environ.get("FINMIND_TOKEN", "")


def _finmind(ds, code, start="2018-01-01", retries=2):
    if _offline():
        return []
    from urllib.parse import urlencode
    url = "https://api.finmindtrade.com/api/v4/data?" + urlencode(
        {"dataset": ds, "data_id": code, "start_date": start, "token": _token()}
    )
    for a in range(retries+1):
        try:
            r = json.loads(urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0'}),timeout=25).read())
            if r.get('msg')=='success': return r.get('data',[])
        except (json.JSONDecodeError, ValueError, OSError, KeyError): pass
        time.sleep(0.8+a)
    return []

def _avail_month(report_date):
    """財報期→可用月(發布期限, 防前視):
    Q1→5月(5/15屆期) Q2→8月(8/14) Q3→11月(11/14) Q4年報→次年3月(3/31屆期)。
    FIX(前視漏洞審計): 原為「次季初」(Q1→4月 較發布期限早約1個月), 依專案硬約束改為發布月。"""
    y = int(report_date[:4]); m = int(report_date[5:7])
    q = (m-1)//3 + 1
    if q == 4:
        return "%04d-03" % (y+1)
    nm = q*3 + 2  # Q1→5, Q2→8, Q3→11
    ny = y + nm//12; nm = nm%12
    if nm==0: ny+=1; nm=12
    return f"{ny:04d}-{nm:02d}"

def get_fscore(code, use_cache=True):
    """計算單檔 F-Score 季序列, 回傳 [(ym, fscore), ...]
    優先讀取本地 data/piotroski_monthly.json 快取, 降低網路延遲與避免 API 限流退化。"""
    clean_code = str(code).strip().upper().removesuffix(".TWO").removesuffix(".TW")
    if clean_code.lstrip("^") in ("TAIEX", "TWII", "TWOII"):
        return []
    cache_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "piotroski_monthly.json")
    if use_cache and os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                c_data = json.load(f)
                if clean_code in c_data and c_data[clean_code]:
                    return [(x[0], int(x[1])) for x in c_data[clean_code]]
        except Exception:
            pass

    if _offline():
        return []
    fin = _finmind("TaiwanStockFinancialStatements", clean_code)
    bal = _finmind("TaiwanStockBalanceSheet", clean_code)
    cf = _finmind("TaiwanStockCashFlowsStatement", clean_code)
    if not (fin and bal):
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    c_data = json.load(f)
                    if clean_code in c_data:
                        return [(x[0], int(x[1])) for x in c_data[clean_code]]
            except Exception:
                pass
        return []
    # 各表 key 為財報期
    def keymap(data, type_map):
        out = {}
        for x in data:
            t = x.get('type'); d = x.get('date')
            if t in type_map and d:
                out.setdefault(d, {})[type_map[t]] = x.get('value')
        return out
    fin_k = keymap(fin, {'IncomeAfterTaxes':'ni','Revenue':'rev','GrossProfit':'gp'})
    bal_k = keymap(bal, {'TotalAssets':'ta','CurrentAssets':'ca','CurrentLiabilities':'cl',
                          'LongtermBorrowings':'lb','OrdinaryShare':'sh'})
    # OCF: 用兩種都試
    cf_ocf = {}
    for x in cf:
        if x.get('type') in ('CashFlowsFromOperatingActivities','NetCashInflowFromOperatingActivities') and x.get('date'):
            cf_ocf[x['date']] = x.get('value')
    periods = sorted(set(fin_k) & set(bal_k))
    out = []
    for i, p in enumerate(periods):
        if i==0: continue
        prev = periods[i-1]
        F = fin_k[p]; B = bal_k[p]; Bp = bal_k.get(prev,{})
        ni, rev, gp = F.get('ni'), F.get('rev'), F.get('gp')
        ta, ca, cl, lb, sh = B.get('ta'), B.get('ca'), B.get('cl'), B.get('lb'), B.get('sh')
        ta_p, cl_p, lb_p, sh_p, gp_p = Bp.get('ta'), Bp.get('cl'), Bp.get('lb'), Bp.get('sh'), (fin_k.get(prev,{}).get('gp'))
        ocf = cf_ocf.get(p)
        if not all(x is not None for x in [ni, rev, ta, ta_p]) or ta<=0 or ta_p<=0: continue
        score = 0
        # 1 ROA 正
        if ni > 0: score += 1
        # 2 OCF 正
        if ocf is not None and ocf > 0: score += 1
        # 3 ROA 改善
        roa = ni/ta; roa_p = (fin_k.get(prev,{}).get('ni') or 0)/ta_p if ta_p>0 else 0
        if roa > roa_p: score += 1
        # 4 OCF > 淨利
        if ocf is not None and ni is not None and ocf > ni: score += 1
        # 5 降槓桿
        if lb is not None and lb_p is not None and lb < lb_p: score += 1
        # 6 流動性升
        if ca is not None and cl is not None and ta_p>0:
            cur = ca/cl if cl else 0; cur_p = (Bp.get('ca') or 0)/(cl_p or 1) if cl_p else 0
            if cur > cur_p: score += 1
        # 7 不增發
        if sh is not None and sh_p is not None and sh <= sh_p: score += 1
        # 8 毛利改善
        if gp is not None and gp_p is not None:
            rev_p = fin_k.get(prev,{}).get('rev')
            if rev_p and rev:
                if (gp/rev) > (gp_p/rev_p): score += 1
            elif rev and gp > gp_p:
                score += 1
        # 9 資產周轉升
        if rev is not None and rev/ta > (fin_k.get(prev,{}).get('rev') or 0)/ta_p: score += 1
        out.append((_avail_month(p), score))
    return out

def main(args=None):
    if args is None:
        args = sys.argv[1:]
    try:
        pool = json.load(open("data/universe_100.json"))
        codes = [s["code"] for s in pool]
    except (json.JSONDecodeError, ValueError, OSError, KeyError): codes = ["2330"]
    if "--codes" in args: codes = [c.strip() for c in args[args.index("--codes")+1].split(",") if c]
    out_path = "data/piotroski_monthly.json"
    if "--out" in args: out_path = args[args.index("--out")+1]
    print(f"Piotroski F-Score 抓取 | {len(codes)} 檔")
    if not _token():
        print("無 TOKEN 或離線模式")
        return
    all_fs = {}
    ok=0
    for code in codes:
        try:
            s = get_fscore(code)
            if s: all_fs[code]=s; ok+=1; print(f"  {code}: {len(s)}季 (最新{max(s)})")
            else: print(f"  {code}: 無資料")
        except Exception as e: print(f"  {code}: 失敗 {str(e)[:50]}")
        time.sleep(0.9)
    prev = {}
    if os.path.exists(out_path) and os.path.getsize(out_path)>0:
        try:
            with open(out_path, "r", encoding="utf-8") as f_in:
                prev = json.load(f_in)
        except (json.JSONDecodeError, ValueError, OSError, KeyError): prev = {}
    prev.update(all_fs)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(prev, f, ensure_ascii=False)
    print(f"[OK] 完成: 本次{ok}檔 + 既有{len(prev)-ok}檔 = 共{len(prev)}檔, 存 {out_path}")

if __name__ == "__main__":
    main()
