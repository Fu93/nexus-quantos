#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
台股技術分析 - 進階版 (twstock-technical / tw_technical.py)
含: ADX, OBV, 三維投票, K線形態識別, 支撐壓力位, 策略回測

用法:
  python3 tw_technical.py 2330.TW           # 完整分析(上市)
  python3 tw_technical.py 6907.TWO          # 完整分析(上櫃)
  python3 tw_technical.py 6907.TWO backtest # 附加策略回測

代號: 上市 XXXX.TW / 上櫃 XXXX.TWO
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import json
import os
import subprocess as _subprocess
import sys
import threading

_FALLBACK_LOCK = threading.Lock()


def _yf_fallback(symbol, range_="1y"):
    """A2 備援: Yahoo 全面失敗時, 用 uv run yfinance 抓台股歷史K線。
    同一時間至多啟動一個備援子程序。
    回傳格式與 fetch_ohlcv 一致 (dates, o, h, l, c, v). 失敗拋例外. """
    from core.data_router import _offline
    if _offline():
        raise RuntimeError("OFFLINE_MARKET_DATA")
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "yf_fallback.py")
    with _FALLBACK_LOCK:  # 全域串列: 同一時間只有 1 個 fallback 子進程
        try:
            r = _subprocess.run(["uv", "run", script, symbol, range_],
                               capture_output=True, text=True, timeout=90)
            txt = r.stdout
            if "JSON_START" not in txt:
                raise RuntimeError(f"yf_fallback no data ({txt[-200:]})")
            js = json.loads(txt.split("JSON_START", 1)[1].strip())
            if "error" in js or not js.get("dates"):
                raise RuntimeError(f"yf_fallback err: {js.get('error')}")
            out = (js["dates"], js["open"], js["high"], js["low"], js["close"], js["volume"])
            return out
        except Exception as e:
            raise RuntimeError(f"yf_fallback failed ({symbol}): {e}") from None


def fetch_ohlcv(symbol, range_="1y", _retries=0, _used_fallback=False):
    """Use the shared offline policy, retries, validation and dated cache."""
    from core.data_router import DataRouter

    return DataRouter().get_ohlcv(symbol, range_)


def fetch_ohlcv_adj(symbol, range_="5y", _retries=0):
    """Adjusted closes only. Missing factors must not be forward filled."""
    from core.data_router import DataRouter

    return DataRouter().get_ohlcv_adj(symbol, range_)


def fetch_ohlcv_dual(symbol, range_="1y", _retries=0):
    """Separate original OHLC from the optional aligned adjusted track."""
    from core.data_router import DataRouter

    return DataRouter().get_ohlcv_dual(symbol, range_)


def clean(vals):
    from core.indicators import clean_series
    return clean_series(vals)

# ─────────── 基礎指標 (委託 core.indicators SSOT 單一事實來源) ───────────
def sma(vals, p):
    from core.indicators import sma_series
    return sma_series(vals, p)

def ema(vals, p):
    from core.indicators import ema_series
    return ema_series(vals, p)

def rsi(closes, p=14):
    from core.indicators import rsi_series
    return rsi_series(closes, p)

def kdj(h,l,c,n=9):
    from core.indicators import kdj_series
    return kdj_series(h, l, c, n)

def bollinger(c,p=20,m=2):
    from core.indicators import bollinger_series
    return bollinger_series(c, p, m)

def macd(c, fast=12, slow=26, sig=9):
    from core.indicators import macd_series
    return macd_series(c, fast, slow, sig)

def macd_strategy_scan(dates, o, h, l, c, v):
    """依據《MACD 技術分析與交易策略規格》評估五大策略狀態與關鍵 K 線點位。"""
    from core.macd_strategy_engine import MACDStrategyEngine
    return MACDStrategyEngine.scan_symbol(dates, o, h, l, c, v)

def adx(h,l,c,p=14):
    from core.indicators import adx_series
    return adx_series(h, l, c, p)

def obv(c, v):
    from core.indicators import obv_series
    return obv_series(c, v)

# ─────────── 三維投票 (signal-engine 核心) ───────────
def vote_system(c,h,l,v,dif,dea,hist):
    from core.indicators import vote_system_analysis
    return vote_system_analysis(c, h, l, v, dif, dea, hist)

# ─────────── K線形態識別 ───────────
def candle_patterns(o,h,l,c):
    """回傳當日與前一日的常見形態列表"""
    pats=[]
    if len(c)<3: return pats
    def is_hammer(i):
        body=abs(c[i]-o[i]); rng=h[i]-l[i]
        if rng==0 or body==0: return False
        low_sh=min(o[i],c[i])-l[i]; up_sh=h[i]-max(o[i],c[i])
        return low_sh>=2*body and up_sh<=body*0.33
    def is_inverted_hammer(i):
        body=abs(c[i]-o[i]); rng=h[i]-l[i]
        if rng==0 or body==0: return False
        low_sh=min(o[i],c[i])-l[i]; up_sh=h[i]-max(o[i],c[i])
        return up_sh>=2*body and low_sh<=body*0.33
    def is_shooting_star(i):
        body=abs(c[i]-o[i]); rng=h[i]-l[i]
        if rng==0 or body==0: return False
        low_sh=min(o[i],c[i])-l[i]; up_sh=h[i]-max(o[i],c[i])
        return up_sh>=2*body and low_sh<=body*0.33
    def is_doji(i):
        body=abs(c[i]-o[i]); rng=h[i]-l[i]
        return rng!=0 and body<=rng*0.1
    def is_bull_engulf(i):
        # 前陰今陽, 今實體包住前實體
        prev_bear=c[i-1]<o[i-1]; cur_bull=c[i]>o[i]
        return prev_bear and cur_bull and c[i]>=o[i-1] and o[i]<=c[i-1]
    def is_bear_engulf(i):
        prev_bull=c[i-1]>o[i-1]; cur_bear=c[i]<o[i]
        return prev_bull and cur_bear and c[i]<=o[i-1] and o[i]>=c[i-1]
    def is_doji_star(i):
        # 十字星(可能反轉)
        return is_doji(i) and abs(c[i]-o[i])< (h[i]-l[i])*0.1
    for idx,is_func in [("錘子(下影長,可能見底)",is_hammer),
                        ("倒錘(上影長,可能見底)",is_inverted_hammer),
                        ("射擊之星(上影長,可能見頂)",is_shooting_star),
                        ("十字星(多空僵持,易變盤)",is_doji_star)]:
        if is_func(len(c)-1): pats.append(idx)
    if is_bull_engulf(len(c)-1): pats.append("多頭吞噬(看漲)")
    if is_bear_engulf(len(c)-1): pats.append("空頭吞噬(看跌)")
    if is_bull_engulf(len(c)-2): pats.append("昨日多頭吞噬")
    if is_bear_engulf(len(c)-2): pats.append("昨日空頭吞噬")
    return pats

def support_resistance(c, h, l):
    """簡易支撐壓力位"""
    recent_low=min(l[-20:]); recent_high=max(h[-20:])
    sups=[recent_low]; resis=[recent_high]
    if len(c)>=60:
        m=sma(c,60)[-1]; sups.append(round(m,2)); resis.append(round(m,2))
    mid,up,lo=bollinger(c)
    sups.append(round(lo[-1],2)); resis.append(round(up[-1],2))
    return sorted(set(sups)), sorted(set(resis))

# ─────────── 策略回測 (indicator-lab 精神) ───────────
def backtest(c, v, lookback=60, hold=5, signal="ema_cross"):
    """
    簡易回測: 在過去 lookback 根K線中, 依訊號進場, 持有 hold 根後平倉
    回傳 交易次數/勝率/總報酬/平均報酬/最大回撤
    """
    ma5=sma(c,5); ma20=sma(c,20)
    trades=[]; equity=[1.0]
    pos=None; entry=0
    for i in range(max(20, len(c)-lookback), len(c)-1):
        sig = (ma5[i-1]<=ma20[i-1] and ma5[i]>ma20[i])  # 金叉買
        if sig and pos is None and i+hold<len(c):
            entry=c[i]; pos=i
        if pos is not None and i-pos>=hold:
            exit_p=c[i]; ret=(exit_p-entry)/entry
            trades.append(ret); pos=None
            equity.append(equity[-1]*(1+ret))
    if trades:
        wins=[r for r in trades if r>0]
        winrate=len(wins)/len(trades)*100
        total=(equity[-1]-1)*100
        avg=sum(trades)/len(trades)*100
        peak=1.0; mdd=0
        for e in equity:
            peak=max(peak,e); mdd=max(mdd,(peak-e)/peak*100)
        return {"trades":len(trades),"winrate":winrate,"total_ret":total,
                "avg_ret":avg,"max_drawdown":mdd}
    return {"trades":0,"winrate":0,"total_ret":0,"avg_ret":0,"max_drawdown":0}

# ─────────── 主程式 ───────────
if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import patterns
    import harmonic
    if len(sys.argv)<2:
        print("用法: python3 tw_technical.py <代號.TW/.TWO> [backtest]")
        sys.exit(1)
    sym=sys.argv[1]; do_bt = len(sys.argv)>2 and sys.argv[2]=="backtest"
    dates,o,h,l,c,v=fetch_ohlcv(sym)
    c=clean(c); h=clean(h); l=clean(l); o=clean(o)
    n=len(c)
    print(f"━━━ {sym} 進階技術分析 ({n} 交易日, {dates[0]} ~ {dates[-1]}) ━━━")
    if n<60: print("[WARN] 資料筆數偏少, 中長期指標僅供參考")
    print(f"\n[最新報價] 收盤 {c[-1]:.2f}  開 {o[-1]:.2f}  高 {h[-1]:.2f}  低 {l[-1]:.2f}")
    # 指標
    ma5,ma20,ma60=sma(c,5),sma(c,20),sma(c,60)
    r=rsi(c); K,D,J=kdj(h,l,c); mid,up,lo=bollinger(c)
    dif,dea,hist=macd(c)
    adx_v,pdi,ndi=adx(h,l,c) if n>=28 else ([None]*n,[None]*n,[None]*n)
    ma60v = f"{ma60[-1]:.1f}" if ma60[-1] else "N/A"
    print(f"\n[均線] MA5={ma5[-1]:.1f} MA20={ma20[-1]:.1f} MA60={ma60v}")
    print(f"[動能] RSI14={r[-1]:.1f}  KDJ K={K[-1]:.1f} D={D[-1]:.1f} J={J[-1]:.1f}")
    print(f"[趨勢] MACD DIF={dif[-1]:.2f} DEA={dea[-1]:.2f} 柱={hist[-1]:.2f}")
    if adx_v[-1]:
        print(f"[趨勢強度] ADX={adx_v[-1]:.1f} +DI={pdi[-1]:.1f} -DI={ndi[-1]:.1f} "
              f"({'強趨勢' if adx_v[-1]>25 else '弱趨勢/盤整'})")
    print(f"[布林] 上={up[-1]:.1f} 中={mid[-1]:.1f} 下={lo[-1]:.1f}")
    # 三維投票
    vote=vote_system(c,h,l,v,dif,dea,hist)
    print(f"\n[三維投票] 趨勢{vote['trend']:+d} 均值{vote['mean']:+d} 量價{vote['vol']:+d} "
          f"= 合計{vote['total']:+d} → {vote['signal']}")
    # 決策紀律 (融合 fusionalpha 精髓)
    try:
        import os as _o
        sys.path.insert(0, _o.path.dirname(_o.path.abspath(__file__)))
        import discipline
        lvl,cap,_=discipline.signal_strength(vote['total'], adx_v[-1] or 0)
        tgt = up[-1] if vote['total']>0 else lo[-1]
        stop = lo[-1] if vote['total']>0 else up[-1]
        rr_ok, rr = discipline.risk_reward_ok(tgt, c[-1], stop, "long" if vote['total']>0 else "short")
        is_crypto = ('USD' in sym) or ('-' in sym and sym.count('-')==1)
        final=discipline.final_decision(vote['signal'], cap, adx_v[-1] or 0, rr_ok, "crypto" if is_crypto else 'stock', level=lvl)
        print(f"[決策] 共振:{lvl} | 勝率上限:{cap*100:.0f}% | 盈虧比:{rr if rr is not None else 'N/A'} | → {final[0]}")
        print(f"[紀律] {final[3]}")
    except Exception as e:
        print(f"[決策] 計算失敗: {e}")
    # 進階指標 (advanced_indicators.py, 零外部相依)
    try:
        import os as _a
        sys.path.insert(0, _a.path.dirname(_a.path.abspath(__file__)))
        import advanced_indicators as adv
        ad=adv.all_advanced(h,l,c,o,v)
        _p=ad['ATR']
        sar_dir = "多頭" if (ad['SAR'] is not None and c[-1]>ad['SAR']) else "空頭"
        ichi_dir = "多頭" if (ad['Ichimoku_senA'] and ad['Ichimoku_senB'] and c[-1]>max(ad['Ichimoku_senA'],ad['Ichimoku_senB'])) else ("空頭" if (ad['Ichimoku_senA'] and ad['Ichimoku_senB'] and c[-1]<min(ad['Ichimoku_senA'],ad['Ichimoku_senB'])) else "震盪/雲內")
        cci_dir = "超買" if (ad['CCI'] and ad['CCI']>100) else ("超賣" if (ad['CCI'] and ad['CCI']<-100) else "中性")
        mfi_lbl = "超買" if (ad['MFI'] and ad['MFI']>80) else ("超賣" if (ad['MFI'] and ad['MFI']<20) else "中性")
        print(f"\n[進階指標] ATR={ad['ATR']:.2f}({ad['ATR_pct']:.1f}%) VWAP={ad['VWAP']:.2f} | 資金流 MFI={ad['MFI']:.1f}({mfi_lbl}) CMF={ad['CMF']:.3f}")
        
        # ─────────── 逐步邏輯分析整合 (2026-08-19 量化規範) ───────────
        try:
            import step_analysis as step
            # 吸收過去一週的研究價值：SMC結構、法人防線、估值天花板、CZ勝率
            step.generate_step_plan(sym.split('.')[0], sym, h, l, c, v)
        except Exception as e:
            print(f"\n[逐步邏輯] 整合分析失敗: {e}")

        print(f"           StochRSI K={ad['StochRSI_K']:.1f} D={ad['StochRSI_D']:.1f} WilliamsR={ad['WilliamsR']:.1f} CCI={ad['CCI']:.1f}({cci_dir})")
        print(f"           SAR={ad['SAR']:.2f}({sar_dir}追踪) Ichimoku: 轉換線{ad['Ichimoku_tenkan']:.1f}/基準線{ad['Ichimoku_kijun']:.1f} 雲A{ad['Ichimoku_senA']:.1f}/雲B{ad['Ichimoku_senB']:.1f}({ichi_dir})")
    except Exception as e:
        print(f"[進階指標] 計算失敗: {e}")
    # K線形態
    pats=candle_patterns(o,h,l,c)
    print(f"[K線形態] {('、'.join(pats)) if pats else '無明顯形態'}")
    # 反轉形態 (patterns.py)
    try:
        rev=patterns.analyze_reversal(h,l,c,v)
        if rev:
            for rv in rev:
                state="[多] 已完成" if rv["done"] else "[時間] 未完成(觀察)"
                print(f"[反轉形態] {rv['type']} {state} | {rv['note']} | 目標位≈{rv['target']}")
        else:
            print("[反轉形態] 未偵測到頭肩/雙重頂底")
    except Exception as e:
        print(f"[反轉形態] 分析失敗: {e}")
    try:
        cont = patterns.detect_continuation(h, l, c)
        if cont:
            for ct in cont:
                _extra = ""
                if ct.get('target') is not None:  # 量幅測距(三角/旗形/楔形): 目標/止損/RR
                    _dirA = ">" if ct['target'] > ct['breakout'] else "<"
                    _extra = (f" | 量幅目標 {ct['breakout']}{_dirA}{ct['target']} "
                              f"(2檔{ct.get('target2')}) 止損{ct['stop']} RR{ct['rr']} "
                              f"觸點{ct.get('touches_hi')}↑/{ct.get('touches_lo')}↓")
                if ct.get('status'):  # 已突破/收斂中 + 爆量確認
                    _extra += f" | {ct['status']}"
                    if ct.get('done') is True:
                        _extra += " [OK]量能確認"
                    elif ct.get('done') is False:
                        _extra += " (未放量/未確認)"
                if ct.get('position'):  # 位置: 第N段整理/衰竭
                    _ex_ = "[WARN]衰竭" if ct.get('exhausted') else "健康整理"
                    _extra += f" | 第{ct['position']}段({_ex_})"
                if ct.get('type') == '矩形整理':  # bias/ttype/箱體
                    _extra += (f" | bias={ct.get('bias_dir','unknown')} {ct.get('ttype','')} "
                               f"箱{ct.get('box_bottom')}~{ct.get('box_top')} "
                               f"{'反轉型態' if ct.get('reversal') else ''}")
                print(f"[持續形態] {ct['type']} ({ct['dir']}) | {ct['note']}{_extra}")
        else:
            print("[持續形態] 未偵測到整理型態")
    except Exception as e:
        pass
    # 和諧交易形態 (harmonic.py 蝴蝶/蝙蝠/加特利/螃蟹, 研究後自建)
    try:
        # [WARN] 2026-08-25 實盤校準定案: 自動化和諧D點無正edge(僅視覺參考,不當下單訊號)
        #    輸出層強制附警語, 避免未來盯盤者誤當板機。(詳 research/harmonic_manual_2330_result.md)
        hp=harmonic.analyze(h,l,c)
        if hp: print("[WARN] VISUAL_REF_ONLY | UNVERIFIED_EDGE (和諧D點僅供參考,非進場訊號)\n" + hp.rstrip())
    except Exception:
        pass
    # 進階支撐壓力 + 費波納奇回撤
    try:
        sra=patterns.support_resistance_advanced(h,l,c)
        ssup=f"近支撐{sra['nearest_support']}" if sra['nearest_support'] else ""
        sres=f"近壓力{sra['nearest_resistance']}" if sra['nearest_resistance'] else ""
        print(f"[支撐壓力(pivot)] {ssup} {sres} | 現價{sra['current']}")
        hi60=max(h[-60:]); lo60=min(l[-60:])
        fib=patterns.percent_retracement(hi60,lo60)
        print(f"[回撤位] 60日高{hi60:.1f}低{lo60:.1f} | 50%回撤≈{fib[0.5]:.1f} (38.2%={fib[0.382]:.1f} 61.8%={fib[0.618]:.1f})")
    except Exception as e:
        print(f"[支撐壓力] 分析失敗: {e}")
    # 支撐壓力
    sups,resis=support_resistance(c,h,l)
    print(f"[支撐] {sups}  [壓力] {resis}")
    # Kelly 倉位 + 風控 (若訊號明確才給)
    try:
        if vote["signal"] != "觀望":
            kp=patterns.kelly_position(0.55, 8, 5)  # 預設: 55%勝率, 均盈8% / 均損5%
            print(f"[倉位建議(Kelly)] 半Kelly≈{kp['half_kelly']*100:.1f}%倉位 (勝率55%假設) | {kp['note']}")
    except Exception as e:
        pass
    # 回測
    if do_bt:
        bt=backtest(c,v)
        if bt["trades"]>0:
            print(f"\n[策略回測-金叉買進持5日] 交易{bt['trades']}次 勝率{bt['winrate']:.0f}% "
                  f"總報酬{bt['total_ret']:.1f}% 平均{bt['avg_ret']:.1f}% 最大回撤{bt['max_drawdown']:.1f}%")
        else:
            print("\n[策略回測] 樣本內無金叉交易, 無回測結果")
