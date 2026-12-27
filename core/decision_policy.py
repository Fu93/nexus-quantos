"""Pure, auditable policy for Taiwanese research cards and their consumers.

A score describes the observations that were actually available. A separate
decision determines whether a simulated entry can be shown. Neither estimates
the probability of a profit.
"""
from datetime import date
import math

from core.signals import SignalDirection
from core.trading_constants import MAX_SINGLE_POSITION_PCT


MARKET_PAUSE = "策略依大盤風控規則暫停新增模擬部位"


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


def roe_points(roe, previous):
    if roe is None or previous is None:
        return None
    return 85.0 if roe > 15 and roe > previous else (70.0 if roe > 10 else 50.0)


def fundamental_score(roe, previous, fscore, valuation):
    """Normalize the observed components first, then apply the high-ROE discount."""
    result = observed_score(
        {"roe": roe_points(roe, previous),
         "fscore": round(fscore / 9 * 100, 1) if fscore is not None else None,
         "valuation": valuation},
        {"roe": .25, "fscore": .40, "valuation": .35},
    )
    if result["score"] is not None and roe is not None and roe >= 18 and fscore is not None and fscore < 4:
        result["discount"] = .85
    result["adjusted"] = round(result["score"] * result.get("discount", 1), 1) if result["score"] is not None else None
    return result


def quarter_summary(code, day, raw):
    """Reconcile a card's measurements before presenting a reporting period or check marks."""
    from core.pit_engine import PointInTimeCalendar
    from core.quarterly_quality import finite, verified_details

    evidence = raw.get("evidence")
    if (not isinstance(evidence, dict) or evidence.get("issuer") != code
            or raw.get("data_date") != day or evidence.get("as_of") != day):
        return None
    data = evidence.get("quarter")
    measured = evidence.get("fundamental_inputs")
    scores = evidence.get("scores")
    if (not isinstance(data, dict) or not isinstance(measured, dict)
            or not isinstance(measured.get("scores"), dict) or not isinstance(scores, dict)):
        return None
    year, q = PointInTimeCalendar.get_available_quarter(day)
    period = f"{year}Q{q}"
    if data.get("period") != period:
        return None
    roe, prior = data.get("roe"), data.get("previous_roe")
    if not (finite(roe) and finite(prior)):
        roe = prior = None
    fscore = raw.get("fscore")
    if (raw.get("fscore_status") != "MEASURED" or not finite(fscore)
            or not 0 <= fscore <= 9 or int(fscore) != fscore):
        fscore = None
    if roe is None and fscore is None:
        return None
    expected = fundamental_score(roe, prior, fscore, measured["scores"].get("valuation"))
    if (expected["scores"] != measured["scores"] or expected["weights"] != measured.get("weights")
            or expected.get("discount") != measured.get("discount") or expected["score"] != measured.get("score")
            or expected["adjusted"] != scores.get("fundamental")):
        return None
    details = verified_details(data.get("statements"), code=code, as_of=day,
                               roe=roe, previous=prior, fscore=fscore)
    return {
        "period": period, "deadline": PointInTimeCalendar.get_quarterly_deadline(year, q),
        "roe": roe, "previous": prior, "fscore": fscore, "details": details, "components": expected,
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

    from core.quarterly_quality import cache_rows

    values = {}
    for month, value in cache_rows(records, fscore=fscore):
        publication = date.fromisoformat(f"{month}-01")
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
        reasons.append(MARKET_PAUSE)
    if not entry_measured or not valid_prices:
        reasons.append("無法確認有效的進場、停損與目標價")
    if not _positive(net_rr) or net_rr < 1.5:
        reasons.append("扣除成本後報酬風險比未達 1.5")
    if not circuit_breaker and (not _positive(risk_multiplier) or not _positive(net_risk_pct)):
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
    if raw.get("market_pause") is not None:
        return True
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
                "staged_ladder", "rr_ratio", "rr_limit", "rr_market", "dynamic_trailing_stop", "cvar_scale"):
        if hasattr(card, key):
            setattr(card, key, None)
    raw = card.raw_data = getattr(card, "raw_data", None) or {}
    for key in ("staged_entry", "staged_ladder", "staged_exit", "staged_exit_str",
                "take_profit_1", "take_profit_2", "dual_tp_str", "trailing_stop",
                "entry_status_hint", "entry_zone_desc", "invalidation_rules", "sl_basis", "support_grade",
                "portfolio_weight_pct", "bl_weight_raw_pct", "cvar_scale"):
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


def last_closed_session():
    from core.market_time import market_now
    from core.signal_lifecycle import SignalLifecycleEngine

    return SignalLifecycleEngine.last_closed_session(market_now())


def scan_rejection(card, as_of, *, code=None):
    """Validate a TW long before it can cross a scan, log or paper boundary.

    A positive result from an older engine is insufficient. Reprice the upper
    limit under the *same* slippage assumption and check both risk caps.
    """
    from core.signals import MarketRegime, MarketType
    from core.tick_mesh import is_valid_tick_price, tw_tick_flags
    from core.trading_friction import TradingFrictionEngine

    if card is None or not isinstance(getattr(card, "raw_data", None), dict):
        return "缺少決策資料"
    raw = card.raw_data
    plan = raw.get("plan")
    if entry_blocked(card) or not isinstance(plan, dict) or raw.get("plan_status") != "ACTIVE":
        return "未取得有效進場許可"
    if raw.get("data_date") != as_of or plan.get("as_of") != as_of or plan.get("last_closed_session") != as_of or not as_of:
        return "行情或風控日期與最近收盤日不符"
    parts = str(card.symbol).split()
    if not parts or (code is not None and parts[0] != code) or raw.get("board") not in (".TW", ".TWO"):
        return "無法核對標的與掛牌市場"
    ticker = parts[0]
    flags = tw_tick_flags(ticker)
    if (card.market != MarketType.TW_STOCK or card.direction != SignalDirection.LONG or flags["is_etf"]
            or card.regime not in (MarketRegime.BULL, MarketRegime.BEAR, MarketRegime.RANGE, MarketRegime.HIGH_VOL)):
        return "未取得明確的台股個股多方計畫"
    if not _positive(card.confidence) or not 75 <= card.confidence <= 100 or not _positive(raw.get("atr")):
        return "研究分數或波動資料未達要求"
    if not isinstance(card.entry_range, (list, tuple)) or len(card.entry_range) != 2:
        return "進場區間缺失"
    low, high = card.entry_range
    stop, target = card.stop_loss, card.take_profit
    prices = (low, high, stop, target, card.price)
    if (not all(_positive(v) and is_valid_tick_price(v, **flags) for v in prices)
            or not (stop < low <= high < target and stop < card.price < target)):
        return "價位順序或跳動單位不符"
    slip = plan.get("exit_slippage_ticks")
    if (type(slip) not in (int, float) or not math.isfinite(slip) or slip < 0
            or not all(_positive(v) and v >= 1.5 for v in (card.rr_ratio, card.rr_limit, plan.get("net_rr_at_limit")))):
        return "淨報酬風險比或滑價假設不足"
    costs = TradingFrictionEngine.calculate_net_rr(
        entry_price=high, stop_loss=stop, take_profit=target, code=ticker,
        slippage_ticks_entry=.5, slippage_ticks_exit=slip,
    )
    if not _positive(costs.net_rr) or costs.net_rr < 1.5 or not math.isclose(costs.net_rr, plan["net_rr_at_limit"]):
        return "區間上緣扣除稅費與滑價後的報酬風險比未通過複核"
    weight, risk = plan["max_allocation_pct"], plan["account_risk_pct"]
    if (not _positive(costs.net_risk) or risk > 1 or weight > 100 * MAX_SINGLE_POSITION_PCT
            or weight * costs.net_risk / high > risk + 1e-9):
        return "資金比重或風險預算超限"
    return None


def withhold_scan_entry(card, reason):
    """Carry a downstream refusal through nested plans and the public verdict."""
    if not isinstance(getattr(card, "raw_data", None), dict):
        card.raw_data = {}
    raw = card.raw_data
    if not entry_blocked(card) or raw.get("plan_status") not in ("ON-HOLD", "DEFENSIVE", "VOID_CANCELLED", "BLOCKED"):
        raw["plan_status"] = "BLOCKED"
        raw["masked_notice"] = reason
        card.action = "觀望"
        card.verdict = reason
    plan = raw.get("plan")
    if isinstance(plan, dict):
        plan["status"] = raw["plan_status"]
        if not isinstance(plan.get("reasons"), list):
            plan["reasons"] = []
        if reason and reason not in plan["reasons"] and not raw.get("execution_masked"):
            plan["reasons"].append(reason)
        plan.pop("net_rr_at_limit", None)
    else:
        raw.pop("plan", None)
    return mask_execution(card)
