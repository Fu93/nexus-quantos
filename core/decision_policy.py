"""Pure, auditable policy for Taiwanese research cards and their consumers.

A score describes the observations that were actually available. A separate
decision determines whether a simulated entry can be shown. Neither estimates
the probability of a profit.
"""
from datetime import date
import math

from core.signals import SignalDirection
from core.trading_constants import MAX_SINGLE_POSITION_PCT


def observed_score(scores, weights):
    """Return the index, normalized weights and fraction of input weight measured."""
    if scores.keys() != weights.keys() or not all(
        type(x) in (float, int) and math.isfinite(x) and x >= 0 for x in weights.values()
    ) or not math.isclose(sum(weights.values()), 1.0, abs_tol=1e-8):
        raise ValueError("Expected matching factors and finite nonnegative weights summing to one")
    valid = {k: float(v) for k, v in scores.items()
             if type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 100}
    mass = sum(weights[k] for k in valid)
    normalized = {k: w / mass if k in valid and mass > 0 else 0.0 for k, w in weights.items()}
    return {
        "score": round(sum(normalized[k] * v for k, v in valid.items()), 1) if mass > 0 else None,
        "weights": normalized,
        "observed_weight": round(mass, 8),
        "scores": {k: valid.get(k) for k in weights},
        "missing": [k for k in weights if k not in valid],
    }


def valid_regime_weights(record, as_of):
    """An undated, future-dated or malformed fitted model cannot alter an earlier card."""
    if record.get("status") != "success":
        raise ValueError("無可用實證權重")
    updated = date.fromisoformat(str(record.get("updated_at", ""))[:10])
    if updated > date.fromisoformat(as_of):
        raise ValueError("實證權重晚於分析日")
    weights = record.get("factor_weights")
    expected = {"institutional_chip", "sector_industry", "smc_structure", "revenue_valuation"}
    if not isinstance(weights, dict) or set(weights) != expected or not all(
        type(w) in (float, int) and math.isfinite(w) and 0 <= w <= 1 for w in weights.values()
    ) or not math.isclose(sum(weights.values()), 1., abs_tol=.001):
        raise ValueError("實證權重格式錯誤")
    return weights


def dated_quarter_series(records, as_of, *, fscore=False):
    """The ROE and Piotroski caches use filing *months*, not quarter-end dates."""
    from core.pit_engine import PointInTimeCalendar

    values = {}
    for row in records:
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            continue
        month, value = row
        if type(value) not in (int, float) or not math.isfinite(value):
            continue
        if fscore and (value != int(value) or not 0 <= value <= 9):
            continue
        try:
            publication = date.fromisoformat(f"{month}-01")
        except ValueError:
            continue
        season = {3: 4, 5: 1, 8: 2, 11: 3}.get(publication.month)
        if season is None:
            continue
        year = publication.year - int(season == 4)
        deadline = PointInTimeCalendar.get_quarterly_deadline(year, season)
        if deadline <= as_of:
            values[(year, season)] = value
    current = PointInTimeCalendar.get_available_quarter(as_of)
    if current not in values:
        return []
    # Only a consecutive history can support quarter-on-quarter comparisons.
    result = []
    while current in values:
        result.append((current, values[current]))
        y, q = current
        current = (y, q - 1) if q > 1 else (y - 1, 4)
    return list(reversed(result))


def last_closed_session(now):
    from core.trading_calendar import current_session_day, previous_trading_day

    today = current_session_day(now)
    if today == now.date() and (now.hour, now.minute) < (13, 30):
        today = previous_trading_day(today)
    return today.isoformat()


def card_plan(*, score, penalties, evidence, as_of, last_closed, is_etf, regime_ok,
              regulatory, circuit_breaker, risk_multiplier, entry_measured, valid_prices,
              net_rr, net_risk_pct, risk_flags=()):
    """Only eligible long ideas can expose an allocation or execution levels.

    The live scanner uses a minimum net R/R of 1.5. The equity model needs
    measured technicals, institutional flows and a company-specific input.
    ETF observations are useful but have no calibrated equity fundamentals.
    """
    reasons = list(risk_flags)
    missing = set(evidence["missing"])
    if is_etf:
        reasons.append("ETF 不適用個股基本面模型")
    if "technicals" in missing:
        reasons.append("技術資料不足")
    if "chips" in missing:
        reasons.append("籌碼樣本不完整")
    if {"fundamental", "revenue"} <= missing and not is_etf:
        reasons.append("未取得可比較的營收或基本面")
    if not regime_ok:
        reasons.append("缺少同日大盤資料")
    if as_of != last_closed:
        reasons.append(f"行情日期 {as_of} 與最近收盤日 {last_closed} 不符")
    if regulatory == "DISPOSITION":
        reasons.append("處置期間")
    elif regulatory not in ("UNRESTRICTED", "WARNING"):
        reasons.append("法規狀態不可用")
    if circuit_breaker:
        reasons.append("大盤熔斷")
    if not entry_measured or not valid_prices:
        reasons.append("無法確認有效的進場、停損與目標價")
    if not _positive(net_rr) or net_rr < 1.5:
        reasons.append("扣除成本後報酬風險比未達 1.5")
    if not _positive(risk_multiplier) or not _positive(net_risk_pct):
        reasons.append("無可用風險預算")
    if not _positive(score) or score < 60:
        reasons.append("研究分數未達 60")
    if reasons:
        status = "ON-HOLD"
    elif penalties > 0 or score < 75 or regulatory == "WARNING":
        status = "DEFENSIVE"
        if penalties > 0:
            reasons.append("指標方向不一致")
        if score < 75:
            reasons.append("研究分數未達 75")
        if regulatory == "WARNING":
            reasons.append("列為注意股票")
    else:
        status = "ACTIVE"

    # Account risk in percentage points. Round exposure down, never up to a
    # minimum allocation. A stop is a scenario, not a guaranteed fill.
    budget = min(1., risk_multiplier) if status == "ACTIVE" else 0.
    allocation = math.floor(min(100 * MAX_SINGLE_POSITION_PCT, 100 * budget / net_risk_pct) * 100) / 100 if budget else 0.
    if status == "ACTIVE" and allocation <= 0:
        reasons.append("風險預算不足")
        budget = 0.
        status = "ON-HOLD"
    return {
        "status": status, "entry_allowed": status == "ACTIVE", "reasons": reasons,
        "account_risk_pct": budget, "max_allocation_pct": allocation,
        "as_of": as_of, "last_closed_session": last_closed,
    }


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def entry_blocked(card):
    """Keep explicit denials sticky across ranking, arbitration and ladder generation."""
    raw = getattr(card, "raw_data", None) or {}
    decision = raw.get("plan")
    if decision is not None and (
        not isinstance(decision, dict) or decision.get("entry_allowed") is not True
        or decision.get("status") != "ACTIVE" or not _positive(decision.get("max_allocation_pct"))
        or not _positive(decision.get("account_risk_pct"))
    ):
        return True
    status = str(raw.get("plan_status") or getattr(card, "plan_status", "")).upper()
    return bool(raw.get("execution_masked") or any(
        key in status for key in ("ON-HOLD", "DEFENSIVE", "BLOCKED", "VOID", "EXPIRED", "BROKEN")
    ))


def mask_execution(card):
    """Remove both public and nested execution instructions without losing observations."""
    card.direction = SignalDirection.NEUTRAL
    for key in ("entry_range", "stop_loss", "take_profit", "staged_entry", "staged_exit",
                "staged_ladder", "rr_ratio", "rr_limit", "rr_market", "dynamic_trailing_stop"):
        if hasattr(card, key):
            setattr(card, key, None)
    raw = card.raw_data = getattr(card, "raw_data", None) or {}
    for key in ("staged_entry", "staged_ladder", "staged_exit", "staged_exit_str",
                "take_profit_1", "take_profit_2", "dual_tp_str", "trailing_stop",
                "entry_status_hint", "entry_zone_desc", "invalidation_rules", "sl_basis", "support_grade"):
        raw.pop(key, None)
    plan = raw.get("plan")
    if isinstance(plan, dict):
        plan.update(entry_allowed=False, account_risk_pct=0., max_allocation_pct=0.)
        if plan.get("status") not in ("ON-HOLD", "DEFENSIVE", "BLOCKED", "VOID_CANCELLED"):
            plan["status"] = "BLOCKED"
        raw["plan_status"] = plan["status"]
    if any(t in str(getattr(card, "action", "")) for t in ("買進", "做多", "做空", "追價", "SELL", "BUY", "LONG", "SHORT")):
        card.action = "觀望"
        card.verdict = "未通過風險檢查，僅供觀察。"
    raw["execution_masked"] = True
    raw["regime_multiplier"] = 0.
    raw["position_sizing"] = card.position_advice = "只供觀察，新增部位預算 0%。"
    return card
