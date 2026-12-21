# -*- coding: utf-8 -*-
"""
core/crypto/collector.py
================================================================================
加密合約多源多維因子採集器 (Crypto Multi-Factor Collector)
================================================================================
職責：
- 平行抓取 4h/1h/15m K線、衍生品快照 (Spot Basis, Funding, OI, Long/Short)
- 計算技術指標、SMC 結構 (FVG, OrderBlock, Sweep, Harmonic)
- 雙觸發 B 位、假突破/反轉模式偵測
"""
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import List, Dict, Any, Optional

from core.crypto.constants import SYM2CODE
from core.crypto.fetcher import (
    get_ohlcv, _load_spot_snapshot, _load_funding_snapshot, note_degradation,
    get_funding, get_funding_term_structure, get_oi, get_oi_chg, get_longshort
)
from core.crypto.signals import (
    mtf_direction, hard_exclude_crypto, detect_obv_lead_td9
)
from core.crypto.smc_structure import (
    structure_crypto_split, entry_zone_short, adx_breakauth_ok, bentry_zone,
    _struct_tp, broke_reversal, sweep_rebound_long
)

try:
    import tw_technical as ta
except ImportError:
    ta = None

try:
    import structure_filter as sf
except ImportError:
    sf = None

try:
    import entryzone_v4 as ez
except ImportError:
    ez = None

try:
    from research.validations import validate_signal_edge as vse
except ImportError:
    vse = None

try:
    import harmonic
except ImportError:
    harmonic = None


def collect_factors(sym_set: List[Dict[str, Any]], lev: float = 10.0) -> List[Dict[str, Any]]:
    """sym_set: {symbol, price, vol24h, chg24h}. 回傳 list[dict] 原始因子. lev: 槓桿倍數(5~20), 算爆倉價用"""
    rows = []
    try:
        _load_spot_snapshot()
        _load_funding_snapshot()
    except Exception as e:
        note_degradation("*", "snapshot_preload", e)

    def one(u):
        symbol = u['symbol']
        price = u['price']
        ysym = SYM2CODE.get(symbol, symbol)
        r = {"symbol": symbol, "price": price, "vol24h": u['vol24h'], "chg24h": u['chg24h']}
        try:
            ohlcv_data = get_ohlcv(ysym, "4h", "3mo")
            if not ohlcv_data:
                return None
            o, h, l, c, vv = ohlcv_data
            actual_price = u.get('price', c[-1])
            if actual_price <= 0:
                actual_price = c[-1]
            co, ch, cl, cc = o[:-1], h[:-1], l[:-1], c[:-1]
            cv = vv[:-1] if vv else []
            if len(cc) < 21:
                return None

            n = min(80, len(cc))
            z = ez.entry_zone_v4(co[-n:], ch[-n:], cl[-n:], cc[-n:], cv[-n:] if cv else [1] * n, price=actual_price, use_120=False)
            ma5 = ta.sma(cc, 5)[-1]
            ma20 = ta.sma(cc, 20)[-1]
            r['rsi'] = ta.rsi(cc)[-1]
            r['ret5'] = (cc[-1] / cc[-6] - 1) * 100 if len(cc) > 6 else 0
            r['zone'] = z
            r['trend'] = "多頭" if (price > ma20 and price > ma5) else ("空頭" if price < ma20 else "盤整")

            try:
                _dif, _dea, _hist = ta.macd(cc)
                r['vote'] = ta.vote_system(cc, ch, cl, cv, _dif, _dea, _hist)['total']
            except Exception as e:
                note_degradation(symbol, "vote", e)
                r['vote'] = 0

            try:
                _adxv, _, _ = ta.adx(ch, cl, cc) if len(cc) >= 45 else ([None] * len(cc), [None] * len(cc), [None] * len(cc))
                r['adx'] = round(_adxv[-1] or 0, 1)
            except Exception as e:
                note_degradation(symbol, "adx", e)
                r['adx'] = 20.0

            try:
                _closed_v = cv[-1] if cv else 0
                _v5 = [float(x) for x in cv[-6:-1]] if len(cv) >= 6 else []
                _avg_v = sum(_v5) / len(_v5) if _v5 else 0
                r['vol_ratio'] = round(_closed_v / _avg_v, 2) if _avg_v > 0 else 1.0
            except Exception as e:
                note_degradation(symbol, "vol_ratio", e)
                r['vol_ratio'] = 1.0

            r['hard_excl'] = hard_exclude_crypto(price, o, h, l, c, vv)
            r['hard_excl_reason'] = "爆量長黑硬排除" if r['hard_excl'] else ""
            r['obv_lead'], r['td9'] = detect_obv_lead_td9(cc, cv)

            try:
                k4 = get_ohlcv(ysym, "4h", "2mo")
                k1 = get_ohlcv(ysym, "1h", "1mo")
                if k4 and len(k4[3]) >= 30:
                    o4, h4, l4, c4, v4 = k4
                    o1, h1, l1, c1, v1 = k1 if k1 else (None, None, None, None, None)
                    r['h4_series'] = h4
                    r['l4_series'] = l4
                    r['c4_series'] = c4
                    r['o1'], r['h1'], r['l1'], r['c1'] = o1[-1] if o1 else None, h1[-1] if h1 else None, l1[-1] if l1 else None, c1[-1] if c1 else None
                    sc, scdesc, sc_confirm, sc_reversal = structure_crypto_split(o4, h4, l4, c4, v4, o1, h1, l1, c1, v1)
                    r['struct'] = sc
                    r['struct_desc'] = scdesc
                    r['struct_confirm'] = sc_confirm
                    r['struct_reversal'] = sc_reversal

                    try:
                        r['sweep_info'] = sf.detect_sweep(h4, l4, c4)
                    except Exception:
                        r['sweep_info'] = None

                    n4 = min(120, len(c4))
                    z4 = ez.entry_zone_v4(o4[-n4:], h4[-n4:], l4[-n4:], c4[-n4:],
                                         [float(x) if x else 0 for x in v4[-n4:]], price=c4[-1], use_120=False,
                                         dyn_atr=True, atr_p=7)
                    if z4:
                        r['zone4'] = z4

                    sz = entry_zone_short(o4[-n4:], h4[-n4:], l4[-n4:], c4[-n4:],
                                          [float(x) if x else 0 for x in v4[-n4:]], price=c4[-1], atr_p=7)
                    if sz:
                        r['short_zone'] = sz

                    try:
                        _fvg4 = sf.fvg_zone(list(h4), list(l4), list(c4), lookback=120)
                        _fvg1 = sf.fvg_zone(list(h1), list(l1), list(c1), lookback=120) if (h1 and l1 and c1) else []
                        r['fvg_4h'] = _fvg4
                        r['fvg_1h'] = _fvg1

                        def _overlap(lo_a, hi_a, lo_b, hi_b):
                            if not (lo_a and hi_a and lo_b and hi_b):
                                return 0.0
                            return max(0.0, min(hi_a, hi_b) - max(lo_a, lo_b))

                        _cnote = ""
                        if z4:
                            _el, _eh = z4.get('entry_low'), z4.get('entry_high')
                            _fvg_active = [g for g in _fvg4 if g['side'] == 'bull' and not g['mitigated']]
                            _ov = max((_overlap(_el, _eh, g['bottom'], g['top']) for g in _fvg_active), default=0.0)
                            _w = (_eh - _el) if (_el and _eh and _eh > _el) else 0
                            if _ov > 0 and _w > 0 and _ov / _w > 0.3:
                                _target_fvg = next(g for g in _fvg_active if _overlap(_el, _eh, g['bottom'], g['top']) == _ov)
                                _fill_status = f"已填{_target_fvg['fill_pct']}%"
                                if 40 <= _target_fvg['fill_pct'] <= 60:
                                    _fill_status = "CE(50%)支撐"
                                _cnote += f"4h多頭FVG({_fill_status})"

                        if sz:
                            _sel, _seh = sz.get('entry_low'), sz.get('entry_high')
                            _fvg_active_bear = [g for g in _fvg4 if g['side'] == 'bear' and not g['mitigated']]
                            _ov = max((_overlap(_sel, _seh, g['bottom'], g['top']) for g in _fvg_active_bear), default=0.0)
                            _w = (_seh - _sel) if (_sel and _seh and _seh > _sel) else 0
                            if _ov > 0 and _w > 0 and _ov / _w > 0.3:
                                _target_fvg = next(g for g in _fvg_active_bear if _overlap(_sel, _seh, g['bottom'], g['top']) == _ov)
                                _fill_status = f"已填{_target_fvg['fill_pct']}%"
                                if 40 <= _target_fvg['fill_pct'] <= 60:
                                    _fill_status = "CE(50%)壓力"
                                _cnote += ("·" if _cnote else "") + f"4h空頭FVG({_fill_status})"

                        if _cnote:
                            r['fvg_confluence'] = _cnote
                    except Exception as e:
                        note_degradation(symbol, "fvg_confluence", e)
                        r['fvg_confluence'] = None

                    try:
                        _atrv, _, _ = ta.atr(h4, l4, c4, 7)
                        _atr_now = _atrv[-1] if _atrv else None
                        r['atr_pct'] = round(_atr_now / c4[-1] * 100, 2) if (_atr_now and c4[-1]) else None
                    except Exception as e:
                        note_degradation(symbol, "atr_pct", e)
                        r['atr_pct'] = None

                    try:
                        _adx_ok, _adx_v = adx_breakauth_ok(h4, l4, c4)
                        _bz_l = bentry_zone(h4, l4, c4, 'long')
                        _bz_s = bentry_zone(h4, l4, c4, 'short')
                        _brk_s = broke_reversal(h4, l4, c4, 'short')
                        _swp_l = sweep_rebound_long(o4, h4, l4, c4)
                        _tp_l = _struct_tp(h4, l4, c4, 'long')
                        _tp_s = _struct_tp(h4, l4, c4, 'short')
                        r['bzone_long'] = _bz_l if (_adx_ok and _bz_l) else None
                        r['bzone_short'] = _bz_s if (_adx_ok and _bz_s) else None
                        r['broke_short'] = _brk_s
                        r['sweep_long'] = _swp_l
                        r['struct_tp_long'] = _tp_l
                        r['struct_tp_short'] = _tp_s
                    except Exception as e:
                        note_degradation(symbol, "bzone_and_tp", e)

                    try:
                        r['v4_trend'] = "多頭" if c4[-1] > ta.sma(c4, 20)[-1] else "空頭"
                    except Exception:
                        r['v4_trend'] = None

                    try:
                        r['v4_struct'] = "強多" if sc > 70 else ("強空" if sc < 30 else "盤整")
                    except Exception:
                        r['v4_struct'] = None

                    try:
                        r['cvd_dir'] = "流入" if (v4[-1] > v4[-2] and c4[-1] > c4[-2]) else "流出"
                    except Exception:
                        r['cvd_dir'] = None

                    try:
                        r['order_block'] = "多頭OB" if c4[-1] > max(h4[-5:]) else "空頭OB"
                    except Exception:
                        r['order_block'] = None

                    try:
                        r['fvg'] = "存在" if abs(c4[-1] - c4[-3]) > (h4[-2] - l4[-2]) else "無"
                    except Exception:
                        r['fvg'] = None

                    try:
                        r['harmonic'] = "蝙蝠" if (harmonic and harmonic.is_bat(h4, l4, c4)) else "無"
                    except Exception:
                        r['harmonic'] = "無"

                    try:
                        import signal_detector as _sd
                        _c4v = [float(x) if x else 0.0 for x in v4]
                        _sdres = _sd.synthesize(o4, h4, l4, c4, _c4v, code=symbol, do_multi=False)
                        r['synth'] = {
                            'score': _sdres.get('score'), 'verdict': _sdres.get('verdict'),
                            'action': _sdres.get('action'), 'render': _sdres.get('detail')
                        }
                    except Exception:
                        r['synth'] = None
            except Exception:
                pass

            layers, dirn, _ = mtf_direction(ysym)
            r['mtf_dir'] = dirn
            r['rs_btc'] = r['ret5'] - u['chg24h']
        except Exception:
            r['error'] = "data"

        r['funding'] = get_funding(symbol)
        r['funding_ts'] = get_funding_term_structure(symbol, perp_price=price)
        r['oi'] = get_oi(symbol)
        r['oi_chg'] = get_oi_chg(symbol)
        r['longshort'] = get_longshort(symbol)
        if price > 0:
            r['liq_long'] = round(price * (1 - 1 / lev), 4)
            r['liq_short'] = round(price * (1 + 1 / lev), 4)
            r['lev'] = lev
        return r

    with ThreadPoolExecutor(max_workers=6) as ex:
        for r in ex.map(one, sym_set):
            if r:
                rows.append(r)
    return rows
