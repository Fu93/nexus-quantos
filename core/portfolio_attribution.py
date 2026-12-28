"""Independent accounting for closed replays, forward forecasts and sector portfolios."""
from __future__ import annotations

from collections import defaultdict
import csv
from datetime import date
import json
import math
from pathlib import Path
import sqlite3
from statistics import fmean, stdev

from core import paths
from core.empirical_tracker import EmpiricalTracker, _crypto_symbol, _summarize_pool
from core.position_advice import finite, iso_day, observation_key, symbol_token
from core.replay_attribution import distribution, read_replay, tail_risk

LEDGER_FILE = str(paths.DATA_DIR / "prediction_ledger.json")
ATTRIBUTION_OUTPUT = str(paths.DATA_DIR / "portfolio_attribution.json")
SECTOR_FIELDS = (
    "start_date", "end_date", "sector", "portfolio_weight", "benchmark_weight",
    "portfolio_return_pct", "benchmark_return_pct",
)


def _unavailable(reason):
    return {"status": "DATA_UNAVAILABLE", "available": False, "reason": reason}


def _check(valid, reason):
    if not valid:
        raise ValueError(reason)


def sector_attribution(rows):
    """Single-period Brinson–Fachler with observed beginning weights, in percentage points."""
    from core.decision_policy import last_closed_session
    from core.trading_calendar import has_calendar_coverage, is_trading_day

    _check(rows and all(isinstance(r, dict) and set(r) == set(SECTOR_FIELDS) for r in rows),
           "INVALID_SECTOR_COLUMNS")
    sectors = set()
    start, end = rows[0]["start_date"], rows[0]["end_date"]
    _check(all(iso_day(s) and has_calendar_coverage(iso_day(s)) and is_trading_day(iso_day(s))
               for s in (start, end)) and start < end <= last_closed_session(), "INVALID_SECTOR_PERIOD")
    components = []
    for row in rows:
        _check((row["start_date"], row["end_date"]) == (start, end), "MIXED_SECTOR_PERIODS")
        sector = row["sector"]
        _check(isinstance(sector, str) and sector.strip() and sector.strip().casefold() not in sectors,
               "DUPLICATE_OR_EMPTY_SECTOR")
        sectors.add(sector.strip().casefold())
        try:
            values = [float(row[k]) if isinstance(row[k], str) else row[k] for k in SECTOR_FIELDS[3:]]
        except (ValueError, OverflowError) as exc:
            raise ValueError("INVALID_SECTOR_VALUE") from exc
        _check(all(finite(x) for x in values), "INVALID_SECTOR_VALUE")
        w, b, r, index = values
        _check(0 <= w <= 1 and 0 <= b <= 1 and min(r, index) >= -100, "INVALID_SECTOR_VALUE")
        components.append((sector.strip(), w, b, r, index))
    for column in (1, 2):
        _check(math.isclose(math.fsum(c[column] for c in components), 1., abs_tol=1e-10, rel_tol=0),
               "INCOMPLETE_SECTOR_WEIGHTS")
    portfolio = math.fsum(w * r for _, w, _, r, _ in components)
    benchmark = math.fsum(b * index for _, _, b, _, index in components)
    detail = []
    for name, w, b, r, index in components:
        allocation = (w - b) * (index - benchmark)
        selection = b * (r - index)
        interaction = (w - b) * (r - index)
        detail.append({
            "sector": name, "weight_pct": 100 * w, "market_weight_pct": 100 * b,
            "portfolio_return_pct": r, "benchmark_return_pct": index,
            "allocation_pp": allocation, "selection_pp": selection, "interaction_pp": interaction,
            "active_pp": allocation + selection + interaction,
        })
    totals = {key: math.fsum(r[key] for r in detail)
              for key in ("allocation_pp", "selection_pp", "interaction_pp")}
    _check(math.isclose(math.fsum(totals.values()), portfolio - benchmark, abs_tol=1e-8),
           "UNRECONCILED_BRINSON")
    return {
        "status": "success", "basis": "BRINSON_FACHLER", "start_date": start, "end_date": end,
        "portfolio_return_pct": portfolio, "benchmark_return_pct": benchmark,
        "active_return_pp": portfolio - benchmark, "sector_breakdown": detail, "brinson_attribution": totals,
    }


def from_sector_file(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as src:
        reader = csv.DictReader(src, strict=True)
        _check(len(reader.fieldnames or ()) == len(SECTOR_FIELDS), "INVALID_SECTOR_COLUMNS")
        return sector_attribution(list(reader))


def _legacy_sequence(rows):
    """A caller-supplied, undated series supports only a drawdown in its original order."""
    if (not isinstance(rows, list) or not rows
            or not all(isinstance(r, dict) and set(r) == {"settled", "t5_return_pct"}
                       and r["settled"] is True and finite(r["t5_return_pct"])
                       and r["t5_return_pct"] >= -100 for r in rows)):
        return None
    high = value = 1.
    worst = 0.
    for row in rows:
        value *= 1 + row["t5_return_pct"] / 100
        if not math.isfinite(value):
            return None
        high = max(high, value)
        worst = max(worst, (high - value) / high)
    return {
        "status": "success", "basis": "UNDATED_RETURN_SEQUENCE", "observations": len(rows),
        "max_drawdown_pct": 100 * worst, "annualized_volatility_pct": None, "var_95_pct": None,
        "cvar_95_pct": None, "horizon": "UNVERIFIED", "portfolio_nav_available": False,
    }


def _forecast_summary(rows, pool, as_of):
    values = [r["t5_net_return_pct"] for r in rows]
    matches = [r for r in rows if r.get("settlement_version") == 2
               and r.get("benchmark_status") == "MATCHED_OPEN_TO_CLOSE"]
    active = [r["t5_alpha_pct"] for r in matches]
    grouped = defaultdict(list)
    for r in rows:
        grouped[observation_key(r)[0]].append(r["t5_net_return_pct"])
    by_code = [
        {"symbol": code, "observations": len(group), "mean_net_pct": fmean(group), **distribution(group)}
        for code, group in sorted(grouped.items(), key=lambda item: -fmean(item[1]))
    ]
    risk = {
        "status": "success", "basis": "FORECAST_DISTRIBUTION", "horizon": "FILL_TO_T_PLUS_FIVE",
        "as_of": as_of, **tail_risk(values), "max_drawdown_pct": None,
        "annualized_volatility_pct": None, "calmar_ratio": None, "portfolio_nav_available": False,
    }
    spread = stdev(active) if len(active) > 1 else None
    return {
        "status": "success", "basis": "TW_FORECASTS", "as_of": as_of,
        "total_settled_trades": len(values), "avg_return_pct": fmean(values),
        "total_cumulative_return_pct": None, "return_std_dev": risk["return_std_dev"],
        "pending_count": pool["pending_count"], "excluded_count": pool["excluded_count"],
        "not_touched_count": pool["not_touched_count"], "matched_count": len(matches),
        "avg_alpha_pct": fmean(active) if active else None,
        "information_ratio": fmean(active) / spread if spread else None,
        "symbol_breakdown": by_code, "risk": risk, **distribution(values),
        "brinson_attribution": None, "brinson_reason": "SECTOR_WEIGHTS_AND_RETURNS_REQUIRED",
    }


class PortfolioAttributionEngine:
    """Never combine overlapping research observations into an account equity path."""

    def __init__(self, ledger_path=None, *, replay_path=None):
        _check(ledger_path is None or replay_path is None, "CONFLICTING_ATTRIBUTION_SOURCES")
        self.ledger = Path(LEDGER_FILE if ledger_path is None else ledger_path)
        self.replay = (paths.STRATEGY_DB_PATH if paths.FROZEN_DEMO and ledger_path is None
                       and replay_path is None else replay_path)

    def _get_benchmark_date_map(self):
        """Compatibility reader for consumers needing uniquely matched intervals only."""
        rows = self._observations()[1]
        paired = defaultdict(set)
        for r in rows:
            if r.get("settlement_version") == 2 and r.get("benchmark_status") == "MATCHED_OPEN_TO_CLOSE":
                paired[(r["fill_date"], r["exit_date"])].add(r["benchmark_return_pct"])
        return {interval: next(iter(values)) for interval, values in paired.items() if len(values) == 1}

    def _observations(self):
        from core.decision_policy import last_closed_session

        session = last_closed_session()
        rows = [r for r in EmpiricalTracker(self.ledger).records if not _crypto_symbol(symbol_token(r))]
        pool, valid = _summarize_pool(rows, date.fromisoformat(session), tw_stock=True)
        return pool, valid, session

    def run_attribution(self):
        """Return data in memory. A read is never allowed to publish a report."""
        if self.replay is not None:
            try:
                return read_replay(self.replay)
            except (ValueError, OSError, KeyError, TypeError, ArithmeticError, sqlite3.Error):
                return _unavailable("UNVERIFIED_REPLAY")
        if not self.ledger.is_file():
            return _unavailable("NO_PREDICTION_LEDGER")
        try:
            pool, valid, session = self._observations()
        except (OSError, ValueError, TypeError, ArithmeticError):
            return _unavailable("INVALID_PREDICTION_LEDGER")
        if not valid:
            return {**_unavailable("NO_SETTLED_TW_FORECASTS"), "as_of": session,
                    "pending_count": pool["pending_count"], "not_touched_count": pool["not_touched_count"],
                    "excluded_count": pool["excluded_count"]}
        return _forecast_summary(valid, pool, session)

    def calculate_risk_metrics(self):
        summary = self.run_attribution()
        if summary.get("reason") == "INVALID_PREDICTION_LEDGER" and not self.ledger.is_symlink():
            try:
                series = _legacy_sequence(json.loads(self.ledger.read_text(encoding="utf-8")))
            except (OSError, ValueError, ArithmeticError):
                series = None
            if series is not None:
                return series
        return summary.get("risk", summary)

    def save_attribution(self, result):
        """Explicit export for Python users. The HTTP and CLI readers do not invoke it."""
        from core.card_publication import export_json

        _check(result.get("status") == "success", "NO_VERIFIED_ATTRIBUTION")
        export_json(ATTRIBUTION_OUTPUT, result)

    def format_cli_report(self):
        return describe(self.run_attribution())


def describe(data):
    if data["status"] != "success":
        return f"暫無可核對的績效資料 [{data['reason']}]"
    if data["basis"] == "BRINSON_FACHLER":
        effects = data["brinson_attribution"]
        lines = [
            f"Brinson–Fachler  {data['start_date']} → {data['end_date']}",
            f"組合 {data['portfolio_return_pct']:+.3f}%  基準 {data['benchmark_return_pct']:+.3f}%  "
            f"差額 {data['active_return_pp']:+.3f} 個百分點",
            f"配置 {effects['allocation_pp']:+.3f}  選股 {effects['selection_pp']:+.3f}  "
            f"交互 {effects['interaction_pp']:+.3f} 個百分點",
        ]
        lines.extend(f"{r['sector']}  {r['active_pp']:+.3f} 個百分點" for r in data["sector_breakdown"])
    elif data["basis"] == "CLOSED_REPLAY":
        risk = data["risk"]
        lines = [
            f"歷史回測  {data['start_date']} → {data['end_date']}",
            f"{data['total_settled_trades']} 筆完整部位  {data['exit_count']} 筆出場  勝率 {data['win_rate_pct']:.2f}%",
            f"毛損益 {data['gross_twd']:+,.2f} 元  成本 {data['costs_twd']:,.2f} 元  淨損益 {data['net_twd']:+,.2f} 元",
            f"全期報酬 {data['total_cumulative_return_pct']:+.4f}%  最大回撤 {risk['max_drawdown_pct']:.4f}%",
        ]
        if detail := data.get("execution"):
            lines.extend([
                f"固定股數的參考損益 {detail['reference_gross_twd']:+,.2f} 元  "
                f"停利門檻放棄的跳空價差 {detail['foregone_gap_twd']:,.2f} 元",
                f"價格衝擊與取整已計入毛損益  進場 {detail['entry_drag_twd']:,.2f} 元  "
                f"出場 {detail['exit_drag_twd']:,.2f} 元",
                f"模型價格超出日內區間  進場 {detail['outside_entries']} 筆  出場 {detail['outside_exits']} 筆",
            ])
        lines.append("代號     部位   淨損益（元）   貢獻（百分點）")
        lines.extend(f"{g['key']:<7} {g['trades']:>4} {g['net_twd']:>14,.2f} {g['contribution_pp']:>12.4f}"
                     for g in data["symbol_breakdown"])
    else:
        lines = [
            f"台股預測紀錄  截至 {data['as_of']}  {data['total_settled_trades']} 筆",
            f"固定持有期平均淨報酬 {data['avg_return_pct']:+.3f}%  勝率 {data['win_rate_pct']:.2f}%",
            f"可核對同期基準 {data['matched_count']} 筆。持有期可能重疊，無法推算帳戶回撤。",
        ]
        lines.extend(f"{g['symbol']}  {g['observations']} 筆  平均淨報酬 {g['mean_net_pct']:+.3f}%"
                     for g in data["symbol_breakdown"])
    return "\n".join(lines)


def get_portfolio_attribution_summary():
    return PortfolioAttributionEngine().run_attribution()


def print_portfolio_attribution_report():
    print(describe(get_portfolio_attribution_summary()))
