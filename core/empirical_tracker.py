# -*- coding: utf-8 -*-
"""Record forecasts and measure fixed-horizon outcomes separately from account P&L."""

import os
import json
import logging
import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional

from core.atomic_storage import exclusive_lock
from core.paths import DATA_DIR

logger = logging.getLogger("twquant.empirical")

# A missed entry cannot inherit an earlier estimate of returns or excursions.
_SETTLEMENT_FIELDS = (
    "settled", "exit_date", "exit_price", "entry_ref", "entry_mode", "fill_date",
    "cost_pct", "t1_return_pct", "t3_return_pct", "t5_return_pct", "t5_net_return_pct",
    "benchmark_return_pct", "t5_alpha_pct", "mfe_pct", "mae_pct",
    "outcome", "settled_at", "settlement_version", "instrument", "fill_at", "exit_at", "side",
    "at_open", "cost_basis", "return_basis", "bar_count", "benchmark_status",
)
LEDGER_FILE = os.path.join(DATA_DIR, "prediction_ledger.json")


def tw_round_trip_cost_pct(code: str) -> float:
    """Equal-price statutory round trip in percentage points.

    The forecast ledger charges each leg on its observed notional.
    """
    from core.trading_constants import STATUTORY_COMMISSION_RATE, classify_instrument, sell_tax_rate
    tax = sell_tax_rate(instrument=classify_instrument(code))
    return round(100.0 * (2 * STATUTORY_COMMISSION_RATE + tax), 3)


def calc_spearman_rank_ic(x: List[float], y: List[float]) -> Optional[float]:
    """Midranks for ties. No correlation when a series has zero variance."""
    from statistics import StatisticsError, correlation

    from core.position_advice import finite

    if len(x) < 5 or len(x) != len(y) or not all(map(finite, [*x, *y])):
        return None
    try:
        return round(correlation(x, y, method="ranked"), 6)
    except StatisticsError:
        return None


def _crypto_symbol(symbol):
    return symbol.endswith(("USDT", "BUSD", "USDC")) or symbol.startswith("CRYPTO:")


def _score_bin(score):
    return sum(score >= edge for edge in (50, 60, 75))


def _summarize_pool(rows, as_of, *, tw_stock):
    """Accept only dated fills. Missing excursions and empty bins stay unknown."""
    from collections import Counter
    from statistics import fmean

    from core.position_advice import finite, iso_day, observation_key, settled_tw_sample
    from core.prediction_settlement import valid_crypto_result

    counts = Counter(observation_key(r) for r in rows)
    labels = ("<50", "50–<60", "60–<75", "≥75")
    bins = {label: [] for label in labels}
    settled = []
    pending = untouched = excluded = 0
    for row in rows:
        key = observation_key(row)
        day = iso_day(key[1])
        if not key[0] or not day or day > as_of or counts[key] != 1:
            excluded += 1
            continue
        if row.get("settled") is False:
            pending += 1
            continue
        if row.get("settled") is not True:
            excluded += 1
            continue
        if row.get("outcome") == "ZONE_NOT_TOUCHED":
            closed = iso_day(row.get("exit_date"))
            if closed and day <= closed <= as_of:
                untouched += 1
            else:
                excluded += 1
            continue
        score = row.get("confidence")
        if tw_stock:
            if settled_tw_sample(row, as_of) is None:
                excluded += 1
                continue
        elif (not finite(score) or not 0 <= score <= 100
              or not finite(row.get("t5_return_pct")) or not finite(row.get("t5_net_return_pct"))
              or row.get("plan_status") != "ACTIVE" or not finite(row.get("cost_pct")) or row["cost_pct"] < 0
              or abs(row["t5_return_pct"] - row["cost_pct"] - row["t5_net_return_pct"]) > .005001
              or not valid_crypto_result(row, as_of)):
            excluded += 1
            continue
        label = labels[_score_bin(score)]
        bins[label].append(row)
        settled.append(row)

    def average(bucket, key):
        values = [r[key] for r in bucket if finite(r.get(key))]
        return round(fmean(values), 3) if values else None

    def positive_pct(bucket, key):
        return round(fmean(r[key] > 0 for r in bucket) * 100, 1) if bucket else None

    stats = []
    for label, bucket in bins.items():
        stats.append({
            "label": label, "sample_size": len(bucket),
            "avg_return_pct": average(bucket, "t5_return_pct"),
            "avg_net_return_pct": average(bucket, "t5_net_return_pct"),
            "avg_alpha_pct": average(bucket, "t5_alpha_pct"),
            "avg_mfe_pct": average(bucket, "mfe_pct"), "avg_mae_pct": average(bucket, "mae_pct"),
            "win_rate_pct": positive_pct(bucket, "t5_return_pct"),
            "net_win_rate_pct": positive_pct(bucket, "t5_net_return_pct"),
            "tp_hits": sum(r.get("outcome") == "TP_HIT" for r in bucket),
            "sl_hits": sum(r.get("outcome") == "SL_HIT" for r in bucket),
        })
    return {
        "total_samples": len(rows), "matured_count": len(settled), "excluded_count": excluded,
        "pending_count": pending, "not_touched_count": untouched,
        "zone_touch_count": sum(r.get("entry_mode") == "zone_touch" for r in settled),
        "next_open_count": sum(r.get("entry_mode") == "next_bar_open" for r in settled),
        "spearman_rank_ic": calc_spearman_rank_ic(
            [r["confidence"] for r in settled], [r["t5_net_return_pct"] for r in settled]),
        # Overlapping observations are not an independent daily P&L series.
        "dsr_info": None, "bucket_stats": stats,
    }, settled


def _recorded_factors(evidence, day):
    """Capture only full, contemporaneous pillar scores at prediction time."""
    from core.position_advice import finite

    if (not isinstance(evidence, dict) or evidence.get("as_of") != day
            or evidence.get("kind") != "DESCRIPTIVE_INDEX" or evidence.get("observed_weight") != 1
            or evidence.get("chip_coverage_pct") != 100):
        return None
    scores = evidence.get("scores")
    names = ("sector", "chips", "revenue", "fundamental", "technicals")
    if not isinstance(scores, dict) or not all(
            finite(scores.get(k)) and 0 <= scores[k] <= 100 for k in names):
        return None
    return {
        "institutional_chip": scores["chips"], "sector_industry": scores["sector"],
        "smc_structure": scores["technicals"],
        "revenue_valuation": (scores["revenue"] + scores["fundamental"]) / 2,
    }


class EmpiricalTracker:
    def __init__(self, ledger_path: str = LEDGER_FILE):
        self.ledger_path = ledger_path
        self._path = Path(ledger_path)
        self._lock = self._path.with_name("." + self._path.name + ".lock")
        self.records = self._load_ledger()

    def _load_ledger(self) -> List[Dict[str, Any]]:
        from core.position_advice import iso_day, symbol_token

        def strict_object(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError("PREDICTION_LEDGER_DUPLICATE_FIELD")
            return obj

        if self._path.is_symlink():
            raise ValueError("PREDICTION_LEDGER_SYMLINK")
        try:
            with self._path.open("r", encoding="utf-8") as stream:
                rows = json.load(stream, object_pairs_hook=strict_object)
        except FileNotFoundError:
            return []
        # Never replace an unreadable ledger with an empty one, even during an upsert.
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not symbol_token(row) or not iso_day(row.get("date"))
            for row in rows
        ):
            raise ValueError("PREDICTION_LEDGER_INVALID")
        json.dumps(rows, allow_nan=False)
        return rows

    def _publish(self, rows):
        """Call under the sibling lock. A failed rename cannot change our visible state."""
        from core.card_publication import export_json

        export_json(self._path, rows)
        self.records = rows

    def deduplicate_pending(self) -> Dict[str, Any]:
        """Keep the last pending observation per day and ticker, preserving all settled rows."""
        from core.position_advice import observation_key

        with exclusive_lock(self._lock):
            current = self._load_ledger()
            latest = {observation_key(r): i for i, r in enumerate(current) if r.get("settled") is False}
            kept = [r for i, r in enumerate(current)
                    if r.get("settled") is not False or latest[observation_key(r)] == i]
            removed = len(current) - len(kept)
            if removed:
                self._publish(kept)
            else:
                self.records = current
            return {"removed": removed, "remaining": len(kept)}

    def record_prediction(self, symbol: str, price: float, confidence: float,
                          action: str, base_score: float, penalties: List[Any],
                          plan_status: str,
                          entry_range: Optional[tuple] = None,
                          stop_loss: Optional[float] = None,
                          take_profit: Optional[float] = None,
                          rr_ratio: Optional[float] = None, *, observation_date: Optional[str] = None,
                          evidence: Optional[dict] = None, board: Optional[str] = None) -> Dict[str, Any]:
        """Insert or revise an open prediction without dropping another writer's observations."""
        from core.market_time import market_now
        from core.position_advice import finite, iso_day, observation_key, symbol_token

        token = symbol_token({"symbol": symbol})
        crypto = _crypto_symbol(token)
        if (not token or not all(finite(v) for v in (price, confidence, base_score)) or
                not 0 <= confidence <= 100 or price <= 0 or not isinstance(action, str) or not action.strip() or
                not isinstance(plan_status, str) or board not in (None, ".TW", ".TWO") or
                any(v is not None and (not finite(v) or v <= 0) for v in (stop_loss, take_profit, rr_ratio))):
            raise ValueError("INVALID_PREDICTION")
        if entry_range is not None and (
                not isinstance(entry_range, (list, tuple)) or len(entry_range) != 2 or
                not all(finite(x) for x in entry_range) or not 0 < entry_range[0] <= entry_range[1]):
            raise ValueError("INVALID_PREDICTION_ZONE")
        if board and (crypto or (token.endswith((".TW", ".TWO")) and not token.endswith(board))):
            raise ValueError("PREDICTION_BOARD_CONFLICT")
        cleaned = [str(p[0]) if isinstance(p, (list, tuple)) and p else str(p) for p in penalties]
        with exclusive_lock(self._lock):
            now = market_now()
            stamp = now.strftime("%Y-%m-%d %H:%M:%S")
            observed = iso_day(observation_date) if observation_date is not None else now.date()
            if not observed or observed > now.date():
                raise ValueError("INVALID_PREDICTION_DATE")
            day = observed.isoformat()
            fields = {
                "date": day, "symbol": symbol, "price": price, "confidence": round(confidence, 1),
                "base_score": round(base_score, 1), "action": action, "plan_status": plan_status,
                "penalties": cleaned, "entry_range": list(entry_range) if entry_range else None,
                "stop_loss": stop_loss, "take_profit": take_profit,
                "rr_ratio": round(rr_ratio, 2) if rr_ratio is not None else None,
                "factor_scores": _recorded_factors(evidence, day), "settled": False,
            }
            if board or token.endswith((".TW", ".TWO")):
                fields["board"] = board or ("." + token.rsplit(".", 1)[-1])
            rows = self._load_ledger()
            key = observation_key(fields)
            existing = [row for row in rows if observation_key(row) == key]
            if len(existing) > 1:
                raise ValueError("DUPLICATE_PREDICTION_KEY")
            if existing:
                row = existing[0]
                if row.get("settled") is not False:
                    raise ValueError("PREDICTION_ALREADY_CLOSED")
                if row.get("board") and fields.get("board", row["board"]) != row["board"]:
                    raise ValueError("PREDICTION_BOARD_CONFLICT")
                for name in _SETTLEMENT_FIELDS:
                    row.pop(name, None)
                row.update(fields, updated_at=stamp)
            else:
                last_id = max((v["id"] for v in rows if type(v.get("id")) is int), default=0)
                row = {"id": max(len(rows), last_id) + 1, "timestamp": stamp, **fields}
                rows.append(row)
            self._publish(rows)
            return row

    def auto_settle_ledger(self, persist: bool = True) -> Dict[str, Any]:
        """Evaluate a snapshot, then commit once if the source is unchanged.

        Preview mode never changes the tracker, a ledger or risk controls. Results
        are fixed-horizon observations, never trades for the account circuit breaker.
        """
        from core.decision_policy import last_closed_session
        from core.prediction_settlement import ForecastReview

        if type(persist) is not bool:
            raise ValueError("INVALID_SETTLEMENT_MODE")
        source = self._load_ledger()
        review = ForecastReview(datetime.date.fromisoformat(last_closed_session()))
        changes, pending = review.evaluate(source)
        settled = sum(r.get("settled") is True for r in source)
        outputs = []
        next_rows = list(source)
        for i, fields in changes.items():
            row = {k: v for k, v in source[i].items() if k not in _SETTLEMENT_FIELDS}
            row.update(fields)
            next_rows[i] = row
            outputs.append({"symbol": row["symbol"], "date": row["date"], **fields})
        result = {
            "newly_settled": len(changes), "total_settled": settled + len(changes),
            "total_records": len(source), "pending_reasons": pending, "results": outputs,
            "persisted": False, "as_of": review.cutoff.isoformat(),
        }
        if not persist:
            return result
        if not changes:
            self.records = source
            return result
        # No network calls or slow market reads while holding the writer lock.
        with exclusive_lock(self._lock):
            if self._load_ledger() != source:
                raise RuntimeError("PREDICTION_LEDGER_CONFLICT")
            self._publish(next_rows)
            result["persisted"] = True
        if self._path.resolve() == Path(LEDGER_FILE).resolve():
            try:
                factors = self.calculate_rolling_rank_ic_and_factor_weights(lookback=50)
                result["weights_persisted"] = factors["weights_persisted"]
            except (ArithmeticError, OSError, TypeError, ValueError, RuntimeError) as exc:
                result["weights_persisted"] = False
                logger.warning("Prediction review saved but factor refresh failed (%s)", type(exc).__name__)
        return result

    def audit_predictions(self) -> Dict[str, Any]:
        """Review the current ledger without market requests or implicit writes."""
        from core.decision_policy import last_closed_session
        from core.market_time import market_today
        from core.position_advice import calibration_audit, observation_key, symbol_token

        if not self.records:
            return {"status": "empty", "message": "尚無歷史預測記錄"}
        session = last_closed_session()
        cutoff = datetime.date.fromisoformat(session)
        pools = {}
        recent = []
        for name in ("tw_stock", "crypto_futures"):
            tw = name == "tw_stock"
            rows = [r for r in self.records if _crypto_symbol(symbol_token(r)) != tw]
            through = cutoff if tw else market_today()
            pools[name], settled = _summarize_pool(rows, through, tw_stock=tw)
            pools[name]["as_of"] = through.isoformat()
            if tw:
                pools[name]["calibration"] = calibration_audit(rows, session)
            recent.extend(settled)
        return {
            "status": "ok", "as_of": session,
            "total_raw_records": len(self.records),
            "dedup_total": len({observation_key(r) for r in self.records}),
            "pools": pools,
            "recent_predictions": sorted(recent, key=lambda r: (r["date"], symbol_token(r)))[-8:],
        }

    @classmethod
    def get_empirical_priors(
        cls,
        market: str = "tw_stock",
        confidence: float | None = None,
        min_samples: int = 5,
        ledger_path: str = LEDGER_FILE,
    ) -> Dict[str, Any]:
        """Summarize the selected score bin. No unobserved prior or invented payoff."""
        from statistics import fmean

        from core.decision_policy import last_closed_session
        from core.position_advice import finite, symbol_token

        if (market not in ("tw_stock", "crypto_futures") or not finite(confidence)
                or not 0 <= confidence <= 100 or type(min_samples) is not int or min_samples < 1):
            raise ValueError("INVALID_EMPIRICAL_REQUEST")
        names = ("B1_under_50", "B2_50_to_60", "B3_60_to_75", "B4_over_75")
        selected = _score_bin(confidence)
        from core.market_time import market_today

        tw = market == "tw_stock"
        as_of = last_closed_session() if tw else market_today().isoformat()
        rows = [r for r in cls(ledger_path).records if _crypto_symbol(symbol_token(r)) != tw]
        _, settled = _summarize_pool(rows, datetime.date.fromisoformat(as_of), tw_stock=tw)
        returns = [r["t5_net_return_pct"] for r in settled if _score_bin(r["confidence"]) == selected]
        n = len(returns)
        wins = [x for x in returns if x > 0]
        losses = [-x for x in returns if x < 0]
        rate = len(wins) / n if n else None
        payoff = fmean(wins) / fmean(losses) if wins and losses else None
        if not finite(payoff):
            payoff = None
        reason = ("INSUFFICIENT_SETTLED_SAMPLES" if n < min_samples else
                  "BOTH_GAINS_AND_LOSSES_REQUIRED" if payoff is None else None)
        ready = reason is None
        return {
            "market": market, "as_of": as_of, "confidence_score": confidence, "bucket": names[selected],
            "sample_size": n, "min_samples": min_samples, "wins": len(wins), "losses": len(losses),
            "flat": n - len(wins) - len(losses), "basis": "SETTLED_NET_RETURNS",
            "prior_win_rate": None, "prior_payoff_ratio": None, "shrinkage_weight": None,
            "realized_win_rate": rate, "realized_payoff_ratio": payoff,
            "effective_win_rate": rate if ready else None, "effective_payoff_ratio": payoff if ready else None,
            "is_empirical": ready, "status": "success" if ready else "DATA_UNAVAILABLE", "reason": reason,
        }

    def calculate_rolling_rank_ic_and_factor_weights(
        self, lookback: int = 50, output_path: Optional[str] = None
    ) -> Dict[str, Any]:
        """Measure settled ex-ante scores. Text penalties cannot reconstruct factors."""
        from core.card_publication import export_json
        from core.decision_policy import last_closed_session
        from core.market_time import market_now
        from core.position_advice import finite, observation_key

        if type(lookback) is not int or lookback < 1:
            raise ValueError("Invalid lookback")
        session = last_closed_session()
        _, settled = _summarize_pool(self.records, datetime.date.fromisoformat(session), tw_stock=True)
        baseline = {
            "institutional_chip": 0.30, "sector_industry": 0.25,
            "smc_structure": 0.25, "revenue_valuation": 0.20,
        }
        eligible = []
        for row in settled:
            scores = row.get("factor_scores")
            if isinstance(scores, dict) and all(
                    finite(scores.get(k)) and 0 <= scores[k] <= 100 for k in baseline):
                eligible.append(row)
        eligible.sort(key=lambda r: (r["exit_date"], observation_key(r)))
        recent = eligible[-lookback:]
        returns = [r["t5_net_return_pct"] for r in recent]
        rank_ic = {
            name: calc_spearman_rank_ic([r["factor_scores"][name] for r in recent], returns)
            for name in baseline
        }
        varied = all(value is not None for value in rank_ic.values())
        # Do not let a single day's large cross-section masquerade as history.
        ready = varied and len(recent) >= 30 and len({r["date"] for r in recent}) >= 10
        weights = {}
        if ready:
            tilted = {k: max(0.05, weight * (1 + rank_ic[k])) for k, weight in baseline.items()}
            total = sum(tilted.values())
            weights = {k: value / total for k, value in tilted.items()}
        result = {
            "status": "success" if ready else "insufficient_data",
            "sample_count": len(recent), "lookback_window": lookback,
            "rank_ic": {
                **rank_ic,
                "overall_confidence": calc_spearman_rank_ic([r["confidence"] for r in recent], returns),
            },
            "basis": "recorded_pillars_v1", "as_of": session, "factor_weights": weights,
            "baseline_weights": baseline, "updated_at": market_now().isoformat(timespec="seconds"),
            "weights_persisted": True,
        }
        try:
            export_json(output_path or os.path.join(DATA_DIR, "dynamic_factor_weights.json"), result)
        except OSError as exc:
            result.update(weights_persisted=False, persist_error=str(exc))
            logger.warning("dynamic_factor_weights PERSIST_FAILED %s", exc)
        return result
