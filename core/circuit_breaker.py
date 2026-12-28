# -*- coding: utf-8 -*-
"""
core/circuit_breaker.py
帳戶級硬斷路器 (Account-level Circuit Breaker)

三道防線:
  L1: 單筆上限 — 單筆未實現虧損 > 5% 帳戶權益 → 強制市價平倉 + 告警
  L2: 日損上限 — 當日累計已實現虧損 > 8% 帳戶權益 → 凍結當日新開倉 + 告警
  L3: 週損上限 — 本週累計虧損 > 12% 帳戶權益 → 全系統暫停 + 告警
"""
import os
import math
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from core.db_helper import db_session
from core import market_time

logger = logging.getLogger('CircuitBreaker')


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


class CircuitBreakerQueryError(RuntimeError):
    """Raised when circuit_breaker.db cannot be queried, enforcing thread-safe fail-closed."""


class CircuitBreaker:
    """帳戶級別熔斷器 — 追蹤單筆/日/週 P&L，觸發時凍結交易"""

    def __init__(self,
                 single_trade_max_loss_pct: float = 0.05,
                 daily_max_loss_pct: float = 0.08,
                 weekly_max_loss_pct: float = 0.12):
        self.single_trade_max_loss_pct = single_trade_max_loss_pct
        self.daily_max_loss_pct = daily_max_loss_pct
        self.weekly_max_loss_pct = weekly_max_loss_pct

        self.base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.data_dir = os.path.join(self.base_dir, 'data')
        self.db_path = os.path.join(self.data_dir, 'circuit_breaker.db')

        os.makedirs(self.data_dir, exist_ok=True)
        self._init_db()

    def _init_db(self):
        """初始化資料庫與表結構"""
        try:
            with db_session(self.db_path) as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.cursor()
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS trade_pnl (
                        id INTEGER PRIMARY KEY,
                        timestamp TEXT,
                        symbol TEXT,
                        pnl_usdt REAL,
                        pnl_pct REAL,
                        equity REAL,
                        trade_type TEXT,
                        dedup_key TEXT
                    )
                ''')
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_trade_pnl_ts ON trade_pnl (timestamp)')
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS breaker_events (
                        id INTEGER PRIMARY KEY,
                        timestamp TEXT,
                        level TEXT,
                        trigger_value REAL,
                        threshold REAL,
                        action TEXT
                    )
                ''')
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS breaker_mutes (
                        level TEXT PRIMARY KEY,
                        until_ts TEXT,
                        note TEXT
                    )
                ''')
                cols = {r[1] for r in cursor.execute("PRAGMA table_info(trade_pnl)").fetchall()}
                if "dedup_key" not in cols:
                    cursor.execute("ALTER TABLE trade_pnl ADD COLUMN dedup_key TEXT")
                cursor.execute('CREATE INDEX IF NOT EXISTS idx_trade_pnl_dedup ON trade_pnl (dedup_key)')
                conn.commit()
        except Exception as e:
            logger.error("初始化斷路器資料庫失敗: %s", e)

    def check_pre_trade(self, equity: float, trade_type: Optional[str] = None, unrealized_pnl: float = 0.0) -> tuple:
        """開倉前檢查 — 返回 (allowed: bool, reason: str)
        支援:
          - trade_type: 隔離資產幣別 (如 'crypto' 與 'tw_stock' 互不污染)
          - unrealized_pnl: 計入當前持倉未實現浮動虧損 (修復未平倉巨虧仍盲目開新倉之盲區)
        """
        if not _finite(equity) or equity <= 0:
            return False, "帳戶權益為零、負數或非有限值 (NaN/Inf)"
        if not _finite(unrealized_pnl):
            return False, "未實現浮虧數值異常 (NaN/Inf)"

        # 2026-12-25 (Wave 4): 按層級查詢手動靜音，避免重置 L2_DAILY 順帶靜音 L3_WEEKLY。
        mute_l2 = self._active_mute("L2_DAILY")
        mute_l3 = self._active_mute("L3_WEEKLY")
        if mute_l2 and mute_l3:
            return True, f"熔斷手動靜音中(至 {mute_l2[1]}, {mute_l2[2] or '無備註'}) — 請留意風險"

        currency_unit = "TWD" if trade_type in ("tw_stock", "twse", "tpex") else "USDT"
        floating_loss = min(0.0, unrealized_pnl)

        # L2: 日損檢查 (已實現虧損 + 當前持倉浮動虧損) — 以區域例外隔離並發狀態，徹底根除 fail-open 競態
        if not mute_l2:
            try:
                daily_pnl = self._get_daily_pnl(trade_type, _raise_on_error=True) if trade_type is not None else self._get_daily_pnl(_raise_on_error=True)
            except CircuitBreakerQueryError:
                return False, "斷路器 PnL 資料庫不可用，為防止風控失效暫停新開倉"
            effective_daily_pnl = daily_pnl + floating_loss
            daily_loss_pct = abs(effective_daily_pnl) / equity if effective_daily_pnl < 0 else 0.0
            if daily_loss_pct >= self.daily_max_loss_pct:
                reason = (f"日損熔斷: 今日累計虧損(含浮虧) {effective_daily_pnl:.2f} {currency_unit} "
                          f"({daily_loss_pct*100:.1f}% >= {self.daily_max_loss_pct*100:.0f}%)")
                self._log_breaker_event("L2_DAILY", daily_loss_pct, self.daily_max_loss_pct, reason)
                self._alert("CRITICAL", reason)
                return False, reason

        # L3: 週損檢查 (已實現虧損 + 當前持倉浮動虧損)
        if not mute_l3:
            try:
                weekly_pnl = self._get_weekly_pnl(trade_type, _raise_on_error=True) if trade_type is not None else self._get_weekly_pnl(_raise_on_error=True)
            except CircuitBreakerQueryError:
                return False, "斷路器 PnL 資料庫不可用，為防止風控失效暫停新開倉"
            effective_weekly_pnl = weekly_pnl + floating_loss
            weekly_loss_pct = abs(effective_weekly_pnl) / equity if effective_weekly_pnl < 0 else 0.0
            if weekly_loss_pct >= self.weekly_max_loss_pct:
                reason = (f"週損熔斷: 本週累計虧損(含浮虧) {effective_weekly_pnl:.2f} {currency_unit} "
                          f"({weekly_loss_pct*100:.1f}% >= {self.weekly_max_loss_pct*100:.0f}%)")
                self._log_breaker_event("L3_WEEKLY", weekly_loss_pct, self.weekly_max_loss_pct, reason)
                self._alert("CRITICAL", reason)
                return False, reason

        if mute_l2 or mute_l3:
            m = mute_l2 or mute_l3
            return True, f"熔斷手動靜音中({m[0]} 至 {m[1]}, {m[2] or '無備註'}) — 請留意風險"
        return True, "通過"

    def check_position(self, unrealized_pnl: float, equity: float) -> tuple:
        """持倉中檢查 — 返回 (should_force_close: bool, reason: str)"""
        if (
            not _finite(equity) or equity <= 0 or not _finite(unrealized_pnl)
        ):
            return True, "帳戶權益或浮虧數值異常 (NaN/Inf)"
        if unrealized_pnl >= 0:
            return False, "未虧損"

        loss_pct = abs(unrealized_pnl) / equity
        if loss_pct >= self.single_trade_max_loss_pct:
            reason = (f"單筆熔斷: 未實現虧損 {unrealized_pnl:.2f} USDT "
                      f"({loss_pct*100:.1f}% >= {self.single_trade_max_loss_pct*100:.0f}%)")
            self._log_breaker_event("L1_SINGLE", loss_pct, self.single_trade_max_loss_pct, reason)
            self._alert("CRITICAL", reason)
            return True, reason

        return False, "正常"

    def record_trade(self, symbol: str, pnl_usdt: float, equity: float,
                     trade_type: str = 'crypto', dedup_key: Optional[str] = None, *,
                     settled_at_ms: Optional[int] = None) -> bool:
        """Book a known outcome once, on its Taiwan settlement date.

        A repeated key is a successful retry only for the same facts. The write
        transaction serializes the read and insert even for pre-migration files.
        """
        if (not _finite(pnl_usdt) or not _finite(equity) or equity <= 0
                or not isinstance(symbol, str) or not symbol.strip()
                or not isinstance(trade_type, str) or not trade_type.strip()
                or (dedup_key is not None and (not isinstance(dedup_key, str) or not dedup_key.strip()))):
            return False
        try:
            now = self._market_now()
            settled = now
            if settled_at_ms is not None:
                if type(settled_at_ms) is not int or settled_at_ms <= 0:
                    return False
                stamp = datetime.fromtimestamp(settled_at_ms / 1000, tz=timezone.utc)
                settled = stamp.astimezone(market_time._market_zone()).replace(tzinfo=None)
                if settled > now:
                    return False
            pnl_pct = pnl_usdt / equity
            if not math.isfinite(pnl_pct):
                return False
            with db_session(self.db_path) as conn:
                if dedup_key is not None:
                    conn.execute("BEGIN IMMEDIATE")
                    found = conn.execute(
                        "SELECT symbol,pnl_usdt,equity,trade_type,timestamp FROM trade_pnl "
                        "WHERE dedup_key = ? LIMIT 2", (dedup_key,),
                    ).fetchall()
                    if found:
                        return (len(found) == 1 and found[0][:4] == (symbol, pnl_usdt, equity, trade_type)
                                and (settled_at_ms is None or found[0][4] == settled.isoformat()))
                conn.execute(
                    "INSERT INTO trade_pnl (timestamp, symbol, pnl_usdt, pnl_pct, equity, trade_type, dedup_key) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (settled.isoformat(), symbol, pnl_usdt, pnl_pct, equity, trade_type, dedup_key),
                )
            return True
        except Exception as e:
            logger.error("記錄交易P&L失敗 %s", e)
            return False

    def _trade_type_sql_clause(self, trade_type: Optional[str]) -> tuple:
        """根據 trade_type 產生 SQL 條件與參數，確保跨幣別與資產類別隔離"""
        if not trade_type or trade_type == 'all':
            return "", []
        if trade_type in ('crypto', 'paper'):
            return " AND trade_type IN ('crypto', 'paper')", []
        if trade_type in ('tw_stock', 'twse', 'tpex'):
            return " AND trade_type IN ('tw_stock', 'twse', 'tpex')", []
        return " AND trade_type = ?", [trade_type]

    def _market_now(self) -> datetime:
        return market_time.market_now().replace(tzinfo=None)

    def _period_pnl(self, weekly, trade_type, raise_on_error):
        """Clip both ends, including during an intraday historical replay."""
        try:
            now = self._market_now()
            start = now.date() - timedelta(days=now.weekday() if weekly else 0)
            clause, params = self._trade_type_sql_clause(trade_type)
            with db_session(self.db_path, readonly=True) as conn:
                total, invalid = conn.execute(
                    "SELECT COALESCE(SUM(pnl_usdt), 0), "
                    "COUNT(CASE WHEN typeof(pnl_usdt) NOT IN ('integer','real') THEN 1 END) "
                    "FROM trade_pnl WHERE timestamp >= ? AND replace(timestamp,' ','T') <= ?" + clause,
                    [start.isoformat(), now.isoformat()] + params
                ).fetchone()
            if invalid or not _finite(total):
                raise ValueError("Invalid settlement in the selected window")
            return total
        except Exception as exc:
            period = "weekly" if weekly else "daily"
            logger.error("查詢 %s PnL 失敗 %s", period, exc)
            self._alert_pnl_query_failopen(period, exc)
            if raise_on_error:
                raise CircuitBreakerQueryError(f"{period} PnL query failed") from exc
            return 0.0

    def _get_daily_pnl(self, trade_type: Optional[str] = None, _raise_on_error: bool = False) -> float:
        return self._period_pnl(False, trade_type, _raise_on_error)

    def _get_weekly_pnl(self, trade_type: Optional[str] = None, _raise_on_error: bool = False) -> float:
        return self._period_pnl(True, trade_type, _raise_on_error)

    def _alert_pnl_query_failopen(self, ctx: str, e: Exception):
        """Alert when PnL queries fail; check_pre_trade fails closed for new entries."""
        if getattr(self, '_pnl_fail_alerted', False):
            return
        self._pnl_fail_alerted = True
        try:
            from .alert_dispatcher import get_dispatcher
            get_dispatcher().send("CRITICAL", "斷路器PnL查詢失敗(fail-closed)",
                                  f"{ctx}: {e} — 新開倉已暫停, 請檢查 {self.db_path}")
        except Exception:
            pass
        try:
            import crypto_futures as _cf
            _cf.notify_line(f"[斷路器] PnL查詢失敗({ctx}): {e}\n新開倉已暫停(fail-closed), 請檢查 circuit_breaker.db")
        except Exception:
            pass

    def _log_breaker_event(self, level: str, trigger_value: float,
                           threshold: float, action: str):
        """記錄熔斷事件"""
        try:
            with db_session(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO breaker_events (timestamp, level, trigger_value, threshold, action) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (datetime.now().isoformat(), level, trigger_value, threshold, action)
                )
                conn.commit()
        except Exception as e:
            logger.error("記錄熔斷事件失敗: %s", e)

    def _alert(self, level: str, msg: str):
        """發送告警 — 優先使用 AlertDispatcher，降級為 print。
        2026-09-29 修復: CRITICAL 級同時走 crypto_futures.notify_line（Messaging API 鏈已配置）——
        實證 2026-09-29 01:14/02:01 兩筆 CRITICAL 日損熔斷只落 alerts.log, 無人收到。"""
        try:
            from .alert_dispatcher import get_dispatcher
            get_dispatcher().send(level, "斷路器觸發", msg)
        except Exception:
            color = '\033[91m' if level == 'CRITICAL' else '\033[93m'
            print(f"{color}[緊急警戒] [{level}] 斷路器: {msg}\033[0m")
        if level == 'CRITICAL':
            try:
                import crypto_futures as _cf
                _cf.notify_line(f"[斷路器 CRITICAL] {msg}")
            except Exception as e:
                logger.warning("斷路器 CRITICAL LINE 告警發送失敗 (請檢查憑證與網路設定): %s", e)

    def reset_breaker(self, level: str = 'all', hours: float = 24.0,
                      note: str = ''):
        """手動重置斷路器 — 2026-09-29 修復(debug-deep8): 舊碼只印訊息不清任何狀態,
        操作者以為已重置、系統仍熔斷(欺騙性 UI)。改為寫入靜音窗: check_pre_trade 在
        窗內放行 L2/L3(誠實標註手動靜音), 窗過自動恢復。level: 'all'/'L2'/'L3'。"""
        until = (datetime.now() + timedelta(hours=hours)).isoformat(timespec='seconds')
        levels = ('L2_DAILY', 'L3_WEEKLY') if level in ('all', '') else (level,)
        try:
            with db_session(self.db_path) as conn:
                for lv in levels:
                    conn.execute(
                        "INSERT OR REPLACE INTO breaker_mutes (level, until_ts, note) VALUES (?, ?, ?)",
                        (lv, until, note or f"手動重置({hours}h)")
                    )
                conn.commit()
        except Exception as e:
            logger.error("寫入熔斷靜音失敗: %s", e)
            return
        logger.warning("熔斷手動靜音: level=%s 至 %s (%s)", level, until, note)
        print(f"[警告] 斷路器已手動靜音 (level={level}) 至 {until} — 期間 L2/L3 攔截暫停, 請自行控管風險")

    def _active_mute(self, level: Optional[str] = None):
        """回傳 (level, until_ts, note) 若存在未過期的靜音窗; 無則 None(並清掉過期列)。"""
        try:
            now = datetime.now().isoformat(timespec='seconds')
            with db_session(self.db_path) as conn:
                if level:
                    # 相容歷史 'L2'/'L3' 簡稱與標準 'L2_DAILY'/'L3_WEEKLY'
                    aliases = (level, "all")
                    if level == "L2_DAILY":
                        aliases = ("L2_DAILY", "L2", "all")
                    elif level == "L3_WEEKLY":
                        aliases = ("L3_WEEKLY", "L3", "all")
                    placeholders = ",".join("?" for _ in aliases)
                    row = conn.execute(
                        f"SELECT level, until_ts, note FROM breaker_mutes "
                        f"WHERE until_ts > ? AND level IN ({placeholders}) "
                        "ORDER BY until_ts DESC LIMIT 1",
                        (now, *aliases),
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT level, until_ts, note FROM breaker_mutes WHERE until_ts > ? "
                        "ORDER BY until_ts DESC LIMIT 1", (now,)
                    ).fetchone()
                if row:
                    return row
                conn.execute("DELETE FROM breaker_mutes WHERE until_ts <= ?", (now,))
                conn.commit()
        except Exception as e:
            logger.error("查詢熔斷靜音失敗: %s", e)
        return None

    def status(self, trade_type: Optional[str] = None, unrealized_pnl: Optional[float] = None) -> dict:
        """查詢當前斷路器狀態 (支援計入盤中未實現浮動虧損)"""
        if unrealized_pnl is not None and not _finite(unrealized_pnl):
            raise ValueError("Invalid unrealized P&L")
        daily_pnl = self._get_daily_pnl(trade_type, _raise_on_error=True)
        weekly_pnl = self._get_weekly_pnl(trade_type, _raise_on_error=True)
        floating_loss = min(0.0, float(unrealized_pnl or 0.0))
        return {
            'daily_pnl': daily_pnl,
            'weekly_pnl': weekly_pnl,
            'unrealized_pnl': float(unrealized_pnl or 0.0),
            'effective_daily_pnl': daily_pnl + floating_loss,
            'effective_weekly_pnl': weekly_pnl + floating_loss,
            'daily_limit': self.daily_max_loss_pct,
            'weekly_limit': self.weekly_max_loss_pct,
            'single_trade_limit': self.single_trade_max_loss_pct,
        }


if __name__ == '__main__':
    cb = CircuitBreaker()
    s = cb.status()
    print("=== 斷路器狀態 ===")
    print(f"  今日 P&L:  {s['daily_pnl']:.2f} USDT (上限: -{s['daily_limit']*100:.0f}%)")
    print(f"  本週 P&L:  {s['weekly_pnl']:.2f} USDT (上限: -{s['weekly_limit']*100:.0f}%)")
    print(f"  單筆上限:  -{s['single_trade_limit']*100:.0f}%")
    ok, reason = cb.check_pre_trade(10000.0)
    print(f"  開倉許可:  {'[通過] 允許' if ok else ' 禁止'} — {reason}")
