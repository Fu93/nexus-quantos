"""Summarize opt-in QuantOS task exports. A run is not a verified participant."""
import argparse
import json
import math
import re
from pathlib import Path
from statistics import median

TASKS = ("gate", "ticket", "exposure")
OUTCOMES = ("correct", "incorrect", "skipped")


def summarize(paths):
    seen = set()
    tasks = {key: [] for key in TASKS}
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(data, dict) or set(data) != {"version", "run", "results"}
                or type(data["version"]) is not int or data["version"] != 1
                or not isinstance(data["run"], str) or not re.fullmatch("[0-9a-f]{24}", data["run"])
                or not isinstance(data["results"], list) or len(data["results"]) != len(TASKS)):
            raise ValueError(f"Invalid trial format in {path.name}")
        if data["run"] in seen:
            raise ValueError(f"Duplicate trial in {path.name}")
        seen.add(data["run"])
        for key, row in zip(TASKS, data["results"]):
            if (not isinstance(row, dict) or set(row) != {"id", "outcome", "seconds"}
                    or row["id"] != key or row["outcome"] not in OUTCOMES
                    or type(row["seconds"]) not in (int, float)
                    or not 0 <= row["seconds"] < math.inf):
                raise ValueError(f"Invalid {key} task in {path.name}")
            tasks[key].append(row)
    if not seen:
        raise ValueError("No trial exports supplied")
    report = {}
    for key, rows in tasks.items():
        times = [r["seconds"] for r in rows if r["outcome"] == "correct"]
        report[key] = {name: sum(r["outcome"] == name for r in rows) for name in OUTCOMES}
        report[key]["median_correct_seconds"] = median(times) if times else None
    return {"runs": len(seen), "tasks": report}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        print(json.dumps(summarize(args.files), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
