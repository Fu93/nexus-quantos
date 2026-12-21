# -*- coding: utf-8 -*-
"""
core/crypto/signals.py
================================================================================
加密貨幣合約信號與市場體制引擎 (Crypto Signals & Regime Engine)
================================================================================
職責：
- 殘差 Alpha 去除 BTC Beta 與板塊層次聚類過濾 (cluster_and_filter_assets)
- 做空宏觀閘門計算 (compute_short_gate, SHORT_GATE)
- 加密大盤市況體制綜判 (market_regime_crypto)
- 多層時間週期方向共振 (mtf_direction)
- 插針爆量長黑硬排除 (hard_exclude_crypto)
- OBV量價領先突破與 TD9 序列判斷 (detect_obv_lead_td9)
- ETH/BTC 比率反轉觀察信號 (eth_btc_ratio_signal, record_ethbtc_ratio)
- 連續波動縮放與全域風控輔助 (_vol_scale_continuous, global_vol_risk)
"""
import os
import sys
import time
import json
import subprocess
from datetime import datetime
from typing import Optional, Tuple, Dict, Any, List

from core.db_helper import get_db_connection
from core.crypto.fetcher import get_ohlcv, top20_universe, get_funding, UA, _log_warn
from core.crypto.smc_structure import _atr

try:
    import core.market_time as _mt
except ImportError:
    _mt = None

try:
    import tw_technical as ta
except ImportError:
    ta = None

try:
    import structure_filter as _sf
except ImportError:
    _sf = None


def _sig_now_str(fmt="%Y-%m-%d %H:%M") -> str:
    """訊號時間戳生成(釘住時區); market_time 不可用時退回原行為"""
    return _mt.now_str(fmt) if _mt else time.strftime(fmt)


def _ensure_ds_libs():
    """延遲載入重型資料科學庫, 避免一般模式拖慢啟動"""
    try:
        import numpy as np
        import pandas as pd
        from scipy.stats import linregress
        from scipy.cluster.hierarchy import linkage, fcluster
        from scipy.spatial.distance import squareform
        return np, pd, linregress, linkage, fcluster, squareform
    except ImportError:
        return None, None, None, None, None, None


def remove_beta(asset_returns, btc_returns, linregress):
    """移除 BTC Beta，返回殘差(Alpha)序列"""
    slope, intercept, r_value, p_value, std_err = linregress(btc_returns, asset_returns)
    residuals = asset_returns - (intercept + slope * btc_returns)
    return residuals


def cluster_and_filter_assets(results, btc_c):
    """
    根據殘差相關性分群，並依據 struct_score 與 net_rr 挑選代表。
    results: list of dict, crypto_futures.py 產出的分析結果
    btc_c: list, BTC 的歷史收盤價序列
    回傳: (過濾後的 results, 被過濾掉的標的 dict)
    """
    if not results or len(results) < 2 or len(btc_c) < 30:
        return results, {}

    np, pd, linregress, linkage, fcluster, squareform = _ensure_ds_libs()
    if pd is None:
        print("  (缺少 pandas/scipy, 略過 Alpha 過濾)")
        return results, {}

    returns_dict = {'BTCUSDT': pd.Series(btc_c).pct_change().dropna().values}
    valid_results = []

    for r in results:
        if r.get('struct') is None or 'c1' not in r:
            continue
        c_series = r.get('c4_series')
        if not c_series or len(c_series) < 30:
            continue

        min_len = min(len(btc_c), len(c_series))
        ret = pd.Series(c_series[-min_len:]).pct_change().dropna().values
        btc_ret = returns_dict['BTCUSDT'][-len(ret):]
        if len(ret) != len(btc_ret):
            continue

        returns_dict[r['symbol']] = ret
        valid_results.append(r)

    if len(valid_results) < 2:
        return results, {}

    returns_df = pd.DataFrame(returns_dict)

    btc_returns = returns_df['BTCUSDT']
    residuals_df = pd.DataFrame(index=returns_df.index)

    for col in returns_df.columns:
        if col == 'BTCUSDT':
            continue
        residuals_df[col] = remove_beta(returns_df[col], btc_returns, linregress)

    corr_matrix = residuals_df.corr().fillna(0)
    distance_matrix = 1 - corr_matrix
    np.fill_diagonal(distance_matrix.values, 0)
    distance_matrix = (distance_matrix + distance_matrix.T) / 2

    condensed_dist = squareform(distance_matrix.values)
    Z = linkage(condensed_dist, method='average')
    dist_threshold = 1 - 0.5
    clusters = fcluster(Z, t=dist_threshold, criterion='distance')

    cluster_map = {corr_matrix.columns[i]: clusters[i] for i in range(len(clusters))}

    selected_symbols = set()
    filtered_out = {}

    for c in set(clusters):
        assets_in_cluster = [asset for asset, cluster in cluster_map.items() if cluster == c]
        if len(assets_in_cluster) == 1:
            selected_symbols.add(assets_in_cluster[0])
            continue

        cluster_results = [r for r in valid_results if r['symbol'] in assets_in_cluster]

        def sort_key(r):
            z = r.get('zone') if r.get('main_dir') == '做多' else r.get('short_zone')
            rr = (z.get('rr') or 0) if z else 0
            return (r.get('struct', 0), rr)

        cluster_results.sort(key=sort_key, reverse=True)
        winner = cluster_results[0]['symbol']
        selected_symbols.add(winner)

        for r in cluster_results[1:]:
            filtered_out[r['symbol']] = f"同板塊(群組{c}) 已選 {winner} (結構更優)"

    for r in results:
        if r['symbol'] not in cluster_map:
            selected_symbols.add(r['symbol'])

    final_results = [r for r in results if r['symbol'] in selected_symbols]
    return final_results, filtered_out


# ── 做空結構閘門(防災安全帶, 非alpha引擎) ──
SHORT_GATE = None
SHORT_GATE_REASON = "未計算"


def set_short_gate(allow, reason):
    global SHORT_GATE, SHORT_GATE_REASON
    SHORT_GATE = allow
    SHORT_GATE_REASON = reason


def compute_short_gate():
    """依 BTC 日線 EMA50 與 BTC/ETH 4h 結構狀態設定 SHORT_GATE(宏觀防災閘門, 無前視用最後已收盤 bar)。"""
    try:
        global _sf
        if _sf is None:
            import structure_filter as _sf

        b_d_o, b_d_h, b_d_l, b_d_c, b_d_v = get_ohlcv('BTC-USD', '1d', '6mo', prefer_binance=True)
        if b_d_c and len(b_d_c) >= 55:
            closed_d = b_d_c[:-1]
            k = 2.0 / (50 + 1)
            ema50 = closed_d[0]
            for p in closed_d[1:]:
                ema50 = p * k + ema50 * (1.0 - k)
            btc_daily_last = closed_d[-1]
            if btc_daily_last > ema50:
                set_short_gate(False, f"BTC日線在EMA50多頭體制(${btc_daily_last:.0f}>${ema50:.0f})")
                print(f"  [防守][警告] 做空宏觀閘門: BTC日線多頭(${btc_daily_last:.0f} > EMA50 ${ema50:.0f}) → 全市場嚴禁做空(防災)")
                return

        bo, bh, bl, bc, bv = get_ohlcv('BTC-USD', '4h', '3mo', prefer_binance=True)
        if not bc or len(bc) < 95:
            set_short_gate(False, "BTC 4h 資料不足(保守鎖)")
            return
        bb_h, bb_l, bb_c = bh[:-1], bl[:-1], bc[:-1]
        bst, bdesc = _sf.structure_state_machine(bb_h, bb_l, bb_c, window=5, min_disp=0.5, span=90)
        eo, eh, el, ec, ev = get_ohlcv('ETH-USD', '4h', '3mo', prefer_binance=True)
        est = "range"
        if ec and len(ec) >= 95:
            e_h, e_l, e_c = eh[:-1], el[:-1], ec[:-1]
            est, _ = _sf.structure_state_machine(e_h, e_l, e_c, window=5, min_disp=0.5, span=90)
        allow = (bst == 'downtrend') and (est != 'uptrend')
        reason = f"BTC日線空頭·BTC4h={bst}·ETH4h={est}"
        set_short_gate(allow, reason)
        print(f"  [防守][警告] 做空結構閘門: {reason} → {'放行做空' if allow else '鎖住做空(防災)'}")
    except Exception as e:
        set_short_gate(False, f"閘門計算異常: {str(e)[:30]}")


def market_regime_crypto():
    """大盤市況(BTC/ETH 多時間週期 + 費率)"""
    try:
        bt = next(x for x in top20_universe() if x['symbol'] == 'BTCUSDT')
        chg = bt['chg24h']
        fr = get_funding()
        crowded = fr is not None and fr > 0.05
        adx_val = getattr(market_regime_crypto, 'adx', None)
        ma20_bull = None
        try:
            import urllib.request as _ur
            _url = "https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=4h&limit=60"
            with _ur.urlopen(_ur.Request(_url, headers=UA), timeout=15) as _resp:
                _d = json.load(_resp)
            _closes = [float(x[4]) for x in _d]
            _last = _closes[-1]
            _ma20 = sum(_closes[-20:]) / 20 if len(_closes) >= 20 else _last
            ma20_bull = _last > _ma20
        except Exception:
            ma20_bull = None

        if chg < -2 or (fr is not None and fr < -0.05):
            regime = "空頭"
        elif chg > 2 or (ma20_bull is True and chg > 0):
            regime = "多頭"
        else:
            regime = "盤整"

        strength = abs(chg) / 4 * 100
        trend_score = max(0, min(100, strength))
        if adx_val is not None and adx_val <= 18 and 0.5 < chg < 2:
            regime = "盤整"
            trend_score = min(trend_score, 15)
        if crowded:
            trend_score *= 0.7
        if fr is not None and abs(fr) > 0.1:
            trend_score *= 0.8
        note = f"BTC 24h {chg:.1f}% | 趨勢強度{trend_score:.0f}"
        if adx_val is not None:
            note += f" | 4hADX{adx_val:.0f}"
        if fr is not None:
            note += f" | 費率{fr:.3f}%" + ("多頭擁擠[警示]" if crowded else "")
        return {
            "regime": regime, "note": note, "btc_chg": chg, "funding": fr,
            "crowded": crowded, "trend_score": round(trend_score, 1), "adx": adx_val
        }
    except Exception as e:
        return {"regime": "unknown", "error": str(e), "trend_score": 50}


def mtf_direction(ysym):
    """回傳 (層數, 方向) — 解析 multiframe 的「三層共振」行"""
    try:
        import re
        pwd = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        r = subprocess.run(
            [sys.executable, os.path.join(pwd, 'pipelines', 'multiframe.py'), ysym],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=50
        )
        out = r.stdout + r.stderr
        m = re.search(r'三層共振:\s*([^\n]+)', out)
        if not m:
            return 0, "未知", out
        seg = m.group(1)
        level = seg.count('+') + seg.count('-')
        n_up = seg.count('(多頭)')
        n_down = seg.count('(空頭)')
        if n_down >= 2 and n_up == 0:
            dirn = "空頭"
        elif n_up == 0 and n_down == 2:
            dirn = "空頭"
        elif n_up >= 2:
            dirn = "多頭"
        elif n_up == 1 and n_down == 2:
            dirn = "空頭"
        elif n_down >= 3:
            dirn = "空頭"
        elif n_up >= 3:
            dirn = "多頭"
        else:
            dirn = "盤整"
        return level, dirn, out
    except Exception:
        return 0, "未知", ""


def hard_exclude_crypto(price, o, h, l, c, v):
    """插針爆量長黑硬排除"""
    try:
        if len(c) < 20:
            return False
        chg = (c[-1] / c[-2] - 1) * 100 if c[-2] else 0
        _avg5 = sum(v[-7:-2]) / 5 if len(v) >= 7 else sum(v[-6:-1]) / 5
        _closed_hit = v[-2] > 2 * _avg5 if _avg5 else False
        _form_hit = False
        try:
            from datetime import datetime as _dt, timezone as _tz
            _now = _dt.now(_tz.utc)
            _prog = ((_now.hour * 60 + _now.minute) % 240) / 240.0
            if _prog >= 0.15 and _avg5:
                _form_hit = (v[-1] / _prog) > 2 * _avg5
        except Exception:
            _form_hit = False
        if chg < -5 and (_closed_hit or _form_hit):
            return True
        return False
    except Exception as e:
        # Fail-closed: cannot evaluate dump/spike → exclude rather than let it through.
        _log_warn(f"hard_exclude_crypto failed closed: {type(e).__name__}: {e}")
        return True


def detect_obv_lead_td9(c, v, n_window=20):
    """偵測 OBV量價領先突破(未過濾) + TD數到9。回傳 (obv_lead, td9) 布林。"""
    if not c or not v or len(c) < n_window + 2 or len(v) < len(c):
        return (False, False)
    try:
        global ta
        if ta is None:
            import tw_technical as ta
        obv_arr = ta.obv(c, v)
        nw = n_window
        if len(obv_arr) < nw + 1:
            return (False, False)
        px_hi_prev = max(c[-1 - nw:-1])
        obv_hi_prev = max(obv_arr[-1 - nw:-1])
        obv_lead = bool(obv_arr[-1] > obv_hi_prev and c[-1] < px_hi_prev)
        tdc = 0
        td9 = False
        for _k in range(max(1, len(c) - 40), len(c)):
            if _k >= 4 and c[_k] > c[_k - 4]:
                tdc += 1
            else:
                tdc = 0
            if tdc >= 9:
                td9 = True
                break
        return (obv_lead, td9)
    except Exception as e:
        _log_warn(f"detect_obv_lead_td9 failed: {type(e).__name__}: {e}")
        return (False, False)


ETH_BTC_RATIO_THRESHOLD = 0.032


def eth_btc_ratio_signal():
    """算 ETH/BTC 比率, 回傳 {ratio, trigger(bool), note} 或 None(資料不足)。"""
    try:
        e = get_ohlcv('ETH-USD', '4h', '1mo', prefer_binance=True)[3]
        b = get_ohlcv('BTC-USD', '4h', '1mo', prefer_binance=True)[3]
        if not e or not b or len(e) < 5 or len(b) < 5:
            return None
        ratio = e[-1] / b[-1]
        trigger = ratio < ETH_BTC_RATIO_THRESHOLD
        return {
            "ratio": round(ratio, 4),
            "trigger": trigger,
            "note": f"跌破{ETH_BTC_RATIO_THRESHOLD}→做多ETH觀察(樣本外t~2.8需積累)" if trigger else f"在{ETH_BTC_RATIO_THRESHOLD}之上,不觸發"
        }
    except Exception as e:
        _log_warn(f"eth_btc_ratio_signal failed: {type(e).__name__}: {e}")
        return None


def record_ethbtc_ratio(ratio_info, db_path=None):
    """把比率觀察訊號記入獨立表 crypto_ethbtc_research。4h冷卻。"""
    if not ratio_info:
        return False
    try:
        if db_path is None:
            pwd = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            db_path = os.path.join(pwd, "data", "crypto_signals.db")
        con = get_db_connection(db_path)
        now = _sig_now_str()
        has = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='crypto_ethbtc_research'").fetchone()
        if not has:
            con.execute("CREATE TABLE crypto_ethbtc_research AS SELECT * FROM crypto_sig WHERE 1=0")
        tbl = 'crypto_ethbtc_research'
        last = con.execute("SELECT ts FROM %s WHERE symbol='ETHBTC_RATIO' ORDER BY ts DESC LIMIT 1" % tbl).fetchone()
        if last:
            try:
                dt = datetime.strptime(last[0], "%Y-%m-%d %H:%M")
                _now_dt = _mt.now_naive() if _mt else datetime.now()
                if (_now_dt - dt).total_seconds() < 4 * 3600:
                    con.close()
                    return False
            except Exception:
                pass
        con.execute(
            "INSERT INTO %s (ts,symbol,score,price,entry_low,entry_high,"
            "liq_long,liq_short,funding,regime,struct,direction,stop,target,side_score)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)" % tbl,
            (now, 'ETHBTC_RATIO', 85.0, round(ratio_info['ratio'], 4), 0, 0, 0, 0, None, 'ratio', None,
             'eth_long' if ratio_info['trigger'] else 'none', None, None, 85.0 if ratio_info['trigger'] else 0.0)
        )
        con.commit()
        con.close()
        return True
    except Exception as e:
        _log_warn(f"record_ethbtc_ratio failed: {type(e).__name__}: {e}")
        return False


def _light(direction):
    """方向紅綠燈"""
    return {"多頭": "[多]", "空頭": "[空]", "盤整": "[中立]"}.get(direction, "[中立]")


def _ls_interpret(ls):
    """多空比解讀"""
    if ls is None:
        return "N/A"
    if ls > 1.5:
        return f"{ls:.2f} 偏高→散戶過度看多, 接近短頂/警惕回吐"
    if ls < 0.7:
        return f"{ls:.2f} 偏低→散戶過度看空, 可能超跌反彈"
    return f"{ls:.2f} 平衡"


def _funding_interpret(fr):
    """資金費率解讀"""
    if fr is None:
        return "N/A"
    if fr > 0.05:
        return f"{fr:.3f}% 過高→多頭擁擠, 回檔風險"
    if fr < 0:
        return f"{fr:.3f}% 負費率→空頭勢, 可能是反彈點"
    if fr > 0.02:
        return f"{fr:.3f}% 偏高, 注意"
    return f"{fr:.3f}% 溫和健康"


_VOL_SCALE_SMOOTH = 1.0


def _vol_scale_continuous():
    """連續波動縮放因子: 取代離散高/中/低硬壓。依 BTC 4h ATR ratio 連續映射。"""
    global _VOL_SCALE_SMOOTH
    try:
        o, h, l, c, v = get_ohlcv("BTC-USD", "4h", "3mo")
        if len(c) < 40:
            return _VOL_SCALE_SMOOTH
        atr_now = _atr(h, l, c, 7)
        atr_hist = []
        for i in range(len(c) - 30, len(c)):
            s = max(0, i - 8)
            a = _atr(h[s:i], l[s:i], c[s:i], 7)
            if a:
                atr_hist.append(a)
        if not atr_now or not atr_hist:
            return _VOL_SCALE_SMOOTH
        avg = sum(atr_hist) / len(atr_hist)
        ratio = (atr_now / avg) if avg > 0 else 1.0
        scale = max(0.5, min(1.0, 1.0 / ratio))
        _VOL_SCALE_SMOOTH = 0.94 * scale + 0.06 * _VOL_SCALE_SMOOTH
        return _VOL_SCALE_SMOOTH
    except Exception:
        return _VOL_SCALE_SMOOTH


def global_vol_risk():
    """BTC 4h ATR 異常觸發全局降倉。回傳 (risk_level, desc)"""
    try:
        o, h, l, c, v = get_ohlcv("BTC-USD", "4h", "3mo")
        if len(c) < 40:
            return "中", "BTC資料不足"
        atr_now = _atr(h, l, c, 7)
        atr_hist = []
        for i in range(len(c) - 30, len(c)):
            s = max(0, i - 8)
            a = _atr(h[s:i], l[s:i], c[s:i], 7)
            if a:
                atr_hist.append(a)
        if not atr_now or not atr_hist:
            return "中", "ATR計算失敗"
        avg = sum(atr_hist) / len(atr_hist)
        ratio = atr_now / avg
        if ratio >= 2.0:
            return "高", f"BTC 4h ATR={atr_now:.0f} 為均值{avg:.0f}的{ratio:.1f}倍(≥2倍) → 波動劇烈, 建議倉位≤30%或空倉"
        if ratio >= 1.5:
            return "中", f"BTC 4h ATR={atr_now:.0f} 為均值{avg:.0f}的{ratio:.1f}倍 → 波動偏高, 建議降倉至50%"
        return "低", f"BTC 4h ATR={atr_now:.0f} 正常(均值{avg:.0f})"
    except Exception as e:
        return "中", f"波動率計算失敗: {e}"
