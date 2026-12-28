# -*- coding: utf-8 -*-
"""
core/omni_master_orchestrator.py
========================================================================================
Nexus QuantOS — 全模組閉環作戰總協調中樞 (Omni Master Orchestrator)
========================================================================================
職責：
  將全系統六維情報總線 (OmniFeatureBus)、蜂巢情報大腦 (OmniIntelligenceCIOBrain)、
  機構級再平衡拆單 (AlphaToExecutionPipeline)、硬風控閘門 (PreTradeRiskGate) 與
  事後成本分析 (PostTradeTCAEngine) 深度串聯為全自動端到端作戰閉環。

核心流程：
  1. 股票池篩選 (Universe Selection)
  2. 全維特徵採集 (OmniFeatureBus Harvest)
  3. 六維情報穿透與 Löwdin 正交化評分 (OmniBrain Intelligence & PSS Scoring)
  4. Barra 風險模型 + Black-Litterman 凸優化 (Portfolio Optimization)
  5. Almgren-Chriss 最佳訂單切分 (Algo Slicing)
  6. 前置硬風控檢驗 (Pre-Trade Risk Gate: Cash Conservation & No Naked Selling)
  7. 訂單路由與 Paper/實盤執行 (UnifiedBrokerRouter)
  8. 事後交易成本分析 (Post-Trade TCA) 與決策卡歸檔

Fail-Closed 原則 (金融不變量 #5)：
  - 無真實價格的標的一律剔除並標記 DATA_UNAVAILABLE，嚴禁以假價格 (如 100.0) 代入。
  - 候選池不再有硬編碼藍籌 fallback；資料庫查無標的即回報 DATA_UNAVAILABLE。
  - 有效標的覆蓋率低於 min_data_coverage (預設 70%) 時整輪降級為不交易。
  - 持倉與資金優先取自券商/Paper 帳戶 (get_positions / get_account_summary)，
    不再以 {} 與固定 10M 假設空倉。
========================================================================================
"""

import os
import sys
from pathlib import Path

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import json
import math
import re
from copy import copy
from datetime import date
from typing import Dict, Any, List, Optional, Tuple

from core.omni_feature_bus import OmniFeatureBus
from core.omni_intelligence_brain import OmniIntelligenceCIOBrain, OmniIntelligenceReport
from core.alpha_to_execution_pipeline import AlphaToExecutionPipeline, RebalancePlan, RebalanceStrategy
from core.engine_health import EngineHealthTracker
from core.module_manifest import verify_manifest_integrity, MODULE_TIER_MAPPING
from core.oms.policy import OMNI_MAX_SINGLE_WEIGHT
from core.atomic_storage import atomic_write
from core.forming_bar_fix import settled_session
from core.oms.router import PaperBrokerClient
from core.market_time import market_now, market_today, parse_as_of_date
from core.trading_calendar import current_session_day, has_calendar_coverage
from core.logger import logger

BASE_DIR = str(Path(__file__).resolve().parent.parent)
DATA_DIR = os.path.join(BASE_DIR, "data")
REPORTS_DIR = os.path.join(BASE_DIR, "reports")

STATUS_DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
MIN_UNIVERSE_SIZE = 3


class OmniMasterOrchestrator:
    """
    全模組閉環作戰總協調中樞
    """

    def __init__(
        self,
        simulation: bool = True,
        target_capital: Optional[float] = None,
        current_cash: Optional[float] = None,
        health_tracker: Optional[EngineHealthTracker] = None,
        min_data_coverage: float = 0.70,
        max_universe_staleness_trading_days: int = 3,
        ledger_path: Optional[str] = None,
    ):
        self.simulation = simulation
        # None = 於 run_cycle 時由券商/Paper 帳戶淨值決定 (不再硬編碼 10M)
        if any(v is not None and (type(v) not in (int, float) or not math.isfinite(v))
               for v in (target_capital, current_cash)):
            raise ValueError("INVALID_REBALANCE_BUDGET")
        self.target_capital: Optional[float] = float(target_capital) if target_capital is not None else None
        self.current_cash: Optional[float] = float(current_cash) if current_cash is not None else None
        self.min_data_coverage = float(min_data_coverage)
        if not 0 < self.min_data_coverage <= 1:
            raise ValueError("INVALID_MIN_DATA_COVERAGE")
        # 行情資料落後超過此交易日數 → 拒絕建立候選池 (過期資料比沒有資料更危險)
        self.max_universe_staleness_trading_days = int(max_universe_staleness_trading_days)
        # 非 None → 每次 run_cycle 前載入 Paper 帳本、非 dry-run 成交後寫回 (跨 cron 行程保留持倉)
        self.ledger_path = ledger_path
        self.health = health_tracker or EngineHealthTracker(total_engines=18)
        self.feature_bus = OmniFeatureBus(health_tracker=self.health)
        self.pipeline = AlphaToExecutionPipeline(router=PaperBrokerClient())
        self._preview = False
        self.reports_dir = REPORTS_DIR
        os.makedirs(self.reports_dir, exist_ok=True)

    def get_system_manifest(self) -> Dict[str, Any]:
        """回傳全庫模組生命週期清冊及完整性檢驗報告"""
        core_dir = os.path.join(BASE_DIR, "core")
        return {
            "tier_summary": {k.value: len(v) for k, v in MODULE_TIER_MAPPING.items()},
            "integrity": verify_manifest_integrity(core_dir)
        }

    def load_candidate_universe(self, max_candidates: int = 15, *, as_of_date: Optional[str] = None) -> List[str]:
        """從 universe.db 或 institutional.db 載入高流動性優質標的池。

        Fail-Closed: 資料庫缺失或標的不足時回傳實際取得的清單 (可能為空)，
        不再以寫死的藍籌名單充數。
        """
        if type(max_candidates) is not int or max_candidates <= 0:
            return []
        cutoff = parse_as_of_date(as_of_date) if as_of_date is not None else market_today()
        if cutoff > market_today() or not has_calendar_coverage(cutoff):
            return []
        if as_of_date is not None:
            cutoff = min(settled_session(), current_session_day(cutoff))
        inst_db = os.path.join(DATA_DIR, "institutional.db")
        candidates: List[str] = []
        if os.path.exists(inst_db):
            try:
                from core.db_helper import get_db_connection
                conn = get_db_connection(inst_db, readonly=True)
                try:
                    latest_row = conn.execute(
                        "SELECT MAX(date) FROM daily_quotes WHERE date <= ?", (cutoff.isoformat(),)
                    ).fetchone()
                    latest = latest_row[0] if latest_row else None
                    stale_days = self._trading_days_stale(latest, cutoff)
                    if stale_days is None or stale_days > self.max_universe_staleness_trading_days:
                        logger.warning(
                            f"[OmniOrchestrator] daily_quotes 最新日期 {latest} 已落後 "
                            f"{stale_days} 個交易日 (> {self.max_universe_staleness_trading_days})，"
                            f"拒絕使用過期行情建立候選池 (DATA_UNAVAILABLE)"
                        )
                        return []
                    # 以最新交易日成交值 (收盤價 x 成交量) 排序，取高流動性之 4 位數普通股
                    rows = conn.execute(
                        "SELECT code FROM daily_quotes "
                        "WHERE date = ? AND code GLOB '[1-9][0-9][0-9][0-9]' "
                        "GROUP BY code HAVING count(*) = 1 "
                        "AND typeof(close) IN ('real','integer') AND close > 10.0 "
                        "AND typeof(volume) IN ('real','integer') AND volume > 0 "
                        "AND close * volume < ? ORDER BY close * volume DESC, code LIMIT ?",
                        (latest, float("inf"), max_candidates)
                    ).fetchall()
                    candidates = [str(r[0]) for r in rows if str(r[0]).isdigit()]
                finally:
                    conn.close()
            except Exception as e:
                logger.warning(f"[OmniOrchestrator] 讀取候選股票池異常: {e}")

        return candidates[:max_candidates]

    @staticmethod
    def _trading_days_stale(latest_date: Optional[str], cutoff: Optional[date] = None) -> Optional[int]:
        """最新資料日距今天已過幾個交易日 (不含資料日本身，含今天)。無法判定回傳 None。"""
        if not latest_date:
            return None
        try:
            from datetime import timedelta
            from core.trading_calendar import get_trading_days
            d0 = parse_as_of_date(latest_date)
            today = cutoff or market_today()
            if d0 > today or not has_calendar_coverage(d0):
                return None
            if d0 == today:
                return 0
            return len(get_trading_days((d0 + timedelta(days=1)).isoformat(), today.isoformat()))
        except Exception as e:
            logger.warning(f"[OmniOrchestrator] 無法計算資料落後交易日數: {e}")
            return None

    def _resolve_account(
        self, prices: Dict[str, float], as_of_date: Optional[str] = None,
    ) -> Tuple[Optional[float], Optional[float], Dict[str, int], List[str]]:
        """Verify all account marks, including holdings outside the current selection."""
        notes: List[str] = []
        router = getattr(self.pipeline, "router", None)

        def unavailable(reason):
            notes.append(reason)
            logger.warning(f"[OmniOrchestrator] {reason}")
            return None, None, {}, notes

        if not isinstance(router, PaperBrokerClient):
            return unavailable("PAPER_ACCOUNT_UNAVAILABLE")
        if self.ledger_path:
            try:
                loaded = router.load_state(self.ledger_path)
                notes.append("LEDGER_LOADED" if loaded else "LEDGER_NEW_ACCOUNT")
            except (ValueError, OSError) as exc:
                return unavailable(f"LEDGER_CORRUPT: {exc}")

        step = "POSITIONS_UNAVAILABLE"
        try:
            if any(row.get("status") in {"PENDING", "SUBMITTED", "PARTIAL_FILLED"} for row in router.get_orders()):
                return unavailable("PAPER_ORDERS_OPEN")
            held = router.get_positions()
            if not isinstance(held, dict):
                return unavailable(step)
            marks = dict(prices)
            missing = sorted(set(held) - marks.keys())
            if missing and as_of_date:
                step = "MISSING_HOLDING_MARK"
                additional = self.feature_bus.harvest_batch(missing, as_of_date=as_of_date)
                for symbol in missing:
                    _, price, reason = self._observed(additional.get(symbol), as_of_date)
                    if reason:
                        return unavailable(f"{step}: {symbol} {reason}")
                    marks[symbol] = price
                notes.append("ADDITIONAL_HOLDING_MARKS: " + ",".join(missing))
            elif missing:
                return unavailable("MISSING_HOLDING_MARK: " + ",".join(missing))

            step = "MTM_FAILED"
            router.update_mark_to_market(marks)
            step = "MARGIN_ENFORCEMENT_FAILED"
            margin = router.enforce_margin()
            if margin.get("status") != "success":
                return unavailable(step)
            if margin.get("call_level") != "OK":
                notes.append(f"MARGIN_CALL: {margin.get('call_level')}")
            for event in margin.get("liquidations", []):
                label = "PROJECTED_LIQUIDATION" if self._preview else "FORCED_LIQUIDATED"
                notes.append(f"{label}: {event['symbol']} x{event['contracts']} "
                             f"@ {event['mark_price']} (realized {event['realized_pnl_twd']})")

            step = "POSITIONS_UNAVAILABLE"
            positions = {}
            for symbol, pos in router.get_positions().items():
                shares = pos.get("shares")
                if (type(shares) is not int or shares <= 0 or pos.get("side", "LONG") != "LONG"
                        or not re.fullmatch(r"[0-9]{4,6}[A-Z]?", symbol) or pos.get("margin_deposit")):
                    return unavailable(f"UNSUPPORTED_REBALANCE_POSITION: {symbol}")
                positions[symbol] = shares

            step = "ACCOUNT_UNAVAILABLE"
            acct = router.get_account_summary()
            eq, available = acct["total_equity_twd"], acct["cash_balance_twd"]
            capital = eq if self.target_capital is None else self.target_capital
            cash = available if self.current_cash is None else self.current_cash
            if (acct.get("simulation") is not True or acct.get("currency") != "TWD"
                    or not all(type(v) in (int, float) and math.isfinite(v) for v in (eq, available, capital, cash))
                    or min(eq, capital) <= 0 or min(available, cash) < 0):
                return unavailable(step)
            if not self._preview and (capital > eq or cash > available):
                return unavailable("PAPER_BUDGET_EXCEEDS_ACCOUNT")
            return capital, cash, positions, notes
        except Exception as exc:
            return unavailable(f"{step}: {exc}")

    def _write_summary(self, summary: Dict[str, Any]) -> None:
        summary["dry_run"] = self._preview
        summary["report_saved"] = False
        if self._preview or summary["execution_status"] == "LEDGER_SAVE_FAILED":
            return
        out_file = Path(self.reports_dir) / "latest_omni_cycle.json"
        try:
            data = json.dumps({**summary, "report_saved": True}, ensure_ascii=False, indent=2, allow_nan=False)
            atomic_write(out_file, data.encode("utf-8"))
            summary["report_saved"] = True
        except (OSError, TypeError, ValueError) as exc:
            summary["report_error"] = "REPORT_WRITE_FAILED"
            logger.error(f"[OmniOrchestrator] 寫入作戰檔案失敗: {exc}")

    def _blocked_summary(
        self,
        ref_date: str,
        reason: str,
        universe: List[str],
        skipped: Dict[str, str],
        notes: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """資料不足時的誠實降級摘要: 不產生決策卡、不下單。"""
        logger.warning(f"[OmniOrchestrator] {STATUS_DATA_UNAVAILABLE}: {reason}")
        summary = {
            "timestamp": market_now().isoformat(),
            "as_of_date": ref_date,
            "target_capital": self.target_capital,
            "total_candidates": len(universe),
            "eligible_candidates": 0,
            "data_coverage": 0.0,
            "approved_signals": 0,
            "hard_vetoed_signals": 0,
            "plan_id": None,
            "execution_status": STATUS_DATA_UNAVAILABLE,
            "ledger_saved": False,
            "block_reason": reason,
            "skipped_symbols": skipped,
            "account_notes": notes or [],
            "submitted_children": 0,
            "rejected_children": 0,
            "executed_fills": 0,
            "has_tca_report": False,
            "engine_health": self.health.to_dict(),
            "decision_cards": [],
            "execution_details": {},
        }
        self._write_summary(summary)
        return summary

    def run_cycle(
        self,
        symbols: Optional[List[str]] = None,
        as_of_date: Optional[str] = None,
        dry_run: bool = False
    ) -> Dict[str, Any]:
        """A preview may revalue and liquidate its own copy, never the running account."""
        if type(dry_run) is not bool:
            raise ValueError("INVALID_DRY_RUN")
        if not dry_run:
            return self._cycle(symbols, as_of_date)
        preview = copy(self)
        preview._preview = True
        preview.pipeline = copy(self.pipeline)
        preview.pipeline.router = self.pipeline.router.preview_account()
        preview.health = EngineHealthTracker(total_engines=self.health.total_engines)
        preview.feature_bus = copy(self.feature_bus)
        preview.feature_bus.health = preview.health
        return preview._cycle(symbols, as_of_date)

    @staticmethod
    def _observed(row, session):
        if not isinstance(row, (list, tuple)) or len(row) != 2 or not isinstance(row[0], dict):
            return None, None, "NO_VALID_PRICE"
        feat, px = row
        if (feat.get("_data_unavailable") or type(px) not in (float, int)
                or px <= 0 or px > sys.float_info.max):
            return None, None, str(feat.get("_data_unavailable_reason", "NO_VALID_PRICE"))
        if not math.isfinite(px):
            return None, None, "NO_VALID_PRICE"
        pit = feat.get("_pit")
        if "_pit" in feat and (not isinstance(pit, dict) or pit.get("applied") is not True
                               or pit.get("latest_bar") != session):
            return None, None, "PIT_MISSING_CLOSE"
        if "_close_dates" in feat or "_closes" in feat:
            dates, closes = feat.get("_close_dates"), feat.get("_closes")
            if (not isinstance(dates, list) or not isinstance(closes, list) or not dates
                    or len(dates) != len(closes) or dates[-1] != session or closes[-1] != px):
                return None, None, "PIT_INCONSISTENT_HISTORY"
        return feat, float(px), None

    def _cycle(self, symbols: Optional[List[str]], as_of_date: Optional[str]) -> Dict[str, Any]:
        dry_run = self._preview
        try:
            request_day = parse_as_of_date(as_of_date) if as_of_date is not None else market_today()
            if request_day > market_today() or not has_calendar_coverage(request_day):
                raise ValueError("PIT_INVALID_SESSION")
            ref_date = min(settled_session(), current_session_day(request_day)).isoformat()
        except ValueError:
            return self._blocked_summary(str(as_of_date), "PIT_INVALID_SESSION", [], {})

        if symbols is None:
            universe = self.load_candidate_universe(as_of_date=ref_date)
        elif (not isinstance(symbols, (list, tuple)) or any(
                not isinstance(s, str) or not re.fullmatch(r"[0-9]{4,6}[A-Z]?", s) for s in symbols)
                or len(symbols) != len(set(symbols))):
            return self._blocked_summary(ref_date, "INVALID_OR_DUPLICATE_STOCK_CODE", [], {})
        else:
            universe = list(symbols)
        if not universe or (symbols is None and len(universe) < MIN_UNIVERSE_SIZE):
            return self._blocked_summary(ref_date, "INSUFFICIENT_UNIVERSE", universe, {})

        # 1. 特徵採集與價格解析 (OmniFeatureBus) — 無真實價格者剔除
        harvested = self.feature_bus.harvest_batch(universe, as_of_date=ref_date)
        prices: Dict[str, float] = {}
        raw_features: Dict[str, Dict[str, Any]] = {}
        skipped: Dict[str, str] = {}
        if not isinstance(harvested, dict):
            return self._blocked_summary(ref_date, "MISSING_PRICE_BATCH", universe, {})
        for s in universe:
            feat, px, reason = self._observed(harvested.get(s), ref_date)
            if reason:
                skipped[s] = reason
                continue
            prices[s] = px
            raw_features[s] = feat

        eligible = [s for s in universe if s in prices]
        coverage = (len(eligible) / len(universe)) if universe else 0.0
        if not eligible or coverage < self.min_data_coverage:
            return self._blocked_summary(
                ref_date,
                f"有效標的覆蓋率 {coverage:.0%} 低於門檻 {self.min_data_coverage:.0%} "
                f"({len(eligible)}/{len(universe)})",
                universe, skipped,
            )

        # 2. 六維情報大腦計算 (OmniIntelligenceCIOBrain)
        #    as_of/PIT 與引擎健康度原因都會隨報告卡輸出（B-02/B-05）。
        omni_reports: List[OmniIntelligenceReport] = []
        for s in eligible:
            report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
                symbol=s,
                current_price=prices[s],
                raw_dim_data=raw_features[s]
            )
            omni_reports.append(report)

        # 3. 解析真實帳戶 (資金 / 現金 / 持倉)，再生成機構級再平衡與拆單計畫
        capital, cash, positions, acct_notes = self._resolve_account(prices, as_of_date=ref_date)
        if capital is None or capital <= 0 or cash is None:
            return self._blocked_summary(
                ref_date, "無法取得帳戶淨值/現金 (未指定 target_capital 且券商帳戶不可用)",
                universe, skipped, acct_notes,
            )

        # Match dated closes before taking differences. A missing session
        # must not silently change an asset's interval in the covariance.
        history = {s: (raw_features[s].get("_close_dates") or [], raw_features[s].get("_closes") or [])
                   for s in eligible}
        volumes = {s: raw_features[s].get("_volumes") or [] for s in eligible}

        try:
            plan: RebalancePlan = self.pipeline.generate_plan_from_omni_reports(
                reports=omni_reports,
                total_portfolio_capital=capital,
                current_cash=cash,
                current_positions=positions,
                current_prices=prices,
                max_single_weight=OMNI_MAX_SINGLE_WEIGHT,
                execution_algo=RebalanceStrategy.ALMGREN_CHRISS,
                close_history=history,
                volume_history=volumes,
            )
        except ValueError as e:
            return self._blocked_summary(ref_date, str(e), universe, skipped, acct_notes)

        # 4. 執行再平衡計畫 (通過 PreTradeRiskGate 與 UnifiedBrokerRouter)
        exec_results = self.pipeline.execute_rebalance_plan(
            plan=plan,
            dry_run=dry_run
        )

        # 4.1 非 dry-run: 成交後立即寫回帳本，下一個 cron 行程才看得到真實持倉/現金
        ledger_saved = False
        ledger_failed = False
        if not dry_run and self.ledger_path and hasattr(self.pipeline.router, "save_state"):
            try:
                self.pipeline.router.save_state(self.ledger_path)
                ledger_saved = True
            except Exception as e:
                ledger_failed = True
                acct_notes.append(f"LEDGER_SAVE_FAILED: {e}")
                logger.error(f"[OmniOrchestrator] 帳本寫回失敗 (成交已發生，需人工對帳): {e}")

        # 5. 彙整決策結果與卡片輸出
        decision_cards: List[Dict[str, Any]] = []
        for r in omni_reports:
            card_info = {
                "symbol": r.symbol,
                "perfect_storm_score": round(r.perfect_storm_score, 2),
                "strategic_action": r.strategic_action,
                "target_position_pct": r.target_position_pct,
                "is_hard_veto": r.is_hard_veto_triggered,
                "veto_reasons": r.veto_reasons,
                "regime_name": r.regime_name,
                "dimension_scores": r.dimension_scores,
                "score_coverage": r.score_coverage,
                "unavailable_dims": r.unavailable_dims,
                "imputed_dims": r.imputed_dims,
                "pit_context": r.pit_context,
                "engine_health_gate": r.engine_health_gate,
                "key_verdicts": r.key_verdicts,
                "resonance_boosters": r.resonance_boosters,
                "current_price": prices[r.symbol],
                "allocated_shares": plan.target_shares.get(r.symbol, 0)
            }
            decision_cards.append(card_info)

        # 排序以 PSS 高分為先
        decision_cards.sort(key=lambda x: x["perfect_storm_score"], reverse=True)

        cycle_summary = {
            "timestamp": market_now().isoformat(),
            "as_of_date": ref_date,
            "target_capital": capital,
            "total_candidates": len(universe),
            "eligible_candidates": len(eligible),
            "data_coverage": round(coverage, 4),
            "skipped_symbols": skipped,
            "account_notes": acct_notes,
            "ledger_saved": ledger_saved,
            "approved_signals": sum(c["allocated_shares"] > 0 and not c["is_hard_veto"] for c in decision_cards),
            "hard_vetoed_signals": len([c for c in decision_cards if c["is_hard_veto"]]),
            "plan_id": plan.plan_id,
            "plan_diagnostics": getattr(plan, "diagnostics", []),
            "reserved_buy_cash": getattr(plan, "reserved_buy_cash", None),
            "return_dates": getattr(plan, "return_dates", []),
            "execution_status": "LEDGER_SAVE_FAILED" if ledger_failed else exec_results.get("status", "UNKNOWN"),
            "submitted_children": exec_results.get("submitted_children", 0),
            "rejected_children": exec_results.get("rejected_children", 0),
            "executed_fills": len(exec_results.get("executed_fills", [])),
            "has_tca_report": "tca_report" in exec_results,
            "engine_health": self.health.to_dict(),
            "health_blocked_symbols": [
                r.symbol for r in omni_reports if r.engine_health_gate.get("blocked")
            ],
            "health_degraded_symbols": [
                r.symbol for r in omni_reports
                if r.engine_health_gate.get("completeness_score") is not None
                and r.engine_health_gate["completeness_score"] < 0.70
            ],
            "decision_cards": decision_cards,
            "execution_details": exec_results
        }

        # 寫入最新作戰檔案供前端與後續模組消費
        self._write_summary(cycle_summary)

        return cycle_summary


if __name__ == "__main__":
    orchestrator = OmniMasterOrchestrator(simulation=True, target_capital=5_000_000.0)
    summary = orchestrator.run_cycle(symbols=["2330", "2317", "2454"], dry_run=True)
    print(f"Cycle finished. Plan: {summary['plan_id']}, Status: {summary['execution_status']}")
