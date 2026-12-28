"""Dated funnel evidence for both empty and populated screens.

Persist only controlled reasons and measured inputs. Provider errors can
include URLs or machine paths and belong in the local logs.
"""
from datetime import date
import math
import re


FACTORS = (
    ("趨勢", "Trend", 30),
    ("成交量", "Volume", 25),
    ("相對大盤", "Relative strength", 20),
    ("營收年增", "Revenue growth", 20),
    ("法人買賣超", "Institutional flow", 15),
)
POSSIBLE = sum(f[2] for f in FACTORS)
MOMENTUM_MIN = 40.0
_REASONS = {
    "同日報價或掛牌市場衝突": "Conflicting prices or listing venues",
    "缺少有效報價": "Missing quote",
    "缺少同日有效報價": "Missing same-day quote",
    "低於最低股價": "Price below minimum",
    "成交股數單位未核實": "Unverified volume units",
    "股數不足且缺少實際成交額": "Low volume and missing traded value",
    "流動性未達門檻": "Below liquidity threshold",
    "缺少指定期別的 EPS": "EPS unavailable for the required period",
    "指定期別的 EPS 不為正": "EPS was zero or negative",
    "上市櫃別不明": "Listing venue unverified",
    "未進入量價評估名單": "Outside the price and volume shortlist",
    "量價證據不足": "Price or volume history could not be verified",
    "收盤低於 20 日均線，未入選低基期觀察": "Below the 20-day average and outside the reversal watchlist",
    "動能分數未達門檻": "Below the momentum threshold",
    "未進入動能排名": "Outside the momentum shortlist",
    "超過深度分析名額": "Outside the detailed analysis limit",
    "未進入最終排名": "Outside the final ranking",
    "決策資料不可用": "Decision inputs could not be verified",
}


def _number(value):
    return type(value) in (float, int) and -1e15 < value < 1e15 and math.isfinite(value)


def factor_totals(points):
    measured = score = 0
    for value, (_, _, limit) in zip(points, FACTORS, strict=True):
        if value is not None:
            if not _number(value) or not 0 <= value <= limit:
                raise ValueError("INVALID_FACTOR_POINTS")
            measured += limit
            score += value
    return round(score * 100 / POSSIBLE, 1), measured


def _reason(text):
    if text in _REASONS:
        return text
    if text.startswith("缺少 ") and text.endswith(" EPS"):
        return "缺少指定期別的 EPS"
    if text.endswith("EPS 不為正"):
        return "指定期別的 EPS 不為正"
    if text.startswith("量價證據不足"):
        return "量價證據不足"
    if text.startswith("收盤 "):
        return "收盤低於 20 日均線，未入選低基期觀察"
    if text.startswith("動能 "):
        return "動能分數未達門檻"
    return "決策資料不可用"


def excluded_evidence(quotes, exclusions, requested):
    out = {}
    for code in requested or sorted(exclusions):
        if code not in exclusions or not re.fullmatch(r"[1-8][0-9]{3}", code):
            continue
        item = quotes.get(code)
        row = {"reason": _reason(exclusions[code])}
        if item and item.factor_points:
            row.update(close=item.close, ma20=item.ma20, ma60=item.ma60, points=list(item.factor_points),
                       volume_ratio=item.vol_ratio_5d, relative=item.rs_5d, revenue_yoy=item.rev_yoy,
                       revenue_month=item.revenue_month, net_lots=item.inst_5d_lots)
        if item and item.eps_basis in ("ytd", "annualized") and _number(item.eps_latest):
            row.update(eps=item.eps_latest, period=item.eps_period, basis=item.eps_basis)
        out[code] = row
    return out


def review_for(results):
    return {
        "as_of": results["as_of"],
        "requested": results["requested"],
        "counts": [results[f"tier{i}_total"] for i in range(1, 5)],
        "excluded": results["excluded_evidence"],
        "warning_count": len(results["warnings"]),
        "minimum": results["momentum_min"],
    }


def validate(review, rows):
    """Reject mismatched snapshots before using them in HTML or an API date."""
    if not isinstance(review, dict) or date.fromisoformat(review["as_of"]).isoformat() != review["as_of"]:
        raise ValueError("INVALID_SCAN_DATE")
    counts = review["counts"]
    if (not isinstance(counts, list) or len(counts) != 4
            or not all(type(n) is int and 0 <= n <= 9999 for n in counts)
            or counts != sorted(counts, reverse=True) or not counts[0] or counts[-1] != len(rows)
            or any(row.get("data_date") != review["as_of"] for row in rows)
            or type(review["warning_count"]) is not int or review["warning_count"] < 0
            or not _number(review["minimum"]) or not 0 < review["minimum"] <= 100):
        raise ValueError("INVALID_SCAN_TOTALS")
    asked, excluded = review["requested"], review["excluded"]
    picked = {str(row["code"]) for row in rows}
    if (not isinstance(excluded, dict) or picked.intersection(excluded)
            or any(not re.fullmatch(r"[1-8][0-9]{3}", code) for code in picked.union(excluded))
            or (asked is not None and (not isinstance(asked, list) or counts[0] > len(asked)
                or len(asked) != len(set(asked)) or set(asked) != picked.union(excluded)))):
        raise ValueError("INVALID_SCAN_SCOPE")
    for row in excluded.values():
        if not isinstance(row, dict) or row["reason"] not in _REASONS:
            raise ValueError("INVALID_EXCLUSION")
        if "points" in row:
            points = row["points"]
            if (not isinstance(points, list) or factor_totals(points)[1] < 55
                    or points[0] is None or points[1] is None
                    or not all(_number(row[k]) and row[k] > 0 for k in ("ma20", "ma60", "close"))):
                raise ValueError("INVALID_SCAN_METRICS")
            if (not _number(row["volume_ratio"]) or row["volume_ratio"] <= 0
                    or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", row["revenue_month"])
                    or any((points[i] is None) != (row[k] is None) or (row[k] is not None and not _number(row[k]))
                           for i, k in enumerate(("relative", "revenue_yoy", "net_lots"), 2))):
                raise ValueError("INVALID_FACTOR_OBSERVATIONS")
        if "eps" in row and (not _number(row["eps"]) or row["basis"] not in ("ytd", "annualized")
                             or not re.fullmatch(r"[0-9]{4}Q[1-4]", row["period"])):
            raise ValueError("INVALID_SCAN_EPS")
    return review


def render(review, lang, portable, selection_html=""):
    """Render the same facts on the loopback server and in a standalone report."""
    from html import escape

    def t(zh, en):
        return en if lang == "en" else zh

    def ticker(code):
        if portable:
            return code
        return f'<a href="/terminal?symbol={code}&amp;lang={lang}">{code}</a>'

    labels = [t("有效報價", "Quotes"), t("流動性與獲利", "Liquidity & EPS"),
              t("動能與觀察", "Shortlist"), t("決策卡", "Cards")]
    asked, excluded = review["requested"], review["excluded"]
    scope = (t("指定代號", "Requested") + " · " + ", ".join(asked[:8])
             + (f" +{len(asked) - 8}" if len(asked) > 8 else "")) if asked else t("可核對的普通股", "Available shares")
    output = [f'<div class="scope"><time>{review["as_of"]}</time><span>{escape(scope)}</span></div>',
              '<ol class="stages">']
    for label, count in zip(labels, review["counts"], strict=True):
        output.append(f"<li>{label}<b>{count:,}</b></li>")
    output.append("</ol>")
    if review["warning_count"]:
        n = review["warning_count"]
        output.append(f'<p class="warning">{t(f"有 {n} 項資料警告，請查看掃描紀錄。", f"Check the run log for {n} data warnings.")}</p>')
    output.append(selection_html)
    if not excluded:
        return "".join(output)

    output.append(f'<h2>{t("未入選原因", "Why symbols were excluded")} · {len(excluded):,}</h2>')
    minimum = review["minimum"]
    if any("points" in row for row in excluded.values()):
        rule = t(f"一般動能條件要求收盤不低於 20 日均線，分數至少 {minimum:g} 分。低基期觀察另行篩選。",
                 f"The regular screen requires a close at or above the 20-day average and a score of at least {minimum:g}. Reversal candidates are screened separately.")
        output.append(f'<p>{rule}</p>')
    for i, (code, item) in enumerate(excluded.items()):
        reason = item["reason"] if lang != "en" else _REASONS[item["reason"]]
        if i == 6:
            output.append(f'<details><summary>{t("其餘未入選標的", "More exclusions")} · {len(excluded) - i:,}</summary>')
        output.append(f'<article><h3>{ticker(code)} <span>{reason}</span></h3>')
        facts = []
        if "eps" in item:
            kind = t("累計", "YTD") if item["basis"] == "ytd" else t("年化估算", "Annualized estimate")
            facts.append((f'{item["period"]} {kind} EPS', item["eps"]))
        if "points" in item:
            facts.extend([(t("收盤", "Close"), item["close"]), ("MA20", item["ma20"]), ("MA60", item["ma60"])])
        if facts:
            output.append('<dl class="facts">' + "".join(
                f"<div><dt>{label}</dt><dd>NT${amount:,.2f}</dd></div>" for label, amount in facts) + '</dl>')
        if "points" in item:
            score, measured = factor_totals(item["points"])
            passed = t("通過分數門檻", "Score threshold met") if score >= minimum else t("低於分數門檻", "Below score threshold")
            output.append(f'<div class="score">{t("動能分數", "Momentum")} <b>{score:.1f} / 100</b> <span>{passed}</span></div>')
            output.append('<dl class="factors">')
            relative, sales, lots = item["relative"], item["revenue_yoy"], item["net_lots"]
            observations = (
                t("收盤 ≥ MA20", "Close ≥ MA20") if item["close"] >= item["ma20"] else t("收盤 < MA20", "Close < MA20"),
                f'{item["volume_ratio"]:.2f}× ' + t("前五日均量", "prior 5D mean"),
                "" if relative is None else f'{relative:+.2f} ' + t("百分點 · 5 日", "pp · 5D"),
                "" if sales is None else f'{sales:+.2f}% · {item["revenue_month"]}',
                "" if lots is None else f'{lots:+,.3f} ' + t("張 · 5 日", "lots · 5D"),
            )
            for value, (zh, en, limit), raw in zip(item["points"], FACTORS, observations, strict=True):
                text = t("缺資料", "Missing") if value is None else f"{value:.1f} / {limit}"
                meter = "" if value is None else f'<meter aria-label="{t(zh, en)}" min="0" max="{limit}" value="{value}"></meter>'
                output.append(f'<div><dt>{t(zh, en)}</dt><dd>{text}{meter}<small>{escape(raw)}</small></dd></div>')
            output.append('</dl>')
            note = t(f"可核對的項目占 {measured}/{POSSIBLE} 分。缺資料不加分。各項加總後除以 {POSSIBLE}，再換算成百分制。",
                     f"Observed inputs cover {measured}/{POSSIBLE} points. Missing inputs add no points. The score is the sum divided by {POSSIBLE} and scaled to 100.")
            output.append(f'<small>{note}</small>')
        output.append('</article>')
    if len(excluded) > 6:
        output.append('</details>')
    return "".join(output)

STYLE = """
* { box-sizing:border-box }
:root {color-scheme:dark}
a:focus-visible, summary:focus-visible, section:focus-visible {outline:2px solid #ffc36b;outline-offset:5px}
nav {align-items:center;justify-content:flex-start;border-bottom:1px solid #243746;padding-bottom:20px;font-size:14px}
nav strong {font-size:18px;margin-right:auto}
h2 {font-size:21px;line-height:1.4;margin:32px 0 4px}
p {margin:8px 0 16px}
.scope, .facts, .score {display:flex;gap:12px;align-items:baseline;flex-wrap:wrap}
.scope {margin:28px 0 12px;justify-content:space-between;line-height:1.2;font-size:14px}
.scope time, .stages b, h3, .facts dd, .score b, .factors dd {font-variant-numeric:tabular-nums}
.scope time {font-weight:700;color:#9be4d7}
.stages,.factors {display:grid;list-style:none;margin:0;padding:0;grid-template-columns:repeat(4,minmax(0,1fr))}
.stages {border:1px solid #2d455a;border-radius:10px;overflow:hidden;gap:1px;background:#2d455a}
.stages li {padding:14px 18px;background:#101f30;color:#b3c9da;font-size:14px}
.stages b {display:block;font-size:26px;color:#f8fbfe;line-height:1.3}
.stages li:last-child b,.score b,.warning {color:#ffcb7c}
article {border-top:1px solid #2a4155;padding:20px 0}
h3 {margin:0;font-size:21px}
h3 span {display:inline-block;font-weight:500;font-size:16px;margin-inline-start:12px;color:#dae8ef}
.facts {display:grid;grid-template-columns:repeat(4,minmax(0,1fr));margin:16px 0 0}
dt {font-size:13px;color:#aec5d8} dd {margin:3px 0 0}
.score {margin:20px 0 12px;font-size:14px;color:#cbddea}
.score b {font-size:20px}
.factors {grid-template-columns:repeat(5,minmax(0,1fr));gap:18px;font-size:15px;margin-bottom:14px}
.factors small {line-height:1.35;font-size:12px;overflow-wrap:anywhere}
meter {display:block;width:100%;height:12px;margin-top:4px;background:none}
meter::-webkit-meter-bar {background:#273d51;border:0}
meter::-webkit-meter-optimum-value {background:#70dccc}
summary {color:#9be4d7;cursor:pointer;padding:12px 0}
pre {white-space:pre-wrap;background:#102036;padding:14px;border-radius:7px;overflow-wrap:anywhere}
@media(max-width:680px) {
  nav strong {width:100%}
  body nav {gap:10px 14px}
  .stages,.facts,.factors {grid-template-columns:1fr 1fr;gap:12px}
  .stages {gap:1px}
  .stages li {padding:11px}
  h3 span {display:block;margin:6px 0 0}
  .facts dd {font-size:14px}
  .score {gap:4px 10px}
}
@media(max-width:530px) {
  thead {position:absolute;clip-path:inset(100%);width:1px;height:1px;overflow:hidden}
  table,tbody {display:block}
  tbody tr {display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;
            align-items:baseline;padding:12px 0;border-bottom:1px solid #293d52}
  tbody td {padding:0;border:0;white-space:normal;overflow-wrap:anywhere}
  tbody td:first-child {font-size:18px}
  tbody td:nth-child(4) {grid-area:1/2;text-align:right;color:#ffcb7c}
  tbody td:nth-child(2),tbody td:nth-child(4) {font-size:14px}
  tbody td:nth-child(3)::before {content:"NT$"}
}
@media print {
  :root {color-scheme:light}
  body, .stages, .stages li, th {background:white}
  body * {color:#111!important}
  nav a,section:empty {display:none}
  article,.stages {break-inside:avoid}
}
"""
