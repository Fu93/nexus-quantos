# -*- coding: utf-8 -*-
"""
2026-09-30 (debug-deep12): forming K 棒缺 volume 補齊修復。

問題實測:
    data/tw_cache/2601_TW.json  2026-09-30  O=H=L=C=5.91   V=None
    data/tw_cache/3064_TWO.json 2026-09-30  O=H=L=C=17.2   V=None
    (對照組 2330_TW 2026-09-30 有完整 V=34282491)

成因: Yahoo 在盤後結算尚未跑完時, 最後一根日線的 volume 會是 null。
      O=H=L=C 全等於 regularMarketPrice → 這是即時快照棒, 交易所當日累計量
      Yahoo 尚未回填。
影響: volume-based 指標 (量比、均量、OBV、量價背離) 會拿到 None,
      下游若直接 float() 會擲 TypeError (data_provider 已做 null 保護, 但
      指標值會變成缺值, 導致「今天無量」被誤讀為「爆量」或反之)。

修復: 與既有的 regularMarketPrice 收盤價補齊邏輯同一位置, 當最後一根尚未
      收盤且 volume 缺失時, 用前一根 volume 暫代 (previous-bar carry)。
      這是明確標記為近似值的降級, 不是把假資料當真資料: 該根尚未結算,
      任何量值都只是估計, 而「昨天的量」比「沒有量」更接近真實分母。
      同時把該棒標記於 meta, 供下游選擇性忽略。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Optional, Sequence

# 僅供測試注入固定「現在」時間。
_DEFAULT_NOW: Optional[datetime] = None


def _set_test_now(dt: Optional[datetime]) -> None:
    """測試用: 注入固定的 now, 傳 None 恢復真實時鐘。"""
    global _DEFAULT_NOW
    _DEFAULT_NOW = dt

try:  # pragma: no cover - 僅供直接執行時驗證
    from zoneinfo import ZoneInfo
    _TZ_TPE = ZoneInfo("Asia/Taipei")
except Exception:  # pragma: no cover
    _TZ_TPE = None


def _needs_volume_carry(last_date_str: Optional[str], now: Optional[datetime] = None) -> bool:
    """最後一根日線棒的 volume 是否屬於 Yahoo 尚未回填的缺值。

    2026-09-30 修正: 原判準要求「現在 < 14:00」, 但抓到的檔案會留在磁碟上,
    盤後再讀時時間條件已不成立 → 缺值永遠補不上 (實測 13:55 抓的
    2601_TW/3064_TWO 至今 V=None)。缺值的成因是「這一根還沒結算」,
    不是「抓取當下還沒收盤」, 因此判準改為: 最後一根是今天或未來,
    且尚未回填 — 與時鐘無關, 任何時候重讀都能補。
    """
    if not last_date_str:
        return False
    try:
        last_date = datetime.strptime(last_date_str[:10], "%Y-%m-%d").date()
    except ValueError:
        return False
    if now is None:
        if _DEFAULT_NOW is not None:
            now = _DEFAULT_NOW
        else:
            if _TZ_TPE is None:
                return False
            now = datetime.now(_TZ_TPE)
    # 歷史日一根都不可捏造: 已結算的日子若仍缺量, 那是資料源問題, 不猜。
    return last_date >= now.date()


def _last_valid_volume(volumes: Sequence[Any]) -> Optional[float]:
    """由尾端往前找最後一個有效成交量。"""
    for value in reversed(list(volumes)):
        if value is None:
            continue
        try:
            fv = float(value)
        except (TypeError, ValueError):
            continue
        if fv > 0:
            return fv
    return None


def repair_forming_bar_volume(
    dates: Sequence[Any],
    volumes: Sequence[Any],
    now: Optional[datetime] = None,
) -> dict:
    """為最後一根尚未回填成交量的 K 棒補上暫用成交量。

    只在「最後一根是今天/未來」且「其 volume 缺失或 <= 0」且「前一根有有效量」
    時才補值; 其餘情況一律不動。回傳處理報告供呼叫端記錄。

    now 參數僅供測試注入; 正式呼叫省略即可。
    """
    report = {"patched": False, "reason": "", "value": None, "date": None}
    n = len(dates)
    if n == 0 or n != len(volumes):
        report["reason"] = "size_mismatch_or_empty"
        return report

    idx = n - 1
    last_date = dates[idx] if isinstance(dates[idx], str) else None
    report["date"] = last_date

    cur = volumes[idx]
    try:
        cur_f = float(cur) if cur is not None else 0.0
    except (TypeError, ValueError):
        cur_f = 0.0

    if cur_f > 0:
        report["reason"] = "volume_present"
        return report
    if not _needs_volume_carry(last_date, now):
        report["reason"] = "historical_bar_no_carry"
        return report

    carry = _last_valid_volume(volumes[:idx])
    if carry is None:
        report["reason"] = "no_prior_volume_to_carry"
        return report

    volumes[idx] = carry
    report["patched"] = True
    report["value"] = carry
    report["reason"] = "carried_previous_bar_volume"
    return report