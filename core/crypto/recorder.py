# -*- coding: utf-8 -*-
"""
core/crypto/recorder.py
================================================================================
加密合約信號持久化與經驗帳本記錄器 (Crypto Signal Recorder & Ledger Sync)
================================================================================
職責：
- 寫入 crypto_sig 資料表（冷卻、去重、硬排除、降級原因追蹤）
- 同步至 Empirical Ledger (EmpiricalTracker)
- 例外告警與部分成功提交
"""
import logging
import os
import sys
from datetime import datetime
from typing import List, Dict, Any

from core.db_helper import get_db_connection
from core.crypto.signals import _sig_now_str
from core.crypto.fetcher import degraded_factors_for
from core.crypto.notifier import notify_line

try:
    import core.market_time as _mt
except ImportError:
    _mt = None

logger = logging.getLogger(__name__)
ENABLE_SHORT_ALPHA = False
MAX_SL_DIST_PCT = 8.0


def record_signals(results: List[Dict[str, Any]], regime: str, lev: float = 10.0, db_path: str = None):
    """將評分與風控決策信號持久化至 SQLite，並同步至經驗回饋帳本"""
    if db_path is None:
        pwd = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        db_path = os.path.join(pwd, "data", "crypto_signals.db")

    try:
        con = get_db_connection(db_path)
        con.execute("""CREATE TABLE IF NOT EXISTS crypto_sig (
            ts TEXT, symbol TEXT, score REAL, price REAL, entry_low REAL,
            entry_high REAL, liq_long REAL, liq_short REAL, funding REAL, regime TEXT, struct REAL,
            direction TEXT, stop REAL, target REAL, side_score REAL, gen_ver TEXT,
            rsi REAL, adx REAL, vote REAL, longshort REAL, oi_chg REAL, rsi4 REAL, vote4 REAL,
            struct_confirm REAL, struct_reversal REAL, confirm_warn REAL,
            degraded TEXT) """)
        cols = [r[1] for r in con.execute("PRAGMA table_info(crypto_sig)").fetchall()]
        for col in ('struct', 'direction', 'stop', 'target', 'side_score', 'gen_ver',
                    'rsi', 'adx', 'vote', 'longshort', 'oi_chg', 'rsi4', 'vote4',
                    'struct_confirm', 'struct_reversal', 'confirm_warn', 'degraded'):
            if col not in cols:
                ct = 'TEXT' if col in ('gen_ver', 'direction', 'degraded') else 'REAL'
                con.execute(f"ALTER TABLE crypto_sig ADD COLUMN {col} {ct}")
        con.execute("CREATE INDEX IF NOT EXISTS idx_crypto_sig_ts ON crypto_sig (ts DESC)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_crypto_sig_symbol ON crypto_sig (symbol, ts DESC)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_crypto_sig_gen_ver ON crypto_sig (gen_ver, ts DESC)")

        kept = [r for r in results if not r.get('hard_excl')][:12]
        inserted = 0
        skipped_cd = 0
        skipped_invalid = 0
        now = _sig_now_str()

        for r in kept:
            _md = r.get('main_dir')
            if _md == '做空':
                if not ENABLE_SHORT_ALPHA:
                    skipped_invalid += 1
                    continue
                direction = 'short'
                z = r.get('short_zone') or {}
                side_score = r.get('short_score')
            elif _md == '做多':
                direction = 'long'
                z = r.get('zone') or {}
                side_score = r.get('score')
            else:
                skipped_invalid += 1
                continue

            if (side_score or 0) <= 0 or (side_score or 0) < 50:
                skipped_invalid += 1
                continue

            _el = z.get('entry_low')
            _eh = z.get('entry_high')
            if not _el or not _eh or _eh <= _el:
                skipped_invalid += 1
                continue

            last = con.execute(
                "SELECT ts,entry_low,entry_high FROM crypto_sig WHERE symbol=? AND direction=? ORDER BY ts DESC LIMIT 1",
                (r['symbol'], direction)
            ).fetchone()
            if last:
                _dup = False
                try:
                    dt_last = datetime.strptime(last[0], "%Y-%m-%d %H:%M")
                    _now_dt2 = _mt.now_naive() if _mt else datetime.now()
                    if (_now_dt2 - dt_last).total_seconds() < 4 * 3600:
                        _dup = True
                    else:
                        _laste = (last[1] or 0) + (last[2] or 0)
                        _laste = _laste / 2 if (last[1] and last[2]) else (last[1] or 0)
                        if _laste and _el and _eh:
                            _cente = (_el + _eh) / 2
                            if abs(_cente - _laste) / _cente < 0.005:
                                _dup = True
                except Exception:
                    pass
                if _dup:
                    skipped_cd += 1
                    continue

            _sl0 = z.get('stop')
            if _sl0 and (_el > 0 or _eh > 0):
                _mid = (_el + _eh) / 2
                if _mid > 0:
                    _dist0 = abs((_mid - _sl0) / _mid) * 100
                    if _dist0 > MAX_SL_DIST_PCT:
                        _sl0 = _mid * (1 - MAX_SL_DIST_PCT / 100) if direction == 'long' else _mid * (1 + MAX_SL_DIST_PCT / 100)

            con.execute(
                "INSERT INTO crypto_sig (ts,symbol,score,price,entry_low,entry_high,"
                "liq_long,liq_short,funding,regime,struct,direction,stop,target,side_score,gen_ver,"
                "rsi,adx,vote,longshort,oi_chg,rsi4,vote4,struct_confirm,struct_reversal,confirm_warn,"
                "degraded)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (now, r['symbol'], r['score'], r['price'],
                 _el, _eh, r.get('liq_long'), r.get('liq_short'),
                 r.get('funding'), regime, r.get('struct'),
                 direction, _sl0, z.get('target1'), side_score, 'fix-v2',
                 r.get('rsi'), r.get('adx'), r.get('vote'), r.get('longshort'),
                 r.get('oi_chg'), r.get('rsi4'), r.get('vote4'),
                 r.get('struct_confirm'), r.get('struct_reversal'),
                 1 if r.get('confirm_warn') else 0,
                 degraded_factors_for(r['symbol']))
            )
            inserted += 1

            try:
                from core.empirical_tracker import EmpiricalTracker
                EmpiricalTracker().record_prediction(
                    symbol=f"CRYPTO:{r['symbol']}",
                    price=float(r['price']),
                    confidence=float(side_score),
                    action="BUY" if direction == 'long' else "SELL",
                    base_score=float(side_score),
                    penalties=[],
                    plan_status="ACTIVE",
                    entry_range=(_el, _eh) if (_el > 0 and _eh > 0) else None,
                    stop_loss=_sl0,
                    take_profit=z.get('target1'),
                    rr_ratio=None
                )
            except (OSError, ValueError, TypeError, RuntimeError) as exc:
                logger.warning("Prediction ledger skipped %s (%s)", r["symbol"], type(exc).__name__)

        con.commit()
        con.close()
        cd_note = f" (冷卻跳過{skipped_cd})" if skipped_cd else ""
        iv_note = f" (無效訊號跳過{skipped_invalid}: 盤整/低信心/無進場區)" if skipped_invalid else ""
        print(f"   已記錄 {inserted} 檔加密信號 (含方向/止損/目標){cd_note}{iv_note}")
    except Exception as e:
        try:
            con.commit()
            con.close()
            print(f"  [警告] (信號記錄部分失敗, 已保留成功列: {e})")
        except Exception:
            print(f"  (信號記錄失敗: {e})")
        try:
            notify_line(f"[crypto] record_signals 例外: {e} — 已保留部分成功列, 請檢查")
        except Exception:
            pass
