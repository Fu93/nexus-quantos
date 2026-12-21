#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / scanner.py
「台股選股 scanner」— 兩段式篩選買點候選

第一段(輕量快篩, 日線): 抓近 N 日 Yahoo 日K, 只留「日K多頭排列(MA20>MA60) 且 收盤>MA20」的偏多股
第二段(精準確認): 對第一段偏多股跑多週期共振(multiframe), 確認「長+中偏多」→ 才是真正買點候選

範圍可選: 
  --scope mainstream (預設, 主流中大型股清單)
  --scope full       (全市場, 慢, 需較多時間與 API)
  --codes 2330,2317  (自訂清單)

用法:
  python3 scanner.py                  # 主流清單
  python3 scanner.py --codes 2330,2317,2454
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import json, urllib.request, sys, os, subprocess

UA={"User-Agent":"Mozilla/5.0"}

# ─── 主流台股清單 (涵蓋主要產業龍頭/高流動) ───
MAINSTREAM = [
    # 半導體/IC
    "2330","2317","2454","2303","3711","3034","2337","2344","3533","4919",
    # 電子零組件/PCB/被動
    "2327","2313","2308","2379","2451","3017","3044","6409",
    # 系統代工/EMS
    "2356","3231","2382","2357","2377",
    # 面板/光電
    "2409","3481","6116","3008",
    # 網通/伺服器
    "3231","3380","6285","2454",
    # 傳產/金融
    "2891","2881","2882","2002","2412","1101","1301","1326","1216","2912",
    # AI/散熱/伺服器鏈
    "3017","6669","2382","2352","2308",
    # 工具機/其他
    "2317","1590","9933",
]
# 去重且保序
SEEN=set(); UNIVERSE=[]
for c in MAINSTREAM:
    if c not in SEEN:
        SEEN.add(c); UNIVERSE.append(c)

def yahoo_daily(sym, range_="6mo"):
    """抓日K, 回傳 close list"""
    url=f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range={range_}"
    req=urllib.request.Request(url,headers=UA)
    with urllib.request.urlopen(req,timeout=20) as r:
        d=json.load(r)
    q=d["chart"]["result"][0]["indicators"]["quote"][0]
    closes=[x for x in q["close"]]
    # fill None
    out=[]; prev=None
    for x in closes:
        if x is None: out.append(prev)
        else: out.append(x); prev=x
    return out

def sma(vals,p):
    if len(vals)<p: return None
    return sum(vals[-p:])/p

def quick_bull(closes):
    """日線快篩: 收>MA20>MA60(多頭排列) 且 收>MA20"""
    if len(closes)<60: return False, None
    ma20=sma(closes,20); ma60=sma(closes,60)
    if ma20 is None or ma60 is None: return False, None
    return (closes[-1]>ma20>ma60), {"ma20":round(ma20,1),"ma60":round(ma60,1),"close":round(closes[-1],1)}

import threading

_TWO_SET = None
_BOARD_LOCK = threading.Lock()
_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
_CACHE_DIR = os.path.join(_DATA_DIR, "tw_cache")
_UNIVERSE_P = os.path.join(_DATA_DIR, "universe.json")
_TPEX_P = os.path.join(_DATA_DIR, "tpex_codes.json")

def _init_two_set():
    global _TWO_SET
    with _BOARD_LOCK:
        if _TWO_SET is not None and len(_TWO_SET) > 0:
            return _TWO_SET
        codes = set()
        # 1. 優先從本地 universe.json 載入已知板別
        if os.path.exists(_UNIVERSE_P):
            try:
                with open(_UNIVERSE_P, "r", encoding="utf-8") as uf:
                    ud = json.load(uf)
                items = ud.get("core", []) + ud.get("satellite", [])
                for it in items:
                    if isinstance(it, dict) and it.get("board") == ".TWO" and it.get("code"):
                        codes.add(str(it["code"]).strip())
            except Exception:
                pass

        # 2. 從本地 tw_cache 持久化快取中補充已有的 _TWO.json
        if os.path.exists(_CACHE_DIR):
            try:
                for fn in os.listdir(_CACHE_DIR):
                    if fn.endswith("_TWO.json"):
                        c = fn.split("_")[0]
                        if c: codes.add(c)
            except Exception:
                pass

        # 3. 本地持久化 tpex_codes.json (優先 data/, 次之 data/tw_cache/)
        tpex_p = _TPEX_P if os.path.exists(_TPEX_P) else (
            os.path.join(_CACHE_DIR, "tpex_codes.json") if os.path.exists(os.path.join(_CACHE_DIR, "tpex_codes.json")) else _TPEX_P
        )
        if os.path.exists(tpex_p):
            try:
                with open(tpex_p, "r", encoding="utf-8") as tf:
                    saved = json.load(tf)
                if isinstance(saved, list) and len(saved) > 500:
                    codes.update(saved)
            except Exception:
                pass

        # 4. 若收集筆數依然偏少（<300），嘗試線上安全抓取並持久化
        if len(codes) < 300:
            try:
                import ssl
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                req = urllib.request.Request("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes", headers=UA)
                with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
                    chunks = []
                    while True:
                        chunk = r.read(65536)
                        if not chunk: break
                        chunks.append(chunk)
                    d = json.loads(b"".join(chunks).decode("utf-8"))
                    online_codes = [x.get("SecuritiesCompanyCode") for x in d if x.get("SecuritiesCompanyCode")]
                    if online_codes:
                        codes.update(online_codes)
                        os.makedirs(_DATA_DIR, exist_ok=True)
                        with open(_TPEX_P, "w", encoding="utf-8") as tf:
                            json.dump(list(codes), tf)
            except Exception:
                pass

        _TWO_SET = codes
        return _TWO_SET

def board_of(code):
    """判斷上市/上櫃 (多層防護: 檔案快取 -> Universe 映射 -> TPEx持久集合 -> 啟發式兜底)."""
    clean = str(code).upper().replace(".TWO", "").replace(".TW", "").strip()
    # 0. 顯式後綴直接命中
    if str(code).upper().endswith(".TWO"): return ".TWO"
    if str(code).upper().endswith(".TW"): return ".TW"

    # 1. 本地實體快取檔直接命中 (零網路開銷)
    p_two = os.path.join(_CACHE_DIR, f"{clean}_TWO.json")
    if os.path.exists(p_two): return ".TWO"
    p_tw = os.path.join(_CACHE_DIR, f"{clean}_TW.json")
    if os.path.exists(p_tw): return ".TW"

    # 2. TPEx 集合查詢
    s = _TWO_SET if (_TWO_SET is not None and len(_TWO_SET) > 0) else _init_two_set()
    if clean in s:
        return ".TWO"

    # 3. 啟發式兜底: 權威板別註冊中心 (board_registry)
    from core.board_registry import guess_board
    return guess_board(clean)

def main():
    args=sys.argv[1:]
    if '--codes' in args:
        codes=[c.strip() for c in args[args.index('--codes')+1].split(',')]
        scope_txt="自訂清單 "+",".join(codes)
    else:
        codes=UNIVERSE
        scope_txt="主流清單 "+str(len(codes))+" 檔"
    print(f"{'═'*60}")
    print(f"  台股選股 scanner (三段式 + 進場區間)  範圍: {scope_txt}")
    print(f"{'═'*60}")
    # ── 第一段: 日線快篩 ──
    print("\n[第一段] 日線快篩 (收>MA20>MA60 多頭排列)...")
    candidates=[]
    skip_fail=0
    for code in codes:
        board=board_of(code); sym=code+board
        try:
            closes=yahoo_daily(sym)
            bull,info=quick_bull(closes)
            if bull:
                candidates.append((code,sym,info))
                print(f"  [OK] {code} 多頭排列 {info['close']} (MA20 {info['ma20']} / MA60 {info['ma60']})")
        except Exception as e:
            skip_fail+=1
    print(f"  第一段完成: {len(candidates)} 檔偏多, {skip_fail} 檔抓取失敗/無資料")
    if not candidates:
        print("\n  目前無符合日線多頭排列的候選, 無可推薦買點。")
        return
    # ── 第二段: 多週期共振確認 + 信心評分 ──
    print(f"\n[第二段] 多週期共振確認 + 信心評分...")
    pwd=os.path.dirname(os.path.abspath(__file__))
    buy_list=[]; wait_list=[]
    for code,sym,info in candidates:
        print(f"\n───── {code} ({sym}) ─────")
        try:
            r=subprocess.run([sys.executable,os.path.join(pwd,'multiframe.py'),sym],
                             capture_output=True,text=True,timeout=60)
            out=r.stdout if r.returncode==0 else r.stderr
            print(out.strip())
            if "三層多頭" in out or "長+中共振" in out:
                # 算進場區 + 信心分
                zone=compute_entry_zone(sym)
                conf=compute_confidence(sym, zone, out)
                buy_list.append({"code":code,"sym":sym,"info":info,"zone":zone,"conf":conf})
            else:
                wait_list.append(code)
        except Exception as e:
            print(f"  ({code} 分析失敗: {e})")
    # ── 第三段: 排序 + 報最有信心 5 檔 ──
    topN=5
    print(f"\n{'═'*62}")
    print(f"   買點候選 信心排名 TOP {topN}")
    print(f"{'═'*62}")
    buy_list.sort(key=lambda x: x['conf']['score'], reverse=True)
    if buy_list:
        for rank,item in enumerate(buy_list[:topN],1):
            z=item['zone']; cf=item['conf']
            # [WARN] 修正判定順序: 先看「現價是否已在進場區內」(優先), 再用 rr/mode 判斷
            inside=False; status=""
            if z and z['entry_low'] is not None:
                if z['price']>=z['entry_low'] and z['price']<=z['entry_high']:
                    inside=True; status="[OK] 現價已在進場區內 → 【可考慮進場】"
                elif z['price']<z['entry_low']:
                    status=f"[警告] 現價在進場區下方({z['price']}<{z['entry_low']}) → 【跌破進場區, 小心止損】"
                else:
                    # 現價高於進場區上緣 → 才是真正等回撤
                    status=f"[等待] 離進場區上方({z['price']}>{z['entry_high']}), 盈虧比 {z['rr']}:1 → 【等回撤】"
            print(f"\n  [優選] #{rank} {item['code']} ({item['sym']})  信心分 {cf['score']:.0f}/100")
            print(f"      現價 {z['price']} | 回檔進場區: {z['entry_low']} ~ {z['entry_high']}")
            print(f"      {status}")
            print(f"      信心拆解: {cf['desc']}")
    else:
        print("    無買點候選")
    print(f"    偏多但多週期未共振(觀察): {wait_list if wait_list else '無'}")
    print(f"{'═'*62}")
    # ── 第四段 (optional): --deep → 對 TOP5 自動跑完整 analyze ──
    if '--deep' in args and buy_list:
        print(f"\n{'═'*62}")
        print("  [檢索] 深度分析 (--deep): 對 TOP5 逐一跑完整 analyze (基本面/法人/交易計畫)")
        print(f"{'═'*62}")
        for item in buy_list[:topN]:
            code=item['code']
            print(f"\n═══════════ {code} 完整分析 ═══════════")
            try:
                r=subprocess.run([sys.executable, os.path.join(pwd,'analyze.py'), code, '--multi'],
                                 capture_output=True, text=True, timeout=120)
                print(r.stdout if r.returncode==0 else r.stderr)
            except Exception as e:
                print(f"  ({code} 深度分析失敗: {e})")
    print("\n[警告] 信心分為技術面多因子評分, 僅供參考非投資建議 | 實單前請自行看基本面/法人/風險")

# ── 進場區 v3: 費波納奇回撤 + 多重支撐交疊 (研究強化版) ──
def compute_entry_zone(sym, capital=1_000_000):
    """進場區 v4: 多支撐交匯區 + ATR 動態寬度. 回傳 dict 或 None"""
    try:
        import tw_technical as ta, entryzone_v4 as ez
        dates,o,h,l,c,v=ta.fetch_ohlcv(sym)
        o=ta.clean(o); h=ta.clean(h); l=ta.clean(l); c=ta.clean(c); vv=ta.clean(v)
        z=ez.entry_zone_v4(o,h,l,c,vv, use_120=True)
        if z is None: return None
        # 補技術因子(信心評分用)
        # ── 假跌破偵測 ──
        is_sweep = False
        if len(l) >= 25:
            l_min_prev = min(l[-25:-5])
            if any(x < l_min_prev for x in l[-5:]) and c[-1] > l_min_prev:
                is_sweep = True
        
        dif,dea,hist=ta.macd(c)
        vote=ta.vote_system(c,h,l,vv,dif,dea,hist)
        adx_v,_,_=ta.adx(h,l,c) if len(c)>=28 else ([None]*len(c),[None]*len(c),[None]*len(c))
        rsi=ta.rsi(c)[-1]
        try:
            prev5=[x for x in vv[-6:-1] if x]
            vol_ratio=round(vv[-1]/(sum(prev5)/len(prev5)),2) if prev5 and sum(prev5)>0 else 1.0
        except Exception: vol_ratio=1.0

        # ── MACD 規格策略掃描 ──
        macd_strat = None
        try:
            from core.macd_strategy_engine import MACDStrategyEngine
            macd_strat = MACDStrategyEngine.scan_symbol(dates, o, h, l, c, vv)
        except Exception:
            pass

        z.update({"vote":vote['total'],"adx":round(adx_v[-1],1) if adx_v[-1] else 0,
                  "rsi":round(rsi,1) if rsi else 50,"vol_ratio":vol_ratio,
                  "o1":o[-1], "h1":h[-1], "l1":l[-1], "c1":c[-1], "is_sweep": is_sweep,
                  "macd_strat": macd_strat})
        return z
    except Exception:
        return None

# ── 信心評分 (多因子加權, 借鑑 MTF confluence + 台股多因子選股) ──
def compute_confidence(sym, zone, mtf_out):
    """0-100 信心分。zone=compute_entry_zone結果, mtf_out=多週期輸出文字。"""
    score=0.0; parts=[]
    # ① 多週期共振 (30分)
    if zone is None: return {"score":0, "desc":"數據不足"}
    if "三層多頭" in mtf_out: score+=30; parts.append("三層共振30")
    elif "長+中共振" in mtf_out: score+=22; parts.append("長+中共振22")
    elif "多頭" in mtf_out: score+=15; parts.append("中線偏多15")
    else: score+=5; parts.append("共振弱5")
    
    # [驗證後植入 2026-08-19] 實體K線過濾 (權重 8分)
    # 根據 validate_tw_entity.py，實體突破在 2317/2330 等權值股有顯著 Edge。
    # 插針突破(實體<50%)扣分以防範假突破風險。
    o1, h1, l1, c1 = zone.get('o1'), zone.get('h1'), zone.get('l1'), zone.get('c1')
    if o1 and h1 and l1 and c1:
        candle = h1 - l1
        if candle > 0:
            body_ratio = abs(c1 - o1) / candle
            if body_ratio >= 0.5:
                score += 5; parts.append("實體強突破+5")
            else:
                score -= 3; parts.append("[警告]插針(扣3)")
    
    # ② 趨勢強度 (20分): 三維投票 + ADX
    v_s=zone['vote']
    trend_p = min(10, max(0, (v_s+3)/6*10))  # vote -3~+3 → 0~10
    adx=zone['adx']; adx_p = min(10, max(0, (adx-20)/15*10)) if adx else 0  # ADX>35滿分
    score+=trend_p+adx_p
    # ③ 價格位置 (25分): 離進場區越近越高; 在區內=滿分; 追高太遠=低分
    if zone['entry_low'] and zone['price']>zone['entry_high']:
        dist=(zone['price']-zone['entry_high'])/(zone['entry_high'] or 1)
        pos_p=(25 if dist<=0 else max(0, 25-25*dist*2))  # 距進場區>12.5% → 0分
    elif zone['entry_low'] and zone['price']>=zone['entry_low']:
        pos_p=25  # 在進場區內
    else:
        pos_p=15
    score+=pos_p
    # ④ 動能 (15分): RSI 50-70 最理想, MACD金叉加分
    r=zone['rsi']
    if r and 50<=r<=70: score+=12; parts.append(f"RSI{r}佳")
    elif r and 45<=r<50: score+=8; parts.append(f"RSI{r}中性偏多")
    elif r and r>70: score+=5; parts.append(f"RSI{r}過熱")
    else: score+=6
    if "MACD金叉" in mtf_out: score+=3; parts.append("金叉+3")
    # ⑤ 量能 (10分): 量價配合
    vr=zone['vol_ratio']
    vol_p = 10 if vr and vr>=1.2 else (6 if vr and vr>=1.0 else 4)
    
    # [驗證後植入 2026-08-19] 假跌破(破底翻)偵測
    # 根據 validate_liquidity_sweep.py，6907 等標的在假跌破收回後有極強爆發力。
    if zone.get('is_sweep'):
        score += 10
        parts.append("[防守][警告]假跌破收回(Sweep)+10")

    # ⑥ MACD 規格策略候選與持倉加分與標籤 (依據《MACD 技術分析與交易策略規格》)
    ms = zone.get('macd_strat')
    if ms and ms.get('symbol_status') == 'SIGNAL_PENDING':
        score += 8
        act_strats = '/'.join(ms.get('active_strategies', []))
        parts.append(f"[MACD候選]+8({act_strats})")
    elif ms and ms.get('symbol_status') == 'LONG':
        score += 10
        act_strats = '/'.join(ms.get('active_strategies', []))
        parts.append(f"[MACD突破多頭]+10({act_strats})")

    score+=vol_p; parts.append(f"量比{vr:.1f}({vol_p})")
    return {"score": round(min(100,max(0,score)),1), "desc": " | ".join(parts)}

if __name__=="__main__":
    main()
