"""
Markdown / Telegram 報告生成
==============================
產生 Telegram MarkdownV2 格式的每日策略報告。
"""

import os
import pandas as pd
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Tuple


def _escape_md(text: str) -> str:
    """Escape Markdown 特殊字元 (Telegram MarkdownV2)"""
    escape_chars = r"_*[]()~`>#+-=|{}.!"
    return "".join(f"\\{c}" if c in escape_chars else c for c in str(text))


def build_telegram_report(
    all_signals: List,
    regime_ctx: Dict,
    regime_params: Dict,
    blocked: Optional[List] = None,
    filters: Optional[Dict] = None,
) -> str:
    """
    建立 Telegram 格式的策略報告

    Args:
        all_signals: [[sid, name, score, sig_dict, industry], ...]
        regime_ctx: 大盤環境資訊
        regime_params: 環境參數
        blocked: 產業集中度阻擋列表
        filters: 過濾條件 (可選)

    Returns:
        Markdown 格式的訊息字串
    """
    filters = filters or {"periods": {"short", "mid", "long"}}
    regime_label = {
        "bull": "[BULL] 多頭",
        "sideway": "[SIDE] 震盪",
        "bear": "[BEAR] 空頭",
    }.get(regime_ctx.get("regime"), "[SIDE] 震盪")

    lines = [
        f"*[CHART] 台股全市場策略訊號* \\| 大盤: {regime_label}",
    ]
    if not regime_params.get("allow_short_buy", True):
        lines.append("[WARN] 空頭環境，今日短線買方訊號全數抑制")
    lines.append("----------------------------")

    label_map = {
        "short": ("短期買", "短期賣"),
        "mid": ("中期買", "中期賣"),
        "long": ("長期買", "長期賣"),
    }

    for sid, name, score, sig, industry in all_signals:
        active = {p for p in ["short", "mid", "long"] if sig[p] != 0}
        if not (active & filters.get("periods", {"short", "mid", "long"})):
            continue

        safe_name = _escape_md(f"{name}({sid})")
        conf_eff = sig.get("conf_effective", sig.get("conf", 0))
        lines.append(f"*{safe_name}*")
        lines.append(f"基本面: {score}分 | 信心: {sig['conf']}% (調整後: {conf_eff}%)")

        if sig.get("valuation_detail"):
            vd = sig["valuation_detail"]
            if vd.get("basis") == "pb":
                lines.append(f"估值(PB): 百分位 {vd.get('pb_pct')}%")
            else:
                lines.append(f"估值(PE): 百分位 {vd.get('pct')}%")

        if sig.get("price_range_note"):
            lines.append(_escape_md(sig["price_range_note"]))
        if sig.get("weekly_trend") and sig["weekly_trend"] != "neutral":
            lines.append(f"週線: {_escape_md(sig['weekly_trend'])}")
        if sig.get("concentration_warning"):
            lines.append(_escape_md(sig["concentration_warning"]))

        for period, (buy_label, sell_label) in label_map.items():
            if period not in filters.get("periods", {"short", "mid", "long"}):
                continue
            if sig[period] > 0:
                lines.append(f">> {buy_label} ({_escape_md(sig.get('tech_reason', ''))})")
            elif sig[period] < 0:
                lines.append(f">> {sell_label} ({_escape_md(sig.get('tech_reason', ''))})")

        if sig.get("fund_reasons"):
            reason_txt = _escape_md("; ".join(sig["fund_reasons"][:3]))
            lines.append(f"依據: {reason_txt}")
        lines.append("")

    return "\n".join(lines)


def build_telegram_quick(regime_label: str, signal_count: int, high_conf_count: int,
                         blocked_count: int, top_signals: List[Tuple]) -> str:
    """
    Telegram 快速版摘要

    Args:
        regime_label: 大盤標籤
        signal_count: 總訊號數
        high_conf_count: 高信心訊號數
        blocked_count: 風控阻擋數
        top_signals: Top 3 [(sid, name, period_label, conf), ...]

    Returns:
        Telegram ready string
    """
    lines = [
        " 台股每日策略報告",
        f"大盤: {regime_label}",
        f"訊號數: {signal_count}",
        f"高信心: {high_conf_count}",
        f"風控阻擋: {blocked_count}",
        "",
    ]
    if top_signals:
        lines.append("Top 信號:")
        for i, (sid, name, label, conf) in enumerate(top_signals[:3], 1):
            safe = _escape_md(f"{sid} {name}")
            lines.append(f"{i}. {safe} | {label} | 信心 {conf}")
    return "\n".join(lines)


def build_full_markdown_report(
    date: str,
    regime_label: str,
    signal_count: int,
    blocked_count: int,
    top_5: pd.DataFrame,
    watchlist: pd.DataFrame,
    risk_alerts: List[str],
    ai_summary: Optional[str] = None,
    signals_df: Optional[pd.DataFrame] = None,
) -> str:
    """建立完整的 Markdown 報告"""
    lines = [
        f"# 台股每日策略報告 — {date}",
        "",
        f"## 大盤環境",
        f"- Regime: {regime_label}",
        "",
        f"## 訊號總覽",
        f"- 總訊號數: {signal_count}",
        f"- 風控阻擋: {blocked_count}",
        "",
    ]

    def _dir_label(row):
        # short 欄位值編碼方向：1=做多, -1=放空（與 scan_market/CSV 一致）
        short = row.get("short", 0)
        return "做多" if short == 1 else ("放空" if short == -1 else "-")

    if top_5 is not None and not top_5.empty:
        lines.append("## Top 5 高信心訊號")
        for _, row in top_5.head(5).iterrows():
            sid = row.get("stock_id", "")
            name = row.get("stock_name", row.get("name", ""))
            conf = row.get("confidence_effective", "N/A")
            lines.append(f"- **{sid} {name}** | {_dir_label(row)} | 信心 {conf}%")
        lines.append("")

    # 完整訊號清單（若提供全量資料，供與 CSV 落盤內容比對）
    if signals_df is not None and not signals_df.empty:
        # 若訊號資料含 valuation_position，額外顯示估值定位欄位
        has_val = "valuation_position" in signals_df.columns
        header = "| 代號 | 名稱 | 方向 | short | mid | long | 信心 | 估值 | 產業 |" if has_val else \
            "| 代號 | 名稱 | 方向 | short | mid | long | 信心 | 產業 |"
        sep = "|------|------|------|-------|-----|------|------|------|------|" if has_val else \
            "|------|------|------|-------|-----|------|------|------|"
        lines.append("## 完整訊號清單")
        lines.append("")
        lines.append(header)
        lines.append(sep)
        for _, row in signals_df.iterrows():
            sid = row.get("stock_id", "")
            name = row.get("stock_name", "")
            conf = row.get("confidence_effective", "")
            ind = row.get("industry", "")
            if has_val:
                val = row.get("valuation_position", "")
                lines.append(
                    f"| {sid} | {name} | {_dir_label(row)} | {row.get('short','')} | "
                    f"{row.get('mid','')} | {row.get('long','')} | {conf} | {val} | {ind} |"
                )
            else:
                lines.append(
                    f"| {sid} | {name} | {_dir_label(row)} | {row.get('short','')} | "
                    f"{row.get('mid','')} | {row.get('long','')} | {conf} | {ind} |"
                )
        lines.append("")

    if risk_alerts:
        lines.append("## 風控警示")
        for alert in risk_alerts:
            lines.append(f"- {alert}")
        lines.append("")

    if ai_summary:
        lines.append("## AI 投研摘要")
        lines.append(ai_summary)

    return "\n".join(lines)