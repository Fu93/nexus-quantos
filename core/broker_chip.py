# -*- coding: utf-8 -*-
"""
core/broker_chip.py
Match dated institutional flows to market volume, typical prices and published branch rankings.
"""
import os
import math
import json
import logging
import sqlite3
import time
import threading
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field

from core.db_helper import db_session
from core.paths import DATA_DIR, FROZEN_DEMO

logger = logging.getLogger(__name__)

# Backward-compatible directory exports. A branch's identity cannot establish
# the holding period, nationality or strategy of a client.
INSTITUTIONAL_WHALE_DIRECTORY: Dict[str, Any] = {}
SCALPER_BROKER_MAP = INSTITUTIONAL_WHALE_DIRECTORY
SCALPER_BROKERS: List[str] = []


@dataclass
class ChipAnalysisResult:
    code: str
    price: float
    chip_score: Optional[float]        # 0.0 ~ 100.0 when all score inputs are measured
    safety_grade: str                  # Legacy display field, no implied investment safety
    concentration_1d: Optional[float]  # 1 日法人淨額占成交量 %
    concentration_5d: Optional[float]  # 5 日法人淨額占成交量 %
    concentration_20d: Optional[float] # 20日推估集中度 % (無官方三大法人資料時為 None)
    broker_breadth_diff: Optional[int]  # Full-market counts cannot be inferred from ranked flows.
    anchor_cost: float                 # 主力/法人加權錨定成本 (20日 Typical Price VWAP)
    anchor_cost_60d: float = 0.0       # 季線長波段主力成本 (60日 Typical Price VWAP)
    defense_zone: str = ""             # 主力多週期成本防線區間
    deviation_pct: float = 0.0         # 現價距主力成本偏離度 %
    deviation_60d_pct: float = 0.0     # 現價距季線成本偏離度 %
    dev_z_20d: float = 0.0             # 現價偏離 20d VWAP 之統計標準差 Z-Score
    is_scalper_dominant: Optional[bool] = None
    scalper_penetration_pct: Optional[float] = None
    scalper_warning: str = ""
    price_volume_spike: Optional[float] = None
    price_volume_note: str = ""
    digestion_guide: str = ""          # 隔日沖開盤早盤消化判讀指南
    dominant_faction: str = ""         # 主力派別: 【真波段主力鎖碼】/ 【隔日沖極限短線】/ 【散戶渙散出貨】
    tactics_playbook: str = ""         # 主力操盤手起手式判讀
    obv_status: str = ""               # OBV 能量潮狀態 (頂背離 / 底背離 / 價量齊揚 / 常態)
    is_distributing: bool = False      # 是否出現高檔主力派發跡象
    volume_structure_desc: str = ""    # 量能結構與派發/吸籌診斷
    streak_days: Optional[int] = None               # 法人/主力連續買超天數
    summary: str = ""
    score_conc: Optional[float] = None            # 集中度子項得分 (max 20)
    score_dev: float = 0.0             # 成本偏離子項得分 (max 25)
    score_inst: Optional[float] = None            # 官方三大法人動向子項得分 (max 20)
    score_obv: float = 0.0             # 量能結構子項得分 (max 15)
    score_breadth: Optional[float] = None
    score_scalper: Optional[float] = None
    score_price_volume: Optional[float] = None
    # 2026-10-20 (AUDIT): 分數必須標註哪些子項有真實輸入支撐，
    # 缺輸入時終端得以降級為 None，而非把中性預設分數當實測值。
    score_coverage_pct: float = 0.0    # 有真實輸入支撐的子權重總和 (0~100)
    score_components_missing: List[str] = field(default_factory=list)
    institutional_sessions: int = 0
    price_sessions: int = 0
    price_date: Optional[str] = None
    vwap_sessions: int = 0
    matched_inst_sessions: int = 0
    formula_detail: str = ""           # 第二層子權重明細公式
    # 官方三大法人交易所真實數據與真實集中度
    inst_date: str = ""                # 交易日期
    inst_source: Optional[str] = None
    foreign_net_lots: Optional[float] = None      # 外陸資當日買賣超張數
    trust_net_lots: Optional[float] = None        # 投信當日買賣超張數
    dealer_net_lots: Optional[float] = None       # 自營商當日買賣超張數 (合計)
    dealer_prop_lots: Optional[float] = None      # 自營商自行買賣張數
    dealer_hedge_lots: Optional[float] = None     # 自營商避險張數
    dealer_tactics: str = ""           # 自營商真假買盤戰術解碼
    total_inst_lots: Optional[float] = None       # 三大法人合計當日買賣超張數
    inst_streak_foreign: Optional[int] = None       # 外資連買(+)或連賣(-)天數
    inst_streak_trust: Optional[int] = None         # 投信連買(+)或連賣(-)天數
    foreign_5d_lots: Optional[float] = None       # 外資近5日累計買賣超張數
    trust_5d_lots: Optional[float] = None         # 投信近5日累計買賣超張數
    total_5d_lots: Optional[float] = None         # 三大法人近5日累計買賣超張數
    foreign_20d_lots: Optional[float] = None      # 外資近20日波段累計買賣超張數
    trust_20d_lots: Optional[float] = None        # 投信近20日波段累計買賣超張數
    dealer_prop_5d_lots: Optional[float] = None   # 自營自行近5日累計買賣超張數
    dealer_hedge_5d_lots: Optional[float] = None  # 自營避險近5日累計買賣超張數
    inst_volume_ratio: Optional[float] = None     # 法人買賣超佔當日成交量比重 %
    inst_conviction_tag: str = ""      # 法人籌碼格局診斷標籤
    inst_conc_5d_pct: Optional[float] = None      # 真實三大法人籌碼集中度 (佔成交量%)
    foreign_conc_5d_pct: Optional[float] = None   # 外資淨買賣佔總成交量%
    trust_conc_5d_pct: Optional[float] = None     # 投信淨買賣佔總成交量%
    kline_vol_skew_5d: float = 0.0     # 5日K棒量能主動偏向 (價量動能輔助指標, %)
    kline_vol_skew_20d: float = 0.0    # 20日K棒量能主動偏向 (價量動能輔助指標, %)
    is_inst_backed: bool = False       # 籌碼集中度是否由官方三大法人真實數據支撐
    # 真・券商分點穿透細項 (Broker Branch Details)
    has_branch_data: bool = False
    branch_date: str = ""
    top_foreign_sellers: List[Dict[str, Any]] = field(default_factory=list)
    top_foreign_buyers: List[Dict[str, Any]] = field(default_factory=list)
    scalper_actions: List[Dict[str, Any]] = field(default_factory=list)
    swing_whales: List[Dict[str, Any]] = field(default_factory=list)
    quant_foreign_actions: List[Dict[str, Any]] = field(default_factory=list)
    inst_hq_actions: List[Dict[str, Any]] = field(default_factory=list)
    top_buyers: List[Dict[str, Any]] = field(default_factory=list)
    top_sellers: List[Dict[str, Any]] = field(default_factory=list)
    full_branch_lists: bool = False
    net_top15_diff: Optional[int] = None
    concentration_top15_pct: Optional[float] = None
    foreign_custody_divergence: Optional[bool] = None
    foreign_divergence_note: str = ""
    # 分點陣營血統與次日早盤隔日沖衝擊波
    scalper_dump_lots: Optional[int] = None
    faction_purity: Optional[float] = None
    dump_impact_pct: Optional[float] = None
    early_morning_tactics: str = ""
    quant_foreign_pct: Optional[float] = None
    swing_whale_pct: Optional[float] = None


class InstitutionalDataManager:
    """
    官方三大法人數據管理與快取引擎 (TWSE & TPEx)
    支援高速 SQLite 快取與多日連買連賣歷史追蹤
    """
    # Coalesce scans across symbols without sharing stale status across databases.
    _attempts: Dict[str, tuple[str, float]] = {}
    _SYNC_MIN_INTERVAL = 30 * 60
    _sync_lock = threading.Lock()

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._init_db()

    def _init_db(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        try:
            with db_session(self.db_path) as conn:
                conn.execute("""
                CREATE TABLE IF NOT EXISTS institutional_daily (
                    trade_date TEXT,
                    code TEXT,
                    foreign_net INTEGER,
                    trust_net INTEGER,
                    dealer_net INTEGER,
                    total_net INTEGER,
                    fetched_at TEXT,
                    dealer_prop_net INTEGER,
                    dealer_hedge_net INTEGER,
                    PRIMARY KEY (trade_date, code)
                )
                """)
                # 自動平滑遷移現有資料庫欄位
                cur = conn.cursor()
                cur.execute("PRAGMA table_info(institutional_daily)")
                cols = [r[1] for r in cur.fetchall()]
                if 'dealer_prop_net' not in cols:
                    conn.execute("ALTER TABLE institutional_daily ADD COLUMN dealer_prop_net INTEGER")
                if 'dealer_hedge_net' not in cols:
                    conn.execute("ALTER TABLE institutional_daily ADD COLUMN dealer_hedge_net INTEGER")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_inst_code_date ON institutional_daily (code, trade_date DESC)")
                conn.commit()
        except sqlite3.Error as exc:
            logger.warning("Institutional cache unavailable (%s)", type(exc).__name__)

    def _sync_market_if_needed(self, blocking: bool = False):
        """Refresh at most once per DB and completed session per half hour."""
        from core.institutional_flows import reporting_day
        if FROZEN_DEMO or os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
            return
        key, day, now = os.path.realpath(self.db_path), reporting_day(), time.monotonic()
        with self._sync_lock:
            previous = self._attempts.get(key)
            if previous and previous[0] == day and 0 <= now - previous[1] < self._SYNC_MIN_INTERVAL:
                return
            self._attempts[key] = (day, now)
        if blocking:
            self._do_sync_market(day)
        else:
            threading.Thread(target=self._do_sync_market, args=(day,), daemon=True).start()

    def _do_sync_market(self, day=None):
        """Do not hold the scheduling lock during HTTP or SQLite I/O."""
        from core.institutional_flows import has_both_boards, reporting_day
        from core.market_data_sync import MarketDataSync

        if FROZEN_DEMO or os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
            return
        try:
            day = reporting_day(day)
            with db_session(self.db_path, readonly=True) as db:
                if has_both_boards(db, day):
                    return
            MarketDataSync(self.db_path).sync_institutional_chips(day)
        except (ValueError, OSError, sqlite3.Error) as exc:
            logger.warning("Institutional refresh unavailable (%s)", type(exc).__name__)

    def _store_board(self, board, date_str):
        from core.institutional_flows import publish, reporting_day
        from core.market_data_sync import MarketDataSync

        try:
            day = reporting_day(date_str)
            source = MarketDataSync(self.db_path)
            rows = source._fetch_twse_t86(day) if board == "TWSE" else source._fetch_tpex_institutional(day)
            return publish(self.db_path, day, rows) > 0
        except (ValueError, OSError, sqlite3.Error) as exc:
            logger.warning("%s report unavailable (%s)", board, type(exc).__name__)
            return False

    def fetch_and_store_twse(self, date_str: Optional[str] = None) -> bool:
        return self._store_board("TWSE", date_str)

    def fetch_and_store_tpex(self, date_str: Optional[str] = None) -> bool:
        return self._store_board("TPEX", date_str)

    def get_stock_institutional(self, code: str, limit: int = 60, *, as_of_date=None, refresh=True) -> Dict[str, Any]:
        """Combine publications by date, preserving missing fields and exact share signs."""
        from core.institutional_flows import history, net_lots, reporting_day, signed_streak

        error = ""
        try:
            if refresh and (as_of_date is None or as_of_date == reporting_day()):
                self._sync_market_if_needed()
            series = history(self.db_path, code, as_of_date=as_of_date, limit=limit)
        except (sqlite3.Error, OSError, TypeError, ValueError, KeyError) as exc:
            error, series = type(exc).__name__, []
        latest = series[0] if series else None
        prop, hedge = net_lots(series, "proprietary", 1), net_lots(series, "hedge", 1)
        tag = ""
        if latest:
            tag = "法人淨買超" if latest.total > 0 else "法人淨賣超" if latest.total < 0 else "法人淨額為零"
        result = {
            "has_data": bool(series), "data_ok": not error, "error": error,
            "inst_date": latest.day if latest else "",
            "inst_source": latest.source if latest else None,
            "inst_days_available": len(series),
            "institutional_dates": [row.day for row in series[:20]],
            "foreign_net_lots": net_lots(series, "foreign", 1),
            "trust_net_lots": net_lots(series, "trust", 1),
            "dealer_net_lots": net_lots(series, "dealer", 1),
            "total_inst_lots": net_lots(series, "total", 1),
            "dealer_prop_lots": prop, "dealer_hedge_lots": hedge,
            "dealer_tactics": (f"自營商自行 {prop:+.3f} 張，避險 {hedge:+.3f} 張"
                               if prop is not None and hedge is not None else "自營商分項無資料"),
            "inst_streak_foreign": signed_streak(series, "foreign"),
            "inst_streak_trust": signed_streak(series, "trust"),
            "inst_conviction_tag": tag,
            "dealer_prop_5d_lots": net_lots(series, "proprietary", 5),
            "dealer_hedge_5d_lots": net_lots(series, "hedge", 5),
        }
        for width in (5, 20):
            for category in ("foreign", "trust", "dealer", "total"):
                result[f"{category}_{width}d_lots"] = net_lots(series, category, width)
        return result


class BrokerChipEngine:
    def __init__(self, data_dir: Optional[str] = None):
        self.data_dir = data_dir or os.fspath(DATA_DIR)
        db_path = os.path.join(self.data_dir, "market_data.db")
        self.inst_mgr = InstitutionalDataManager(os.path.join(self.data_dir, "institutional.db"))
        from .broker_branch_pipeline import BrokerBranchPipeline
        self.branch_pipeline = BrokerBranchPipeline(db_path)

    @classmethod
    def get_scalper_directory(cls) -> Dict[str, Dict[str, str]]:
        """Legacy directory accessor. Ranked lots do not determine trading style."""
        return {}

    def analyze_chips(self, code: str, o: Optional[List[float]] = None, h: Optional[List[float]] = None,
                      l: Optional[List[float]] = None, c: Optional[List[float]] = None, v: Optional[List[float]] = None,
                      inst_flow: Optional[int] = None, inst_streak: int = 0,
                      dates: Optional[List[str]] = None) -> ChipAnalysisResult:
        """
        全維度主力籌碼精確計算:
        包含官方三大法人真實進出、多週期 VWAP 主力加權成本、OBV 背離與隔日沖滲透率。
        """
        # An explicit empty series means the caller already looked it up.
        if c is None:
            try:
                from .data_router import DataRouter
                dates, o, h, l, c, v = DataRouter().get_ohlcv(code)
            except Exception:
                o, h, l, c, v = [], [], [], [], []

        n = len(c) if c else 0
        if (not n or any(not series or len(series) != n for series in (o, h, l, v))
                or any(not isinstance(x, (float, int)) or not math.isfinite(x) or x <= 0
                       for prices in (o, h, l, c) for x in prices)
                or any(not isinstance(x, (float, int)) or not math.isfinite(x) or x < 0 for x in v)):
            n, o, h, l, c, v, dates = 0, [], [], [], [], [], []
        price = c[-1] if c else 0.0
        v_clean = list(v) if v else []
        dates = [str(d)[:10] for d in dates] if dates and len(dates) == n else []
        if any(a >= b for a, b in zip(dates, dates[1:])):
            dates = []

        # 0. 讀取官方三大法人交易所日報快取
        inst_info = self.inst_mgr.get_stock_institutional(code, as_of_date=dates[-1] if dates else None)
        has_inst = inst_info.get("has_data", False)
        fn_lots = inst_info.get("foreign_net_lots")
        tn_lots = inst_info.get("trust_net_lots")
        dn_lots = inst_info.get("dealer_net_lots")
        dp_lots = inst_info.get("dealer_prop_lots")
        dh_lots = inst_info.get("dealer_hedge_lots")
        dealer_tactics = inst_info.get("dealer_tactics", "")
        tot_inst_lots = inst_info.get("total_inst_lots")
        s_foreign = inst_info.get("inst_streak_foreign")
        s_trust = inst_info.get("inst_streak_trust")
        f_5d_lots = inst_info.get("foreign_5d_lots")
        t_5d_lots = inst_info.get("trust_5d_lots")
        dp_5d_lots = inst_info.get("dealer_prop_5d_lots")
        dh_5d_lots = inst_info.get("dealer_hedge_5d_lots")
        tot_5d_lots = inst_info.get("total_5d_lots")
        f_20d_lots = inst_info.get("foreign_20d_lots")
        t_20d_lots = inst_info.get("trust_20d_lots")
        tot_20d_lots = inst_info.get("total_20d_lots")
        inst_date = inst_info.get("inst_date", "")
        inst_tag = inst_info.get("inst_conviction_tag", "")

        branch_res = self.branch_pipeline.fetch_branch_details(
            code, as_of_date=dates[-1] if dates else None,
        )
        has_branch = branch_res.has_data

        # Match exact sessions before dividing a reported flow by trading volume.
        # The database may contain 60 reports, but its five-day sum uses only five.
        matched = 0
        if has_inst:
            for trade_day, report_day in zip(reversed(dates), inst_info.get("institutional_dates", ())):
                if trade_day != report_day:
                    break
                matched += 1

        # 計算法人佔當日成交量比例
        inst_vol_ratio = None
        if matched and v_clean[-1] > 0:
            inst_vol_ratio = round(abs(tot_inst_lots * 1000.0) / v_clean[-1] * 100.0, 1)

        recent_5_vol = sum(v_clean[-5:]) if n >= 5 else sum(v_clean)
        recent_20_vol = sum(v_clean[-20:]) if n >= 20 else sum(v_clean)
        up_vol_5 = sum(v_clean[i] for i in range(max(0, n-5), n) if c[i] >= o[i])
        down_vol_5 = sum(v_clean[i] for i in range(max(0, n-5), n) if c[i] < o[i])
        # 價量動能輔助指標：K棒量能偏向 (-100% ~ +100%)，明確標註為動能，嚴禁偽裝為籌碼
        kline_vol_skew_5d = round(((up_vol_5 - down_vol_5) / (recent_5_vol + 1e-9)) * 100.0, 2)

        inst_days = inst_info.get("inst_days_available", 0)
        is_inst_backed = matched >= 5 and min(v_clean[-5:]) > 0

        if is_inst_backed:
            # 以實際官方法人日報對應天數之總成交量作為分母，計算真實三大法人集中度
            denom_vol = recent_5_vol
            inst_conc_5d_pct = round((tot_5d_lots * 1000.0) / (denom_vol + 1e-9) * 100.0, 2)
            foreign_conc_5d_pct = round((f_5d_lots * 1000.0) / (denom_vol + 1e-9) * 100.0, 2)
            trust_conc_5d_pct = round((t_5d_lots * 1000.0) / (denom_vol + 1e-9) * 100.0, 2)
            conc_5d = inst_conc_5d_pct
        else:
            inst_conc_5d_pct = foreign_conc_5d_pct = trust_conc_5d_pct = conc_5d = None

        # 1日真實三大法人集中度 (佔當日成交量%)
        if matched and v_clean[-1] > 0:
            conc_1d = round((tot_inst_lots * 1000.0) / v_clean[-1] * 100.0, 2)
        else:
            conc_1d = None

        up_vol_20 = sum(v_clean[i] for i in range(max(0, n-20), n) if c[i] >= o[i])
        down_vol_20 = sum(v_clean[i] for i in range(max(0, n-20), n) if c[i] < o[i])
        kline_vol_skew_20d = round(((up_vol_20 - down_vol_20) / (recent_20_vol + 1e-9)) * 100.0, 2)
        if matched >= 20 and min(v_clean[-20:]) > 0:
            conc_20d = round((tot_20d_lots * 1000.0) / (recent_20_vol + 1e-9) * 100.0, 2)
        else:
            conc_20d = None

        # Two top-15 lists give net lots, not the count of buyers minus sellers.
        broker_breadth = None
        vwap_sessions = next((days for days in (60, 20) if n >= days and min(v_clean[-days:]) > 0), 0)

        # 3. 主力/法人錨定成本線計算 (Volume-Weighted Average Price, VWAP)
        # 業界嚴謹標準：採 Typical Price = (H + L + C) / 3 結合成交量加權
        if n >= 20:
            tp_20 = [(h[i] + l[i] + c[i]) / 3.0 for i in range(n-20, n)]
            v_20 = v_clean[n-20:n]
            v_sum = sum(v_20)
            anchor_cost = round(sum(tp_20[i] * v_20[i] for i in range(20)) / v_sum, 2) if v_sum > 0 else price
            var_vwap = sum(v_20[i] * ((tp_20[i] - anchor_cost) ** 2) for i in range(20)) / v_sum if v_sum > 0 else 1.0
            vwap_std_20d = math.sqrt(max(0.01, var_vwap))
        else:
            anchor_cost = round(sum(c) / len(c), 2) if c else price
            vwap_std_20d = price * 0.03

        if n >= 60:
            tp_60 = [(h[i] + l[i] + c[i]) / 3.0 for i in range(n-60, n)]
            v_60 = v_clean[n-60:n]
            v_sum_60 = sum(v_60)
            anchor_cost_60d = round(sum(tp_60[i] * v_60[i] for i in range(60)) / v_sum_60, 2) if v_sum_60 > 0 else anchor_cost
        else:
            anchor_cost_60d = anchor_cost

        dev_pct = round(((price - anchor_cost) / (anchor_cost + 1e-9)) * 100.0, 2)
        dev_60d_pct = round(((price - anchor_cost_60d) / (anchor_cost_60d + 1e-9)) * 100.0, 2)
        dev_z_20d = round((price - anchor_cost) / (vwap_std_20d + 1e-9), 2)
        defense_zone = f"{min(anchor_cost, anchor_cost_60d):.2f} ~ {max(anchor_cost, anchor_cost_60d):.2f}"

        # A price/volume change is observable without attributing it to any trader.
        spike = None
        spike_note = ""
        if n >= 5 and min(v_clean[-5:]) > 0:
            day_gain = (c[-1] / (c[-2] + 1e-9) - 1.0) * 100.0
            prev_5_avg_v = (sum(v_clean[-5:-1]) / 4.0) + 1e-9
            vol_ratio = v_clean[-1] / prev_5_avg_v
            hl_range = h[-1] - l[-1]
            close_pos = (c[-1] - l[-1]) / (hl_range + 1e-9) if hl_range > 0 else 0.5
            
            if day_gain >= 5.0 and vol_ratio >= 1.5:
                gain_factor = min(2.5, max(0.5, (day_gain - 3.0) / 3.5))
                vol_factor = min(2.8, max(0.8, (vol_ratio - 1.0) / 1.5))
                close_factor = 1.25 if close_pos >= 0.80 else (0.85 if close_pos < 0.50 else 1.0)
                raw_spike = gain_factor * vol_factor * close_factor * 15.0
                spike = round(min(75.0, raw_spike), 1)
            elif day_gain > 1.5 and vol_ratio >= 1.2:
                spike = round(min(20.0, day_gain * 1.2 + (vol_ratio - 1.0) * 4.0), 1)
            else:
                spike = round(max(0.0, min(10.0, (vol_ratio - 1.0) * 3.0)), 1) if vol_ratio > 1.0 else 0.0

            spike_note = f"短線價量變化指標 {spike:.1f} 分，無法推斷交易人或次日委託。"

        # 5. OBV (能量潮指標) 與量能結構背離診斷
        obv = [0.0] * n
        for i in range(1, n):
            if c[i] > c[i-1]:
                obv[i] = obv[i-1] + v_clean[i]
            elif c[i] < c[i-1]:
                obv[i] = obv[i-1] - v_clean[i]
            else:
                obv[i] = obv[i-1]

        is_distributing = False
        obv_status = "樣本不足"
        vol_structure_desc = "需至少 20 筆量價資料。"
        if n >= 20 and recent_20_vol > 0:
            p_max_20 = max(c[-20:])
            p_curr = c[-1]
            # OBV has an arbitrary origin and can be negative. Compare its
            # distance from the rolling high to the *range*, not the level.
            obv_high = max(obv[-20:])
            span = obv_high - min(obv[-20:])
            drawdown = (obv_high - obv[-1]) / span if span > 0 else None
            obv_status = "無明顯背離"
            vol_structure_desc = "OBV 僅反映收盤方向與成交量，無法識別交易人。"
            if drawdown is not None:
                if (p_curr >= p_max_20 * 0.99 or dev_pct >= 5.0) and drawdown > 0.10:
                    is_distributing = True
                    obv_status = "量價頂背離"
                elif p_curr >= p_max_20 * 0.98 and drawdown <= 0.05:
                    obv_status = "價量齊揚"
                elif p_curr <= min(c[-20:]) * 1.03 and obv[-1] > obv[-10]:
                    obv_status = "量價底背離"
                vol_structure_desc = f"OBV 距 20 日高點為該期全距的 {drawdown:.1%}。"

        # 6. 多維籌碼評分 (0 ~ 100) — 100% 依據客觀真實數據，徹底剔除虛構分點指標
        # 集中度 25%, 成本偏離 25%, 官方法人 25%, OBV結構 15%, 短線急拉安全 10%
        if is_inst_backed:
            # 官方三大法人真實集中度：基準 12.5 分，每 +1% 淨買超加 1.5 分，每 -1% 淨賣超扣 1.5 分，範圍 0 ~ 25 分
            score_conc = round(max(0.0, min(25.0, 12.5 + inst_conc_5d_pct * 1.5)), 1)
        else:
            score_conc = None

        # 偏離度連續評分 (貼近成本區最優，偏離過大扣分, 0 ~ 25 分)
        if -2.0 <= dev_pct <= 4.0:
            score_dev = 25.0
        elif dev_pct > 4.0:
            score_dev = round(max(0.0, 25.0 - (dev_pct - 4.0) * 1.3), 1)
        else:
            score_dev = round(max(0.0, 25.0 - abs(dev_pct - (-2.0)) * 1.5), 1)

        # 官方法人評分 (真實交易所數據, 0 ~ 25 分)
        if matched:
            if tn_lots >= 100.0 or (fn_lots >= 1000.0 and s_foreign >= 2):
                score_inst = 25.0
            elif tot_inst_lots > 0 and tn_lots >= 0:
                score_inst = 20.0
            elif abs(tot_inst_lots) < 50.0 and tn_lots == 0.0:
                score_inst = 15.0  # 中性內資盤
            elif tot_inst_lots < -300.0 or fn_lots < -300.0:
                score_inst = 5.0   # 法人大舉倒貨懲罰
            else:
                score_inst = 10.0   # 偏空調節
        else:
            score_inst = None

        # OBV量能結構評分 (0 ~ 15 分)
        if is_distributing:
            score_obv = 3.0
        elif "價量齊揚" in obv_status or "底背離" in obv_status:
            score_obv = 15.0
        else:
            score_obv = 10.0

        score_spike = None if spike is None else 0.0 if spike >= 28 else 5.0 if spike >= 15 else 10.0

        # Missing inputs remain visible as a coverage shortfall.
        score_components = (
            ("concentration_institutional", 25.0, bool(is_inst_backed)),
            ("cost_anchor", 25.0, vwap_sessions >= 20),
            ("institutional_flow", 25.0, matched >= 1),
            ("obv_structure", 15.0, n >= 20 and recent_20_vol > 0),
            ("price_volume_spike", 10.0, n >= 5 and min(v_clean[-5:]) > 0),
        )
        score_coverage_pct = round(sum(w for _, w, ok in score_components if ok), 1)
        score_components_missing = [name for name, _, ok in score_components if not ok]

        total_score = (round(score_conc + score_dev + score_inst + score_obv + score_spike, 1)
                       if not score_components_missing else None)
        # Published branch rankings contain no account-level identities or orders.
        is_trust_buying = has_inst and tn_lots > 0
        dominant_faction = f"法人日報 {inst_date}" if has_inst else "缺少法人日報"
        grade = ""
        tactics_playbook = "分點排行榜僅涵蓋部分成交，無法還原持股、交易人或買賣意圖。"
        digestion_guide = f"模型輸入覆蓋率 {score_coverage_pct:g}%。"
        conc_label = (f"五日法人淨額占量 {conc_5d:+.2f}%" if is_inst_backed
                      else f"五日法人淨額占量缺少完整對應樣本（已對齊 {min(5, matched)}/5 日）")
        summary = f"{dominant_faction} | {conc_label} | {digestion_guide}"
        if vwap_sessions >= 20:
            summary += f" | 20 日成交量加權典型價 {anchor_cost:.2f} (偏離 {dev_pct:+.1f}%)"
        formula_detail = (
            f"法人淨額占量({score_conc:.1f}/25) + 成交均價偏離({score_dev:.1f}/25) + "
            f"法人淨額({score_inst:.1f}/25) + OBV({score_obv:.1f}/15) + "
            f"價量變化({score_spike:.1f}/10) = {total_score:.1f}"
        ) if not score_components_missing else f"缺少輸入 {', '.join(score_components_missing)}"

        return ChipAnalysisResult(
            code=code,
            price=price,
            chip_score=total_score,
            safety_grade=grade,
            concentration_1d=conc_1d,
            concentration_5d=conc_5d,
            concentration_20d=conc_20d,
            broker_breadth_diff=broker_breadth,
            anchor_cost=anchor_cost,
            anchor_cost_60d=anchor_cost_60d,
            defense_zone=defense_zone,
            deviation_pct=dev_pct,
            deviation_60d_pct=dev_60d_pct,
            dev_z_20d=dev_z_20d,
            price_volume_spike=spike, price_volume_note=spike_note,
            digestion_guide=digestion_guide,
            dominant_faction=dominant_faction,
            tactics_playbook=tactics_playbook,
            obv_status=obv_status,
            is_distributing=is_distributing,
            volume_structure_desc=vol_structure_desc,
            streak_days=s_trust if is_trust_buying else s_foreign,
            summary=summary,
            score_conc=score_conc,
            score_dev=score_dev,
            score_inst=score_inst,
            score_obv=score_obv,
            score_price_volume=score_spike,
            score_coverage_pct=score_coverage_pct,
            score_components_missing=score_components_missing,
            price_sessions=n, price_date=dates[-1] if dates else None,
            vwap_sessions=vwap_sessions, institutional_sessions=inst_days,
            matched_inst_sessions=matched,
            formula_detail=formula_detail,
            inst_date=inst_date, inst_source=inst_info.get("inst_source"),
            foreign_net_lots=fn_lots,
            trust_net_lots=tn_lots,
            dealer_net_lots=dn_lots,
            dealer_prop_lots=dp_lots,
            dealer_hedge_lots=dh_lots,
            dealer_tactics=dealer_tactics,
            total_inst_lots=tot_inst_lots,
            inst_streak_foreign=s_foreign,
            inst_streak_trust=s_trust,
            foreign_5d_lots=f_5d_lots,
            trust_5d_lots=t_5d_lots,
            total_5d_lots=tot_5d_lots,
            foreign_20d_lots=f_20d_lots,
            trust_20d_lots=t_20d_lots,
            dealer_prop_5d_lots=dp_5d_lots,
            dealer_hedge_5d_lots=dh_5d_lots,
            inst_volume_ratio=inst_vol_ratio,
            inst_conviction_tag=inst_tag,
            inst_conc_5d_pct=inst_conc_5d_pct,
            foreign_conc_5d_pct=foreign_conc_5d_pct,
            trust_conc_5d_pct=trust_conc_5d_pct,
            kline_vol_skew_5d=kline_vol_skew_5d,
            kline_vol_skew_20d=kline_vol_skew_20d,
            is_inst_backed=is_inst_backed,
            has_branch_data=has_branch,
            branch_date=branch_res.update_date if has_branch else "",
            top_foreign_sellers=[x.__dict__ for x in branch_res.top_foreign_sellers],
            top_foreign_buyers=[x.__dict__ for x in branch_res.top_foreign_buyers],
            scalper_actions=[x.__dict__ for x in branch_res.scalper_actions],
            swing_whales=[x.__dict__ for x in branch_res.swing_whales] if hasattr(branch_res, 'swing_whales') else [],
            quant_foreign_actions=[x.__dict__ for x in branch_res.quant_foreign_actions] if hasattr(branch_res, 'quant_foreign_actions') else [],
            inst_hq_actions=[x.__dict__ for x in branch_res.inst_hq_actions] if hasattr(branch_res, 'inst_hq_actions') else [],
            top_buyers=[x.__dict__ for x in branch_res.top_buyers],
            top_sellers=[x.__dict__ for x in branch_res.top_sellers],
            full_branch_lists=branch_res.full_lists,
            net_top15_diff=branch_res.net_top15_diff,
            concentration_top15_pct=branch_res.concentration_top15_pct,
            foreign_divergence_note="",
            early_morning_tactics=""
        )




# Restored 2026-09-27 via transcript/pyc, bytecode-verified

# ---------------------------------------------------------------------------
# Broker Directory Dynamic Loading / Hot-Reload API
# ---------------------------------------------------------------------------

import pathlib as _pathlib

DEFAULT_BROKER_DIRECTORY_PATH: str = str(
    _pathlib.Path(__file__).parent.parent / "data" / "broker_directory.json"
)

_runtime_directory: Dict[str, Any] = {}


def _build_default_directory() -> Dict[str, Any]:
    """Return a copy of the built-in institutional whale directory."""
    return dict(INSTITUTIONAL_WHALE_DIRECTORY)


def load_broker_directory(path: Optional[str] = None) -> Dict[str, Any]:
    """Load broker directory from *path* (JSON file).
    Falls back to the built-in ``INSTITUTIONAL_WHALE_DIRECTORY`` if the file
    is missing or cannot be parsed.
    """
    target = path if path is not None else DEFAULT_BROKER_DIRECTORY_PATH
    try:
        with open(target, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data:
            return data
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        pass
    return _build_default_directory()


def save_broker_directory(data: Dict[str, Any], path: Optional[str] = None) -> bool:
    """Persist *data* as JSON to *path*.
    Returns ``True`` on success, ``False`` on error.
    """
    target = path if path is not None else DEFAULT_BROKER_DIRECTORY_PATH
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def reload_broker_directory(path: Optional[str] = None) -> Dict[str, Any]:
    """Reload broker directory from *path* and update the module-level runtime
    cache.  Returns the newly loaded directory dict.
    """
    global _runtime_directory
    _runtime_directory = load_broker_directory(path)
    return _runtime_directory
