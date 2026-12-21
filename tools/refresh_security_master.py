# -*- coding: utf-8 -*-
"""
tools/refresh_security_master.py
================================================================================
重建終端「證券身分主檔」的權威補充檔 (data/security_master_instruments.json)。

為什麼需要它
------------
核心主檔 data/stock_official_sectors.json + data/name_map.json 只有 1,997 檔，
且只收 4 位數字代號：ETF (00878 / 00631L / 006208 / 00713 / 00929)、
特別股 (2881A) 全數缺席。終端因此無法區分「真實但未收錄」與「根本不存在」，
fail-closed 閘門只能覆蓋少數路由。

來源 (100% 官方，非手寫清單)
--------------------------
臺灣證券交易所 ISIN 查詢網 (isin.twse.com.tw)
  - strMode=2：上市證券
  - strMode=4：上櫃證券
每列欄位：證券代號/名稱、ISIN、上市日期、市場、產業別、CFI、備註。
以 CFI 分類過濾（ISO 10962）：
  - ES*：普通股 (ordinary shares)
  - EP*：特別股 (preferred shares)
  - CE*：ETF / ETN 等集合投資工具
  - EM*：存託憑證 (TDR)
排除權證 (R*)、債券 (D*)、其他衍生性商品。

輸出格式
--------
{
  "_meta": {"source": ..., "fetched_at": ..., "counts": {...}, "filters": [...]},
  "instruments": {"00878": {"name": ..., "board": ".TW", "cfi": "CEOJEU", "kind": "ETF"}}
}

用法
----
    python tools/refresh_security_master.py            # 寫入 data/
    python tools/refresh_security_master.py --dry-run  # 只印統計

Zero-emoji compliant.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone
from typing import Dict, Tuple

# 放在 config/ 而非 data/：data/ 被 .gitignore 忽略，主檔若只存在本機，
# 新環境就無法驗證任何代號 (終端只能全域 503)。config/ 受版本控管。
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(REPO_ROOT, "config", "security_master_instruments.json")

ISIN_URL = "https://isin.twse.com.tw/isin/C_public.jsp?strMode={mode}"
MARKETS = {"2": ".TW", "4": ".TWO"}
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_CODE_NAME_RE = re.compile(r"^(\d{4,6}[0-9A-Z]?)[\s\u3000]+(.+)$")

#: CFI 前綴 -> 工具類別。只收真正可交易的「證券」，權證/債券一律排除。
CFI_KINDS = {
    "ES": "STOCK",
    "EP": "PREFERRED",
    "CE": "ETF",
    "EM": "TDR",
}


def _fetch(mode: str, timeout: int = 45) -> str:
    req = urllib.request.Request(
        ISIN_URL.format(mode=mode),
        headers={"User-Agent": "Mozilla/5.0 (compatible; NexusQuantOS/security-master)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        try:
            return raw.decode("cp950")
        except UnicodeDecodeError:
            return raw.decode("big5hkscs", "replace")


def _cells(row_html: str):
    return [_TAG_RE.sub("", c).strip() for c in _CELL_RE.findall(row_html)]


def parse_isin_page(html: str, board: str) -> Tuple[Dict[str, dict], Dict[str, int]]:
    """解析一頁 ISIN 表，回傳 ({code: instrument}, 統計)。"""
    out: Dict[str, dict] = {}
    stats = {"rows": 0, "kept": 0, "other_cfi": 0, "unparsed": 0}
    for row_html in _ROW_RE.findall(html):
        cells = _cells(row_html)
        if len(cells) < 6:
            continue
        stats["rows"] += 1
        m = _CODE_NAME_RE.match(cells[0].replace("\u3000", " "))
        if not m:
            stats["unparsed"] += 1
            continue
        code, name = m.group(1), m.group(2).strip()
        cfi = cells[5].strip().upper()
        kind = CFI_KINDS.get(cfi[:2])
        if not kind:
            stats["other_cfi"] += 1
            continue
        out[code] = {
            "name": name,
            "board": board,
            "cfi": cfi,
            "kind": kind,
            "isin": cells[1].strip(),
        }
        stats["kept"] += 1
    return out, stats


def build() -> dict:
    instruments: Dict[str, dict] = {}
    sources = {}
    for mode, board in MARKETS.items():
        html = _fetch(mode)
        page, stats = parse_isin_page(html, board)
        sources[f"strMode={mode}"] = {"board": board, **stats, "url": ISIN_URL.format(mode=mode)}
        instruments.update(page)
    counts: Dict[str, int] = {}
    for meta in instruments.values():
        counts[meta["kind"]] = counts.get(meta["kind"], 0) + 1
    return {
        "_meta": {
            "source": "https://isin.twse.com.tw/isin/C_public.jsp (TWSE ISIN, 上市+上櫃)",
            "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "filters": ["CFI ES* 普通股", "CFI EP* 特別股", "CFI CE* ETF/ETN", "CFI EM* 存託憑證"],
            "counts": counts,
            "pages": sources,
            "note": (
                "此檔只提供『身分』(代號/名稱/板別/工具類別)，不含產業分類；"
                "產業仍以 data/stock_official_sectors.json 為準，本檔不覆蓋既有條目。"
            ),
        },
        "instruments": dict(sorted(instruments.items())),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Refresh the authoritative security identity master")
    ap.add_argument("--dry-run", action="store_true", help="print stats only, do not write")
    ap.add_argument("--out", default=OUT_PATH)
    args = ap.parse_args(argv)

    payload = build()
    meta = payload["_meta"]
    print(f"instruments: {len(payload['instruments'])}  counts: {meta['counts']}")
    for key in ("00878", "00631L", "006208", "00713", "00929", "2881A", "6488", "2330"):
        got = payload["instruments"].get(key)
        print(f"  {key:8s} -> {got['name'] if got else 'MISSING'}")
    if args.dry_run:
        return 0
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    tmp = f"{args.out}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    os.replace(tmp, args.out)
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
