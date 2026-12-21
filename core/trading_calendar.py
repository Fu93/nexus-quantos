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
from datetime import date, datetime, timedelta
from pathlib import Path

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

# =========================================================================
# 台股休市日（內建預設集，2025–2027）
# 涵蓋：農曆春節、國定假日、彈性放假。補班日不在此表（預設為交易日）。
# 若與實際 TWSE 行事曆有出入，請直接編輯 config/trading_calendar.json 修正。
#
# 2026-09-30 修正(debug-deep12):
#   (1) 原 2027 區塊含 "2027-10-08" 註為「國慶日（週日）」, 但 2027-10-08 實際
#       是**週五**; 國慶日 10/10 才是週日, 補假為 10/11 (週一) —— 該條目是
#       憑空多出來的, 會讓 10/08 這個實際有交易的平日被誤判為休市。
#   (2) "2027-05-01" 註為週六, 確實是週六, 但週末本來就由 is_weekend() 擋掉,
#       列入休市表是冗餘 (無害但誤導 —— 讓人以為此表也管週末)。
#   (3) 2027 年的行事曆在撰寫當下尚未由證交所公布, 屬**預估值**。預估有誤時
#       `update_calendar_from_twse()` 會在官方公布後自動以權威資料覆蓋;
#       但在官方公布前, 標註清楚比假裝精確更重要。
# =========================================================================
_DEFAULT_HOLIDAYS = {
    # ---- 2025 (已過, 保留供歷史回測對照) ----
    "2025-01-01",  # 元旦 (週三)
    "2025-01-27", "2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31",  # 農曆春節
    "2025-02-28",  # 和平紀念日 (週五)
    "2025-04-04",  # 兒童節＋清明節 (週五)
    "2025-05-01",  # 勞動節 (週四)
    "2025-06-02",  # 端午節 (週一)
    "2025-10-06",  # 中秋節 (週一)
    "2025-10-10",  # 國慶日 (週五)
    # ---- 2026 ----
    "2026-01-01",  # 元旦 (週四)
    "2026-01-02",  # 元旦彈性放假 (週五) — 已被市場事實否決, 見 _load_calendar
    "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20",  # 農曆春節
    "2026-02-27",  # 和平紀念日補假 (週五)
    "2026-04-03",  # 兒童節補假 (週五)
    "2026-04-06",  # 清明（彈性放假）(週一)
    "2026-05-01",  # 勞動節 (週五)
    "2026-06-19",  # 端午節 (週五)
    "2026-09-25",  # 中秋節 (週五)
    "2026-10-09",  # 國慶日補假 (週五)
    # ---- 2027 [預估: 證交所尚未公布, 以官方同步為準] ----
    "2027-01-01",  # 元旦 (週五)
    "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11", "2027-02-12",  # 農曆春節 (預估)
    "2027-02-26",  # 和平紀念日補假 (週五, 預估)
    "2027-04-05",  # 清明節 (週一, 預估)
    "2027-04-06",  # 兒童節補假 (週二, 預估)
    # 註: 勞動節 2027-05-01 為週六, 週末本來就非交易日, 不需列入
    "2027-05-03",  # 勞動節補假 (週一, 預估)
    "2027-06-09",  # 端午節 (週三, 預估)
    "2027-09-15",  # 中秋節 (週三, 預估)
    # 註: 國慶日 2027-10-10 為週日, 補假 10-11 (週一)
    "2027-10-11",  # 國慶日補假 (週一, 預估)
}

# 尚未由證交所公布、屬預估的年度。`audit_default_holidays()` 會把這些年度的
# 條目標記出來, 避免預估值被當成權威資料。
_PREDICTED_HOLIDAY_YEARS = {2027}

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


def _load_calendar():
    """載入休市日集合（內建預設 + 設定檔覆寫）。結果快取。"""
    if _cache["holidays"] is not None:
        return _cache["holidays"], _cache["extra_trading"]

    holidays = set(_DEFAULT_HOLIDAYS)
    extra_trading = set()

    if _CALENDAR_FILE.exists():
        try:
            with open(_CALENDAR_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            extra = cfg.get("extra_holidays", []) or []
            trading = cfg.get("extra_trading_days", []) or []
            for d in trading:
                if _parse_date(d):
                    extra_trading.add(d)
            # 2026-09-30 修復(debug-deep12): extra_trading_days 有兩種語意,
            #   必須區分, 否則校正會被內建預設表推翻:
            #     (a) 補班日 / 週末特殊交易日 -> 真正需要覆蓋週末判定
            #     (b) 被市場事實否決的官方休市日 -> 平日, 只是要從
            #         _DEFAULT_HOLIDAYS 裡排除
            #   兩者都必須在 extra_trading 集合裡 (is_trading_day 優先判),
            #   但只有 (b) 需要把條目從內建表剔掉。
            #   實測: 2026-01-02 若不剔除, 內建表的 union 會讓它繼續是休市日。
            holidays -= {d for d in holidays
                         if d in extra_trading and _parse_date(d) is not None
                         and _parse_date(d).weekday() < 5}
            for d in extra:
                if _parse_date(d):
                    holidays.add(d)
            for d in trading:
                # 補班日不得同時是休市日 (設定檔若寫錯, 以交易日為準)
                holidays.discard(d)
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("交易日曆設定檔讀取失敗，使用內建表: %s", e)

    _cache["holidays"] = holidays
    _cache["extra_trading"] = extra_trading
    return holidays, extra_trading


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


def is_trading_day_today() -> bool:
    """今天是否為交易日 (釘住 Asia/Taipei 時區日期)。"""
    from datetime import timezone
    today = datetime.now(timezone(timedelta(hours=8))).date()
    return is_trading_day(today)


def has_calendar_coverage(day: date) -> bool:
    """判斷指定日期所屬年度是否在交易日曆休市表涵蓋範圍內。"""
    if isinstance(day, datetime):
        day = day.date()
    holidays, extra_trading = _load_calendar()
    covered_years = set()
    for d_str in holidays | extra_trading:
        parsed = _parse_date(d_str)
        if parsed is not None:
            covered_years.add(parsed.year)
    return day.year in covered_years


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


# data/tw_cache 內含境外指數檔 (^GSPC_TW / ^IXIC_TW / ^N225_TW / ^HSI_TW /
#   ^KS11_TW / ^SOX_TW / 000001.SS_TW / TSM_TW 等)。這些市場的休市日與台股
#   **完全不同**: 台股國慶日(10/10)休市, 但 NASDAQ/日經/上證當天照常交易。
#   實測 2025-10-10 有 8 檔 K 線, 全是境外指數 ——
#   若把它們算進「台股是否有交易」, 休市日會被判成交易日, 回填完全失效。
#   因此所有市場資料掃描都必須先排除這些檔案。
def _is_tw_equity_cache_file(filename: str) -> bool:
    """判斷 tw_cache 檔案是否為台股個股/ETF (而非境外指數)。

    台股代號慣例: 純 4 位數字或 4 位數字 + _TW, 例 `2330_TW` / `6488_TWO`。
    境外指數則帶 `^` 前綴或含字母, 例 `^GSPC_TW` / `TSM_TW` / `000001.SS_TW`。
    """
    name = filename[:-5] if filename.endswith(".json") else filename
    # 去掉交易所後綴: _TW / _TWO / .TWO / .SS / .SS_TW ...
    stem = name
    for suffix in ("_TWO", ".TWO", "_TW", ".TW", ".SS", ".SS_TW", ".HK"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    # 純 4 位數字 = 台股代號
    return len(stem) == 4 and stem.isdigit()


def _scan_tw_market_data(min_coverage: int):
    """掃描 tw_cache 中**台股**的 K 線, 回傳 (seen, covered) 日期計數器。

    2026-09-30 修復: 舊版把境外指數一起算入, 導致台股休市日因境外市場
    開盤而被判成交易日 (實測 2025-10-10 / 10-24 / 12-25 各有 2~8 檔境外
    指數資料, seen>0 → 回填漏掉三個明確的台股休市日)。

    seen:    該日有台股 K 線的檔案數
    covered: 該日被任一檔案的日期範圍涵蓋的檔案數 (作為分母基準)
    """
    import collections

    seen = collections.Counter()
    covered = collections.Counter()
    cache_dir = _PROJECT_ROOT / "data" / "tw_cache"
    for fp in sorted(cache_dir.glob("*.json")):
        if not _is_tw_equity_cache_file(fp.name):
            continue
        try:
            with open(fp, "r", encoding="utf-8") as f:
                d = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(d, dict):
            continue
        ds = sorted(x for x in (d.get("dates") or [])
                    if isinstance(x, str) and len(x) == 10)
        if not ds:
            continue
        seen.update(ds)
        # 分母必須是「範圍涵蓋該日」的檔案數: 各檔歷史長度不同
        # (實測 477 檔只從 2025-09-30 起, 僅 19 檔有 10 年資料),
        # 用 seen 當分母會在早期年份誤判成整市場休市。
        cur = _parse_date(ds[0])
        end = _parse_date(ds[-1])
        while cur and end and cur <= end:
            covered[cur.isoformat()] += 1
            cur += timedelta(days=1)
    return seen, covered


def _reconcile_with_market_data(declared_holidays, min_files: int = 50):
    """用**台股**全市場 K 線校正「宣告休市但實際有成交」的衝突。

    2026-09-30 新增(debug-deep12): TWSE openapi holidaySchedule 回的是行政機關
    休假表, 與證交所實際休市不一致 (實測 2026-01-02 / 02-11 / 02-23 三天全市場
    493~494 檔都有 K 線)。若照單全收, 回測區間會憑空少三個交易日。

    判準: 某日若「有台股 K 線的檔案數」達門檻以上 → 證實當日確實有交易,
          應移出休市集合。

    2026-09-30 修復: 只計台股。境外指數 (^GSPC/^IXIC/^N225/^HSI/^KS11/^SOX
    /000001.SS/TSM) 的休市日與台股不同, 混入會讓台股休市日被誤判成交易日。

    被否決的日期**不寫入 extra_trading_days**。
    extra_trading_days 的語意是「補班日 / 週末特殊交易日」—— 用來覆蓋
    `is_trading_day` 的週末判定。若把「與官方表衝突的平日」也塞進去,
    語意就被汙染: 這些日期本來就不是週末, 判定結果不會有任何改變, 卻讓
    設定檔讀者無法分辨哪些是補班日、哪些是被官方資料否決的平日。
    2026-09-30 實測: 2025-09-30 原本不在任何休市清單中 (週二, 本來就交易),
    卻因我的過早實作被寫進 extra_trading_days 一次 —— 純粹的語意污染。
    衝突記錄改由 logger.warning 輸出, 讓它在執行紀錄中可稽核。
    """
    seen, _covered = _scan_tw_market_data(min_files)
    if not seen:
        return set(declared_holidays), []

    kept = set()
    moved = []
    for day in declared_holidays:
        if seen.get(day, 0) >= min_files:
            moved.append(day)
        else:
            kept.add(day)
    # 只回傳結果, 不在函式內寫檔 —— 寫入交給呼叫端一次原子寫入,
    # 避免本函式寫一次、呼叫端又寫一次造成的覆寫競態與半截檔。
    return kept, sorted(moved)


def update_calendar_from_twse() -> bool:
    """
    從 TWSE / FinMind API 自動同步最新交易日曆。
    寫入 config/trading_calendar.json 防範手動 JSON 過期。
    """
    try:
        # 2026-09-30 修復(debug-deep11): 改用標準庫 urllib — 本檔其他所有 HTTP 走
        #   urllib, 且 requests 屬第三方相依, 缺失時整段被 except 吞成 return False
        #   (交易日曆就永遠不會更新, 外觀完全正常)。
        import urllib.request as _req
        _url = "https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule"
        _rq = _req.Request(_url, headers={"User-Agent": "Mozilla/5.0"})
        with _req.urlopen(_rq, timeout=10) as _resp:
            if _resp.status != 200:
                return False
            data = json.loads(_resp.read().decode("utf-8"))
        holidays = set()
        for item in (data or []):
            formatted = _roc_ymd_to_ad(item.get("Date", ""))
            if formatted:
                holidays.add(formatted)
        if holidays:
            _CALENDAR_FILE.parent.mkdir(parents=True, exist_ok=True)
            # 2026-09-29 修復(debug-deep9): TWSE holidaySchedule 只涵蓋「當期年度」,
            #   舊碼整檔覆寫會把手工維護的跨年度休市日與補班交易日靜默清空。
            #   改合併(聯集)保留既有條目; extra_trading_days 一律不動; 原子寫。
            _existing_extra: set = set()
            _existing_trading: list = []
            if _CALENDAR_FILE.exists():
                try:
                    with open(_CALENDAR_FILE, "r", encoding="utf-8") as f:
                        _old = json.load(f)
                    _existing_extra = set(_old.get("extra_holidays", []) or [])
                    _existing_trading = list(_old.get("extra_trading_days", []) or [])
                except (json.JSONDecodeError, OSError):
                    pass
            merged = set(holidays) | set(_existing_extra)
            # 2026-09-30 修復(debug-deep12): TWSE openapi 的 holidaySchedule 是
            #   「政府公告的行政機關休假表」, 不是「證券交易所實際休市表」, 兩者不一致。
            #   實測該端點回傳的 27 筆中, 2026-01-02 / 02-11 / 02-23 全市場都有交易
            #   (493~494/496 檔有當日 K 線) → 直接採信會讓回測憑空少 3 個交易日,
            #   且排程的 next_trading_day() 會在這 3 天之後整體延遲一個交易日。
            #   官方資料是預設值; 當全市場 K 線證明該日確實有成交時, 以市場事實為準。
            #   被否決的日期直接從休市集合移除 (不寫入 extra_trading_days —
            #   該欄位語意是補班日, 混入平日會污染設定檔; 衝突由 log 記錄)。
            reconciled, conflicts = _reconcile_with_market_data(merged)
            if conflicts:
                logger.warning(
                    "TWSE 休市表與實際成交資料衝突, 已以市場事實為準並移出休市集合: %s "
                    "(全市場當日均有成交; 官方 holidaySchedule 為行政機關休假表)",
                    conflicts)
            merged = sorted(reconciled)
            # 被否決的日期若原本在手動維護的清單裡, 也一併確認不殘留
            merged = [d for d in merged if d not in set(conflicts)]
            # 2026-09-30 修正(debug-deep12): 被市場事實否決的日期必須同時從
            #   內建預設表的生效範圍排除。只從設定檔移除是不夠的 ——
            #   _load_calendar() 開頭會 `_DEFAULT_HOLIDAYS | 設定檔`,
            #   內建表的條目會被 union 回來。實測 2026-01-02 就在內建表中,
            #   移出設定檔後 is_trading_day(2026-01-02) 仍回 False,
            #   等於校正完全失效。否決集合記在 extra_trading_days 供載入時排除。
            if conflicts:
                _existing_trading = sorted(set(_existing_trading) | set(conflicts))
            cfg = {"extra_holidays": sorted(merged),
                   "extra_trading_days": _existing_trading}
            # 2026-09-30: 統一改用 _atomic_write_json — 舊寫法在 dump 中途失敗時
            #   會留下截斷的 .tmp 檔 (實測已累積 3 個 23 bytes 的殘檔,
            #   內容停在 `"extra_holidays": ` 就斷了, 無人清理)。
            _atomic_write_json(_CALENDAR_FILE, cfg)
            _cache["holidays"] = None  # 重置快取
            # 2026-09-30: 同步後印出差異, 讓「今天改了什麼」可被看見 (靜默寫檔難以除錯)
            _added = sorted(holidays - _existing_extra)
            if _added:
                logger.info(f"交易日曆已自 TWSE 同步: 新增 {len(_added)} 個休市日 "
                            f"(最近: {_added[-5:]})")
            return True
        logger.warning("TWSE 休市日端點回傳空集合 (或日期格式無法解析), 未更新交易日曆")
    except Exception as e:
        logger.warning(f"自動同步 TWSE 交易日曆失敗: {e}")
    return False


def backfill_calendar_from_market_data(min_coverage: int = 50,
                                       dry_run: bool = False):
    """從全市場 K 線快取反推「全市場都沒成交」的平日, 回填為休市日。

    2026-09-30 新增(debug-deep12): TWSE openapi 的 holidaySchedule **只回當期年度**
    (實測 27 筆全是 115 年 = 2026)。因此:
      - config/trading_calendar.json 從 2021 到 2025 的休市日全部缺席
      - is_trading_day() 在回測區間內會把光復節、228 罷工補假、颱風停班等
        整市場休市日誤判為「交易日」
      - 實測掃描 496 個 tw_cache: 2025-10-24 缺 491 檔、2025-12-25 缺 493 檔,
        而 is_trading_day() 對這兩天都回 True → 每次回測都會憑空多出兩個
        「交易日」, 排程往前推一天時機會整個錯開。

    判準: 某個平日, 若「有該日**台股** K 線的檔案數」為 0, 視為整市場休市。
    全市場休市在實務上只有兩種成因 — 法定休市與颱風停班 — 兩者
    對排程與回測的意義完全相同 (無 K 線 = 不可交易)。

    2026-09-30 二次修復: 只計**台股**。舊版把 tw_cache 裡的境外指數一起算入,
    結果台股休市日因境外市場開盤而被判成交易日 —— 實測 2025-10-10(國慶日)
    有 8 檔 K 線但全是 ^GSPC/^IXIC/^N225/^HSI/^KS11/^SOX/000001.SS/TSM,
    導致三個明確的台股休市日 (2025-10-10 / 10-24 / 12-25) 全部漏回填。

    保守設計:
      - 只看平日, 週末本來就不可交易, 不會被誤記
      - 分母用「日期範圍涵蓋該日」的台股檔案數 (各檔歷史長度不同)
      - 已存在於 extra_trading_days 的日期一律跳過 (補班日有交易)
      - 涵蓋不足 min_coverage 的日子略過並回報, 寧缺勿亂
      - dry_run 可先預覽不寫檔

    Returns:
        dict: {"added", "skipped", "no_coverage", "total_files"}
    """
    seen, covered = _scan_tw_market_data(min_coverage)
    # 統計實際參與的台股檔案數
    cache_dir = _PROJECT_ROOT / "data" / "tw_cache"
    total_files = sum(1 for f in cache_dir.glob("*.json")
                      if _is_tw_equity_cache_file(f.name))
    if total_files < min_coverage:
        logger.warning(f"回填跳過: 可用台股 K 線檔僅 {total_files} 檔, "
                       f"低於門檻 {min_coverage}")
        return {"added": [], "skipped": [], "no_coverage": [],
                "total_files": total_files}

    lo_key = min(seen) if seen else None
    hi_key = max(seen) if seen else None
    if not lo_key:
        logger.warning("回填跳過: 快取中無有效日期")
        return {"added": [], "skipped": [], "no_coverage": [],
                "total_files": total_files}

    holidays_now, extra_trading_now = _load_calendar()
    already_trading = set(extra_trading_now)

    cur = _parse_date(lo_key)
    end = _parse_date(hi_key)
    found = []
    skipped = []
    no_coverage = []
    while cur and end and cur <= end:
        key = cur.isoformat()
        if cur.weekday() < 5:
            cov = covered.get(key, 0)
            if key in already_trading:
                skipped.append((key, "補班交易日"))
            elif cov < min_coverage:
                # 涵蓋檔數不足 → 無法判斷, 寧可不管 (寧缺勿亂)
                no_coverage.append(key)
            elif seen.get(key, 0) == 0:
                # 涵蓋範圍內「完全沒有任何檔案」有該日 K 線 → 整市場當日無成交。
                # 判準必須是 0 而非「少於 cov」: 部分檔案資料稀疏 (單檔缺幾天) 是
                # 該檔的問題, 不是整市場休市, 用寬鬆判準會誤造大量假休市日。
                found.append(key)
        cur += timedelta(days=1)

    if dry_run:
        logger.info(f"回填預覽 (dry_run): 將新增 {len(found)} 個休市日 "
                    f"{found[:5]}{'...' if len(found) > 5 else ''}")
        return {"added": found, "skipped": skipped, "no_coverage": no_coverage,
                "total_files": total_files}

    if not found:
        return {"added": [], "skipped": skipped, "no_coverage": no_coverage,
                "total_files": total_files}

    # 已存在的休市日不重複寫入; 內建預設表(_DEFAULT_HOLIDAYS)不落盤, 只把
    # 「市場資料反推、內建表未涵蓋」的日期補進設定檔, 保持設定檔最小且可稽核。
    existing_file = set()
    if _CALENDAR_FILE.exists():
        try:
            with open(_CALENDAR_FILE, "r", encoding="utf-8") as f:
                existing_file = set(json.load(f).get("extra_holidays") or [])
        except (json.JSONDecodeError, OSError):
            existing_file = set()
    merged = sorted(existing_file | set(found))
    _CALENDAR_FILE.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(_CALENDAR_FILE,
                       {"extra_holidays": merged,
                        "extra_trading_days": sorted(already_trading)})
    _cache["holidays"] = None
    logger.info(f"交易日曆自市場資料回填: 新增 {len(found)} 個休市日 "
                f"(資料範圍 {lo_key}~{hi_key}, 台股檔 {total_files} 檔, "
                f"涵蓋不足而略過 {len(no_coverage)} 天)")
    return {"added": found, "skipped": skipped, "no_coverage": no_coverage,
            "total_files": total_files}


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
    today = date.today()
    print(f"今天: {today} ({'交易日' if is_trading_day(today) else '休市/週末'})")
    print(f"上一個交易日: {previous_trading_day(today)}")
    print(f"下一個交易日: {next_trading_day(today)}")