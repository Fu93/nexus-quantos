"""Stage verified Q1–Q3 consolidated disclosures only in the new demo's private copy."""
import json

from core.frozen_prices import completion


def stage_filings(root):
    from core.db_helper import db_session
    from core.mops_fundamentals import build_records, local_quality
    from core.market_data_sync import normalize_and_annualize_eps

    folder = root / "data"
    payload = completion()
    roe_path = folder / "roe_monthly.json"
    score_path = folder / "piotroski_monthly.json"
    db_path = folder / "institutional.db"
    if folder.is_symlink() or (folder / "DEMO_SNAPSHOT.json").exists():
        raise ValueError("Expected a fresh staging directory")
    for path in (db_path, roe_path, score_path):
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("Expected private demo inputs")
    (folder / "quality_filings").mkdir()
    roe = json.loads(roe_path.read_bytes())
    scores = json.loads(score_path.read_bytes())
    equities = payload["filings"]
    added = []
    for code, reports in equities.items():
        # A reviewed filing replaces the two comparable periods, preserving earlier observations.
        for series, incoming in zip((roe, scores), build_records(reports), strict=True):
            current = {m: v for m, v in series.get(code, []) if m < "2026-08"}
            current.update(incoming)
            series[code] = sorted(current.items())
        path = folder / "quality_filings" / code / "2026Q3.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"source": "MOPS", "unit": "TWD_THOUSANDS", "quarters": reports}), encoding="utf-8")
        added.append(path.relative_to(root).as_posix())
    roe_path.write_text(json.dumps(roe), encoding="utf-8")
    score_path.write_text(json.dumps(scores), encoding="utf-8")
    verified = local_quality(folder, list(equities), payload["through"])
    if set(verified) != set(equities) - {"2881"} or scores["2881"]:
        raise ValueError("Inconsistent quarterly statements or unsupported financial score")
    # Financial holdings do not report industrial gross profit or current ratios.
    # Insert actual cumulative basic EPS, never a fabricated industrial score.
    with db_session(db_path) as db:
        for report in equities["2881"]:
            eps = report["eps_ytd"]
            q = report["season"]
            db.execute("INSERT INTO eps_quarterly (code, year, season, eps, eps_annualized) VALUES (?,?,?,?,?)",
                       ("2881", 2026, q, eps, normalize_and_annualize_eps(eps, q)))
    return added
