# -*- coding: utf-8 -*-
"""
core/securities_master.py
台股證券主檔 (Security Master) — 終端命令列的代碼/名稱解析層。

為什麼需要它
------------
彭博終端的命令列第一件事是「把使用者打的字解析成唯一證券」(`TSMC <Equity>` → 2330 TT)。
舊版 T-Terminal 的命令列把任何第一個詞都當成代碼 (`FOO GP` 會去載入一檔不存在的 FOO)，
也無法用中文名稱查詢。本模組提供：

- ``search(q)``：代碼前綴 / 中文名稱前綴 / 名稱包含 的排序查詢 (給自動完成用)
- ``resolve(token)``：把「2330」「台積電」「２３３０」「2330.TW」解析成唯一代碼；
  模稜兩可或查無此證券時誠實回傳 ``None``，絕不猜測。

資料來源 (唯讀，皆為既有正式檔案)
--------------------------------
1. ``data/stock_official_sectors.json``：代碼 → {name, board, sector_code, sector_name}
2. ``data/name_map.json``：代碼 → {name, board} (主檔缺漏時的補充)
3. ``config/security_master_instruments.json`` 提供 ISIN 市場與商品類型。

Zero-emoji compliant.
"""
from __future__ import annotations

import json
import re
import threading
import unicodedata
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
from core.paths import DATA_DIR

#: 台股證券代碼的合法外型：4~6 位數字，可帶 1 個英文字尾 (如 ETF 00631L、特別股 2881A)
_CODE_RE = re.compile(r"^\d{4,6}[A-Z]?$")
_BOARD_SUFFIX_RE = re.compile(r"\.(TW|TWO)$")


@dataclass(frozen=True)
class Security:
    code: str
    name: str
    board: str = ""          # ".TW" 上市 / ".TWO" 上櫃
    sector: str = ""
    #: STOCK / ETF / PREFERRED / TDR（來源：TWSE ISIN 的 CFI 分類）；主檔舊條目為空字串
    kind: str = ""

    @property
    def market(self) -> str:
        return {".TW": "TWSE", ".TWO": "TPEx"}.get(self.board, "")

    def to_dict(self) -> Dict[str, str]:
        d = asdict(self)
        d["symbol"] = self.code
        d["market"] = self.market
        from core.trading_constants import is_foreign_currency_etf
        if is_foreign_currency_etf(self.code):
            d["quote_restriction"] = "UNSUPPORTED_QUOTE_CURRENCY"
        return d


def normalize_token(raw: str) -> str:
    """命令列字詞正規化：全形轉半形、去空白、轉大寫、去 .TW/.TWO 後綴、臺→台。"""
    if raw is None:
        return ""
    s = unicodedata.normalize("NFKC", str(raw)).strip().upper()
    s = _BOARD_SUFFIX_RE.sub("", s)
    return s.replace("臺", "台")


def looks_like_code(token: str) -> bool:
    return bool(_CODE_RE.match(normalize_token(token)))


class SecuritiesMaster:
    """行程內單例的證券主檔。檔案只讀一次；``reload()`` 可強制重讀。"""

    _instance: Optional["SecuritiesMaster"] = None
    _lock = threading.Lock()

    def __init__(self, records: Optional[Dict[str, Security]] = None):
        self._by_code: Dict[str, Security] = records if records is not None else self._load()
        # 名稱索引 (正規化後) — 用於中文名稱解析
        self._by_name: Dict[str, List[Security]] = {}
        for sec in self._by_code.values():
            self._by_name.setdefault(normalize_token(sec.name), []).append(sec)

    # ------------------------------------------------------------------ load
    @staticmethod
    def _read_json(path: Path) -> dict:
        if not path.exists():
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @classmethod
    def _load(cls) -> Dict[str, Security]:
        out: Dict[str, Security] = {}
        official = cls._read_json(DATA_DIR / "stock_official_sectors.json")
        names = cls._read_json(DATA_DIR / "name_map.json")
        for code in set(official) | set(names):
            o = official.get(code) or {}
            n = names.get(code) or {}
            name = str(o.get("name") or n.get("name") or "").strip()
            if not name:
                continue
            c = normalize_token(code)
            out[c] = Security(
                code=c,
                name=name,
                board=str(o.get("board") or n.get("board") or ""),
                sector=str(o.get("sector_name") or ""),
            )

        # 2026-10-20 (身分主檔覆蓋率): 官方產業檔只收 4 位數字代號 (1,997 檔)，
        #   ETF (00878/00631L/006208/00713/00929)、特別股 (2881A) 全數缺席，
        #   使 fail-closed 閘門無法分辨「真實但未收錄」與「不存在」。
        #   config/security_master_instruments.json 由 tools/refresh_security_master.py
        #   從 TWSE ISIN (上市+上櫃) 以 CFI 分類重建，只補身分，不改既有產業。
        #   (放 config/ 是因為 data/ 被 gitignore：若只存在本機，新環境會完全不認得代號。)
        extra = cls._read_json(REPO_ROOT / "config" / "security_master_instruments.json")
        for code, meta in (extra.get("instruments") or {}).items():
            c = normalize_token(code)
            if not c or not isinstance(meta, dict):
                continue
            local = out.get(c)
            name = local.name if local else str(meta.get("name") or "").strip()
            board = str(meta.get("board") or "")
            if not name or (local and local.board and local.board != board):
                # A conflicting local venue can remain searchable. Do not
                # authorize a download by assigning it a different market's type.
                continue
            out[c] = Security(code=c, name=name, board=board, sector=local.sector if local else "",
                              kind=str(meta.get("kind") or ""))
        return out

    @classmethod
    def get(cls) -> "SecuritiesMaster":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def reload(cls) -> "SecuritiesMaster":
        with cls._lock:
            cls._instance = cls()
        return cls._instance

    # ----------------------------------------------------------------- query
    def __len__(self) -> int:
        return len(self._by_code)

    def all_codes(self) -> List[str]:
        return list(self._by_code.keys())

    def lookup(self, code: str) -> Optional[Security]:
        return self._by_code.get(normalize_token(code))

    def search(self, q: str, limit: int = 10) -> List[Security]:
        """排序查詢：代碼完全相符 > 名稱完全相符 > 代碼前綴 > 名稱前綴 > 名稱包含。"""
        token = normalize_token(q)
        if not token:
            return []
        limit = max(1, min(int(limit), 50))
        ranked = []
        for sec in self._by_code.values():
            name = normalize_token(sec.name)
            if sec.code == token:
                rank = 0
            elif name == token:
                rank = 1
            elif sec.code.startswith(token):
                rank = 2
            elif name.startswith(token):
                rank = 3
            elif token in name:
                rank = 4
            else:
                continue
            ranked.append((rank, len(sec.code), sec.code, sec))
        ranked.sort(key=lambda t: t[:3])
        return [t[3] for t in ranked[:limit]]

    def resolve(self, token: str) -> Optional[str]:
        """把一個命令列字詞解析成唯一證券代碼；無法唯一決定時回傳 None (不猜)。

        規則：
        1. 主檔內的代碼 → 該代碼
        2. 名稱完全相符且唯一 → 該代碼
        3. 名稱前綴唯一相符 (例：「聯發」→ 2454) → 該代碼
        4. 外型合法但主檔沒有的代碼 (新上市、權證主檔未收錄) → 照原樣放行，
           由下游資料端點誠實回報「查無資料」，而非在這裡擋掉真實證券
        """
        t = normalize_token(token)
        if not t:
            return None
        if t in self._by_code:
            return t
        exact = self._by_name.get(t) or []
        if len(exact) == 1:
            return exact[0].code
        if not exact:
            prefix = [s for s in self._by_code.values() if normalize_token(s.name).startswith(t)]
            if len(prefix) == 1:
                return prefix[0].code
        if _CODE_RE.match(t):
            return t
        return None
