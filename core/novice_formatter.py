"""Plain-language research cards shared by the CLI and the saved dashboard."""
from typing import Dict, Any
import math
import re

EMOJI_REGEX = re.compile(
    r'[\U00010000-\U0010ffff]|[\u2600-\u27bf]|[\u2300-\u23ff]|[\u2b50-\u2b55]|[\ufe00-\ufe0f]|[\u200d]'
)

def strip_emoji(val: str) -> str:
    """清除字串中的所有 Emoji 與特殊裝飾符號"""
    if not isinstance(val, str):
        return val
    cleaned = EMOJI_REGEX.sub('', val)
    cleaned = cleaned.replace('\u2605', '').replace('●', '·').replace('\u2794', '->')
    cleaned = re.sub(r'[ \t]+', ' ', cleaned).strip()
    return cleaned


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


class NoviceViewFormatter:
    """Summarize only supplied measurements. Keep the dashboard's original key names."""

    @staticmethod
    def extract_novice_data(card) -> Dict[str, Any]:
        from core.decision_policy import entry_blocked
        from types import SimpleNamespace

        fields = card if isinstance(card, dict) else vars(card)
        raw = fields.get("raw_data") or {}
        plan = raw.get("plan") or {}
        evidence = raw.get("evidence") or {}
        symbol = strip_emoji(fields.get("symbol") or "")
        price = fields.get("price")
        status = raw.get("plan_status") or fields.get("plan_status") or ""
        action = fields.get("action") or ""
        regulatory = (raw.get("regulatory_risk") or {}).get("status")
        blocked = (entry_blocked(SimpleNamespace(raw_data=raw, plan_status=status))
                   or regulatory in ("DISPOSITION", "DATA_UNAVAILABLE", "WARNING")
                   or any(x in action.upper() for x in ("觀望", "失效", "作廢", "HOLD", "NEUTRAL")))
        zone, stop, target = (fields.get(k) for k in ("entry_range", "stop_loss", "take_profit"))
        enabled = bool(
            not blocked and isinstance(zone, (list, tuple)) and len(zone) == 2
            and all(_positive(x) for x in (*zone, price, stop, target))
            and (stop < zone[0] <= zone[1] < target or target < zone[0] <= zone[1] < stop)
        )
        from core.regime_sizing_engine import pause_explanation, verified_pause
        pause = pause_explanation(verified_pause(raw))
        reasons = plan.get("reasons") or []
        headline = "、".join(reasons) or (fields.get("verdict") if enabled else None)
        headline = headline or ("可查看模擬情境" if enabled else "目前資料不足或未通過風險檢查")
        if not reasons and regulatory == "DISPOSITION":
            headline = "處置期間不建立新的模擬部位"
        if not reasons and regulatory == "DATA_UNAVAILABLE":
            headline = "無法確認注意與處置清單，暫停新增模擬部位"
        coverage = evidence.get("chip_coverage_pct")
        chips = (f"籌碼模型的資料覆蓋率 {coverage:g}%。"
                 if isinstance(coverage, (int, float)) else "籌碼資料覆蓋率未知。")
        chips += "分點成交無法辨識帳戶持股或交易意圖。"
        fair = raw.get("fair_price")
        valuation = raw.get("valuation_reason") or "缺少可比較的估值資料"
        if _positive(fair) and _positive(price):
            multiples = raw.get("pe_range")
            method = (f"按年化 EPS 與 {multiples[0]:g} 至 {multiples[1]:g} 倍本益比試算，"
                      if isinstance(multiples, (list, tuple)) and len(multiples) == 2
                      and all(_positive(n) for n in multiples) else "")
            valuation = f"{method}情境估值 {fair:,.2f}，相對估值的安全邊際 {(1-price/fair):+.1%}。"
        entry = f"{zone[0]:,.2f} 至 {zone[1]:,.2f}" if enabled else "未提供"
        warnings = raw.get("invalidation_rules") if enabled else reasons
        target1 = raw.get("take_profit_1")
        target1 = target1 if enabled and _positive(target1) else None
        return {
            "symbol": symbol, "price": price if _positive(price) else None,
            "date": raw.get("data_date"), "observed_weight": evidence.get("observed_weight"),
            "market_pause": pause,
            "headline": strip_emoji(headline), "badge": "模擬情境" if enabled else "觀望",
            "badge_color": "green" if enabled else "gray", "entry_allowed": enabled,
            "chips_truth": chips, "entry_range_str": entry,
            "entry_advice": f"模擬進場區間 {entry}" if enabled else "觀望，新增部位預算 0%。",
            "stop_loss_str": f"{stop:,.2f}" if enabled else "未提供",
            "stop_loss_advice": f"模擬停損 {stop:,.2f}，跳空時可能無法按此價成交。" if enabled else "未提供",
            "exit_step1": f"模擬目標 {target:,.2f}" if enabled else "未提供",
            "exit_step2": f"第一階段參考價 {target1:,.2f}" if target1 else "未提供",
            "exit_step3": strip_emoji(raw.get("trailing_stop") or "未提供") if enabled else "未提供",
            "target1_px": target1, "target2_px": target if enabled else None,
            "warning_rules": [strip_emoji(w) for w in (warnings or [])],
            "val_insight": strip_emoji(valuation),
        }

    @classmethod
    def format_cli_novice_card(cls, card) -> str:
        data = cls.extract_novice_data(card)
        close = f"{data['price']:,.2f}" if data["price"] is not None else "未提供"
        lines = [
            "=" * 68,
            f"  {data['symbol']}  •  {data['date'] or '日期未提供'}  •  參考價 {close}",
            f"【{data['badge']}】{data['headline']}",
        ]
        if data["market_pause"]:
            lines.append(data["market_pause"])
        if data["observed_weight"] is not None:
            lines.append(f"加權分數涵蓋原定指標權重的 {data['observed_weight']:.1%}，未估計勝率。")
        lines.extend([data["val_insight"], data["chips_truth"], data["entry_advice"]])
        if data["entry_allowed"]:
            lines.extend([data["stop_loss_advice"], data["exit_step1"]])
            lines.extend(f"  • {w}" for w in data["warning_rules"][:3])
        return "\n".join([*lines, "=" * 68])
