"""Keep the scan, enriched cards and HTML on a single observation.

The raw list is authoritative, including a completed scan with zero rows.
Publish individual files by rename and the three content digests last.
Readers can always fall back to the raw observations while charts compile.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

from core.atomic_storage import atomic_write as _atomic, exclusive_lock

SOURCE = "latest_cards.json"
ENRICHED = "latest_enriched_cards.json"
DASHBOARD = "decision_dashboard.html"
MANIFEST = "decision_snapshot.json"
REVIEW = "latest_screen.json"

logger = logging.getLogger("twquant.api.cards")


def _writer(directory: os.PathLike):
    """Serialize only the short read-modify-write step, never chart generation."""
    return exclusive_lock(Path(directory) / ".cards.lock")


def _encode(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def export_json(path, data):
    _atomic(Path(path), _encode(data))


def check_export(directory, destination, *, allow_source=True):
    folder, target = Path(directory).resolve(), Path(destination).resolve()
    protected = {ENRICHED, DASHBOARD, MANIFEST, REVIEW, ".cards.lock"}
    if not allow_source:
        protected.add(SOURCE)
    if target.parent == folder and target.name.casefold() in protected:
        raise ValueError("匯出位置與決策報告衝突，請指定其他檔名")
    if target.is_dir():
        raise ValueError("請指定匯出檔名")


def _reject_constant(value):
    raise ValueError(f"Non-finite JSON number {value}")


def _cards(payload: bytes) -> list[dict]:
    values = json.loads(payload, parse_constant=_reject_constant)
    if not isinstance(values, list) or not all(
            isinstance(v, dict) and re.fullmatch(r"[0-9]{4,6}[A-Z]?", str(v.get("code", "")))
            for v in values):
        raise ValueError("Invalid card list")
    if len({str(row["code"]) for row in values}) != len(values):
        raise ValueError("Duplicate stock code in card list")
    # JSON exponents such as 1e400 also decode to infinity.
    json.dumps(values, allow_nan=False)
    return values


def _digest(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


@dataclass(frozen=True)
class CardSnapshot:
    directory: Path
    source: bytes
    revision: tuple[int, int, int]

    @property
    def cards(self) -> list[dict]:
        # Give each consumer its own copy. Enrichment adds derived fields.
        return _cards(self.source)

    @classmethod
    def publish(cls, directory, cards, *, merge=False, review=None) -> CardSnapshot:
        rows = _cards(_encode(cards))
        directory = Path(directory)
        with _writer(directory):
            try:
                previous = cls.read(directory)
            except FileNotFoundError:
                previous = None
            if merge and previous is not None:
                codes = {str(row["code"]) for row in rows}
                retained = [row for row in previous.cards if str(row["code"]) not in codes]
                if any(not isinstance(row.get("decision_card"), dict) for row in retained):
                    raise ValueError("原有決策清單無法核對，保留原檔")
                rows.extend(retained)
            if review is not None:
                from core.scan_review import validate
                review = validate(json.loads(_encode(review)), rows)
            _atomic(directory / SOURCE, _encode(rows))
            snapshot = cls.read(directory)
            if review is not None or (directory / REVIEW).exists():
                _atomic(directory / REVIEW, _encode({
                    "source": _digest(snapshot.source), "revision": snapshot.revision, "screen": review,
                    "digest": _digest(_encode(review)),
                }))
            # Direct file readers also need a current result while the richer
            # chart is rendering. The manifest still only certifies full views.
            if review is not None or (directory / DASHBOARD).is_file():
                html = scan_summary(rows, lang="zh-TW", portable=True, review=review)
                _atomic(directory / DASHBOARD, html.encode("utf-8"))
            if (directory / ENRICHED).is_file():
                _atomic(directory / ENRICHED, snapshot.source)
        return snapshot

    def export(self, destination):
        check_export(self.directory, destination)
        with _writer(self.directory):
            self.require_current()
            if Path(destination).resolve() != (self.directory / SOURCE).resolve():
                _atomic(Path(destination), self.source)

    def refresh_views(self):
        """Return False if only a summary can be displayed."""
        built = False
        if self.cards:
            try:
                from tools.build_decision_dashboard import build_snapshot
                built = build_snapshot(self)
            except Exception as exc:
                logger.warning("圖表未完成，保留本次研究卡與摘要 • %s", exc)
        self.require_current()
        return bool(built)

    @classmethod
    def read(cls, directory) -> CardSnapshot:
        directory = Path(directory)
        # Two consecutive empty screens have identical JSON bytes. Bind
        # results to the exact file generation read from this descriptor.
        with (directory / SOURCE).open("rb") as stream:
            info = os.fstat(stream.fileno())
            return cls(directory, stream.read(), (info.st_dev, info.st_ino, info.st_mtime_ns))

    def review(self):
        from core.scan_review import validate
        try:
            index = json.loads((self.directory / REVIEW).read_bytes(), parse_constant=_reject_constant)
            if (not isinstance(index, dict) or index.get("source") != _digest(self.source)
                    or index.get("revision") != list(self.revision) or index.get("screen") is None
                    or index.get("digest") != _digest(_encode(index["screen"])) or not self._current()):
                return None
            return validate(index["screen"], self.cards)
        except FileNotFoundError:
            return None
        except (KeyError, TypeError, ValueError, OSError, OverflowError) as exc:
            logger.warning("忽略無法核對的篩選摘要 • %s", type(exc).__name__)
            return None

    def _current(self) -> bool:
        try:
            return self == type(self).read(self.directory)
        except FileNotFoundError:
            return False

    def require_current(self):
        if not self._current():
            raise ValueError("CARD_SNAPSHOT_SUPERSEDED")

    def acknowledge(self, path, *, regime: str, session: str):
        """Write a per-invocation receipt only after the pipeline has completed."""
        self.require_current()
        _atomic(Path(path), _encode({"source": _digest(self.source), "revision": self.revision,
                                    "regime": regime, "session": session}))

    @classmethod
    def for_run(cls, directory, receipt, *, session):
        data = json.loads(Path(receipt).read_bytes())
        snapshot = cls.read(directory)
        if (not isinstance(data, dict) or data.get("source") != _digest(snapshot.source)
                or data.get("revision") != list(snapshot.revision)
                or data.get("session") != session or not isinstance(data.get("regime"), str)):
            raise ValueError("INVALID_SCAN_RECEIPT")
        snapshot.require_current()
        return snapshot, data["regime"]

    def write_views(self, enriched: list[dict], html: str):
        """Commit both derived outputs together. Reject partial and mixed card sets."""
        compact = [{**item, "chart_png_b64": "", "chart_png_b64_dark": ""} for item in enriched]
        summary = _encode(compact)
        raw = self.cards
        parsed = _cards(summary)
        if not raw or len(parsed) != len(raw) or not html.strip():
            raise ValueError("INCOMPLETE_CARD_RENDER")
        for item, extra in zip(raw, parsed, strict=True):
            for key in ("code", "board", "data_date", "close", "alpha_score", "track_type"):
                if item.get(key) is not None and item[key] != extra.get(key):
                    raise ValueError(f"CARD_MISMATCH: {key}")
            original = item.get("decision_card") or {}
            after = extra.get("decision_card") or {}
            for key in ("direction", "entry_range", "stop_loss", "take_profit", "confidence", "price",
                        "staged_entry", "staged_ladder", "staged_exit"):
                if original.get(key) != after.get(key):
                    raise ValueError(f"CARD_MISMATCH: {key}")
            for key in ("execution_masked", "plan_status", "data_date", "plan"):
                if (original.get("raw_data") or {}).get(key) != (after.get("raw_data") or {}).get(key):
                    raise ValueError(f"CARD_MISMATCH: {key}")
        page = html.encode("utf-8")
        with _writer(self.directory):
            self.require_current()
            _atomic(self.directory / ENRICHED, summary)
            _atomic(self.directory / DASHBOARD, page)
            self.require_current()
            _atomic(self.directory / MANIFEST, _encode({
                SOURCE: _digest(self.source), ENRICHED: _digest(summary), DASHBOARD: _digest(page),
            }))

    def derived(self, filename: str, payload: bytes | None = None) -> bytes | None:
        if filename not in (ENRICHED, DASHBOARD):
            raise ValueError("Unknown dashboard artifact")
        try:
            index = json.loads((self.directory / MANIFEST).read_bytes())
            if not isinstance(index, dict) or index.get(SOURCE) != _digest(self.source):
                return None
            if payload is None:
                payload = (self.directory / filename).read_bytes()
            if index.get(filename) == _digest(payload) and self._current():
                return payload
        except FileNotFoundError:
            return None
        except (ValueError, OSError) as error:
            logger.warning("讀取 %s 失敗 (%s)", filename, type(error).__name__)
        return None


def scan_summary(rows, *, lang, missing=False, portable=False, review=None, chart_available=False):
    """A ready-to-read view while chart rendering is pending or unavailable."""
    from html import escape
    import math

    from core.scan_review import STYLE, render, validate

    lang = "en" if lang == "en" else "zh-TW"
    en = lang == "en"
    chart_available = chart_available and not portable and not missing
    title = "Scan results" if en else "掃描結果"
    if missing:
        status = "No verified scan is available." if en else "目前沒有可核對的掃描結果。"
    elif not rows:
        status = "No candidates passed the latest scan." if en else "本次掃描沒有符合條件的標的。"
    elif chart_available:
        status = ("Select a symbol in the shortlist to see its decision and chart." if en else
                  "點選清單中的代號，查看當日決策依據與圖表。")
    else:
        status = ("Showing the latest scan. The matching chart report is unavailable." if en else
                  "以下為本輪掃描結果。對應的圖表報告尚未就緒。")
    columns = ["Symbol", "Session", "Close", "Status"] if en else ["標的", "資料日期", "收盤價", "狀態"]
    table = ""
    if rows:
        table = "<table><thead><tr>" + "".join(f"<th>{x}</th>" for x in columns) + "</tr></thead><tbody>"
        for row in rows:
            code = str(row.get("code") or "")
            name = escape(str(row.get("name") or ""))
            label = escape(code)
            if not portable and re.fullmatch(r"[0-9]{4,6}[A-Z]?", code):
                route = "decision" if chart_available else "terminal"
                label = f'<a href="/{route}?symbol={code}&amp;lang={lang}">{label}</a>'
            day = escape(str(row.get("data_date") or "—"))
            state = escape(str(row.get("track_type") or "—"))
            p = row.get("close")
            close = f"{p:,.2f}" if type(p) in (int, float) and 0 < p < 10**15 and math.isfinite(p) else "—"
            table += (f"<tr><td>{label} <small>{name}</small></td><td>{day}</td>"
                      f"<td>{close}</td><td>{state}</td></tr>")
        heading = "Selected symbols" if en else "入選觀察清單"
        table = (f'<section tabindex="0" aria-label="{heading}"><h2>{heading} · {len(rows):,}</h2>'
                 + table + "</tbody></table></section>")
    evidence = render(validate(review, rows), lang, portable, table) if review and not missing else table
    home = "Overview" if en else "戰情總覽"
    desk = "Research terminal" if en else "研究終端"
    nav = "" if portable else (f'<a href="/?lang={lang}">{home}</a>'
                               f'<a href="/terminal?lang={lang}">{desk}</a>')
    if not portable:
        toggle = "繁體中文" if en else "English"
        other = "zh-TW" if en else "en"
        nav += f'<a href="/decision?lang={other}&amp;summary=1">{toggle}</a>'
    if missing and not portable:
        history = "Review a historical scan" if en else "先查看歷史研究"
        guidance = ("Run the demo in a separate terminal and open its report. Your research workspace stays separate." if en else
                    "在另一個命令列視窗啟動歷史示範，再開啟示範報告。個人工作區會保留原樣。")
        label = "Open the demo report" if en else "開啟示範報告"
        evidence = (f'<h2>{history}</h2><p>{guidance}</p><pre><code>quantos demo --port 8502</code></pre>'
                    f'<a href="http://127.0.0.1:8502/decision?lang={lang}">{label}</a>')
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Nexus QuantOS</title>
<style>
body {{margin:0;background:#080f19;color:#eef4fb;font:16px/1.6 system-ui,sans-serif}}
main {{max-width:900px;margin:5vw auto;padding:24px}} nav {{display:flex;flex-wrap:wrap;gap:20px}}
a {{color:#85e1ec;text-underline-offset:4px}} h1 {{font-size:clamp(28px,4vw,40px);margin:36px 0 6px}}
p,small {{color:#bbcede}} small {{display:block}} section {{overflow:auto}}
table {{width:100%;font-variant-numeric:tabular-nums;border-collapse:collapse}}
th,td {{text-align:left;vertical-align:top;padding:14px 10px;white-space:nowrap;border-bottom:1px solid #293d52}}
th {{color:#f9c577;background:#102036;font-size:14px}} td:nth-child(3),th:nth-child(3) {{text-align:right}}
{STYLE}
</style></head><body><main><nav><strong>Nexus QuantOS</strong>{nav}</nav><h1>{title}</h1><p>{status}</p>
{evidence}</main></body></html>"""


def terminal_cards(directory) -> list[dict]:
    """Use a matching, fully written enhancement only when there are source rows."""
    directory = Path(directory)
    try:
        payload = (directory / ENRICHED).read_bytes()
        details = _cards(payload)
    except FileNotFoundError:
        details = None
    except (OSError, ValueError) as error:
        logger.warning("讀取 %s 失敗 (%s)", ENRICHED, type(error).__name__)
        details = None

    try:
        snapshot = CardSnapshot.read(directory)
        raw = snapshot.cards
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        logger.warning("讀取 %s 失敗 (%s)", SOURCE, type(error).__name__)
        return []
    if raw and details and snapshot.derived(ENRICHED, payload) is not None:
        return details
    return raw


def scan_record(card, session, *, degraded=False, engine_source="core.unified_engine"):
    """Serialize an observation with its own market, date and final decision."""
    from copy import deepcopy
    from core.decision_policy import scan_rejection, withhold_scan_entry

    card = deepcopy(card)
    reason = "分析引擎降級" if degraded else scan_rejection(card, session)
    if reason:
        withhold_scan_entry(card, reason)
    raw = card.raw_data
    parts = card.symbol.split(maxsplit=1)
    return {
        "code": parts[0], "name": raw.get("stock_name") or (parts[1] if len(parts) > 1 else ""),
        "board": raw.get("board"), "data_date": raw.get("data_date"),
        "close": card.price, "alpha_score": round(card.confidence, 1),
        "track_type": "DEGRADED_BYTECODE" if degraded else raw["plan_status"],
        "portfolio_weight_pct": None,
        "engine_source": engine_source, "degraded": degraded,
        "decision_card": card.to_dict(),
    }


def restore_scan_card(row, session):
    """Decode this invocation's JSON, checking the outer fields against the card."""
    from copy import deepcopy
    from core.signals import DecisionCard, MarketRegime, MarketType, SignalDirection

    data = deepcopy(row["decision_card"])
    for key, enum in (("regime", MarketRegime), ("market", MarketType), ("direction", SignalDirection)):
        data[key] = enum(data[key])
    card = DecisionCard(**data)
    match = scan_record(card, session, degraded=row["degraded"], engine_source=row["engine_source"])
    if _encode(match) != _encode(row):
        raise ValueError("SCAN_CARD_MISMATCH")
    return card
