"""Reproducible Taiwan portfolio risk review. Neither fetch data nor submit orders."""
from __future__ import annotations

import json
import math
from decimal import Decimal
from statistics import covariance, stdev

from core.factor_risk_model import FactorRiskEngine
from core.market_beta import directional_beta, finite, fit_returns
from core.risk_inputs import INDEX, panel, weights

ANNUAL = math.sqrt(252)


def _series(dates, portfolio, index, constituents):
    value = market = peak = 100.
    rows = [{
        "date": dates[0], "portfolio": value, "taiex": market, "drawdown_pct": 0.,
        "portfolio_return_pct": None, "taiex_return_pct": None, "returns_pct": {},
    }]
    for i, (day, change, market_ret) in enumerate(zip(dates[1:], portfolio, index, strict=True)):
        value *= 1 + change
        market *= 1 + market_ret
        peak = max(value, peak)
        rows.append({
            "date": day, "portfolio": value, "taiex": market,
            "drawdown_pct": (value / peak - 1) * 100,
            "portfolio_return_pct": change * 100, "taiex_return_pct": market_ret * 100,
            "returns_pct": {code: values[i] * 100 for code, values in constituents.items() if code != INDEX},
        })
    return rows


def _sensitivity(returns, market):
    fit = fit_returns(returns, market)
    down, down_status, down_n = directional_beta(returns, market, downside=True)
    up, up_status, up_n = directional_beta(returns, market, downside=False)
    return {
        "annual_volatility_pct": 100 * ANNUAL * stdev(returns),
        "beta": fit.beta, "r_squared": fit.r_squared, "beta_se": fit.beta_se,
        "down_beta": down, "down_status": down_status, "down_count": down_n,
        "up_beta": up, "up_status": up_status, "up_count": up_n,
        "daily_intercept_pct": 100 * fit.intercept, "daily_residual_variance": fit.residual_variance,
    }


def _overlays(exposure, index):
    """Three mutually exclusive short-only scenarios using index points as a proxy."""
    result = []
    for contract, point_value in (("TXF", 200), ("MTX", 50), ("TMF", 10)):
        notional = Decimal(str(index)) * point_value
        count = int(Decimal(str(max(0., exposure))) // notional)
        result.append({
            "contract": contract, "twd_per_point": point_value,
            "unit_notional_twd": float(notional), "short_contracts": count,
            "remaining_exposure_twd": float(Decimal(str(exposure)) - count * notional),
        })
    return result


def _style(holdings):
    missing = {row["code"]: [k for k in ("adv20_shares", "roe_pct") if row[k] is None] for row in holdings}
    if any(missing.values()):
        return {"status": "DATA_UNAVAILABLE", "missing": {k: v for k, v in missing.items() if v}}
    assets = []
    for row in holdings:
        style = FactorRiskEngine.compute_asset_factor_exposures(
            beta=row["beta"], momentum_return_pct=row["momentum20_pct"],
            volatility_ann_pct=row["annual_volatility_pct"], adv_shares=row["adv20_shares"],
            roe_pct=row["roe_pct"],
        )
        assets.append({"symbol": row["code"], "weight": row["weight"], "exposures": style,
                       "specific_var": row["daily_residual_variance"]})
    result = FactorRiskEngine.decompose_portfolio_risk(assets)
    return {
        "status": "SCENARIO", "covariance": "DEFAULT_FACTOR_COV",
        "specific_variance": "SINGLE_INDEX_RESIDUAL", "portfolio_exposures": result["portfolio_factor_exposures"],
        "annual_volatility_pct": result["total_portfolio_vol_ann_pct"],
        "style_share_pct": result["factor_risk_pct"], "specific_share_pct": result["specific_risk_pct"],
    }


def review(instructions: str, *, capital=1_000_000, source="local", days=60, as_of=None, prices_dir=None):
    allocations = weights(instructions)
    if not finite(capital) or capital <= 0 or capital > 2**53 - 1:
        raise ValueError("INVALID_CAPITAL")
    inputs = panel(allocations, source=source, days=days, as_of=as_of, prices_dir=prices_dir)
    returns, market = inputs.returns, inputs.returns[INDEX]
    portfolio = [math.fsum(w * returns[k][t] for k, w in allocations.items()) for t in range(days)]
    sd = stdev(portfolio)
    stats = _sensitivity(portfolio, market)
    holdings, groups = [], {}
    for code, weight in allocations.items():
        asset = returns[code]
        cov = covariance(asset, portfolio)
        row = {
            **inputs.instruments[code], **_sensitivity(asset, market),
            "weight": weight, "capital_twd": capital * weight,
            "return_pct": 100 * (math.prod(1 + r for r in asset) - 1),
            "risk_contribution_pp": 100 * ANNUAL * weight * cov / sd if sd else None,
            "variance_share_pct": 100 * weight * cov / sd**2 if sd else None,
        }
        holdings.append(row)
        sector = row["sector"]
        if sector:
            group = groups.setdefault(sector, {"sector": sector, "codes": [], "weight": 0.})
            group["codes"].append(code)
            group["weight"] += weight

    series = _series(inputs.dates, portfolio, market, returns)
    worst = min(series[1:], key=lambda day: day["portfolio_return_pct"])
    trough = min(series, key=lambda day: day["drawdown_pct"])
    exposure = capital * stats["beta"]
    if not finite(exposure):
        raise ValueError("INVALID_EXPOSURE")
    bottom = sorted(portfolio)[:math.ceil(days / 20)]
    result = {
        "status": "OK", "source": inputs.source, "start": series[0]["date"], "end": series[-1]["date"],
        "sessions": days, "requested_as_of": as_of, "last_observations": inputs.latest,
        "capital_twd": capital, "cash_weight": max(0., 1. - math.fsum(allocations.values())),
        "basis": "RAW_CLOSE_FIXED_DAILY_WEIGHTS_ZERO_CASH_RETURN_BEFORE_COSTS",
        "benchmark": INDEX, "index_points": inputs.index, "holdings": holdings,
        "sectors": sorted(groups.values(), key=lambda item: (-item["weight"], item["sector"])),
        "unclassified_weight": math.fsum(h["weight"] for h in holdings if not h["sector"]),
        "style_scenario": _style(holdings),
        "metrics": {
            **stats, "daily_volatility_pct": 100 * sd,
            "return_pct": series[-1]["portfolio"] - 100, "index_return_pct": series[-1]["taiex"] - 100,
            "index_annual_volatility_pct": stdev(market) * ANNUAL * 100,
            "tracking_error_pct": 100 * ANNUAL * stdev([p - m for p, m in zip(portfolio, market)]),
            "drawdown_pct": trough["drawdown_pct"], "trough_date": trough["date"],
            "worst_session": worst["date"], "worst_return_pct": worst["portfolio_return_pct"],
            "tail_mean_pct": 100 * math.fsum(bottom) / len(bottom), "tail_count": len(bottom),
            "beta_exposure_twd": exposure,
        },
        "short_scenarios": _overlays(exposure, inputs.index),
        "series": series,
    }
    json.dumps(result, allow_nan=False)
    return result


def describe(result):
    """Compact terminal review. Keep realized risk separate from model scenarios."""
    def n(value, places=2):
        return f"{value:,.{places}f}" if value is not None else "—"

    s = result["metrics"]
    labels = {"local_csv": "本機 CSV", "demo_csv": "內附歷史資料", "local_cache": "本機價格快取"}
    out = [
        f"QuantOS  |  投資組合風險  |  {labels[result['source']]}",
        f"{result['start']} 至 {result['end']}  ·  {result['sessions']} 個交易日報酬  ·  基準 TAIEX",
        f"試算本金 NT$ {n(result['capital_twd'])}  ·  現金 {result['cash_weight']:.2%}",
        "按原始收盤價每日回復固定權重，現金報酬為零，未計股息、交易成本或稅。",
        "",
        "代號       權重     期末價      年化波動      Beta     波動貢獻     資料截止日",
    ]
    for h in result["holdings"]:
        code = h["code"]
        out.append(f"{code:<7} {h['weight']:>7.2%} {h['close_twd']:>10,.2f} {h['annual_volatility_pct']:>11.2f}%"
                   f" {h['beta']:>9.3f} {n(h['risk_contribution_pp']):>10} pp  {result['last_observations'][code]}")
    out.extend([
        f"TAIEX  {n(result['index_points'])} 點  ·  資料截止日 {result['last_observations'][INDEX]}",
        f"各檔期末價和指數皆採用 {result['end']} 的共同收盤。",
        "",
        f"期間價格報酬 {s['return_pct']:+.2f}%  ·  TAIEX {s['index_return_pct']:+.2f}%",
        f"年化波動率 {s['annual_volatility_pct']:.2f}%  ·  日波動 {s['daily_volatility_pct']:.2f}%"
        f"  ·  年化追蹤誤差 {s['tracking_error_pct']:.2f}%",
        f"最大回撤 {s['drawdown_pct']:.2f}%（{s['trough_date']}）"
        f"  ·  最差單日 {s['worst_return_pct']:+.2f}%（{s['worst_session']}）",
        f"整體 Beta {n(s['beta'], 3)}  ·  下跌日 {n(s['down_beta'], 3)}（{s['down_count']} 日）"
        f"  ·  上漲日 {n(s['up_beta'], 3)}（{s['up_count']} 日）  ·  R² {n(s['r_squared'], 3)}",
        "",
        "產業權重（分類快照僅供參考，未參與歷史估計）",
    ])
    snapshots = sorted({row["classification_date"] for row in result["holdings"] if row.get("classification_date")})
    if snapshots:
        out.append("  分類日期 " + ", ".join(snapshots))
    for sector in result["sectors"]:
        label = "  ·  超過兩檔" if len(sector["codes"]) > 2 else ""
        out.append(f"  {sector['sector']} {sector['weight']:.2%}  {' '.join(sector['codes'])}{label}")
    if result["unclassified_weight"]:
        out.append(f"  未分類 {result['unclassified_weight']:.2%}")
    style = result["style_scenario"]
    if style["status"] == "SCENARIO":
        out.append(f"五因子模型情境  ·  固定因子共變異數  ·  年化波動率 {style['annual_volatility_pct']:.2f}%")
        out.append("  " + "  ".join(f"{k} {v:+.3f}" for k, v in style["portfolio_exposures"].items()))
    else:
        out.append("五因子模型情境缺少資料  ·  " + "  ".join(
            f"{code} {'/'.join(fields)}" for code, fields in style["missing"].items()))
    out.extend(["", f"市場曝險 NT$ {n(s['beta_exposure_twd'])}",
                "以指數現貨點位試算空單上限，三種合約分開比較。未計基差、保證金與費稅。"])
    for h in result["short_scenarios"]:
        out.append(f"  {h['contract']} {h['short_contracts']} 口  ·  剩餘曝險 NT$ {n(h['remaining_exposure_twd'])}")
    return "\n".join(out)
