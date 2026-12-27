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
import math
from decimal import Decimal, ROUND_FLOOR, localcontext
from numbers import Real

from .constants import COST_TAKER, COST_MAKER, COST_SLIP, FUNDING_PER_8H
from functools import lru_cache
from typing import Optional, Dict, Any, Tuple

_ACCOUNT_EQUITY = 10000.0   # 預設帳戶權益 (USDT)
_RISK_PCT = 0.0075          # 預設單筆風險 0.75%
_TIME_STOP_BARS = 4         # 時間止損: 4根4h=16小時未達標強制出場
DIST_MAIN_THRESHOLD = 5.0   # 主卡距現價門檻%
MIN_MAIN_CONF = 50          # 絕對信心門檻
_MAX_DRAWDOWN = 0.15        # 目標最大回撤閾值 (15%)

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


def _finite(x):
    return isinstance(x, Real) and not isinstance(x, bool) and abs(x) <= 1e16


def _env_eq() -> float:
    return _env_float('ACCOUNT_EQUITY', _ACCOUNT_EQUITY)


def _env_risk() -> float:
    return _env_float('RISK_PCT', _RISK_PCT)


def _env_float(name: str, default: float) -> float:
    """Absent settings use the paper scenario. Malformed overrides disable sizing."""
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return 0.
    return value if _finite(value) else 0.


def _env_flag(name: str, default: str = '1') -> bool:
    """環境變數開關: '0'/'false'/'no'/'off' → False; 其餘 → True"""
    return str(os.environ.get(name, default)).strip().lower() not in ('0', 'false', 'no', 'off')


def _env_sizing_mode() -> str:
    m = str(os.environ.get('SIZING_MODE', 'fixed')).strip().lower()
    return m if m in ('fixed', 'kelly') else 'fixed'


def get_streak_state() -> Tuple[int, float, str]:
    """Distinguish a fresh paper workspace from a corrupt risk record."""
    try:
        with open(_STREAK_STATE_PATH, encoding="utf-8") as source:
            st = json.load(source)
        streak, dd = st["loss_streak"], st["dd_pct"]
        if type(streak) is not int or streak < 0 or not _finite(dd) or not 0 <= dd <= 1:
            raise ValueError("INVALID_DRAWDOWN")
        return streak, dd, str(st.get("note") or "")
    except FileNotFoundError:
        return 0, 0., "無狀態檔（尚無已結算樣本）"
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ValueError("INVALID_DRAWDOWN") from exc


def kelly_risk_mult(conf, rr=None, regime=None, dd_pct=0.0) -> Dict[str, Any]:
    """訊號強度→倉位乘數 kelly_mult = kappa × psi × conf_adj。"""
    try:
        from core.tail_risk_allocator import TailRiskAllocator
        _kr = TailRiskAllocator.calc_dynamic_half_kelly(
            0.5, 1.5, regime=regime or 'UNKNOWN', current_drawdown=dd_pct
        )
        kappa = _kr['regime_discount']
        psi = _kr['drawdown_brake']
        if not all(_finite(x) and 0 <= x <= 1 for x in (kappa, psi)):
            raise ValueError("INVALID_RISK_MULTIPLIER")
    except (ImportError, ArithmeticError, ValueError, TypeError, KeyError):
        kappa, psi = 0., 0.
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
        try:
            _s, _dd_file, _note = get_streak_state()
        except ValueError:
            return 0.0, "無法核對連敗或回撤，暫停試算"
        if loss_streak is None:
            loss_streak = _s
        if dd_pct is None:
            dd_pct = _dd_file
    if not _finite(dd_pct) or not 0 <= dd_pct <= 1 or type(loss_streak) is not int or loss_streak < 0:
        return 0.0, "無效連敗或回撤，暫停試算"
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


def _valid_stop(entry, stop, kind):
    if not all(_finite(x) and 1e-12 <= x <= 1e12 for x in (entry, stop)):
        return False
    return (kind == "long" and stop < entry) or (kind == "short" and stop > entry)


def scenario_costs(entry, stop, kind, *, target=None, maker=False, funding=None, hold_days=1.):
    """Estimate both paths per base unit. Funding inputs are percent per eight hours.

    Exit at the taker fee. Reserve the cost of adverse funding only. Absent a
    rate, reserve the documented scenario allowance for either direction.
    """
    if (not _valid_stop(entry, stop, kind) or type(maker) is not bool
            or not _finite(hold_days) or not 0 <= hold_days <= 365
            or (funding is not None and (not _finite(funding) or abs(funding) >= 100))):
        raise ValueError("INVALID_COST_SCENARIO")
    if target is not None and not _valid_stop(entry, target, "short" if kind == "long" else "long"):
        raise ValueError("INVALID_TARGET")
    adverse = FUNDING_PER_8H if funding is None else max(0., funding / 100 * (1 if kind == "long" else -1))
    reserve = adverse * math.ceil(hold_days * 3)
    entry_fee = COST_MAKER if maker else COST_TAKER
    fixed = entry * (entry_fee + COST_SLIP + reserve)
    stop_cost = fixed + stop * COST_TAKER
    target_cost = fixed + target * COST_TAKER if target is not None else None
    return {
        "stop_cost": stop_cost, "stop_loss": abs(entry - stop) + stop_cost,
        "target_cost": target_cost, "funding_reserve": entry * reserve,
        "funding_assumed": funding is None, "funding_intervals": math.ceil(hold_days * 3),
    }


def fixed_risk_size(entry, stop, kind='long', symbol='', conf=None, rr=None, regime=None,
                    dd_pct=None, *, funding=None, hold_days=None) -> Optional[Dict[str, Any]]:
    """Budget one simulated position including the costs of stopping out."""
    global _BREAKER_BLOCK_REASON
    _BREAKER_BLOCK_REASON = None

    def decline(reason):
        global _BREAKER_BLOCK_REASON
        _BREAKER_BLOCK_REASON = reason
        return None

    eq, base = _env_eq(), _env_risk()
    exposure = _env_float("SYMBOL_MAX_EXPOSURE_PCT", 25.) / 100
    if not _valid_stop(entry, stop, kind):
        return decline("價格或停損方向無效")
    if (not 0 < eq <= 1e12 or not 0 < base <= 1 or not 0 < exposure <= 1
            or (dd_pct is not None and (not _finite(dd_pct) or not 0 <= dd_pct <= 1))):
        return decline("試算本金、風險預算、回撤或曝險上限無效或為零")
    if hold_days is None:
        hold_days = 2.5 if regime == "盤整" else 1.
    try:
        costs = scenario_costs(entry, stop, kind, funding=funding, hold_days=hold_days)
    except ValueError:
        return decline("資金費率或持有期間無效")

    if _env_flag('ENABLE_CIRCUIT_BREAKER', '1'):
        try:
            allowed, reason = _account_breaker().check_pre_trade(eq, trade_type='crypto')
        except Exception:
            return decline("無法讀取模擬帳戶風控")
        if allowed is not True:
            return decline(reason or "帳戶風控未通過")

    mode = _env_sizing_mode()
    if os.environ.get("SIZING_MODE", "fixed").strip().lower() != mode:
        return decline("未知試算模式")
    mult, note = 1., None
    if _env_flag('ENABLE_DD_DERISK', '1') or mode == "kelly":
        try:
            streak, recorded_dd, _ = get_streak_state()
        except ValueError:
            return decline("無法核對連敗或回撤")
        dd = max(recorded_dd, dd_pct or 0.)
        mult, note = drawdown_de_risk(streak, dd)
        if mult <= 0:
            return decline(note)
    risk = base * mult
    if mode == "kelly":
        if ((conf is not None and (not _finite(conf) or not 0 <= conf <= 100))
                or (rr is not None and (not _finite(rr) or rr < 0))):
            return decline("信心或報酬風險比無效")
        factors = kelly_risk_mult(conf, rr, regime, dd)
        # Both discounts use the same drawdown. Use the stricter cap once.
        if not _finite(factors.get("kelly_mult")) or factors["kelly_mult"] < 0:
            return decline("無法核對 Kelly 乘數")
        risk = min(risk, _KELLY_RISK_MAX, base * factors["kelly_mult"])
        note = f"Kelly 乘數 {factors['kelly_mult']:.3f}，回撤上限乘數 {mult:.3f}，不超過原預算"
    if kind == 'short' and _env_flag('ENABLE_SHORT_GUARD', '1'):
        try:
            from pipelines.risk_engine_v0 import SHORT_PER_RISK
        except ImportError:
            return decline("無法核對做空風險限制")
        if not _finite(SHORT_PER_RISK) or not 0 < SHORT_PER_RISK <= 1:
            return decline("做空風險限制無效")
        risk = min(risk, SHORT_PER_RISK)
    if risk <= 0:
        return decline("風險預算用盡")

    # Never round the displayed quantity above either budget. This is a
    # research quantity, independent of any venue's minimum order size.
    cash, price, unit_loss = (Decimal(str(x)) for x in (eq, entry, costs["stop_loss"]))
    budget = cash * Decimal(str(risk))
    cap = cash * Decimal(str(exposure))
    with localcontext() as context:
        context.prec = 50
        by_risk, by_exposure = budget / unit_loss, cap / price
        qty = min(by_risk, by_exposure).quantize(Decimal("0.000001"), rounding=ROUND_FLOOR)
    if not qty:
        return decline("風險預算不足一個試算單位")
    actual = qty * unit_loss
    value = qty * price
    capped = by_exposure < by_risk
    return {
        "risk_usdt": float(actual), "risk_budget_usdt": float(budget),
        "stop_cost_usdt": float(qty * Decimal(str(costs["stop_cost"]))),
        "funding_reserve_usdt": float(qty * Decimal(str(costs["funding_reserve"]))),
        "funding_assumed": costs["funding_assumed"], "funding_intervals": costs["funding_intervals"],
        "pos_value": float(value), "qty": float(qty), "lev_implied": round(float(value / cash), 6),
        "pct_sl": abs(entry - stop) / entry * 100, "equity": eq, "risk_pct": risk * 100,
        "sizing_mode": mode, "sizing_note": note, "exposure_capped": capped,
        "exposure_note": f"已按單幣曝險上限 {exposure:.2%} 縮減數量" if capped else None,
    }
