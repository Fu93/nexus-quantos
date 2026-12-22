#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / crypto_futures.py
「加密合約自動流」— 借鑒研究(Ship, Binance 免費) + 遷移股票版成熟度

量化規範(15:50)：補齊到與股票同級。多因子評分/多層結構/信號驗證/自動化。

六階段(仿股票五階段成熟度):
  [1] Top40 幣池(universe)
  [2] 大盤市況(BTC/ETH 多時間週期 risk-on/off, 借鑒 Ship btc_dominance)
  [3] Scanner 快篩(技術+硬排除 插針爆量長黑)
  [4] 方向共振(4h/1h/15m 多週期, 用 multiframe)
  [5] 資金面深度(費率/OI/多空比)+ Z標準化多因子評分
  [6] 全局BTC風控 + 信號記錄 + 報告

資金面(免費 Binance, 純 urllib): 資金費率/OI/多空比/爆倉價
評分: 衍生自股票 score_model, 固定加減分累加 + 市場狀態動態倍率(非權重佔比)
        技術因子: trend/RS/RS_vs_BTC/RSI/vote三維投票/ADX/vol_ratio/4h共振

用法:
  python3 crypto_futures.py            # Top40 完整六階段
  python3 crypto_futures.py --top 5    # 前5名
  python3 crypto_futures.py --deep     # 含爆倉價+完整
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, json, time, math, sqlite3, threading, urllib.request, urllib.parse, subprocess, statistics

# ── P0 風控: 帳戶級硬斷路器 ──
try:
    from core.circuit_breaker import CircuitBreaker
    _CIRCUIT_BREAKER = CircuitBreaker()
except ImportError:
    _CIRCUIT_BREAKER = None
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
from datetime import datetime, timedelta
from core.db_helper import get_db_connection
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# ── 2026-09-28 時區釘住: 訊號ts寫入統一 London 語義(與歷史資料一致, 免疫 DST/機器遷移) ──
try:
    import core.market_time as _mt
except ImportError:
    _mt = None

def _sig_now_str(fmt="%Y-%m-%d %H:%M"):
    """訊號時間戳生成(釘住時區); market_time 不可用時退回原行為"""
    return _mt.now_str(fmt) if _mt else time.strftime(fmt)


import tw_technical as ta
import structure_filter as sf
import entryzone_v4 as ez
from research.validations import validate_signal_edge as vse  # 進場前驗證閘門(整合報告#03, Phase1 層2)
import harmonic

# ── 交易成本與全域常數 (自 core.crypto.constants 引入) ──
from core.crypto.constants import (
    COST_TAKER,
    COST_MAKER,
    COST_SLIP,
    COST_HOLD_DAYS,
    FUNDING_PER_8H,
    CURRENT_REGIME,
    _TRIG_PROB_EMPIRICAL,
    _RISK_PCT,
    _TIME_STOP_BARS,
    SYM2CODE,
)

# ── 信號、做空閘門與板塊聚類 (自 core.crypto.signals 引入) ──
from core.crypto.signals import (
    _ensure_ds_libs, remove_beta, cluster_and_filter_assets,
    SHORT_GATE, SHORT_GATE_REASON, set_short_gate, compute_short_gate
)



# ── 波動率、淨RR、清算引力與三階止盈 (自 core.crypto.smc_structure 引入) ──
from core.crypto.smc_structure import (
    _empirical_trig_rate, trig_prob, liq_band_target,
    calculate_liquidation_clusters, tiered_targets, tri_state, trigger_info, net_rr
)

# ── 行情抓取、雙通道備援與可觀測性降級 (自 core.crypto.fetcher 引入) ──
from core.crypto.fetcher import (
    UA, _get, yahoo_ohlcv, get_kline_binance, _code2sym, get_ohlcv, get_candles,
    src_summary, note_degradation, degraded_factors_for, flush_degradations,
    _SRC_COUNT, _DEGRADATIONS, _DEGRADED_SYMBOLS, _DEGRADED_BY_SYMBOL,
    _OHLCV_CACHE, _OHLCV_CACHE_LOCK, _OHLCV_TTL_SEC, _OHLCV_CACHE_MAX,
    _log_warn, _log_err
)


## ── LINE 通知與破位事件追蹤 (自 core.crypto.notifier 引入) ──
from core.crypto.notifier import (
    notify_line, push_summary, log_break_event, flush_break_events, BREAK_EVENTS
)
pwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB=os.path.join(pwd,"data","crypto_signals.db")

# ── Binance 衍生品資料與大盤 Universe (自 core.crypto.fetcher 引入) ──
from core.crypto.fetcher import (
    get_funding, _load_spot_snapshot, _load_funding_snapshot,
    get_funding_term_structure, get_oi, get_oi_chg, get_longshort, top20_universe,
    _SPOT_SNAP, _FUNDING_SNAP, _SPOT_FAIL_LOGGED, _SNAP_TTL,
    _SPOT_SNAP_LOCK, _FUNDING_SNAP_LOCK
)

# ── 大盤市況、方向共振、硬排除與 OBV/TD9 偵測 (自 core.crypto.signals 引入) ──
from core.crypto.signals import (
    market_regime_crypto, mtf_direction, hard_exclude_crypto, detect_obv_lead_td9
)

# ── SMC 結構學、進場區與假突破/反轉模式 (自 core.crypto.smc_structure 引入) ──
from core.crypto.smc_structure import (
    _atr, structure_crypto, structure_crypto_split, _rnd_price, entry_zone_short,
    adx_breakauth_ok, magnet_proof_stop, bentry_zone, _struct_tp, _trail_after_tp,
    broke_reversal, sweep_rebound_long
)


# ── 多源多維因子採集 (自 core.crypto.collector 引入) ──
# Closed bars invariant guard: r['rsi']=ta.rsi(cc)[-1]; ta.sma(cc,20)[-1]
from core.crypto.collector import collect_factors


# ── 多因子橫斷面 Z-Score 與動態體制評分 (自 core.crypto.scoring 引入) ──
from core.crypto.scoring import zscore, compute_scores


# ── ETH/BTC 比率反轉觀察信號 (自 core.crypto.signals 引入) ──
from core.crypto.signals import (
    ETH_BTC_RATIO_THRESHOLD, eth_btc_ratio_signal, record_ethbtc_ratio
)


# ── 信號記錄 + 驗證 (自 core.crypto.recorder 引入) ──
from core.crypto.recorder import record_signals, ENABLE_SHORT_ALPHA, MAX_SL_DIST_PCT

# ── 訊號呈現與連續波動縮放 (自 core.crypto.signals 引入) ──
from core.crypto.signals import (
    _light, _ls_interpret, _funding_interpret, _VOL_SCALE_SMOOTH,
    _vol_scale_continuous, global_vol_risk
)


def _p(x):
    """自適應精度"""
    x=float(x)
    if abs(x)>=1000: return round(x,0)
    if abs(x)>=100: return round(x,1)
    if abs(x)>=10: return round(x,2)
    return round(x,4)

## ── 風控與以損定倉引擎 (自 core.crypto.risk_sizer 引入) ──
from core.crypto.risk_sizer import (
    _ACCOUNT_EQUITY, DIST_MAIN_THRESHOLD, MIN_MAIN_CONF, _MAX_DRAWDOWN,
    _KELLY_RISK_MIN, _KELLY_RISK_MAX, _KELLY_CONF_UP, _KELLY_CONF_DOWN,
    _BREAKER_BLOCK_REASON, _STREAK_STATE_PATH,
    _env_eq, _env_risk, _env_float, _env_flag, _env_sizing_mode,
    get_streak_state, kelly_risk_mult, _breaker_label, drawdown_de_risk, fixed_risk_size
)


def _print_coin_card(r, kind, lev):
    """單幣決策卡片(設計C): 主方向強調 + 進場距離/概率 + 淨RR + TP/SL + 理由 + 強平"""
    sym=r['symbol']; price=r['price']; lev=r.get('lev') or lev
    funding=r.get('funding')
    h60=r.get('h60'); l60=r.get('l60')
    # 質疑2: 多空比過熱→單幣有效槓桿懲罰(順/逆勢同軌道規則)
    ls=r.get('longshort')
    # 第1點(量化規範22:30): 盤整市名目槓桿先降檔(10x→4x), 對齊「盤整輕倉」風控, 再套多空比/逆勢懲罰
    if CURRENT_REGIME=='盤整':
        eff=min(lev, lev*0.4)   # 盤整市基準槓桿砍到4成(10x→4x)
    else:
        eff=lev
    if kind=='long' and ls is not None:
        if ls>2.0: eff=min(eff, lev*0.4)      # 極端過熱→砍到4成
        elif ls>1.7: eff=min(eff, lev*0.6)    # 過熱→砍到6成
        elif ls>1.5: eff=min(eff, lev*0.8)    # 略熱→砍到8成
    elif kind=='short' and ls is not None:
        if ls<0.55: eff=min(eff, lev*0.4)     # 極端反向擁擠(散戶倒一片)→做空降槓
        elif ls<0.67: eff=min(eff, lev*0.6)
    r['eff_lev']=eff
    # 質疑3: 逆勢單獨立風控軌道 — 逆勢槓桿上限砍半, 高風險
    is_contrarian = r.get('dir_tag','').startswith('逆勢')
    if is_contrarian:
        eff=min(eff, lev*0.5)   # 逆勢強制砍半(10x→5x)
        r['eff_lev']=eff
        r['contrarian']=True
    else:
        r['contrarian']=False
    def reach(dist_dir):
        """依近60根4h高低, 給'進場區已達/可能達'判斷。dist_dir: up=等反彈, down=等回檔"""
        if h60 is None or l60 is None: return ""
        if dist_dir=='up':
            return f"近60根曾觸{_p(h60)} (若現價已在此阻力附近, 命中率高)"
        else:
            return f"近60根曾探{_p(l60)}"
    if kind=='short':
        sz=r.get('short_zone') or {}
        el,eh=sz.get('entry_low'),sz.get('entry_high')
        # 2026-10-09 修復(deep-audit C3): 毛利 RR 以區間中點 _entry_mid 計算(entry_zone_short:1330),
        #   舊碼此處用 entry_high(eh) 讓「淨 RR>毛利 RR」(不可能)。改用同一中點口徑。
        _mid=(el+eh)/2.0 if (el and eh and eh>el) else eh
        net,cost=net_rr(_mid, sz.get('stop'), sz.get('target1'), 'short', funding)  # 進場用區間中點(與毛利RR一致)
        # 距離 (防 None: el/eh 可能缺失)
        if el is None or eh is None:
            reach_info="進場區資料不完整"
        elif price<el:
            dist=(el-price)/price*100; reach_info=f"距現價 {dist:.1f}% (需反彈) {reach('up')}"
        elif price>eh:
            dist=(price-eh)/price*100; reach_info=f"已過進場區 {dist:.1f}% (追空風險)"
        else:
            reach_info="已在進場區"
        _tp,_tn=trig_prob(price, el, eh, h60, l60)
        if _tp is not None:
            # v2實證版: 直接用 note(含距離+24h觸及率), 不再附舊「觸發概率~N%」
            reach_info+=f" | 24h觸及率約{_tp}%"
            if (el and price<el and _tp<30) or (eh and price>eh and _tp<30):
                reach_info+=" [WARN]低觸及(等得到-低)"
        bkz=r.get('broke_short'); bz=r.get('bzone_short')
        print(f"\n{'═'*62}")
        print(f"  [空] {sym} 做空機會 (破位回踩/破位追, 逆勢A位已移除)")
        print(f"{'═'*62}")
        print(f"  方向: {r.get('dir_tag','')}" + (" | 逆勢單→槓桿砍半" if r.get('contrarian') else ''))
        print(f"  做空信心 {r.get('short_score',0):.0f}/100")
        # ── TV框架5: 流動性帶 TP(做空找下方流動性池) ──
        _lbs = (r.get('liq_band') or {}).get('short')
        if _lbs and isinstance(_lbs, dict) and _lbs.get('note'):
            print(f"   {_lbs['note']}")
        # ── TV台灣版研究#5: 三階止盈(做空側) ──
        try:
            _szt = (bz or bkz or {})
            _st1 = _szt.get('target1')
            if _st1:
                _tt1, _tt2, _tt3, _ttnote = tiered_targets(price, 'short', _st1, r.get('h4_series') or h60, r.get('l4_series') or l60, (r.get('liq_band') or {}).get('short'))
                if _ttnote and ('TP2' in _ttnote or 'TP3' in _ttnote):
                    print(f"  [目標] {_ttnote}")
        except Exception:
            pass
        # ── 研究修正(2026-08-17): 做空固定R倉位(以損定倉) — 2026-09-27 通電: 斷路器/凱利sizing/單幣曝險上限 ──
        _sz1=bkz or bz
        if _sz1:
            _fsz=fixed_risk_size(_sz1.get('entry'), _sz1.get('stop'), 'short',
                                 conf=r.get('short_score'), rr=_sz1.get('rr'), regime=CURRENT_REGIME)
            if _fsz:
                print(f"   低槓桿倉位({_fsz['sizing_mode']} {_fsz['risk_pct']:.2f}%R, jesse以損定倉): 名義{_fsz['pos_value']:.0f} USDT | "
                      f"{_fsz['qty']:.6g} 幣 | SL距離{_fsz['pct_sl']:.2f}% | 風險{_fsz['risk_usdt']:.0f} USDT(帳戶{_fsz['equity']:.0f}, 現貨/低槓桿)")
                if _fsz.get('sizing_note'): print(f"     [Sizing] {_fsz['sizing_note']}")   # sizing 分解(base×kappa×psi×conf=eff)
                if _fsz.get('exposure_note'): print(f"     [曝險] {_fsz['exposure_note']}")  # 單幣曝險上限縮倉
            else:
                _bl=_breaker_label(_BREAKER_BLOCK_REASON)
                if _bl: print(f"   \033[91m[熔斷警告] [斷路器] {_bl}\033[0m")   # 決策卡明確顯示熔斷(如 L2日損熔斷：暫停新倉)
        if bkz:
            print(f"   A位(破位回踩): {bkz.get('trigger','')}")
            # ── 量化規範13:36: 高費率→SL避開磁吸區(清算熱力圖機制, 防磁吸掃損) ──
            _new_sl,_magnet_note=magnet_proof_stop(h60, bkz.get('stop'), bkz.get('atr') or (bkz.get('stop',price)*0.012 if bkz.get('stop') else price*0.012), funding, 'A位')
            print(f"      進場 {_p(bkz.get('entry'))} | SL {_p(_new_sl)} | TP {_p(bkz.get('target1'))} | RR {bkz.get('rr')} (收盤破位+受阻確認, 順勢)")
            if _magnet_note: print(f"       {_magnet_note}")
        if bz:
            _bd=(bz.get('entry')-price)/price*100 if bz.get('entry') else None
            _bdist=f"距現價 {_bd:+.1f}%" if _bd is not None else ""
            _bwarn=" [WARN]大概率不成交(破位已跑遠, 追不上)" if (_bd is not None and abs(_bd)>1.5) else ""
            _new_slb,_magnet_noteb=magnet_proof_stop(h60, bz.get('stop'), bz.get('atr') or (bz.get('stop',price)*0.012 if bz.get('stop') else price*0.012), funding, 'B位')
            print(f"  [瞬態] B位(破位追): {bz.get('trigger','')}→進場{_p(bz.get('entry'))} | SL {_p(_new_slb)} | TP {_p(bz.get('target1'))} | RR {bz.get('rr')} {_bdist}{_bwarn}")
            if _magnet_noteb: print(f"       {_magnet_noteb}")
        if not bkz and not bz:
            print(f"   (無合規做空位)")
        print(f"  [WARN] 逆勢A位(等反彈)278樣本負期望已移除; 新A位為破位回踩(Osler學術依據)")
        print(f"  [時間] 時間止損(風控V1.0): {_TIME_STOP_BARS}根4h(≈{_TIME_STOP_BARS*4}h)未達標強制平倉 | 單筆風險{_RISK_PCT*100:.2f}%(帳戶)")
        print(f"  理由: {r.get('struct_desc','')} | {r.get('desc','')}")
        # 綜合研判摘要(描述層, 非方向訊號 — 回測顯示無短期alpha, 僅作結構化參考)
        _syn=r.get('synth')
        if _syn and _syn.get('score') is not None:
            _ovr=' [WARN]逆勢' if '逆勢' in (_syn.get('verdict') or '') else ''
            print(f"   綜合研判 {_syn.get('score')}/100{_ovr}: {_syn.get('verdict')}")
        print(f"  對立面提醒: 做多因結構{r.get('struct',0):.0f}分{'被否決' if r.get('struct_block_long') else '弱'}, 不碰")
        if r.get('liq_short'): print(f"  [WARN] {lev:.0f}x(名目)→有效{eff:.0f}x 做空強平≈{_p(price*(1+1/eff))}" + (" (盤整基準降槓)" if CURRENT_REGIME=='盤整' else ""))
        print(f"  資金面: 費率{r.get('funding')}% | 多空比{r.get('longshort')}")
        # 量化規範02:05: 做空鎖利後 Chandelier 追蹤保護
        _tl=r.get('trail_short')
        if _tl and _tl.get('trail'):
            print(f"  [鎖定] 鎖利後追蹤: 到位後收盤站上 {_p(_tl['trail'])} (Chandelier×{_tl.get('mult')}) 出場, 讓利潤奔跑")
    else:
        z=r.get('zone') or {}
        el,eh=z.get('entry_low'),z.get('entry_high')
        # 2026-10-09 修復(deep-audit C3): 毛利 RR 以區間中點 _entry_mid 計算(entryzone_v4:268),
        #   舊碼此處用 entry_high(eh) → 淨 RR 與毛利不同口徑。改用同一中點口徑。
        _mid=(el+eh)/2.0 if (el and eh and eh>el) else eh
        net,cost=net_rr(_mid, z.get('stop'), z.get('target1'), 'long', funding)  # 進場用區間中點(與毛利RR一致)
        if el is None or eh is None:
            reach_info="進場區資料不完整"
        elif price>eh:
            dist=(price-eh)/price*100; reach_info=f"距現價 {dist:.1f}% (需回檔) {reach('down')}"
        elif price<el:
            dist=(el-price)/price*100; reach_info=f"已跌破進場區 {dist:.1f}% (抄底危險)"
        else:
            reach_info="已在進場區"
        _tp,_tn=trig_prob(price, el, eh, h60, l60)
        if _tp is not None:
            reach_info+=f" | 24h觸及率約{_tp}%"
            if (eh and price>eh and _tp<30) or (el and price<el and _tp<30):
                reach_info+=" [WARN]低觸及(等得到-低)"
        print(f"\n{'═'*62}")
        print(f"  [多] {sym} 做多機會 ")
        print(f"{'═'*62}")
        print(f"  方向: {r.get('dir_tag','')}" + (" | 逆勢單→槓桿砍半" if r.get('contrarian') else ''))
        print(f"  做多信心 {r.get('score',0):.0f}/100 | 進場 {_p(el)}~{_p(eh)}")
        if r.get('fvg_confluence'):
            print(f"   FVG交疊: {r['fvg_confluence']} (失衡缺口強化)")
        width_pct=(eh-el)/price*100 if eh>el else 0
        if r.get('zone_narrow'):
            print(f"  [WARN] 進場區偏窄({width_pct:.1f}%), 注意滑點")
        print(f"  止損 {_p(z.get('stop'))} | 目標 {_p(z.get('target1'))} | 毛利RR {z.get('rr')}")
        print(f"  [時間] 時間止損(風控V1.0): {_TIME_STOP_BARS}根4h(≈{_TIME_STOP_BARS*4}h)未達標強制平倉 | 單筆風險{_RISK_PCT*100:.2f}%(帳戶)")
        # ── TV台灣版研究#5: 三階止盈(TP1結構→TP2延伸→TP3流動性帶/費波位) ──
        try:
            _tt1, _tt2, _tt3, _ttnote = tiered_targets(price, 'long', z.get('target1'), r.get('h4_series') or h60, r.get('l4_series') or l60, (r.get('liq_band') or {}).get('long'))
            # 2026-09-29 修復(debug-deep9): 補括號 — and 先綁使 'TP3' in _ttnote 可獨立
            #   觸發分支(目前僥倖無害, 但屬邏輯錯誤)。
            if _ttnote and ('TP2' in _ttnote or 'TP3' in _ttnote):
                print(f"  [目標] {_ttnote}")
        except Exception:
            pass
        # ── ADR波動帶(2026-08-18, TV腳本庫P1): 近14根4h振幅, 當日合理波動參考 ──
        _adr = r.get('adr')
        if _adr and _adr.get('adr_pct') is not None:
            print(f"   波動帶: 近14根4h振幅 {_adr['adr_pct']:.1f}%± (目標參考, 錯過不再追)")
        # ── TV框架5: 流動性帶 TP(實盤校準 2026-08-18, 主流程已算 liq_band.long, 做多找上方池) ──
        _lb = (r.get('liq_band') or {}).get('long')
        if _lb and isinstance(_lb, dict) and _lb.get('note'):
            print(f"   {_lb['note']}")
        # ── 研究修正(2026-08-17): 固定R倉位(以損定倉, jesse risk_to_size) ──
        # 從「單筆願虧帳戶%」反推倉位, 而非照訊號大小下單
        # 2026-09-27 通電: 斷路器閘門/SIZING_MODE(kelly需顯式開)/單幣曝險上限, 全部預設保守
        _fsz=fixed_risk_size(eh, z.get('stop'), 'long',
                             conf=r.get('score'), rr=z.get('rr'), regime=CURRENT_REGIME)
        if _fsz:
            print(f"   低槓桿倉位({_fsz['sizing_mode']} {_fsz['risk_pct']:.2f}%R, jesse以損定倉): 名義{_fsz['pos_value']:.0f} USDT | "
                      f"{_fsz['qty']:.6g} 幣 | SL距離{_fsz['pct_sl']:.2f}% | 風險{_fsz['risk_usdt']:.0f} USDT(帳戶{_fsz['equity']:.0f}, 現貨/低槓桿)")
            if _fsz.get('sizing_note'): print(f"     [Sizing] {_fsz['sizing_note']}")   # sizing 分解(base×kappa×psi×conf=eff)
            if _fsz.get('exposure_note'): print(f"     [曝險] {_fsz['exposure_note']}")  # 單幣曝險上限縮倉
        else:
            _bl=_breaker_label(_BREAKER_BLOCK_REASON)
            if _bl: print(f"   \033[91m[熔斷警告] [斷路器] {_bl}\033[0m")   # 決策卡明確顯示熔斷(如 L2日損熔斷：暫停新倉)
        # 量化規範02:05: 做多鎖利後 Chandelier 追蹤保護(子代理研究+回測: 先鎖利+讓餘倉奔跑最佳)
        _tl=r.get('trail_long')
        if _tl and _tl.get('trail'):
            print(f"  [鎖定] 鎖利後追蹤: 到位後收盤跌破 {_p(_tl['trail'])} (Chandelier×{_tl.get('mult')}) 出場, 讓利潤奔跑")
        net_s=f"{net:.1f}" if net is not None else "--"
        cost_s=f"{cost:.2f}%" if cost is not None else "--"
        hd=f"{2.5:.1f}天" if CURRENT_REGIME=='盤整' else f"{1.0:.1f}天"
        print(f"  淨RR {net_s} (成本~{cost_s}, 預期持倉{hd}) | {reach_info}")
        print(f"  觸發: 回調至進場區低接 | 突破 {_p(price*1.02)} 追多")
        bz=r.get('bzone_long')
        if bz:
            # 量化規範22:18: B位加「距現價%」警示(破位後追遠大概率不成交)
            _bd=(bz.get('entry')-price)/price*100 if bz.get('entry') else None
            _bdist=f"距現價 {_bd:+.1f}%" if _bd is not None else ""
            _bwarn=" [WARN]大概率不成交(破位已跑遠, 追不上)" if (_bd is not None and abs(_bd)>1.5) else ""
            print(f"   B位(突破追): {bz.get('trigger','')}→進場{_p(bz.get('entry'))} | SL {_p(bz.get('stop'))} | TP {_p(bz.get('target1'))} | RR {bz.get('rr')} {_bdist}{_bwarn}")
            print(f"  [WARN] A位/B位二選一, 切勿同時掛單(避免同一方向雙倍曝險)")
        elif r.get('bzone_long_disabled'):
            print(f"   B位(突破追): {r['bzone_long_disabled']} (僅於趨勢市提供, 盤整市資金保留)")
        else:
            print(f"   B位: 結構不支持追多(僅A位)")
        print(f"  理由: {r.get('struct_desc','')} | {r.get('desc','')}")
        # 綜合研判摘要(描述層, 非方向訊號)
        _syn=r.get('synth')
        if _syn and _syn.get('score') is not None:
            _ovr=' [WARN]逆勢' if '逆勢' in (_syn.get('verdict') or '') else ''
            print(f"   綜合研判 {_syn.get('score')}/100{_ovr}: {_syn.get('verdict')}")
        print(f"  對立面提醒: 做空信心 {r.get('short_score',0):.0f} {('(結構'+str(r.get('struct',0))+'強多頭,做空被否決)' if r.get('struct_block_short') else '(與主多矛盾,忽略)')}")
        if r.get('liq_long'): print(f"  [WARN] {lev:.0f}x(名目)→有效{eff:.0f}x 做多強平≈{_p(price*(1-1/eff))}" + (" (盤整基準降槓)" if CURRENT_REGIME=='盤整' else ""))
        print(f"  資金面: 費率{r.get('funding')}% | 多空比{r.get('longshort')}")
        if net is not None and net<1.5:
            print(f"  [WARN] 淨RR<1.5, 扣成本後不划算")

def get_latest_prices(symbols):
    """批量獲取最新實時價格 (Binance fapi 權重1), 確保分析基準毫秒級同步。
    symbols: list of Binance symbols like ['BTCUSDT', 'ETHUSDT']"""
    try:
        formatted = json.dumps(symbols)
        url = f"https://fapi.binance.com/fapi/v1/ticker/price?symbols={urllib.parse.quote(formatted)}"
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.load(r)
            return {item['symbol']: float(item['price']) for item in data}, datetime.now().strftime('%H:%M:%S')
    except Exception as e:
        print(f"  [WARN] 實時價格同步失敗: {e}")
        return {}, None

def main():
    args=sys.argv[1:]
    top=10
    if '--top' in args: top=int(args[args.index('--top')+1])
    deep='--deep' in args
    lev=10.0
    if '--lev' in args:
        lev=float(args[args.index('--lev')+1])
        lev=max(5.0,min(20.0,lev))  # 槓桿限制 5x-20x
    push='--push' in args
    t0=time.time()
    
    # [0] 實時價格同步 (量化規範 2026-08-20 改進指令: 確保全市場毫秒同步)
    print(f"  [0]  同步全市場實時價格快照...")
    all_syms = list(SYM2CODE.keys())
    live_prices, snap_time = get_latest_prices(all_syms)
    if not live_prices:
        # 2026-09-29 修復(debug-deep9): 舊碼靜默 return → exit 0, heartbeat 記成功、LINE
        #   沉默 — fapi 被限流時每輪掃描靜默停擺無人知(08-25 週報靜默停更同型盲點)。
        #   改: 推 LINE 告警 + exit 1, 讓心跳/doctor 可見。
        print("  [FAIL] 無法獲取實時價格，請檢查網路或 API 狀態。")
        try:
            notify_line("[crypto] 掃描中止: 全部即時價格快照取得失敗(fapi 限流/斷網?) — 本輪無訊號產出")
        except Exception:
            pass
        sys.exit(1)
    print(f"      快照時間: {snap_time} | 已同步 {len(live_prices)} 幣種")

    # [2] 大盤市況 — 先算 BTC 4h ADX 供盤整濾鏡(研究修正 2026-08-17)
    btc_c_series = None
    try:
        import tw_technical as _ta2
        _o4,_h4,_l4,_c4,_v4=get_ohlcv('BTC-USD','4h','3mo',prefer_binance=True)
        if _c4 and len(_c4)>30:
            btc_c_series = _c4
            _adx_out,_pdi,_ndi=_ta2.adx(_h4[-40:],_l4[-40:],_c4[-40:])
            _adx_now=_adx_out[-1]
            if _adx_now is not None: market_regime_crypto.adx=float(_adx_now)  # 設全域供判定
    except Exception:
        pass
    rg=market_regime_crypto()
    global CURRENT_REGIME
    CURRENT_REGIME=rg.get('regime','趨勢')  # 質疑1: TP/SL依市場狀態
    compute_short_gate()  # 2026-08-24 做空結構閘門(防災): 大盤結構非空頭→鎖做空
    print("═"*62)
    print(f"  [強勢] 加密合約自動流 | 大盤: {rg.get('regime')} | {rg.get('note','')} | 槓桿{lev:.0f}x")
    print("═"*62)
    # [1] 幣池
    uni=[u for u in top20_universe() if 'error' not in u and u['vol24h']>=10]
    excl={'USDCUSDT','DAIUSDT','TUSDUSDT','FDUSDUSDT','USDTUSDT'}
    uni=[u for u in uni if u['symbol'] not in excl]
    print(f"  [1] [存檔] Top{len(uni)} 加密幣池\n")
    # [3][4] 掃描+多層
    print(f"  [3-5] 掃描+資金面+評分中...")
    rows=collect_factors(uni, lev=lev)
    results=compute_scores(rows, regime=rg.get('regime','盤整'))

    # ── 量化規範 08-20 研究: 殘差相關性同板塊過濾 (Alpha 決選) ──
    filtered_reasons = {}
    if btc_c_series is not None:
        pre_filter_len = len(results)
        results, filtered_reasons = cluster_and_filter_assets(results, btc_c_series)
        if filtered_reasons:
            print(f"   Alpha 板塊過濾: 剔除 {len(filtered_reasons)} 檔高度連動(無獨立Alpha)標的")
            for sym, reason in list(filtered_reasons.items())[:5]:
                print(f"     - {sym}: {reason}")
            if len(filtered_reasons)>5: print("     ...")
    # ── 層2 進場前驗證閘門(整合報告#03 Phase1): 每個候選過防偽紅旗+確認閘門 ──
    try:
        for _r in results:
            if not _r.get('hard_excl'):
                _r['edge_gate'] = vse.validate_signal_edge(
                    _r, stage='signal', market='crypto',
                    h60=_r.get('h60'), l60=_r.get('l60'))
        _n_block = sum(1 for r in results if r.get('edge_gate', {}).get('level')=='red' and not r.get('hard_excl'))
        if _n_block:
            print(f"   進場前閘門攔截 {_n_block} 檔(過窄/假成交/RR不足), 不列主卡片")
    except Exception as _ge:
        print(f"  (閘門跳過: {_ge})")
    # 全局BTC風控
    vol_lvl,vol_desc=global_vol_risk()
    print(f"   全局風控 [波動率{vol_lvl}]: {vol_desc}")
    if rg.get('regime')=='空頭':
        print("  [禁止] 全局風控: BTC走弱(risk-off), 建議空倉或只做逆勢極強")
    if rg.get('crowded'):
        print("  [WARN] 全局風控: BTC費率過高(多頭擁擠), 留意回檔風險")
    if vol_lvl=='高':
        print("  [警報] 全局風控: 高波動警報→所有建議倉位減半(或空倉)")
    # 每檔決策摘要 + 詳情
    if not results:
        # 2026-09-29 修復(debug-deep9): 靜默 return → exit 0 假成功; 改告警+exit 1。
        print("\n  (無分析結果)")
        try:
            notify_line("[crypto] 掃描完成但 0 分析結果(幣池抓取全敗或全被過濾) — 請檢查資料源")
        except Exception:
            pass
        sys.exit(1)
    # 顯示被剔除(爆量長黑, 多空都不做)
    excluded=[r for r in results if r.get('hard_excl')]
    if excluded:
        print(f"\n  [禁止] 剔除 {len(excluded)} 檔(爆量長黑, 多空皆不做):")
        for r in excluded[:15]:
            print(f"     {r['symbol']}: {r.get('hard_excl_reason') or r.get('hard_excl')}")
    # 分類: 主空/主多/盤整
    # 量化規範23:10+23:35保守版整合: 做空以「新A位破位回踩(broke_short)」或「B位破位追(bzone_short)」輸出
    # (不再輸出逆勢A位等反彈 — 278樣本負期望+Osler學術依據)
    # ── 量化規範22:54: 距現價門檻 — 過遠訊號(等不到/追不上) 不推主卡, 標入觀察區 ──
    def _entry_dist(r):
        """回傳該訊號的『進場點距現價%』(0=已在進場區/可立即成交)。
        做多: 用 zone.entry_high(實單填充位); 做空: 取 broke_short/bzone_short 最靠近的 entry。"""
        p = r.get('price')
        if not p: return True, 0.0
        if r.get('main_dir')=='做多':
            z = r.get('zone') or {}
            eh = z.get('entry_high')
            d = (p - eh)/p*100 if (eh and p > eh) else 0.0
            return True, d
        # 做空: A位(broke_short)/B位(bzone_short) 取最靠近的進場點
        cands=[]
        for k in ('broke_short','bzone_short'):
            e=(r.get(k) or {}).get('entry')
            if e: cands.append(e)
        if cands:
            d = min((e-p)/p*100 for e in cands)
            return True, max(d, 0.0)
        return False, 0.0
    def _dist_ok(r, max_pct=DIST_MAIN_THRESHOLD):
        else_ok, d = _entry_dist(r)
        return else_ok and d <= max_pct
    # ── 2026-08-24 量化規範: 推播主卡與落庫同口徑, 加絕對信心門檻 ──
    #   背景: 信心<50 的訊號(如買點折價打到10)仍會以主卡推播, 但落庫門檻是<50不記錄,
    #         造成「推播看的到、歷史記不到、你不知背後篩選標準」的落差。
    #   做法: 主卡只看信心>=MIN_MAIN_CONF 的訊號; 低信心者標 low_conf 移入觀察區(留底供查, 不推主卡)。
    #   口徑: 與落庫(line record) side_score<50 不記錄 完全對齊。
    short_maj=[r for r in results if r.get('main_dir')=='做空' and (r.get('short_score') or 0)>=MIN_MAIN_CONF \
               and not r.get('zone_invalid') \
               and (r.get('broke_short') or r.get('bzone_short')) \
               and r.get('edge_gate', {}).get('level')!='red' and _dist_ok(r)]
    long_maj=[r for r in results if r.get('main_dir')=='做多' and (r.get('score') or 0)>=MIN_MAIN_CONF \
               and not r.get('zone_invalid') \
               and r.get('edge_gate', {}).get('level')!='red' and _dist_ok(r)]
    # 過遠訊號 → 觀察區(不推主卡, 但標註留底以供查)
    far_short=[r for r in results if r.get('main_dir')=='做空' and not r.get('zone_invalid') \
               and (r.get('broke_short') or r.get('bzone_short')) \
               and r.get('edge_gate', {}).get('level')!='red' and not _dist_ok(r)]
    far_long=[r for r in results if r.get('main_dir')=='做多' and not r.get('zone_invalid') \
              and r.get('edge_gate', {}).get('level')!='red' and not _dist_ok(r)]
    for _r in far_short+far_long:
        _r['far_watch'] = True  # 標記: 距離過遠僅觀察
    # 低信心主卡訊號(信心>=50 但離主卡集合之外的): 標記留底
    #   (注意: 已被信心門檻與距離門檻排除者, 標 low_conf 供螢幕/除錯用, 不推 LINE)
    for _r in results:
        _sc=_r.get('score') or 0; _ss=_r.get('short_score') or 0
        _best=max(_sc,_ss)
        if _r.get('main_dir') in ('做多','做空') and _best<MIN_MAIN_CONF and not _r.get('hard_excl'):
            _r['low_conf']=True
    neutral=[r for r in results if (r.get('main_dir')=='盤整/觀望' or r.get('zone_invalid')) and not r.get('hard_excl')]
    # 問題3: 盤整市提高門檻(信心>75 + RR>2, 只留強信號)
    if rg.get('regime')=='盤整':
        # 2026-09-29 修復(debug-deep9): rr 鍵可「存在但為 None」(entryzone_v4 回 None) —
        #   舊碼 .get('rr',0) 的預設只擋「鍵不存在」, None>=2 直接 TypeError 炸掉整輪掃描
        #   (死點在 record_signals 之前 → 該輪所有訊號全部沒落庫)。
        short_maj=[r for r in short_maj if (r.get('short_score') or 0)>=75 and ((r.get('short_zone') or {}).get('rr') or 0)>=2]
        long_maj=[r for r in long_maj if (r.get('score') or 0)>=75 and ((r.get('zone') or {}).get('rr') or 0)>=2]
    short_maj.sort(key=lambda x:-(x.get('short_score') or 0))
    long_maj.sort(key=lambda x:-(x.get('score') or 0))
    # ── 決策摘要塊(問題4) ──
    print(f"\n{'═'*62}")
    print(f"   今日操作建議（{rg.get('regime')}）")
    print(f"{'═'*62}")
    print(f"  大盤: {rg.get('regime')} | {rg.get('note','')}")
    print(f"  全局波動率: {vol_lvl}")
    print(f"  資料源: {src_summary()}")
    # ── 問題5: 市場廣度統計 ──
    n_short=len([r for r in results if r.get('main_dir')=='做空'])
    n_long=len([r for r in results if r.get('main_dir')=='做多'])
    n_neut=len([r for r in results if r.get('main_dir')=='盤整/觀望' and not r.get('hard_excl')])
    n_inval=len([r for r in results if r.get('zone_invalid') and not r.get('hard_excl')])
    print(f"  市場廣度: 幣池{len(results)} | 主空{n_short} 主多{n_long} 盤整{n_neut} 過窄剔除{n_inval}")
    print(f"  槓桿: {lev:.0f}x (建議高波動≤2x)")
    if rg.get('regime')=='盤整':
        print(f"  [WARN] 盤整市場: 訊號勝率易降, 建議觀望或輕倉, 只做信心>75且RR>2")
    if short_maj and long_maj:
        print(f"  建議方向: 多空並存(主空{len(short_maj)}檔/主多{len(long_maj)}檔)")
    elif short_maj:
        print(f"  建議方向: 偏空為主(主空{len(short_maj)}檔)")
    elif long_maj:
        print(f"  建議方向: 偏多為主(主多{len(long_maj)}檔)")
    else:
        print(f"  建議方向: 觀望")
    if short_maj:
        print(f"  可關注做空: {', '.join(r['symbol'] for r in short_maj[:5])}")
    if long_maj:
        print(f"  可關注做多: {', '.join(r['symbol'] for r in long_maj[:5])}")
    # ── 量化規範22:54: 過遠訊號移入觀察區(不推主卡, 標靠「距現價%」留底) ──
    if far_long or far_short:
        _parts=[]
        for _r in (far_short+far_long):
            _ok,_d=_entry_dist(_r)
            _parts.append(f"{_r['symbol']}({_d:.0f}%)")
        print(f"   觀察區(距現價>{DIST_MAIN_THRESHOLD:.0f}%, 過遠僅觀察): {', '.join(_parts)}")
    ts=rg.get('trend_score',50)  # 質疑4: 連續趨勢強度 0~100
    # 連續倉位上限: 趨勢強度越高可放越多(20%~60%), 連續縮放(非二元硬切)
    cap_pct=20 + ts*0.4   # ts=0→20%, 100→60%
    # 2026-08-24 量化規範: 波動率降倉 離散硬壓 → 連續縮放(取代 vol_lvl=='高'的30%硬壓)
    _vscale=_vol_scale_continuous()   # ∈[0.5,1.0], EWMA平滑
    cap_pct = cap_pct * _vscale
    if rg.get('regime')=='空頭': cap_pct=min(cap_pct,30)
    cap_line=f"  總倉位: ≤{cap_pct:.0f}% (趨勢強度{ts:.0f}/連續縮放, 波動縮放{_vscale:.2f})"
    print(cap_line)
    # ── 2026-09-27 風控通電: 連敗/回撤狀態回寫 ──
    # 真實來源: 掃描 data/paper_logs 已結算交易(paper_logger.refresh_streak_state) →
    #           data/crypto_streak_state.json(跨行程可靠); 失敗安靜降級為 0(誠實標示)
    _dd_real=0.0; _dd_src_note=''
    try:
        import paper_logger as _pl
        _st=_pl.refresh_streak_state()
        _dd_streak=int(_st.get('loss_streak') or 0)
        _dd_real=float(_st.get('dd_pct') or 0.0)
        _dd_src_note=_st.get('note') or ''
        main.loss_streak=_dd_streak   # 模組屬性(相容舊讀取點)
    except Exception as _e:
        _dd_streak=0
        _dd_src_note=f"狀態回寫失敗({_e}), 以0計"
    # ── 研究修正(2026-08-17): 回撤自動縮倉(drawdown de-risking) ──
    # 2026-09-27 通電: dd 來源=權益曲線自高點回落%(樣本足夠時) 與 連敗近似, 取大者;
    # 樣本不足 → dd=0 不動作(誠實標示)。ENABLE_DD_DERISK=0 可停用。
    _dmult,_dnote=drawdown_de_risk(_dd_streak, _dd_real)
    print(f"  [防守][警告] 回撤護盾來源: {_dd_src_note}")
    if _dmult<1.0:
        print(f"  [防守][警告] 回撤縮倉: {_dnote} → 總倉位×{_dmult*100:.0f}%")
        cap_pct*= _dmult
        print(f"     調整後總倉位 ≤{cap_pct:.0f}%")
    else:
        print(f"  [防守][警告] 回撤護盾: {_dnote}")
    # ── 2026-09-27 風控通電: 斷路器狀態上卡(L1/L2/L3 的 PnL 來源=paper_logger 結算寫入) ──
    if _CIRCUIT_BREAKER:
        try:
            _bs=_CIRCUIT_BREAKER.status()
            print(f"  [斷路器] 今日P&L {_bs['daily_pnl']:+.2f} USDT(熔斷線 -{_bs['daily_limit']*100:.0f}%) | "
                  f"本週 {_bs['weekly_pnl']:+.2f} USDT(熔斷線 -{_bs['weekly_limit']*100:.0f}%) | 單筆 -{_bs['single_trade_limit']*100:.0f}%")
        except Exception:
            pass
    print(f"  [Sizing] 模式: {_env_sizing_mode()}"
          + (f" (base {_env_risk()*100:.2f}%, clamp {_KELLY_RISK_MIN*100:.2f}%~{_KELLY_RISK_MAX*100:.2f}%, 放大上限×{_KELLY_CONF_UP})"
             if _env_sizing_mode()=='kelly' else f" (固定 {_env_risk()*100:.2f}%R, 現行不變)")
          + f" | 單幣曝險上限 {_env_float('SYMBOL_MAX_EXPOSURE_PCT', 25.0):.0f}%權益")
    # 質疑2: 多空比過熱 → 單幣槓桿懲罰(不是只標籤)。有效槓桿 = 名目 × 懲罰係數
    # 做多: 多空比>1.5 打折, >2 強降; 做空: 多空比<0.67(反向擁擠) 打折
    print(f"  [下降] 單幣有效槓桿(質疑2): 多空比過熱→自動降槓, 非固定{lev:.0f}x")
    # ── 誠實儀表板(P0-2): 前向驗證品質實況, 不藏 ──
    try:
        import forward_validate as _fv
        _st=_fv.quick_stats()
        _ne=_st.get('expectancy'); _pf=_st.get('pf'); _cl=_st.get('closed')
        print(f"\n  [統計] 前向驗證儀表板(真實品質, 每掃描更新)")
        print(f"  可信信號: {_st.get('n')} 筆 | 已平倉: {_cl} 筆 (達標{_st.get('wins')}/止損{_st.get('losses')})")
        if _ne is not None and _cl>0:
            _ega='[空]負期望' if _ne<=0 else ('[OK]正期望' if _pf and _pf>1.3 else '[WARN]期望低')
            print(f"  Expectancy {_ne:+.2f}%/筆 | PF {_pf:.2f} | 勝率{_st.get('wr') or 0:.0f}% | {_ega}")
            # [瞬態]2026-08-25 落地4: 連虧/回撤/期望值分解 也上儀表板(心理成本, 每掃描可見)
            _mls=_st.get('max_losing_streak'); _mdd=_st.get('max_drawdown_pp')
            if _mls is not None:
                print(f"   心理成本: 最長連虧{_mls}筆 | 最大回撤{_mdd}pp | 期望E={_st.get('exp_decomp') or 0:+.2f}%/筆")
            if _cl<100:
                print(f"  [WARN] 樣本僅{_cl}筆(<100), 此結果『不可信』僅供追蹤, 勿當實盤依據")
            else:
                print(f"  [OK] 樣本≥100, 可開始參考")
        else:
            print(f"  (已平倉樣本=0, 無法評估真實品質; 持續累積中)")
    except Exception as _e:
        print(f"  (儀表板統計失敗: {_e})")
    # ── 主報告(設計C): 主空在前 ──
    for r in short_maj[:top]:
        _print_coin_card(r, 'short', lev)
    for r in long_maj[:top]:
        _print_coin_card(r, 'long', lev)
    # ── 無效訊號(進場區過窄)列為風險提示 ──
    invalid=[r for r in results if r.get('zone_invalid') and not r.get('hard_excl')]
    if invalid:
        print(f"\n  [中立] 過窄進場區(滑點風險, 不列榜): {', '.join(r['symbol'] for r in invalid[:6])}")
    if neutral:
        print(f"\n  [中立] 盤整/觀望 {len(neutral)} 檔: {', '.join(r['symbol'] for r in neutral[:8])}")
    # ── 附錄(設計B): 雙榜單總覽 ──
    print(f"\n{'═'*62}\n  [統計] 全市場多空機會總覽\n{'═'*62}")
    print(f"  [上升] 做多機會榜          [下降] 做空機會榜")
    for i in range(max(len(long_maj),len(short_maj))):
        L=long_maj[i] if i<len(long_maj) else None
        S=short_maj[i] if i<len(short_maj) else None
        lp=f"{L['symbol']} {L['score']:.0f}" if L else ""
        sp=f"{S['symbol']} {S['short_score']:.0f}" if S else ""
        print(f"  {lp:<20} {sp:<20}")
    # 信號記錄
    record_signals(results, rg.get('regime'), lev=lev)
    # ── 量化規範13:30「驗證後執行」: ETH/BTC<0.032 比率反轉觀察信號 ──
    _ratio=eth_btc_ratio_signal()
    if _ratio:
        _r_trig='[多]觸發(跌破0.032→做多ETH觀察)' if _ratio['trigger'] else f"[中立]未觸發(比率{_ratio['ratio']})"
        _r_rec='已記錄' if record_ethbtc_ratio(_ratio) else '4h冷卻跳過/未記錄'
        print(f"  [統計] ETH/BTC比率觀察: {_ratio['ratio']} | {_r_trig} | {_r_rec}")
        print(f"     ({_ratio['note']}) P0-A樣本外t~2.8但僅10次, 記錄供積累樣本")
    # 量化規範00:45: 破位事件統計寫入(破位→回踩出現率)
    flush_break_events()

    # ── 延續/全新標記輔助函數 (Optimization 2: 避免重複信號誤判為新機會) ──
    def _signal_continuation_label(symbol, direction):
        """查詢 crypto_sig 表，判斷同幣同向信號是否為延續舊信號。
        回傳: '[全新]' 或 '[延續 Nd]'（N = 最早同向信號距今天數）"""
        try:
            # 2026-09-29 修復(debug-deep9): crypto_sig.ts 為 Europe/London 釘住寫入(deep4),
            #   讀側邊界改用 mt.now_naive() 同源時鐘 — 舊碼本機(台北)時鐘使 7 天窗與
            #   「排除今日」邊界偏移 7-8h; 且 days<=0 分支與自身查詢條件矛盾(查詢已排除
            #   今日, earliest 最遲是昨天, days 恆 >=0 卻把昨天訊號標回 [全新])。
            con = get_db_connection(DB)
            _mt = __import__('core.market_time', fromlist=['now_naive'])
            _now = _mt.now_naive()
            today_str = _now.strftime('%Y-%m-%d')
            rows = con.execute(
                "SELECT ts FROM crypto_sig WHERE symbol=? AND direction=? AND ts<? AND ts>=? ORDER BY ts ASC",
                (symbol, direction, today_str + ' 00:00', (_now - __import__('datetime').timedelta(days=7)).strftime('%Y-%m-%d %H:%M'))
            ).fetchall()
            con.close()
            if not rows:
                return '[全新]'
            earliest_ts = rows[0][0]
            try:
                dt = __import__('datetime').datetime.strptime(earliest_ts[:16], '%Y-%m-%d %H:%M')
                days = (_now - dt).days
                return f'[延續 {max(1, days)}d]'
            except Exception:
                return '[延續]'
        except Exception as _tag_err:
            print(f"[WARN] crypto_sig 歷史標記查詢失敗 ({symbol}): {_tag_err}")
            return ''

    # ── --push: 精簡版推送到 LINE ──
    if push:
        try:
            lines=[]
            lines.append(f"加密合約自動流 {datetime.now().strftime('%m-%d %H:%M')} 槓桿{lev:.0f}x")
            # ── 誠實儀表板進 LINE (P0-2) ──
            try:
                import forward_validate as _fv2
                _st2=_fv2.quick_stats()
                if _st2.get('closed'):
                    _neu2=_st2.get('closed')
                    if _neu2 < 30:
                        # 風控審核4: 樣本<30不顯示具體E/PF, 避免數字誤導
                        lines.append(f"驗證: 前向驗證進行中(已平倉{_neu2}筆, 樣本不足暫不評估)")
                    else:
                        _ne2=_st2.get('expectancy'); _pf2=_st2.get('pf')
                        _tag2='[空]' if (_ne2 or 0)<=0 else ('[OK]' if _pf2 and _pf2>1.3 else '[WARN]')
                        _suf=f" (樣本<100不可信)" if _neu2<100 else ""
                        lines.append(f"驗證: 已平倉{_neu2}筆 E{_ne2:+.1f}% PF{_pf2:.1f} {_tag2}{_suf}")
                else:
                    lines.append(f"驗證: 已平倉0筆, 品質未知持續累積")
            except Exception:
                pass
            lines.append(f"大盤: {rg.get('regime')} | 波動率{vol_lvl} | 資料源{src_summary()}" + (" | 盤整基準降槓(10x→4x)" if rg.get('regime')=='盤整' else ""))
            lines.append("--"*20)
            # 風控審核5: 主卡無訊號時, 開頭明確「今日無合格機會」, 不讓參考榜/過窄填滿注意力
            _n_main=len(short_maj[:3])+len(long_maj[:3])
            if _n_main==0:
                lines.append(" 今日無合格訊號(信心>75且RR>2門檻未達)")
                lines.append("  → 建議觀望, 不追價; 下方僅為觀察列表非進場建議")
                lines.append("--"*20)
            # 做空卡片(主空在前, 新A位破位回踩 + B位破位追)
            for r in short_maj[:3]:
                bkz=r.get('broke_short'); bz=r.get('bzone_short')
                _cont = _signal_continuation_label(r['symbol'], 'short')
                lines.append(f"做空:{r['symbol']} {_cont}")
                lines.append(f"信心 {r.get('short_score',0):.0f} | ({'A破位回踩' if bkz else ''}{'+' if bkz and bz else ''}{'B破位追' if bz else ''})")
                if bkz:
                    _ad=(bkz.get('entry')-r['price'])/r['price']*100 if bkz.get('entry') else None
                    _d=f" 距現價{_ad:+.1f}%" if _ad is not None else ""
                    lines.append(f" A: {bkz.get('trigger','')}→進場{_p(bkz.get('entry'))} SL {_p(bkz.get('stop'))} TP {_p(bkz.get('target1'))} RR {bkz.get('rr')}{_d}")
                if bz:
                    _bd=(bz.get('entry')-r['price'])/r['price']*100 if bz.get('entry') else None
                    _d2=f" 距現價{_bd:+.1f}%" if _bd is not None else ""
                    _bwarn=" 可能不成交" if (_bd is not None and abs(_bd)>1.5) else ""
                    lines.append(f" B: {bz.get('trigger','')}→進場{_p(bz.get('entry'))} SL {_p(bz.get('stop'))} TP {_p(bz.get('target1'))} RR {bz.get('rr')}{_d2}{_bwarn}")
                if not bkz and not bz:
                    lines.append(f" (無合規做空位)")
                _tl=r.get('trail_short')
                if _tl and _tl.get('trail'):
                    lines.append(f"鎖利後追蹤: 站上{_p(_tl['trail'])}出場(Chandelier×{_tl.get('mult')})")
                lines.append(f"理由: {r.get('desc','')}")
                eff_=r.get('eff_lev') or lev
                lines.append(f"對立面: 做多因結構{r.get('struct',0):.0f}{'否決' if r.get('struct_block_long') else '弱'},不碰 | 有效{eff_:.0f}x強平≈{_p(r.get('price')*(1+1/eff_))}")
                lines.append("--"*20)
            # 做多卡片
            for r in long_maj[:3]:
                z=r.get('zone') or {}
                _zmid=(z.get('entry_low',0)+z.get('entry_high',0))/2 if (z.get('entry_high') or 0)>(z.get('entry_low') or 0) else z.get('entry_low',0)
                net,cost=net_rr(_zmid, z.get('stop'), z.get('target1'), 'long', r.get('funding'))
                net_s=f"淨{net:.1f}" if net is not None else "淨--"
                _cont = _signal_continuation_label(r['symbol'], 'long')
                lines.append(f"做多:{r['symbol']} {_cont}")
                lines.append(f"信心 {r.get('score',0):.0f} | 進場 {_p(z.get('entry_low'))}~{_p(z.get('entry_high'))} | SL {_p(z.get('stop'))} | TP {_p(z.get('target1'))} | RR {z.get('rr')}({net_s})")
                # 量化規範22:18: LINE 補 A位距離/觸發概率(螢幕已有, LINE缺失)
                _ad=(r['price']-z.get('entry_high'))/r['price']*100 if z.get('entry_high') and r['price']>z.get('entry_high') else None
                _dist=f"距現價{_ad:.1f}%(等回檔)" if _ad is not None else "在進場區或已破"
                _tp,_tn=None,None
                try:
                    import crypto_futures as _cf
                    _tp,_tn=_cf.trig_prob(r['price'], z.get('entry_low'), z.get('entry_high'), r.get('h60'), r.get('l60'))
                except Exception: pass
                _prob=f" 24h觸及率約{_tp}%" if _tp is not None else ""
                # 量化規範22:18: 三態標記(高命中/低命中/大概率等不到) — 子代理4.2建議, 用 tri_state 距離主導
                _tri=tri_state(r['price'], z.get('entry_low'), z.get('entry_high'))
                lines.append(f"距離: {_dist}{_prob}{_tri}")
                lines.append(f"理由: {r.get('desc','')}")
                bz=r.get('bzone_long')
                if bz:
                    lines.append(f"B位(突破追): {bz.get('trigger','')}→{_p(bz.get('entry'))} RR{bz.get('rr')}")
                    lines.append(f"A/B二選一,勿同時掛")
                elif r.get('bzone_long_disabled'):
                    lines.append(f"B位(突破追): 盤整市停用破位追多(僅趨勢市提供)")
                else:
                    lines.append(f"B位(突破追): 結構不支持追多(僅A位)")
                _tl=r.get('trail_long')
                if _tl and _tl.get('trail'):
                    lines.append(f"鎖利後追蹤: 跌破{_p(_tl['trail'])}出場(Chandelier×{_tl.get('mult')})")
                eff_=r.get('eff_lev') or lev
                lines.append(f"對立面: 做空信心{r.get('short_score',0):.0f},忽略 | 有效{eff_:.0f}x強平≈{_p(r.get('price')*(1-1/eff_))}")
                lines.append("--"*20)
            # 量化規範08-17質疑: 盤整市無主卡時不顯示「關注池」—信心分排行反而誘導誤操作
            # (「無合格訊號」與「做空LTC信心81」自相矛盾; 盤整不給訊號是功能非bug)
            # 僅當主卡有真機會時, 才附「備用觀察」供對照整個市場
            if rg.get('regime')=='盤整' and _n_main>0:
                # 有主卡時的備用觀察池(去交易化, 只列方向+幣+信心+狀態)
                ref_lines = []
                for r in results:
                    if r.get('hard_excl') or r.get('zone_invalid'):
                        continue
                    sc = r.get('score') or 0
                    ss = r.get('short_score') or 0
                    best = max(sc, ss)
                    if best < 60:
                        continue
                    if r in short_maj[:3] or r in long_maj[:3]:
                        continue
                    d = '做多' if sc >= ss else '做空'
                    z = (r.get('zone') or {}) if d == '做多' else (r.get('short_zone') or {})
                    rr = z.get('rr')
                    # 量化規範2026-08-17質疑1: RR<1的信號不進參考榜(盈虧比不合格, 不應誘導掛單)
                    if rr is None or rr < 1.0:
                        continue
                    _tri=tri_state(r['price'], z.get('entry_low'), z.get('entry_high')) or ''
                    # 量化規範2026-08-17質疑1: 參考榜去交易化—只列方向+幣+信心+狀態, 不顯示進出場/止損/目標/RR
                    # (避免看到具體價格就忽略RR去掛單; 定位為「關注池」非「機會」)
                    ref_lines.append(f"  · {d} {r['symbol']}  信心{best:.0f} {_tri}")
                if ref_lines:
                    lines.append("備用觀察(未達主卡門檻, 僅供對照, 勿直接掛單):")
                    lines.extend(ref_lines[:12])
            if invalid: lines.append(f"過窄不列榜(滑點風險): {', '.join(r['symbol'] for r in invalid[:4])}")
            # 量化規範2026-08-17質疑3: 過窄過濾後保持記錄, 並備註可能轉B位突破
            if invalid:
                lines.append(f"  (過窄幣若放量突破, 可能轉B位追單機會, 屆時重新評估)")
            text="\n".join(lines)
            push_summary(text)
        except Exception as e:
            print(f"  (推送失敗: {e})")
    # 2026-10-03 (1-4): 本輪降級彙總。個別降級 → strategy.log(WARNING);
    #   降級比例超過門檻 → error.log(ERROR)。放在最後一行輸出之前，讓
    #   「[降級] …」緊接著完成訊息，人看日誌時不會漏掉。
    try:
        flush_degradations(evaluated=len(rows))
    except Exception as e:
        print(f"  (降級彙總輸出失敗: {e})")
    print(f"\n  [OK] 完成 耗時{time.time()-t0:.0f}s | 信號已記錄 data/crypto_signals.db")

if __name__=="__main__":
    try:
        main()
    except Exception as e:
        import traceback
        err=traceback.format_exc()[-400:]
        print(f"[FAIL] 加密掃描失敗: {e}")
        # 崩潰路徑也要把已收集到的降級吐出（否則最需要診斷的那一輪反而沒有痕跡）
        try:
            flush_degradations()
        except Exception:
            pass
        # 崩潰本身是 ERROR（logs/error.log），1-4 之前這裡只有 print
        _log_err(f"crypto_futures 執行失敗: {type(e).__name__}: {e}\n{err}")
        # 2026-09-29 修復: 原崩潰後不設退出碼 → cron_runner 記「執行成功 (exit 0)」,
        #   心跳/doctor 永遠看不到失敗（週報 08-25 靜默停更事故的同型盲點）
        try:
            notify_line(f"crypto_futures.py 執行失敗\n{e}\n{err}")
        except Exception:
            pass
        sys.exit(1)
