"""The verified archive has one known price and volume basis change."""
import csv
import hashlib
import io
from pathlib import Path

DEMO_FORMAT_VERSION = 7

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


# These input identities bind the supplement to the original archive only.
_BASES = {
    "0050": "290570728d497c55f2d5be4493e6b3abe7cde69745b9f17a7f4da73b947d0e2e",
    "0051": "7e518db378c3acf0ac5c54b5de160901f7330d6a6d514da698b28fc821061036",
    "1104": "affe84ed5955c718bc9bcd59799ddec033d7108683c0dc36964abaf39e3f2fc0",
    "2317": "06baf738e8ecd57c05a641065583e35a69e391ae49e0ff6f1ee3a623187bbf76",
    "TAIEX": "23caa56b2e937c28ab2c84249e0a4c07a801dc4929ee5160817b7ae75d5ae6df",
}
_SUPPLEMENT = Path(__file__).resolve().parents[1] / "examples/demo_completion.json"
_SUPPLEMENT_SHA = "8fd924fb9fca0f64a9bc6a866d35430f1c77eef629de4f5dafc73abe322ac889"


def completion():
    import json

    raw = _SUPPLEMENT.read_bytes().replace(b"\r\n", b"\n")
    if _SUPPLEMENT.is_symlink() or hashlib.sha256(raw).hexdigest() != _SUPPLEMENT_SHA:
        raise ValueError("Unverified historical supplement")
    return json.loads(raw)


def _supplemented_rows(path, rows):
    """Join only verified TWSE sessions, after the archive's final observation."""
    code = path.stem
    if code not in _BASES and code != DEMO_SPLIT["symbol"]:
        return rows
    if path.is_symlink():
        raise ValueError("Refusing a linked historical series")
    if code == DEMO_SPLIT["symbol"]:
        rows = split_history(path, rows)
    else:
        raw = path.read_bytes().replace(b"\r\n", b"\n")
        if (hashlib.sha256(raw).hexdigest() != _BASES[code]
                or rows != list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))):
            raise ValueError(f"Unrecognized historical series: {code}")
    data = completion()
    tail = [data["index"]] if code == "TAIEX" else data["bars"][code]
    columns = ("date", "close") if code == "TAIEX" else data["columns"]
    if rows[-1]["date"] >= tail[0][0] or tail[-1][0] != data["through"]:
        raise ValueError("Invalid historical boundary")
    return rows + [dict(zip(columns, map(str, bar), strict=True)) for bar in tail]


_SHARES = _SUPPLEMENT.with_name("demo_twse_shares.csv")
_SHARES_SHA = "723afff63e17ae022ec1bc2d87068665f0f8efbee77459ce2de952f7a803bd2e"


def exchange_shares(code):
    """Raw share counts in the units traded on each date."""
    raw = _SHARES.read_bytes().replace(b"\r\n", b"\n")
    if _SHARES.is_symlink() or hashlib.sha256(raw).hexdigest() != _SHARES_SHA:
        raise ValueError("Unverified STOCK_DAY share counts")
    return {r["date"]: int(r["shares"]) for r in csv.DictReader(io.StringIO(raw.decode()))
            if r["symbol"] == code}


def exchange_rows(code, rows, *, allow_subset=False):
    """Use STOCK_DAY traded shares. Rebase only 0052 pre-split indicator units."""
    shares = exchange_shares(code)
    result = []
    for row in rows:
        day = row["date"]
        if day not in shares or shares[day] <= 0:
            raise ValueError(f"Missing exchange volume for {code} {day}")
        factor = (DEMO_SPLIT["new_per_old"] if code == DEMO_SPLIT["symbol"]
                  and day <= DEMO_SPLIT["last_old_unit_session"] else 1)
        result.append({**row, "volume": str(shares.pop(day) * factor)})
    if shares and not allow_subset:
        raise ValueError(f"Incomplete price calendar for {code}")
    return result


def completed_rows(path, rows):
    complete = _supplemented_rows(path, rows)
    if path.stem == "TAIEX":
        return complete
    return exchange_rows(path.stem, [r for r in complete if float(r["volume"]) != 0])
