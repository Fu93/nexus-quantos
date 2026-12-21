# -*- coding: utf-8 -*-

"""
重大公司事件與法說會日曆模組 (CorporateEventCalendar)
======================================================
功能：
1. 精確抓取並解析全台股個股之：
   • 法人說明會 (Earnings Call / Investor Conference / 趨勢論壇)
   • 股東常會 / 臨時會 (Shareholders' Meeting)
   • 除權除息日 (Ex-Dividend / Ex-Rights)
   • 業績發表會 / 海外法說 (Corporate Presentations)
2. 自動研判時序狀態 (Timing State Machine)：
   • 【極高二元警報 (IMMINENT_RISK)】：未來 3 交易日內召開  風險降檔，禁止市價追高
   • 【催化劑潛伏倒數 (PRE_EVENT_DRIFT)】：未來 4~14 日內召開  關注主力提前吃貨
   • 【指引落地發酵期 (POST_EVENT_DIGESTION)】：過去 3 日內剛開完  重點審計指引重估
   • 【常態平穩期 (CALM)】：近期無重大二元會議事件
3. 具備本機快取 (TTL 12h) 與無縫容錯機制。
"""

import os
import sys
import json
import re
import urllib.request
from datetime import datetime, date, timedelta
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, field

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


BASE_DIR = (
    os.environ.get("QUANT_HOME") or
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
CACHE_DIR = os.path.join(BASE_DIR, "data", "event_cache")

@dataclass
class CorporateEvent:
    event_id: str
    event_type: str                  # "earningsCall", "shareholderMeeting", "dividend", etc.
    event_name: str                  # "法說會", "股東會", "除息", etc.
    event_date: str                  # "2026-09-10"
    event_time: str                  # "15:30"
    information: str                 # "參加宏遠證券2026年趨勢產業論壇"
    place: str                       # "台北市信義路四段236號7樓"
    days_diff: int = 0               # 距今日天數 (負值為過去，正值為未來，0為今日)
    timing_label: str = ""           # "今日", "未來 3 天內", "2 天前", etc.

@dataclass
class EventCalendarSummary:
    code: str
    symbol: str
    status: str                      # "IMMINENT_RISK", "PRE_EVENT_DRIFT", "POST_EVENT_DIGESTION", "CALM"
    banner: str                      # 操盤手警報標籤
    upcoming_events: List[CorporateEvent] = field(default_factory=list)
    recent_past_events: List[CorporateEvent] = field(default_factory=list)
    has_imminent_conference: bool = False
    imminent_conference_desc: str = ""
    tactical_guide: str = ""


class CorporateEventCalendar:
    """台灣資本市場重大事件與法說會全自動追蹤引擎"""

    def __init__(self, cache_dir: Optional[str] = None):
        self.cache_dir = cache_dir or CACHE_DIR
        os.makedirs(self.cache_dir, exist_ok=True)

    def fetch_events(self, symbol_or_code: str, force_refresh: bool = False) -> List[CorporateEvent]:
        """抓取並解析個股完整重大事件日曆"""
        clean_code = symbol_or_code.upper().replace(".TWO", "").replace(".TW", "").strip()
        cache_file = os.path.join(self.cache_dir, f"{clean_code}.json")

        # 1. 檢查本機快取 (12 小時過期)
        if not force_refresh and os.path.exists(cache_file):
            try:
                mtime = os.path.getmtime(cache_file)
                if (datetime.now().timestamp() - mtime) < 43200: # 12h
                    with open(cache_file, "r", encoding="utf-8") as f:
                        raw_data = json.load(f)
                    return [CorporateEvent(**item) for item in raw_data]
            except Exception:
                pass

        # 2. 聯網抓取 (依序嘗試最佳猜測板別與後備板別)
        from core.board_registry import guess_board
        primary_b = guess_board(clean_code)
        secondary_b = ".TWO" if primary_b == ".TW" else ".TW"
        boards_to_try = [primary_b, secondary_b]
        events = []

        for b in boards_to_try:
            full_sym = clean_code + b
            url = f"https://tw.stock.yahoo.com/quote/{full_sym}/calendar"
            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                'Accept-Language': 'zh-TW,zh;q=0.9,en-US;q=0.8'}
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=8) as resp:
                    html = resp.read().decode('utf-8')

                pos = html.find('"calendars":[')
                if pos != -1:
                    arr_start = pos + len('"calendars":')
                    depth = 0
                    arr_end = -1
                    for i in range(arr_start, min(len(html), arr_start + 80000)):
                        if html[i] == '[':
                            depth += 1
                        elif html[i] == ']':
                            depth -= 1
                            if depth == 0:
                                arr_end = i + 1
                                break
                    if arr_end != -1:
                        raw_arr = json.loads(html[arr_start:arr_end])
                        today = date.today()
                        for item in raw_arr:
                            eid = item.get('eventId', '')
                            etype = item.get('eventType', '')
                            ename = item.get('eventTypeName', '')
                            raw_d = item.get('date', '')
                            edate_str = raw_d[:10] if raw_d else ''
                            det = item.get('detail', {})
                            d_time_raw = det.get('date', '')
                            etime_str = d_time_raw[11:16] if len(d_time_raw) >= 16 else ''
                            info = det.get('information', '') or ''
                            place = det.get('place', '') or ''



                            # 計算天數差
                            days_diff = 0
                            timing_label = ""
                            if edate_str:
                                try:
                                    e_d = datetime.strptime(edate_str, "%Y-%m-%d").date()
                                    days_diff = (e_d - today).days
                                    if days_diff == 0:
                                        timing_label = "【今日召開】"
                                    elif days_diff > 0:
                                        timing_label = f"【未來 {days_diff} 天】"
                                    else:
                                        timing_label = f"【{abs(days_diff)} 天前】"
                                except Exception:
                                    pass  # 日期解析失敗僅影響單一事件標籤

                            events.append(CorporateEvent(
                                event_id=eid,
                                event_type=etype,
                                event_name=ename,
                                event_date=edate_str,
                                event_time=etime_str,
                                information=info,
                                place=place,
                                days_diff=days_diff,
                                timing_label=timing_label
                            ))
                        if events:
                            # 自動為停券事件關聯其後的重大過戶事件 (除權息/股東會)
                            for i, ev in enumerate(events):
                                if ev.event_name == "停券" and not ev.information:
                                    future_candidates = [
                                        target_ev for target_ev in events
                                        if target_ev.event_name in ("除權息", "除息", "除權", "股東會")
                                        and target_ev.event_date >= ev.event_date
                                    ]
                                    if future_candidates:
                                        # 依日期遞增排序，取最接近的未來事件
                                        future_candidates.sort(key=lambda x: x.event_date)
                                        closest = future_candidates[0]
                                        ev.information = f"因應 {closest.event_date} {closest.event_name}"
                            break
            except Exception:
                pass

        # 3. 儲存快取
        if events:
            try:
                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump([e.__dict__ for e in events], f, ensure_ascii=False, indent=1)
            except Exception:
                pass


        return events

    def get_summary(self, symbol_or_code: str) -> EventCalendarSummary:
        """綜合研判公司重大事件狀態與操盤指南"""
        clean_code = symbol_or_code.upper().replace(".TWO", "").replace(".TW", "").strip()
        events = self.fetch_events(clean_code)

        summary = EventCalendarSummary(
            code=clean_code,
            symbol=symbol_or_code,
            status="CALM",
            banner="[多方] 近期無重大二元會議事件"
        )

        if not events:
            return summary

        events.sort(key=lambda x: x.event_date, reverse=True)

        upcoming = [e for e in events if e.days_diff >= 0]
        upcoming.sort(key=lambda x: x.days_diff)
        past = [e for e in events if e.days_diff < 0]

        summary.upcoming_events = upcoming[:3]
        summary.recent_past_events = past[:3]

        imminent_conf = next((e for e in upcoming if e.event_type == 'earningsCall' and 0 <= e.days_diff <= 3), None)
        drift_conf = next((e for e in upcoming if e.event_type == 'earningsCall' and 4 <= e.days_diff <= 14), None)
        past_conf = next((e for e in past if e.event_type == 'earningsCall' and -3 <= e.days_diff < 0), None)

        if imminent_conf:
            summary.status = "IMMINENT_RISK"
            summary.has_imminent_conference = True
            time_str = f" {imminent_conf.event_time}" if imminent_conf.event_time else ""
            summary.imminent_conference_desc = f"{imminent_conf.event_date}{time_str} {imminent_conf.information or imminent_conf.event_name}"
            summary.banner = f"[緊急警戒] 【極高二元事件警報】{imminent_conf.timing_label} 召開法說會！({summary.imminent_conference_desc})"
            summary.tactical_guide = "二元指引波動風險極大，管理層若保守可能引發利多出盡重挫；嚴禁市價追高，建議將單筆部位風險預算降至 0.33x，待法說會後明朗再做決策。"
            return summary

        if drift_conf:
            summary.status = "PRE_EVENT_DRIFT"
            summary.banner = f"[即時] 【法說會催化劑潛伏倒數】{drift_conf.timing_label} 召開法說會 ({drift_conf.event_date} {drift_conf.information or ''})"
            summary.tactical_guide = "處於法說會前夕預期博弈期；若搭配月營收暴增與主力暗中鎖碼，極易走出法說前夕潛伏主升段 (Pre-Conference Drift)；可於回踩支撐時低接佈局。"
            return summary

        if past_conf:
            summary.status = "POST_EVENT_DIGESTION"
            summary.banner = f" 【法說會指引落地發酵期】{past_conf.timing_label} 剛召開法說會 ({past_conf.event_date})"
            summary.tactical_guide = "官方最新營運指引剛落地；需密切關注市場分析師盈餘重塑 (Earnings Revisions) 與盤面開高是否伴隨主力出貨，嚴格以主力成本防線作為多空分水嶺。"
            return summary

        if upcoming:
            first_up = upcoming[0]
            summary.banner = f" 【近期公司日程】{first_up.timing_label} {first_up.event_name} ({first_up.event_date})"
            summary.tactical_guide = "常態公司治理日程，關注會議決議對籌碼流向之微觀影響。"

        return summary


if __name__ == "__main__":
    calendar = CorporateEventCalendar()
    test_codes = ["6907", "2330", "3035", "2359"]
    print("===========================================================================")
    print("   [重大公司事件與法說會日曆模組] 實機檢定")
    print("===========================================================================")
    for c in test_codes:
        summ = calendar.get_summary(c)
        print(f"\n【標的: {c}】 狀態: {summ.status}")
        print(f"  • 警報標籤: {summ.banner}")
        if summ.tactical_guide:
            print(f"  • 操盤指引: {summ.tactical_guide}")
        if summ.upcoming_events:
            print("  • 未來事件:")
            for u in summ.upcoming_events:
                t_str = f" {u.event_time}" if u.event_time else ""
                print(f"    ↳ [{u.event_date}{t_str}] {u.event_name}: {u.information or '-'} @ {u.place or '-'}")
        if summ.recent_past_events:
            print("  • 歷史事件 (近期):")
            for p in summ.recent_past_events:
                t_str = f" {p.event_time}" if p.event_time else ""
                print(f"    ↳ [{p.event_date}{t_str}] {p.event_name}: {p.information or '-'} @ {p.place or '-'}")
    print("\n===========================================================================")



# Restored 2026-09-27 via transcript/pyc, bytecode-verified
