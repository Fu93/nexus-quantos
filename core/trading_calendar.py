"""
交易日曆模組 (Trading Calendar)
================================
判斷台股是否為交易日，用於排程跳過週末與國定假日，避免空跑浪費 API 配額與運算。

判斷規則（依優先序）：
1. 週末（週六、週日）→ 非交易日
2. 內建台股休市日表（農曆春節、國定假日等）→ 非交易日
3. config/trading_calendar.json 的 extra_holidays（額外休市）→ 非交易日
4. config/trading_calendar.json 裝載 extra_trading_days（補班/特殊交易日）→ 回復為交易日

休市日表（config/trading_calendar.json）為唯一可維護來源：
當某年休市日有異動或補班，直接編輯該 JSON 即可，不需改碼。
"""

import json
import logging
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from core.market_time import market_today

logger = logging.getLogger(__name__)


def _atomic_write_json(target, payload: dict) -> None:
    """原子寫入 JSON, 失敗時不留半截 tmp 檔。

    2026-09-30 新增(debug-deep12): 本檔有兩處寫設定檔, 舊寫法在
    json.dump 中途出錯時會留下截斷的 .tmp —— 實測 config/ 底下已累積 3 個
    23 bytes 的殘檔, 內容停在 `{"extra_holidays": ` 就斷了。這些殘檔
    不會被清理, 且任何 `glob("*.json")` 掃描都會把它們算進去。

    用 BaseException 而非 Exception: KeyboardInterrupt / SystemExit 也必須
    清理, 否則 Ctrl-C 掉一個排程就留下一個垃圾檔。
    """
    import os as _os
    import threading as _th

    target = _os.fspath(target)
    _os.makedirs(_os.path.dirname(target) or ".", exist_ok=True)
    # tmp 檔名帶 pid/thread: 排程與手動觸發可能同時寫入,
    # 共用固定 tmp 名會互相覆寫/交錯成殘缺 JSON。
    tmp = f"{target}.{_os.getpid()}.{_th.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            _os.fsync(f.fileno())
        _os.replace(tmp, target)
    except BaseException:
        try:
            if _os.path.exists(tmp):
                _os.remove(tmp)
        except OSError:
            pass
        raise

# 專案根目錄（core/ 的上一層）
_PROJECT_ROOT = Path(__file__).parent.parent
# 休市日設定檔（可維護）
_CALENDAR_FILE = _PROJECT_ROOT / "config" / "trading_calendar.json"

# TWSE annual closures plus verified exceptional closures for these years.
# Historical years and exceptional openings are in config/trading_calendar.json.
_DEFAULT_HOLIDAYS = {
    # 2025
    "2025-01-01",  # 元旦 (週三)
    "2025-01-23", "2025-01-24",  # 僅交割
    "2025-01-27", "2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31",
    "2025-02-28",  # 和平紀念日 (週五)
    "2025-04-03", "2025-04-04",
    "2025-05-01",  # 勞動節 (週四)
    "2025-05-30",  # 端午節補假 (週五)
    "2025-09-29",  # 教師節補假 (週一)
    "2025-10-06",  # 中秋節 (週一)
    "2025-10-10",  # 國慶日 (週五)
    "2025-10-24",  # 光復節補假 (週五)
    "2025-12-25",  # 行憲紀念日 (週四)
    # 2026
    "2026-01-01",  # 元旦 (週四)
    "2026-02-12", "2026-02-13",  # 僅交割
    "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20",
    "2026-02-27",  # 和平紀念日補假 (週五)
    "2026-04-03", "2026-04-06",
    "2026-05-01",  # 勞動節 (週五)
    "2026-06-19",  # 端午節 (週五)
    "2026-07-10",  # 颱風休市
    "2026-09-25",  # 中秋節 (週五)
    "2026-09-28",  # 教師節 (週一)
    "2026-10-09",  # 國慶日補假 (週五)
    "2026-10-23",  # 颱風休市
    "2026-10-26",  # 光復節補假 (週一)
    "2026-12-25",  # 行憲紀念日 (週五)
    # 2027
    "2027-01-01",  # 元旦 (週五)
    "2027-02-02", "2027-02-03",  # 僅交割
    "2027-02-04", "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10",
    "2027-03-01",  # 和平紀念日補假 (週一)
    "2027-04-05", "2027-04-06",
    "2027-04-30",  # 勞動節補假 (週五)
    "2027-06-09",  # 端午節 (週三)
    "2027-09-15",  # 中秋節 (週三)
    "2027-09-28",  # 教師節 (週二)
    "2027-10-11",  # 國慶日補假 (週一)
    "2027-10-25",  # 光復節 (週一)
    "2027-12-24",  # 行憲紀念日補假 (週五)
    "2027-12-31",  # 翌年元旦補假 (週五)
}

# 尚未由證交所公布、屬預估的年度。`audit_default_holidays()` 會把這些年度的
# 條目標記出來, 避免預估值被當成權威資料。
_PREDICTED_HOLIDAY_YEARS: set[int] = set()
_PUBLISHED_FALLBACK_YEARS = {2025, 2026, 2027}


def audit_default_holidays() -> dict:
    """自我稽核內建休市表: 找出內部矛盾與預估年度。

    2026-09-30 新增(debug-deep12): 內建表是人手維護的, 出過實質錯誤 ——
      「2027-10-08 國慶日（週日）」實際 10/08 是週五 (國慶日 10/10 才是週日),
      憑空多出的條目會讓一個實際有交易的平日被誤判為休市, 排程整天漏掉。
      另一類問題是「週末日期被列入休市表」: 無害但冗餘, 且會讓維護者
      誤以為此表也管週末判定 (實際由 is_weekend() 負責)。

    Returns:
        dict: {
            "weekend_entries": [...],   # 週末卻列為休市日 (冗餘)
            "mislabeled": [...],        # 有註解但註解的星期與實際不符
            "predicted_years": [...],   # 尚未官方公布的預估年度
            "count": int,
        }
    """
    import re as _re

    problems = []
    weekend = []
    mislabeled = []
    predicted = []

    # 取本函式所在檔案的原始碼, 讀取每個日期的同行註解
    try:
        with open(__file__, "r", encoding="utf-8") as f:
            src = f.read()
    except OSError:
        src = ""

    for day in sorted(_DEFAULT_HOLIDAYS):
        dt = _parse_date(day)
        if dt is None:
            problems.append((day, "無法解析為日期"))
            continue
        if dt.weekday() >= 5:
            weekend.append(day)
        year = dt.year
        if year in _PREDICTED_HOLIDAY_YEARS:
            predicted.append(day)
        # 註解中的星期自我檢查
        if src:
            m = _re.search(r'"' + _re.escape(day) + r'"[^\n]*', src)
            line = m.group(0) if m else ""
            tail = line.split("#", 1)[1] if "#" in line else ""
            for w, idx in (("週一", 0), ("週二", 1), ("週三", 2),
                           ("週四", 3), ("週五", 4), ("週六", 5), ("週日", 6)):
                if w in tail:
                    if idx != dt.weekday():
                        mislabeled.append((day, w, f"週{['一','二','三','四','五','六','日'][dt.weekday()]}"))
                    break

    if weekend or mislabeled or problems:
        logger.warning(
            "內建休市表自我稽核發現問題: 週末冗餘 %d 筆, 星期註解錯誤 %d 筆, "
            "無法解析 %d 筆。詳見 audit_default_holidays() 輸出。",
            len(weekend), len(mislabeled), len(problems))

    return {
        "problems": problems,
        "weekend_entries": weekend,
        "mislabeled": mislabeled,
        "predicted_years": sorted(_PREDICTED_HOLIDAY_YEARS),
        "count": len(_DEFAULT_HOLIDAYS),
    }


# 快取解析結果，避免每次重讀檔案
_cache = {"holidays": None, "extra_trading": None}


def _parse_date(val) -> date:
    """把 'YYYY-MM-DD' 字串轉為 date；失敗回傳 None。"""
    try:
        return datetime.strptime(str(val), "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def _validate_config(document):
    if not isinstance(document, dict):
        raise ValueError("Expected a trading calendar object")
    for key in ("extra_holidays", "extra_trading_days", "extraordinary_closures"):
        values = document.get(key, [])
        if not isinstance(values, list):
            raise ValueError(f"Expected a list for {key}")
        for day in values:
            parsed = _parse_date(day)
            if parsed is None or parsed.isoformat() != day:
                raise ValueError(f"Invalid date in {key}")
    emergency = set(document.get("extraordinary_closures", []))
    if (not emergency <= set(document.get("extra_holidays", []))
            or emergency & set(document.get("extra_trading_days", []))
            or any(date.fromisoformat(d).weekday() >= 5 for d in emergency)):
        raise ValueError("Invalid emergency closure")
    if not isinstance(document.get("annual_schedules", {}), dict):
        raise ValueError("Invalid calendar schedules")
    years = document.get("historical_years", [])
    if not isinstance(years, list) or not all(type(year) is int and 1900 <= year <= 9999 for year in years):
        raise ValueError("Invalid historical coverage")
    return document


def _read_config():
    if not _CALENDAR_FILE.exists():
        return {}
    return _validate_config(json.loads(_CALENDAR_FILE.read_text(encoding="utf-8")))


def _load_calendar():
    """Combine published weekday closures with dated exceptions. Explicit opens win."""
    if _cache["holidays"] is not None:
        return _cache["holidays"], _cache["extra_trading"]
    try:
        config = _read_config()
    except (ValueError, OSError) as exc:
        logger.warning("Trading calendar unavailable, using built-in years: %s", exc)
        config = {}
    extra_trading = set(config.get("extra_trading_days", []))
    holidays = (_DEFAULT_HOLIDAYS | set(config.get("extra_holidays", []))) - extra_trading
    _cache.update(holidays=holidays, extra_trading=extra_trading, config=config)
    return holidays, extra_trading


def settlement_only_days(year: int) -> tuple[date, ...]:
    """Days with exchange settlement but no stock trading before Lunar New Year."""
    _load_calendar()
    schedule = _cache.get("config", {}).get("annual_schedules", {}).get(str(year))
    if not isinstance(schedule, dict):
        return ()
    try:
        days = tuple(date.fromisoformat(d) for d in schedule["settlement_only"])
        last = date.fromisoformat(schedule["last_before_lunar_new_year"])
        first = date.fromisoformat(schedule["first_after_lunar_new_year"])
        if (len(days) != 2 or not last < days[0] < days[1] < first
                or last.year != year or first.year != year or first.month > 3
                or not is_trading_day(last) or next_trading_day(last) != first
                or any(d.weekday() >= 5 or is_trading_day(d) for d in days)):
            return ()
        return days
    except (KeyError, TypeError, ValueError):
        return ()


def is_weekend(day: date) -> bool:
    """是否為週末（週六/週日）。weekday(): 0=週一 … 5=週六, 6=週日。"""
    return day.weekday() >= 5


def is_trading_day(day: date) -> bool:
    """判斷指定日期是否為台股交易日（週末與休市日皆為 False）。
    2026-09-29 修復(debug-deep9): extra_trading_days(補班/特殊交易日, 文件宣稱支援)
    舊碼永遠無法覆蓋週末 — 週末擋在檢查之前, 設定檔寫了週六補班日也不生效。
    改為 extra_trading 優先判定。"""
    holidays, extra_trading = _load_calendar()
    key = day.strftime("%Y-%m-%d")
    if key in extra_trading:
        return True
    if day.weekday() >= 5:
        return False
    return key not in holidays


def is_extraordinary_closure(day: date) -> bool:
    """A verified, unscheduled full-market closure, e.g. a typhoon."""
    _load_calendar()
    return day.isoformat() in _cache.get("config", {}).get("extraordinary_closures", [])


def is_trading_day_today() -> bool:
    """今天是否為交易日 (釘住 Asia/Taipei 時區日期)。"""
    return is_trading_day(market_today())


def has_calendar_coverage(day: date) -> bool:
    """A lone override in a file cannot certify an entire trading year."""
    _load_calendar()
    config = _cache.get("config", {})
    if day.year in _PUBLISHED_FALLBACK_YEARS:
        return True
    if (day.year not in config.get("historical_years", [])
            and not settlement_only_days(day.year)):
        return False
    # Reject orphaned metadata when the associated dates have been removed.
    months = {raw[5:7] for raw in _cache["holidays"] if raw[:4] == str(day.year)}
    return {"01", "02", "04", "10"} <= months


def current_session_day(now: datetime | None = None) -> date:
    """回傳台北時區 (UTC+8) 當前所屬的最新有效交易日。

    若台北今日為交易日則回傳今日；若逢週末或休市日，回傳最近一個交易日，
    避免跨時區或休市日在紙上帳本寫出不存在的成交日期。
    """
    from datetime import timezone
    taipei_tz = timezone(timedelta(hours=8))
    if now is None:
        today = datetime.now(taipei_tz).date()
    elif isinstance(now, datetime):
        today = (now.astimezone(taipei_tz) if now.tzinfo else now).date()
    else:
        today = now
    return today if is_trading_day(today) else previous_trading_day(today)


def previous_trading_day(day: date) -> date:
    """往前找最近一個交易日（不含當天）。"""
    probe = day - timedelta(days=1)
    while not is_trading_day(probe):
        probe -= timedelta(days=1)
    return probe


def next_trading_day(day: date) -> date:
    """往後找最近一個交易日（不含當天）。"""
    probe = day + timedelta(days=1)
    while not is_trading_day(probe):
        probe += timedelta(days=1)
    return probe


def next_pipeline_date(day: date) -> date:
    """下一個「需要執行每日排程」的交易日。"""
    return next_trading_day(day)


def _roc_ymd_to_ad(d_str: str) -> str:
    """TWSE holidaySchedule 的 Date 欄位 → 'YYYY-MM-DD'。

    2026-09-30 修復(debug-deep11): 官方端點回的是**民國 7 碼** 'YYYMMDD'
    (實測 '1150101' = 2026-01-01), 舊碼寫 `if len(d_str) == 8` → 條件永不成立,
    holidays 永遠是空集合 → `if holidays:` 不成立 → 函式直接 return False。
    **update_calendar_from_twse 從上線以來一次都沒有成功過**, 故交易日曆從未被官方
    校正: 實測 2026-09-28 (孔子誕辰/教師節, 官方有列) 被誤判為交易日, 而全市場
    494 個快取檔都沒有那根 K 棒。
    """
    s = str(d_str or "").strip()
    if len(s) == 7 and s.isdigit():          # 民國 YYYMMDD
        return f"{int(s[:3]) + 1911:04d}-{s[3:5]}-{s[5:7]}"
    if len(s) == 8 and s.isdigit():          # 西元 YYYYMMDD (防禦)
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return ""


def _is_tw_equity_cache_file(filename: str) -> bool:
    """Exclude overseas tickers, even if the code happens to be numeric."""
    return bool(re.fullmatch(r"[0-9]{4}(?:[._]TWO?)?\.json", filename))


def _scan_tw_market_data():
    """Count distinct local symbols that cover and that report each day."""
    from collections import Counter

    seen, covered = Counter(), Counter()
    stocks = {}
    today = market_today()
    cache_dir = _PROJECT_ROOT / "data" / "tw_cache"
    for path in sorted(cache_dir.glob("*.json")):
        if not _is_tw_equity_cache_file(path.name):
            continue
        try:
            values = json.loads(path.read_text(encoding="utf-8"))["dates"]
            if not isinstance(values, list) or not values:
                continue
            days = {date.fromisoformat(raw) for raw in values}
            if min(days).year < 1962 or max(days) > today:
                continue
        except (ValueError, KeyError, OSError, TypeError):
            continue
        stocks.setdefault(path.name[:4], set()).update(days)
    for days in stocks.values():
        seen.update(days)
        first, last = min(days), max(days)
        covered.update(first + timedelta(days=i) for i in range((last - first).days + 1))
    return seen, covered, len(stocks)


def _parse_schedule(data, expected_year=None):
    """Separate explicit market sessions, settlement-only days and closures.

    The OpenAPI feed uses ROC dates. The dated RWD table uses ISO dates. Some
    older RWD rows repeat the heading of the previous session but describe a
    settlement-only day. A last-session footnote can also name *later* closures.
    """
    if isinstance(data, dict):
        if (str(data.get("stat")).lower() != "ok"
                or data.get("fields") != ["日期", "名稱", "說明"]
                or not isinstance(data.get("data"), list)
                or data.get("total") != len(data["data"])):
            raise ValueError("Incomplete exchange schedule")
        records = data["data"]
    elif isinstance(data, list):
        records = []
        for item in data:
            if not isinstance(item, dict):
                raise ValueError("Invalid schedule record")
            session = _roc_ymd_to_ad(item["Date"])
            if item.get("Weekday") and item["Weekday"] != "一二三四五六日"[date.fromisoformat(session).weekday()]:
                raise ValueError("Inconsistent day of week")
            records.append((session, item["Name"], item["Description"]))
    else:
        raise ValueError("Missing exchange schedule")

    markers = {"國曆新年開始交易日": "first_session",
               "農曆春節前最後交易日": "last_before_lunar_new_year",
               "農曆春節後開始交易日": "first_after_lunar_new_year"}
    closed, settlements, opened, seen = set(), [], {}, set()
    year = expected_year
    for session, name, note in records:
        day = date.fromisoformat(session)
        year = year or day.year
        if (day.isoformat() != session or day.year != year or day in seen
                or not isinstance(name, str) or not name.strip() or not isinstance(note, str)):
            raise ValueError("Duplicate, mixed-year or malformed schedule record")
        seen.add(day)
        name, note = name.strip(), note.strip()
        # A 2021/22 row can be titled "last session" while explicitly naming
        # its own date as settlement-only. The 2027 last-session note names
        # two different dates and does not close the session itself.
        if ("市場無交易" in name and "交割" in name) or note.startswith(
                f"{day.month}月{day.day}日市場無交易"):
            settlements.append(day)
        elif name in markers:
            key = markers[name]
            if key in opened or day.weekday() > 4:
                raise ValueError("Conflicting opening markers")
            opened[key] = day
            continue
        elif not any(word in name + note for word in ("休市", "放假", "補假", "假日", "紀念日")):
            raise ValueError(f"Unclassified exchange event on {session}")
        if day.weekday() < 5:
            closed.add(session)

    settlements.sort()
    if len(opened) != 3 or len(settlements) != 2 or not closed:
        raise ValueError("Missing annual session markers or settlement days")
    if isinstance(data, dict) and not str(data.get("date", "")).startswith(str(year)):
        raise ValueError("Wrong schedule date")
    required = {(1, 1), (2, 28), (5, 1), (10, 10)}
    if year >= 2025:
        required.add((12, 25))
    if (not required <= {(d.month, d.day) for d in seen}
            or not any(d.month == 4 for d in seen) or len(closed) < 10):
        raise ValueError("Incomplete annual holiday coverage")
    first = opened["first_session"]
    last = opened["last_before_lunar_new_year"]
    reopen = opened["first_after_lunar_new_year"]
    if (not first < last < settlements[0] < settlements[1] < reopen
            or first.month != 1 or reopen.month > 3 or not any(day.month >= 10 for day in seen)
            or any(d.weekday() >= 5 for d in settlements)):
        raise ValueError("Invalid annual schedule boundaries")
    for n in range(1, first.day):
        day = date(year, 1, n)
        if day.weekday() < 5 and day.isoformat() not in closed:
            raise ValueError("Unaccounted weekday before first trading day")
    for offset in range(1, (reopen - last).days):
        day = last + timedelta(days=offset)
        if day.weekday() < 5 and day.isoformat() not in closed:
            raise ValueError("Missing Lunar New Year closure")
    summary = {key: value.isoformat() for key, value in opened.items()}
    summary["settlement_only"] = [d.isoformat() for d in settlements]
    return year, closed, summary


def _schedule_payload(year=None):
    import urllib.request as request
    if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        raise OSError("Calendar download disabled for offline sessions")
    if year is None:
        url = "https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule"
    else:
        # queryYear is ignored on this endpoint. Use a Gregorian date and
        # check the year on every row before changing the local calendar.
        url = f"https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?date={year:04d}0101&response=json"
    with request.urlopen(request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15) as response:
        if response.status != 200:
            raise OSError("Calendar request failed")
        return json.loads(response.read(512 * 1024).decode("utf-8-sig"))


def update_calendar_from_twse(year=None) -> bool:
    """Apply the entire published schedule or leave the previous file intact."""
    try:
        report_year, closed, summary = _parse_schedule(_schedule_payload(year), year)
        if year is None and report_year not in (market_today().year, market_today().year + 1):
            raise ValueError("Stale or out-of-range latest schedule")
        config = _read_config()
        opens = {summary[key] for key in ("first_session", "last_before_lunar_new_year",
                                          "first_after_lunar_new_year")}
        overrides = set(config.get("extra_trading_days", []))
        # An extraordinary closure can coincide with a scheduled opening.
        opens -= set(config.get("extraordinary_closures", []))
        if overrides & closed:
            raise ValueError("Published closure conflicts with a local open override")
        # Existing typhoon closures and other years are independent of this
        # annual report. Remove only dates explicitly marked as trading days.
        config["extra_holidays"] = sorted((set(config.get("extra_holidays", [])) | closed) - opens)
        config.setdefault("annual_schedules", {})[str(report_year)] = summary
        config["extra_trading_days"] = sorted(overrides | (opens & _DEFAULT_HOLIDAYS))
        _atomic_write_json(_CALENDAR_FILE, _validate_config(config))
        _cache["holidays"] = None
        logger.info("TWSE %s: %d closed weekdays, three session markers", report_year, len(closed))
        return True
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        logger.warning("TWSE calendar unchanged: %s", exc)
        return False


def backfill_calendar_from_market_data(min_coverage: int = 50, dry_run: bool = False):
    """Report potential gaps. A local download outage is not evidence of a holiday.

    Keep the legacy caller contract, but never change the official calendar
    from missing cache files. See scripts.verify_exchange_calendar for the
    independent check against the exchange's monthly trading records.
    """
    if type(min_coverage) is not int or min_coverage < 1:
        raise ValueError("min_coverage must be a positive integer")
    seen, covered, count = _scan_tw_market_data()
    missing, conflicts, insufficient = [], [], []
    for day in sorted(covered):
        if covered[day] < min_coverage:
            insufficient.append(day.isoformat())
        elif is_trading_day(day) and not seen[day]:
            missing.append(day.isoformat())
        elif not is_trading_day(day) and seen[day] >= min_coverage:
            conflicts.append(day.isoformat())
    if not dry_run and (missing or conflicts):
        logger.warning("Calendar check: %d local gaps, %d dates to review", len(missing), len(conflicts))
    return {
        "added": [], "skipped": [], "no_coverage": insufficient, "total_files": count,
        "missing_sessions": missing, "unexpected_sessions": conflicts,
    }


def get_trading_days(start_date: str, end_date: str):
    """
    取得區間內的所有交易日
    """
    s_date = _parse_date(start_date)
    e_date = _parse_date(end_date)
    if not s_date or not e_date:
        return []

    days = []
    curr = s_date
    while curr <= e_date:
        if is_trading_day(curr):
            days.append(curr)
        curr += timedelta(days=1)
    return days

if __name__ == "__main__":
    today = market_today()
    print(f"今天: {today} ({'交易日' if is_trading_day(today) else '休市/週末'})")
    print(f"上一個交易日: {previous_trading_day(today)}")
    print(f"下一個交易日: {next_trading_day(today)}")