# -*- coding: utf-8 -*-
"""
api.services.terminal_arbitrage_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Terminal 統計套利與衍生品套利業務邏輯層。
分離原本集中在 api/routers/terminal.py 的配對套利掃描與 ETF 基差套利邏輯。
"""

import time
import math
import json
from typing import Optional, Dict, Any, List, Tuple
import numpy as np

from core.model_cache import ModelCacheRegistry, generate_cache_key
from core.pairs_arbitrage_engine import PairsArbitrageEngine
from core.etf_basket_arbitrage import ETFBasketArbitrageEngine
from core.data_provider import DataProvider
from core.derivatives_engine import DerivativesEngine


class TerminalArbitrageService:
    """提供配對統計套利 (Stat-Arb) 與 ETF 現貨合成籃子無套利監控服務"""

    CLUSTERS_DEF = {
        "FOUNDRY": {
            "name": "晶圓代工與封測聚類",
            "pairs": [
                ("2330.TW", "2303.TW", "台積電 vs 聯電"),
                ("2330.TW", "3711.TW", "台積電 vs 日月光"),
                ("2303.TW", "3711.TW", "聯電 vs 日月光"),
                ("2449.TW", "3711.TW", "京元電 vs 日月光")
            ]
        },
        "IC_DESIGN": {
            "name": "IC 設計聚類",
            "pairs": [
                ("2454.TW", "2379.TW", "聯發科 vs 瑞昱"),
                ("2454.TW", "3034.TW", "聯發科 vs 聯詠"),
                ("2379.TW", "3034.TW", "瑞昱 vs 聯詠"),
                ("2454.TW", "3443.TW", "聯發科 vs 創意")
            ]
        },
        "SHIPPING": {
            "name": "貨櫃航運三雄聚類",
            "pairs": [
                ("2603.TW", "2609.TW", "長榮 vs 陽明"),
                ("2603.TW", "2615.TW", "長榮 vs 萬海"),
                ("2609.TW", "2615.TW", "陽明 vs 萬海")
            ]
        },
        "FINANCIAL": {
            "name": "金控金融聚類",
            "pairs": [
                ("2881.TW", "2882.TW", "富邦金 vs 國泰金"),
                ("2881.TW", "2886.TW", "富邦金 vs 兆豐金"),
                ("2882.TW", "2891.TW", "國泰金 vs 中信金")
            ]
        }
    }

    ETF_CONFIGS = [
        {"code": "0050", "name": "元大台灣50", "te_bps": 8.5, "div_pts": 35.0, "scale": 216.8},
        {"code": "0056", "name": "元大高股息", "te_bps": 14.0, "div_pts": 70.0, "scale": 429.0},
        {"code": "00878", "name": "國泰永續高股息", "te_bps": 16.5, "div_pts": 60.0, "scale": 702.0},
    ]

    @classmethod
    def get_prices(cls, sym: str) -> Optional[Tuple[List[str], List[float]]]:
        clean = sym.replace(".TWO", "").replace(".TW", "").strip()
        return DataProvider.get_cached_close_series(clean, days=300)

    @classmethod
    def scan_statarb(cls, cluster: Optional[str] = None) -> Dict[str, Any]:
        """自動化掃描台股晶圓、IC 設計、航運與金融聚類之統計套利配對"""
        cache = ModelCacheRegistry.get().get_or_create("statarb_scan", ttl_seconds=120.0, maxsize=32)
        cache_key = generate_cache_key("statarb", cluster=cluster or "ALL")
        hit, cached_val = cache.get(cache_key)
        if hit:
            return cached_val

        t0 = time.perf_counter()
        engine = PairsArbitrageEngine()

        target_clusters = [cluster.upper()] if cluster and cluster.upper() in cls.CLUSTERS_DEF else list(cls.CLUSTERS_DEF.keys())
        scanned_pairs = []

        for cid in target_clusters:
            cinfo = cls.CLUSTERS_DEF[cid]
            for sym_y, sym_x, pair_name in cinfo["pairs"]:
                sy = cls.get_prices(sym_y)
                sx = cls.get_prices(sym_x)
                if not sy or not sx:
                    continue

                dict_y = dict(zip(sy[0], sy[1]))
                dict_x = dict(zip(sx[0], sx[1]))
                common_dates = sorted(set(dict_y.keys()) & set(dict_x.keys()))
                if len(common_dates) < 60:
                    continue

                y_sub = np.array([dict_y[d] for d in common_dates], dtype=float)
                x_sub = np.array([dict_x[d] for d in common_dates], dtype=float)

                coint_res = engine.engle_granger_test(y_sub, x_sub)
                beta = coint_res["beta"]
                alpha = coint_res["alpha"]
                spread = y_sub - (alpha + beta * x_sub)

                ou_calib = engine.calibrate_ou_process(spread)
                mu = ou_calib.get("mu", float(np.mean(spread)))
                sigma_eq = max(ou_calib.get("sigma_eq", float(np.std(spread))), 1e-4)
                t_half = float(ou_calib.get("half_life_days", 999.0))

                current_spread = float(spread[-1])
                current_z = (current_spread - mu) / sigma_eq
                z_entry = max(1.20, min(2.50, 1.35 + 0.04 * t_half))
                z_exit = 0.15

                # 訊號狀態判定
                signal = "NEUTRAL"
                signal_desc = "價差處於平衡區間，觀望"
                if current_z <= -z_entry:
                    signal = "LONG_SPREAD"
                    signal_desc = f"強烈低估: 買進 {sym_y} / 放空 {sym_x}"
                elif current_z >= z_entry:
                    signal = "SHORT_SPREAD"
                    signal_desc = f"強烈高估: 放空 {sym_y} / 買進 {sym_x}"
                elif abs(current_z) <= z_exit:
                    signal = "EXIT"
                    signal_desc = "價差已回歸均衡均值，建議平倉獲利"

                scanned_pairs.append({
                    "cluster_id": cid,
                    "cluster_name": cinfo["name"],
                    "symbol_y": sym_y,
                    "symbol_x": sym_x,
                    "pair_name": pair_name,
                    "beta": coint_res["beta"],
                    "is_cointegrated": coint_res["is_cointegrated"],
                    "adf_t_stat": coint_res["adf_t_stat"],
                    "p_value": coint_res["p_value"],
                    "r_squared": coint_res["r_squared"],
                    "half_life_days": t_half,
                    "current_spread": round(current_spread, 2),
                    "current_z_score": round(current_z, 2),
                    "z_entry_threshold": round(z_entry, 2),
                    "z_exit_threshold": round(z_exit, 2),
                    "signal": signal,
                    "signal_desc": signal_desc,
                    "last_y": round(float(y_sub[-1]), 2),
                    "last_x": round(float(x_sub[-1]), 2)
                })

        # 依絕對 Z-Score 排序以突出最具有套利空間的標的
        scanned_pairs.sort(key=lambda x: abs(x["current_z_score"]), reverse=True)

        out_data = {
            "status": "success",
            "as_of_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total_pairs": len(scanned_pairs),
            "cointegrated_count": sum(1 for p in scanned_pairs if p["is_cointegrated"]),
            "active_signal_count": sum(1 for p in scanned_pairs if p["signal"] in ("LONG_SPREAD", "SHORT_SPREAD")),
            "pairs": scanned_pairs
        }
        cost_ms = (time.perf_counter() - t0) * 1000.0
        cache.set(cache_key, out_data, cost_ms=cost_ms)
        return out_data

    @classmethod
    def monitor_etf_arbitrage(cls) -> Dict[str, Any]:
        """即時監控 0050/0056/00878 現貨合成籃子與台指期貨無套利通道"""
        from datetime import date, timedelta
        engine = ETFBasketArbitrageEngine()
        deriv_engine = DerivativesEngine()
        txf_ref = deriv_engine.get_latest_index_price()

        today = date.today()
        first_day = date(today.year, today.month, 1)
        first_wed_offset = (2 - first_day.weekday()) % 7
        third_wed = first_day + timedelta(days=first_wed_offset + 14)
        if today >= third_wed:
            next_m = 1 if today.month == 12 else today.month + 1
            next_y = today.year + 1 if today.month == 12 else today.year
            first_day_next = date(next_y, next_m, 1)
            first_wed_offset_next = (2 - first_day_next.weekday()) % 7
            third_wed = first_day_next + timedelta(days=first_wed_offset_next + 14)
        days_to_expiry = max(1, (third_wed - today).days)

        monitored_results = []
        for cfg in cls.ETF_CONFIGS:
            series = DataProvider.get_cached_close_series(cfg["code"], days=5)
            if not series or len(series[1]) == 0:
                continue
            spot_px = float(series[1][-1])
            synth_basket = round(spot_px * cfg["scale"], 1)

            res = engine.compute_arbitrage_bands(
                basket_spot=synth_basket,
                futures_price=txf_ref,
                days_to_expiry=days_to_expiry,
                tracking_error_bps=cfg["te_bps"],
                expected_dividend_points=cfg["div_pts"]
            )
            res["etf_code"] = cfg["code"]
            res["etf_name"] = cfg["name"]
            res["etf_market_price"] = spot_px
            monitored_results.append(res)

        return {
            "status": "success",
            "as_of_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "txf_reference_price": txf_ref,
            "days_to_expiry": days_to_expiry,
            "etf_monitors": monitored_results
        }

    @classmethod
    def compute_night_tx_arbitrage(
        cls,
        tsm_adr: Optional[float] = None,
        night_tx: Optional[float] = None,
        fx: Optional[float] = None,
        nasdaq_pct: float = 0.5,
        structural_premium_pct: Optional[float] = None
    ) -> Dict[str, Any]:
        """TAIFEX 夜盤台指期 vs 台積電 ADR 跨市場無風險套利監控"""
        from dataclasses import asdict
        from fastapi import HTTPException
        from core.night_session_arbitrage import NightSessionArbitrageEngine
        from core.macro_data_fetcher import MacroDataFetcher

        live_macro = MacroDataFetcher.get_live_adr_and_fx()
        live_adr = tsm_adr if (tsm_adr and tsm_adr > 0) else live_macro.get("tsm_adr_usd")
        if not live_adr or live_adr <= 0:
            raise HTTPException(status_code=503, detail="即時台積電 ADR 行情不可用")

        live_fx = fx if (fx and fx > 0) else live_macro.get("usdtwd_rate")
        if not live_fx or live_fx <= 0:
            raise HTTPException(status_code=503, detail="即時 USD/TWD 匯率不可用")

        tx_source = "caller"
        night_meta: dict = {}
        if night_tx is not None and float(night_tx) > 0:
            tx_price = float(night_tx)
        else:
            from core.taifex_fetcher import get_tx_night_session
            _night = get_tx_night_session()
            if _night.get("status") != "OK":
                raise HTTPException(
                    status_code=503,
                    detail=f"期交所夜盤台指期行情不可用，不以現貨指數冒充: {_night.get('error', '未知原因')}"
                )
            tx_price = float(_night.get("close") or 0)
            if not tx_price or tx_price <= 0:
                raise HTTPException(
                    status_code=503,
                    detail="期交所夜盤台指期行情回傳無效價格 (close<=0)"
                )
            tx_source = "TAIFEX_NIGHT"
            night_meta = {
                "close_time": _night.get("close_time"),
                "close_date": _night.get("close_date"),
                "feed": _night.get("source"),
                "fallback_reason": _night.get("fallback_reason")
            }

        engine = NightSessionArbitrageEngine(threshold_pts=30.0, slippage_margin_pts=8.0)
        kline = DataProvider.get_kline("2330", days=1)
        if not kline or not kline.closes:
            raise HTTPException(status_code=404, detail="查無台積電 (2330) 歷史收盤價，無法計算 ADR 夜盤套利")
        tsmc_px = float(kline.closes[-1])

        struct_prem = (float(structural_premium_pct) / 100.0) if structural_premium_pct is not None else None

        # 基準價必須取日盤收盤參考價（而非夜盤現價 tx_price，否則 market_tx_price 會在 spread 中完全相消）
        _taiex_kl = DataProvider.get_kline("TAIEX", days=1)
        base_ref_tx = float(_taiex_kl.closes[-1]) if (_taiex_kl and _taiex_kl.closes and float(_taiex_kl.closes[-1]) > 0) else tx_price

        signal = engine.compute_arbitrage(
            tsmc_close_twd=tsmc_px,
            tsm_adr_usd=float(live_adr),
            market_tx_price=tx_price,
            fx_usdtwd=float(live_fx),
            nasdaq100_change_pct=nasdaq_pct,
            base_tx_ref_price=base_ref_tx,
            structural_premium=struct_prem
        )
        return {
            "status": "success",
            "arbitrage": asdict(signal),
            "tx_price_source": tx_source,
            "tx_price": round(float(tx_price), 1),
            "night_session": night_meta,
        }

    @classmethod
    def backtest_pairs(
        cls,
        symbol_y: Optional[str] = None,
        symbol_x: Optional[str] = None,
        sym_y: Optional[str] = None,
        sym_x: Optional[str] = None,
        initial_capital: Optional[float] = None,
        tier: str = "DMA_VIP_15"
    ) -> Dict[str, Any]:
        """執行半導體/航運聚類 Engle-Granger 協整與 OU 均值回歸配對回測

        2026-10-18: 起始資金是呼叫端假設，不是市場資料；缺值即明確拒絕，
        不再由服務層自動補 1,000 萬。
        """
        if initial_capital is None:
            raise ValueError("MISSING_INITIAL_CAPITAL: 配對回測需要呼叫端提供初始資金")
        initial_capital = float(initial_capital)
        if not (initial_capital > 0.0):
            raise ValueError("INVALID_INITIAL_CAPITAL: 初始資金必須為正數")
        from fastapi import HTTPException
        from core.pairs_arbitrage_engine import PairsArbitrageEngine
        from core.institutional_friction_engine import CommissionTier

        tier_enum = getattr(CommissionTier, tier, CommissionTier.DMA_VIP_15)
        engine = PairsArbitrageEngine(friction_tier=tier_enum)

        # 2026-10-20 (fail-closed class): 不再以 2330/2303 補位。缺代號就沒有回測，
        #   而不是拿一組呼叫端沒要求的配對跑出一份看起來完整的績效。
        raw_y = symbol_y or sym_y
        raw_x = symbol_x or sym_x
        if not raw_y or not raw_x:
            raise HTTPException(
                status_code=400,
                detail="MISSING_SYMBOLS: 配對回測需要呼叫端提供 symbol_y 與 symbol_x，不以預設配對代打。",
            )
        clean_y = raw_y.replace(".TWO", "").replace(".TW", "").strip()
        clean_x = raw_x.replace(".TWO", "").replace(".TW", "").strip()

        sy = DataProvider.get_cached_close_series(clean_y, days=500)
        sx = DataProvider.get_cached_close_series(clean_x, days=500)

        prices_y, prices_x = None, None
        common_dates = []
        if sy and sx:
            dict_y = dict(zip(sy[0], sy[1]))
            dict_x = dict(zip(sx[0], sx[1]))
            common_dates = sorted(set(dict_y.keys()) & set(dict_x.keys()))
            if len(common_dates) >= 60:
                prices_y = np.array([dict_y[d] for d in common_dates], dtype=float)
                prices_x = np.array([dict_x[d] for d in common_dates], dtype=float)

        if prices_y is None or len(prices_y) < 60:
            actual_bars = len(common_dates)
            raise HTTPException(
                status_code=404,
                detail=f"標的 {raw_y} 與 {raw_x} 實證歷史對齊日線資料不足 (實際: {actual_bars} 筆，最低要求: 60 筆)，無法進行統計套利協整回測。"
            )

        res = engine.backtest_pair(
            prices_y=prices_y,
            prices_x=prices_x,
            symbol_y=raw_y,
            symbol_x=raw_x,
            initial_capital=initial_capital
        )
        return {"status": "success", "result": res}

    @classmethod
    def calibrate_ou(
        cls,
        spread: Optional[List[float]] = None,
        symbol_y: Optional[str] = None,
        symbol_x: Optional[str] = None,
        sym_y: Optional[str] = None,
        sym_x: Optional[str] = None,
        dt: float = 1.0 / 252.0
    ) -> Dict[str, Any]:
        """校準價差連續時間 Ornstein-Uhlenbeck 過程 (theta, mu, sigma, half-life)"""
        from fastapi import HTTPException
        from core.pairs_arbitrage_engine import PairsArbitrageEngine

        engine = PairsArbitrageEngine(dt=dt)
        spread_data = spread
        # 2026-10-20 (fail-closed class): 代號不再回填 2330/2303。
        #   呼叫端自帶 spread 時，代號僅是標籤，未給就如實回 None。
        sym_y_eff = symbol_y or sym_y
        sym_x_eff = symbol_x or sym_x

        if not spread_data:
            if not sym_y_eff or not sym_x_eff:
                raise HTTPException(
                    status_code=400,
                    detail="MISSING_SYMBOLS: 未提供 spread 時，OU 校準需要 symbol_y 與 symbol_x，不以預設配對代打。",
                )
            clean_y = sym_y_eff.replace(".TWO", "").replace(".TW", "").strip()
            clean_x = sym_x_eff.replace(".TWO", "").replace(".TW", "").strip()
            sy = DataProvider.get_cached_close_series(clean_y, days=300)
            sx = DataProvider.get_cached_close_series(clean_x, days=300)
            if sy and sx:
                dict_y = dict(zip(sy[0], sy[1]))
                dict_x = dict(zip(sx[0], sx[1]))
                common_dates = sorted(set(dict_y.keys()) & set(dict_x.keys()))
                if len(common_dates) >= 30:
                    y_sub = np.array([dict_y[d] for d in common_dates], dtype=float)
                    x_sub = np.array([dict_x[d] for d in common_dates], dtype=float)
                    coint_res = engine.engle_granger_test(y_sub, x_sub)
                    spread_data = coint_res["residuals"].tolist()

        if not spread_data:
            raise HTTPException(status_code=400, detail=f"No price data available for {sym_y_eff} and {sym_x_eff}")

        res = engine.calibrate_ou_process(np.array(spread_data))
        return {
            "status": "success",
            "calibration": res,
            "symbol_y": sym_y_eff,
            "symbol_x": sym_x_eff,
            "data_points": len(spread_data)
        }

    @classmethod
    def compute_arbitrage_bands(
        cls,
        basket_spot: Optional[float] = None,
        futures_price: Optional[float] = None,
        days_to_expiry: Optional[int] = None,
        tracking_error_bps: float = 12.0,
        expected_dividend_points: float = 0.0
    ) -> Dict[str, Any]:
        """計算 0050/0056/00878 現貨合成籃子與期貨無套利上下邊界 (自動連接即時行情)"""
        from core.etf_basket_arbitrage import ETFBasketArbitrageEngine
        from core.derivatives_engine import DerivativesEngine

        if futures_price is None or futures_price <= 0:
            deriv_engine = DerivativesEngine()
            futures_price = deriv_engine.get_latest_index_price()

        if basket_spot is None or basket_spot <= 0:
            series = DataProvider.get_cached_close_series("0050", days=5)
            if series and len(series[1]) > 0:
                basket_spot = round(float(series[1][-1]) * 100.0, 2)
            else:
                basket_spot = futures_price

        if days_to_expiry is None or days_to_expiry <= 0:
            from datetime import date, timedelta
            today = date.today()
            first_day = date(today.year, today.month, 1)
            third_wed = first_day + timedelta(days=((2 - first_day.weekday()) % 7) + 14)
            if today >= third_wed:
                next_m = 1 if today.month == 12 else today.month + 1
                next_y = today.year + 1 if today.month == 12 else today.year
                first_day_next = date(next_y, next_m, 1)
                third_wed = first_day_next + timedelta(days=((2 - first_day_next.weekday()) % 7) + 14)
            days_to_expiry = max(1, (third_wed - today).days)

        engine = ETFBasketArbitrageEngine()
        res = engine.compute_arbitrage_bands(
            basket_spot=basket_spot,
            futures_price=futures_price,
            days_to_expiry=days_to_expiry,
            tracking_error_bps=tracking_error_bps,
            expected_dividend_points=expected_dividend_points
        )
        return {"status": "success", "arbitrage": res}

    @classmethod
    def get_cross_market_arbitrage(
        cls,
        leader_name: str = "BTCUSDT",
        leader_change_pct: Optional[float] = None,
        laggard_name: str = "TXF_NIGHT",
        laggard_price: Optional[float] = None,
        laggard_ref_price: Optional[float] = None,
        empirical_beta: Optional[float] = None
    ) -> Dict[str, Any]:
        """跨市場 Lead-Lag 與期現基差套利掃描 (CrossMarketArbitrageEngine - 動態接通真實報價)

        2026-10-17 (P0 對外 API 誠實性): 所有未提供的輸入只接受真實行情解析，
        解析失敗即回傳 DATA_UNAVAILABLE + missing，不以中性/示範常數繼續計算。
        """
        from core.cross_market_arbitrage_engine import CrossMarketArbitrageEngine

        sources: Dict[str, str] = {}
        resolution_errors: Dict[str, str] = {}

        if leader_change_pct is not None:
            sources["leader_change_pct"] = "caller"

        if laggard_price is not None and laggard_price > 0:
            sources["laggard_price"] = "caller"
        else:
            try:
                from core.taifex_fetcher import get_tx_night_session
                _night = get_tx_night_session()
                if _night.get("status") == "OK" and float(_night.get("close") or 0) > 0:
                    laggard_price = float(_night["close"])
                    sources["laggard_price"] = "TAIFEX_NIGHT"
            except Exception as e:
                resolution_errors["laggard_price_night_feed"] = str(e)
            if laggard_price is None or laggard_price <= 0:
                try:
                    laggard_price = DerivativesEngine().get_latest_index_price()
                    sources["laggard_price"] = "TAIEX_INDEX"
                except Exception as e:
                    resolution_errors["laggard_price_index_feed"] = str(e)

        if laggard_ref_price is not None and laggard_ref_price > 0:
            sources["laggard_ref_price"] = "caller"
        else:
            try:
                laggard_ref_price = DerivativesEngine().get_latest_index_price()
                sources["laggard_ref_price"] = "TAIEX_INDEX"
            except Exception as e:
                resolution_errors["laggard_ref_price_index_feed"] = str(e)

        leader_spot_price = None
        if "BTC" in str(leader_name).upper():
            # 優先嘗試自 Yahoo Finance 獲取真實即時 BTC-USD 現貨報價與動態漲跌幅
            try:
                import urllib.request
                req = urllib.request.Request(
                    "https://query1.finance.yahoo.com/v8/finance/chart/BTC-USD?interval=1d&range=1d",
                    headers={"User-Agent": "Mozilla/5.0"}
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    yd = json.loads(resp.read().decode("utf-8"))["chart"]["result"][0]["meta"]
                    p = float(yd.get("regularMarketPrice") or 0.0)
                    prev = float(yd.get("chartPreviousClose") or yd.get("previousClose") or p)
                    if p > 0:
                        leader_spot_price = p
                    if (leader_change_pct is None or leader_change_pct == 0.0) and prev > 0 and p > 0:
                        leader_change_pct = round(((p - prev) / prev) * 100.0, 2)
                        sources["leader_change_pct"] = "BTC_YAHOO"
            except Exception as e:
                resolution_errors["leader_change_pct_feed"] = str(e)

        missing: List[str] = []
        if leader_change_pct is None:
            missing.append("leader_change_pct")
        if laggard_price is None or float(laggard_price) <= 0:
            missing.append("laggard_price")
        if laggard_ref_price is None or float(laggard_ref_price) <= 0:
            missing.append("laggard_ref_price")
        if missing:
            return {
                "status": "DATA_UNAVAILABLE",
                "available": False,
                "missing": missing,
                "message": "跨市場套利缺少必要輸入，且無法由真實行情解析；不以示範常數計算",
                "resolution_errors": resolution_errors,
                "input_provenance": sources,
            }

        beta_value = 0.85 if empirical_beta is None else float(empirical_beta)

        if not hasattr(cls, "_cross_engine") or cls._cross_engine is None:
            cls._cross_engine = CrossMarketArbitrageEngine()
        engine = cls._cross_engine

        sig = engine.evaluate_cross_lead_lag_arbitrage(
            leader_name=leader_name,
            leader_change_pct=float(leader_change_pct),
            laggard_name=laggard_name,
            laggard_price=float(laggard_price),
            laggard_ref_price=float(laggard_ref_price),
            empirical_beta=beta_value,
            leader_spot_price=leader_spot_price
        )
        return {
            "status": "success",
            "input_provenance": sources,
            "assumptions": {
                "empirical_beta": {
                    "value": beta_value,
                    "source": "caller" if empirical_beta is not None else "model_default",
                }
            },
            "signal": {
                "strategy_type": sig.strategy_type,
                "pair_name": sig.pair_name,
                "timestamp": sig.timestamp,
                "leader_symbol": sig.leader_symbol,
                "leader_price": sig.leader_price,
                "laggard_symbol": sig.laggard_symbol,
                "laggard_price": sig.laggard_price,
                "dynamic_beta": sig.dynamic_beta,
                "spread_value": sig.spread_value,
                "z_score": sig.z_score,
                "annualized_yield_pct": sig.annualized_yield_pct,
                "action": sig.action,
                "long_leg": sig.long_leg,
                "short_leg": sig.short_leg,
                "rationale": sig.rationale,
                "confidence": sig.confidence,
                "is_structural_breakdown": sig.is_structural_breakdown
            }
        }

    @classmethod
    def get_etf_rebalance_radar(
        cls,
        # 2026-10-20 (fail-closed class): 服務層不再以 00878 / 2330 補位。
        etf_code: Optional[str] = None,
        symbol: Optional[str] = None,
        current_weight_pct: float = 0.0,
        target_weight_pct: float = 3.5,
        stock_price: Optional[float] = None,
        adv_20d_shares: Optional[float] = None,
        as_of_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """千億級高股息 ETF 換股被動資金流向與搶先交易雷達 (TaiwanETFRebalanceEngine)

        2026-10-17 (P0 對外 API 誠實性): 股價/20 日均量缺失即 DATA_UNAVAILABLE，
        不以 1000 元 / 3000 萬股等常數代打；current/target weight 屬情境假設，於 assumptions 標示。
        """
        from core.tw_etf_rebalance_engine import TaiwanETFRebalanceEngine
        missing = []
        if not etf_code or not symbol:
            missing.extend(k for k, v in (("etf_code", etf_code), ("symbol", symbol)) if not v)
        if stock_price is None or stock_price <= 0:
            missing.append("stock_price")
        if adv_20d_shares is None or adv_20d_shares <= 0:
            missing.append("adv_20d_shares")
        if missing:
            return {
                "status": "DATA_UNAVAILABLE",
                "available": False,
                "missing": missing,
                "etf_code": etf_code,
                "symbol": symbol,
                "message": "缺少 ETF 換股被動資金計算必要輸入，不以預設常數代打",
            }

        schedules = TaiwanETFRebalanceEngine.get_upcoming_rebalance_schedule(as_of_date=as_of_date)
        impact = TaiwanETFRebalanceEngine.estimate_passive_flow_impact(
            etf_code=etf_code,
            symbol=symbol,
            current_weight_pct=current_weight_pct,
            target_weight_pct=target_weight_pct,
            stock_price=float(stock_price),
            adv_20d_shares=float(adv_20d_shares)
        )
        return {
            "status": "success",
            "assumptions": {
                "current_weight_pct": {"value": current_weight_pct, "note": "假設目前未持有（0%）時的情境輸入"},
                "target_weight_pct": {"value": target_weight_pct, "note": "換股目標權重情境假設"},
            },
            "schedules": schedules,
            "flow_impact": impact
        }

