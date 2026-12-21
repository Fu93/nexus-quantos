"""
排除清單 (Exclusion List)
==========================
全額交割股、下市股、暫停交易股等排除清單。
"""

from typing import Set, List, Optional


FULL_DELIVERY_LIST: Set[str] = set()


EXCLUSION_LIST: Set[str] = set()


def is_excluded(stock_id: str, as_of_date: Optional[str] = None) -> bool:
    """
    檢查股票是否在排除清單中。

    排除條件：
    - 全額交割股 / 變更交易方法
    - 交易所監管處置股票 (DISPOSITION，5分/20分盤撮合管制)
    - 下市/暫停交易
    - 管理股票
    """
    sid = str(stock_id).strip()
    if sid in EXCLUSION_LIST or sid in FULL_DELIVERY_LIST:
        return True
    try:
        from core.disposal_stock_engine import DisposalStockEngine
        disp = DisposalStockEngine().get_disposal_status(sid, as_of_date=as_of_date)
        if disp and (
            disp.get("is_disposal", False)
            or disp.get("is_disposed", False)
            or disp.get("disposal_level", 0) > 0
            or disp.get("level", 0) > 0
        ):
            return True
    except Exception:
        pass
    return False


def filter_excluded(stock_ids: List[str], as_of_date: Optional[str] = None) -> List[str]:
    """過濾掉排除清單中的股票"""
    return [sid for sid in stock_ids if not is_excluded(sid, as_of_date=as_of_date)]
