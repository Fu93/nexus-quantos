import requests
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any

_cache = {
    "timestamp": 0,
    "data": None
}

CACHE_TTL = 60  # seconds

_MARKET_OPEN_TIME = datetime.strptime("09:00:00", "%H:%M:%S").time()
_MARKET_CLOSE_TIME = datetime.strptime("13:30:00", "%H:%M:%S").time()


def _taipei_now() -> datetime:
    """台北牆鐘時間 (naive)。tzdata 不可用時回退固定 UTC+8（台灣無日光節約）。"""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Taipei")).replace(tzinfo=None)
    except Exception:
        try:
            return (datetime.now(timezone.utc) + timedelta(hours=8)).replace(tzinfo=None)
        except Exception:
            return datetime.now()


def _is_tw_session_open(now_tpe: Optional[datetime] = None) -> bool:
    """台股現貨是否正在交易時段（09:00–13:30，且當日為交易日）。

    2026-10-17 修復(獨立探針 probe_failclosed): 舊碼用 naive datetime.now()（機器本地時鐘）
    且只看 weekday() < 5 ——
      (1) 非台北時區機器上，台北 10:00 會被判成收盤（倫敦 03:00）、台北 20:00 判成開盤；
      (2) 國定休市日（如 config/trading_calendar.json 的 2026-10-09）若是平日，仍回報開盤。
    改為一律以台北時間 + core.trading_calendar 判定；日曆不可用時至少不得在週末宣稱開盤。
    """
    now_tpe = now_tpe or _taipei_now()
    try:
        from core.trading_calendar import is_trading_day
        if not is_trading_day(now_tpe.date()):
            return False
    except Exception:
        if now_tpe.weekday() >= 5:
            return False
    current_time = now_tpe.time()
    return _MARKET_OPEN_TIME <= current_time <= _MARKET_CLOSE_TIME

def get_realtime_index(include_ohlc: bool = True) -> Optional[Dict[str, Any]]:
    """
    Fetch real-time TAIEX index from TWSE MIS API with 60s caching.
    Args:
        include_ohlc: 是否額外抓取 OHLC 成交量補充資料（多一次 HTTP 請求，約慢 1-3 秒）。
                      戰情室等需要快速回應的呼叫請傳 False。
    Returns:
        dict containing:
        - index: current index (float)
        - change_pct: percentage change from yesterday (float)
        - volume_100m: estimated volume in 100 million NTD (float)
        - is_open: boolean if market is currently open
    """
    now = time.time()
    if _cache["data"] and (now - _cache["timestamp"]) < CACHE_TTL:
        return _cache["data"]

    try:
        url = 'https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=tse_t00.tw'
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept-Language': 'zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7',
        }
        resp = requests.get(url, headers=headers, timeout=5)
        resp.raise_for_status()
        data = resp.json()
        
        if "msgArray" not in data or not data["msgArray"]:
            return None
            
        info = data["msgArray"][0]
        
        # y: yesterday close, z: current price (if '-' use y or c?)
        # For index, if z is '-', market might not have updated or hasn't opened yet.
        y_str = info.get("y", "0")
        z_str = info.get("z", "-")
        tlong_str = info.get("v", info.get("tlong", "0"))  # fallback for volume
        
        yesterday_close = float(y_str) if y_str.replace('.', '', 1).isdigit() else 0.0
        
        if z_str == "-" or not z_str.replace('.', '', 1).isdigit():
            current_index = yesterday_close
        else:
            current_index = float(z_str)
            
        change_pct = 0.0
        if yesterday_close > 0:
            change_pct = ((current_index - yesterday_close) / yesterday_close) * 100
            
        # Parse volume (tlong is usually in NTD). Convert to 億 (100 million).
        volume_raw = float(tlong_str) if tlong_str.isdigit() else 0.0
        volume_100m = round(volume_raw / 100_000_000, 2)
        try:
            if include_ohlc:
                res_ohlc = requests.get("https://mis.twse.com.tw/stock/data/mis_ohlc_TSE.txt", timeout=3)
                if res_ohlc.status_code == 200:
                    tz = float(res_ohlc.json().get("staticObj", {}).get("tz", 0))
                    if tz > 0:
                        volume_100m = round(tz / 100_000_000, 2)
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
            # 2026-09-30: 裸 except 會把 KeyboardInterrupt / SystemExit 一起吞掉 ——
            #   盤中輪詢被 Ctrl-C 時會繼續跑下去, 無法中斷。
            #   這段只是「取大盤成交量的補充資訊」, 失敗就維持原值。
            pass
        
        # 2026-10-17 修復(獨立探針 probe_failclosed): 盤中判定不得依賴機器時區或只看星期幾，
        #   一律以台北時間 + 交易日曆判定（詳見 _is_tw_session_open 的說明）。
        is_open = _is_tw_session_open()
        
        result = {
            "index": round(current_index, 2),
            "change_pct": round(change_pct, 2),
            "volume_100m": volume_100m,
            "is_open": is_open,
            "timestamp": now,
        }
        
        _cache["timestamp"] = now
        _cache["data"] = result
        return result
        
    except Exception as e:
        print(f"Error fetching real-time TWSE index: {e}")
        return None


_tpex_cache = {
    "timestamp": 0,
    "data": None
}

def get_realtime_tpex() -> Optional[Dict[str, Any]]:
    """
    Fetch real-time TPEx index from TWSE/TPEx MIS API (otc_o00.tw) with 60s caching.
    """
    now = time.time()
    if _tpex_cache["data"] and (now - _tpex_cache["timestamp"]) < CACHE_TTL:
        return _tpex_cache["data"]

    try:
        url = 'https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=otc_o00.tw'
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept-Language': 'zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7',
        }
        resp = requests.get(url, headers=headers, timeout=5)
        resp.raise_for_status()
        data = resp.json()

        if "msgArray" not in data or not data["msgArray"]:
            return None

        info = data["msgArray"][0]
        y_str = info.get("y", "0")
        z_str = info.get("z", "-")
        yesterday_close = float(y_str) if y_str.replace('.', '', 1).isdigit() else 0.0

        if z_str == "-" or not z_str.replace('.', '', 1).isdigit():
            current_index = yesterday_close
        else:
            current_index = float(z_str)

        change_pct = 0.0
        if yesterday_close > 0:
            change_pct = ((current_index - yesterday_close) / yesterday_close) * 100

        result = {
            "index": round(current_index, 2),
            "change_pct": round(change_pct, 2),
            "yesterday_close": yesterday_close,
            "timestamp": now
        }
        _tpex_cache["timestamp"] = now
        _tpex_cache["data"] = result
        return result
    except Exception as e:
        print(f"Error fetching real-time TPEx index: {e}")
        return None