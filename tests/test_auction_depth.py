"""Issuer and time holdouts for conditional five-level liquidity."""
import csv
from datetime import date
import hashlib
import json
from pathlib import Path

import pytest

from scripts import audit_auction_depth as depth

SITE = Path(__file__).parents[1] / "docs/site/auction"


def test_median_and_model_use_training_only_and_stay_frozen_on_later_books():
    samples = [(str(i), 5, 2., 20. if depth.held_out(str(i)) else 3.) for i in range(80)]
    first = depth.evaluate(samples)
    assert first["training_median_bp"] == {5: 3.}
    assert first["median"]["mae_bp"] == first["fitted"]["mae_bp"] == 17.
    after = [(s, size, x, y if depth.held_out(s) else 150.) for s, size, x, y in samples]
    assert depth.evaluate(after, json.loads(json.dumps(first))) == first
    assert depth.evaluate(after)["fitted_scale"] != first["fitted_scale"]
    with pytest.raises(ValueError, match="Missing training median"):
        depth.evaluate([(s, 10, x, y) for s, _, x, y in after], first)
    with pytest.raises(ValueError, match="calibration dates"):
        depth.audit(None, date(2026, 12, 24), date(2026, 12, 29),
                    calibration={"session": "2026-12-29", "through": "2026-12-24"})


def test_shallow_books_remain_in_coverage_and_out_of_conditional_errors():
    rows = [dict(symbol=str(i), lots=n, side=side, observed_bp=None if i % 2 and n == 50 else 2., unit_bp=1.)
            for i in range(80) for n in depth.LOTS for side in ("bid", "ask")]
    result = depth.report_samples(rows)
    stats = result["depth"][50]
    assert stats["sides"] == 160 and stats["fillable"] == stats["unfilled"] == 80
    assert stats["unfilled_pct"] == 50
    assert result["by_lot"][50]["count"] + stats["test_unfilled"] == stats["test_sides"]
    with pytest.raises(ValueError, match="Duplicate"):
        depth.report_samples(rows + [rows[-1]])
    with pytest.raises(ValueError, match="Missing depth"):
        depth.report_samples(rows[1:])
    rows[0]["observed_bp"] = None
    with pytest.raises(ValueError, match="Larger order"):
        depth.report_samples(rows)


def test_published_depth_and_bilingual_projection_rebuild_from_observations():
    data = json.loads((SITE / "depth.json").read_text())
    raw = (SITE / "depth-samples.csv").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == data["samples_sha256"]
    samples = {}
    for row in csv.DictReader(raw.decode().splitlines()):
        row["lots"] = int(row["lots"])
        row["unit_bp"] = float(row["unit_bp"])
        row["observed_bp"] = float(row["observed_bp"]) if row["observed_bp"] else None
        samples.setdefault(row["session"], []).append(row)
    sessions = [data, *data["subsequent"]]
    assert [r["session"] for r in sessions] == sorted(samples)
    for i, report in enumerate(sessions):
        assert report["through"] < report["session"] and report["calibration_session"] == data["session"]
        rows = samples[report["session"]]
        assert len(rows) == 2 * len(depth.LOTS) * (report["roster"] - sum(report["excluded"].values()))
        rebuilt = depth.report_samples(rows, data if i else None)
        for key, value in json.loads(json.dumps(rebuilt)).items():
            assert value == report[key]
    public = (SITE / "depth.js").read_text().removeprefix("window.QUANTOS_DEPTH = ").removesuffix(";\n")
    assert json.loads(public) == depth.presentation(data)
