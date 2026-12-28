# -*- coding: utf-8 -*-
"""
api/services/terminal_symbol_guard.py
================================================================================
終端 API 的標的身分閘門 (Fail-Closed Symbol Identity Gate)
================================================================================
為什麼需要它
------------
舊版 /api/terminal/revenue_radar/9999 回傳 HTTP 200 與「中性」分析
(revenue 0.0 / z_score 0.0 / score 50.0 / rating "B 級 (中立)" / pit_compliant true)。
一間不存在的公司因此得到一個看起來經過計算的評等 —— 這不是缺資料，而是偽造測量。

本模組是「代號 -> 已識別證券」的單一入口：
- ``resolve_terminal_symbol(code)``：主檔 (core.securities_master) 內存在才回傳 Security，
  否則回傳 None。**不猜測、不補位**。
- ``symbol_refusal_payload(code, context=...)``：統一的拒絕 payload。

邊界契約 (documented contract)
------------------------------
1. 端點若「必須知道這是哪一檔證券」才能運算，先呼叫 ``resolve_terminal_symbol``。
2. 回傳 None -> HTTP 404 + ``symbol_refusal_payload``，不得回 200 中性值。
3. 已識別但資料不足 -> 呼叫端回 200 ``{"status": "DATA_UNAVAILABLE", "available": false}``
   (與 tests/test_terminal_api_fail_closed.py 既有慣例一致)，仍不得捏造分數/評等。
4. 主檔不完整時「拒絕」優於「捏造」：寧可對真實但未收錄的標的說查無資料，
   也不要用 0.0 / 50.0 讓畫面看起來正常。主檔覆蓋率是可獨立改善的前置條件。

Zero-emoji compliant.
"""
import json
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request
from starlette.requests import HTTPConnection

from core.securities_master import SecuritiesMaster, Security, normalize_token

#: 拒絕原因代碼 (前端與測試據此判定，不解析中文訊息)
SYMBOL_NOT_IDENTIFIED = "SYMBOL_NOT_IDENTIFIED"

#: 呼叫端根本沒有提供代號 (JSON body / query 欄位缺漏)。
#: 與「提供了但不存在的代號」區分：兩者都不分析，但原因不同，不能混為一談。
SYMBOL_NOT_SUPPLIED = "SYMBOL_NOT_SUPPLIED"

#: 主檔識別得出、但它不是可交易證券 (目前只有市場指數別名 TWII/TAIEX)。
#: 指數可以畫圖，但不能下單、建部位或進再平衡計畫。
SYMBOL_NOT_TRADABLE = "SYMBOL_NOT_TRADABLE"

#: 指數是「錯的主體」：可以畫指數走勢，但不能被當成一間公司去算營收、
#: 融資維持率或公司簡介。與 SYMBOL_NOT_TRADABLE 分開，因為下單與分析是
#: 兩種不同的拒絕理由，前端與審計必須能分辨。
SYMBOL_NOT_EQUITY = "SYMBOL_NOT_EQUITY"

#: 非個股但確實可被終端標繪的市場代號 (core.data_router 對 TWII 有明確支援)。
#: 它們不屬於證券主檔，若不放行，大盤 K 線會被誤判為「未知標的」。
NON_EQUITY_ALIASES = {
    "TWII": ("TAIEX", ".TW", "TWII"),
    "^TWII": ("TAIEX", ".TW", "TWII"),
    "TAIEX": ("TAIEX", ".TW", "TWII"),
}

#: 指數可以作為「主體」的路由 (不含公司基本面、籌碼或信用交易)。
#: 只放行真的在畫指數本身的路由：走勢圖與結構化 K 線資料。
#: 新增任何「指數也成立」的路由，必須在此登記並說明理由；其餘帶 {code}/
#: {symbol} 的終端路由預設只接受個股/ETF/特別股 (見 require_equity_symbol)。
INDEX_ALLOWED_PATH_TEMPLATES = frozenset({
    "/api/terminal/chart/{code}",
    "/api/terminal/chart_data/{code}",
})

#: JSON body 內承載台股身分的欄位 —— body 閘門的唯一真相。
#: 新增 body 代號欄位 (例如 ticker/stock_id) 必須同步加進來，否則
#: tests/test_terminal_execution_symbol_gate.py 的 OpenAPI 盤點測試會失敗。
BODY_SYMBOL_FIELDS = (
    "code",
    "symbol",
    "symbols",
    "symbol_x",
    "symbol_y",
    "sym_x",
    "sym_y",
    "etf_code",
)

#: 代表「一組」代號的欄位：空清單 = 未提供，不是「沒有標的」的合法輸入。
BODY_SYMBOL_LIST_FIELDS = ("symbols",)

#: 會下單 / 建部位 / 產生再平衡或執行計畫的路徑前綴。
#: 這些路徑上的 body 代號必須是「可交易」證券，指數一律拒絕。
EXECUTION_PATH_MARKERS = (
    "/order",
    "/position/",
    "/oms/",
    "/optimize_portfolio",
    "/execution/",
    "/mbo/",
)

#: 非台股 body 代號路由的明確豁免前綴 (crypto / 衍生品等)。空集合是常態。
#: 閘門只認台股主檔；若某路由的 symbol 本質上不是台股 (BTCUSDT …)，必須在此
#: 登記並寫明理由。OpenAPI 盤點測試會強制這件事 —— 讓「直接移除 app 層依賴」
#: 成為最麻煩的解法，而不是最簡單的解法。
BODY_SYMBOL_EXEMPT_PREFIXES: tuple = ()

#: 可識別但不可交易的 Security.kind。
TRADABLE_EXCLUDED_KINDS = frozenset({"INDEX"})


class SymbolNotIdentified(Exception):
    """未知或未提供的標的。由 app 層的 exception handler 轉成 404 + 標準 payload。

    ``reason`` 區分 SYMBOL_NOT_IDENTIFIED (提供了但主檔查無) 與
    SYMBOL_NOT_SUPPLIED (呼叫端沒給，伺服器也不得自行代入預設代號)。
    """

    def __init__(self, code: Any, context: str = "", *, reason: str = SYMBOL_NOT_IDENTIFIED):
        self.code = code
        self.context = context
        self.reason = reason
        super().__init__(f"{reason}: {code} ({context})")


class SymbolRegistryUnavailable(Exception):
    """主檔載入失敗：無法驗證身分，不得謊稱「此代號不存在」。轉成 503。"""

    def __init__(self, context: str = ""):
        self.context = context
        super().__init__("SECURITY_MASTER_UNAVAILABLE")


def registry_unavailable_payload(context: str = "") -> Dict[str, Any]:
    return {
        "status": "DATA_UNAVAILABLE",
        "available": False,
        "reason": "SECURITY_MASTER_UNAVAILABLE",
        "context": context,
        "detail": "證券主檔未載入，無法驗證代號身分；拒絕以猜測放行或拒絕。",
    }


def resolve_terminal_symbol(code: Any) -> Optional[Security]:
    """把請求中的代號解析成主檔內的唯一證券；無法識別時回傳 None (絕不猜測)。"""
    if code is None:
        return None
    try:
        token = normalize_token(code)
    except Exception:
        return None
    if not token:
        return None
    master = SecuritiesMaster.get()
    if len(master) == 0:
        # 主檔載入失敗：無法驗證身分時不得放行，交由呼叫端回 503。
        return None
    return master.lookup(token)


def master_is_loaded() -> bool:
    """主檔是否可用 (區分「代號不存在」與「主檔沒載入」兩種拒絕)。"""
    try:
        return len(SecuritiesMaster.get()) > 0
    except Exception:
        return False


def resolve_terminal_alias(code: Any) -> Optional[Security]:
    """把市場指數別名解析成唯一的 INDEX Security；非別名回 None。

    這是 NON_EQUITY_ALIASES 的唯一讀取點：搜尋、解析與路徑閘門都走這裡，
    因此不會出現「resolve 404 但分析端點接受」的分裂行為。
    """
    try:
        token = normalize_token(code)
    except Exception:
        return None
    if not token:
        return None
    alias = NON_EQUITY_ALIASES.get(token)
    if not alias:
        return None
    # code = 下游資料層認得的正規代號 (TWII)，name 才是顯示名 (TAIEX)。
    # 這樣 TAIEX/^TWII 不會走到一條只有 TWII 才有的資料路徑。
    return Security(code=alias[2], name=alias[0], board=alias[1], sector="", kind="INDEX")


def require_terminal_symbol(code: Any, *, context: str = "") -> Security:
    """閘門本體：可識別就回 Security，否則丟出 SymbolNotIdentified。

    只證明「這是什麼」，不判斷它適不適合作為某個分析的主體。
    """
    if not master_is_loaded():
        raise SymbolRegistryUnavailable(context)
    sec = resolve_terminal_symbol(code)
    if sec is not None:
        return sec
    alias = resolve_terminal_alias(code)
    if alias is not None:
        return alias
    raise SymbolNotIdentified(code, context)


def require_equity_symbol(code: Any, *, context: str = "") -> Security:
    """個股/ETF/特別股主體：指數不是可分析的「公司」。

    指數有價格，卻沒有營收、融資餘額或公司簡介。讓它進入 equity analytics
    的結果只能是 0.0 或中性評等，也就是偽造測量；因此在主體層就拒絕。
    指數專屬路由 (見 INDEX_ALLOWED_PATH_TEMPLATES) 仍使用
    require_terminal_symbol。
    """
    sec = require_terminal_symbol(code, context=context)
    if sec.kind in TRADABLE_EXCLUDED_KINDS:
        raise SymbolNotIdentified(code, context, reason=SYMBOL_NOT_EQUITY)
    return sec


def require_tradable_symbol(code: Any, *, context: str = "") -> Security:
    """身分合法 **且** 可交易。指數別名 (TWII/TAIEX) 只能畫圖，不能下單。"""
    sec = require_terminal_symbol(code, context=context)
    if sec.kind in TRADABLE_EXCLUDED_KINDS:
        raise SymbolNotIdentified(code, context, reason=SYMBOL_NOT_TRADABLE)
    from core.trading_constants import is_foreign_currency_etf
    if is_foreign_currency_etf(sec.code):
        raise HTTPException(status_code=409, detail="UNSUPPORTED_QUOTE_CURRENCY")
    return sec


def require_supplied_symbol(
    code: Any, *, context: str, field: str = "symbol", tradable: bool = False
) -> Security:
    """body/query 版本的身分閘門：先確認呼叫端真的給了代號，再驗證身分。

    為什麼不能只靠 Pydantic 預設值：``symbol: str = "2330"`` 會讓 `{}` 這種
    空 body 看起來「有指定標的」，於是端點對著台積電跑完整套分析，回傳一份
    呼叫端從未要求的排程。缺少欄位必須是「拒絕」，不是「代入預設值」。

    ``tradable=True`` 用於下單/部位/再平衡：索引別名不得建立虛構部位。
    """
    if code is None or (isinstance(code, str) and not code.strip()):
        raise SymbolNotIdentified(
            code, f"{context}:{field}", reason=SYMBOL_NOT_SUPPLIED
        )
    resolver = require_tradable_symbol if tradable else require_equity_symbol
    return resolver(code, context=f"{context}:{field}")


def require_supplied_symbols(
    values: Any,
    *,
    context: str,
    field: str = "symbols",
    tradable: bool = False,
) -> list:
    """代號清單版本：None/空清單/空白元素都是「未提供」，逐一驗證身分。

    需求端 (optimize / rebalance) 必須用這個函式，而不是 ``symbols or [預設清單]``；
    伺服器不得替呼叫端補上任何觀察清單。
    """
    if values is None:
        raise SymbolNotIdentified(None, f"{context}:{field}", reason=SYMBOL_NOT_SUPPLIED)
    if isinstance(values, (str, bytes)):
        values = [values]
    if not isinstance(values, (list, tuple, set)):
        raise SymbolNotIdentified(values, f"{context}:{field}", reason=SYMBOL_NOT_IDENTIFIED)
    items = list(values)
    if not items:
        raise SymbolNotIdentified(None, f"{context}:{field}", reason=SYMBOL_NOT_SUPPLIED)
    out = []
    for item in items:
        if item is None or (isinstance(item, str) and not item.strip()):
            raise SymbolNotIdentified(item, f"{context}:{field}", reason=SYMBOL_NOT_SUPPLIED)
        resolver = require_tradable_symbol if tradable else require_equity_symbol
        out.append(resolver(item, context=f"{context}:{field}"))
    return out


async def require_terminal_symbols_from_body(request: HTTPConnection) -> None:
    """APIRouter 層依賴：任何 JSON body 內的代號先過身分閘門。

    路徑閘門只覆蓋 ``{code}``/``{symbol}``；body 內的代號 (order.code、
    optimize.symbols、rebalance.symbols …) 若逐條手工檢查，新增端點就會漏。
    這裡一次覆蓋整個 terminal router：新端點只要用 ``code``/``symbol``/
    ``symbols`` 等欄位，預設就被擋。

    使用 HTTPConnection 以相容 WebSocket 路由（非 HTTP scope 直接跳過 body 讀取）。
    只讀頂層欄位，刻意不遞迴進 ``context`` 等自由格式 dict —— FDC3 的 context
    可能攜帶非台股識別碼，遞迴會把合法的 intent 誤殺。
    """
    if request.scope.get("type") != "http" or not isinstance(request, Request):
        return
    if (request.method or "").upper() in ("GET", "HEAD", "OPTIONS"):
        return
    content_type = (request.headers.get("content-type") or "").lower()
    if "json" not in content_type:
        return
    from api.middleware.security import _BodyTooLargeError
    try:
        raw = await request.body()
    except _BodyTooLargeError:
        raise
    except Exception:
        return
    if not raw or not raw.strip():
        return
    try:
        payload = json.loads(raw)
    except Exception:
        # 壞 JSON 交由 endpoint/Pydantic 回 422，不在閘門製造 500。
        return
    if not isinstance(payload, dict):
        return

    context = str(getattr(getattr(request, "url", None), "path", "") or "terminal")
    if any(context.startswith(prefix) for prefix in BODY_SYMBOL_EXEMPT_PREFIXES):
        return
    tradable = any(marker in context for marker in EXECUTION_PATH_MARKERS)
    for field in BODY_SYMBOL_FIELDS:
        if field not in payload:
            continue
        value = payload[field]
        if value is None:
            continue
        if field in BODY_SYMBOL_LIST_FIELDS or isinstance(value, (list, tuple, set)):
            require_supplied_symbols(value, context=context, field=field, tradable=tradable)
        elif isinstance(value, str) and not value.strip():
            raise SymbolNotIdentified(value, f"{context}:{field}", reason=SYMBOL_NOT_SUPPLIED)
        else:
            resolver = require_tradable_symbol if tradable else require_equity_symbol
            resolver(value, context=f"{context}:{field}")


async def require_terminal_symbol_from_path(request: HTTPConnection) -> None:
    """APIRouter 層依賴：任何帶 {code} / {symbol} 路徑參數的終端路由先過閘門。

    以 router dependencies 一次覆蓋全部 symbol-bearing 路由，避免日後新增端點
    又漏掉身分檢查 (單一擁有者，而非 30+ 份手工拷貝)。
    """
    params = getattr(request, "path_params", None) or {}
    scope = getattr(request, "scope", None) or {}
    route = scope.get("route") if isinstance(scope, dict) else None
    template = str(getattr(route, "path", "") or "")
    url = getattr(request, "url", None)
    context = str(url.path) if url is not None else ""
    resolver = (
        require_terminal_symbol
        if template in INDEX_ALLOWED_PATH_TEMPLATES
        else require_equity_symbol
    )
    for key in ("code", "symbol"):
        value = params.get(key)
        if value:
            resolver(value, context=context or key)


def symbol_refusal_payload(
    code: Any, *, context: str, reason: str = SYMBOL_NOT_IDENTIFIED
) -> Dict[str, Any]:
    """未知/未提供標的的標準拒絕 payload (HTTP 404)。

    欄位刻意與偽造版本互斥：不含 score / rating / pead_status / z_score，
    呼叫端不可能誤讀成「已計算完成」。
    """
    token = ""
    try:
        token = normalize_token(code)
    except Exception:
        token = str(code or "")
    if reason == SYMBOL_NOT_SUPPLIED:
        detail = (
            f"呼叫端未提供 {context}；伺服器不得代入預設代號進行分析"
            "(未指定標的 ≠ 台積電)。"
        )
    elif reason == SYMBOL_NOT_EQUITY:
        detail = (
            f"代號 '{token}' 是市場指數，不是個股/ETF/特別股；指數沒有營收、"
            "融資餘額或公司簡介，不能作為公司分析的主體。請改用指數走勢端點。"
        )
    elif reason == SYMBOL_NOT_TRADABLE:
        detail = (
            f"代號 '{token}' 是市場指數/非交易證券，不能用於下單、部位或再平衡；"
            "拒絕建立虛構部位。"
        )
    else:
        detail = (
            f"代號 '{token}' 不在證券主檔內，無法識別為唯一上市/上櫃證券；"
            "拒絕提供分析 (不以 0.0 或中性評等代替未知資料)。"
        )
    return {
        "status": "not_found",
        "available": False,
        "reason": reason,
        "code": token,
        "context": context,
        "source": "core.securities_master",
        "detail": detail,
    }


def data_unavailable_payload(
    code: Any,
    *,
    context: str,
    reason: str,
    missing: Optional[list] = None,
    detail: str = "",
) -> Dict[str, Any]:
    """已識別但資料不足的標準 payload (HTTP 200，status=DATA_UNAVAILABLE)。"""
    token = ""
    try:
        token = normalize_token(code)
    except Exception:
        token = str(code or "")
    return {
        "status": "DATA_UNAVAILABLE",
        "available": False,
        "reason": reason,
        "code": token,
        "context": context,
        "missing": list(missing or []),
        "source": "core.securities_master",
        "detail": detail or "標的已識別，但必要資料不足，無法計算。",
    }


__all__ = [
    "SYMBOL_NOT_IDENTIFIED",
    "SYMBOL_NOT_SUPPLIED",
    "SYMBOL_NOT_TRADABLE",
    "SYMBOL_NOT_EQUITY",
    "NON_EQUITY_ALIASES",
    "INDEX_ALLOWED_PATH_TEMPLATES",
    "resolve_terminal_alias",
    "require_equity_symbol",
    "BODY_SYMBOL_FIELDS",
    "BODY_SYMBOL_LIST_FIELDS",
    "EXECUTION_PATH_MARKERS",
    "BODY_SYMBOL_EXEMPT_PREFIXES",
    "SymbolNotIdentified",
    "SymbolRegistryUnavailable",
    "resolve_terminal_symbol",
    "require_terminal_symbol",
    "require_tradable_symbol",
    "require_supplied_symbol",
    "require_supplied_symbols",
    "require_terminal_symbol_from_path",
    "require_terminal_symbols_from_body",
    "master_is_loaded",
    "symbol_refusal_payload",
    "data_unavailable_payload",
    "registry_unavailable_payload",
]
