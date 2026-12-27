# -*- coding: utf-8 -*-
"""
core/market_time.py — 時間戳時區釘住層 (讀寫兩側統一時區語義)
================================================================================
背景(2026-09-28 深度除錯定案):
  訊號時間戳以 naive 牆鐘字串存儲 (crypto_futures 用 time.strftime/datetime.now()),
  解析端用 .timestamp() 還原 epoch — 兩端都隱式依賴「機器當下時區」。
  機器跑在 Europe/London (BST/GMT 切換), 風險:
    1. DST 切換日(10月最後週日/3月最後週日)之後重結算跨季訊號 → 偏移 1 根 1h K。
    2. 專案若遷移到其他時區機器 (如 Asia/Taipei) → 歷史訊號整批偏移 7-8 小時,
       forward_validate/paper_logger 的 K 線對齊全毀。
定案: 讀寫兩側全部釘住 Europe/London — 即既有資料的寫入慣例, 對歷史資料零位移;
      此後不受 DST 切換與機器時區影響。
降級: tzdata 缺失 (zoneinfo 不可用) 時回退機器本地 = 原行為, 時間層不成為新故障點。
注意: 訊號時間戳 ↔ epoch 的對齊固定在 PIN_ZONE (Europe/London)，以維持歷史資料零位移。
      大盤/排程的營業日語義另外用 MARKET_ZONE (Asia/Taipei) 的 market_now()/market_today()，
      兩者刻意分開：歷史訊號不能改時區，決策日必須用台北日。
"""
from datetime import date, datetime, timedelta, timezone

PIN_ZONE = "Europe/London"   # 與既有資料寫入慣例一致 (機器原時區); 勿改, 改了歷史訊號會位移
# 台股營運日/排程語義用明確台北時區。與上面的訊號時間戳是兩件事：
#   歷史訊號必須留在 Europe/London 才不會位移；決策日、排程小時、備份日期
#   則必須用台北日，否則倫敦機器在台北 00:00–08:00 會拿到前一天的日期。
MARKET_ZONE = "Asia/Taipei"


def _zone():
    """回傳釘住時區; tzdata 不可用 → None (呼叫端降級機器本地)"""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(PIN_ZONE)
    except Exception:
        return None


def epoch_ms(ts_str, fmt="%Y-%m-%d %H:%M"):
    """牆鐘字串(釘住時區語義) → epoch 毫秒; 解析失敗回 None (呼叫端自行降級)"""
    try:
        dt = datetime.strptime(ts_str, fmt)
    except Exception:
        return None
    z = _zone()
    if z is not None:
        return int(dt.replace(tzinfo=z).timestamp() * 1000)
    return int(dt.timestamp() * 1000)   # 降級: 原機器本地行為


def _market_zone():
    """台北時區；tzdata 缺失時用固定 UTC+8 (台灣無 DST)，不退回機器本地。"""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(MARKET_ZONE)
    except Exception:
        return timezone(timedelta(hours=8), name=MARKET_ZONE)


def market_now():
    """現在時刻 → 明確台北時區的 aware datetime (排程/決策日唯一來源)。"""
    return datetime.now(timezone.utc).astimezone(_market_zone())


def market_today():
    """台北營業日 (date)；勿再用 datetime.date.today() 取決策日。"""
    return market_now().date()


def parse_as_of_date(value: str | date) -> date:
    """Require a complete Taiwan calendar date, never truncate a timestamp or suffix."""
    if type(value) is date:
        return value
    if isinstance(value, str):
        try:
            day = date.fromisoformat(value)
            if value == day.isoformat():
                return day
        except ValueError:
            pass
    raise ValueError(f"INVALID_AS_OF_DATE: {value!r}")


def market_now_str(fmt="%Y-%m-%d %H:%M"):
    """現在時刻 → 台北時區字串。"""
    return market_now().strftime(fmt)


def now_str(fmt="%Y-%m-%d %H:%M"):
    """現在時刻 → 釘住時區牆鐘字串 (所有訊號/記錄寫入點統一用此, 勿再直接 datetime.now())"""
    z = _zone()
    if z is not None:
        return datetime.now(timezone.utc).astimezone(z).strftime(fmt)
    return datetime.now().strftime(fmt)


def now_naive():
    """現在時刻 → 釘住時區的 naive datetime (供與既有 naive 欄位做差值運算, 如冷卻檢查)"""
    z = _zone()
    if z is not None:
        return datetime.now(timezone.utc).astimezone(z).replace(tzinfo=None)
    return datetime.now()


def epoch_to_str(ms, fmt="%Y-%m-%d %H:%M"):
    """epoch 毫秒 → 釘住時區牆鐘字串 (epoch_to_str(epoch_ms(s)) == s, 互逆)"""
    z = _zone()
    if z is not None:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).astimezone(z).strftime(fmt)
    return datetime.fromtimestamp(ms / 1000.0).strftime(fmt)
