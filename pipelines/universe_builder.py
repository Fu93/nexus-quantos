#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / universe_builder.py
「動態股票池」— 核心池 + 衛星池，每日自動更新，取代寫死43檔。

量化規範(13:51)。核心思想: 從全市場快照粗篩，不逐檔抓Yahoo(避免慢)。
  - 核心池: 當日成交額高 = 大型流通股(產業龍頭)
  - 衛星池: 當日強勢動能股(漲幅大/量增)

資料源(TWSE/TPEx 官方 openapi, 各1次):
  上市: exchangeReport/STOCK_DAY_ALL  (Code/Name/TradeValue/ClosingPrice/Change)
  上櫃: tpex_mainboard_daily_close_quotes (SecuritiesCompanyCode/TransactionAmount/Close/Change)

用法:
  python3 universe_builder.py          # 建池, 寫入 data/universe.json + SQLite
  python3 universe_builder.py --size 300  # 上限300檔
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, json, time, sqlite3, urllib.request, ssl
from core.db_helper import get_db_connection
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

DATA=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

DB=os.path.join(DATA, "universe.db")
def _ctx():
    c=ssl.create_default_context(); c.check_hostname=False; c.verify_mode=ssl.CERT_NONE
    return c
def _http(url, ctx=False, timeout=25, retries=3):
    import http.client
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
            c = _ctx() if ctx else None
            with urllib.request.urlopen(req, timeout=timeout, context=c) as r:
                raw = b''
                try:
                    while True:
                        chunk = r.read(65536)
                        if not chunk:
                            break
                        raw += chunk
                except http.client.IncompleteRead as ie:
                    raw = ie.partial
                return json.loads(raw.decode('utf-8', errors='ignore'))
        except Exception as e:
            if attempt < retries - 1:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise e

# ── 過濾: 排除ETF/權證/特別股/期貨 ──
def _is_stock(code, name=""):
    if not code or not code[:4].isdigit(): return False
    if len(code)!=4 and len(code)!=6: return False
    if code.startswith(('0','9')): return False     # 0=特別/權證, 9=ETF/ETN
    return True

def build(size=300, min_trade_value=50_000_000):
    """回傳 list[{code, name, board, close, change, trade_value}]"""
    stocks=[]
    # ── 上市 (優先抓取證交所即時官方盤後 open_data CSV，防止 OpenAPI 快取延遲) ──
    try:
        url_twse_live = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY_ALL?response=open_data"
        req = urllib.request.Request(url_twse_live, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
        import csv, io
        raw_csv = urllib.request.urlopen(req, timeout=15).read().decode('utf-8', errors='ignore')
        reader = csv.reader(io.StringIO(raw_csv))
        rows = list(reader)
        if len(rows) > 10:
            for r in rows[1:]:
                if len(r) >= 10:
                    code = str(r[1]).strip().strip('=').strip('"')
                    name = str(r[2]).strip().strip('"')
                    if not _is_stock(code, name): continue
                    try: tv = float(str(r[4]).replace(',', ''))
                    except (ValueError, TypeError, IndexError): tv = 0.0
                    try: close_val = _f(r[8])
                    except (ValueError, TypeError, IndexError): close_val = None
                    try: chg_val = _f(r[9])
                    except Exception: chg_val = None
                    stocks.append({"code": code, "name": name, "board": ".TW",
                                   "close": close_val, "change": chg_val,
                                   "trade_value": tv})
        else:
            raise RuntimeError("TWSE CSV returned empty rows")
    except Exception as e:
        # Fallback to OpenAPI
        try:
            d = _http("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
            for r in d:
                code = r.get('Code','')
                if not _is_stock(code, r.get('Name','')): continue
                try: tv = float(str(r.get('TradeValue','0')).replace(',',''))
                except (ValueError, TypeError, IndexError): tv = 0.0
                stocks.append({"code": code, "name": r.get('Name',''), "board": ".TW",
                               "close": _f(r.get('ClosingPrice')), "change": _f(r.get('Change')),
                               "trade_value": tv})
        except Exception as e2:
            print(f"[WARN] 上市抓取失敗: {e2}")
    # ── 上櫃 ──
    try:
        d=_http("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes", ctx=True)
        for r in d:
            code=r.get('SecuritiesCompanyCode','')
            if not _is_stock(code, r.get('CompanyName','')): continue
            try: tv=float(str(r.get('TransactionAmount','0')).replace(',',''))
            except (ValueError, TypeError, IndexError): tv=0.0
            stocks.append({"code":code,"name":r.get('CompanyName',''),"board":".TWO",
                           "close":_f(r.get('Close')),"change":_f(r.get('Change')),
                           "trade_value":tv})
    except Exception as e:
        print(f"[WARN] 上櫃抓取失敗: {e}")
    # 去重
    seen=set(); uniq=[]
    for s in stocks:
        if s['code'] not in seen: seen.add(s['code']); uniq.append(s)
    # ── 核心池: 成交額排序(大型流通股) ──
    core=[s for s in uniq if s['trade_value']>=min_trade_value]
    core.sort(key=lambda x:-x['trade_value'])
    core=core[:int(size*0.8)]
    # ── 衛星池: 潛在動能(當日漲幅≥2%或成交額放大) — 真正的強度/續勢過濾在 pipeline stage1(利用已抓資料) ──
    sat=[s for s in uniq if s not in core and (
        (s['change'] is not None and s['change']>=2.0) or s['trade_value']>=30_000_000
    ) and s['trade_value']>=10_000_000]
    sat.sort(key=lambda x:-(x['change'] if x['change'] is not None else 0))
    # 若太多, 取動能/成交額混合排序前 N (兩項都取負號 = 越大越前)
    sat.sort(key=lambda x:-(x['change'] if x['change'] is not None else 0)*0.6
             - (x['trade_value']/1e7)*0.4)
    sat=sat[:int(size*0.2)]
    return core, sat, uniq

def _f(x):
    try: return float(str(x).replace(',','').replace('%',''))
    except (ValueError, TypeError, IndexError): return None


def _trade_date_or_today() -> str:
    """pool_history 的日期鍵 — 盤後取最近一個交易日, 盤中/休市日則取今日。

    2026-09-30 (debug-deep12): 不直接用 date.today()。當日若尚未收盤, 快照只是盤中
    殘缺資料, 會讓 PIT 回測在該日用到不完整的成分。
    """
    try:
        from core.trading_calendar import is_trading_day
        from datetime import datetime
        tp = datetime.now()
        if is_trading_day(tp.date()) and tp.hour >= 14:
            return tp.strftime('%Y-%m-%d')
        if not is_trading_day(tp.date()):
            # 休市日: 回填到最近一個交易日 (避免快照出現空洞)
            from core.trading_calendar import previous_trading_day
            return previous_trading_day(tp.date()).strftime('%Y-%m-%d')
    except Exception:
        pass
    import time as _t
    return _t.strftime('%Y-%m-%d')

def save(core, sat):
    os.makedirs(DATA, exist_ok=True)
    pool=core+sat
    # 寫 SQLite
    con=get_db_connection(DB)
    # 2026-09-30 新增(debug-deep12): pool_history 累積快照 (append-only)。
    #   舊碼只有 `pool` 一張當日快照表且每次 DROP 重建 → 系統沒有「過去某天有哪些股票」
    #   的任何紀錄, 導致所有回測只能用「今天」的成分做樣本 (存續者偏差:
    #   已下市/被併購的標的整個從樣本消失, 而消失的多半是表現差的樣本,
    #   因子 IC 與 Q5-Q1 spread 因此被系統性灌水)。
    #   有了這張累積表, core/backtest_score_validator.load_pit_universe 才能真正消除偏差。
    con.execute("""CREATE TABLE IF NOT EXISTS pool_history (
                   date TEXT NOT NULL,
                   code TEXT NOT NULL,
                   name TEXT, board TEXT, close REAL, change REAL, trade_value REAL,
                   tier TEXT, captured_at TEXT,
                   PRIMARY KEY (date, code))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_pool_history_date ON pool_history(date)")
    con.execute("DROP TABLE IF EXISTS pool")   # 當日快照仍維持「只留今天」語意
    con.execute("""CREATE TABLE pool (code TEXT PRIMARY KEY, name TEXT, board TEXT,
                   close REAL, change REAL, trade_value REAL, tier TEXT)""")
    for s in core:
        con.execute("INSERT INTO pool VALUES(?,?,?,?,?,?,?)",
                    (s['code'],s['name'],s['board'],s['close'],s['change'],s['trade_value'],'core'))
    for s in sat:
        con.execute("INSERT INTO pool VALUES(?,?,?,?,?,?,?)",
                    (s['code'],s['name'],s['board'],s['close'],s['change'],s['trade_value'],'satellite'))
    # ── 累積快照 (同日重跑以 UPSERT 覆寫, 保留單一交易日一份) ──
    _today = _trade_date_or_today()
    _now = time.strftime('%Y-%m-%d %H:%M:%S')
    hist=[]
    for s in pool:
        hist.append((_today, s['code'], s['name'], s['board'], s['close'],
                     s['change'], s['trade_value'], s.get('tier',''), _now))
    con.executemany(
        "INSERT INTO pool_history (date, code, name, board, close, change, trade_value, tier, captured_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(date, code) DO UPDATE SET"
        "   name=excluded.name, board=excluded.board, close=excluded.close,"
        "   change=excluded.change, trade_value=excluded.trade_value,"
        "   tier=excluded.tier, captured_at=excluded.captured_at",
        hist)
    con.commit()
    try:
        _days = con.execute("SELECT COUNT(DISTINCT date) FROM pool_history").fetchone()[0]
    except Exception:
        _days = 0
    con.close()
    # 寫 JSON
    with open(os.path.join(DATA,"universe.json"),"w",encoding="utf-8") as f:
        json.dump({"core":core,"satellite":sat,"generated":time.strftime('%Y-%m-%d %H:%M')}, f, ensure_ascii=False)
    print(f"[OK] 股票池: 核心{len(core)} + 衛星{len(sat)} = {len(pool)}檔 → data/universe.json")
    print(f"[OK] PIT 累積快照: {len(pool)} 檔寫入 pool_history (累計 {_days} 個交易日) — "
          f"回測可據此消除存續者偏差")
    return pool

def load_pool():
    """讀取已建池的代號清單(給 pipeline 用). 回傳 [(code, sym), ...]"""
    try:
        with open(os.path.join(DATA,"universe.json"),encoding="utf-8") as f:
            d=json.load(f)
        return [(s['code'], s['code']+s['board']) for s in d.get('core',[])+d.get('satellite',[])]
    except Exception:
        return []

def export_pit_universe(as_of: str | None = None, out_path: str | None = None) -> str | None:
    """匯出 point-in-time universe 清單, 供 core/backtest_score_validator 使用。

    2026-09-30 新增(debug-deep12)。回測的存續者偏差根因是「樣本只能取自今天的
    tw_cache」。這支把 pool_history 累積表轉成回測引擎吃得懂的清單檔:
    取 <= as_of 當天曾經進過池的**所有**代號 (聯集), 因為回測會在多個時點取樣,
    任一時點的正確成分是「當時仍存在且曾被納入」的聯集 ——
    這仍非完美的 PIT (會納入 as_of 之後才進池的標的), 但至少**不會漏掉已下市的標的**
    (只要它曾被建池過), 相較原本只用今日成分已是實質改善。
    累積夠多交易日後即可做更嚴格的逐日切片。

    回傳寫出的檔案路徑; 無資料回 None。
    """
    if not os.path.exists(DB):
        return None
    con = get_db_connection(DB)
    try:
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pool_history'"
                       ).fetchone() is None:
            return None
        if as_of:
            rows = con.execute(
                "SELECT DISTINCT code FROM pool_history WHERE date <= ? ORDER BY code", (as_of,)
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT DISTINCT code FROM pool_history ORDER BY code").fetchall()
    except Exception:
        return None
    finally:
        con.close()
    codes = [r[0] for r in rows if r and r[0]]
    if not codes:
        return None
    out_path = out_path or os.path.join(DATA, "pit_universe.txt")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    header = (f"# point-in-time universe (由 pool_history 匯出, as_of={as_of or '全部'})\n"
              f"# 檔案每行一個代號; 供 core.backtest_score_validator.load_pit_universe() 讀取\n")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(codes) + "\n")
    return out_path


def pool_history_stats() -> dict:
    """pool_history 累積概況 (供健康檢查/報告)"""
    if not os.path.exists(DB):
        return {"available": False}
    con = get_db_connection(DB)
    try:
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pool_history'"
                       ).fetchone() is None:
            return {"available": False}
        days, rows = con.execute(
            "SELECT COUNT(DISTINCT date), COUNT(*) FROM pool_history").fetchone()
        rng = con.execute(
            "SELECT MIN(date), MAX(date) FROM pool_history").fetchone()
        codes = con.execute("SELECT COUNT(DISTINCT code) FROM pool_history").fetchone()[0]
        return {"available": True, "trading_days": days, "rows": rows,
                "distinct_codes": codes, "from": rng[0], "to": rng[1]}
    except Exception as e:
        return {"available": False, "error": str(e)}
    finally:
        con.close()


if __name__=="__main__":
    args=sys.argv[1:]
    size=300
    if '--size' in args:
        idx = args.index('--size')
        if idx + 1 < len(args) and args[idx + 1].isdigit():
            size = int(args[idx + 1])
    core,sat,all_=build(size=size)
    pool=save(core,sat)
    if '--export-pit' in args:
        idx = args.index('--export-pit')
        as_of = args[idx + 1] if (idx + 1 < len(args) and not args[idx + 1].startswith('-')) else None
        p = export_pit_universe(as_of)
        print(f"[OK] PIT 清單匯出 → {p}")
    print("[統計] pool_history:", pool_history_stats())
    print(f"全市場掃過 {len(all_)} 檔")
    print("\n核心池TOP10(成交額):")
    for s in core[:10]:
        print(f"  {s['code']} {s['name']} 收{s['close']} 成交額{s['trade_value']/1e8:.1f}億")
    print(f"\n衛星池TOP5(漲幅):")
    for s in sat[:5]:
        print(f"  {s['code']} {s['name']} 漲{s['change']}% 收{s['close']}")
