# -*- coding: utf-8 -*-
"""
core/crypto/scoring.py
================================================================================
加密貨幣多因子評分與權重引擎 (Crypto Multi-Factor Scoring Engine)
================================================================================
職責：
- 橫斷面因子 Z-Score 標準化 (zscore)
- 多因子評分系統 (compute_scores):
  * 技術動能 (趨勢/RS/RS_BTC/Vote三維/ADX/RSI過熱反阻尼)
  * 資金面 (資金費率期限結構、多空比極端、OI變化與價格四象限)
  * SMC 結構與進場區品質 (Sweep/實體K線/FVG交疊/過窄進場區折價)
  * 動態體制倍率 (Regime-aware weight multipliers)
  * 一票否決與做空結構閘門連動
"""
import statistics
from typing import List, Dict, Any

from core.crypto.smc_structure import net_rr
from core.crypto import signals as _sig


def zscore(vals: List[float]) -> List[float]:
    """計算序列 Z-Score"""
    mu = statistics.mean(vals) if vals else 0
    sd = statistics.stdev(vals) if len(vals) > 1 else 1
    if sd == 0:
        sd = 1
    return [(x - mu) / sd for x in vals]


def compute_scores(rows: List[Dict[str, Any]], regime: str = '盤整') -> List[Dict[str, Any]]:
    """多因子評分(衍生股票 score_model): 固定加減分累加 + 市場狀態動態倍率, 非權重佔比"""
    ok = [r for r in rows if 'error' not in r]
    if not ok:
        return []

    z_rs = zscore([r.get('ret5', 0) for r in ok])
    z_rsbtc = zscore([r.get('rs_btc', 0) for r in ok])
    z_fund = zscore([(r.get('funding') or 0) for r in ok])
    z_ls = zscore([(r.get('longshort') or 1) for r in ok])
    z_trend = zscore([(1.5 if r.get('trend') == '多頭' else (-1 if r.get('trend') == '空頭' else 0)) for r in ok])
    z_vote = zscore([r.get('vote', 0) for r in ok])
    z_vote4 = zscore([r.get('vote4', 0) for r in ok])
    z_adx = zscore([r.get('adx', 0) for r in ok])
    results = []

    for i, r in enumerate(ok):
        struct = r.get('struct')
        dirn = r.get('mtf_dir', '盤整')
        bearish = (dirn == '空頭') or (struct is not None and struct < 30)

        if regime in ('盤整', '高波動'):
            w_tech, w_fund, w_struct = 0.8, 1.2, 1.0
        elif regime == '震盪偏多':
            w_tech, w_fund, w_struct = 1.0, 1.0, 1.1
        else:
            w_tech, w_fund, w_struct = 1.1, 0.9, 1.0

        if r.get('hard_excl') and not r.get('hard_excl_reason'):
            r['hard_excl_reason'] = "爆量長黑硬排除"

        score = 50.0
        _rsi_v = r.get('rsi')
        _rsi_contrib = 0
        if _rsi_v:
            _rsi_contrib = (min(_rsi_v, 80) - 50) / 30 * 6
            if _rsi_v > 82:
                _rsi_contrib -= 4
        score += (z_trend[i] * 8 + z_rs[i] * 5 + z_rsbtc[i] * 3) * w_tech \
              + z_vote[i] * 6 + z_vote4[i] * 3 + z_adx[i] * 2 \
              + _rsi_contrib

        _vr_ = r.get('vol_ratio')
        if _vr_ and _vr_ > 1.15 and (r.get('chg24h') or 0) > 0:
            score += 2
        elif _vr_ and _vr_ > 1.5 and (r.get('chg24h') or 0) < 0:
            score -= 2

        fts = r.get('funding_ts')
        if fts:
            if fts.get('long_squeeze'):
                score -= 8 * w_fund
            elif fts.get('structure') == 'CONTANGO' and fts.get('crowd') == 'LONG_CROWDED':
                score -= 5 * w_fund
            elif fts.get('structure') == 'BACKWARDATION' and fts.get('crowd') == 'SHORT_CROWDED':
                score += 3 * w_fund

        f = r.get('funding')
        if f is not None:
            if f > 0.10:
                score -= 12 * w_fund
            elif f > 0.05:
                score -= 7 * w_fund
            elif f > 0.03:
                score -= 3 * w_fund
            elif f < -0.05:
                score -= 5 * w_fund
            elif f < -0.03:
                score -= 3 * w_fund
        ls = r.get('longshort')
        if ls is not None:
            if 0.8 <= ls <= 1.3:
                score += 8 * w_fund
            elif ls > 1.7:
                score -= 10 * w_fund
            elif ls < 0.7:
                score -= 5 * w_fund

        _p0_redline = ""
        _tech_hot = (_rsi_v is not None and _rsi_v > 80) or (_rsi_v is not None and _rsi_v < 22) or (r.get('ret5', 0) > 15)
        _crowd = (f is not None and f > 0.05) or (ls is not None and ls > 1.7)
        if _tech_hot and _crowd:
            score -= 12 * w_tech
            _p0_redline = "追高擁擠[不追]"
        elif _rsi_v is not None and _rsi_v > 80:
            _p0_redline = "技術超買[謹慎]"
        elif _rsi_v is not None and _rsi_v < 22:
            _p0_redline = "技術超賣[反轉觀察]"

        _oc = r.get('oi_chg')
        _vr24 = r.get('chg24h', 0)
        if _oc is not None:
            if _oc > 2:
                if _vr24 > 0:
                    score += 5 * w_fund
                else:
                    score -= 4 * w_fund
            elif _oc < -2:
                if _vr24 < 0:
                    score += 3 * w_fund
                else:
                    score += 1 * w_fund
        if struct is not None:
            score += (struct - 50) * 0.3 * w_struct
        z = r.get('zone4') or r.get('zone')
        if z and z.get('rr') is not None:
            if z['rr'] >= 1.5:
                score += 7
            elif z['rr'] < 1:
                score -= 6
        vr = r.get('chg24h', 0)
        if abs(vr) > 1:
            score += min(10, vr * 0.5)

        _is_entity = False
        o1, h1, l1, c1 = r.get('o1'), r.get('h1'), r.get('l1'), r.get('c1')
        if o1 and h1 and l1 and c1:
            candle = h1 - l1
            if candle > 0:
                _is_entity = (abs(c1 - o1) / candle) >= 0.5

        _fnote = ""
        _is_sweep = False
        l4_series = r.get('l4_series')
        c4_series = r.get('c4_series')
        if l4_series and c4_series and len(l4_series) >= 24:
            _l_min = min(l4_series[-25:-5])
            if any(x < _l_min for x in l4_series[-5:-1]) and c4_series[-2] > _l_min:
                _is_sweep = True
                score += 10
                _fnote += " [防守][警告]假跌破收回(Sweep)"

        if dirn == '多頭':
            score += 8
            if _is_entity:
                score += 4
                _fnote += " 實體強突破"
        elif dirn == '空頭':
            score -= 8
            if _is_entity:
                score -= 4
                _fnote += " 實體強破位"

        _fund_note = ""
        if f is not None:
            if f <= 0:
                score += 3
                _fund_note = "費率≤0偏多"
            elif f < 0.01:
                score += 2
                _fund_note = "低費率偏多"
            elif f > 0.1:
                score -= 3
                _fund_note = "費率摀熱折價"

        if r.get('fvg_confluence') and '多頭FVG' in r.get('fvg_confluence'):
            score += 4
        if r.get('obv_lead'):
            score += 3
        if r.get('td9'):
            score += 2
        _obv_lead_note = " [統計]OBV領先" if r.get('obv_lead') else ""
        if r.get('td9'):
            _obv_lead_note += " TD9"

        desc = []
        if r.get('v4_trend'):
            desc.append(f"4h{r['v4_trend']}")
        if r.get('v4_struct'):
            desc.append(f"結構{r['v4_struct']}")
        if r.get('cvd_dir'):
            desc.append(f"CVD{r['cvd_dir']}")
        if r.get('order_block'):
            desc.append(f"OB{r['order_block']}")
        if r.get('fvg'):
            desc.append(f"FVG{r['fvg']}")
        if r.get('harmonic'):
            desc.append(f"諧波{r['harmonic']}")
        if _fnote:
            desc.append(_fnote.strip())
        if _fund_note:
            desc.append(_fund_note)
        if _obv_lead_note:
            desc.append(_obv_lead_note.strip())
        if f is not None:
            desc.append(f"費率{f:.3f}%")
            if f > 0.10:
                desc.append("費率過熱[反阻尼]")
            elif f > 0.05:
                desc.append("費率擁擠[反阻尼]")
            elif f < -0.05:
                desc.append("費率恐慌[反阻尼]")

        _sw = r.get('sweep_info') or {}
        _sweep_note = ""
        if _sw.get('bull_sweep'):
            score += 5
            _sweep_note = "發現流動性掃除(做多強化)"

        short_score = 50.0
        if _sw.get('bear_sweep'):
            short_score += 5
            _sweep_note = "發現流動性掃除(做空強化)"

        _v4t = r.get('v4_trend')
        if _v4t == '空頭':
            short_score += 8
        elif _v4t == '多頭':
            short_score -= 8
        short_score += -z_vote[i] * 3 - z_vote4[i] * 2
        short_score += -z_rs[i] * 2

        _rsi_s = r.get('rsi')
        _rsi_short_note = ""
        if _rsi_s is not None and _rsi_s > 80:
            short_score += 4
            _rsi_short_note = "RSI高位做空(+4)"
        elif _rsi_s is not None and _rsi_s > 70:
            short_score += 2
            _rsi_short_note = "RSI偏高做空(+2)"

        if struct is not None:
            short_score += (50 - struct) * 0.35
        if dirn == '空頭':
            short_score += 15
        elif dirn == '多頭':
            short_score -= 15

        if f is not None:
            if f > 0.05:
                short_score += 10
            elif 0.03 < f <= 0.05:
                short_score += 4
            elif f < -0.05:
                short_score -= 8
            elif f < 0:
                short_score -= 4
        if ls is not None and ls > 1.5:
            short_score += 10

        if _oc is not None:
            if _oc > 2 and _vr24 < 0:
                short_score += 6 * w_fund
            elif _oc < -2 and _vr24 < 0:
                short_score -= 5 * w_fund

        if vr < -1:
            short_score += min(12, -vr * 0.5)
        if r.get('hard_excl'):
            score -= 25
            short_score -= 25
        score = max(0, min(100, score))
        short_score = max(0, min(100, short_score))

        struct_block_long = (struct is not None and struct < 30)
        if struct_block_long:
            score = 0.0

        struct_block_short = (struct is not None and struct > 70)
        if struct_block_short:
            short_score = 0.0

        sz = r.get('short_zone')
        sz_ok = sz and sz.get('rr') is not None and sz['rr'] >= 1.5
        can_short = bearish and sz_ok and not struct_block_short and (_sig.SHORT_GATE is True)
        _gate_blocked = (_sig.SHORT_GATE is not True)
        if _gate_blocked:
            short_score = 0.0

        zone_invalid = False
        zone_narrow = False
        _price = r['price']
        _atr_pct = r.get('atr_pct')

        def _zone_w(z3):
            if not z3:
                return None
            el = z3.get('entry_low')
            eh = z3.get('entry_high')
            if el is None or eh is None or eh <= el:
                return 0.0
            _px = _price or 0
            if _px <= 0:
                return None
            return (eh - el) / _px * 100

        w_sz = _zone_w(sz)
        w_z = _zone_w(r.get('zone4') or r.get('zone'))

        for w, z3 in ((w_sz, sz), (w_z, r.get('zone4') or r.get('zone'))):
            if w is None:
                continue
            if w <= 0.0:
                continue
            if _atr_pct:
                _zone_ok = w < 0.5 and w < 0.15 * _atr_pct
                _narrow_ok = (w < 1.0) and w < 0.3 * _atr_pct
            else:
                _zone_ok = w < 0.5
                _narrow_ok = w < 1.0
            if _zone_ok:
                zone_invalid = True
            elif _narrow_ok:
                zone_narrow = True

        if sz and sz.get('entry_high') and (can_short or bearish):
            _emid = (sz.get('entry_low', 0) + sz.get('entry_high', 0)) / 2 if (sz.get('entry_high') or 0) > (sz.get('entry_low') or 0) else sz.get('entry_low', 0)
            _net, _c = net_rr(_emid, sz.get('stop'), sz.get('target1'), 'short', f,
                              hold_days=2.5 if regime == '盤整' else 1.)
            if _net is None:
                zone_invalid = True
                zone_narrow = False
        zz = r.get('zone4') or r.get('zone')
        if zz and zz.get('entry_high') and not struct_block_long:
            _emid2 = (zz.get('entry_low', 0) + zz.get('entry_high', 0)) / 2 if (zz.get('entry_high') or 0) > (zz.get('entry_low') or 0) else zz.get('entry_low', 0)
            _net, _c = net_rr(_emid2, zz.get('stop'), zz.get('target1'), 'long', f,
                              hold_days=2.5 if regime == '盤整' else 1.)
            if _net is None:
                zone_invalid = True
                zone_narrow = False

        if not can_short:
            short_score = 0.0

        d = short_score - score
        if can_short and d >= 5:
            main_dir = "做空"
        elif (not struct_block_long) and score - short_score >= 5 and score > 0:
            main_dir = "做多"
        else:
            main_dir = "盤整/觀望"

        _entry_dist = 0
        if main_dir == "做多":
            _ez = r.get('zone4') or r.get('zone')
            if _ez and _ez.get('entry_high'):
                _entry_dist = (r['price'] - _ez['entry_high']) / r['price'] * 100 if r['price'] > _ez['entry_high'] else 0
        elif main_dir == "做空":
            if sz and sz.get('entry_low'):
                _entry_dist = (sz['entry_low'] - r['price']) / r['price'] * 100 if r['price'] < sz['entry_low'] else 0

        if _entry_dist > 3.0:
            if main_dir == "做多":
                score -= 20
                if _entry_dist > 5.0:
                    score = min(score, 60)
                    score -= 20
                score = max(score, 0.0)
            else:
                short_score -= 20
                if _entry_dist > 5.0:
                    short_score = min(short_score, 60)
                    short_score -= 20
                short_score = max(short_score, 0.0)

        desc = []
        dag = r.get('trend')
        if main_dir == '做多' and dag == '空頭':
            dir_tag = "逆勢做多[警示]·日空頭(短線轉強,風險高)"
        elif main_dir == '做空' and dag == '多頭':
            dir_tag = "逆勢做空[警示]·日多頭(短線轉弱,風險高)"
        elif main_dir == '做多':
            dir_tag = f"順勢做多·日{dag or '?'}"
        elif main_dir == '做空':
            dir_tag = f"順勢做空·日{dag or '?'}"
        else:
            dir_tag = f"盤整·日{dag or '?'}"
        desc.append(dir_tag)

        if struct is not None:
            _sc_conf = r.get('struct_confirm')
            _sc_rev = r.get('struct_reversal')
            _sc_parts = [f"confirm{_sc_conf:.0f}" if _sc_conf is not None else "",
                         f"reversal{_sc_rev:.0f}" if _sc_rev is not None else ""]
            _sc_parts = [x for x in _sc_parts if x]
            if _sc_parts:
                desc.append(f"結構{struct:.0f}({'/'.join(_sc_parts)})")
            else:
                desc.append(f"結構{struct:.0f}")

        if _sweep_note:
            desc.append(_sweep_note)
        if _rsi_short_note and main_dir == "做空":
            desc.append(_rsi_short_note)
        if _p0_redline:
            desc.append(_p0_redline)
        if _gate_blocked:
            desc.append(f"[防守][警告]做空鎖: 大盤結構非空頭({_sig.SHORT_GATE_REASON})")
        elif _sig.SHORT_GATE is True:
            desc.append(f"[防守][警告]做空放行: {_sig.SHORT_GATE_REASON}")

        _confirm_warn = (regime == '盤整' and r.get('struct_confirm') is not None and r.get('struct_confirm') >= 15)
        if _confirm_warn:
            desc.append(f"[WARN]結構確認過熱[警示] confirm{r.get('struct_confirm'):.0f}(追高風險,非買點)")

        if _fund_note:
            desc.append(_fund_note)
        if _fnote:
            desc.append(_fnote)
        if f is not None:
            desc.append(f"費率{f:.3f}%")
            if f > 0.10:
                desc.append("費率過熱[反阻尼]")
            elif f > 0.05:
                desc.append("費率擁擠[反阻尼]")
            elif f < -0.05:
                desc.append("費率恐慌[反阻尼]")
        if _obv_lead_note:
            desc.append(_obv_lead_note.strip())
        if ls is not None and ls > 1.7:
            desc.append("多空過熱[警示]")
            if ls > 2.5:
                score -= 5
                desc[-1] += "(極端)"
        if z and z.get('rr') is not None:
            desc.append(f"RR{z['rr']:.1f}")
        if ls is not None:
            desc.append(f"多空比{ls:.2f}")

        score = max(score, 0.0)
        short_score = max(short_score, 0.0)
        results.append({
            "symbol": r['symbol'], "price": r['price'], "score": round(score, 1),
            "short_score": round(short_score, 1),
            "main_dir": main_dir, "dir_tag": dir_tag, "struct_block_long": struct_block_long,
            "struct_block_short": struct_block_short,
            "trend": r.get('trend'), "zone": r.get('zone4') or r.get('zone'),
            "short_zone": sz, "can_short": can_short, "bearish": bearish,
            "zone_invalid": zone_invalid, "zone_narrow": zone_narrow,
            "struct": struct, "struct_desc": r.get('struct_desc'),
            "struct_confirm": r.get('struct_confirm'), "struct_reversal": r.get('struct_reversal'),
            "confirm_warn": bool(_confirm_warn),
            "funding": f, "oi": r.get('oi'), "longshort": ls,
            "h60": r.get('h60'), "l60": r.get('l60'),
            "h4_series": r.get('h4_series'), "l4_series": r.get('l4_series'),
            "liq_band": r.get('liq_band'),
            "fvg_confluence": r.get('fvg_confluence'),
            "adr": r.get('adr'),
            "sweep_info": r.get('sweep_info'),
            "bzone_long": r.get('bzone_long') if (struct is None or struct >= 30) else None,
            "bzone_short": r.get('bzone_short') if not struct_block_short else None,
            "broke_short": r.get('broke_short') if not struct_block_short else None,
            "trail_long": r.get('trail_long'), "trail_short": r.get('trail_short'),
            "liq_long": r.get('liq_long'), "liq_short": r.get('liq_short'),
            "vol24h": r.get('vol24h'), "desc": " | ".join(desc),
            "hard_excl": r.get('hard_excl'), "hard_excl_reason": r.get('hard_excl_reason')
        })

    results.sort(key=lambda x: -(0 if x['hard_excl'] else x['score']))
    return results
