"""Normalize TWSE corporate actions for the pinned panel. Fetch only on explicit request."""
from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, replace
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re

import numpy as np

from scripts import run_holdout as h
from scripts.holdout_sources import END, PublicCache, START, TWT49U
from taiwan_strategy.backtest.actions import CorporateAction

SITE = h.ROOT / "docs/site"
TERMS = SITE / "auction/action_terms.csv"
TERMS_SHA256 = "edc771347442e013c66920aa06d19764479dcf1317f1363e50181fd4b73d7e2d"
TWTAUU = "https://www.twse.com.tw/rwd/zh/reducation/TWTAUU"
KINDS = {"退還股款": "reduction", "彌補虧損": "loss_reduction", "息": "cash", "權": "rights", "權息": "mixed"}


def number(text, unit=""):
    value = text.strip().replace("／", "/")
    if unit:
        if not value.endswith(" " + unit):
            raise ValueError(f"Unexpected unit in {text!r}")
        value = value[:-len(unit)].strip()
    if not re.fullmatch(r"-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", value):
        raise ValueError(f"Missing numerical term {text!r}")
    return Decimal(value.replace(",", ""))


def table(doc, start, finish, reduction):
    fields = [
        "恢復買賣日期", "股票代號", "名稱", "停止買賣前收盤價格", "恢復買賣參考價",
        "漲停價格", "跌停價格", "開盤競價基準", "除權參考價", "減資原因", "詳細資料",
    ] if reduction else [
        "資料日期", "股票代號", "股票名稱", "除權息前收盤價", "除權息參考價", "權值+息值",
        "權/息", "漲停價格", "跌停價格", "開盤競價基準", "減除股利參考價", "詳細資料",
    ]
    if (doc.get("stat") != "OK" or doc.get("strDate") != start or doc.get("endDate") != finish
            or doc.get("fields", [])[:len(fields)] != fields or not doc.get("data")):
        raise ValueError(f"Invalid TWSE table for {start}–{finish}")
    return doc["data"]


def details(cache, code, key, reduction):
    identity, stamp = (s.strip() for s in key.split(","))
    if identity != code or datetime.strptime(stamp, "%Y%m%d").strftime("%Y%m%d") != stamp:
        raise ValueError("Invalid TWSE detail key")
    api = "TWTAVUDetail" if reduction else "TWT49UDetail"
    url = (TWTAUU if reduction else TWT49U).rsplit("/", 1)[0] + "/" + api
    params = {"STK_NO": code, "FILE_DATE" if reduction else "T1": stamp, "response": "json"}

    def parse(doc):
        rows, fields = doc.get("data"), doc.get("fields")
        labels = {0: "股票代號", 7: "每股認購金額", 11: "按股東持股比例每千股認購"}
        labels.update({3: "每壹仟股換發新股票", 4: "每股退還股款", 5: "原股每股配發現金股利"}
                      if reduction else {2: "(每股配發現金股利)除息", 4: "A. 按普通股股東持股比例每千股無償配股"})
        if (doc.get("stat", "").upper() != "OK" or not rows or len(rows) != 1
                or len(rows[0]) != 12 or rows[0][0].strip() != code or not fields
                or len(fields) != 12 or any(fields[i].strip().rstrip("：") != v for i, v in labels.items())):
            raise ValueError(f"Invalid {api} for {code} on {stamp}")
        return rows[0]

    return cache._read(f"{api}-{code}-{stamp}.json", url, params, parse)


def normalize(cache, row, reduction):
    symbol = row[1].strip()
    roc, month, day = map(int, re.findall(r"\d+", row[0]))
    effective = date(roc + 1911, month, day).isoformat()
    kind = KINDS[row[9 if reduction else 6].strip()]
    prior, reference = number(row[3]), number(row[4])
    auction = number(row[7 if reduction else 9])
    replacement, bonus, refund, dividend, paid, price = map(Decimal, [1000, 0, 0, 0, 0, 0])
    if kind == "cash":
        dividend = number(row[5])
        if abs(prior - reference - dividend) > Decimal(".01"):
            raise ValueError("Inconsistent cash dividend")
    else:
        # TWTAUU keys identify source records and can differ from the resumption date.
        if not reduction and row[11].split(",")[-1].strip() != effective.replace("-", ""):
            raise ValueError("Distribution date and detail key disagree")
        info = details(cache, symbol, row[10 if reduction else 11], reduction)
        if reduction:
            replacement, refund = number(info[3], "股"), number(info[4], "元/股")
            dividend = number(info[5], "元/股")
        else:
            dividend, bonus = number(info[2], "元/股"), number(info[4], "股")
        paid, price = number(info[11], "股"), number(info[7], "元/股")
    return CorporateAction(symbol, effective, kind, prior, reference, auction, replacement, bonus,
                           refund, dividend, paid, price)


def deduplicate(events):
    unique = {}
    for action in events:
        key = action.effective, action.symbol
        if unique.setdefault(key, action) != action:
            raise ValueError(f"Conflicting terms for {key}")
    return [unique[k] for k in sorted(unique)]


def collect(cache, inputs=SITE / "split/holdout_inputs.csv"):
    with inputs.open(encoding="utf-8") as stream:
        through = {row["symbol"]: max(map(int, row["years"].split("|")))
                   for row in csv.DictReader(stream) if row["years"]}
    events = []
    for year in range(int(START[:4]), int(END[:4])+1):
        start, finish = f"{year}0101", min(f"{year}1231", END.replace("-", ""))
        for url in (TWTAUU, TWT49U):
            reduction = url == TWTAUU
            params = dict(startDate=start, endDate=finish, response="json")
            rows = cache._read(f"{url.split('/')[-1]}-{year}.json", url, params,
                               lambda body: table(body, start, finish, reduction))
            for row in rows:
                if through.get(row[1].strip(), 0) < year:
                    continue
                event = normalize(cache, row, reduction)
                if not start <= event.effective.replace("-", "") <= finish:
                    raise ValueError("Event outside requested calendar year")
                events.append(event)
    return deduplicate(events)


def verified_terms(path=TERMS):
    """An omitted row would otherwise look exactly like a day without an event."""
    data = path.read_bytes()
    if sha256(data).hexdigest() != TERMS_SHA256:
        raise ValueError("Unexpected TWSE terms fingerprint. Reconcile the data vintage before replay.")
    return data.decode("utf-8")


def read_terms(path=TERMS):
    return deduplicate(CorporateAction(**{
        k: v if k in ("symbol", "effective", "kind") else Decimal(v)
        for k, v in row.items()}) for row in csv.DictReader(verified_terms(path).splitlines()))


def apply_terms(bars, actions):
    """Chain prices forward at the first traded bar on or after each official date."""
    if not actions:
        return bars
    days = bars.date.to_numpy()
    unit = np.ones(len(bars))
    volume_unit = unit.copy()
    references = np.full(len(bars), np.nan)
    events = [None] * len(bars)
    for action in deduplicate(actions):
        i = int(days.searchsorted(action.effective))
        if i == 0 or i == len(days) or events[i] is not None:
            raise ValueError(f"Unmatched or overlapping event for {action.symbol} on {action.effective}")
        if h.money(bars.close.iloc[i-1]) != h.money(action.prior):
            raise ValueError(f"Pre-event close mismatch for {action.symbol} on {action.effective}")
        events[i] = action
        unit[i] = 1 / action.price_factor
        volume_unit[i] = float(action.replacement)
        references[i] = float(action.auction)
    unit = np.cumprod(unit) * bars.get("share_unit", 1)
    volume_unit = np.cumprod(volume_unit) * bars.get("share_unit", 1)
    comparable = bars[["open", "high", "low", "close"]].mul(unit, axis=0)
    indicators = h.features(comparable)
    return bars.assign(action=events, reference_price=references, comparison_unit=unit,
                       volume_unit=volume_unit, ema21=indicators.ema21 / unit, atr=indicators.atr / unit,
                       large_gap=indicators.large_gap, momentum_base=comparable.close.shift(20) / unit)


def adjust(panel, events):
    if not panel.adjusted:
        raise ValueError("Expected split-aware panel")
    by_code = {}
    for event in events:
        if event.symbol not in panel.bars:
            raise ValueError("Event outside pinned universe")
        by_code.setdefault(event.symbol, []).append(event)
    return replace(panel, bars={s: apply_terms(b, by_code.get(s, ())) for s, b in panel.bars.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--output", type=Path, default=TERMS)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    events = collect(PublicCache(args.cache, fetch=args.fetch))
    data = h.csv_text([asdict(event) for event in events]).encode()
    if args.output.resolve() == TERMS.resolve() and sha256(data).hexdigest() != TERMS_SHA256:
        raise ValueError("TWSE terms changed. Use --output outside the checkout to inspect this vintage.")
    if args.check:
        if args.output.read_bytes() != data:
            raise ValueError("TWSE terms differ from the saved file")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(data)
    print(f"Verified {len(events)} dated security events.")


if __name__ == "__main__":
    main()
