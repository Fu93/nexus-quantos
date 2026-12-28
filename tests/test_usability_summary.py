import json

import pytest

from scripts.summarize_usability import TASKS, summarize


def test_counts_skips_and_only_times_successes(tmp_path):
    files = []
    for i, seconds in enumerate([1, 7, 9]):
        run = {"version": 1, "run": f"{i:024x}", "results": [
            {"id": key, "seconds": seconds, "outcome": outcome}
            for key, outcome in zip(TASKS, ["incorrect" if not i else "correct", "skipped", "incorrect"])
        ]}
        path = tmp_path / f"{i}.json"
        path.write_text(json.dumps(run))
        files.append(path)
    result = summarize(files)
    assert result["runs"] == 3
    assert result["tasks"]["gate"] == {
        "correct": 2, "incorrect": 1, "skipped": 0, "median_correct_seconds": 8,
    }
    assert result["tasks"]["ticket"]["skipped"] == 3
    assert result["tasks"]["ticket"]["median_correct_seconds"] is None
    with pytest.raises(ValueError, match="Duplicate"):
        summarize(files + files)
    for change in [{"seconds": -1}, {"seconds": True}, {"seconds": float("nan")},
                   {"id": "ticket"}, {"outcome": "pass"}, {"answer": "private"}]:
        bad = json.loads(files[0].read_text())
        bad["results"][0].update(change)
        path = tmp_path / "bad.json"
        path.write_text(json.dumps(bad))
        with pytest.raises(ValueError, match="Invalid"):
            summarize([path])
