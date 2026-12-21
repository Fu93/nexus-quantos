# -*- coding: utf-8 -*-
"""
core/macro_hedging_engine.py
系統性宏觀風險對沖與動態 Beta 中性避險 Overlay 引擎 (Macro Dynamic Beta-Neutral Hedging Engine)
================================================================================
純 Python 標準庫實作，零外部依賴。

理論背景：
1. Alpha-Beta 分離與系統性風險對沖：
   R_portfolio = α_port + β_port * R_market + ε
   當大盤面臨系統性暴跌（如台指期急殺 600 點、BTC 閃崩 15%）時，哪怕選出的股票再優異，
   也會被整體市場系統性 Beta 強行拉下水。
2. 期貨動態避險覆蓋 (Futures Dynamic Overlay):
   放空對等金額之大盤指數期貨（台指期 TXF/MTX 或 BTCUSDT 永續合約）：
   R_hedged = R_portfolio - h * β_port * R_market = α_port + (1 - h) * β_port * R_market
   當避險比率 h = 1.0 時，淨組合 Beta 歸零 (Market Neutral)，實現純 Alpha 收益。
3. 體制自適應調節 (Regime-Adaptive Sizing):
   - BULL 多頭趨勢: h = 0.0 (不避險，全額捕捉 Beta+Alpha 雙重利潤)
   - VOLATILE 震盪盤整: h = 0.35 (防禦性適度對沖)
   - BEAR 破線空頭 (大盤跌破月線/外資大額空單): h = 0.80 (高規格避險)
   - PANIC 全面恐慌 (融資斷頭/熔斷): h = 1.00 (完全市場中性)
4. 台指期整數規劃 (TXF & MTX Integer Sizing):
   - 大台 TXF: 點數 * 200 新台幣
   - 小台 MTX: 點數 * 50 新台幣
   - 最佳整數組合：min |N_TXF * 200 * P + N_MTX * 50 * P - h * V_beta|
"""

import math
from typing import Dict, Any, Optional, List, Tuple
from dataclasses import dataclass, field, asdict


@dataclass
class TaifexOverlayResult:
    """台指期動態避險口數規劃結果"""
    target_hedge_notional: float      # 目標對沖金額 ($NTD)
    txf_price: float                  # 當前台指期點數
    txf_contracts: int                # 建議做空大台口數 (每點 200)
    mtx_contracts: int                # 建議做空小台口數 (每點 50)
    effective_hedge_notional: float   # 實際對沖覆蓋金額 ($NTD)
    residual_unhedged_notional: float # 未對沖殘差金額 ($NTD)
    hedge_coverage_pct: float         # 實際避險覆蓋率 (%)
    est_margin_required: float        # 預估需備妥之期貨原始保證金 ($NTD)
    narrative: str                    # 人類可讀避險執行報告


@dataclass
class CryptoOverlayResult:
    """加密期貨 BTC 永續避險結果"""
    target_hedge_notional: float      # 目標對沖金額 ($USD)
    btc_price: float                  # 當前 BTC 現貨/合約價格
    btc_short_qty: float              # 建議放空 BTC 數量 (Coins)
    effective_hedge_notional: float   # 實際對沖金額 ($USD)
    est_margin_required: float        # 預估所需保證金 (依典型 3x~5x 槓桿計算)
    funding_cost_daily_pct: float     # 預估每日資金費率支出/補貼 (%)
    narrative: str                    # 人類可讀加密避險指引


@dataclass
class MacroHedgingCard:
    """宏觀動態對沖總體診斷卡"""
    market: str                       # 'TW_STOCK' | 'CRYPTO'
    portfolio_capital: float          # 投資組合總資金規模
    portfolio_gross_beta: float       # 組合加權總 Beta
    market_regime: str                # 當前大盤體制
    recommended_hedge_ratio: float    # 建議動態避險比率 h (0.0 ~ 1.0)
    target_hedge_notional: float      # 建議避險名義金額
    post_hedge_net_beta: float        # 避險後淨剩餘 Beta
    is_hedging_active: bool           # 當前是否啟動避險指令
    taifex_overlay: Optional[TaifexOverlayResult] = None
    crypto_overlay: Optional[CryptoOverlayResult] = None
    macro_alerts: List[str] = field(default_factory=list)
    verdict: str = ""
    # 2026-10-20: 成功卡也帶 status，呼叫端才能把「算出來的避險」與「算不出來的避險」
    #   用同一個欄位區分（舊碼的 None 與「沒要求避險」住在同一個值裡）。
    status: str = "success"
    reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        res = asdict(self)
        return res


class HedgeInputUnavailable(ValueError):
    """避險估算所需輸入缺失、長度不足或統計退化。

    2026-10-20 (靜默失效 BUILD): 舊碼在這些情況回傳 beta=1.0（或整張卡片拋 TypeError
    後被呼叫端的 `except Exception` 吞掉），兩種結果都讓避險口數憑空成立。
    口數 = 資本 × beta × h，beta 是人造的，口數就是人造的。
    本例外攜帶 machine-readable reason，呼叫端必須轉成 DATA_UNAVAILABLE 狀態。
    """

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


class MacroHedgingEngine:
    """系統性宏觀風險對沖與期貨動態覆蓋引擎"""

    # 台期所保證金基準 (以 2026 年最新典型保證金估算)
    TXF_INITIAL_MARGIN = 320_000.0   # 大台單口原始保證金約 32 萬台幣
    MTX_INITIAL_MARGIN = 80_000.0    # 小台單口原始保證金約 8 萬台幣

    @staticmethod
    def calculate_single_beta(
        asset_returns: Optional[List[float]],
        benchmark_returns: Optional[List[float]]
    ) -> float:
        """計算單一資產對基準市場的 OLS Beta。

        2026-10-20 (靜默失效 BUILD): 本函式曾有兩個 `return 1.0` 逃生口
        （樣本 <5、基準變異數為 0）。beta=1.0 不是「保守預設」，而是一個憑空的
        係數：它直接乘上資本與 h 決定放空幾口台指期。現改為拋出
        HedgeInputUnavailable，讓呼叫端揭露 unavailable 而不是算出一個數字。
        """
        if not asset_returns or not benchmark_returns:
            raise HedgeInputUnavailable(
                "MISSING_RETURN_SERIES",
                f"asset_returns={type(asset_returns).__name__}, "
                f"benchmark_returns={type(benchmark_returns).__name__}",
            )
        n = min(len(asset_returns), len(benchmark_returns))
        if n < 5:
            raise HedgeInputUnavailable(
                "INSUFFICIENT_RETURN_OBSERVATIONS",
                f"need>=5 aligned observations, got {n}",
            )
        r_a = asset_returns[-n:]
        r_m = benchmark_returns[-n:]

        mean_a = sum(r_a) / n
        mean_m = sum(r_m) / n

        var_m = sum((x - mean_m) ** 2 for x in r_m) / max(1, n - 1)
        if var_m < 1e-12:
            raise HedgeInputUnavailable(
                "BENCHMARK_VARIANCE_ZERO",
                "benchmark returns are constant; OLS beta is undefined",
            )

        cov_am = sum((r_a[i] - mean_a) * (r_m[i] - mean_m) for i in range(n)) / max(1, n - 1)
        beta = cov_am / var_m
        return round(max(0.1, min(3.5, beta)), 3)

    @classmethod
    def calculate_portfolio_beta(
        cls,
        weights: List[float],
        asset_returns_matrix: List[List[float]],
        benchmark_returns: List[float]
    ) -> float:
        """
        計算投資組合總體加權 Beta: Beta_port = Σ w_i * Beta_i

        2026-10-20 (靜默失效 BUILD): 舊碼在空輸入時 `return 1.0`，等於替一個沒有
        報酬資料的組合發明市場曝險；現一律拋 HedgeInputUnavailable。
        """
        n_assets = len(weights)
        if n_assets == 0 or not asset_returns_matrix:
            raise HedgeInputUnavailable(
                "MISSING_RETURN_SERIES",
                f"weights={n_assets}, asset_returns_matrix={len(asset_returns_matrix or [])}",
            )
        if not benchmark_returns:
            raise HedgeInputUnavailable(
                "MISSING_BENCHMARK_RETURNS",
                "portfolio beta needs a real benchmark return series",
            )

        port_beta = 0.0
        w_sum = sum(weights) or 1.0

        for i in range(n_assets):
            w_norm = weights[i] / w_sum
            rets_i = asset_returns_matrix[i] if i < len(asset_returns_matrix) else []
            b_i = cls.calculate_single_beta(rets_i, benchmark_returns)
            port_beta += w_norm * b_i

        # 2026-09-29 修復(debug-deep9): 含 HEDGE_SHORT 的淨 Beta 可為負 — 舊碼鉗到 +0.1
        #   把「淨空頭組合」當微多頭處理避險, 語意完全錯誤。改對稱鉗位 [-3, 3]。
        return round(max(-3.0, min(3.0, port_beta)), 3)

    @classmethod
    def compute_dynamic_hedge_ratio(
        cls,
        regime_str: str,
        benchmark_closes: Optional[List[float]] = None,
        foreign_tx_net_oi: Optional[int] = None,
        pc_ratio: Optional[float] = None
    ) -> Tuple[float, List[str]]:
        """
        根據大盤技術體制與衍生品籌碼動態精算避險比率 h in [0.0, 1.0]

        規則：
        1. 基礎體制 h_base:
           - 多頭/擴張 (BULL): 0.0
           - 盤整/震盪 (RANGE): 0.35
           - 空頭/轉弱 (BEAR): 0.80
           - 恐慌/斷頭 (PANIC): 1.00
        2. 大盤均線破位調整 Δh_ma:
           - 跌破 MA20: +0.20
           - 跌破 MA60: +0.30
        3. 外資空單壓力調整 Δh_foreign:
           - 外資淨空單 > 30000 口: +0.15
           - P/C Ratio < 85%: +0.10
        """
        alerts = []
        r_upper = regime_str.upper()

        # 1. 基礎體制比率
        if any(k in r_upper for k in ['PANIC', 'CIRCUIT', '斷頭', '熔斷']):
            h = 1.00
            alerts.append("大盤處於極端恐慌/熔斷體制，避險比率鎖定 100% (完全市場中性)")
        elif any(k in r_upper for k in ['BEAR', 'DEFENSIVE', 'HEDGE', '空頭', '空方', '回檔', '防守', '避險']):
            h = 0.80
            alerts.append("大盤進入空頭防守體制，啟動高規格 80% 避險對沖")
        elif any(k in r_upper for k in ['RANGE', '震盪', '盤整', '整理']):
            h = 0.35
            alerts.append("大盤處於震盪盤整期，啟動 35% 防禦性避險")
        else:
            h = 0.0
            alerts.append("大盤處於常態多頭環境，避險比率 0% (全額享受多頭 Beta+Alpha)")

        # 2. 均線破位檢測
        if benchmark_closes and len(benchmark_closes) >= 60:
            c = benchmark_closes
            ma20 = sum(c[-20:]) / 20.0
            ma60 = sum(c[-60:]) / 60.0
            curr = c[-1]
            if curr < ma60:
                h = max(h, 0.85)
                alerts.append(f"大盤現價 ({curr:.1f}) 實質跌破季線 MA60 ({ma60:.1f})，避險比率強制調升至 85%+")
            elif curr < ma20:
                h = max(h, 0.50)
                alerts.append(f"大盤現價 ({curr:.1f}) 跌破月線 MA20 ({ma20:.1f})，避險比率調升至 50%+")

        # 3. 期交所籌碼極端修正
        if foreign_tx_net_oi is not None and foreign_tx_net_oi < -30000:
            h = min(1.0, h + 0.15)
            alerts.append(f"外資台指期累積淨空單高達 {abs(foreign_tx_net_oi):,} 口，避險覆蓋增強 +15%")

        if pc_ratio is not None and pc_ratio < 85.0:
            h = min(1.0, h + 0.10)
            alerts.append(f"選擇權 P/C Ratio 跌破 85% ({pc_ratio:.1f}%) 散戶看空格局，避險增強 +10%")

        final_h = round(max(0.0, min(1.0, h)), 2)
        return final_h, alerts

    @classmethod
    def _resolve_txf_price(cls, txf_price: Optional[float] = None) -> float:
        """解析真實台指點數；取不到就 fail-closed。

        2026-10-17 (A-06 同源修正): 舊碼在資料源全數失敗時 `return 23000.0`，
        這個合成指數會直接換算 TXF/MTX 避險口數，等於憑空產生交易指令。
        現在一律要求呼叫端指定或由 DataProvider 取得真實 ^TWII 收盤價，
        否則拋出 TXF_PRICE_UNAVAILABLE，由呼叫端（portfolio_optimizer）記錄原因。
        """
        if txf_price is not None:
            try:
                px = float(txf_price)
            except (TypeError, ValueError):
                px = math.nan
            if math.isfinite(px) and px > 1000.0:
                return px
            raise ValueError(f"TXF_PRICE_INVALID: 收到無效台指點數 {txf_price!r}")
        # 2026-10-20 (靜默失效 BUILD): 原本 `except Exception: pass` 把資料源的
        #   真實失敗原因（timeout vs 空表 vs 解析錯誤）全部抹平，只剩「拿不到」。
        #   仍維持 fail-closed（不合成指數價），但把原因附進例外訊息。
        try:
            from core.data_provider import UnifiedDataProvider
            kline = UnifiedDataProvider.get_kline('^TWII')
            if kline and kline.closes:
                px = float(kline.closes[-1])
                if math.isfinite(px) and px > 1000.0:
                    return px
                raise ValueError(f"^TWII 收盤價無效: {kline.closes[-1]!r}")
            raise ValueError("^TWII 回傳空 K 線")
        except Exception as exc:
            raise ValueError(
                "TXF_PRICE_UNAVAILABLE: 無法取得真實 ^TWII 收盤價，拒絕以常數估算避險口數 "
                f"({type(exc).__name__}: {exc})"
            ) from exc

    @classmethod
    def size_taifex_overlay(
        cls,
        target_hedge_notional: float,
        txf_price: Optional[float] = None
    ) -> TaifexOverlayResult:
        """
        利用整數規劃求解台指期大台 (TXF) 與小台 (MTX) 最優放空口數。

        大台單口名義價值 = txf_price * 200
        小台單口名義價值 = txf_price * 50
        """
        resolved_price = cls._resolve_txf_price(txf_price)
        txf_price = max(1000.0, resolved_price)
        target_hedge_notional = max(0.0, float(target_hedge_notional))

        notional_txf_single = txf_price * 200.0
        notional_mtx_single = txf_price * 50.0

        if target_hedge_notional <= 0:
            return TaifexOverlayResult(
                target_hedge_notional=0.0,
                txf_price=txf_price,
                txf_contracts=0,
                mtx_contracts=0,
                effective_hedge_notional=0.0,
                residual_unhedged_notional=0.0,
                hedge_coverage_pct=0.0,
                est_margin_required=0.0,
                narrative="無避險需求 (0口對沖)"
            )

        # 優先排入大台 (整除部分)
        n_txf = int(target_hedge_notional // notional_txf_single)
        rem = target_hedge_notional - (n_txf * notional_txf_single)

        # 剩餘部分以小台四捨五入匹配
        # 2026-09-29 註記(debug-deep9): 維持 round — 測試契約容許 ≤半口小台(~57.5萬)超冲;
        # 方向風險改由下方殘差「帶符號」揭露承接(舊敘事 abs() 掩蓋超沖/欠沖方向)。
        n_mtx = int(round(rem / notional_mtx_single))

        # 檢查 4 口小台可合併為 1 口大台（節省手續費與保證金）
        if n_mtx >= 4:
            n_txf += (n_mtx // 4)
            n_mtx = (n_mtx % 4)

        effective_notional = (n_txf * notional_txf_single) + (n_mtx * notional_mtx_single)
        residual = target_hedge_notional - effective_notional
        coverage_pct = round((effective_notional / target_hedge_notional) * 100.0, 1) if target_hedge_notional > 0 else 100.0

        # 預估保證金
        margin_needed = (n_txf * cls.TXF_INITIAL_MARGIN) + (n_mtx * cls.MTX_INITIAL_MARGIN)

        _res_sign = "超沖(空頭過頭)" if residual < 0 else ("欠沖" if residual > 0 else "恰好")
        narrative = (
            f"【台指期動態避險指令】目標對沖額 ${target_hedge_notional:,.0f} ｜ "
            f"建議放空: 大台(TXF) {n_txf}口 + 小台(MTX) {n_mtx}口 ｜ "
            f"覆蓋金額: ${effective_notional:,.0f} ({coverage_pct}%) ｜ "
            f"殘差: ${residual:+,.0f} ({_res_sign}) ｜ 需備期貨保證金約 ${margin_needed:,.0f} NTD。"
        )

        return TaifexOverlayResult(
            target_hedge_notional=round(target_hedge_notional, 2),
            txf_price=round(txf_price, 1),
            txf_contracts=n_txf,
            mtx_contracts=n_mtx,
            effective_hedge_notional=round(effective_notional, 2),
            residual_unhedged_notional=round(residual, 2),
            hedge_coverage_pct=coverage_pct,
            est_margin_required=round(margin_needed, 2),
            narrative=narrative
        )

    @classmethod
    def size_crypto_overlay(
        cls,
        target_hedge_notional: float,
        btc_price: float = 65000.0,
        funding_rate_8h: float = 0.0001
    ) -> CryptoOverlayResult:
        """
        精算加密市場放空 BTCUSDT 永續合約避險。
        """
        btc_price = max(100.0, float(btc_price))
        target_hedge_notional = max(0.0, float(target_hedge_notional))

        if target_hedge_notional <= 0:
            return CryptoOverlayResult(
                target_hedge_notional=0.0,
                btc_price=btc_price,
                btc_short_qty=0.0,
                effective_hedge_notional=0.0,
                est_margin_required=0.0,
                funding_cost_daily_pct=0.0,
                narrative="無加密避險需求"
            )

        btc_qty = round(target_hedge_notional / btc_price, 4)
        effective_notional = round(btc_qty * btc_price, 2)
        # 典型 3x 槓桿保證金
        margin_needed = round(effective_notional / 3.0, 2)
        daily_funding = round(funding_rate_8h * 3.0 * 100.0, 3)

        narrative = (
            f"【加密貨幣 BTC 永續避險指令】目標對沖額 ${target_hedge_notional:,.0f} USD ｜ "
            f"建議放空: BTCUSDT 永續合約 {btc_qty:.4f} 枚 (當前價 ${btc_price:,.1f}) ｜ "
            f"所需保證金 (3x槓桿): ${margin_needed:,.0f} USD ｜ 每日資金費補貼/成本約 {daily_funding:+.3f}%。"
        )

        return CryptoOverlayResult(
            target_hedge_notional=target_hedge_notional,
            btc_price=btc_price,
            btc_short_qty=btc_qty,
            effective_hedge_notional=effective_notional,
            est_margin_required=margin_needed,
            funding_cost_daily_pct=daily_funding,
            narrative=narrative
        )

    @classmethod
    def build_hedging_card(
        cls,
        market: str,
        portfolio_capital: float,
        weights: List[float],
        asset_returns_matrix: List[List[float]],
        benchmark_returns: List[float],
        regime_str: str,
        benchmark_closes: Optional[List[float]] = None,
        txf_price: Optional[float] = None,
        btc_price: float = 65000.0,
        foreign_tx_net_oi: Optional[int] = None,
        pc_ratio: Optional[float] = None
    ) -> MacroHedgingCard:
        """
        產出全套宏觀避險診斷與期貨執行建議卡
        """
        # 台股指數價只在 TW_STOCK 分支解析；CRYPTO 等其他市場不得依賴 ^TWII。
        # 1. 組合加權 Beta
        port_beta = cls.calculate_portfolio_beta(weights, asset_returns_matrix, benchmark_returns)

        # 2. 體制自適應避險比率 h
        h_ratio, alerts = cls.compute_dynamic_hedge_ratio(
            regime_str=regime_str,
            benchmark_closes=benchmark_closes,
            foreign_tx_net_oi=foreign_tx_net_oi,
            pc_ratio=pc_ratio
        )

        # 3. 避險名義金額: V_hedge = Capital * port_beta * h
        # 這裡的邏輯是: 組合對大盤的有效曝險為 Capital * port_beta，乘以對沖係數 h
        target_hedge_notional = portfolio_capital * port_beta * h_ratio
        post_hedge_beta = round(port_beta * (1.0 - h_ratio), 3)
        is_active = (h_ratio > 0.05 and target_hedge_notional > 1000.0)

        taifex_res = None
        crypto_res = None

        if market == 'TW_STOCK':
            txf_price = cls._resolve_txf_price(txf_price)
            taifex_res = cls.size_taifex_overlay(target_hedge_notional, txf_price=txf_price)
            verdict = (
                f"組合 Beta={port_beta:.2f} -> 體制建議避險 {h_ratio*100:.0f}% -> "
                f"避險後淨 Beta 降至 {post_hedge_beta:.2f} "
                f"(建議對沖: 大台{taifex_res.txf_contracts}口 + 小台{taifex_res.mtx_contracts}口)"
            )
        else:
            crypto_res = cls.size_crypto_overlay(target_hedge_notional, btc_price=btc_price)
            verdict = (
                f"加密組合 Beta={port_beta:.2f} -> 建議避險 {h_ratio*100:.0f}% -> "
                f"避險後淨 Beta 降至 {post_hedge_beta:.2f} (建議空 BTC {crypto_res.btc_short_qty} 枚)"
            )

        return MacroHedgingCard(
            market=market,
            portfolio_capital=round(portfolio_capital, 2),
            portfolio_gross_beta=port_beta,
            market_regime=regime_str,
            recommended_hedge_ratio=h_ratio,
            target_hedge_notional=round(target_hedge_notional, 2),
            post_hedge_net_beta=post_hedge_beta,
            is_hedging_active=is_active,
            taifex_overlay=taifex_res,
            crypto_overlay=crypto_res,
            macro_alerts=alerts,
            verdict=verdict
        )
