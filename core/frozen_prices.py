"""The verified archive has one known price and volume basis change."""
import csv
import hashlib
import io
from pathlib import Path

# TWSE 1140019287. The archived provider switched to the new unit on
# Nov 17, two observations early. All scan dates follow the resumption.
_SPLIT_SOURCE = "8c5cf32894626927162b6542d63f52468c0f8e4bb993e954f17f0eda8449e7b2"
DEMO_SPLIT = {
    "symbol": "0052", "new_per_old": 7, "last_old_unit_session": "2025-11-18",
    "resumed": "2025-11-26", "archive_in_new_units_from": "2025-11-17",
    "notice": "TWSE 1140019287",
}


def split_history(file: Path, rows: list[dict]) -> list[dict]:
    """Convert only the 16 old-unit observations in the known 0052 fixture.

    This is indicator history. There are no simulated orders before the split.
    Keep Nov 17 and 18, which were already converted, and the suspension gap.
    """
    content = file.read_text(encoding="utf-8-sig").encode()
    if hashlib.sha256(content).hexdigest() != _SPLIT_SOURCE:
        raise ValueError("Unknown 0052 archive. Refusing to infer a split or volume basis.")
    if rows != list(csv.DictReader(io.StringIO(content.decode("utf-8")))):
        raise ValueError("0052 bars differ from the verified archive.")
    factor = DEMO_SPLIT["new_per_old"]
    converted = []
    for row in rows:
        if row["date"] < DEMO_SPLIT["archive_in_new_units_from"]:
            row = {**row, "volume": str(int(row["volume"]) * factor)}
            for key in ("open", "high", "low", "close"):
                row[key] = str(round(float(row[key]) / factor, 8))
        converted.append(row)
    return converted
