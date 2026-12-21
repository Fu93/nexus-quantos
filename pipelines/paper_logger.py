#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paper_logger.py — V1.0 紙上交易日誌(極簡·唯讀·純記錄) — 方案B定案
規範(量化規範 15:19 裁決):
  - 不碰 crypto_futures.py / forward_validate.py(唯讀)
  - 純記錄原始數據, 不做任何統計/PF/好壞判斷(統計留在 9/4 檢核)
  - 每筆交易記錄 4 欄: actual_slippage / exit_reason / peak_drawdown / cost_ratio
  - 輸出 CSV: paper_trade_log_YYYYMMDD.csv

紙上交易模擬:
  給一筆交易計畫(symbol, direction, entry_signal, sl_mult=2.25, rr=1, 時間止損=4根4h)
  用真實市場K線追蹤: 觸及 SL/TP → 出場; 16h(4根4h)未達標 → 時間止損強制平倉
  記錄: 滑點(吃單vs訊號價差) / 出場原因 / 持倉期間最大浮虧 / 成本佔比
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, csv, time, json, glob
from datetime import datetime, timedelta
pwd=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0,pwd)
sys.path.insert(0, os.path.dirname(pwd))
import hist_data_fetch as hdf
import core.market_time as mt   # 2026-09-28 時區釘住: 訊號ts解析統一 London 語義

# V1.0 固化參數(唯讀, 不在此調整; 這裡只引用, 不改動核心)
SL_MULT=2.25
RR=1.0
TIME_STOP_BARS=4      # 4根4h = 16h 時間止損
SLIP_PCT=0.00075      # 假設滑點+手續費 0.075%(量化規範V1.0內建)
BAR_MS_1H=3600000     # 1h K棒毫秒(時間止損「收盤跨窗」判定用)
LOG_DIR=os.path.join(os.path.dirname(pwd),"data","paper_logs")

#: 成交假設版本。v1_midpoint = 舊的「直接用進場區中價成交、不檢查觸及」（已廢，
#: 見 simulate_trade 的修復註解）；v2_zone_touch = 限價單必須真的被觸及才成交。
#: 舊 CSV 沒有這個欄位 —— 讀取端應把「缺欄位」解讀為 v1_midpoint。
ASSUMPTION_VERSION="v2_zone_touch"


def _resolve_entry(direction, signal_price, zone_low, zone_high, bars):
    """決定限價單是否成交、成交價、成交棒索引。

    語義刻意與 `forward_validate._entry_hit_index()` 對齊（同一份觸及判定，避免
    兩本帳本各有一套規則 —— 專案已經有太多「同一件事兩個實作」的案例）。

    回傳 (mode, fill_price, hit_index)：
      'in_zone' / 'below_zone' / 'above_zone' —— 訊號當下市價已可成交，立即成交
      'zone_touch'       —— 之後價格回到進場區，掛在區間邊緣的限價單成交
      'zone_not_touched' —— 窗口內從未觸及；這筆根本沒成交（不得計入勝率/PF）
      'invalid_zone'     —— 進場區退化（low>=high）或缺失，屬無效計畫
    """
    try:
        zl, zh = float(zone_low), float(zone_high)
    except (TypeError, ValueError):
        return 'invalid_zone', None, None
    if zh <= zl:
        return 'invalid_zone', None, None
    try:
        sp = float(signal_price)
    except (TypeError, ValueError):
        sp = None

    if direction == 'long':
        if sp is not None and sp <= zh:
            # 市價已在上緣之下 → 掛在上緣的限價買單立刻成交（成交價 = 當時市價）
            return ('in_zone' if sp >= zl else 'below_zone'), sp, None
        limit = zh          # 價格在上方 → 等回檔到區間上緣
    else:
        if sp is not None and sp >= zl:
            return ('in_zone' if sp <= zh else 'above_zone'), sp, None
        limit = zl          # 價格在下方 → 等反彈到區間下緣

    def _entry_conf(k):
        zwidth = zh - zl
        if direction == 'long':
            if k.get('l', 0) <= zl:
                return True
            if k.get('c', 0) >= zl:
                return True
            if zwidth > 0 and k.get('c', 0) >= zl - zwidth * 0.5:
                return True
            return False
        else:
            if k.get('h', 0) >= zh:
                return True
            if k.get('c', 0) >= zl:
                return True
            if zwidth > 0 and k.get('c', 0) <= zh + zwidth * 0.5:
                return True
            return False

    hit = None
    if direction == 'long':
        for i, k in enumerate(bars):
            if k.get('l', float('inf')) <= zh and k.get('h', float('-inf')) >= zl and _entry_conf(k):
                hit = i
                break
    else:
        for i, k in enumerate(bars):
            if k.get('h', float('-inf')) >= zl and k.get('l', float('inf')) <= zh and _entry_conf(k):
                hit = i
                break

    if hit is None:
        return 'zone_not_touched', None, None
    return 'zone_touch', limit, hit

def _ensure_dir():
    os.makedirs(LOG_DIR, exist_ok=True)

def _atr7(h,l,c):
    n=len(c)
    if n<=7: return None
    tr=[max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])) for i in range(1,n)]
    return sum(tr[-7:])/7

def _log_path(datestr=None):
    ds = datestr.replace('-','') if datestr else datetime.now().strftime('%Y%m%d')
    return os.path.join(LOG_DIR, f"paper_trade_log_{ds}.csv")

CSV_FIELDS=["ts","symbol","direction","entry_price","sl","tp","exit_reason","exit_price",
            "exit_time","holding_hours","actual_slippage","peak_drawdown_pct",
            "cost_ratio_pct","note",
            # 2026-10-03 新增（評價報告 2-2）。一律附加在既有 14 欄之後 —— 舊列
            # 的前 14 欄因此仍正確對齊，新欄位讀出來是 None，語意正好等於
            # 「這筆用舊的 v1_midpoint 假設」。
            "entry_mode","zone_low","zone_high","fill_bar_time","assumption_version"]

def _write_header_if_new(path):
    if not os.path.exists(path):
        with open(path,"w",newline="",encoding="utf-8") as f:
            csv.writer(f).writerow(CSV_FIELDS)
        return
    # 既有檔案的表頭升級: 補上新欄位，否則新寫入的列會被舊表頭錯位解讀。
    try:
        with open(path,"r",newline="",encoding="utf-8") as f:
            rows=list(csv.reader(f))
        if not rows:
            with open(path,"w",newline="",encoding="utf-8") as f:
                csv.writer(f).writerow(CSV_FIELDS)
        elif rows[0]!=CSV_FIELDS:
            rows[0]=CSV_FIELDS
            with open(path,"w",newline="",encoding="utf-8") as f:
                csv.writer(f).writerows(rows)
    except Exception:
        pass

def simulate_trade(symbol, direction, ts_signal, entry_area_low, entry_area_high,
                   sl_mult=SL_MULT, rr=RR, time_bars=TIME_STOP_BARS, signal_price=None):
    """紙上模擬一筆交易, 回傳記錄dict(不寫檔, 由 caller 決定寫入).
    用真實1h K線追蹤(比4h精細, 符合粒度研究), 時間止損=time_bars根4h=time_bars*4小時

    signal_price: 訊號當下的市價（2026-10-03 新增，評價報告 2-2）。
      判斷「限價單是否已在區內可成交」需要它。呼叫端應傳入訊號表的 price；
      未傳時退回「訊號後第一根 1h 的開盤價」—— 那是訊號後第一個可交易價格，
      不含未來資訊。舊版沒有這個參數，因為它假設中價必然成交。
    """
    # 2026-10-03 修復（評價報告 2-2）: 舊碼在此寫
    #     entry=(entry_area_low+entry_area_high)/2
    #   然後**完全不檢查價格是否真的回到進場區**就當作成交 —— 等於用「比市價好
    #   ~2%」的價格買進（實測 384 筆加密訊號有 290 筆、75.5% 的訊號現價在進場區
    #   **之上**），於是對稱的 TP/SL 幾乎必先打到 TP：35 筆已結算中 TP 23 / SL 0。
    #   在 rr=1.0、SL=TP 距離下「0 次停損」統計上不可能，那是會計假象而非 alpha。
    #   現在改為：先確認觸及，成交價取限價邊緣（見下方 _resolve_entry）。
    # 抓4h算ATR, 1h追蹤結算
    # 2026-09-28 修復(效能): 原傳 200/2000 被 fetch_klines_hist 的 days 語義解讀為
    #   「200天4h / 2000天1h(=48000根, 32個分批請求)」— 下游只用訊號前8根ATR與訊號後16根
    #   追蹤, 為3000倍過度抓取。改依訊號年齡動態給天數(前2天ATR餘裕 + 後1天窗口餘裕),
    #   行為輸出不變, 每訊號網路成本從 ~32 請求降到 2 請求。
    try:
        # time.time() 是真 epoch(無時區語義), 與釘住解析的 epoch_ms 相減正確
        _age_ms=time.time()*1000-(mt.epoch_ms(ts_signal) or 0)
        _age_d=_age_ms/86400000.0
    except Exception:
        _age_d=3.0
    _days=max(2, int(_age_d)+2)
    k4=hdf.fetch_klines_hist(symbol,'4h',_days)
    k1=hdf.fetch_klines_hist(symbol,'1h',_days)
    if not k4 or not k1:
        return None
    # 訊號時間轉 ms (2026-09-28 時區釘住; 解析失敗→現在, 與原 fallback 一致)
    t0_ms=mt.epoch_ms(ts_signal)
    if t0_ms is None:
        t0_ms=int(time.time()*1000)
    # 進場時 ATR(4h, 訊號時刻前「已收盤」的棒)
    # 2026-09-29 修復(debug-deep8): 舊條件 k['ts_ms']<=t0_ms 會納入訊號當下「尚未收盤」
    #   的4h棒(開盤≤訊號時刻即入選), 而歷史API回的是該棒的最終OHLC → ATR 含最多4小時的
    #   訊號後資訊(前視)。改只認收盤時刻 ≤ 訊號時刻的棒(4h棒收盤=開盤+4h)。
    idxs=[i for i,k in enumerate(k4) if (k['ts_ms']+4*3600000)<=t0_ms]
    if len(idxs)<8: return None
    i4=idxs[-1]
    atr=_atr7([k['h'] for k in k4[max(0,i4-7):i4+1]],
              [k['l'] for k in k4[max(0,i4-7):i4+1]],
              [k['c'] for k in k4[max(0,i4-7):i4+1]])
    if not atr: return None
    # ── 進場解析（2026-10-03 修復，評價報告 2-2）─────────────────────────────
    # 語義對齊 forward_validate._entry_hit_index（專案內已修正過的同一個問題）:
    #   做多：價格回到進場區（低點 ≤ 上緣）→ 掛在區間上緣的限價買單成交
    #   做空：價格反彈到進場區（高點 ≥ 下緣）→ 掛在區間下緣的限價空單成交
    # 若訊號當下價格已在區內（或更優），視為立即成交 —— 這是限價單的實際行為，
    # 不是「假設一定會成交」。
    after_signal=[k for k in k1 if k['ts_ms']>t0_ms]
    # 訊號當下市價：呼叫端提供 > 訊號後第一根 1h 開盤（兩者都不含未來資訊）
    if signal_price is None or (isinstance(signal_price, (int, float)) and signal_price <= 0):
        signal_px = after_signal[0]['o'] if after_signal else None
    else:
        signal_px = signal_price
    entry_mode, entry_ref, hit_i = _resolve_entry(
        direction, signal_px, entry_area_low, entry_area_high, after_signal)
    if entry_mode in ('zone_not_touched','invalid_zone'):
        # 沒成交（窗口內從未觸及）或計畫無效（進場區退化）→ 誠實記錄，且不得進入
        # 勝率/PF/連敗/斷路器統計（exit_reason 不在 paper_logger._CLOSED_REASONS）。
        reason="未觸及進場區" if entry_mode=='zone_not_touched' else "無效進場區"
        return {"ts":ts_signal,"symbol":symbol,"direction":direction,
                "entry_price":None,"sl":None,"tp":None,
                "exit_reason":reason,"exit_price":None,"exit_time":"",
                "holding_hours":0.0,"actual_slippage":None,"peak_drawdown_pct":0.0,
                "cost_ratio_pct":0.0,
                "entry_mode":entry_mode,"zone_low":entry_area_low,"zone_high":entry_area_high,
                "fill_bar_time":"","assumption_version":ASSUMPTION_VERSION,
                "note":f"{reason}[{entry_area_low},{entry_area_high}] 現價{signal_px} "
                       f"sl_mult{sl_mult}/rr{rr}/time_stop{time_bars}root4h"}
    entry=entry_ref
    if not entry:
        return None
    # SL/TP 由**實際成交價**推導（舊碼用中價；成交價變了 R 的基準也必須跟著變）
    if direction=='long':
        sl=entry-sl_mult*atr; tp=entry+rr*sl_mult*atr
    else:
        sl=entry+sl_mult*atr; tp=entry-rr*sl_mult*atr
    # 時間止損窗口(1h): time_bars根4h = time_bars*4 根1h
    window_1h=time_bars*4
    hold_ms=window_1h*3600*1000
    # 進場價(模擬滑點: 對成交「不利」方向 — 2026-09-29 修復(debug-deep8):
    #   舊碼多單 fill 低於訊號中價、空單高於中價 = 滑點反而有利, TP 端 pnl 被灌水
    #   (實證唯一筆 breaker 紀錄 TP=+1.0368R 而非 +1R)。成本必須往不利方偏。)
    fill=entry*(1+SLIP_PCT) if direction=='long' else entry*(1-SLIP_PCT)
    # 反作弊鐵律 #1 (No Intrabar Stop-Loss Immunity):
    #   成交當根 K 棒必須立即檢查是否跌穿/漲穿止損 (採保守先觸損 adverse selection)，
    #   嚴禁豁免進場當根的反向閃崩掃損；時間止損窗口則自實際成交時刻 fill_ms 起算。
    exit_reason=None; exit_price=None; exit_time=None; peak_dd=0.0
    if hit_i is not None:
        k_hit=after_signal[hit_i]
        fill_ms=k_hit['ts_ms']
        if direction=='long':
            peak_dd=max(peak_dd, (fill-k_hit['l'])/fill)
            if k_hit['l']<=sl:
                exit_reason='SL'
                exit_price=min(sl, k_hit['o']) if k_hit['o']<sl else sl
                exit_time=fill_ms
        else:
            peak_dd=max(peak_dd, (k_hit['h']-fill)/fill)
            if k_hit['h']>=sl:
                exit_reason='SL'
                exit_price=max(sl, k_hit['o']) if k_hit['o']>sl else sl
                exit_time=fill_ms
        after=[k for k in after_signal[hit_i+1:] if k['ts_ms']<=fill_ms+hold_ms]
    else:
        fill_ms=t0_ms
        after=[k for k in after_signal if k['ts_ms']<=fill_ms+hold_ms]
    if exit_reason is None and after:
        for k in after:
            # 更新峰值浮虧(以 fill 為基準)
            if direction=='long':
                cur_dd=(fill-k['l'])/fill
            else:
                cur_dd=(k['h']-fill)/fill
            peak_dd=max(peak_dd,cur_dd)
            # 出場檢查
            if direction=='long':
                if k['l']<=sl: exit_reason='SL'; exit_price=sl; break
                if k['h']>=tp: exit_reason='TP'; exit_price=tp; break
            else:
                if k['h']>=sl: exit_reason='SL'; exit_price=sl; break
                if k['l']<=tp: exit_reason='TP'; exit_price=tp; break
        if exit_reason is None:
            # 只當「窗口已結束且未達標」才算時間止損; 窗口未滿 → 仍持有中
            # 2026-09-28 修復: 原判式 `after[-1]['ts_ms'] >= window_end` 用棒「開盤」比窗口終點,
            #   但 after 過濾器已把棒截在 t0+hold_ms 內 → 開盤時刻恰等於終點的棒不存在(1h棒整點開),
            #   時間止損分支不可達 → 全歷史 0 筆時間止損、超時單永遠卡「持有中」(36筆中15筆),
            #   斷路器/連敗統計也永遠收不到這些結算。改用最後一根「收盤時刻」是否已跨過窗口終點。
            window_end=fill_ms+hold_ms
            if after and (after[-1]['ts_ms']+BAR_MS_1H) >= window_end:
                exit_reason='時間止損'; exit_price=after[-1]['c']; exit_time=after[-1]['ts_ms']
            else:
                # 尚未到16h窗口終點, 持倉仍在進行中(不可當時間止損平倉)
                exit_reason='持有中'; exit_price=after[-1]['c']; exit_time=after[-1]['ts_ms']
    elif exit_reason is None:
        exit_reason='時窗外(資料不足)'; exit_price=fill
    if exit_time is None and exit_reason in ('SL','TP'):
        # 定位觸發K線時間
        for k in after:
            if direction=='long' and (k['l']<=sl or k['h']>=tp):
                exit_time=k['ts_ms']; break
            if direction=='short' and (k['h']>=sl or k['l']<=tp):
                exit_time=k['ts_ms']; break
    holding_h=( (exit_time-fill_ms)/3600000 ) if exit_time else window_1h
    # cost_ratio: 該筆假設的圓滑點+手續費佔比(原始數據, 不做分析)
    cost_ratio=SLIP_PCT*100  # 0.075% 單趟; 雙腿成本由 9/4 檢核時自己算
    rec={"ts":ts_signal,"symbol":symbol,"direction":direction,"entry_price":round(fill,6),
         "sl":round(sl,6),"tp":round(tp,6),"exit_reason":exit_reason,
         "exit_price":round(exit_price,6) if exit_price else None,
         "exit_time":mt.epoch_to_str(exit_time or fill_ms) if exit_time else "",
         "holding_hours":round(holding_h,1),
         "actual_slippage":round(abs(fill-entry)/entry*100,3),
         "peak_drawdown_pct":round(peak_dd*100,2),
         "cost_ratio_pct":round(cost_ratio,3),
         # 2026-10-03 新增: 讓「這筆是怎麼成交的」可被事後稽核
         "entry_mode":entry_mode, "zone_low":entry_area_low, "zone_high":entry_area_high,
         "fill_bar_time":mt.epoch_to_str(fill_ms) if fill_ms else "",
         "assumption_version":ASSUMPTION_VERSION,
         "note":f"entry_mode={entry_mode}/sl_mult{sl_mult}/rr{rr}/time_stop{time_bars}root4h"}
    return rec

def log_trade(rec):
    """把一筆記錄 append 到當日CSV(純記錄, 不統計/不判斷)。
    2026-09-29 修復(debug-deep8): 補 (ts,symbol,direction) 冪等檢查 — 舊碼裸 append,
    重複呼叫(如自測/手動重跑)會寫出重複成交, 污染連敗統計與斷路器 PnL。"""
    ts = rec.get('ts') or rec.get('exit_time')
    datestr = ts[:10] if ts else None
    _ensure_dir(); path=_log_path(datestr); _write_header_if_new(path)
    key=(rec.get('ts'),rec.get('symbol'),rec.get('direction'))
    try:
        with open(path,"r",newline="",encoding="utf-8") as f:
            for row in csv.reader(f):
                if len(row)>=3 and (row[0],row[1],row[2])==key:
                    return path   # 已存在 → 冪等跳過(不再記 breaker, 不重複列)
    except FileNotFoundError:
        pass
    with open(path,"a",newline="",encoding="utf-8") as f:
        w=csv.writer(f)
        w.writerow([rec.get('ts'),rec.get('symbol'),rec.get('direction'),rec.get('entry_price'),
                    rec.get('sl'),rec.get('tp'),rec.get('exit_reason'),rec.get('exit_price'),
                    rec.get('exit_time'),rec.get('holding_hours'),rec.get('actual_slippage'),
                    rec.get('peak_drawdown_pct'),rec.get('cost_ratio_pct'),rec.get('note'),
                    rec.get('entry_mode'),rec.get('zone_low'),rec.get('zone_high'),
                    rec.get('fill_bar_time'),rec.get('assumption_version')])
    # ── 2026-09-27 風控通電: 結算寫入點 → 斷路器 record_trade ──
    # (此前 circuit_breaker.record_trade 全專案無人呼叫 → PnL DB 永遠空 →
    #  check_pre_trade 查到的日損/週損恆 0, L1/L2/L3 永不觸發。此處接上生產路徑。)
    record_breaker_pnl(rec)
    return path

# ══ 2026-09-27 風控通電: 斷路器 PnL 寫入 + 連敗/回撤狀態檔 ══
# (生產路徑只用標準庫; 失敗一律安靜降級, 不得讓純記錄主流程 crash)

_BREAKER=None   # 斷路器單例快照(延遲載入, 測試可注入)

def _breaker():
    """延遲載入 core.circuit_breaker.CircuitBreaker 單例。
    PnL DB 路徑: <專案根>/data/circuit_breaker.db (CircuitBreaker 以 __file__ 反推,
    Windows 路徑用 os.path 解析; data/ 目錄由其建構子 makedirs 確保存在)。"""
    global _BREAKER
    if _BREAKER is None:
        from core.circuit_breaker import CircuitBreaker
        _BREAKER=CircuitBreaker()
    return _BREAKER

_CLOSED_REASONS=('SL','TP','時間止損')   # 視為「已結算」的出場原因(持有中/資料不足不算)

def breaker_enabled():
    """斷路器通電開關(預設開=保守)。ENABLE_CIRCUIT_BREAKER=0/false/no/off → 關閉"""
    return str(os.environ.get('ENABLE_CIRCUIT_BREAKER','1')).strip().lower() not in ('0','false','no','off')

def _env_float(name, default):
    try: return float(os.environ.get(name, default))
    except (TypeError, ValueError): return default

def record_breaker_pnl(rec):
    """把一筆「已結算」紙上交易 PnL 記入斷路器(日/週損熔斷的數據來源)。
    PnL 口徑(誠實假設, 註明): 純記錄無倉位大小 → 依 V1.0 固定R以損定倉反推:
      notional = equity × RISK_PCT / SL距離比例 ; pnl_usdt = 交易報酬率 × notional
      (觸SL時 pnl = -equity×RISK_PCT, 與 crypto_futures 實盤 sizing 同源一致)
    回傳 True=已記錄(含冪等跳過); False=未記錄(未結算/缺SL距離/停用/落庫失敗)。
    2026-09-29 修復(debug-deep8): 帶冪等鍵(symbol|ts|reason) — 「先記 breaker 後寫
    CSV」之間任何崩潰, 重跑重錄會被去重擋下, 不再雙重計帬; 且 record_trade 的
    真假回傳如實上拋, 落庫失敗不再假成功。"""
    if not breaker_enabled(): return False
    try:
        if (rec.get('exit_reason') or '') not in _CLOSED_REASONS:
            return False   # 持有中/時窗外 → 尚未結算, 不記
        entry=float(rec.get('entry_price') or 0); exitp=float(rec.get('exit_price') or 0)
        sl=float(rec.get('sl') or 0)
        if entry<=0 or exitp<=0 or sl<=0:
            return False   # 缺SL距離無法反推倉位 → 誠實不記(不虛構)
        d=1 if (rec.get('direction')=='long') else -1
        trade_ret=d*(exitp-entry)/entry          # 交易級報酬率(多空已定向)
        sl_dist=abs(entry-sl)/entry              # SL距離佔進場價比例
        if sl_dist<=0: return False
        eq=_env_float('ACCOUNT_EQUITY', 10000.0)
        rpct=_env_float('RISK_PCT', 0.0075)      # 與 crypto_futures._RISK_PCT 同源(V1.0 0.75%)
        pnl_usdt=eq*rpct*(trade_ret/sl_dist)
        dedup=f"paper|{rec.get('symbol') or '?'}|{rec.get('ts') or ''}|{rec.get('exit_reason') or ''}"
        return bool(_breaker().record_trade(str(rec.get('symbol') or '?'), pnl_usdt, eq,
                                            trade_type='paper', dedup_key=dedup))
    except Exception as e:
        print(f"(斷路器PnL記錄失敗(不影響記錄主流程): {e})")
        return False

# ── 連敗/回撤狀態檔(跨行程可靠; crypto_futures.drawdown_de_risk 讀此檔) ──
STREAK_STATE_PATH=os.path.join(os.path.dirname(pwd),"data","crypto_streak_state.json")
_MIN_DD_SAMPLE=5   # 權益曲線最少已結算樣本; 不足 → dd=0 不動作(誠實標示, 不虛構回撤)

def collect_closed_trades(log_dir=None):
    """掃描 data/paper_logs/paper_trade_log_*.csv 的已結算列(SL/TP/時間止損), 依出場時間排序。
    回傳 list[dict]: symbol/exit_time/trade_ret(定向報酬率)/pnl_pct(帳戶級報酬率, 固定R反推)。
    (若未來 forward_validate 落庫結算結果, 可在此併入第二來源; 目前結算僅存在記憶體。)"""
    log_dir=log_dir or LOG_DIR
    out=[]
    try: files=sorted(glob.glob(os.path.join(log_dir,"paper_trade_log_*.csv")))
    except Exception: return out
    for fp in files:
        try:
            with open(fp,"r",newline="",encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    try:
                        if (row.get('exit_reason') or '') not in _CLOSED_REASONS: continue
                        entry=float(row.get('entry_price') or 0); exitp=float(row.get('exit_price') or 0)
                        sl=float(row.get('sl') or 0)
                        if entry<=0 or exitp<=0 or sl<=0: continue
                        d=1 if (row.get('direction')=='long') else -1
                        trade_ret=d*(exitp-entry)/entry
                        sl_dist=abs(entry-sl)/entry
                        if sl_dist<=0: continue
                        rpct=_env_float('RISK_PCT', 0.0075)
                        out.append({"symbol":row.get('symbol'),
                                    "exit_time":row.get('exit_time') or row.get('ts') or '',
                                    "trade_ret":trade_ret, "pnl_pct":rpct*(trade_ret/sl_dist),
                                    "exit_reason":row.get('exit_reason')})
                    except Exception:
                        continue
        except Exception:
            continue
    out.sort(key=lambda x: x.get('exit_time') or '')
    return out

def refresh_streak_state(state_path=None, log_dir=None):
    """掃描 paper_logs 計算「連續虧損筆數」與「近期回撤」, 寫入 data/crypto_streak_state.json。
    回撤定義: 固定R帳戶級PnL累乘出的權益曲線, 從近期高點回落百分比;
    樣本< _MIN_DD_SAMPLE → dd=0 不動作且 note 誠實標示。回傳 state dict。"""
    state_path=state_path or STREAK_STATE_PATH
    trades=collect_closed_trades(log_dir)
    streak=0
    for t in reversed(trades):          # 從最近一筆往前數連虧
        if t['trade_ret']<0: streak+=1
        else: break
    dd=0.0; note=''
    if len(trades)<_MIN_DD_SAMPLE:
        note=f"已結算樣本{len(trades)}筆(<{_MIN_DD_SAMPLE}), 回撤以0計不動作(樣本不足, 誠實標示)"
    else:
        eq=1.0; peak=1.0
        for t in trades:                # 固定R: pnl_pct 為「當下權益」的比例 → 累乘複利
            eq*=(1.0+t['pnl_pct']); peak=max(peak,eq)
        dd=max(0.0,(peak-eq)/peak) if peak>0 else 0.0
        note=f"已結算{len(trades)}筆 | 連敗{streak}筆 | 權益自高點回落{dd*100:.2f}%"
    state={"loss_streak":streak, "dd_pct":round(dd,4), "closed_trades":len(trades),
           "updated":datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "sources":["paper_logs"], "note":note}
    try:
        os.makedirs(os.path.dirname(state_path) or ".", exist_ok=True)
        # 2026-09-29 修復(debug-deep8): 原子寫 — 讀方是實盤 sizing(drawdown_de_risk)與
        #   API, 裸 open('w') 被並行讀到半截 JSON 會讓回撤防護靜默歸零(fail-open)。
        tmp=state_path+".tmp"
        with open(tmp,"w",encoding="utf-8") as f:
            json.dump(state,f,ensure_ascii=False,indent=1)
        os.replace(tmp,state_path)
    except Exception as e:
        print(f"(連敗狀態檔寫入失敗(不影響記錄主流程): {e})")
    return state

def load_streak_state(state_path=None):
    """讀連敗/回撤狀態檔; 不存在/損壞 → None(呼叫端自行退回0, 不虛構)"""
    state_path=state_path or STREAK_STATE_PATH
    try:
        with open(state_path,"r",encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None

if __name__=='__main__':
    # 自測: 模擬一筆 BTC 做多(用真實近期數據), 驗證 logger 記錄正確
    # 2026-09-29 修復(debug-deep8): 自測改寫到「暫存目錄 + 關閉斷路器」— 舊碼每執行一次
    #   就把兩筆寫死的假訊號寫進真實帳本並記入 breaker PnL, 污染連敗/回撤與日損熔斷。
    import tempfile
    LOG_DIR=tempfile.mkdtemp(prefix="paper_logger_selftest_")
    os.environ['ENABLE_CIRCUIT_BREAKER']='0'
    import numpy as np
    print("V1.0 paper_logger 自測(用BTC真實K線, 只驗證記錄不統計; 寫入暫存目錄, 不碰真實帳本):")
    test_cases=[
        {'symbol':'BTCUSDT','direction':'long','ts_signal':'2026-08-18 12:00','el':61500,'eh':62200},
        {'symbol':'ETHUSDT','direction':'short','ts_signal':'2026-08-18 12:00','el':3300,'eh':3350},
    ]
    for tc in test_cases:
        rec=simulate_trade(tc['symbol'],tc['direction'],tc['ts_signal'],tc['el'],tc['eh'])
        if rec is None:
            print(f"  {tc['symbol']} {tc['direction']}: 資料不足(訊號太新/抓取範圍)") 
            continue
        path=log_trade(rec)
        print(f"  {rec['symbol']}({rec['direction']}) 進場{rec['entry_price']} → {rec['exit_reason']} "
              f"浮虧{rec['peak_drawdown_pct']}% 滑點{rec['actual_slippage']}% 成本{rec['cost_ratio_pct']}% 持{rec['holding_hours']}h")
    print(f"\n[OK] logger 已寫入: { _log_path() }  (純記錄, 未做任何統計)")
