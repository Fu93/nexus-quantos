"""Pack one reviewed portfolio into a self-contained, read-only HTML document."""
from __future__ import annotations

from pathlib import Path

from tools.offline_report import publish, render

ROOT = Path(__file__).with_name("portfolio_report")
MARKER = b"<!doctype html>\n<!-- QuantOS portfolio review 1 -->\n"


def generate(data: dict):
    if (data.get("status") != "OK" or not data.get("holdings")
            or len(data.get("series", [])) != data["sessions"] + 1
            or data["series"][0]["date"] != data["start"] or data["series"][-1]["date"] != data["end"]):
        raise ValueError("INCOMPLETE_PORTFOLIO_REVIEW")
    return render(ROOT, "portfolio", data)


def export(data: dict, destination):
    publish(destination, MARKER, generate(data))
