#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / fetch_daily_data.py
「每日預取基本面+法人」— 並行抓取寫入 SQLite, 供 pipeline 讀本地(加速)

解法B/C: 每日盤後跑一次, 把候選池的基本面(PE/殖利率/產業) + 法人買賣超抓進 SQLite,
pipeline 深度分析階段只讀本地, 不再逐檔即時抓 API → 速度+穩定性同時解決。

用法:
  python3 fetch_daily_data.py              # 預取主流清單
  python3 fetch_daily_data.py --codes 3034,2881  # 指定清單
  python3 fetch_daily_data.py --all        # 全市場(慢, 需較久)

DB: scripts/data/market_data.db (SQLite)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, sqlite3, json, urllib.request, ssl
from concurrent.futures import ThreadPoolExecutor, as_completed
from core.db_helper import get_db_connection

DB=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "market_data.db")

def _ctx():
    c=ssl.create_default_context(); c.check_hostname=False; c.verify_mode=ssl.CERT_NONE
    return c
def _http(url, timeout=10):
    req=urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0'})
    if 'tpex' in url:
        with urllib.request.urlopen(req, timeout=timeout, context=_ctx()) as r:
            return json.loads(r.read().decode('utf-8'))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)
def _num(x):
    try:
        s=str(x).replace(',','').replace('－','-').replace('%','').strip()
        if s in ('','-','－','N/A'): return None
        return float(s)
    except (ValueError, TypeError, IndexError): return None

# ── 全市場代號 ──
def get_all_codes():
    """回傳 dict {code: '.TW'/'.TWO'} 全市場"""
    codes={}
    try:
        d=_http("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
        for r in d: codes[r.get('Code')]=".TW"
    except Exception: pass
    try:
        d=_http("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes")
        for r in d: codes[r.get('SecuritiesCompanyCode')]=".TWO"
    except Exception: pass
    return codes

BULK_CACHE = {
    "tw_pe": {},
    "tpex_pe": {},
    "tw_ind": {},
    "tpex_ind": {},
    "tw_inst": {},
    "tpex_inst": {},
    "loaded": False
}

def load_bulk_data():
    """單次取得全市場上市櫃官方 Bulk 數據，建立記憶體對應表，避免重複向交易所發出請求。"""
    if BULK_CACHE["loaded"]:
        return
    # 1. 上市本益比、殖利率與淨值比
    try:
        d = _http("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL")
        if isinstance(d, list):
            for r in d:
                c = r.get('Code')
                if c:
                    BULK_CACHE["tw_pe"][c] = {
                        "pe": _num(r.get('PEratio')),
                        "yield": _num(r.get('DividendYield')),
                        "pb": _num(r.get('PBratio'))
                    }
    except Exception:
        pass

    # 2. 上市產業分類
    try:
        d = _http("https://openapi.twse.com.tw/v1/opendata/t187ap03_L")
        if isinstance(d, list):
            for r in d:
                c = r.get('公司代號')
                if c:
                    BULK_CACHE["tw_ind"][c] = r.get('產業別')
    except Exception:
        pass

    # 3. 上市三大法人 (T86)
    try:
        from datetime import date
        today_s = date.today().strftime('%Y%m%d')
        dd = _http(f"https://www.twse.com.tw/fund/T86?response=json&date={today_s}&selectType=ALLBUT0999", timeout=5)
        if isinstance(dd, dict) and dd.get('stat') == 'OK' and dd.get('data'):
            fld = dd.get('fields', [])
            idx_name = fld.index('三大法人買賣超股數') if '三大法人買賣超股數' in fld else -1
            if idx_name != -1:
                for row in dd['data']:
                    if row and len(row) > idx_name:
                        BULK_CACHE["tw_inst"][str(row[0]).strip()] = _num(row[idx_name])
    except Exception:
        pass

    # 4. 上櫃本益比、殖利率與淨值比
    try:
        d = _http("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis")
        if isinstance(d, list):
            for r in d:
                c = r.get('SecuritiesCompanyCode')
                if c:
                    BULK_CACHE["tpex_pe"][c] = {
                        "pe": _num(r.get('PriceEarningRatio')),
                        "yield": _num(r.get('YieldRatio')),
                        "pb": _num(r.get('PriceBookRatio'))
                    }
    except Exception:
        pass

    # 5. 上櫃產業分類
    try:
        d = _http("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O")
        if isinstance(d, list):
            for r in d:
                c = r.get('SecuritiesCompanyCode')
                if c:
                    BULK_CACHE["tpex_ind"][c] = r.get('SecuritiesIndustryCode')
    except Exception:
        pass

    # 6. 上櫃三大法人
    try:
        d = _http("https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading")
        if isinstance(d, list):
            for r in d:
                c = r.get('SecuritiesCompanyCode')
                if c:
                    inst_val = _num(r.get('ForeignInvestorsIncludeMainlandAreaInvestors-Difference') or
                                    r.get('ForeignInvestorsInclude MainlandAreaInvestors-Difference'))
                    BULK_CACHE["tpex_inst"][c] = inst_val
    except Exception:
        pass

    BULK_CACHE["loaded"] = True
    # 2026-09-29 (debug-deep7): 源失敗可視化 — 靜默空字典會被 downstream 當成「無法人資料」,
    #   上市/上櫃法人覆蓋率差異直接扭曲 score_model 的法人 Z 分位。
    _failed=[k for k in ("tw_pe","tpex_pe","tw_inst","tpex_inst") if not BULK_CACHE[k]]
    if _failed:
        print(f"[警告] 官方 Bulk 源失敗或為空: {_failed} (這些欄位本輪將保留 DB 舊值)")

# ── 單檔抓取 (記憶體快速映射) ──
def fetch_one(code, board):
    """回傳 (code, dict公認欄位) 單檔基本面+法人。自 Bulk 記憶體字典查取。"""
    try:
        load_bulk_data()
        fd = None
        inst = None

        if board == ".TWO":
            pe_info = BULK_CACHE["tpex_pe"].get(code)
            if pe_info:
                fd = {
                    "pe": pe_info.get("pe"),
                    "yield": pe_info.get("yield"),
                    "pb": pe_info.get("pb"),
                    "industry": BULK_CACHE["tpex_ind"].get(code)
                }
            inst = BULK_CACHE["tpex_inst"].get(code)
        else:  # 上市
            pe_info = BULK_CACHE["tw_pe"].get(code)
            if pe_info:
                fd = {
                    "pe": pe_info.get("pe"),
                    "yield": pe_info.get("yield"),
                    "pb": pe_info.get("pb"),
                    "industry": BULK_CACHE["tw_ind"].get(code)
                }
            inst = BULK_CACHE["tw_inst"].get(code)

        return code, {"fund": fd, "inst": inst}
    except Exception:
        return code, None

def init_db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    con=get_db_connection(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS market (
        code TEXT PRIMARY KEY, board TEXT, pe REAL, yield REAL, pb REAL,
        industry TEXT, inst_total REAL, fetched_at TEXT)""")
    con.commit(); return con

def main(args=None):
    if args is None:
        args = sys.argv[1:]
    if '--codes' in args:
        items=[(c.strip(), None) for c in args[args.index('--codes')+1].split(',')]
    else:
        all_codes=get_all_codes()
        if '--all' in args:
            items=list(all_codes.items())
        else:
            # 主流清單
            import scanner
            items=[(c, all_codes.get(c,'.TW')) for c in scanner.UNIVERSE]
    # 補 board
    if any(b is None for _,b in items):
        all_codes=get_all_codes()
        items=[(c, all_codes.get(c,'.TW')) for c,_ in items]
    print(f"預先載入全市場官方大包裝數據...")
    load_bulk_data()
    print(f"並行預取 {len(items)} 檔基本面+法人...")
    con=init_db()
    from datetime import datetime
    now=datetime.now().isoformat(timespec='seconds')
    done=0
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs={ex.submit(fetch_one,c,b):c for c,b in items}
        for f in as_completed(futs):
            code=futs[f]
            try:
                code2,data=f.result()
                if data and data.get('fund'):
                    fd=data['fund']
                    board=items[[c for c,_ in items].index(code)][1] if code in [c for c,_ in items] else '.TW'
                    # 2026-09-29 修復(debug-deep7): 原 INSERT OR REPLACE 在法人源(T86/TPEx)抓取
                    #   失敗或尚未發布時, 以 inst=NULL 整列覆寫 — 把昨日成功抓到的 inst_total
                    #   抹成 NULL, 法人因子(權重0.15)靜默歸零且當日無重試。改 UPSERT+COALESCE:
                    #   新值為 NULL 時保留舊值(有舊值 > 無值)。
                    con.execute("""INSERT INTO market VALUES(?,?,?,?,?,?,?,?)
                        ON CONFLICT(code) DO UPDATE SET
                            board=excluded.board,
                            pe=COALESCE(excluded.pe, market.pe),
                            yield=COALESCE(excluded.yield, market.yield),
                            pb=COALESCE(excluded.pb, market.pb),
                            industry=COALESCE(excluded.industry, market.industry),
                            inst_total=COALESCE(excluded.inst_total, market.inst_total),
                            fetched_at=excluded.fetched_at""",
                        (code, board, fd.get('pe'), fd.get('yield'), fd.get('pb'), fd.get('industry'),
                         data.get('inst'), now))
                    done+=1
            except Exception: pass
    con.commit(); con.close()
    print(f"[OK] 完成, {done}/{len(items)} 檔寫入 {DB}")

if __name__=="__main__":
    main()
