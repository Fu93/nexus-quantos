"""Read a single dated TXO expiry and estimate short-only index hedge scenarios."""
import logging
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.db_helper import db_session
from core.market_beta import finite
from core.option_chain import Chain, OptionDataError, RATE, load_chain
from core.options_greeks_engine import OptionsGreeksEngine
from core.paths import DATA_DIR

logger = logging.getLogger("derivatives_engine")
BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = DATA_DIR / "institutional.db"


def _std_norm_cdf(x: float) -> float:
    return .5 * math.erfc(-x / math.sqrt(2.))


def _bs_price(spot: float, strike: float, tte: float, vol: float, r: float, is_call: bool) -> float:
    """Zero-dividend European premium. Use discounted forward as spot for Black-76."""
    if (not all(finite(x) for x in (spot, strike, tte, vol, r)) or min(spot, strike) <= 0 or
            tte < 0 or vol < 0 or type(is_call) is not bool):
        raise OptionDataError("INVALID_OPTION_INPUT")
    discounted = strike * math.exp(-r * tte)
    sign = 1 if is_call else -1
    if not tte or not vol:
        return max(0., sign * (spot - discounted))
    sigma = vol * math.sqrt(tte)
    d1 = (math.log(spot / strike) + r * tte) / sigma + sigma / 2.
    d2 = d1 - sigma
    return sign * (spot * _std_norm_cdf(sign * d1) - discounted * _std_norm_cdf(sign * d2))


def bs_implied_vol(spot, strike, tte, market_price, r=RATE, is_call=True) -> float:
    """Invert only a strictly interior premium. Never report a bracket endpoint as a fit."""
    if (not all(finite(v) for v in (spot, strike, tte, market_price, r)) or
            min(spot, strike, tte, market_price) <= 0 or abs(r * tte) > 100 or type(is_call) is not bool):
        raise OptionDataError("INVALID_OPTION_INPUT")
    discounted = strike * math.exp(-r * tte)
    intrinsic = max(0., spot - discounted if is_call else discounted - spot)
    if not intrinsic < market_price < (spot if is_call else discounted):
        raise OptionDataError("PREMIUM_OUTSIDE_BOUNDS")
    lo, hi = 0., 1.
    while _bs_price(spot, strike, tte, hi, r, is_call) < market_price:
        hi *= 2
        if hi > 128:
            raise OptionDataError("IV_NOT_BRACKETED")
    for _ in range(80):
        mid = (lo + hi) / 2
        price = _bs_price(spot, strike, tte, mid, r, is_call)
        if abs(price - market_price) <= min(1e-8, market_price * 1e-9):
            return mid
        if price < market_price:
            lo = mid
        else:
            hi = mid
    raise OptionDataError("IV_NOT_CONVERGED")


def _vol(chain, quote):
    if chain.forward is None or quote.settlement is None:
        return None
    prepaid = chain.forward * math.exp(-chain.rate * chain.tau)
    try:
        return bs_implied_vol(prepaid, quote.strike, chain.tau, quote.settlement, chain.rate, quote.side == "Call")
    except OptionDataError:
        return None


def observed_iv_rows(chain: Chain, num_strikes: int) -> list[dict]:
    """Use traded, out-of-the-money settlement premiums from one expiry around the forward."""
    if type(num_strikes) is not int or not 5 <= num_strikes <= 201:
        raise OptionDataError("INVALID_STRIKE_COUNT")
    if chain.forward is None:
        raise OptionDataError("NO_VERIFIED_FORWARD")
    rows = []
    for k in sorted(chain.quotes, key=lambda k: (abs(k - chain.forward), k)):
        side = "Call" if k >= chain.forward else "Put"
        quote = chain.quotes[k][side]
        iv = _vol(chain, quote) if quote.volume else None
        if iv is not None:
            rows.append({"strike": k, "side": side, "settlement": quote.settlement, "iv": iv})
        if len(rows) == num_strikes:
            break
    puts = sum(row["side"] == "Put" for row in rows)
    if len(rows) < 5 or min(puts, len(rows) - puts) < 2:
        raise OptionDataError("INSUFFICIENT_OTM_QUOTES")
    return sorted(rows, key=lambda r: r["strike"])


@dataclass
class OptionStrikeLevel:
    strike: float
    call_oi: Optional[int]
    call_vol: int
    call_iv_pct: Optional[float]
    call_delta: Optional[float]
    call_gamma: Optional[float]
    call_theta: Optional[float]
    put_oi: Optional[int]
    put_vol: int
    put_iv_pct: Optional[float]
    put_delta: Optional[float]
    put_gamma: Optional[float]
    put_theta: Optional[float]
    total_loss_pain: Optional[float]
    call_settlement: Optional[float]
    put_settlement: Optional[float]
    is_max_pain: bool = False
    is_call_wall: bool = False
    is_put_wall: bool = False

    def to_dict(self):
        return asdict(self)


@dataclass
class DerivativesSurfaceResult:
    spot_index: Optional[float]
    expiry_date: str
    days_to_expiry: int
    max_pain_strike: Optional[float]
    min_pain_value_twd: Optional[float]
    call_wall_strike: Optional[float]
    call_wall_oi: Optional[int]
    put_wall_strike: Optional[float]
    put_wall_oi: Optional[int]
    total_call_oi: Optional[int]
    total_put_oi: Optional[int]
    pc_ratio_oi: Optional[float]
    pc_ratio_volume: Optional[float]
    market_maker_bias: str
    strikes: List[OptionStrikeLevel]
    narrative: str
    metadata: dict

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data.update(data.pop("metadata"))
        return data


class DerivativesEngine:
    """
    機構級台指選擇權 (TXO) 與期貨衍生品量化引擎。
    """
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = Path(db_path) if db_path else DB_PATH

    def get_latest_index_price(self) -> float:
        """動態讀取加權指數收盤價 (優先讀取即時大盤、K 線、CSV 或資料庫真實行情)"""
        try:
            from core.realtime_twse import get_realtime_index
            rt = get_realtime_index(include_ohlc=False)
            if rt and rt.get("index") and float(rt["index"]) > 1000.0:
                return float(rt["index"])
        except Exception:
            pass

        try:
            from core.data_provider import UnifiedDataProvider
            kline = UnifiedDataProvider.get_kline('^TWII')
            if kline and kline.closes and float(kline.closes[-1]) > 1000.0:
                return float(kline.closes[-1])
        except Exception:
            pass

        # Real price from price_cache/TAIEX.csv
        taiex_file = BASE_DIR / "price_cache" / "TAIEX.csv"
        if taiex_file.exists():
            try:
                import pandas as pd
                df = pd.read_csv(taiex_file)
                if not df.empty and "close" in df.columns:
                    val = float(df.iloc[-1]["close"])
                    if val > 1000.0:
                        return val
            except Exception:
                pass

        if self.db_path.exists():
            try:
                with db_session(str(self.db_path)) as conn:
                    r = conn.execute("SELECT close FROM daily_quotes WHERE code = '^TWII' ORDER BY date DESC LIMIT 1").fetchone()
                    if r and r[0] and float(r[0]) > 1000.0:
                        return float(r[0])
            except Exception:
                pass

        raise RuntimeError("加權指數真實行情不可用 (即時大盤、UnifiedDataProvider、TAIEX.csv 皆查無數據)")

    def get_latest_taifex_macro(self) -> Dict[str, Any]:
        """從 institutional.db 取得最新 TAIFEX 數據，嚴禁偽造未平倉數字。

        2026-10-18: 改為共用 core.taifex_macro_engine 的驗證。舊碼自己查表，
        futures timeout 留下的 long/short OI=0 列會被當成有效數據回傳；
        現在同一列會被判為不可用，回傳 DATA_UNAVAILABLE 讓風控降級。
        """
        try:
            from core.taifex_macro_engine import get_latest_taifex_macro as _get_latest
            macro = _get_latest(str(self.db_path))
            if isinstance(macro, dict):
                return macro
        except Exception as e:
            logger.error(f"[DerivativesEngine] 讀取期交所數據失敗: {e}")

        return {
            "date": "N/A",
            "foreign_tx_net_oi": None,
            "foreign_tx_daily_diff": None,
            "foreign_tx_net_volume": None,
            "itrust_tx_net_oi": None,
            "dealer_tx_net_oi": None,
            "pc_ratio": None,
            "put_oi": None,
            "call_oi": None,
            "macro_bias": "DATA_UNAVAILABLE",
            "macro_risk_multiplier": None
        }

    @staticmethod
    def calculate_max_pain(strikes, call_ois, put_ois, point_multiplier=50.):
        """Evaluate all listed strikes in one pass after sorting, with OI in contracts."""
        if (not strikes or len(strikes) != len(call_ois) or len(strikes) != len(put_ois) or
                not finite(point_multiplier) or point_multiplier <= 0 or
                any(not finite(k) or k <= 0 for k in strikes) or
                any(type(n) is not int or n < 0 for n in [*call_ois, *put_ois]) or
                not sum(call_ois) or not sum(put_ois) or len(set(strikes)) != len(strikes)):
            raise OptionDataError("INCOMPLETE_OPEN_INTEREST")
        previous = min(strikes)
        loss = math.fsum((k - previous) * n for k, n in zip(strikes, put_ois, strict=True))
        slope = -sum(put_ois)
        losses = [0.] * len(strikes)
        for i in sorted(range(len(strikes)), key=strikes.__getitem__):
            k = strikes[i]
            loss += (k - previous) * slope
            losses[i] = round(loss * point_multiplier, 2)
            slope += call_ois[i] + put_ois[i]
            previous = k
        best = min(range(len(strikes)), key=lambda i: (losses[i], strikes[i]))
        return strikes[best], losses[best], losses

    def build_options_surface(
        self, spot_override=None, days_to_expiry=None, as_of_date=None, *, expiry=None,
    ) -> DerivativesSurfaceResult:
        """Statistics and payouts cover the entire expiry, independent of the visible ladder."""
        chain = load_chain(self.db_path, as_of=as_of_date, days=days_to_expiry,
                           expiry=expiry, spot=spot_override)
        strikes = sorted(chain.quotes)
        calls = [chain.quotes[k]["Call"] for k in strikes]
        puts = [chain.quotes[k]["Put"] for k in strikes]

        def side(rows):
            if any(q.oi is None for q in rows):
                return None, None, None
            total = sum(q.oi for q in rows)
            wall = max(rows, key=lambda q: q.oi)
            return (total, wall.strike, wall.oi) if total else (0, None, None)

        call_total, call_wall, call_peak = side(calls)
        put_total, put_wall, put_peak = side(puts)
        call_volume, put_volume = sum(q.volume for q in calls), sum(q.volume for q in puts)
        oi_ready = bool(call_total and put_total)
        oi_ratio = round(100 * put_total / call_total, 2) if oi_ready else None
        volume_ratio = round(100 * put_volume / call_volume, 2) if call_volume else None
        if oi_ready:
            best, minimum, payouts = self.calculate_max_pain(
                strikes, [q.oi for q in calls], [q.oi for q in puts],
            )
        else:
            best, minimum, payouts = None, None, [None] * len(strikes)

        def metrics(q):
            vol = _vol(chain, q)
            if vol is None:
                return None, None, None, None
            g = OptionsGreeksEngine.calculate_greeks(chain.forward, q.strike, chain.tau, vol, rate=chain.rate)
            delta, theta = (g.call_delta, g.call_theta) if q.side == "Call" else (g.put_delta, g.put_theta)
            return round(100 * vol, 4), delta, g.gamma, theta

        ladder = []
        for call, put, payout in zip(calls, puts, payouts, strict=True):
            ladder.append(OptionStrikeLevel(
                call.strike, call.oi, call.volume, *metrics(call), put.oi, put.volume, *metrics(put),
                payout, call.settlement, put.settlement, is_max_pain=oi_ready and payout == minimum,
                is_call_wall=call_peak is not None and call.oi == call_peak,
                is_put_wall=put_peak is not None and put.oi == put_peak,
            ))
        narrative = f"{chain.day} · {chain.code} · {len(strikes)} 個履約價。"
        if oi_ready:
            narrative += f"總賠付最低的履約價為 {best:,.0f} 點，賣權與買權未平倉量比為 {oi_ratio:.2f}%。"
        else:
            narrative += "未平倉資料不完整，暫無最低總賠付價。"
        return DerivativesSurfaceResult(
            spot_index=chain.spot, expiry_date=chain.expiry, days_to_expiry=chain.days,
            max_pain_strike=best, min_pain_value_twd=minimum, call_wall_strike=call_wall,
            call_wall_oi=call_peak, put_wall_strike=put_wall, put_wall_oi=put_peak,
            total_call_oi=call_total, total_put_oi=put_total, pc_ratio_oi=oi_ratio,
            pc_ratio_volume=volume_ratio, market_maker_bias="NOT_INFERRED", strikes=ladder,
            narrative=narrative, metadata={
                **chain.metadata(), "oi_complete": oi_ready, "contract_multiplier_twd": 50,
                "total_call_volume": call_volume, "total_put_volume": put_volume,
                "min_payout_strikes": [r.strike for r in ladder if r.is_max_pain],
            },
        )

    def get_empirical_options_iv_slice(self, forward=None, tau=None, num_strikes=15, as_of_date=None,
                                       *, expiry=None, rate=RATE) -> Tuple[List[float], List[float]]:
        chain = load_chain(self.db_path, as_of=as_of_date, expiry=expiry, forward=forward, tau=tau, rate=rate)
        data = observed_iv_rows(chain, num_strikes)
        return [q["strike"] for q in data], [q["iv"] for q in data]

    def calculate_macro_hedge_plan(
        self,
        portfolio_capital: Optional[float] = None,
        portfolio_beta: Optional[float] = None,
        regime: Optional[str] = None
    ) -> Dict[str, Any]:
        """Estimate integer contracts against the TAIEX close and same-day TAIFEX data."""
        import sqlite3

        from core.macro_hedging_engine import HedgeInputUnavailable, MacroHedgingEngine
        from core.market_beta import finite
        from core.risk_inputs import dated_index_close
        from core.taifex_macro_engine import get_latest_taifex_macro

        if portfolio_capital is None or portfolio_beta is None:
            raise HedgeInputUnavailable("MISSING_HEDGE_INPUTS")
        if not finite(portfolio_capital) or portfolio_capital <= 0 or not finite(portfolio_beta):
            raise HedgeInputUnavailable("INVALID_HEDGE_INPUTS")
        try:
            day, points = dated_index_close()
        except (ValueError, OSError, TypeError, RuntimeError) as exc:
            raise HedgeInputUnavailable("MISSING_INDEX_CLOSE") from exc
        try:
            macro = get_latest_taifex_macro(str(self.db_path), target_date=day)
        except (ValueError, OSError, TypeError, sqlite3.Error) as exc:
            raise HedgeInputUnavailable("INVALID_TAIFEX_MACRO") from exc
        if not macro or macro.get("date") != day:
            raise HedgeInputUnavailable("MISSING_SAME_DAY_TAIFEX", day)
        foreign, pc = macro.get("foreign_tx_net_oi"), macro.get("pc_ratio")
        if foreign is None or pc is None:
            raise HedgeInputUnavailable("INCOMPLETE_TAIFEX_MACRO")
        active = macro.get("macro_bias") if regime is None else regime
        card = MacroHedgingEngine.scenario_from_beta(
            "TW_STOCK", portfolio_capital, portfolio_beta, active,
            txf_price=points, foreign_tx_net_oi=foreign, pc_ratio=pc,
        )
        overlay = card.taifex_overlay
        return {
            "status": "success", "scenario_only": True, "market": "TW_DERIVATIVES",
            "as_of": day, "macro_date": macro["date"], "price_source": "TAIEX_CLOSE_PROXY",
            "index_close": points, "portfolio_capital": card.portfolio_capital,
            "portfolio_beta": portfolio_beta, "recommended_hedge_ratio": card.recommended_hedge_ratio,
            "target_hedge_notional": card.target_hedge_notional,
            "effective_hedge_notional": overlay.effective_hedge_notional,
            "residual_unhedged_notional": overlay.residual_unhedged_notional,
            "hedge_coverage_pct": overlay.hedge_coverage_pct,
            "txf_contracts": overlay.txf_contracts, "mtx_contracts": overlay.mtx_contracts,
            "txf_price": points,  # Compatibility alias for clients aware of the index proxy.
            "est_margin_required": overlay.est_margin_required, "margin_source": "PAPER_ASSUMPTIONS",
            "post_hedge_net_beta": card.post_hedge_net_beta, "is_hedging_active": card.is_hedging_active,
            "regime": active, "regime_source": "SUPPLIED" if regime is not None else "TAIFEX_MACRO",
            "foreign_tx_net_oi": foreign, "pc_ratio": pc, "macro_alerts": card.macro_alerts,
            "action_plan": f"歷史試算使用 {day} 加權指數收盤點數替代期貨報價。" + card.verdict,
        }
