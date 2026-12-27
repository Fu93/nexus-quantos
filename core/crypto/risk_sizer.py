# -*- coding: utf-8 -*-
"""
core.crypto.risk_sizer
~~~~~~~~~~~~~~~~~~~~~~
加密期貨風控與以損定倉引擎 (Risk Sizing & Portfolio Drawdown Shield)
包含:
  - 帳戶環境參數讀取 (_env_eq, _env_risk, _env_sizing_mode, _env_flag)
  - 斷路器連動狀態與標籤 (_breaker_label)
  - 連敗與回撤狀態讀取 (get_streak_state)
  - 凱利倉位與體制折扣乘數 (kelly_risk_mult)
  - 回撤自動縮倉護盾 (drawdown_de_risk)
  - 固定 R 倉位計算 (fixed_risk_size)
"""

import os
import json
from functools import lru_cache
from typing import Optional, Dict, Any, Tuple

_ACCOUNT_EQUITY = 10000.0   # 預設帳戶權益 (USDT)
_RISK_PCT = 0.0075          # 預設單筆風險 0.75%
_TIME_STOP_BARS = 4         # 時間止損: 4根4h=16小時未達標強制出場
DIST_MAIN_THRESHOLD = 5.0   # 主卡距現價門檻%
MIN_MAIN_CONF = 50          # 絕對信心門檻
_MAX_DRAWDOWN = 0.15        # 目標最大回撤閾值 (15%)

_KELLY_RISK_MIN = 0.0025    # kelly 模式 eff_risk 下限 0.25%
_KELLY_RISK_MAX = 0.015     # kelly 模式 eff_risk 上限 1.50%
_KELLY_CONF_UP = 1.25       # conf>=75 且 RR>=2 的最大放大
_KELLY_CONF_DOWN = 0.75     # conf<50 降級

_BREAKER_BLOCK_REASON = None

_REPO_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_STREAK_STATE_PATH = os.path.join(_REPO_DIR, "data", "crypto_streak_state.json")

@lru_cache(maxsize=1)
def _account_breaker():
    """Do not open an account database just to import prices or fee constants."""
    from core.circuit_breaker import CircuitBreaker
    return CircuitBreaker()


def _env_eq() -> float:
    try:
        return float(os.environ.get('ACCOUNT_EQUITY', _ACCOUNT_EQUITY))
    except (ValueError, TypeError, IndexError):
        return _ACCOUNT_EQUITY


def _env_risk() -> float:
    try:
        return float(os.environ.get('RISK_PCT', _RISK_PCT))
    except (ValueError, TypeError, IndexError):
        return _RISK_PCT


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_flag(name: str, default: str = '1') -> bool:
    """環境變數開關: '0'/'false'/'no'/'off' → False; 其餘 → True"""
    return str(os.environ.get(name, default)).strip().lower() not in ('0', 'false', 'no', 'off')


def _env_sizing_mode() -> str:
    m = str(os.environ.get('SIZING_MODE', 'fixed')).strip().lower()
    return m if m in ('fixed', 'kelly') else 'fixed'


def get_streak_state() -> Tuple[int, float, str]:
    """讀取連敗/回撤狀態檔 (data/crypto_streak_state.json)"""
    try:
        import paper_logger as _pl
        st = _pl.load_streak_state(_STREAK_STATE_PATH)
        if not st:
            return 0, 0.0, "無狀態檔(尚無已結算樣本)"
        return int(st.get('loss_streak') or 0), float(st.get('dd_pct') or 0.0), (st.get('note') or '')
    except Exception as _e:
        return 0, 0.0, f"狀態讀取失敗({_e})"


def kelly_risk_mult(conf, rr=None, regime=None, dd_pct=0.0) -> Dict[str, Any]:
    """訊號強度→倉位乘數 kelly_mult = kappa × psi × conf_adj。"""
    try:
        from core.tail_risk_allocator import TailRiskAllocator
        _kr = TailRiskAllocator.calc_dynamic_half_kelly(
            0.5, 1.5, regime=regime or 'BULL', current_drawdown=max(0.0, float(dd_pct or 0.0))
        )
        kappa = float(_kr.get('regime_discount') or 0.0)
        psi = float(_kr.get('drawdown_brake') or 1.0)
    except Exception:
        kappa, psi = 0.40, 1.0
    if kappa <= 0:
        kappa = 0.40
    psi = max(0.20, min(1.0, psi))
    conf = float(conf or 0)
    if conf < 50:
        conf_adj = _KELLY_CONF_DOWN
        conf_note = f"conf{conf:.0f}<50降級"
    elif conf >= 75 and (rr or 0) >= 2.0:
        conf_adj = _KELLY_CONF_UP
        conf_note = f"conf{conf:.0f}≥75且RR{float(rr):.1f}≥2 加權(上限1.25)"
    else:
        conf_adj = 1.0
        conf_note = "中性"
    return {
        "kappa": kappa,
        "psi": round(psi, 3),
        "conf_adj": conf_adj,
        "kelly_mult": round(kappa * psi * conf_adj, 4),
        "note": conf_note
    }


def _breaker_label(reason: Optional[str]) -> Optional[str]:
    """斷路器原因 → 決策卡用語"""
    if not reason:
        return None
    if '日損' in reason:
        return f"L2日損熔斷：暫停新倉 — {reason}"
    if '週損' in reason:
        return f"L3週損熔斷：全系統暫停 — {reason}"
    if '權益' in reason:
        return f"斷路器：帳戶權益異常 — {reason}"
    return f"斷路器觸發：暫停新倉 — {reason}"


def drawdown_de_risk(loss_streak=None, dd_pct=None) -> Tuple[float, str]:
    """回撤自動縮倉: bet = base × max(0, 1-dd/tdd)"""
    if not _env_flag('ENABLE_DD_DERISK', '1'):
        return 1.0, "回撤縮倉停用(ENABLE_DD_DERISK=0)"
    if loss_streak is None or dd_pct is None:
        _s, _dd_file, _note = get_streak_state()
        if loss_streak is None:
            loss_streak = _s
        if dd_pct is None:
            dd_pct = _dd_file
    tdd = _MAX_DRAWDOWN * 100
    dd_real = max(0.0, min(1.0, dd_pct or 0.0)) * 100
    dd_streak = min(100.0, (loss_streak or 0) * (tdd / 8))
    dd = max(dd_real, dd_streak)
    mult = max(0.0, 1 - dd / tdd)
    if mult <= 0:
        return 0.0, f"回撤達標({dd:.1f}%≥{tdd:.0f}%)→停開新單"
    if dd <= 0:
        return 1.0, f"無連敗({loss_streak or 0}筆)/無回撤樣本 → 不縮倉(樣本不足時誠實以0計)"
    _src = "權益曲線" if dd_real >= dd_streak else f"連敗{loss_streak}筆近似"
    return mult, f"回撤{dd:.1f}%({_src})→風控縮倉至{mult*100:.0f}%"


def fixed_risk_size(entry, stop, kind='long', symbol='', conf=None, rr=None, regime=None, dd_pct=None) -> Optional[Dict[str, Any]]:
    """固定R倉位: 依單筆願意虧的 % 反推建議倉位"""
    global _BREAKER_BLOCK_REASON
    _BREAKER_BLOCK_REASON = None
    if not entry or not stop or entry <= 0 or stop <= 0:
        return None

    if _env_flag('ENABLE_CIRCUIT_BREAKER', '1'):
        allowed, reason = _account_breaker().check_pre_trade(_env_eq(), trade_type='crypto')
        if not allowed:
            _BREAKER_BLOCK_REASON = reason
            print(f"\033[91m[熔斷警告] [斷路器] {reason} — 禁止開新倉\033[0m")
            return None

    risk_dist = abs(entry - stop)
    if risk_dist <= 0:
        return None
    pct = risk_dist / entry
    eq = _env_eq()
    rpct = _env_risk()
    _base = rpct
    _sizing_note = None

    if _env_sizing_mode() == 'kelly':
        _dd = dd_pct if dd_pct is not None else get_streak_state()[1]
        _km = kelly_risk_mult(conf, rr, regime, _dd)
        rpct = min(_KELLY_RISK_MAX, max(_KELLY_RISK_MIN, rpct * _km['kelly_mult']))
        _sizing_note = (
            f"kelly分解: base {_base*100:.2f}% × kappa {_km['kappa']:.2f} × psi {_km['psi']:.2f}"
            f" × conf {_km['conf_adj']:.2f} = eff_risk {rpct*100:.2f}% (clamp {_KELLY_RISK_MIN*100:.2f}%~{_KELLY_RISK_MAX*100:.2f}%; {_km['note']})"
        )
    elif _env_flag('ENABLE_DD_DERISK', '1'):
        _dd = dd_pct if dd_pct is not None else get_streak_state()[1]
        _dm, _dn = drawdown_de_risk(dd_pct=_dd)
        if _dm < 1.0:
            rpct = rpct * _dm
            _sizing_note = f"fixed+回撤護盾: base {_base*100:.2f}% × dmult {_dm:.2f} = eff_risk {rpct*100:.2f}% ({_dn})"
            if rpct <= 0:
                _BREAKER_BLOCK_REASON = _dn
                print(f" [91m[回撤護盾] {_dn} — 建議不開新倉 [0m")

    if kind == 'short' and _env_flag('ENABLE_SHORT_GUARD', '1'):
        try:
            import risk_engine_v0 as rk
            if rpct > rk.SHORT_PER_RISK:
                rpct = rk.SHORT_PER_RISK
                _note_str = f"做空風險上限 {rk.SHORT_PER_RISK*100:.1f}% 守護"
                _sizing_note = f"{_sizing_note} | {_note_str}" if _sizing_note else _note_str
        except Exception:
            pass

    risk_val = eq * rpct
    if pct <= 0 or risk_val <= 0:
        return None
    pos_value = risk_val / pct

    _capped = False
    _exp_note = None
    _max_pct = _env_float('SYMBOL_MAX_EXPOSURE_PCT', 25.0) / 100.0
    if _max_pct > 0 and pos_value > eq * _max_pct:
        _capped = True
        pos_value = eq * _max_pct
        risk_val = pos_value * pct
        _exp_note = f"單幣曝險上限{_max_pct*100:.0f}%權益 → 名義縮至{pos_value:.0f} USDT(風險同降至{risk_val:.1f} USDT)"

    qty = pos_value / entry
    return {
        "risk_usdt": round(risk_val, 2),
        "pos_value": round(pos_value, 2),
        "qty": round(qty, 6),
        "lev_implied": round(pos_value / eq, 2),
        "pct_sl": round(pct * 100, 2),
        "equity": eq,
        "risk_pct": rpct * 100,
        "sizing_mode": _env_sizing_mode(),
        "sizing_note": _sizing_note,
        "exposure_capped": _capped,
        "exposure_note": _exp_note
    }
