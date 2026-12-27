"""Evaluate the old score-to-position hypothesis using settled TW ledger data.

An isotonic fit to overlapping five-session trades is descriptive. It may be
tested on *later* dates, but cannot authorize an entry or set a risk budget.
The CLI and the compatibility API use the same post-cost outcome definition.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from datetime import date, datetime
from functools import lru_cache
import json
from pathlib import Path
import re
from statistics import fmean

from core.paths import DATA_DIR

DEFAULT_LEDGER_PATH = DATA_DIR / "prediction_ledger.json"
MIN_CALIBRATION_SAMPLES = 100
MIN_VALIDATION_SAMPLES = 20


def finite(value):
    return type(value) in (int, float) and -1e300 < value < 1e300


def symbol_token(record):
    raw = record.get("symbol")
    return raw.strip().split(maxsplit=1)[0].upper() if isinstance(raw, str) and raw.strip() else ""


def observation_key(record):
    """Deduplicate vendor suffixes and display names, never distinct days."""
    token = re.sub(r"\.TWO?\Z", "", symbol_token(record))
    if token.startswith("CRYPTO:") and token.endswith(("USDT", "BUSD", "USDC")):
        token = token.removeprefix("CRYPTO:")
    return token, record.get("date")


def iso_day(value):
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        day = date.fromisoformat(value)
        return day if day.isoformat() == value else None
    except ValueError:
        return None


def recorded_before_open(record, signal, next_session):
    # Review/replay can run days after the signal. Revised rows become
    # observable only at the time of their last edit.
    try:
        text = record.get("updated_at") if "updated_at" in record else record["timestamp"]
        if not isinstance(text, str) or len(text) < 16:
            return False
        stamped = datetime.fromisoformat(text)
    except (ValueError, TypeError, KeyError):
        return False
    if stamped.tzinfo is not None:
        from zoneinfo import ZoneInfo

        stamped = stamped.astimezone(ZoneInfo("Asia/Taipei"))
    # An overnight scan recorded before the next open is still a forward
    # observation. A later revision cannot reuse that day's traded range.
    instant = stamped.replace(tzinfo=None)
    return (datetime(signal.year, signal.month, signal.day, 13, 30) <= instant <
            datetime(next_session.year, next_session.month, next_session.day, 9))


@lru_cache(maxsize=4096)
def prediction_sessions(signal):
    from core.trading_calendar import is_trading_day, next_trading_day

    if not is_trading_day(signal):
        return ()
    steps = []
    for _ in range(10):
        signal = next_trading_day(signal)
        steps.append(signal)
    return tuple(steps)


def settled_tw_sample(record, as_of):
    if (record.get("settled") is not True or record.get("outcome") == "ZONE_NOT_TOUCHED"
            or record.get("plan_status") != "ACTIVE"
            or not re.fullmatch(r"[0-9]{4,6}[A-Z]?(?:\.TWO?)?", symbol_token(record))):
        return None
    signal, fill, exit_day = (iso_day(record.get(key)) for key in ("date", "fill_date", "exit_date"))
    score, net = record.get("confidence"), record.get("t5_net_return_pct")
    if (not finite(score) or not 0 <= score <= 100 or not finite(net)
            or not finite(record.get("t5_return_pct")) or not finite(record.get("cost_pct"))
            or record["cost_pct"] < 0
            or abs(record["t5_return_pct"] - record["cost_pct"] - net) > 0.005001
            or not signal or not fill or not exit_day or not signal < fill < exit_day <= as_of):
        return None
    bars = prediction_sessions(signal)
    if not bars or not recorded_before_open(record, signal, bars[0]):
        return None
    mode = record.get("entry_mode")
    if (mode not in ("zone_touch", "next_bar_open") or fill not in bars[:5]
            or (mode == "next_bar_open" and fill != bars[0])
            or exit_day != bars[bars.index(fill) + 5]):
        return None
    if "settlement_version" in record:
        from core.prediction_settlement import valid_measurement

        if not valid_measurement(record, crypto=False):
            return None
    return signal, exit_day, float(score), int(net > 0)


class _LocalMonotoneCalibrator:
    """Weighted pool adjacent violators on unique scores, left-step prediction."""

    def fit(self, confidence_list, win_list):
        counts = Counter()
        wins = Counter()
        for score, result in zip(confidence_list, win_list, strict=True):
            if not finite(score) or not 0 <= score <= 100 or result not in (0, 1):
                raise ValueError("Invalid score or outcome")
            counts[score] += 1
            wins[score] += result
        if not counts:
            raise ValueError("Empty calibration sample")
        blocks = []
        for score in sorted(counts):
            blocks.append((score, counts[score], wins[score]))
            while len(blocks) >= 2:
                lo, n, w = blocks[-2]
                _, m, v = blocks[-1]
                if w * m <= v * n:
                    break
                blocks[-2:] = [(lo, n + m, w + v)]
        self.boundaries = [lo for lo, _, _ in blocks]
        self.values = [w / n for _, n, w in blocks]
        return self

    def predict(self, confidence):
        if not finite(confidence) or not 0 <= confidence <= 100:
            raise ValueError("Invalid score")
        return self.values[max(0, bisect_right(self.boundaries, confidence) - 1)]


def calibration_audit(records, as_of, *, min_samples=MIN_CALIBRATION_SAMPLES):
    """Last fifth of distinct prediction days held out, by date, never by row.

    Purge training trades still open at the start of the holdout. Reject
    duplicate ticker-days as a whole so input order cannot change the result.
    """
    cutoff = iso_day(as_of)
    if cutoff is None:
        raise ValueError("Expected an ISO close date")
    valid = [r for r in records if isinstance(r, dict) and iso_day(r.get("date"))]
    counts = Counter(observation_key(r) for r in valid)
    observations = sorted(
        sample for r in valid if counts[observation_key(r)] == 1
        if (sample := settled_tw_sample(r, cutoff)) is not None
    )
    dates = sorted({day for day, *_ in observations})
    split = dates[len(dates) * 4 // 5] if dates else None
    train = [r for r in observations if r[1] < split]
    test = [r for r in observations if r[0] >= split]
    minimum = max(MIN_CALIBRATION_SAMPLES, int(min_samples))
    report = {
        "status": "INSUFFICIENT_DATA", "as_of": as_of,
        "eligible": len(observations), "excluded": len(records) - len(observations),
        "holdout_start": split.isoformat() if split else None,
        "train": len(train), "test": len(test),
        "purged": len(observations) - len(train) - len(test),
        "min_train": minimum, "min_test": MIN_VALIDATION_SAMPLES,
        "brier": None, "base_brier": None, "improvement": None,
    }
    if len(train) < minimum or len(test) < MIN_VALIDATION_SAMPLES:
        return report
    if len({r[2] for r in train}) < 2 or len({r[3] for r in train}) < 2:
        return {**report, "status": "NO_VARIATION"}
    labels = [r[3] for r in train]
    model = _LocalMonotoneCalibrator().fit([r[2] for r in train], labels)
    base = fmean(labels)
    loss = fmean((model.predict(score) - y) ** 2 for _, _, score, y in test)
    null_loss = fmean((base - y) ** 2 for *_, y in test)
    return {
        **report, "status": "MEASURED", "brier": loss, "base_brier": null_loss,
        "improvement": null_loss - loss,
    }


def describe_calibration(report):
    counts = (f"有效 {report['eligible']} 筆，排除 {report['excluded']} 筆，"
              f"跨期移除 {report['purged']} 筆，訓練 {report['train']} 筆，留出 {report['test']} 筆")
    if report["status"] == "MEASURED":
        detail = (f"自 {report['holdout_start']} 留出，Brier 損失 {report['brier']:.4f}，"
                  f"固定訓練勝率基準 {report['base_brier']:.4f}，改善 {report['improvement']:+.4f}（正值較佳）")
    elif report["status"] == "NO_VARIATION":
        detail = "訓練分數或結果沒有變異，無法比較"
    else:
        detail = f"樣本不足，訓練至少 {report['min_train']} 筆，留出至少 {report['min_test']} 筆"
    return f"台股 T+5 淨報酬為正的歷史校準檢驗 • {counts}。{detail}。不提供個股勝率或部位建議。"


class PositionAdvisor:
    """Compatibility API. Always read a fresh ledger, never reuse another path."""

    def __init__(self, ledger_path=None, min_samples=MIN_CALIBRATION_SAMPLES):
        self.ledger_path = Path(ledger_path or DEFAULT_LEDGER_PATH)
        self.min_samples = min_samples
        self.n_settled = 0

    def reload(self):
        from core.decision_policy import last_closed_session

        try:
            rows = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            rows = []
        if not isinstance(rows, list):
            raise ValueError("Invalid prediction ledger")
        report = calibration_audit(rows, last_closed_session(), min_samples=self.min_samples)
        self.n_settled = report["eligible"]
        return report

    @property
    def is_calibrated(self):
        return self.reload()["status"] == "MEASURED"

    def advise(self, confidence):
        return describe_calibration(self.reload())


def get_advisor(ledger_path=None, force_reload=False):
    return PositionAdvisor(ledger_path=ledger_path)


def advise(confidence, ledger_path=None):
    return get_advisor(ledger_path).advise(confidence)
