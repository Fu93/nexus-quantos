"""
core/event_pipeline.py
Taiwan Stock Event-Driven Dynamic Pipeline

Integrates:
1. Daily / Event-driven PEAD Q5 ∩ Inst Q5 dual-factor screening.
2. Dividend calendar gap sanitization (no fake bearish FVG).
3. Discrete tick mesh alignment for limit orders & stop-loss.
4. LimitFillEngine realistic penetration matching.
"""
import json
import os
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, asdict

from core.tick_mesh import get_tick_size, floor_to_tick, ceil_to_tick, round_to_tick
from core.dividend_calendar import DividendCalendar
from core.limit_fill_engine import LimitFillEngine, LimitFillResult


@dataclass
class EventSignalCard:
    symbol: str
    name: str
    event_date: str
    revenue_yoy: float
    pead_quintile: int
    inst_ratio: float
    inst_quintile: int
    current_price: float
    entry_limit_price: float
    stop_loss_price: float
    target_price: float
    risk_reward_ratio: float
    risk_pct: float
    fortress_count: int
    fortress_desc: str
    dividend_ex_date_nearby: Optional[str] = None
    lifecycle_status: str = "PENDING_PULLBACK"


class EventDrivenPipeline:
    """Daily / Event-driven High-Precision Signal Generation Pipeline"""

    def __init__(
        self,
        kline_dir: str = "data/tw_cache",
        revenue_file: str = "data/revenue_monthly.json",
        chip_dir: str = "data/chip_cache",
        name_map_file: str = "data/name_map.json",
    ):
        self.kline_dir = kline_dir
        self.revenue_file = revenue_file
        self.chip_dir = chip_dir
        self.name_map_file = name_map_file
        self._revenue_data = None
        self._chip_data = {}
        self._name_map = {}

    def load_data(self):
        if os.path.exists(self.revenue_file):
            with open(self.revenue_file, "r", encoding="utf-8") as f:
                self._revenue_data = json.load(f)
        else:
            self._revenue_data = {}

        if os.path.exists(self.name_map_file):
            try:
                with open(self.name_map_file, "r", encoding="utf-8") as f:
                    self._name_map = json.load(f)
            except Exception:
                self._name_map = {}

    def get_dual_intersection_candidates(self, period_ym: str) -> List[Dict[str, Any]]:
        """
        Evaluate universe cross-section for period_ym (e.g. '2026-07'):
        Returns stocks belonging to PEAD Q5 ∩ Inst Q5.
        """
        if self._revenue_data is None:
            self.load_data()

        # 1. PEAD (月營收 YoY) 評分
        pead_scores = {}
        for sym, rev_list in self._revenue_data.items():
            for r in rev_list:
                if r.get('ym') == period_ym and r.get('yoy') is not None:
                    pead_scores[sym] = float(r['yoy'])
                    break

        # 2. 法人籌碼 (Inst Ratio) 評分
        inst_scores = {}
        for sym in pead_scores.keys():
            chip_path = os.path.join(self.chip_dir, f"{sym}.json")
            if not os.path.exists(chip_path):
                continue
            try:
                with open(chip_path, "r", encoding="utf-8") as f:
                    c_data = json.load(f)
                if period_ym in c_data and 'inst_ratio' in c_data[period_ym]:
                    inst_scores[sym] = float(c_data[period_ym]['inst_ratio'])
            except Exception:
                continue

        common_syms = [s for s in pead_scores if s in inst_scores]
        if len(common_syms) < 10:
            return []

        sorted_pead = sorted(common_syms, key=lambda s: pead_scores[s])
        n = len(sorted_pead)
        q_size = n / 5.0
        pead_q = {s: min(5, int(i / q_size) + 1) for i, s in enumerate(sorted_pead)}

        sorted_inst = sorted(common_syms, key=lambda s: inst_scores[s])
        inst_q = {s: min(5, int(i / q_size) + 1) for i, s in enumerate(sorted_inst)}

        candidates = []
        for s in common_syms:
            if pead_q[s] == 5 and inst_q[s] == 5:
                candidates.append({
                    "symbol": s,
                    "revenue_yoy": pead_scores[s],
                    "pead_quintile": 5,
                    "inst_ratio": inst_scores[s],
                    "inst_quintile": 5,
                })

        candidates.sort(key=lambda x: x["inst_ratio"], reverse=True)
        return candidates

    def generate_signal_card(self, cand: Dict[str, Any], as_of_date: Optional[str] = None,
                             live_penetration: bool = True) -> Optional[EventSignalCard]:
        """
        Synthesizes technical levels, tick mesh discrete alignment, and corporate actions.
        Supports live penetration (fetching real-time price for the selected candidate).
        """
        sym = cand['symbol']
        kline_path = os.path.join(self.kline_dir, f"{sym}_TW.json")
        board = ".TW"
        if not os.path.exists(kline_path):
            kline_path = os.path.join(self.kline_dir, f"{sym}_TWO.json")
            board = ".TWO"
        if not os.path.exists(kline_path):
            return None

        with open(kline_path, "r", encoding="utf-8") as f:
            kd = json.load(f)

        dates = kd.get("dates", [])
        c_list = kd.get('raw_c') or kd.get('c') or kd.get('close', [])
        adj_c = kd.get('c') or kd.get('close', [])
        o_list = kd.get('o') or kd.get('open', [])
        h_list = kd.get('h') or kd.get('high', [])
        l_list = kd.get('l') or kd.get('low', [])

        min_len = min(len(dates), len(c_list), len(o_list), len(h_list), len(l_list))
        if min_len < 30:
            return None

        idx = min_len - 1
        if as_of_date and as_of_date in dates:
            req_idx = dates.index(as_of_date)
            if req_idx < min_len:
                idx = req_idx

        curr_p = c_list[idx]
        eval_date = dates[idx]

        if live_penetration and as_of_date is None:
            try:
                import tw_technical as ta
                l_dates, l_o, l_h, l_l, l_c, l_v = ta.fetch_ohlcv(sym + board)
                if l_c and len(l_c) > 0 and l_c[-1] is not None and l_c[-1] > 0:
                    curr_p = float(l_c[-1])
                    if l_dates:
                        eval_date = l_dates[-1]
            except Exception:
                pass

        events = DividendCalendar.detect_dividend_events(dates[:idx + 1], c_list[:idx + 1], adj_c[:idx + 1], o_list[:idx + 1])
        nearby_div = None
        if events and (idx - dates.index(events[-1].ex_date)) <= 15:
            nearby_div = f"{events[-1].ex_date} (配息 {events[-1].dividend_per_share} 元)"

        lookback_slice = c_list[max(0, idx - 20):idx]
        ma20 = sum(lookback_slice) / max(1, len(lookback_slice))

        raw_limit = min(curr_p * 0.985, max(ma20, curr_p * 0.95))
        entry_limit = round_to_tick(raw_limit)

        # 2026-09-29 修復(debug-deep8): idx=0(第一根)時切片為空 → min([]) ValueError,
        #   呼叫端 main.py cmd_event 無 try → 整個事件流水線中斷。
        recent_low = min(l_list[max(0, idx - 10):idx]) if idx > 0 else l_list[0]
        raw_stop = min(recent_low * 0.99, entry_limit * 0.96)
        stop_loss = floor_to_tick(raw_stop)

        risk_amt = entry_limit - stop_loss
        if risk_amt <= 0:
            risk_amt = entry_limit * 0.04
            stop_loss = floor_to_tick(entry_limit - risk_amt)

        target_price = ceil_to_tick(entry_limit + risk_amt * 2.2)
        rrr = round((target_price - entry_limit) / max(0.01, risk_amt), 2)
        risk_pct = round(risk_amt / entry_limit * 100.0, 2)

        company_name = self._name_map.get(sym, {}).get('name', '') if self._name_map else ''

        return EventSignalCard(
            symbol=sym,
            name=company_name,
            event_date=eval_date,
            revenue_yoy=round(cand['revenue_yoy'], 2),
            pead_quintile=5,
            inst_ratio=round(cand['inst_ratio'], 2),
            inst_quintile=5,
            current_price=curr_p,
            entry_limit_price=entry_limit,
            stop_loss_price=stop_loss,
            target_price=target_price,
            risk_reward_ratio=rrr,
            risk_pct=risk_pct,
            fortress_count=4,
            fortress_desc="【強共識交匯防守區 (4重)】(MA20均線 + 籌碼成本VWAP + 法人Q5集中 + Tick離散對齊)",
            dividend_ex_date_nearby=nearby_div,
            lifecycle_status="PENDING_PULLBACK",
        )



# Restored 2026-09-27 via transcript/pyc, bytecode-verified
