"""
因子快照 (Factor Snapshot)
==========================
為指定日期建立完整因子快照，供回測與排程使用。
"""

import pandas as pd
import numpy as np
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Any, Optional, List


@dataclass
class FactorSnapshot:
    """單檔股票在某日期的完整因子快照"""
    stock_id: str
    date: str
    # 技術面
    momentum_20d: float = 0.0
    volatility_20d: float = 0.0
    rsi_14: float = 50.0
    bollinger_pos: float = 0.5
    rs_20d: float = 0.0
    rs_60d: float = 0.0
    # 基本面
    eps_q: float = 0.0
    eps_qq: float = 0.0
    rev_yoy: float = 0.0
    gross_margin: Optional[float] = None
    debt_ratio: Optional[float] = None
    # 基本面深化（杜邦 / ROA / 盈餘品質）
    roa: Optional[float] = None
    roe: Optional[float] = None
    dupont_npm: Optional[float] = None
    dupont_ato: Optional[float] = None
    dupont_em: Optional[float] = None
    dso: Optional[float] = None
    dio: Optional[float] = None
    dpo: Optional[float] = None
    ccc: Optional[float] = None
    ocf_to_ni: Optional[float] = None
    ocf_to_assets: Optional[float] = None
    # 估值
    per: Optional[float] = None
    pbr: Optional[float] = None
    # 法人面
    foreign_net_positive: Optional[bool] = None
    # 來源
    source: str = "cache"


def build_factor_snapshot(
    stock_id: str,
    as_of_date: str,
    price_df: Optional[pd.DataFrame] = None,
    factors: Optional[Dict[str, Any]] = None,
    close_price: Optional[float] = None,
    taiex_df: Optional[pd.DataFrame] = None,
) -> FactorSnapshot:
    """
    為指定股票在指定日期建立因子快照。

    Args:
        stock_id: 股票代碼
        as_of_date: 日期 (YYYY-MM-DD)
        price_df: 價格 DataFrame（已截斷至 as_of_date）
        factors: 基本面因子字典
        close_price: 當日收盤價（用於估值計算）
        taiex_df: 大盤價格 DataFrame（計算相對強度）

    Returns:
        FactorSnapshot 物件
    """
    snapshot = FactorSnapshot(stock_id=stock_id, date=as_of_date)

    # 技術面因子
    if price_df is not None and len(price_df) >= 20:
        from .technical import (
            calc_momentum,
            calc_volatility,
            calc_rsi_factor,
            calc_bollinger_position,
            calc_relative_strength,
        )
        close = price_df["close"]
        snapshot.momentum_20d = calc_momentum(close, 20)
        snapshot.volatility_20d = calc_volatility(close, 20)
        snapshot.rsi_14 = calc_rsi_factor(close, 14)
        snapshot.bollinger_pos = calc_bollinger_position(close, 20)
        
        if taiex_df is not None:
            snapshot.rs_20d = calc_relative_strength(price_df, taiex_df, 20)
            snapshot.rs_60d = calc_relative_strength(price_df, taiex_df, 60)

    # 基本面因子
    if factors:
        # 注意：NaN 代表「無資料」，應保留為 None 而非轉成 0，
        # 避免下游把「無資料」誤判成「0%」或「0 元」。
        def _num(v):
            if v is None:
                return 0.0
            try:
                f = float(v)
            except (TypeError, ValueError):
                return 0.0
            return f if not pd.isna(f) else 0.0

        def _num_or_none(v):
            if v is None:
                return None
            try:
                f = float(v)
            except (TypeError, ValueError):
                return None
            return f if not pd.isna(f) else None

        snapshot.eps_q = _num(factors.get("eps_q"))
        snapshot.eps_qq = _num(factors.get("eps_qq"))
        snapshot.rev_yoy = _num(factors.get("rev_yoy"))
        snapshot.gross_margin = factors.get("gross")
        snapshot.debt_ratio = factors.get("debt")
        snapshot.foreign_net_positive = factors.get("foreign_net_positive")

        # 基本面深化（杜邦 / ROA / CCC / 盈餘品質）
        from .fundamental import (
            calc_roe_dupont,
            calc_cash_conversion_cycle,
            calc_earnings_quality,
        )
        snapshot.roa = _num_or_none(factors.get("roa"))
        snapshot.roe = _num_or_none(factors.get("roe"))
        snapshot.dupont_npm = _num_or_none(factors.get("dupont_npm"))
        snapshot.dupont_ato = _num_or_none(factors.get("dupont_ato"))
        snapshot.dupont_em = _num_or_none(factors.get("dupont_em"))
        ccc = calc_cash_conversion_cycle(factors)
        if ccc:
            snapshot.dso = ccc.get("dso")
            snapshot.dio = ccc.get("dio")
            snapshot.dpo = ccc.get("dpo")
            snapshot.ccc = ccc.get("ccc")
        eq = calc_earnings_quality(factors)
        if eq:
            snapshot.ocf_to_ni = eq.get("ocf_to_ni")
            snapshot.ocf_to_assets = eq.get("ocf_to_assets")

        # 估值因子
        if close_price and snapshot.eps_q > 0:
            annualized_eps = snapshot.eps_q * 4
            from .valuation import calc_per
            snapshot.per = calc_per(close_price, annualized_eps)

    return snapshot
