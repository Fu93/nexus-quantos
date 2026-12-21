# -*- coding: utf-8 -*-
"""
core/crypto/fetcher.py
================================================================================
加密市場行情抓取、雙通道備援、快取與可觀測性降級遙測
(Crypto Market Data Fetcher & Observability)
================================================================================
"""
import json
import time
import urllib.request
import urllib.parse
import threading
from typing import Optional, Dict, Any, Tuple, List
from collections import Counter

from core.crypto.constants import SYM2CODE

# 日誌子系統
try:
    from core.logger import setup_logger as _setup_logger
    _log = _setup_logger("crypto_futures")
except Exception:
    _log = None

def _log_warn(msg: str):
    if _log is not None:
        try:
            _log.warning(msg)
        except Exception:
            pass

def _log_err(msg: str):
    if _log is not None:
        try:
            _log.error(msg)
        except Exception:
            pass

UA = {'User-Agent': 'Mozilla/5.0'}

def _get(url: str):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)

# ── 2026-10-03 可觀測性降級遙測 ──
_DEGRADATIONS = []            # [(symbol, factor, exc_type, msg)]
_DEGRADED_SYMBOLS = set()     # 有任一因子降級的 symbol
_DEGRADED_BY_SYMBOL = {}      # symbol -> set(factor)，供寫入 crypto_sig.degraded

def note_degradation(symbol, factor, exc=None, detail=""):
    """記錄一次因子/資料降級。不改變任何數值行為，只留下痕跡。"""
    sym = str(symbol)
    if exc is not None:
        exc_type = type(exc).__name__
        msg = detail or str(exc)[:200]
    else:
        exc_type = "-"
        msg = detail
    _DEGRADATIONS.append((sym, str(factor), exc_type, msg))
    _DEGRADED_SYMBOLS.add(sym)
    _DEGRADED_BY_SYMBOL.setdefault(sym, set()).add(str(factor))

def degraded_factors_for(symbol):
    """該 symbol 這輪降級的因子清單（寫入 DB 用）。"""
    return ",".join(sorted(_DEGRADED_BY_SYMBOL.get(str(symbol), ())))

def flush_degradations(evaluated=0, threshold=0.25):
    """彙總輸出本輪降級並清空。回傳摘要 dict。"""
    n = len(_DEGRADATIONS)
    per_factor = Counter(f for _, f, _, _ in _DEGRADATIONS)
    per_exc = Counter(t for _, _, t, _ in _DEGRADATIONS)
    rate = (len(_DEGRADED_SYMBOLS) / evaluated) if evaluated else 0.0
    summary = {
        "count": n,
        "symbols": len(_DEGRADED_SYMBOLS),
        "by_factor": dict(per_factor),
        "by_exc": dict(per_exc),
        "evaluated": evaluated,
        "symbol_rate": round(rate, 3)
    }
    if n:
        text = (f"因子降級 {n} 筆 / {len(_DEGRADED_SYMBOLS)} 幣"
                f"(評估 {evaluated} 幣, 比例 {rate:.0%}) "
                f"依因子={dict(per_factor)} 依例外={dict(per_exc)}")
        if evaluated and rate >= threshold:
            _log_err("[可觀測降級] 系統性降級: " + text
                     + " —— 本輪評分基礎可能失效, 訊號請以 degraded 欄位判讀")
        else:
            _log_warn("[可觀測降級] " + text)
        print(f"  [降級] {text}")
    elif _log is not None:
        _log.info(f"[可觀測降級] 本輪無因子降級 (評估 {evaluated} 幣)")
    _DEGRADATIONS.clear()
    _DEGRADED_SYMBOLS.clear()
    _DEGRADED_BY_SYMBOL.clear()
    return summary

def yahoo_ohlcv(sym, interval="4h", range_="3mo"):
    """抓加密 OHLCV (任意時間框架)。回傳 (o,h,l,c,v) 已填補列表。"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval={interval}&range={range_}"
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            dd = json.load(r)
        res = dd['chart']['result']
        if not res:
            return [], [], [], [], []
        q = res[0]['indicators']['quote'][0]
        c = [x for x in q.get('close') or []]
        h = [x for x in q.get('high') or []]
        l = [x for x in q.get('low') or []]
        v = [x for x in q.get('volume') or []]
        o = [x for x in q.get('open') or []]
        def fill(vals):
            out = []
            prev = None
            for x in vals:
                out.append(prev if x is None else x)
                prev = out[-1]
            return out
        if len(c) < 20:
            return [], [], [], [], []
        return fill(o), fill(h), fill(l), fill(c), fill(v)
    except Exception:
        return [], [], [], [], []

def _code2sym():
    """Yahoo代號('BTC-USD')→Binance代號('BTCUSDT') 反查表"""
    if not hasattr(_code2sym, 'cache'):
        _code2sym.cache = {v: k for k, v in SYM2CODE.items()}
    return _code2sym.cache

def get_kline_binance(ysym, interval="4h", limit=540):
    """Binance K線(備援資料源)。ysym 例如 'BTC-USD'。回傳 (o,h,l,c,v) 或 None。"""
    try:
        bsym = _code2sym().get(ysym)
        if not bsym:
            return None
        url = f"https://fapi.binance.com/fapi/v1/klines?symbol={bsym}&interval={interval}&limit={limit}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as _resp:
            d = json.load(_resp)
        if not d:
            return None
        o = [float(x[1]) for x in d]
        h = [float(x[2]) for x in d]
        l = [float(x[3]) for x in d]
        c = [float(x[4]) for x in d]
        v = [float(x[5]) for x in d]
        if len(c) < 30:
            return None
        return o, h, l, c, v
    except Exception as e:
        _log_warn(f"get_kline_binance failed: {type(e).__name__}: {e}")
        return None

_OHLCV_CACHE = {}
_OHLCV_CACHE_LOCK = threading.Lock()
_OHLCV_TTL_SEC = 120.0
_OHLCV_CACHE_MAX = 256
_SRC_COUNT = {'binance': 0, 'yahoo': 0}

def src_summary():
    """資料源使用統計：回傳 'Binance 95% / Yahoo 5%' 字串"""
    b = _SRC_COUNT.get('binance', 0)
    y = _SRC_COUNT.get('yahoo', 0)
    tot = b + y
    if tot == 0:
        return "-"
    return f"Binance {b/tot*100:.0f}% / Yahoo {y/tot*100:.0f}%"

def get_ohlcv(ysym, interval="4h", range_="3mo", prefer_binance=True):
    """首選 Binance(生命線備援), 失敗 fallback Yahoo。回傳 (o,h,l,c,v)。"""
    import sys
    cf_mod = sys.modules.get('crypto_futures')
    _HIST_CTX = getattr(cf_mod, '_HIST_CTX', None) if cf_mod else None
    if isinstance(_HIST_CTX, dict):
        key = f"{ysym}:{interval}"
        hist = _HIST_CTX.get('klines', {}).get(key)
        if hist:
            lookback = {'3mo': 540, '1mo': 720}.get(range_, 540)
            seq = [x for x in hist if x['ts_ms'] <= _HIST_CTX['asof_ms']]
            if seq:
                sub = seq[-lookback:]
                o = [x['o'] for x in sub]
                h = [x['h'] for x in sub]
                l = [x['l'] for x in sub]
                c = [x['c'] for x in sub]
                v = [x['v'] for x in sub]
                return o, h, l, c, v

    ck = (ysym, interval, range_, bool(prefer_binance))
    _now = time.monotonic()
    with _OHLCV_CACHE_LOCK:
        _hit = _OHLCV_CACHE.get(ck)
        if _hit and (_now - _hit[0]) < _OHLCV_TTL_SEC:
            return _hit[1]

    _SRC_COUNT['binance'] = _SRC_COUNT.get('binance', 0)
    _SRC_COUNT['yahoo'] = _SRC_COUNT.get('yahoo', 0)
    ysym = SYM2CODE.get(ysym, ysym)
    r = None
    if prefer_binance:
        r = get_kline_binance(ysym, interval)
    if r is None:
        r = yahoo_ohlcv(ysym, interval, range_)
    if r is not None:
        with _OHLCV_CACHE_LOCK:
            _SRC_COUNT['binance'] = _SRC_COUNT.get('binance', 0) + (1 if prefer_binance and r else 0)
            _SRC_COUNT['yahoo'] = _SRC_COUNT.get('yahoo', 0) + (1 if not prefer_binance or not r else 0)
            if len(_OHLCV_CACHE) >= _OHLCV_CACHE_MAX:
                _OHLCV_CACHE.pop(min(_OHLCV_CACHE, key=lambda k: _OHLCV_CACHE[k][0]), None)
            _OHLCV_CACHE[ck] = (time.monotonic(), r)
    return r

# 別名相容 (修復 core/unified_engine.py 等外部調用)
get_candles = get_ohlcv

def get_funding(sym="BTCUSDT", limit=3):
    import sys
    cf_mod = sys.modules.get('crypto_futures')
    _HIST_CTX = getattr(cf_mod, '_HIST_CTX', None) if cf_mod else None
    if isinstance(_HIST_CTX, dict) and _HIST_CTX.get('funding') is not None:
        return float(_HIST_CTX['funding'])
    try:
        d = _get(f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={sym}&limit={limit}")
        return float(d[-1]['fundingRate']) * 100
    except Exception as e:
        _log_warn(f"get_funding failed: {type(e).__name__}: {e}")
        return None

_SPOT_SNAP = {"ts": 0.0, "data": {}}
_FUNDING_SNAP = {"ts": 0.0, "data": {}}
_SPOT_FAIL_LOGGED = [False]
_SNAP_TTL = 600.0
_SPOT_SNAP_LOCK = threading.Lock()
_FUNDING_SNAP_LOCK = threading.Lock()

def _load_spot_snapshot(force=False):
    if not force and (time.time() - _SPOT_SNAP['ts']) < _SNAP_TTL:
        return _SPOT_SNAP['data']
    import sys
    cf_mod = sys.modules.get('crypto_futures')
    if cf_mod and isinstance(getattr(cf_mod, '_HIST_CTX', None), dict):
        return _SPOT_SNAP['data']
    with _SPOT_SNAP_LOCK:
        if not force and (time.time() - _SPOT_SNAP['ts']) < _SNAP_TTL:
            return _SPOT_SNAP['data']
        px = {}
        try:
            d = _get("https://api.bybit.com/v5/market/tickers?category=spot")
            lst = ((d or {}).get('result') or {}).get('list') or []
            px = {x['symbol']: float(x['lastPrice']) for x in lst if x.get('symbol') and x.get('lastPrice')}
        except Exception as _e:
            px = {}
            if not _SPOT_FAIL_LOGGED[0]:
                print(f"  (funding_ts: Bybit spot 快照取得失敗, 基差計算退回 perp 價: {_e})")
                _SPOT_FAIL_LOGGED[0] = True
        _SPOT_SNAP['data'] = px
        _SPOT_SNAP['ts'] = time.time()
        return _SPOT_SNAP['data']

def _load_funding_snapshot(force=False):
    if not force and (time.time() - _FUNDING_SNAP['ts']) < _SNAP_TTL:
        return _FUNDING_SNAP['data']
    import sys
    cf_mod = sys.modules.get('crypto_futures')
    if cf_mod and isinstance(getattr(cf_mod, '_HIST_CTX', None), dict):
        return _FUNDING_SNAP['data']
    with _FUNDING_SNAP_LOCK:
        if not force and (time.time() - _FUNDING_SNAP['ts']) < _SNAP_TTL:
            return _FUNDING_SNAP['data']
        try:
            d = _get("https://fapi.binance.com/fapi/v1/premiumIndex")
            rates = {x['symbol']: float(x.get('lastFundingRate') or 0) * 100 for x in (d or []) if x.get('symbol')}
            _FUNDING_SNAP['data'] = rates if rates else {}
            _FUNDING_SNAP['ts'] = time.time()
            return _FUNDING_SNAP['data']
        except Exception as e:
            _FUNDING_SNAP['data'] = {}
            _FUNDING_SNAP['ts'] = time.time()
            _log_warn(f"資金費率快照取得失敗（跨幣 Z-Score 將恆為 0）: {type(e).__name__}: {e}")
            note_degradation("*", "funding_snapshot", e)
            return _FUNDING_SNAP['data']

def get_funding_term_structure(sym="BTCUSDT", limit=9, spot_price=None, perp_price=None,
                                all_symbols_latest_rates=None):
    try:
        from core.funding_rate_term_structure import FundingRateTermStructureEngine
        if spot_price is None:
            spot_price = _load_spot_snapshot().get(sym)
        if spot_price is None or spot_price <= 0:
            spot_price = perp_price
        if all_symbols_latest_rates is None:
            _fsnap = _load_funding_snapshot()
            if _fsnap:
                all_symbols_latest_rates = list(_fsnap.values())
        d = _get(f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={sym}&limit={limit}")
        if d and len(d) >= 3:
            rates = [float(x['fundingRate']) * 100 for x in d]
            res = FundingRateTermStructureEngine.analyze_single(
                symbol=sym,
                rate_history=rates,
                spot_price=spot_price,
                perp_price=perp_price,
                all_symbols_latest_rates=all_symbols_latest_rates
            )
            return {
                "funding": rates[-1],
                "slope": res.term_slope,
                "structure": res.structure_state,
                "crowd": res.crowd_signal,
                "signal": res.signal,
                "long_squeeze": res.long_squeeze_risk,
                "basis_ann_pct": res.ann_basis_pct,
                "zscore": res.zscore
            }
    except Exception:
        pass
    return None

def get_oi(sym="BTCUSDT"):
    import sys
    cf_mod = sys.modules.get('crypto_futures')
    _HIST_CTX = getattr(cf_mod, '_HIST_CTX', None) if cf_mod else None
    if isinstance(_HIST_CTX, dict) and _HIST_CTX.get('oi') is not None:
        return float(_HIST_CTX['oi'])
    try:
        return float(_get(f"https://fapi.binance.com/fapi/v1/openInterest?symbol={sym}")['openInterest'])
    except Exception as e:
        _log_warn(f"get_oi failed: {type(e).__name__}: {e}")
        return None

def get_oi_chg(sym="BTCUSDT", hours=24):
    import sys
    cf_mod = sys.modules.get('crypto_futures')
    _HIST_CTX = getattr(cf_mod, '_HIST_CTX', None) if cf_mod else None
    if isinstance(_HIST_CTX, dict) and _HIST_CTX.get('oi_chg') is not None:
        return float(_HIST_CTX['oi_chg'])
    try:
        limit = min(hours + 1, 500)
        url = f"https://fapi.binance.com/futures/data/openInterestHist?symbol={sym}&period=1h&limit={limit}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as _resp:
            d = json.load(_resp)
        if len(d) < 2:
            return None
        oi_now = float(d[-1]['sumOpenInterest'])
        oi_ref = float(d[0]['sumOpenInterest'])
        if not oi_ref or oi_ref <= 0:
            return None
        return (oi_now / oi_ref - 1) * 100
    except Exception as e:
        _log_warn(f"get_oi_chg failed: {type(e).__name__}: {e}")
        return None

def get_longshort(sym="BTCUSDT"):
    import sys
    cf_mod = sys.modules.get('crypto_futures')
    _HIST_CTX = getattr(cf_mod, '_HIST_CTX', None) if cf_mod else None
    if isinstance(_HIST_CTX, dict) and _HIST_CTX.get('longshort') is not None:
        return float(_HIST_CTX['longshort'])
    try:
        d = _get(f"https://fapi.binance.com/futures/data/globalLongShortAccountRatio?symbol={sym}&period=1h&limit=1")
        return float(d[-1]['longShortRatio']) if d else None
    except Exception as e:
        _log_warn(f"get_longshort failed: {type(e).__name__}: {e}")
        return None

def top20_universe():
    try:
        d = _get("https://fapi.binance.com/fapi/v1/ticker/24hr")
        m = {x['symbol']: x for x in d if x['symbol'] in SYM2CODE}
        ranked = sorted(m.values(), key=lambda x: float(x.get('quoteVolume', 0)), reverse=True)[:20]
        return [{"symbol": x['symbol'], "price": float(x.get('lastPrice', 0)),
                 "vol24h": float(x.get('quoteVolume', 0)) / 1e6,
                 "chg24h": float(x.get('priceChangePercent', 0))} for x in ranked]
    except Exception as e:
        return [{"error": str(e)}]
