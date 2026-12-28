"""Small read-only sample of exchange imports for the first-run dashboard."""
import re
from pathlib import Path


def imported_securities(*, preferred=None) -> dict:
    from core import data_provider
    from core.data_loader import exchange_history_path, read_exchange_history
    from core.paths import FROZEN_DEMO
    from core.securities_master import SecuritiesMaster

    items = []
    result = {"items": items, "checked": 0, "rejected": 0, "partial": False}
    root = Path(data_provider.TW_CACHE_DIR)
    if FROZEN_DEMO:
        return result

    # Bound the amount of parsing on each health refresh, even in a large
    # research universe. The CLI quickstart symbols stay easy to find.
    files = []
    for path in root.glob("*_TW*.json"):
        if not re.fullmatch(r"[0-9]{4,6}[A-Z]?_TWO?\.json", path.name):
            continue
        try:
            stamp = path.lstat().st_mtime_ns
        except OSError:
            continue
        code = path.name.split("_")[0]
        rank = -1 if code == preferred else {"2330": 0, "0050": 1}.get(code, 2)
        files.append((rank, -stamp, code, path))
    master = SecuritiesMaster.get()
    for _, _, code, path in sorted(files)[:16]:
        result["checked"] += 1
        security = master.lookup(code)
        series = read_exchange_history(code) if path == exchange_history_path(code) else None
        if series is None or series.empty or not security:
            result["rejected"] += 1
            continue
        recent = series.tail(24)
        items.append({
            "code": code, "name": security.name, "market": security.market,
            "sessions": len(series), "as_of": recent.date.iloc[-1].date().isoformat(),
            "first": recent.date.iloc[0].date().isoformat(),
            "closes": recent.close.astype(float).tolist(),
        })
        if len(items) == 4:
            break
    result["partial"] = len(files) > result["checked"]
    if not files:
        from core.taiwan_history import indexed_kline

        for code in ([preferred] if preferred else ["2330", "0050", "2317", "2454"]):
            prices = indexed_kline(code)
            if not prices:
                continue
            result["checked"] += 1
            result["source"] = "MARKET_REPORTS"
            items.append({
                "code": code, "name": prices.name, "market": "TWSE" if prices.board == ".TW" else "TPEx",
                "sessions": len(prices.dates), "as_of": prices.latest_date,
                "first": prices.dates[-24:][0], "closes": prices.closes[-24:],
            })
    return result
