"""
taiwan_strategy Unified Facade (統一門面層)
============================================
v5.0 核心：提供 app.py、daily_pipeline.py 與 CLI 統一調用的入口。
隱藏內部子系統細節，防止線上業務邏輯分化。
"""

import pandas as pd
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any

from .config import STRATEGY_VERSION, PARAMS_VERSION, get_settings, FEATURE_FLAGS
from .universe.filters import MIN_AVG_TURNOVER_20D, average_turnover, detect_market_regime, get_liquid_universe
from .scoring.signal import generate_signal
from .risk.portfolio_risk import check_industry_concentration
from .risk.position_sizing import calc_portfolio_risk_budget_sizing
from .backtest.engine import run_backtest, BacktestConfig, BacktestResult
from .backtest.walkforward import run_walk_forward, run_parameter_sensitivity_analysis
from .report.benchmark import calculate_benchmark_metrics, generate_monthly_heatmap_data
from core.paths import PRICE_CACHE_DIR, STRATEGY_DB_PATH
from core.logger import logger
from .ml.dataset_builder import build_features_for_date
from .scoring.dynamic_confidence import DynamicConfidenceModel, ConfidenceInput

# 載入 ML 信心模型
ml_alpha_model = DynamicConfidenceModel()
# 動態加載已訓練好的 LightGBM 信心模型，如成功則啟用 ML 阿爾法信心評級
_ml_loaded = ml_alpha_model.load()

# 載入 XGBoost Alpha 收益預測模型
from .ml.alpha_model import XGBoostAlphaModel
xgb_alpha_model = XGBoostAlphaModel()
_xgb_loaded = xgb_alpha_model.load()

# [B5 hygiene] use_ml_confidence 為「ML 信心覆寫」的總開關（原先為 dead flag）：
#   過往 facade 的 ML 覆寫僅由「模型檔是否存在」(_ml_loaded / _xgb_loaded) 決定，
#   與旗標脫鉤，導致生產行為 ≠ 旗標 ≠ 已驗證回測設定(啟發式 confidence)。
#   現在統一以此旗標 gate：False = 完全沿用 generate_signal 的啟發式信心（與 B4 驗證一致）。
_ml_conf_enabled = bool(FEATURE_FLAGS.get("use_ml_confidence", False))

# 載入 Meta-Learner (元學習器) 融合權重
import numpy as np
import json
from core.db_helper import db_session
from core.market_time import market_today


def _finite_float_or_none(value):
    """Return a finite float or None; never turn a missing value into 50/20/0."""
    if value is None or isinstance(value, (bool, np.bool_)) or (isinstance(value, str) and not value.strip()):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if np.isfinite(v) else None
_meta_learner_path = Path(__file__).resolve().parent.parent / "models" / "meta_learner.json"
meta_learner_weights = None
if _meta_learner_path.exists():
    try:
        with open(_meta_learner_path, "r", encoding="utf-8") as f:
            meta_learner_weights = json.load(f)
            logger.info("[ML] Loaded Meta-Learner weights for model stacking.")
    except Exception as mle:
        logger.warning(f"[ML] Failed to load Meta-Learner weights: {mle}")



def generate_signals(
    as_of_date: Optional[str] = None,
    stock_ids: Optional[List[str]] = None,
    ignore_regime: bool = False,
    offline: bool = False,
    db_file: Optional[str] = None,
    pit_filter: bool = True,
) -> List[Dict[str, Any]]:
    """
    實盤與回測 100% 同源的選股訊號產生 API。
    實盤排程 (daily_pipeline.py) 與回測引擎 (engine.py) 均強制呼叫此單一入口。

    Args:
        as_of_date: 決策日期 (YYYY-MM-DD)
        stock_ids: 股票清單 (選填)
        ignore_regime: 是否忽略空頭過濾
        offline: 是否離線執行
        db_file: 資料庫檔案路徑 (選填)
        pit_filter: 是否強制套用法定財報/營收公告日 Point-in-Time 過濾 (預設 True)

    Returns:
        通過評分與選股強型別契約之字典列表
    """
    from .contracts import SignalOutput
    raw_signals = scan_market(
        as_of_date=as_of_date,
        stock_ids=stock_ids,
        apply_risk_controls=True,
        ignore_regime=ignore_regime,
        offline=offline,
        db_file=db_file,
        pit_filter=pit_filter,
    )

    validated_signals = []
    for sig_dict in raw_signals:
        try:
            score = _finite_float_or_none(sig_dict.get("score", sig_dict.get("fund_score")))
            confidence = _finite_float_or_none(sig_dict.get("confidence_effective", sig_dict.get("confidence")))
            if score is None or confidence is None:
                continue
            contract = SignalOutput(
                stock_id=sig_dict.get("stock_id", ""),
                score=score,
                conf_effective=confidence,
                short=int(sig_dict.get("short", 0)),
                mid=int(sig_dict.get("mid", 0)),
                tech_reason=sig_dict.get("tech_reason", ""),
                fund_reasons=sig_dict.get("reasons", []),
                supertrend_dir=sig_dict.get("supertrend_dir"),
                ha_trend=sig_dict.get("ha_trend"),
                as_of_date=as_of_date,
                xgb_confidence=sig_dict.get("xgb_confidence"),
            )
            if contract.validate():
                validated_signals.append(sig_dict)
        except Exception as e:
            logger.debug(f"[validate] {sig_dict.get('stock_id', '?')} 合約驗證失敗: {e}")

    return validated_signals


def _mark_concentration_limited(record: Dict, message: str) -> float:
    """
    對單一訊號記錄標記產業集中度限制並降額，回傳降額後的有效信心值。

    2026-10-10 抽為獨立函式(核心孤兒模組研究 O-6): 讓「讀不到持倉 → 必須降額」
    這條 fail-closed 路徑可以被單元測試直接驗證，而不是只能靠跑整條全市場掃描
    間接推測（那種測法對這條分支其實是盲的）。
    """
    record["concentration_warning"] = message
    details = record.get("signal_details")
    if isinstance(details, dict):
        details["concentration_warning"] = message

    try:
        conf = float(record.get("confidence_effective") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    if conf != conf:  # NaN
        conf = 0.0
    conf = max(30.0, conf - 15.0)

    record["confidence_effective"] = conf
    if isinstance(details, dict):
        details["conf_effective"] = conf
    return conf


def _resolve_position_awareness() -> Tuple[bool, int]:
    """
    解析「策略庫未平倉部位是否可讀」，作為產業集中度風控的 fail-closed 前置。

    2026-10-10 修補(核心孤兒模組研究 O-6): 本檔的集中度檢查只看本輪掃描檔數，
    資料故障時靜默照常放行（fail-open）。而 core/risk_control.py 的
    `get_current_industry_exposure_counts()` 正是為此設計 —— 它以第三個回傳值
    嚴格區分「讀得到、真的空倉」與「讀不到」。此處只借用該可讀性判定，
    不改變既有檔數制門檻的篩選語意（完整 SSOT 收斂需獨立授權）。

    Returns:
        (可讀, 未平倉檔數)：任何例外或載入失敗一律視為不可讀（fail-closed）。
    """
    try:
        from core.risk_control import get_current_industry_exposure_counts

        _counts, total_open, readable = get_current_industry_exposure_counts()
        return bool(readable), int(total_open or 0)
    except Exception as exc:  # 載入失敗 = 無法判定 = 不可讀
        logger.error("集中度風控無法載入持倉來源 (fail-closed): %s", exc)
        return False, 0


def _observed_percentile(value):
    x = _finite_float_or_none(value)
    return x if x is not None and 0 <= x <= 100 else None


def _cross_section_inputs(snapshot, prices, session):
    """Keep unavailable style exposures missing, including a gap inside 20 returns."""
    from core.sector_sessions import window
    data = snapshot or {}
    pe = _observed_percentile(data.get("pe_percentile"))
    atr = _observed_percentile(prices.iloc[-1].get("atr_percentile")) if len(prices) else None
    momentum = None
    if len(prices) >= 21 and "date" in prices and "close" in prices:
        recent = prices.iloc[-21:]
        observed = [str(d)[:10] for d in recent["date"]]
        levels = list(map(_finite_float_or_none, recent["close"]))
        try:
            valid_dates = observed == window(session)[::-1]
        except (ValueError, TypeError):
            valid_dates = False
        if valid_dates and all(price is not None and price > 0 for price in levels):
            momentum = 100 * (levels[-1] / levels[0] - 1)
    return {
        "growth": _finite_float_or_none(data.get("rev_yoy")), "quality": _finite_float_or_none(data.get("eps_q")),
        "momentum": momentum, "value": 100 - pe if pe is not None else None, "volatility": atr,
    }


def _valuation_from_snapshot(snapshot: Optional[Dict]) -> Tuple[Optional[str], Optional[Dict]]:
    """從因子快照推估值位置 (val_position, val_detail)。

    以 pe_percentile / pb_percentile 中較高者判斷高估、較低者判斷低估：
        - 兩者最大值 > 80 → "high"（估值透支）
        - 兩者最小值 < 20 → "low"（估值偏低）
        - 其餘 → "mid"
    無任何估值資料時回傳 (None, None)。

    val_detail 供 generate_signal 產生「估值已透支」技術理由。
    """
    if not snapshot:
        return None, None

    pe = _observed_percentile(snapshot.get("pe_percentile"))
    pb = _observed_percentile(snapshot.get("pb_percentile"))
    vals = [p for p in (pe, pb) if p is not None]
    if not vals:
        return None, None

    max_pct, min_pct = max(vals), min(vals)

    # val_detail：挑較高者作為說明基準（pb 優先若較高）
    val_detail = {}
    if pb is not None and (pe is None or pb >= pe):
        val_detail["basis"] = "pb"
        val_detail["pb_pct"] = round(pb, 1)
    else:
        val_detail["basis"] = "pe"
        val_detail["pct"] = round(pe, 1) if pe is not None else None

    if max_pct > 80:
        return "high", val_detail
    if min_pct < 20:
        return "low", val_detail
    return "mid", val_detail


MIN_SCAN_SESSIONS = 60


def _session_factors(db_file, as_of_date: str) -> dict[str, dict]:
    import sqlite3

    if not Path(db_file).is_file():
        return {}
    try:
        with db_session(db_file, readonly=True, row_factory=True) as conn:
            # On first boot the demo warms up the scanner before writing factors.
            # An absent table is expected. An invalid schema still warrants a warning.
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name='factor_snapshots'"
            ).fetchone():
                return {}
            rows = conn.execute("SELECT * FROM factor_snapshots WHERE date=?", (as_of_date,))
            return {row["stock_id"]: dict(row) for row in rows}
    except (sqlite3.Error, IndexError) as exc:
        logger.warning("[scan_market] No factor snapshot for %s (%s)", as_of_date, type(exc).__name__)
        return {}


_MODEL_START = 75.0


def _financial_component(snapshot):
    """Score only the reported inputs. A prior and a sector bonus are not filings."""
    fields = snapshot or {}
    rev_yoy = _finite_float_or_none(fields.get("rev_yoy"))
    eps_q = _finite_float_or_none(fields.get("eps_q"))
    if rev_yoy is None and eps_q is None:
        return None, "MODEL_ONLY", [f"缺少營收年增率與單季 EPS，模型以 {_MODEL_START:g} 分起算，無基本面評分"]

    if rev_yoy is None:
        basis = "EPS"
    elif eps_q is None:
        basis = "REVENUE"
    else:
        basis = "REVENUE_AND_EPS"

    base_fund_score = _MODEL_START
    fund_reasons = []
    # 營收 YoY 分段計分（有資料才計，無資料不加不減）
    if rev_yoy is not None and abs(rev_yoy) > 1e-6:
        if rev_yoy > 30:
            base_fund_score += 12
            fund_reasons.append(f"營收 YoY 高速成長 (+{rev_yoy:.1f}%)")
        elif rev_yoy > 15:
            base_fund_score += 8
            fund_reasons.append(f"營收 YoY 高成長 (+{rev_yoy:.1f}%)")
        elif rev_yoy > 0:
            base_fund_score += 3
            fund_reasons.append(f"營收 YoY 正成長 (+{rev_yoy:.1f}%)")
        elif rev_yoy < -15:
            base_fund_score -= 12
            fund_reasons.append(f"營收 YoY 嚴重衰退 ({rev_yoy:.1f}%)")
        elif rev_yoy < -5:
            base_fund_score -= 8
            fund_reasons.append(f"營收 YoY 衰退 ({rev_yoy:.1f}%)")
        else:
            base_fund_score -= 3
            fund_reasons.append(f"營收 YoY 微幅衰退 ({rev_yoy:.1f}%)")

    # 單季 EPS 分段計分
    if eps_q is not None and abs(eps_q) > 1e-6:
        if eps_q > 3:
            base_fund_score += 12
            fund_reasons.append(f"單季 EPS 強勁 ({eps_q:.2f} 元)")
        elif eps_q > 1.5:
            base_fund_score += 8
            fund_reasons.append(f"單季 EPS 穩健 ({eps_q:.2f} 元)")
        elif eps_q > 0:
            base_fund_score += 3
            fund_reasons.append(f"單季 EPS 微幅獲利 ({eps_q:.2f} 元)")
        elif eps_q < -1:
            base_fund_score -= 15
            fund_reasons.append(f"單季 EPS 大幅虧損 ({eps_q:.2f} 元)")
        else:
            base_fund_score -= 8
            fund_reasons.append(f"單季 EPS 虧損 ({eps_q:.2f} 元)")

    if not fund_reasons:
        fund_reasons.append("已取得的財務數值未達加減分門檻")
    return max(0.0, min(100.0, base_fund_score)), basis, fund_reasons


def _ordered_stock_ids(stock_ids):
    """A repeated name gets one slot. Resolve ties by the unmodified security code."""
    if isinstance(stock_ids, str):
        stock_ids = [stock_ids]
    codes = set()
    for raw in stock_ids:
        code = str(raw).strip() if isinstance(raw, (str, int)) and not isinstance(raw, bool) else ""
        if not code or not code.isascii() or not code.isalnum():
            raise ValueError("Expected a Taiwan security code without a board suffix")
        codes.add(code)
    return sorted(codes)


def _scan_history(sid, *, offline, historical):
    """Reuse indicators only while the files used to compute them are current."""
    from core.data_loader import get_price_cached, price_revision
    from core.indicators import calc_indicators

    if offline:
        cache = scan_market.__dict__.setdefault("_indicator_cache", {})
        revision = price_revision(sid)
        cached = cache.get(sid)
        if any(revision) and cached is not None and cached[0] == revision:
            return cached[1]
        cache.pop(sid, None)

    prices = get_price_cached(sid, offline=offline)
    if prices is None or prices.empty:
        return None
    frame = calc_indicators(prices, last_row_only=not historical)
    if offline:
        # Check again after calculation. Never cache a result across a replacement.
        if revision != price_revision(sid):
            logger.warning("[scan_market] Price inputs for %s changed during the scan", sid)
            return None
        if any(revision):
            cache[sid] = revision, frame
    return frame


def scan_market(
    as_of_date: Optional[str] = None,
    stock_ids: Optional[List[str]] = None,
    apply_risk_controls: bool = True,
    ignore_regime: bool = False,
    offline: bool = False,
    db_file: Optional[str] = None,
    pit_filter: bool = True,
    stock_reference: Optional[Tuple[Dict[str, str], Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:

    """
    全市場掃描 Facade API
    整合流動性過濾、PIT 數據對齊、多因子評分與大盤風控開關。

    Args:
        as_of_date: 掃描基準日 (YYYY-MM-DD)，預設今天
        stock_ids: 指定股票清單，若 None 則自動獲取全市場可交易清單
        apply_risk_controls: 是否套用產業集中度風控
        ignore_regime: 是否忽略大盤空頭全現金避險（預設 False）
        offline: 是否離線執行
        db_file: 資料庫檔案路徑 (選填)
        apply_risk_controls: 是否套用產業集中度風控
        ignore_regime: 是否忽略大盤空頭全現金避險（預設 False）

    Returns:
        選股結果字典列表
    """
    today = market_today().isoformat()
    if as_of_date is None:
        as_of_date = today

    # 在非交易日（週末、假日）呼叫時，自動退回到最近交易日
    # 這樣在週末就能看當週五的最新尚未退市訊號
    from core.trading_calendar import is_trading_day, previous_trading_day
    from datetime import date as dt_date
    check_date = datetime.strptime(as_of_date, "%Y-%m-%d").date()
    if not is_trading_day(check_date):
        as_of_date = previous_trading_day(check_date).strftime("%Y-%m-%d")
        logger.info(f"[scan_market] 非交易日，自動退回到: {as_of_date}")

    # 讀取因子衰退反饋動態權重乘數（嚴格傳入 as_of_date 避免歷史回測偷看未來實盤紀錄）
    from taiwan_strategy.risk.decay_monitor import calculate_model_decay_multipliers
    historical = offline or as_of_date < today
    decay_mults = calculate_model_decay_multipliers(db_file, as_of_date=as_of_date if historical else None)
    # Undated learned weights cannot be placed on a historical timeline.
    allow_xgb = _ml_conf_enabled and _xgb_loaded and (
        not historical or xgb_alpha_model.available_for_session(as_of_date)
    )
    stacking = None if historical else meta_learner_weights

    from core.data_loader import get_twse_stock_list
    from .ml.dataset_builder import build_features_for_date
    if stock_ids is not None:
        stock_ids = _ordered_stock_ids(stock_ids)
    # Frozen runs carry their own classifications. Do not touch the live list
    # (or its all-"other" fallback) when a point-in-time list was supplied.
    if stock_reference is not None:
        name_map, industry_map = stock_reference
        missing = set(stock_ids or ()) - (name_map.keys() & industry_map.keys())
        if missing:
            raise ValueError(f"Missing security reference: {sorted(missing)}")
    else:
        name_map, industry_map = get_twse_stock_list(offline=offline)

    # 大盤環境判讀
    regime = "bull"
    if not ignore_regime:
        regime, regime_info = get_market_regime_info(as_of_date=as_of_date, offline=offline)

    if stock_ids is None:
        all_ids = sorted(name_map)
        stock_ids = get_liquid_universe(
            all_stock_ids=all_ids,
            price_cache_dir=str(PRICE_CACHE_DIR),
            min_avg_volume=500_000,
            # 2026-09-30 修復(存續者偏差): 傳入 as_of_date。
            #   舊碼未傳, 等於用「今日」的 20 日均量與今日股價去篩選基準日的股票池 ——
            #   回測 2024 年時, 今日才變熱門的股票會被納入, 當時熱門但今日冷清的
            #   反而被排除。這個方向不定的選擇偏差會系統性影響回測結果。
            as_of_date=as_of_date,
        )

    # Read only this run and session. A process-wide cache used to mix
    # separate databases, and a missing table could leave a handle open.
    _factor_snapshot_map = _session_factors(db_file or STRATEGY_DB_PATH, as_of_date)

    results = []
    candidates = []


    for sid in stock_ids:
        df_price = _scan_history(sid, offline=offline, historical=historical)
        if df_price is None:
            continue

        idx = df_price["date"].searchsorted(as_of_date, side="right")
        df_price = df_price.iloc[:idx]
        if len(df_price) < MIN_SCAN_SESSIONS:
            continue
            
        # 資料原子性閘門 (Data Atomicity Gate)
        # 拒絕「新價格 + 舊籌碼」或「未更新價格 + 新籌碼」的混合資料
        # 如果該股在 as_of_date 沒有交易 (停牌、下市、或是價格快取沒更新)，則直接拒絕產生訊號
        latest_price_date = df_price.iloc[-1]["date"]
        # [BUG FIX] get_price_cached returns Timestamp type; convert to string for comparison
        if pd.Timestamp(latest_price_date).strftime("%Y-%m-%d") != as_of_date:
            continue

        # 短線日均成交額過濾
        turnover, turnover_basis = average_turnover(df_price)
        if turnover is None or turnover < MIN_AVG_TURNOVER_20D:
            continue

        # 產業黑名單過濾：排除波動無效且勝率極低的四大產業以提升多空選股 Edge
        ind = industry_map.get(sid, "其他")
        if ind in ["光電業", "通信網路業", "資訊服務業", "觀光餐旅"]:
            continue

        stock_name = name_map.get(sid, sid)


        snapshot = _factor_snapshot_map.get(sid)
        if pit_filter:
            from core.pit_engine import PITFinancialService
            snapshot = PITFinancialService.resolve_pit_fundamentals(sid, as_of_date, snapshot)
        financial, score_basis, fund_reasons = _financial_component(snapshot)
        base_fund_score = _MODEL_START if financial is None else financial
        # v5.0: 產業鏈加成 (Phase 3)
        try:
            from taiwan_strategy.factors.sector_chain import (
                calc_chain_factors,
                CHAIN_IN_CHAIN_BONUS,
                CHAIN_LEADER_BONUS,
                CHAIN_LEADER_PERCENTILE_THRESHOLD,
                DEFAULT_LOOKBACK_DAYS,
            )
            # 2026-09-30 修復(前視偏差): 傳入 as_of_date。舊碼未傳, 導致
            #   calc_chain_factors 讀整份價格檔並取最後一列 (= 回測執行當日),
            #   使 2024 年的 base_fund_score 被 2026 年的產業鏈排名決定 (+0~10 分)。
            chain_factors = calc_chain_factors(sid, lookback=DEFAULT_LOOKBACK_DAYS,
                                               as_of_date=as_of_date)
            if chain_factors.in_chain:
                base_fund_score += CHAIN_IN_CHAIN_BONUS
                fund_reasons.append(f"屬於活躍產業鏈 ({chain_factors.chain_name})")
                # chain_rank 是 0~1 的相對分位 (1.0 為動能最高，0.0 為最低)。
                # 前 30% 領頭羊為 rank >= 0.70。
                if chain_factors.chain_rank >= CHAIN_LEADER_PERCENTILE_THRESHOLD:
                    base_fund_score += CHAIN_LEADER_BONUS
                    fund_reasons.append(f"產業鏈內領頭羊 (Rank {chain_factors.chain_rank:.2f})")
        except Exception as ce:
            logger.debug(f"產業鏈計算失敗: {ce}")

        base_fund_score = max(0.0, min(100.0, base_fund_score))

        valuation = _valuation_from_snapshot(snapshot)

        candidates.append({
            "sid": sid,
            "stock_name": stock_name,
            "ind": ind,
            "df_price": df_price,
            "avg_turnover": turnover,
            "turnover_basis": turnover_basis,
            "base_fund_score": base_fund_score,
            "fund_score": financial,
            "score_basis": score_basis,
            "fund_reasons": fund_reasons,
            "valuation": valuation,
            "pit_snapshot": snapshot,
            **_cross_section_inputs(snapshot, df_price, as_of_date),
        })

    # ── 橫截面因子正交化閘門 (Cross-Sectional Löwdin Orthogonalization Gate) ──
    FACTOR_COLS = ["growth", "quality", "momentum", "value", "volatility"]
    if len(candidates) > len(FACTOR_COLS):
        try:
            from core.factor_orthogonalization import FactorOrthogonalizationEngine
            candidates, ortho_diag = FactorOrthogonalizationEngine.orthogonalize_cross_section(
                candidates, factor_cols=FACTOR_COLS, method="lowdin"
            )
            if ortho_diag.get("is_orthogonalized"):
                logger.debug(f"[FactorOrtho] 橫截面 Löwdin 正交化成功: N={len(candidates)}, max_vif={ortho_diag.get('max_vif')}")
        except Exception as oe:
            logger.debug(f"[FactorOrtho] 正交化降級: {oe}")

    for cand in candidates:
        sid = cand["sid"]
        df_price = cand["df_price"]
        base_fund_score = cand["base_fund_score"]
        fund_reasons = cand["fund_reasons"]
        valuation = cand["valuation"]
        stock_name = cand["stock_name"]
        ind = cand["ind"]
        pure_alpha = cand.get("pure_alpha_score")
        ortho_factors = {c: cand[f"{c}_ortho"] for c in FACTOR_COLS} if pure_alpha is not None else None

        # 產生多因子訊號 (含技術、基本面、正交純 Alpha、籌碼與信心值)
        sig = generate_signal(
            stock_id=sid,
            score=base_fund_score,
            reasons=fund_reasons,
            df=df_price,
            regime=regime,
            as_of_date=as_of_date,
            valuation=valuation,
            mode="backtest" if offline else "live",
            pure_alpha_score=pure_alpha,
            orthogonalized_factors=ortho_factors
        )
        if sig is None:
            continue

        score = _finite_float_or_none(sig.get("score", sig.get("fund_score")))
        conf = _finite_float_or_none(sig.get("conf"))
        if score is None or conf is None:
            continue
        sig["fund_score"] = cand["fund_score"]
        sig["score_basis"] = cand["score_basis"]
        short_sig = sig.get("short", 0)
        mid_sig = sig.get("mid", 0)
        long_sig = sig.get("long", 0)

        # 僅對有觸發任何短/中/長線買賣訊號的股票，才進行機器學習信心預測，大幅節省 95% 無訊號個股的推理開銷
        if short_sig != 0 or mid_sig != 0 or long_sig != 0:
            # 機器學習阿爾法引擎 (ML Alpha Engine) 介入
            if _ml_loaded and _ml_conf_enabled and not historical:
                try:
                    real_snapshot = cand.get("pit_snapshot")
                    if not real_snapshot:
                        sig["ml_enhanced"] = False
                        sig["ml_source"] = "UNAVAILABLE"
                        sig["ml_unavailable_reason"] = "NO_FACTOR_SNAPSHOT"
                    else:
                        # 轉換資料庫快照為模型所需的 ConfidenceInput。
                        # 缺值一律視為不可用；不得用 50/20/0 這些中性值假裝有特徵。
                        _feature_keys = (
                            "fundamental_score", "rsi", "adx", "atr_percentile",
                            "rev_yoy", "gross_margin", "pe_percentile", "pb_percentile",
                            "foreign_net_positive", "rs_20d", "rs_60d",
                        )
                        _feature_values = {
                            k: _finite_float_or_none(real_snapshot.get(k)) for k in _feature_keys
                        }
                        _last_row = df_price.iloc[-1] if df_price is not None and len(df_price) else {}
                        _feature_values["lorentzian_pred"] = _finite_float_or_none(
                            _last_row.get("lorentzian_pred")
                        )
                        _missing = sorted(k for k, v in _feature_values.items() if v is None)
                        if _missing:
                            sig["ml_enhanced"] = False
                            sig["ml_source"] = "UNAVAILABLE"
                            sig["ml_unavailable_reason"] = "MISSING_FEATURES"
                            sig["ml_missing_features"] = _missing
                        else:
                            inp = ConfidenceInput(regime=regime, **_feature_values)
                            raw_ml_score = _finite_float_or_none(ml_alpha_model.predict(inp))
                            if raw_ml_score is None:
                                raise ValueError("No finite model confidence")
                            # alpha_model.predict() 已回傳 0-100 的信心分數，直接夾擠至 30~95 即可
                            conf = round(max(30.0, min(95.0, raw_ml_score)), 1)
                            sig["ml_enhanced"] = True
                            sig["ml_source"] = "factor_snapshots"
                            sig["ml_missing_features"] = []
                            sig["conf_effective"] = conf
                            sig["conf"] = conf
                except Exception as e:
                    logger.error(f"[ML Predict] {sid} 預測失敗: {e}")
                    sig["ml_enhanced"] = False
                    sig["ml_source"] = "UNAVAILABLE"
                    sig["ml_unavailable_reason"] = f"ML_ERROR:{str(e)[:80]}"

            # 取得 Lorentzian KNN 預測，用於 Meta-Learner 或 Heuristic 調整
            lz_pred = None
            try:
                _last_row = df_price.iloc[-1] if df_price is not None and len(df_price) else {}
                lz_pred = _finite_float_or_none(_last_row.get("lorentzian_pred"))
                if lz_pred is None:
                    sig["lorentzian_pred"] = None
                    sig["lorentzian_unavailable"] = "LORENTZIAN_UNAVAILABLE"
                else:
                    sig["lorentzian_pred"] = round(lz_pred, 2)
            except Exception as lze:
                lz_pred = None
                sig["lorentzian_pred"] = None
                sig["lorentzian_unavailable"] = "LORENTZIAN_UNAVAILABLE"
                logger.debug(f"[Lorentzian Load] {sid} 載入失敗: {lze}")

            # XGBoost 回歸預測器介入 (Alpha Engine)
            xgb_conf = None
            if historical and _ml_conf_enabled and _xgb_loaded and not allow_xgb:
                sig["xgb_unavailable_reason"] = "MODEL_NOT_AVAILABLE_AT_SESSION"
            if allow_xgb:
                try:
                    real_snapshot = cand.get("pit_snapshot") or {}
                    feats = build_features_for_date(sid, as_of_date, df_price, real_snapshot)
                    _xgb_pred = xgb_alpha_model.predict(feats)
                    if _xgb_pred is None:
                        # 模型不可用 ≠ 真實中性預測；中止融合並由下方 except 記錄原因。
                        raise RuntimeError("XGB_MODEL_UNAVAILABLE")
                    xgb_conf = float(_xgb_pred)

                    # 融合兩個模型/信心值
                    sig["ml_enhanced"] = True
                    sig["xgb_confidence"] = round(xgb_conf, 1)
                    
                    # 儲存子模型原始預測值以利後續因子衰退監控
                    sig["lgbm_confidence"] = conf
                    sig["lz_prediction"] = lz_pred

                    if stacking and stacking.get("model_type") == "logistic_regression" and lz_pred is not None:
                        w_lgb = stacking.get("lgbm_weight", 0.0) * decay_mults.get("lgbm", 1.0)
                        w_xgb = stacking.get("xgb_weight", 0.0) * decay_mults.get("xgb", 1.0)
                        w_lz = stacking.get("lz_weight", 0.0) * decay_mults.get("lz", 1.0)
                        intercept = stacking.get("intercept", 0.0)
                        
                        # Logistic regression logit
                        # [B5 hygiene] 尺度契約：conf(0-100) / xgb_conf(0-100) / lz_pred(-6..8) 與
                        #   train_meta_learner.py 訓練矩陣 X_meta 完全同尺度，此處毋需再標準化，
                        #   否則會悄悄解耦已訓練權重。改動本式前須同步重訓 meta_learner。
                        logit = w_lgb * conf + w_xgb * xgb_conf + w_lz * lz_pred + intercept
                        # Sigmoid function
                        proba = 1.0 / (1.0 + np.exp(-logit))
                        conf = round(proba * 100.0, 1)
                        # Constraint checks
                        conf = max(30.0, min(95.0, conf))
                        sig["meta_learner_applied"] = True
                        sig["conf_effective"] = conf
                        sig["conf"] = conf
                    else:
                        # 50% Heuristic weight blending fallback
                        conf = round(conf * 0.5 + xgb_conf * 0.5, 1)
                        sig["conf_effective"] = conf
                        sig["conf"] = conf
                        if stacking and lz_pred is None:
                            sig["meta_learner_unavailable_reason"] = "LORENTZIAN_UNAVAILABLE"
                except Exception as xe:
                    logger.error(f"[XGB Predict] {sid} 預測失敗: {xe}")
                    sig["xgb_unavailable_reason"] = f"XGB_ERROR:{str(xe)[:80]}"

            # ── Heuristic Lorentzian 方向一致性調整 (僅在 Meta-Learner 未啟用時執行) ──
            if _ml_conf_enabled and lz_pred is not None and not sig.get("meta_learner_applied"):
                try:
                    if short_sig == 1:   # 多頭訊號
                        if lz_pred >= 4:          # Lorentzian 強力看多 → +5 conf
                            conf = min(95.0, conf + 5)
                            sig["lz_boost"] = "+5 (Lorentzian 強多頭確認)"
                        elif lz_pred <= -3:       # Lorentzian 逆向看空 → -10 conf
                            conf = max(20.0, conf - 10)
                            sig["lz_boost"] = "-10 (Lorentzian 方向衝突)"
                    elif short_sig == -1:  # 空頭訊號
                        if lz_pred <= -4:         # Lorentzian 強力看空 → +5 conf
                            conf = min(95.0, conf + 5)
                            sig["lz_boost"] = "+5 (Lorentzian 強空頭確認)"
                        elif lz_pred >= 3:        # Lorentzian 逆向看多 → -10 conf
                            conf = max(20.0, conf - 10)
                            sig["lz_boost"] = "-10 (Lorentzian 方向衝突)"

                    conf = round(conf, 1)
                    sig["conf_effective"] = conf
                    sig["conf"] = conf
                except Exception as lze:
                    logger.debug(f"[Lorentzian Adj] {sid} 調整失敗: {lze}")
            # ──────────────────────────────────────────────────────────────


            # [Fix] ML/XGB 融合會覆寫掉 generate_signal 內算好的 conf_effective
            # （該值本已含「基礎信心 × 共線性折數 + tech_score」）。ML 融合後技術強度
            # 加成被蓋掉，導致如 1810 顯示 tech_score=1.5 但最終信心值不含它。
            # 這裡在 ML 增強後把 tech_score 加回，使信心值真正反映技術面強度。
            if sig.get("ml_enhanced"):
                _ts = float(sig.get("tech_score", 0.0) or 0.0)
                if _ts:
                    conf = round(min(100.0, conf + _ts), 1)
                    sig["conf_effective"] = conf
                    sig["conf"] = conf

        # 2026-09-30 修復(debug-deep12): 原條件 `short_sig != 0` 只涵蓋短線訊號,
        #   mid_sig / long_sig 觸發的買進訊號完全跳過產業集中度檢查 —— 這是缺口,
        #   不是設計: 中長線部位一樣佔用產業額度, 曝險不因週期變長而消失。
        #   判準改為「本輪有任何買進訊號」:
        #     short_sig == 1 / mid_sig > 0 / long_sig > 0 → 買進, 需計入額度
        #     short_sig == -1                              → 賣出, 不佔額度
        _is_buy = (short_sig == 1) or (mid_sig > 0) or (long_sig > 0)

        # 將 supertrend_dir / ml_enhanced / entry_price 提升至 top-level，
        # 確保 persist_short_signals 落盤時成為 CSV 欄位，供儀表板顯示真實技術細節
        effective = _finite_float_or_none(sig.get("conf_effective", conf))
        close = _finite_float_or_none(df_price.iloc[-1].get("close"))
        if effective is None or close is None or close <= 0:
            continue
        sig["close"] = close
        results.append({
            "stock_id": sid,
            "stock_name": stock_name,
            "industry": ind,
            "fund_score": sig["fund_score"],
            "score_basis": sig["score_basis"],
            "avg_turnover": cand["avg_turnover"],
            "turnover_basis": cand["turnover_basis"],
            "score": score,
            "confidence": conf,
            "confidence_effective": effective,
            "tech_score": float(sig.get("tech_score", 0.0) or 0.0),
            "short": short_sig,
            "mid": mid_sig,
            "long": long_sig,
            "tech_reason": sig.get("tech_reason", ""),
            "supertrend_dir": sig.get("supertrend_dir"),
            "ml_enhanced": bool(sig.get("ml_enhanced", False)),
            "valuation_position": sig.get("valuation_position"),
            "entry_price": close,
            "reasons": sig.get("fund_reasons", fund_reasons),
            "as_of_date": as_of_date,
            "signal_details": sig,
            "xgb_confidence": _finite_float_or_none(sig.get("xgb_confidence")),
            # 缺值保留 None（AUDIT A-12 同類原則）：不以 0.0 冒充「中性預測」。
            "lorentzian_pred": sig.get("lorentzian_pred"),
            "lz_boost": sig.get("lz_boost", ""),
        })

    # 依客觀信心值降序排序 (消除 stock_ids 遍歷順序之路徑依賴與隨機性)
    results.sort(key=lambda x: (x.get("confidence_effective", 0), x["score"]), reverse=True)

    # 產業集中度檢查 (按客觀實力降序評估，同產業保留最強前 3 檔，第 4 檔起降額/告警)
    if apply_risk_controls:
        # ── 2026-10-10 修補(核心孤兒模組研究 O-6) ────────────────────────────
        #   下面這道門檻只看「本輪掃描結果的檔數」，完全不看真實未平倉部位；
        #   而 core/risk_control.py（讀 strategy.db 未平倉、以持倉佔比 40% 封鎖）
        #   是完整可用卻零呼叫的孤兒 —— 倉庫裡更嚴格的那一份正是沒接上的那一份。
        #   此處不贸然改用佔比制（單位不同，會改變全體訊號結果，需獨立授權），
        #   但補上那份實作獨有的 fail-closed 不變量：讀不到持倉就不得假裝安全。
        positions_readable, open_positions_total = _resolve_position_awareness()
        if not positions_readable:
            logger.error(
                "無法讀取策略庫未平倉部位 (strategy.db) — 無法判斷既有產業曝險，"
                "本輪所有買進訊號一律標記集中度告警並降額 (fail-closed)。已讀未平倉檔數=%s",
                open_positions_total,
            )

        industry_count: Dict[str, int] = {}
        for r in results:
            _is_buy = (r.get("short") == 1) or (r.get("mid", 0) > 0) or (r.get("long", 0) > 0)
            if _is_buy:
                ind = r.get("industry") or "其他"
                if not positions_readable:
                    _mark_concentration_limited(r, "持倉資料不可讀，集中度無法判定 (fail-closed)")
                elif not check_industry_concentration(ind, industry_count, max_limit=3):
                    _mark_concentration_limited(r, f"產業 {ind} 持倉已達上限，建議暫緩買進")
                industry_count[ind] = industry_count.get(ind, 0) + 1

    # 重新依調整後的信心值降序排序
    results.sort(key=lambda x: (x.get("confidence_effective", 0), x["score"]), reverse=True)

    # 訊號配額 / Top-N 排名：多空各取前 N 檔，避免單日訊號過多
    # 依方向分組：short=1 多頭、short=-1 放空、short=0 無短線方向
    MAX_LONG_PER_SIDE = 10
    MAX_PER_INDUSTRY = 3
    # 放空配額依市場環境動態降權：多頭市逆勢放空風險高 → 大幅降權；
    # caution 觀望環境適度降權；bear 空頭市放空順勢維持滿額。
    # 依 08-18 回測損益分解：2024-2026 放空累計 -21.4 萬、勝率 44.3%，主因多頭市逆勢放空。
    _SHORT_QUOTA_BY_REGIME = {"bull": 3, "caution": 5, "sideway": 5, "bear": 10}
    MAX_SHORT_PER_SIDE = _SHORT_QUOTA_BY_REGIME.get(regime, 5)
    longs = [r for r in results if r.get("short") == 1]
    shorts = [r for r in results if r.get("short") == -1]
    # short=0 但 mid/long 觸發的中長線訊號，同樣納入配額，避免單日中長線訊號爆量
    neutral_directional = [r for r in results if r.get("short") == 0 and (r.get("mid", 0) != 0 or r.get("long", 0) != 0)]
    neutral = [r for r in results if r.get("short") == 0 and r.get("mid", 0) == 0 and r.get("long", 0) == 0]

    # 次要排序 (tie-breaker)：同信心值時，
    # 多頭以模型分數高者優先，放空以模型分數低者優先。基本面評分可缺值。
    # 主鍵都已依 confidence_effective 降序，此處僅套用同分時的取捨規則。
    longs.sort(key=lambda r: (r.get("confidence_effective", 0), r["score"]), reverse=True)
    shorts.sort(key=lambda r: (r.get("confidence_effective", 0), -r["score"]), reverse=True)

    # 產業分散挑選：依信心值降序逐一揀選，同一產業最多 MAX_PER_INDUSTRY 檔。
    # 超過產業上限的標的被跳過，由其他產業的次高信心股遞補。
    # 若符合產業限制的標的不足 MAX_PER_SIDE，則以實際數量為主（不硬湊）。
    def _diversify_top_n(signals: List[Dict[str, Any]], max_total: int, max_per_industry: int) -> List[Dict[str, Any]]:
        selected = []
        industry_count: Dict[str, int] = {}
        for sig in signals:  # 已依 (信心, 次要鍵) 降序
            ind = sig.get("industry") or "其他"
            if industry_count.get(ind, 0) >= max_per_industry:
                sig["diversification_status"] = "DROPPED_MAX_INDUSTRY"
                continue
            sig["diversification_status"] = "SELECTED"
            selected.append(sig)
            industry_count[ind] = industry_count.get(ind, 0) + 1
            if len(selected) >= max_total:
                break
        return selected

    longs = _diversify_top_n(longs, MAX_LONG_PER_SIDE, MAX_PER_INDUSTRY)
    shorts = _diversify_top_n(shorts, MAX_SHORT_PER_SIDE, MAX_PER_INDUSTRY)
    neutral_directional = _diversify_top_n(neutral_directional, MAX_LONG_PER_SIDE, MAX_PER_INDUSTRY)

    # 合併回總結果（維持信心值排序）
    results = longs + shorts + neutral_directional + neutral
    results.sort(key=lambda x: x["confidence_effective"], reverse=True)
    if len(longs) + len(shorts) > 0:
        logger.info(
            f"[scan_market] 訊號配額生效(regime={regime})：多頭 {len(longs)} 檔 / 放空 {len(shorts)} 檔 / "
            f"中長線 {len(neutral_directional)} 檔 / 無方向 {len(neutral)} 檔 "
            f"(多頭上限 {MAX_LONG_PER_SIDE}, 放空上限 {MAX_SHORT_PER_SIDE}, 每產業上限 {MAX_PER_INDUSTRY})"
        )
    return results


def run_portfolio_backtest(
    config: Optional[BacktestConfig] = None,
    signals_df: Optional[pd.DataFrame] = None,
    price_data: Optional[Dict[str, pd.DataFrame]] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    initial_cash: float = 1_000_000.0,
) -> BacktestResult:
    """
    組合層級回測 Facade API。
    支援直接傳入 BacktestConfig 物件，或傳入 start_date, end_date 關鍵字引數。
    """
    if config is None:
        s_date = start_date or "2024-01-01"
        e_date = end_date or "2024-12-31"
        config = BacktestConfig(
            start_date=s_date,
            end_date=e_date,
            initial_capital=initial_cash,
        )


    if signals_df is None or price_data is None:
        from .backtest.bridge import generate_backtest_signals
        signals_df, price_data = generate_backtest_signals(
            start_date=config.start_date,
            end_date=config.end_date,
            universe=config.universe,
            # 2026-09-30: 明確表達「因子側 PIT 過濾尚未實作」的知情同意。
            #   舊碼傳 True 讓人以為已套用 PIT, 實則該參數從未生效。
            #   殘餘偏差 (存續者偏差、因子公告日未過濾) 的揭露點是
            #   taiwan_strategy/backtest/engine.py::compute_backtest_metrics
            #   回傳的 statistical_gate 欄位 —— 它實際呼叫
            #   core/backtest_score_validator.evaluate_institutional_backtest_gate,
            #   並在 caveats 明確聲明未評估 WFE、未施加多重試驗懲罰。
            pit_filter=True,
        )

    return run_backtest(config, signals_df, price_data)



def get_market_regime_info(as_of_date: Optional[str] = None, offline: bool = False) -> Tuple[str, Dict[str, Any]]:
    """
    取得最新大盤環境狀態 Facade API

    Args:
        as_of_date: 歷史基準日 (YYYY-MM-DD)。指定時將 TAIEX 資料截斷至該日，
                    用於歷史回測/回填時正確重現「當時」的大盤環境（PIT）。
    """
    from core.data_loader import get_price_cached
    # 優先使用真正的加權指數 (TAIEX)；若無資料才退回 0050 ETF 作為股價代理，
    # 避免戰情室把 0050 的價格(約100元)誤當成加權指數(約4萬點)顯示。
    cutoff = pd.Timestamp(as_of_date) if as_of_date else None
    for symbol in ("TAIEX", "0050"):
        prices = get_price_cached(symbol, offline=offline)
        if prices is None or prices.empty:
            continue
        if cutoff is not None:
            if "date" not in prices:
                continue
            dates = pd.to_datetime(prices["date"], errors="coerce")
            prices = prices.loc[dates <= cutoff].copy()
        if not prices.empty:
            if "date" not in prices or "close" not in prices:
                continue
            dates = pd.to_datetime(prices["date"], errors="coerce")
            closes = pd.to_numeric(prices["close"], errors="coerce")
            if (dates.isna().any() or dates.dt.normalize().duplicated().any()
                    or not (np.isfinite(closes) & closes.gt(0)).all()):
                continue
            prices = prices.assign(close=closes).sort_values("date")
            regime, details = detect_market_regime(prices)
            # A regime may use 0050. Its prices and averages are never TAIEX points.
            last = pd.to_datetime(prices["date"], errors="coerce").max() if "date" in prices else None
            return regime, {
                **details, "current_close": float(prices["close"].iloc[-1]),
                "source_symbol": symbol, "source_rows": len(prices),
                "source_date": last.date().isoformat() if pd.notna(last) else None,
            }
    return "caution", {"reason": "無法取得加權指數/0050 歷史數據"}


def run_omni_master_cycle(
    symbols: Optional[List[str]] = None,
    as_of_date: Optional[str] = None,
    target_capital: float = 10_000_000.0,
    dry_run: bool = False
) -> Dict[str, Any]:
    """
    執行六維情報大腦與機構級執行全鏈路閉環作戰 Facade API
    """
    from core.omni_master_orchestrator import OmniMasterOrchestrator
    orchestrator = OmniMasterOrchestrator(
        simulation=True,
        target_capital=target_capital
    )
    return orchestrator.run_cycle(symbols=symbols, as_of_date=as_of_date, dry_run=dry_run)

