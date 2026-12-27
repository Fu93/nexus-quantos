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
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple

from core.omni_feature_bus import OmniFeatureBus
from core.omni_intelligence_brain import OmniIntelligenceCIOBrain, OmniIntelligenceReport
from core.alpha_to_execution_pipeline import AlphaToExecutionPipeline, RebalancePlan, RebalanceStrategy
from core.engine_health import EngineHealthTracker
from core.module_manifest import verify_manifest_integrity, MODULE_TIER_MAPPING
from core.oms.policy import OMNI_MAX_SINGLE_WEIGHT
from core.market_time import market_now, market_today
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
        self.target_capital: Optional[float] = float(target_capital) if target_capital is not None else None
        self.current_cash: Optional[float] = float(current_cash) if current_cash is not None else None
        self.min_data_coverage = float(min_data_coverage)
        # 行情資料落後超過此交易日數 → 拒絕建立候選池 (過期資料比沒有資料更危險)
        self.max_universe_staleness_trading_days = int(max_universe_staleness_trading_days)
        # 非 None → 每次 run_cycle 前載入 Paper 帳本、非 dry-run 成交後寫回 (跨 cron 行程保留持倉)
        self.ledger_path = ledger_path
        self.health = health_tracker or EngineHealthTracker(total_engines=18)
        self.feature_bus = OmniFeatureBus(health_tracker=self.health)
        self.pipeline = AlphaToExecutionPipeline()
        self.reports_dir = REPORTS_DIR
        os.makedirs(self.reports_dir, exist_ok=True)

    def get_system_manifest(self) -> Dict[str, Any]:
        """回傳全庫模組生命週期清冊及完整性檢驗報告"""
        core_dir = os.path.join(BASE_DIR, "core")
        return {
            "tier_summary": {k.value: len(v) for k, v in MODULE_TIER_MAPPING.items()},
            "integrity": verify_manifest_integrity(core_dir)
        }

    def load_candidate_universe(self, max_candidates: int = 15) -> List[str]:
        """從 universe.db 或 institutional.db 載入高流動性優質標的池。

        Fail-Closed: 資料庫缺失或標的不足時回傳實際取得的清單 (可能為空)，
        不再以寫死的藍籌名單充數。
        """
        inst_db = os.path.join(DATA_DIR, "institutional.db")
        candidates: List[str] = []
        if os.path.exists(inst_db):
            try:
                from core.db_helper import get_db_connection
                conn = get_db_connection(inst_db, readonly=True)
                try:
                    latest_row = conn.execute("SELECT MAX(date) FROM daily_quotes").fetchone()
                    latest = latest_row[0] if latest_row else None
                    stale_days = self._trading_days_stale(latest)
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
                        "WHERE date = ? AND close > 10.0 AND volume > 0 "
                        "AND length(code) = 4 AND code NOT LIKE '0%' "
                        "ORDER BY close * volume DESC LIMIT ?",
                        (latest, max_candidates * 2)
                    ).fetchall()
                    candidates = [str(r[0]) for r in rows if str(r[0]).isdigit()]
                finally:
                    conn.close()
            except Exception as e:
                logger.warning(f"[OmniOrchestrator] 讀取候選股票池異常: {e}")

        return candidates[:max_candidates]

    @staticmethod
    def _trading_days_stale(latest_date: Optional[str]) -> Optional[int]:
        """最新資料日距今天已過幾個交易日 (不含資料日本身，含今天)。無法判定回傳 None。"""
        if not latest_date:
            return None
        try:
            from datetime import timedelta
            from core.trading_calendar import get_trading_days
            d0 = datetime.strptime(str(latest_date)[:10], "%Y-%m-%d").date()
            today = market_today()
            if d0 >= today:
                return 0
            return len(get_trading_days((d0 + timedelta(days=1)).isoformat(), today.isoformat()))
        except Exception as e:
            logger.warning(f"[OmniOrchestrator] 無法計算資料落後交易日數: {e}")
            return None

    def _resolve_account(self, prices: Dict[str, float]) -> Tuple[Optional[float], Optional[float], Dict[str, int], List[str]]:
        """解析真實資金/現金/持倉。

        優先採用建構時明確指定的值；否則從 pipeline.router 帳戶讀取，並先對持倉盯市。
        回傳 (capital, cash, long_positions, notes)。取不到時對應欄位為 None (由呼叫端 fail-closed)。
        """
        notes: List[str] = []
        capital = self.target_capital
        cash = self.current_cash
        positions: Dict[str, int] = {}
        router = getattr(self.pipeline, "router", None)

        if router is not None and self.ledger_path and hasattr(router, "load_state"):
            try:
                loaded = router.load_state(self.ledger_path)
                notes.append("LEDGER_LOADED" if loaded else "LEDGER_NEW_ACCOUNT")
            except Exception as e:
                # 帳本毀損 → Fail-Closed，不得靜默以初始資金重置帳戶
                notes.append(f"LEDGER_CORRUPT: {e}")
                logger.error(f"[OmniOrchestrator] Paper 帳本載入失敗，拒絕交易: {e}")
                return None, None, {}, notes

        if router is not None:
            try:
                if hasattr(router, "update_mark_to_market") and prices:
                    router.update_mark_to_market(prices)
            except Exception as e:
                notes.append(f"MTM_FAILED: {e}")
                logger.warning(f"[OmniOrchestrator] 持倉盯市失敗: {e}")
            # 2026-10-17 (台指期維持率/追繳/斷頭): 盯市後必須立即執行保證金檢查，
            #   否則維持率與強平永遠不會在實盤循環被觸發（只存在於 broker 內部）。
            #   逐日結算：先追繳、再斷頭代沖銷；失敗一律記錄，不靜默吞掉。
            try:
                if hasattr(router, "enforce_margin"):
                    margin_events = router.enforce_margin(prices)
                    level = margin_events.get("call_level", "OK")
                    if level == "MARGIN_CALL":
                        notes.append("MARGIN_CALL: 台指期維持率跌破 100%，禁止新增期貨曝險")
                        logger.warning("[OmniOrchestrator] 台指期追繳狀態（維持率 < 100%）")
                    elif level == "FORCED_LIQUIDATION":
                        notes.append("MARGIN_CALL: 台指期維持率仍低於 25%")
                    for event in margin_events.get("liquidations", []):
                        notes.append(
                            f"FORCED_LIQUIDATED: {event['symbol']} x{event['contracts']} "
                            f"@ {event['mark_price']} (realized {event['realized_pnl_twd']})"
                        )
                        logger.error(
                            f"[OmniOrchestrator] 斷頭代沖銷 {event['symbol']} "
                            f"{event['contracts']} 口，實現損益 {event['realized_pnl_twd']:,.0f} 元"
                        )
            except Exception as e:
                notes.append(f"MARGIN_ENFORCEMENT_FAILED: {e}")
                logger.error(f"[OmniOrchestrator] 保證金維持率檢查失敗: {e}")
            try:
                for sym, pos in (router.get_positions() or {}).items():
                    shares = int(pos.get("shares", 0) or 0)
                    if shares <= 0:
                        continue
                    if str(pos.get("side", "LONG")).upper() == "SHORT":
                        notes.append(f"SHORT_POSITION_NOT_MODELED: {sym}")
                        continue
                    positions[str(sym)] = shares
            except Exception as e:
                notes.append(f"POSITIONS_UNAVAILABLE: {e}")
                logger.warning(f"[OmniOrchestrator] 讀取帳戶持倉失敗: {e}")
            try:
                acct = router.get_account_summary() or {}
                if capital is None:
                    eq = acct.get("total_equity_twd")
                    capital = float(eq) if eq else None
                if cash is None:
                    cb = acct.get("cash_balance_twd")
                    cash = float(cb) if cb is not None else None
            except Exception as e:
                notes.append(f"ACCOUNT_UNAVAILABLE: {e}")
                logger.warning(f"[OmniOrchestrator] 讀取帳戶淨值失敗: {e}")

        return capital, cash, positions, notes

    def _write_summary(self, summary: Dict[str, Any]) -> None:
        out_file = os.path.join(self.reports_dir, "latest_omni_cycle.json")
        try:
            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(summary, f, ensure_ascii=False, indent=2)
            logger.info(f"[OmniOrchestrator] 閉環運作完成，決策摘要已儲存至 {out_file}")
        except Exception as e:
            logger.error(f"[OmniOrchestrator] 寫入作戰檔案失敗: {e}")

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
        """
        執行一次完整的六維情報到執行閉環週期。
        """
        ref_date = as_of_date or market_today().isoformat()
        universe = symbols or self.load_candidate_universe()
        logger.info(f"[OmniOrchestrator] 啟動全維閉環作戰，基準日: {ref_date}，標的數: {len(universe)}")

        if not symbols and len(universe) < MIN_UNIVERSE_SIZE:
            return self._blocked_summary(
                ref_date, f"候選池僅 {len(universe)} 檔 (<{MIN_UNIVERSE_SIZE})，資料庫無足夠真實標的", universe, {}
            )

        # 1. 特徵採集與價格解析 (OmniFeatureBus) — 無真實價格者剔除
        harvested = self.feature_bus.harvest_batch(universe, as_of_date=ref_date)
        prices: Dict[str, float] = {}
        raw_features: Dict[str, Dict[str, Any]] = {}
        skipped: Dict[str, str] = {}
        for s, (feat, px) in harvested.items():
            if feat.get("_data_unavailable") or not px or px <= 0:
                skipped[s] = str(feat.get("_data_unavailable_reason", "NO_VALID_PRICE"))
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
        capital, cash, positions, acct_notes = self._resolve_account(prices)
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
        if not dry_run and self.ledger_path and hasattr(self.pipeline.router, "save_state"):
            try:
                self.pipeline.router.save_state(self.ledger_path)
                ledger_saved = True
            except Exception as e:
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
            "approved_signals": len([c for c in decision_cards if not c["is_hard_veto"]]),
            "hard_vetoed_signals": len([c for c in decision_cards if c["is_hard_veto"]]),
            "plan_id": plan.plan_id,
            "plan_diagnostics": getattr(plan, "diagnostics", []),
            "reserved_buy_cash": getattr(plan, "reserved_buy_cash", None),
            "return_dates": getattr(plan, "return_dates", []),
            "execution_status": exec_results.get("status", "UNKNOWN"),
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
