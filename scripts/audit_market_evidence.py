"""Read-only, offline reconciliation of Taiwan reports. Run as a module in a fresh process."""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, time
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
import zipfile

from core import taiwan_board as board, taiwan_history as history, taiwan_statements as statements
from core import taiwan_branches as branches, taiwan_branch_archive as names
from core.db_helper import db_session


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def roster(day):
    regular = board.session(day)["items"]
    with gzip.open(board.root() / "esb.json.gz") as stream:
        esb = board.emerging(json.load(stream), datetime.combine(date.fromisoformat(day), time.max))
    require(esb["asof"][:10] == day and not regular.keys() & esb["items"].keys(), "Roster date or code conflict")
    return {**regular, **esb["items"]}


def check_filings(items, raw, monthly, pdf, through):
    counts = Counter()
    for period in statements.periods(through):
        for venue, (market, _) in statements.BOARDS.items():
            for form, suffix in statements.FORMS.items():
                filename = f"{int(period[:4])-1911}-{period[-1]}-{market}-{suffix}.html"
                text = (raw / filename).read_text(encoding="utf-8")
                rows, rejected = statements.parse_report(text, venue, period, form)
                cached = statements._get(f"{venue}-{period}-{form}")
                require((cached["venue"], cached["period"], cached["form"]) == (venue, period, form)
                        and rows == cached["rows"], filename)
                counts.update(files=1, forms=len(rows), rejected=len(rejected))
    for venue in statements.MONTHLY:
        doc = json.loads((monthly / (venue + ".json")).read_bytes())
        rows = statements.parse_monthly(doc, through)
        require(rows == statements._get(venue + "-monthly"), "Monthly vintage mismatch " + venue)
        counts["monthlyFiles"] += 1
    registry = statements.registration(json.loads((monthly / "reg.json").read_bytes()), through)
    aliases = {}
    months = Counter()
    gaps = {}
    exceptions = {}
    for code, item in items.items():
        if item["kind"] != "STOCK":
            continue
        counts["issuers"] += 1
        data = statements.issuer(code, item["board"], item["name"], as_of=through)
        reports = data["reports"]
        if not data["monthly"] or data["monthly"]["revenue"] is None:
            if data["monthlyStatus"] == "BEFORE_LISTING":
                require(registry.get(code) == {"name": item["name"], "listed": data["listed"]},
                        "Registration mismatch " + code)
            gaps[code] = data["monthlyStatus"]
        else:
            counts["reported"] += 1
            months[data["monthly"]["month"]] += 1
            if item["name"] != data["monthly"]["name"]:
                aliases[code] = [item["name"], data["monthly"]["name"]]
        if not reports or len(reports[0]["forms"]) != 3:
            exceptions[code] = "INCOMPLETE"
        for row in reports:
            if row.get("source") == "PROSPECTUS_DRAFT":
                require(hashlib.sha256(pdf.read_bytes()).hexdigest() == row["sha256"], "Prospectus mismatch")
                exceptions[code] = row["period"] + " PROSPECTUS_DRAFT"
            if len(row["forms"]) == 3:
                counts["completePeriods"] += 1
            else:
                counts["partialPeriods"] += 1
    return {**counts, "months": months, "missingMonthly": gaps, "exceptions": exceptions,
            "shortNameDifferences": aliases}


def check_bars(days):
    series = defaultdict(dict)
    evidence = defaultdict(dict)
    for day in days:
        for rows in (board.session(day)["items"], history.esb_day(day)):
            for code, row in rows.items():
                evidence[code].setdefault(day, []).append([row["board"], row["name"]])
                if row["price"] is not None:
                    require(day not in series[code], f"Conflicting boards {code} {day}")
                    series[code][day] = [row.get(k) for k in history.COLUMNS]
    with zipfile.ZipFile(board.root() / "history-v1.zip") as z:
        require(json.loads(z.read("days")) == {"regular": days, "ESB": days}, "Wrong history window")
        expected = {"days", *series, *("evidence/" + c for c in evidence)}
        require(len(expected) == len(z.namelist()) and expected == set(z.namelist()), "History index mismatch")
        for code, data in evidence.items():
            require(json.loads(z.read("evidence/" + code)) == data, "Identity mismatch " + code)
        for code, data in series.items():
            require(json.loads(z.read(code)) == data, "Price or volume mismatch " + code)
    return {"sessions": len(days), "pricedRows": sum(map(len, series.values()))}


class ArchiveCheck:
    """Compare regenerated named lots against every stored member without replacing the cache."""
    def __init__(self, archive):
        self.archive = archive
        self.seen = set()

    def writestr(self, key, payload, **kwargs):
        original = self.archive.read(key)
        if key.isdigit():
            require(gzip.decompress(original) == gzip.decompress(payload), "Named lots differ " + key)
        else:
            require(json.loads(original) == json.loads(payload), "Session proof differs " + key)
        self.seen.add(key)


def verify_source(source):
    require(not source.is_symlink() and source.is_file() and source.stat().st_size <= names.MAX_BYTES,
            "Invalid archive path or size")
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            digest.update(block)
    require(digest.hexdigest() == names.SHA256, "Unverified archive")


def check_archive(days, source):
    verify_source(source)
    with (zipfile.ZipFile(board.root() / "branch-names-v1.zip") as stored,
          zipfile.ZipFile(board.root() / "history-v1.zip") as prices, zipfile.ZipFile(source) as src):
        sink = ArchiveCheck(stored)
        stats = names._pack(src, prices, sink, days, None)
        require(len(sink.seen) == len(stored.namelist()) and sink.seen == set(stored.namelist()), "Extra members")
        return stats


def check_publications(db, days):
    """Verify the publication totals independently of the branch-level buy and sell sums."""
    selected = set(days)
    total = 0
    last = None
    with db_session(db, readonly=True) as conn, zipfile.ZipFile(board.root() / "history-v1.zip") as prices:
        for day, code, venue, shares in conn.execute(
            "SELECT trade_date,code,venue,volume FROM branch_share_publications ORDER BY code"
        ):
            if day not in selected:
                continue
            if code != last:
                data = json.loads(prices.read(code))
                last = code
            bar = data.get(day)
            require(bar and (bar[0], bar[5]) == (venue, shares), f"Publication mismatch {code} {day}")
            total += 1
    return total


def check_branches(days, items, db, output):
    require(db.is_file(), "Missing ranking database")
    ranks, disclosed, shares = defaultdict(set), defaultdict(set), defaultdict(set)
    expected = check_publications(db, days)
    for day in days:
        valid, detailed = branches._read_day(db, day)
        for code, depth in valid.items():
            require(type(depth) is int and 0 <= depth <= 30, f"Invalid depth {code} {day}")
            (ranks if depth else disclosed)[code].add(day)
        for code in detailed:
            shares[code].add(day)
    require(sum(map(len, shares.values())) == expected, "Unbalanced or duplicate share reports")
    groups = defaultdict(Counter)
    with output.open("x", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["symbol", "venue", "kind", "priced_days", "rankings", "disclosed",
                         "named_lots", "esb_shares", "regular_shares", "missing_dates"])
        for code, item in sorted(items.items()):
            venue, kind = item["board"], item["kind"]
            data = history.history(code, venue, days[0], len(days), name=item["name"])
            require(data["verified"] == len(days), "Incomplete calendar " + code)
            bars = {b["date"]: b for b in data["bars"] + data["previous"] if b.get("price")}
            # Keep the display-only channel distinct from ranked or balanced data.
            listed = {d for d, bar in bars.items() if bar["board"] in ("TSE", "OTC")}
            regular_shares = shares[code] & listed
            emerging = {d for d in shares[code] if d in bars and bars[d]["board"] == "ESB"}
            detailed = regular_shares | emerging
            ranked = (ranks[code] & listed) - detailed
            displayed = (disclosed[code] & listed) - detailed - ranked
            occupied = ranked | detailed | displayed
            named = {r["date"] for r in names.reports(code, data, occupied)}
            require(named <= listed - occupied, "Overlapping or unpriced archive day " + code)
            gaps = bars.keys() - occupied - named
            require(len(bars) == sum(map(len, (ranked, detailed, displayed, named, gaps))),
                    "Unbalanced source counts " + code)
            writer.writerow([code, venue, kind, len(bars), len(ranked), len(displayed), len(named),
                             len(emerging), len(regular_shares), " ".join(sorted(gaps))])
            for label in ("all", kind, venue + "-" + kind):
                groups[label].update(symbols=1, priced=len(bars), rankings=len(ranked),
                                     disclosed=len(displayed), named=len(named),
                                     shares=len(detailed), missing=len(gaps), complete=int(bool(bars) and not gaps))
    return dict(groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("market", "rankings", "archive", "mops", "monthly", "prospectus", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--through", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    os.environ["QUANTOS_MARKET_DIR"] = str(args.market)
    os.environ["QUANTOS_OFFLINE"] = "1"
    args.output.mkdir(parents=True, exist_ok=False)
    day = args.through.isoformat()
    days = list(board.dates(day, 250))
    require(len(days) == 250, "Incomplete trading calendar")
    items = roster(day)
    results = {"through": day, "start": days[-1], "roster": len(items), "archiveRevision": names.REVISION}
    for key, operation in [
        ("filings", lambda: check_filings(items, args.mops, args.monthly, args.prospectus, args.through)),
        ("daily", lambda: check_bars(days)),
        ("archive", lambda: check_archive(days, args.archive)),
        ("coverage", lambda: check_branches(days, items, args.rankings, args.output / "branches.csv")),
    ]:
        results[key] = operation()
        print(key, results[key], flush=True)
    (args.output / "audit.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
