# -*- coding: utf-8 -*-
"""
core/market_breadth_engine.py
TWSE & TPEx Market Breadth Engine (市場內部寬度、騰落線與「拉積盤」掩護出貨偵測).
"""

import os
import sys
import json
import re
import sqlite3
import urllib.request
import ssl
from datetime import datetime, date, timedelta
from typing import Dict, List, Optional, Tuple, Any
from core.db_helper import get_db_connection

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "institutional.db")
_TWSE_MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALLBUT0999"
_TPEX_HISTORY_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/otc"
_TPEX_OPENAPI_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

KW_ADVANCE = chr(19978) + chr(28466) # 上漲
KW_DECLINE = chr(19979) + chr(36300) # 下跌
KW_FLAT_1 = chr(24179) + chr(30436)  # 平盤
KW_FLAT_2 = chr(25345) + chr(24179)  # 持平

def _init_breadth_db(conn: sqlite3.Connection):
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS market_breadth_daily (
            date TEXT PRIMARY KEY,
            twse_advance INTEGER DEFAULT 0,
            twse_decline INTEGER DEFAULT 0,
            twse_flat INTEGER DEFAULT 0,
            twse_limit_up INTEGER DEFAULT 0,
            twse_limit_down INTEGER DEFAULT 0,
            tpex_advance INTEGER DEFAULT 0,
            tpex_decline INTEGER DEFAULT 0,
            tpex_flat INTEGER DEFAULT 0,
            total_advance INTEGER DEFAULT 0,
            total_decline INTEGER DEFAULT 0,
            adr_pct REAL DEFAULT 50.0,
            tsmc_change_pct REAL DEFAULT 0.0,
            is_tsmc_camouflage INTEGER DEFAULT 0,
            breadth_regime TEXT DEFAULT 'BREADTH_NEUTRAL',
            risk_multiplier REAL DEFAULT 1.0,
            updated_at TEXT
        )
    """)
    # 2026-10-18: 抓不到資料的交易日必須留下痕跡，不可用 0 列或前一日資料冒充。
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS market_breadth_unavailable (
            date TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            detail TEXT,
            attempted_at TEXT
        )
    """)
    conn.commit()


def _normalize_trade_date(value: Any) -> Optional[str]:
    """官方日期可能是 20261016 / 115/10/16 / 2026-10-16；只回傳 ISO 或 None。"""
    s = str(value or "").strip()
    if not s:
        return None
    s = s.replace("/", "").replace("-", "")
    try:
        if len(s) == 8 and s.isdigit():
            return date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
        if len(s) == 7 and s.isdigit():
            return date(int(s[:3]) + 1911, int(s[3:5]), int(s[5:7])).isoformat()
    except ValueError:
        return None
    return None

def _parse_count_and_limit(text: str) -> Tuple[int, int]:
    if not text:
        return 0, 0
    clean = str(text).replace(",", "").strip()
    m = re.match(r"(\d+)(?:\((\d+)\))?", clean)
    if m:
        main_cnt = int(m.group(1))
        limit_cnt = int(m.group(2)) if m.group(2) else 0
        return main_cnt, limit_cnt
    return 0, 0

def fetch_twse_breadth(trade_date: Optional[str] = None) -> Dict[str, Any]:
    """TWSE MI_INDEX 漲跌家數；指定日期時只接受官方回傳同一日期。

    同一個官方漲跌證券數表 (_parse_count_and_limit) 用於即時與歷史，不另外養解析器。
    """
    requested = _normalize_trade_date(trade_date) if trade_date else None
    url = _TWSE_MI_INDEX_URL + (f"&date={requested.replace('-', '')}" if requested else "")
    stats: Dict[str, Any] = {
        'advance': 0, 'decline': 0, 'flat': 0,
        'limit_up': 0, 'limit_down': 0, 'date': None, 'error': None,
    }
    try:
        req = urllib.request.Request(url, headers=_UA)
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        if not isinstance(data, dict) or data.get('stat') != 'OK':
            stats['error'] = f"TWSE_STAT_{data.get('stat') if isinstance(data, dict) else 'INVALID'}"
            return stats

        stats['date'] = _normalize_trade_date(data.get('date'))
        if requested and stats['date'] != requested:
            stats['error'] = f"TWSE_DATE_MISMATCH:{stats['date']}!={requested}"
            return stats

        tables = data.get('tables', [])
        target_table = None
        for t in tables:
            title = t.get('title', '')
            fields_str = str(t.get('fields', []))
            if chr(28466) + chr(36300) in title or chr(39006) + chr(21029) in fields_str:
                target_table = t
                break

        if target_table:
            for row in target_table.get('data', []):
                if len(row) < 3:
                    continue
                category = str(row[0])
                stock_col = str(row[2])

                if KW_ADVANCE in category:
                    cnt, lim = _parse_count_and_limit(stock_col)
                    stats['advance'] = cnt
                    stats['limit_up'] = lim
                elif KW_DECLINE in category:
                    cnt, lim = _parse_count_and_limit(stock_col)
                    stats['decline'] = cnt
                    stats['limit_down'] = lim
                elif KW_FLAT_1 in category or KW_FLAT_2 in category:
                    cnt, _ = _parse_count_and_limit(stock_col)
                    stats['flat'] = cnt

        if stats['advance'] + stats['decline'] <= 0:
            stats['error'] = "TWSE_BREADTH_EMPTY"
    except Exception as e:
        stats['error'] = f"TWSE_FETCH_ERROR:{type(e).__name__}:{e}"
    return stats

def fetch_tpex_breadth(trade_date: Optional[str] = None) -> Dict[str, Any]:
    """TPEx 漲跌家數。指定日期走官方歷史行情頁；未指定時走官方 OpenAPI。"""
    requested = _normalize_trade_date(trade_date) if trade_date else None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    stats: Dict[str, Any] = {'advance': 0, 'decline': 0, 'flat': 0, 'date': None, 'error': None}
    try:
        if requested:
            url = (_TPEX_HISTORY_URL + f"?date={requested.replace('-', '/')}"
                   "&type=EW&id=&response=json")
            req = urllib.request.Request(url, headers=_UA)
            with urllib.request.urlopen(req, timeout=45, context=ctx) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            if not isinstance(data, dict) or str(data.get('stat', '')).lower() != 'ok':
                stats['error'] = f"TPEX_STAT_{data.get('stat') if isinstance(data, dict) else 'INVALID'}"
                return stats
            stats['date'] = _normalize_trade_date(data.get('date'))
            if stats['date'] != requested:
                stats['error'] = f"TPEX_DATE_MISMATCH:{stats['date']}!={requested}"
                return stats
            table = (data.get('tables') or [{}])[0]
            fields = table.get('fields') or []
            if not fields:
                stats['error'] = "TPEX_TABLE_MISSING"
                return stats
            i_id = fields.index("代號")
            i_chg = fields.index("漲跌")
            for row in table.get('data') or []:
                if len(row) <= max(i_id, i_chg):
                    continue
                sid = str(row[i_id]).strip()
                if len(sid) not in (4, 5) or sid.startswith('7') or sid.startswith('0'):
                    continue
                try:
                    chg = float(str(row[i_chg]).replace(',', '').strip())
                except ValueError:
                    continue
                if chg > 0:
                    stats['advance'] += 1
                elif chg < 0:
                    stats['decline'] += 1
                else:
                    stats['flat'] += 1
        else:
            req = urllib.request.Request(_TPEX_OPENAPI_URL, headers=_UA)
            with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            if not isinstance(data, list):
                stats['error'] = "TPEX_OPENAPI_INVALID"
                return stats
            if data:
                stats['date'] = _normalize_trade_date(data[0].get('Date', '') or data[0].get('date', ''))
            for q in data:
                sid = str(q.get('SecuritiesCompanyCode', '')).strip()
                if len(sid) not in (4, 5) or sid.startswith('7') or sid.startswith('0'):
                    continue
                chg_str = str(q.get('Change', '')).replace(",", "").strip()
                try:
                    chg = float(chg_str)
                    if chg > 0:
                        stats['advance'] += 1
                    elif chg < 0:
                        stats['decline'] += 1
                    else:
                        stats['flat'] += 1
                except ValueError:
                    continue

        if stats['advance'] + stats['decline'] <= 0:
            stats['error'] = "TPEX_BREADTH_EMPTY"
    except Exception as e:
        stats['error'] = f"TPEX_FETCH_ERROR:{type(e).__name__}:{e}"
    return stats

def _resolve_mega_cap_symbols(conn: sqlite3.Connection, top_n: int,
                              trade_date: Optional[str] = None
                              ) -> Tuple[List[str], Optional[str], Optional[str]]:
    """以真實市值排序取前 N 大權值股。

    市值 = TDCC 集保總股數(張 × 1000) × 同一基準日收盤價。指定 trade_date 時
    TDCC 與價格都只能取該日（或更早）的資料；絕不拿最新價回填歷史日。
    不維護任何寫死的權值股清單；TDCC 或行情不足時回傳空清單與原因。

    Returns: (symbols, tdcc_date, reason)
    """
    try:
        cur = conn.cursor()
        if trade_date:
            tdcc_date = cur.execute(
                "SELECT MAX(date) FROM tdcc_distribution WHERE date <= ?", (trade_date,)
            ).fetchone()[0]
        else:
            tdcc_date = cur.execute("SELECT MAX(date) FROM tdcc_distribution").fetchone()[0]
        if not tdcc_date:
            return [], None, "NO_TDCC_DATA"
        if trade_date:
            rows = cur.execute("""
                SELECT t.stock_id, t.total_shares * 1000.0 * d.close AS mcap
                FROM tdcc_distribution t
                JOIN daily_quotes d ON d.code = t.stock_id AND d.date = ?
                WHERE t.date = ?
                  AND length(t.stock_id) = 4
                  AND t.stock_id GLOB '[0-9][0-9][0-9][0-9]'
                  AND t.stock_id NOT GLOB '0*'
                  AND t.total_shares > 0
                  AND d.close > 0
                ORDER BY mcap DESC
                LIMIT ?
            """, (trade_date, tdcc_date, int(top_n))).fetchall()
        else:
            rows = cur.execute("""
                SELECT t.stock_id, t.total_shares * 1000.0 * d.close AS mcap
                FROM tdcc_distribution t
                JOIN (
                    SELECT q.code, q.close FROM daily_quotes q
                    JOIN (SELECT code, MAX(date) AS md FROM daily_quotes GROUP BY code) m
                      ON q.code = m.code AND q.date = m.md
                ) d ON d.code = t.stock_id
                WHERE t.date = ?
                  AND length(t.stock_id) = 4
                  AND t.stock_id GLOB '[0-9][0-9][0-9][0-9]'
                  AND t.stock_id NOT GLOB '0*'
                  AND t.total_shares > 0
                  AND d.close > 0
                ORDER BY mcap DESC
                LIMIT ?
            """, (tdcc_date, int(top_n))).fetchall()
    except Exception as e:
        return [], None, f"MEGA_CAP_QUERY_FAILED:{str(e)[:60]}"
    syms = [str(r[0]) for r in rows if r[0]]
    if len(syms) < int(top_n):
        return [], tdcc_date, f"INSUFFICIENT_MARKET_CAP_ROWS:{len(syms)}/{int(top_n)}"
    return syms, tdcc_date, None

def get_mega_cap_contribution(db_path: str = DB_PATH, top_n: int = 5,
                              trade_date: Optional[str] = None) -> Dict[str, Any]:
    """
    以真實市值動態評估前大權值股之漲跌幅與點數貢獻度。

    `available=False` 表示市值排名或漲跌歷史不足；此時 tsmc_chg/avg_mega_chg
    為 None，呼叫端不得把它當成 0% 或中性值使用。指定 trade_date 時，收盤價
    必須同時存在該日與「上一個交易日」；跨假日缺根不拿多日漲跌冒充單日。
    """
    requested = _normalize_trade_date(trade_date) if trade_date else None
    out: Dict[str, Any] = {
        'tsmc_chg': None,
        'avg_mega_chg': None,
        'mega_cap_symbols': [],
        'detail': {},
        'available': False,
        'reason': None,
        'market_cap_as_of': None,
        'insufficient_history': [],
        'date': requested,
    }
    if not os.path.exists(db_path):
        out['reason'] = 'DB_NOT_FOUND'
        return out

    conn = None
    try:
        conn = get_db_connection(db_path)
        mega_symbols, tdcc_date, reason = _resolve_mega_cap_symbols(conn, top_n, requested)
        out['market_cap_as_of'] = tdcc_date
        if reason:
            out['reason'] = reason
            if not mega_symbols:
                return out
        out['mega_cap_symbols'] = mega_symbols

        try:
            from core.trading_calendar import previous_trading_day
        except Exception:
            previous_trading_day = None

        chgs: Dict[str, float] = {}
        c = conn.cursor()
        for sym in mega_symbols:
            if requested:
                rows = c.execute(
                    "SELECT date, close FROM daily_quotes WHERE code = ? AND date <= ? "
                    "ORDER BY date DESC LIMIT 2", (sym, requested)
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT date, close FROM daily_quotes WHERE code = ? "
                    "ORDER BY date DESC LIMIT 2", (sym,)
                ).fetchall()
            if len(rows) < 2 or rows[0][1] is None or rows[1][1] is None:
                out['insufficient_history'].append(sym)
                continue
            price_date, prev_date = str(rows[0][0]), str(rows[1][0])
            if requested and price_date != requested:
                out['insufficient_history'].append(sym)
                continue
            expected_prev = None
            if previous_trading_day is not None:
                try:
                    expected_prev = previous_trading_day(date.fromisoformat(price_date)).isoformat()
                except Exception:
                    expected_prev = None
            if expected_prev and prev_date != expected_prev:
                # 中間缺根：多日漲跌不是單日漲跌，不能寫進 breadth 的 camouflage 判定。
                out['insufficient_history'].append(sym)
                continue
            cp, pp = float(rows[0][1]), float(rows[1][1])
            if pp > 0:
                chgs[sym] = round(((cp - pp) / pp) * 100.0, 2)
            else:
                out['insufficient_history'].append(sym)

        # 備援：只有「即時」模式可用本地快取；歷史日期不得用最新序列回填。
        if not requested:
            for sym in mega_symbols:
                if sym not in chgs:
                    try:
                        from core.data_provider import DataProvider
                        series = DataProvider.get_cached_close_series(sym, days=5)
                        if series and len(series[1]) >= 2:
                            cp, pp = float(series[1][-1]), float(series[1][-2])
                            if pp > 0:
                                chgs[sym] = round(((cp - pp) / pp) * 100.0, 2)
                                if sym in out['insufficient_history']:
                                    out['insufficient_history'].remove(sym)
                    except Exception:
                        pass

        out['detail'] = chgs
        if not chgs:
            out['reason'] = out['reason'] or 'NO_PRICE_HISTORY'
            return out

        out['tsmc_chg'] = chgs.get('2330')
        out['avg_mega_chg'] = round(sum(chgs.values()) / len(chgs), 2)
        out['available'] = ('2330' in chgs)
        if not out['available']:
            out['reason'] = out['reason'] or 'TSMC_HISTORY_UNAVAILABLE'
        return out
    except Exception as e:
        out['reason'] = f"MEGA_CAP_FAILED:{str(e)[:60]}"
        return out
    finally:
        if conn is not None:
            conn.close()

def get_tsmc_latest_change(db_path: str = DB_PATH) -> Optional[float]:
    """台積電最新漲跌幅；資料不足回 None（不是 0.0）。"""
    return get_mega_cap_contribution(db_path)['tsmc_chg']

def _mark_breadth_unavailable(conn: sqlite3.Connection, trade_date: str, reason: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO market_breadth_unavailable (date, reason, detail, attempted_at)"
        " VALUES (?, ?, ?, ?)",
        (trade_date, reason.split(';')[0][:200], reason[:1000],
         datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()


def _clear_breadth_unavailable(conn: sqlite3.Connection, trade_date: str) -> None:
    conn.execute("DELETE FROM market_breadth_unavailable WHERE date = ?", (trade_date,))
    conn.commit()


def _write_breadth_row(conn: sqlite3.Connection, trade_date: str, twse: Dict[str, Any],
                       tpex: Dict[str, Any], mega_stat: Dict[str, Any]) -> Dict[str, Any]:
    tot_adv = twse['advance'] + tpex['advance']
    tot_dec = twse['decline'] + tpex['decline']
    denom = tot_adv + tot_dec
    if tot_adv <= 0 or tot_dec <= 0 or denom <= 0:
        raise ValueError(f"BREADTH_INCOMPLETE:adv={tot_adv},dec={tot_dec}")
    adr_pct = round((tot_adv / denom * 100.0), 2)

    tsmc_chg = mega_stat.get('tsmc_chg')
    avg_mega = mega_stat.get('avg_mega_chg')
    if adr_pct >= 65.0:
        regime, risk_mul = "BREADTH_STRONG", 1.1
    elif adr_pct >= 40.0:
        regime, risk_mul = "BREADTH_NEUTRAL", 1.0
    elif adr_pct >= 25.0:
        regime, risk_mul = "BREADTH_WEAK", 0.7
    else:
        regime, risk_mul = "BREADTH_BLEEDING", 0.4

    is_tsmc_camo = False
    # 漲跌資料不可用(None)時不得觸發掩護出貨判定 —— 缺資料不應被解讀成沒問題。
    if (tsmc_chg is not None and avg_mega is not None
            and (tsmc_chg >= 1.0 or avg_mega >= 1.0) and adr_pct <= 35.0):
        is_tsmc_camo = True
        risk_mul = min(risk_mul, 0.5)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("""
        INSERT OR REPLACE INTO market_breadth_daily (
            date, twse_advance, twse_decline, twse_flat, twse_limit_up, twse_limit_down,
            tpex_advance, tpex_decline, tpex_flat, total_advance, total_decline,
            adr_pct, tsmc_change_pct, is_tsmc_camouflage, breadth_regime, risk_multiplier, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        trade_date, twse['advance'], twse['decline'], twse['flat'],
        twse['limit_up'], twse['limit_down'],
        tpex['advance'], tpex['decline'], tpex['flat'], tot_adv, tot_dec,
        adr_pct, tsmc_chg, 1 if is_tsmc_camo else 0, regime, risk_mul, now_str
    ))
    _clear_breadth_unavailable(conn, trade_date)
    conn.commit()

    return {
        'status': 'OK',
        'date': trade_date,
        'twse_advance': twse['advance'],
        'twse_decline': twse['decline'],
        'twse_flat': twse['flat'],
        'twse_limit_up': twse['limit_up'],
        'twse_limit_down': twse['limit_down'],
        'tpex_advance': tpex['advance'],
        'tpex_decline': tpex['decline'],
        'tpex_flat': tpex['flat'],
        'total_advance': tot_adv,
        'total_decline': tot_dec,
        'adr_pct': adr_pct,
        'tsmc_change_pct': tsmc_chg,
        'is_tsmc_camouflage': is_tsmc_camo,
        'breadth_regime': regime,
        'risk_multiplier': risk_mul,
        'mega_cap_symbols': mega_stat.get('mega_cap_symbols'),
        'mega_cap_available': mega_stat.get('available'),
        'mega_cap_reason': mega_stat.get('reason'),
        'market_cap_as_of': mega_stat.get('market_cap_as_of'),
    }


# 新名字供 daily chain 等呼叫端使用；舊名保留給 main.py / 既有 import。
sync_market_breadth_for_date = None


def sync_market_breadth(db_path: str = DB_PATH, trade_date: Optional[str] = None) -> Dict[str, Any]:
    """同步單一交易日的市場寬度。

    - 指定 trade_date 時，TWSE/TPEx 都必須回傳同一日期；任何一邊空、缺表或日期不符
      都不寫入，並在 market_breadth_unavailable 留下原因。
    - 未指定時只採用兩邊官方都同意的最近交易日；不拿執行日補位。
    - 成功寫入時 total_advance > 0 且 total_decline > 0，不會產生全零列。
    """
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    requested = _normalize_trade_date(trade_date) if trade_date else None
    if trade_date and not requested:
        return {'status': 'DATA_UNAVAILABLE', 'date': str(trade_date),
                'error': f"INVALID_TRADE_DATE:{trade_date}", 'note': 'no_write'}
    if requested:
        try:
            from core.trading_calendar import is_trading_day
            if not is_trading_day(date.fromisoformat(requested)):
                return {'status': 'DATA_UNAVAILABLE', 'date': requested,
                        'error': f"NOT_A_TRADING_DAY:{requested}", 'note': 'no_write'}
        except Exception:
            pass

    conn = get_db_connection(db_path)
    try:
        _init_breadth_db(conn)
        twse = fetch_twse_breadth(requested)
        tpex = fetch_tpex_breadth(requested)

        target = requested or twse.get('date') or tpex.get('date')
        errors = []
        if twse.get('error'):
            errors.append(str(twse['error']))
        if tpex.get('error'):
            errors.append(str(tpex['error']))
        if not target:
            errors.append("NO_OFFICIAL_DATE")
        elif twse.get('date') and twse.get('date') != target:
            errors.append(f"TWSE_DATE_MISMATCH:{twse.get('date')}!={target}")
        elif tpex.get('date') and tpex.get('date') != target:
            errors.append(f"TPEX_DATE_MISMATCH:{tpex.get('date')}!={target}")
        if requested and target != requested:
            errors.append(f"OFFICIAL_DATE_MISMATCH:{target}!={requested}")

        if errors:
            if target:
                _mark_breadth_unavailable(conn, target, ";".join(errors))
            return {
                'status': 'DATA_UNAVAILABLE',
                'date': target,
                'error': ";".join(errors),
                'twse_advance': twse.get('advance'),
                'twse_decline': twse.get('decline'),
                'tpex_advance': tpex.get('advance'),
                'tpex_decline': tpex.get('decline'),
                'total_advance': None,
                'total_decline': None,
                'adr_pct': None,
                'breadth_regime': 'UNKNOWN',
                'risk_multiplier': 1.0,
                'is_tsmc_camouflage': False,
                'note': 'no_write',
            }

        mega_stat = get_mega_cap_contribution(db_path, trade_date=target)
        return _write_breadth_row(conn, target, twse, tpex, mega_stat)
    except Exception as exc:
        if requested:
            try:
                _mark_breadth_unavailable(conn, requested,
                                          f"BREADTH_WRITE_FAILED:{type(exc).__name__}:{exc}")
            except Exception:
                pass
        return {'status': 'DATA_UNAVAILABLE', 'date': requested,
                'error': f"BREADTH_WRITE_FAILED:{type(exc).__name__}:{exc}", 'note': 'no_write'}
    finally:
        conn.close()


sync_market_breadth_for_date = sync_market_breadth


def sync_market_breadth_range(db_path: str = DB_PATH,
                             start_date: Optional[str] = None,
                             end_date: Optional[str] = None,
                             include_existing: bool = False,
                             max_days: int = 60) -> Dict[str, Any]:
    """按交易日逐日同步；缺輸入的日子留在 unavailable 表，不複製前一日。

    start_date 省略時從已存最新日 + 1 開始；完全沒有歷史時只抓 end_date，
    避免一次對數年份发出請求。`include_existing=True` 用於一次性重抓既有列。
    """
    from core.trading_calendar import is_trading_day

    end = _normalize_trade_date(end_date) if end_date else None
    if not end:
        try:
            from core.data_router import _expected_latest_tw_bar_day
            end = _expected_latest_tw_bar_day().isoformat()
        except Exception:
            end = date.today().isoformat()
    start = _normalize_trade_date(start_date) if start_date else None

    stats: Dict[str, Any] = {
        'status': 'OK', 'start': start, 'end': end,
        'attempted': 0, 'synced': [], 'skipped_existing': [],
        'unavailable': {}, 'removed_non_trading': [], 'truncated': False,
    }

    conn = get_db_connection(db_path)
    try:
        _init_breadth_db(conn)
        if not start:
            latest = conn.execute("SELECT MAX(date) FROM market_breadth_daily").fetchone()[0]
            if latest:
                start = (date.fromisoformat(latest) + timedelta(days=1)).isoformat()
            else:
                start = end

        if start > end:
            stats['start'] = start
            return stats
        earliest = (date.fromisoformat(end) - timedelta(days=max(1, int(max_days)) - 1)).isoformat()
        if start < earliest:
            start = earliest
            stats['truncated'] = True
        stats['start'] = start

        existing = {r[0] for r in conn.execute(
            "SELECT date FROM market_breadth_daily WHERE date BETWEEN ? AND ?", (start, end)
        )}
        # 即使 already-existing 的最新日其後有失敗日，也要重試既有失敗。
        retry = {r[0] for r in conn.execute(
            "SELECT date FROM market_breadth_unavailable WHERE date BETWEEN ? AND ?", (start, end)
        )}

        day = date.fromisoformat(start)
        end_day = date.fromisoformat(end)
        while day <= end_day:
            ds = day.isoformat()
            if not is_trading_day(day):
                if ds in existing:
                    # 非交易日不應有 breadth；這是過去幽靈列，移除並留痕。
                    conn.execute("DELETE FROM market_breadth_daily WHERE date = ?", (ds,))
                    stats['removed_non_trading'].append(ds)
                day += timedelta(days=1)
                continue
            if ds in existing and not include_existing and ds not in retry:
                stats['skipped_existing'].append(ds)
                day += timedelta(days=1)
                continue
            stats['attempted'] += 1
            res = sync_market_breadth(db_path, ds)
            if res.get('status') == 'OK':
                stats['synced'].append(ds)
            else:
                stats['unavailable'][ds] = res.get('error') or 'UNKNOWN'
            day += timedelta(days=1)
        conn.commit()
    finally:
        conn.close()

    if stats['unavailable']:
        stats['status'] = 'DEGRADED'
    return stats


def get_market_breadth_unavailable(db_path: str = DB_PATH) -> Dict[str, Dict[str, Any]]:
    """回傳被明確標記不可用的日期與原因（不捏造資料）。"""
    if not os.path.exists(db_path):
        return {}
    conn = get_db_connection(db_path)
    try:
        _init_breadth_db(conn)
        return {
            str(r[0]): {'reason': r[1], 'detail': r[2], 'attempted_at': r[3]}
            for r in conn.execute(
                "SELECT date, reason, detail, attempted_at FROM market_breadth_unavailable ORDER BY date"
            )
        }
    finally:
        conn.close()

def get_latest_market_breadth(db_path: str = DB_PATH, target_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if not os.path.exists(db_path):
        return None
    conn = get_db_connection(db_path)
    try:
        cursor = conn.cursor()
        tbl = cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_breadth_daily'"
        ).fetchone()
        if not tbl:
            return None
        if target_date is not None:
            cursor.execute("""
                SELECT date, total_advance, total_decline, adr_pct, tsmc_change_pct,
                       is_tsmc_camouflage, breadth_regime, risk_multiplier, twse_limit_up, twse_limit_down,
                       twse_advance, twse_decline, twse_flat, tpex_advance, tpex_decline, tpex_flat
                FROM market_breadth_daily
                WHERE date <= ?
                ORDER BY date DESC
                LIMIT 1
            """, (target_date,))
        else:
            cursor.execute("""
                SELECT date, total_advance, total_decline, adr_pct, tsmc_change_pct,
                       is_tsmc_camouflage, breadth_regime, risk_multiplier, twse_limit_up, twse_limit_down,
                       twse_advance, twse_decline, twse_flat, tpex_advance, tpex_decline, tpex_flat
                FROM market_breadth_daily
                ORDER BY date DESC
                LIMIT 1
            """)
        row = cursor.fetchone()
        if not row:
            return None
        mega_symbols, mega_as_of, mega_reason = _resolve_mega_cap_symbols(conn, 5)
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
        
    d_str, adv, dec, adr, tsmc_p, is_camo, regime, r_mul, l_up, l_down, tw_adv, tw_dec, tw_flat, tp_adv, tp_dec, tp_flat = row
    return {
        'date': d_str,
        'total_advance': adv,
        'total_decline': dec,
        'adr_pct': adr,
        'tsmc_change_pct': tsmc_p,
        'is_tsmc_camouflage': bool(is_camo),
        'breadth_regime': regime,
        'risk_multiplier': r_mul,
        'limit_up_count': l_up,
        'limit_down_count': l_down,
        'twse_advance': tw_adv,
        'twse_decline': tw_dec,
        'twse_flat': tw_flat,
        'tpex_advance': tp_adv,
        'tpex_decline': tp_dec,
        'tpex_flat': tp_flat,
        'mega_cap_symbols': mega_symbols,
        'mega_cap_available': bool(mega_symbols),
        'mega_cap_reason': mega_reason,
        'market_cap_as_of': mega_as_of,
    }

if __name__ == "__main__":
    import sys
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            # 2026-09-30: 裸 except 會連 KeyboardInterrupt 一起吞掉
            pass
    print("=== Testing Market Breadth Engine ===")
    breadth = sync_market_breadth()
    print("Market Breadth Snapshot:")
    for k, v in breadth.items():
        print(f"  {k}: {v}")


# Restored 2026-09-27 via transcript/pyc, bytecode-verified
