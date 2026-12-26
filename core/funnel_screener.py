# -*- coding: utf-8 -*-
"""
core/funnel_screener.py
機構級全市場漏斗式篩選引擎 (Institutional Funnel Screener)

理念: 
拒絕人為憑空預設 50 或 100 檔股票池。
從全台股上市櫃 1,927 檔普通股出發，經由客觀的四階段量化漏斗層層過濾：
  Tier 1: 全市場海選 (1,927 檔上市櫃公司，全景官方即時快照，<2s)
  Tier 2: 流動性與償債能力硬性濾網 (收斂至 350~500 檔機構級安全投資池)
  Tier 3: 核心 Alpha 動能與量價觸發 (精鍊至 30~50 檔爆發動能候選)
  Tier 4: UnifiedAssetEngine 深度微觀鑽探 (收斂至 3~8 檔具備高 RR 與明確進場區之最終名單)
"""

import os
import sys
import time
import json
import csv
import io
import logging
import math
import ssl
import urllib.request
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field
from concurrent.futures import ThreadPoolExecutor, as_completed

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass  # stdout reconfigure 非關鍵 (僅 Windows 終端編碼)

from .signals import DecisionCard, MarketType, MarketRegime, SignalDirection
from .unified_engine import UnifiedAssetEngine
from .macro_params import RISK_FREE_RATE
from core.db_helper import db_session

# 2026-10-18 (静默失敗可観測化): 模組層 logger；既有函数内的 core.logger 匯入不受影響。
logger = logging.getLogger(__name__)


def _traded_close(close: float, shares: float) -> bool:
    """A missing close or an empty session cannot establish a quote."""
    return (math.isfinite(close) and close > 0 and math.isfinite(shares)
            and shares > 0 and shares.is_integer() and math.isfinite(close * shares))


@dataclass
class FunnelCandidate:
    code: str
    name: str
    board: str                     # '.TW' or '.TWO'
    close: float
    change_pct: float
    shares: float                  # 成交股數
    trade_value: float             # 成交金額 (TWD)
    eps_latest: Optional[float] = None
    pe: Optional[float] = None
    ma20: Optional[float] = None
    ma60: Optional[float] = None
    vol_ratio_5d: Optional[float] = None
    rs_5d: Optional[float] = None
    rev_yoy: Optional[float] = None
    inst_5d_lots: Optional[float] = None
    alpha_score: float = 0.0
    tier_tag: str = "T1"
    rejection_reason: str = ""
    decision_card: Optional[DecisionCard] = None
    data_date: str = ""                # 該檔 K 線最新交易日 (資料新鮮度標註, 如 "2026-09-18")
    track_type: str = "ACTIVE"         # "ACTIVE" (主攻核心)、"DEFENSIVE" (逢低防禦) 或 "LOWBASE" (低基期反轉觀察)
    portfolio_weight_pct: Optional[float] = None # Black-Litterman 最優配置權重百分比

class InstitutionalFunnelScreener:
    def __init__(
        self,
        data_dir: Optional[str] = None,
        min_price: float = 15.0,
        min_shares: float = 500_000,        # 500 張
        min_trade_value: float = 30_000_000 # 3000 萬 TWD
    ):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.data_dir = data_dir or os.path.join(base_dir, "data")
        self.min_price = min_price
        self.min_shares = min_shares
        self.min_trade_value = min_trade_value

        self.name_map_path = os.path.join(self.data_dir, "name_map.json")
        self.eps_path = os.path.join(self.data_dir, "eps_monthly.json")
        self.revenue_path = os.path.join(self.data_dir, "revenue_monthly.json")
        self.market_db_path = os.path.join(self.data_dir, "market_data.db")
        
        # 載入名稱對照表
        self.name_map = {}
        if os.path.exists(self.name_map_path):
            try:
                with open(self.name_map_path, "r", encoding="utf-8") as f:
                    self.name_map = json.load(f)
            except (OSError, ValueError) as e:
                print(f"[WARN] 名稱對照表載入失敗: {e}")

        # 載入 EPS 歷史資料 (1,800+ 檔)
        self.eps_data = {}
        if os.path.exists(self.eps_path):
            try:
                with open(self.eps_path, "r", encoding="utf-8") as f:
                    self.eps_data = json.load(f)
            except (OSError, ValueError) as e:
                print(f"[WARN] EPS 資料載入失敗: {e}")

        # 載入營收資料
        self.rev_data = {}
        if os.path.exists(self.revenue_path):
            try:
                with open(self.revenue_path, "r", encoding="utf-8") as f:
                    self.rev_data = json.load(f)
            except (OSError, ValueError) as e:
                print(f"[WARN] 營收資料載入失敗: {e}")

    # ==========================================
    # Tier 1: 全市場海選 (1,900+ 檔上市櫃)
    # ==========================================
    def tier1_full_market_universe(self) -> Dict[str, FunnelCandidate]:
        """
        雙官方 open data 接口並行高速快照，2 秒內獲取全台股即時量價
        """
        stocks: Dict[str, FunnelCandidate] = {}
        t0 = time.time()
        ctx = ssl.create_default_context()

        # 1. 證交所 (TWSE) 上市全市場 open_data 快照
        try:
            url_twse = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY_ALL?response=open_data"
            req = urllib.request.Request(url_twse, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
            # 2026-09-29: with 包裹, 例外路徑不洩漏 socket
            with urllib.request.urlopen(req, timeout=15) as _resp:
                raw_twse = _resp.read().decode('utf-8-sig', errors='ignore')
            reader = csv.reader(io.StringIO(raw_twse))
            rows = list(reader)
            for r in rows[1:]:
                if len(r) >= 10:
                    code = str(r[1]).strip().strip('=').strip('"')
                    name = str(r[2]).strip().strip('"')
                    # 嚴格只保留 4 位數純普通股代碼
                    if len(code) == 4 and code.isdigit() and not code.startswith(('0', '9')):
                        try: shares = float(r[3].replace(',', ''))
                        except (ValueError, TypeError, AttributeError): shares = 0.0
                        try: tv = float(r[4].replace(',', ''))
                        except (ValueError, TypeError, AttributeError): tv = 0.0
                        try: cp = float(r[8].replace(',', ''))
                        except (ValueError, TypeError, AttributeError): cp = 0.0
                        if not _traded_close(cp, shares):
                            continue
                        try: chg = float(r[9].replace(',', ''))
                        except (ValueError, TypeError, AttributeError): chg = 0.0
                        
                        stocks[code] = FunnelCandidate(
                            code=code,
                            name=name or self.name_map.get(code, {}).get('name', code),
                            board=".TW",
                            close=cp,
                            change_pct=round(chg / cp * 100.0, 2) if cp > 0 and chg != 0 else 0.0,
                            shares=shares,
                            trade_value=tv,
                            tier_tag="T1"
                        )
        except Exception as e:
            print(f"TWSE 全市場快照失敗: {e}")

        # 2. 櫃買中心 (TPEx) 上櫃全市場 OpenAPI 快照
        try:
            url_tpex = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
            req_tp = urllib.request.Request(url_tpex, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
            # 2026-09-29: with 包裹, 例外路徑不洩漏 socket
            with urllib.request.urlopen(req_tp, timeout=15, context=ctx) as res:
                tp_data = json.load(res)
            for r in tp_data:
                code = str(r.get('SecuritiesCompanyCode', '')).strip()
                name = str(r.get('CompanyName', '')).strip()
                if len(code) == 4 and code.isdigit() and not code.startswith(('0', '9')):
                    # 2026-09-30: 裸 except 會連 KeyboardInterrupt 一起吞掉 ——
                    #   排程被 Ctrl-C 時會把半套資料寫進去並續跑。
                    #   這裡只需要擋「字串轉數值失敗」。
                    try: shares = float(str(r.get('TradingShares', '0')).replace(',', ''))
                    except (TypeError, ValueError): shares = 0.0
                    try: tv = float(str(r.get('TransactionAmount', '0')).replace(',', ''))
                    except (TypeError, ValueError): tv = 0.0
                    try: cp = float(str(r.get('Close', '0')).replace(',', ''))
                    except (TypeError, ValueError): cp = 0.0
                    if not _traded_close(cp, shares):
                        continue
                    try: chg = float(str(r.get('Change', '0')).replace(',', ''))
                    except (TypeError, ValueError): chg = 0.0
                    
                    stocks[code] = FunnelCandidate(
                        code=code,
                        name=name or self.name_map.get(code, {}).get('name', code),
                        board=".TWO",
                        close=cp,
                        change_pct=round(chg / cp * 100.0, 2) if cp > 0 and chg != 0 else 0.0,
                        shares=shares,
                        trade_value=tv,
                        tier_tag="T1"
                    )
        except Exception as e:
            print(f"TPEx 全市場快照失敗: {e}")

        # 金融不變量 #5：若官方即時快照不可用，嘗試讀取本地 institutional.db 最新真實日線快照；
        # 嚴禁偽造 100.0 元與 1 億元假成交數據！
        if len(stocks) < 100:
            from core.logger import logger
            logger.warning("[FunnelScreener] 官方即時快照數據不足 (<100 檔)，嘗試回退讀取本地行情庫真實快照...")
            try:
                # A selected dataset must never fall back to another workspace.
                inst_db = os.path.join(self.data_dir, "institutional.db")
                if os.path.exists(inst_db):
                    with db_session(inst_db, readonly=True) as conn:
                        latest_row = conn.execute("SELECT MAX(date) FROM daily_quotes").fetchone()
                        latest_date = latest_row[0] if latest_row else None
                        if latest_date:
                            cur = conn.execute(
                                "SELECT code, close, volume FROM daily_quotes "
                                "WHERE date = ? AND length(code) = 4 AND code NOT LIKE '0%'",
                                (latest_date,)
                            )
                            for c, cp, vol in cur.fetchall():
                                clean_code = str(c).strip()
                                if clean_code in stocks or not clean_code.isdigit() or clean_code.startswith("9"):
                                    continue
                                try:
                                    close, shares = float(cp), float(vol)
                                except (TypeError, ValueError, OverflowError):
                                    continue
                                if not _traded_close(close, shares):
                                    continue
                                meta = self.name_map.get(clean_code, {})
                                stocks[clean_code] = FunnelCandidate(
                                    code=clean_code,
                                    name=meta.get('name', clean_code),
                                    board=meta.get('board', '.TW'),
                                    close=close,
                                    change_pct=0.0,
                                    shares=int(shares),
                                    trade_value=close * shares,
                                    tier_tag="T1_DB_REAL"
                                )
            except Exception as e:
                logger.error(f"[FunnelScreener] 本地快照讀取失敗: {e}")

        # 若依然不足 100 檔，嚴格遵守 Fail-Closed：拒絕偽造 100 元假股票，維持真實數據集
        if len(stocks) < 100:
            from core.logger import logger
            logger.error(f"[FunnelScreener] 全市場快照僅 {len(stocks)} 檔，未達 100 檔最低安全門檻，實施 Fail-Closed 拒絕偽造假數據！")

        elapsed = time.time() - t0
        print(f"[Tier 1 全市場海選] 載入 {len(stocks)} 檔普通股 (耗時 {elapsed:.2f}s)")
        return stocks

    # ==========================================
    # Tier 2: 流動性與償債能力硬性濾網 (收斂至 350~500 檔)
    # ==========================================
    def tier2_liquidity_and_solvency_filter(self, universe: Dict[str, FunnelCandidate]) -> List[FunnelCandidate]:
        passed: List[FunnelCandidate] = []
        excluded_price = 0
        excluded_liquidity = 0
        excluded_eps = 0

        for code, item in universe.items():
            # 1. 價格門檻
            if item.close is None or item.close < self.min_price:
                excluded_price += 1
                continue

            # 2. 流動性門檻 (成交量 >= 500 張 或 成交額 >= 3,000 萬)
            if item.shares < self.min_shares and item.trade_value < self.min_trade_value:
                excluded_liquidity += 1
                continue

            # 3. 基本面償債獲利能力檢驗 (EPS 濾網)
            eps_record = self.eps_data.get(code)
            if eps_record and isinstance(eps_record, list) and len(eps_record) > 0:
                latest_eps = eps_record[-1][1] if isinstance(eps_record[-1], (list, tuple)) else eps_record[-1]
                item.eps_latest = latest_eps
                # 2026-09-29 修復(debug-deep8): None 值紀錄直接 TypeError → 整個漏斗崩潰,
                #   再被 cmd_scan 的備援層洗成「改跑45檔舊版pipeline」靜默降級。缺值=無法
                #   判定償債能力 → 與負值同樣排除(誠實), 不毒殺整輪掃描。
                if latest_eps is None or latest_eps <= 0:
                    excluded_eps += 1
                    continue
            else:
                item.eps_latest = None

            item.tier_tag = "T2"
            passed.append(item)

        print(f"[Tier 2 流動性與體質過濾] 通過 {len(passed)} 檔 | "
              f"排除: 股價<{self.min_price}元({excluded_price}) | "
              f"流動性不足({excluded_liquidity}) | "
              f"虧損股EPS≤0({excluded_eps})")
        return passed

    # ==========================================
    # Tier 3: 核心 Alpha 動能與量價觸發 (精鍊至 30~50 檔)
    # ==========================================
    def tier3_alpha_momentum_trigger(
        self,
        candidates: List[FunnelCandidate],
        target_count: int = 40,
        max_workers: int = 12
    ) -> List[FunnelCandidate]:
        import tw_technical as ta
        t0 = time.time()

        # Step 3A: 雙軌早融合機制 (Momentum Track 80 檔 + Fundamental/Chip Track 40 檔)
        # 查詢三大法人 5 日買賣超
        inst_5d_map = {}
        if os.path.exists(self.market_db_path):
            try:
                with db_session(self.market_db_path, readonly=True) as con:
                    cur = con.cursor()
                    cur.execute("""
                        SELECT code, SUM(foreign_net) / 1000.0, SUM(trust_net) / 1000.0, SUM(total_net) / 1000.0
                        FROM institutional_daily
                        -- 2026-09-18 修復: 原子查詢取「最新5000列」再 GROUP BY — 全局 LIMIT 會被高頻
                        -- 股票灌滿窗口, 低頻股票近5日被截斷計不到, 且高頻者可累加遠超5日。
                        -- 改為「最近5個交易日」精確窗口, 各檔一律取最近5天加總。
                        WHERE trade_date IN (
                            SELECT DISTINCT trade_date FROM institutional_daily ORDER BY trade_date DESC LIMIT 5
                        )
                        GROUP BY code
                    """)
                    for row in cur.fetchall():
                        inst_5d_map[row[0]] = {
                            "foreign": row[1] or 0.0,
                            "trust": row[2] or 0.0,
                            "total": row[3] or 0.0
                        }
            except Exception:
                pass

        # 針對每隻股票前置填入營收 YoY 與法人買賣超
        for c in candidates:
            rev = self.rev_data.get(c.code)
            if rev and isinstance(rev, list) and len(rev) > 0:
                c.rev_yoy = rev[-1].get('yoy', 0.0) if isinstance(rev[-1], dict) else 0.0
            else:
                c.rev_yoy = 0.0

            inst_info = inst_5d_map.get(c.code, {})
            c.inst_5d_lots = inst_info.get("total", 0.0)

        # 軌道 1: 短線突破動能軌道 (前 80 檔)
        def momentum_score(c: FunnelCandidate) -> float:
            score = 0.0
            score += min(max(c.change_pct, -5.0), 10.0) * 4.0
            score += min(c.trade_value / 1e8, 25.0)
            if c.rev_yoy and c.rev_yoy >= 15.0: score += 15.0
            elif c.rev_yoy and c.rev_yoy > 0.0: score += 5.0
            return score

        pool_momentum = sorted(candidates, key=momentum_score, reverse=True)[:80]

        # 軌道 2: 業績與籌碼實證 Alpha 軌道 (前 40 檔，保障低基期好股不被排擠)
        def fundamental_chip_score(c: FunnelCandidate) -> float:
            score = 0.0
            if c.rev_yoy:
                score += min(max(c.rev_yoy, 0.0), 100.0) * 0.50
            if c.inst_5d_lots:
                score += min(max(c.inst_5d_lots, 0.0) / 100.0, 30.0)
            score += min(c.trade_value / 1e8, 20.0)
            return score

        pool_fundamental = sorted(candidates, key=fundamental_chip_score, reverse=True)[:40]

        # 雙軌合併去重，收斂出 100~120 檔評估池
        eval_codes = set()
        eval_pool = []
        for c in pool_momentum + pool_fundamental:
            if c.code not in eval_codes:
                eval_codes.add(c.code)
                eval_pool.append(c)

        # Step 3B: 並行計算均線多頭、量增比與超額動能
        def eval_single(item: FunnelCandidate) -> FunnelCandidate:
            sym = item.code + item.board
            try:
                dates, o, h, l, c, v = ta.fetch_ohlcv(sym)
                # 資料消毒: 剔除週末(六/日)與未來日期假K棒 — Yahoo 於週末常附一根未收盤 bar,
                # 若不過濾會使 data_date 超前全市場(如 2026-09-20 週日)且污染 ma/close 計算
                if dates:
                    import datetime as _dt
                    _keep = []
                    for _i, _d in enumerate(dates):
                        try:
                            _p = _dt.date.fromisoformat(str(_d)[:10])
                            _valid = _p.weekday() < 5 and _p <= _dt.date.today()
                        except Exception:
                            _valid = True
                        if _valid:
                            _keep.append(_i)
                    if _keep and len(_keep) < len(dates):
                        dates = [dates[_i] for _i in _keep]
                        o = [o[_i] for _i in _keep]
                        h = [h[_i] for _i in _keep]
                        l = [l[_i] for _i in _keep]
                        c = [c[_i] for _i in _keep]
                        v = [v[_i] for _i in _keep]
                if dates:
                    item.data_date = str(dates[-1])[:10]   # 資料新鮮度標註 (消毒後之最新交易日)
                c_clean = ta.clean(c)
                v_clean = ta.clean(v)
                if len(c_clean) >= 20:
                    ma20 = ta.sma(c_clean, 20)[-1]
                    ma60 = ta.sma(c_clean, 60)[-1] if len(c_clean) >= 60 else ma20
                    item.ma20 = ma20
                    item.ma60 = ma60
                    
                    v5_avg = sum(v_clean[-5:]) / 5.0 if len(v_clean) >= 5 and sum(v_clean[-5:]) > 0 else v_clean[-1]
                    item.vol_ratio_5d = round(v_clean[-1] / v5_avg, 2) if v5_avg > 0 else 1.0

                    ret_5d = (c_clean[-1] / c_clean[-6] - 1.0) * 100.0 if len(c_clean) > 5 and c_clean[-6] > 0 else 0.0
                    item.rs_5d = round(ret_5d, 2)

                    # Alpha 綜合評分模型 (納入營收與籌碼實證加權)
                    ma_score = 0.0
                    if c_clean[-1] >= ma20:
                        ma_score += 15.0
                        if ma20 >= ma60:
                            ma_score += 15.0
                    
                    vr = item.vol_ratio_5d or 1.0
                    vol_score = min(max((vr - 0.8) * 15.0, 0.0), 25.0)

                    rs = item.rs_5d or 0.0
                    rs_score = min(max(rs * 2.0, 0.0), 20.0)

                    rev_score = 0.0
                    if item.rev_yoy is not None:
                        if item.rev_yoy >= 25.0: rev_score = 20.0
                        elif item.rev_yoy >= 15.0: rev_score = 15.0
                        elif item.rev_yoy > 0: rev_score = 8.0
                    else:
                        rev_score = 5.0

                    inst_score = 0.0
                    if (item.inst_5d_lots or 0.0) > 500: inst_score = 15.0
                    elif (item.inst_5d_lots or 0.0) > 0: inst_score = 8.0

                    item.alpha_score = round(ma_score + vol_score + rs_score + rev_score + inst_score, 1)
                    item.tier_tag = "T3"
            except Exception as e:
                item.rejection_reason = f"技術計算異常: {e}"
            return item

        processed = []
        evaluated = []   # 全部完成技術評估的候選 (含未過常規 gate 者，供低基期反轉側通道複用)
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(eval_single, c) for c in eval_pool]
            for fut in as_completed(futures):
                res = fut.result()
                evaluated.append(res)
                if res.ma20 and res.close >= res.ma20 and res.alpha_score >= 40.0:
                    processed.append(res)

        processed.sort(key=lambda x: x.alpha_score, reverse=True)
        finalists = processed[:target_count]

        # 低基期反轉側通道 (bounded side-channel): 不拆現有 gate、不占常規名額，
        # 僅讓「收盤在 MA20 下方但 Alpha 分與月營收 YoY 達標」的反轉候選
        # 標記 LOWBASE 進入 Tier 4 深度鑽探 (上限 REVERSAL_CHANNEL_CAP 檔)。
        lowbase = self._select_lowbase_reversal(evaluated)
        if lowbase:
            finalists.extend(lowbase)

        elapsed = time.time() - t0
        extra_msg = f" ｜ 低基期反轉側通道: +{len(lowbase)} 檔 (LOWBASE)" if lowbase else ""
        print(f"[Tier 3 核心 Alpha 觸發] 精鍊出 {len(finalists)} 檔動能候選 (耗時 {elapsed:.2f}s){extra_msg}")
        return finalists

    # ==========================================
    # 低基期反轉側通道 (Low-Base Reversal Side-Channel)
    # ==========================================
    # 實證依據: research/feature_predictive_power_audit_report.md —
    # 「月營收 YoY ∩ 法人增持」為最強因子組合 (T+20 IC +0.089、月度前十分位 +3.1pp)，
    # 而此類 edge 恰常出現在低基期反轉段。舊 Tier 3 硬性要求 close >= ma20，
    # 會把這類候選在第二層全數丟掉。本通道以更高 Alpha 門檻補償趨勢劣勢，
    # 並以環境變數提供總開關與數量上限，屬有界旁路而非閘門放寬。
    LOWBASE_MIN_ALPHA = 50.0   # 反轉通道 Alpha 分門檻 (高於常規 gate 的 40 分)

    def _select_lowbase_reversal(self, evaluated: List[FunnelCandidate]) -> List[FunnelCandidate]:
        """從已評估候選中選出低基期反轉觀察名單 (就地標記 track_type/tier_tag)。

        條件 (全部滿足):
          1. 收盤價嚴格低於 MA20 (在 MA20 上方者一律走常規 gate，不重複入選)
          2. alpha_score >= LOWBASE_MIN_ALPHA (預設 50)
          3. 月營收 YoY > 0 (實證唯一穩定正 edge 的必要條件)
        開關: REVERSAL_CHANNEL (預設 1=開)；上限: REVERSAL_CHANNEL_CAP (預設 10)。
        """
        if str(os.environ.get("REVERSAL_CHANNEL", "1")).strip().lower() in ("0", "false", "off", "no"):
            return []
        try:
            cap = int(str(os.environ.get("REVERSAL_CHANNEL_CAP", "10")).strip())
        except (TypeError, ValueError):
            cap = 10
        if cap <= 0:
            return []

        picked: List[FunnelCandidate] = []
        for item in evaluated:
            if item.ma20 is None or item.close is None:
                continue
            if item.close >= item.ma20:
                continue
            if item.alpha_score < self.LOWBASE_MIN_ALPHA:
                continue
            if not (item.rev_yoy and item.rev_yoy > 0.0):
                continue
            item.track_type = "LOWBASE"
            item.tier_tag = "T3_LOWBASE"
            picked.append(item)
        picked.sort(key=lambda x: x.alpha_score, reverse=True)
        return picked[:cap]

    # ==========================================
    # Tier 4: UnifiedAssetEngine 深度微觀決策 (最終 3~8 檔雙軌配置)
    # ==========================================
    def tier4_deep_unified_drilling(
        self,
        finalists: List[FunnelCandidate],
        top_k: int = 5,
        drill_limit: int = 35
    ) -> List[FunnelCandidate]:
        # 深度鑽探候選池規模擴展至 drill_limit (預設 35 檔，確保雙軌有足夠標的收斂)
        drill_count = min(len(finalists), max(top_k * 7, drill_limit))
        drill_pool = finalists[:drill_count]
        # 低基期反轉候選位於 finalists 尾段，明確併入鑽探池 (不受 drill_count 截斷影響)
        _drilled_codes = {c.code for c in drill_pool}
        for _cand in finalists:
            if getattr(_cand, 'track_type', 'ACTIVE') == "LOWBASE" and _cand.code not in _drilled_codes:
                drill_pool.append(_cand)
                _drilled_codes.add(_cand.code)
        print(f"[Tier 4 深度決策鑽探] 對前 {len(drill_pool)} 檔核心候選 (母池 {len(finalists)} 檔) 啟動多執行緒五大支柱與微觀結構審計...")
        t0 = time.time()
        actionable_setups: List[FunnelCandidate] = []

        # 校準版部位建議 (POSITION_ADVICE 總開關，預設開): 依 data/prediction_ledger.json
        # 已結算 T+5 樣本把信心分校準為 P(win) 後填入 card.position_advice；
        # 樣本 n < 100 時誠實輸出「樣本不足，維持基礎倉位 0.75%」。
        advisor = None
        if str(os.environ.get("POSITION_ADVICE", "1")).strip().lower() not in ("0", "false", "off", "no"):
            try:
                from core.position_advice import get_advisor
                advisor = get_advisor()
            except Exception as e_pa:
                print(f"  [WARN] 部位建議校準器載入失敗: {e_pa}")

        def _drill_candidate(candidate: FunnelCandidate) -> Optional[FunnelCandidate]:
            try:
                engine = UnifiedAssetEngine(code=candidate.code, market=MarketType.TW_STOCK)
                card = engine.analyze()
                if card:
                    candidate.decision_card = card
                    if getattr(card, 'price', None) and card.price > 0:
                        candidate.close = card.price
                    if getattr(card, 'symbol', None) and " " in card.symbol:
                        sym_parts = card.symbol.split(" ", 1)
                        if len(sym_parts) > 1 and sym_parts[1].strip():
                            candidate.name = sym_parts[1].strip()
                    # 低基期反轉觀察標記: 行動語句明確標示「低基期反轉觀察」，
                    # 後續分類不參與 ACTIVE/DEFENSIVE 常規名額競爭
                    if getattr(candidate, 'track_type', 'ACTIVE') == "LOWBASE" and "低基期反轉觀察" not in card.action:
                        card.action = f"低基期反轉觀察｜{card.action}"
                        if not getattr(card, 'raw_data', None):
                            card.raw_data = {}
                        card.raw_data['lowbase_reversal'] = True

                    # Ⓜ MACD 規格策略評估與掛載 (依據《MACD 技術分析與交易策略規格》)
                    try:
                        from core.macd_strategy_engine import MACDStrategyEngine
                        from core.data_provider import UnifiedDataProvider
                        kl = UnifiedDataProvider.get_kline(candidate.code, days=90)
                        if kl and len(kl.closes) >= 45:
                            ms = MACDStrategyEngine.scan_symbol(
                                kl.dates, list(kl.opens), list(kl.highs), list(kl.lows), list(kl.closes), list(kl.volumes)
                            )
                            if not getattr(card, 'raw_data', None):
                                card.raw_data = {}
                            card.raw_data['macd_strategy'] = ms
                    except Exception as e:
                        # 2026-10-18 (靜默失敗可觀測化): MACD 規格策略失敗不得靜默，
                        #   否則卡片缺少 macd_strategy 時與「未觸發」無法區分。
                        logger.warning(
                            "_drill_candidate MACD_STRATEGY_FAILED symbol=%s error=%s: %s",
                            getattr(candidate, "code", "?"), type(e).__name__, e
                        )

                    # 校準版部位建議填值 (全專案唯一寫入點；校準器異常時靜默保留空值)
                    if advisor is not None:
                        try:
                            card.position_advice = advisor.advise(card.confidence)
                        except Exception as e:
                            # 2026-10-18 (靜默失敗可觀測化): 校準器失敗時仍保留空值，
                            #   但留下 symbol 與原因 (過去註解承認靜默，無法追查)。
                            logger.warning(
                                "_drill_candidate POSITION_ADVICE_FAILED symbol=%s error=%s: %s",
                                getattr(candidate, "code", "?"), type(e).__name__, e
                            )
                    # 判斷是否為多方有效操作標的 (排除作廢過期、利多出盡主力派發、微觀毒性砸盤、融資斷頭與嚴禁追高標的)
                    plan_status = str(getattr(card, 'plan_status', '') or (card.raw_data.get('plan_status', '') if getattr(card, 'raw_data', None) else ''))
                    is_on_hold = ("ON-HOLD" in plan_status) or ("暫緩掛單" in plan_status)

                    # Fail-Closed 硬門禁: 任何過期、破位、作廢、觀望信號強制阻絕
                    is_void = any(w in card.action or w in plan_status for w in ["作廢", "EXPIRED", "BROKEN", "破位", "失效", "VOID", "觀望"])
                    if is_void:
                        candidate.tier_tag = "T4_VOID"
                        candidate.rejection_reason = f"[Fail-Closed] 信號作廢/過期/結構破位: {card.action}"
                        return None

                    is_rejected = is_on_hold or any(k in card.action for k in [
                        "嚴禁接盤", "嚴禁追高", "嚴防補跌", "融資全面斷頭警戒", 
                        "利多出盡防倒貨", "微觀知情高毒性砸盤", "嚴防盤口假單誘多出貨", "暫緩進場", "嚴禁逆勢摸底"
                    ])
                    # 檢查 OFI / VPIN 毒性熔斷
                    if card.order_flow_toxicity and card.order_flow_toxicity.get('is_flow_veto_triggered'):
                        is_rejected = True
                    
                    if not is_rejected and card.confidence >= 50.0:
                        candidate.tier_tag = "T4_QUALIFIED"
                        return candidate
                    elif not is_rejected:
                        # 備選觀察池
                        candidate.tier_tag = "T4_WATCH"
                        return candidate
            except Exception as e:
                print(f"  {candidate.code} 引擎分析異常: {e}")
            return None

        # 啟動多執行緒併行分析 (由4線程提速至最高12線程)
        workers = min(len(drill_pool), min(12, (os.cpu_count() or 4) * 2)) if drill_pool else 1
        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_cand = {executor.submit(_drill_candidate, cand): cand for cand in drill_pool}
            for fut in as_completed(future_to_cand):
                res = fut.result()
                if res is not None:
                    actionable_setups.append(res)

        # 排序權重：有進場區間、Phase 7 爆發評級與高信心分優先
        def tier4_rank_key(c: FunnelCandidate):
            card = c.decision_card
            if not card:
                return (0, 0, 50.0, 1.0)
            has_entry = 1 if (card.entry_range and card.entry_range[0] > 0) else 0

            # Phase 7 優先級加權:
            sq = getattr(card, 'ttm_squeeze', None)
            sq_status = sq.get("squeeze_status") if sq else ""
            sq_bonus = 3 if sq_status == "FIRED_BULL" else (1 if sq_status == "SQUEEZE_ON" else 0)

            rm = getattr(card, 'residual_momentum', None)
            rm_bonus = 2 if (rm and rm.get("is_true_alpha")) else (1 if (rm and rm.get("residual_momentum_score", 0) > 0) else 0)

            vp = getattr(card, 'virgin_poc', None)
            vp_bonus = 1 if (vp and vp.get("magnet_target")) else 0

            wy = getattr(card, 'wyckoff', None)
            wy_phase = wy.get("current_phase") if wy else ""
            wy_bonus = 2 if wy_phase in ("PHASE_C_SPRING", "PHASE_D_SOS") else (1 if wy_phase == "PHASE_E_MARKUP" else 0)

            p8_tier = sq_bonus + rm_bonus + vp_bonus + wy_bonus
            conf = float(card.confidence or 50.0)
            rr = float(card.rr_limit or card.rr_ratio or 1.0)
            return (has_entry, p8_tier, conf, rr)

        # 實施雙軌分類 (ACTIVE 主攻標的 vs DEFENSIVE 逢低防禦標的)
        active_candidates: List[FunnelCandidate] = []
        defensive_candidates: List[FunnelCandidate] = []
        lowbase_candidates: List[FunnelCandidate] = []  # 低基期反轉觀察軌 (不占常規名額)

        from core.decision_policy import entry_blocked

        for c in actionable_setups:
            card = c.decision_card
            if not card:
                continue
            if entry_blocked(card):
                c.track_type = "INVALIDATED"
                c.tier_tag = "T4_VOID"
                continue

            # 低基期反轉觀察軌: 僅標記輸出，絕不參與 ACTIVE/DEFENSIVE 常規名額競爭
            if getattr(c, 'track_type', 'ACTIVE') == "LOWBASE":
                _plan_lb = str(getattr(card, 'plan_status', '') or (card.raw_data.get('plan_status', '') if getattr(card, 'raw_data', None) else ''))
                _void_lb = any(w in card.action or w in _plan_lb for w in ["作廢", "EXPIRED", "BROKEN", "破位", "失效", "VOID", "觀望"])
                if _void_lb:
                    c.track_type = "INVALIDATED"
                    c.tier_tag = "T4_VOID"
                else:
                    c.tier_tag = "T4_LOWBASE"
                    lowbase_candidates.append(c)
                continue

            # 判斷是否符合 ACTIVE (主攻核心):
            # 1. 信心分 >= 75.0
            # 2. 推薦動作為強勢買進 / 積極做多 / ACTIVE
            # 3. 無「防隔日沖開高倒貨」、「重大事件前夕觀望」、「逼近融資斷頭警戒」
            # 4. 具備明確進場區間且盈虧比 >= 1.5
            is_action_active = any(k in card.action for k in ["強勢共振買進", "積極做多", "強力買進"]) or (
                isinstance(card.raw_data, dict) and "ACTIVE" in card.raw_data.get("plan_status", "")
            )
            has_warning_action = any(k in card.action for k in [
                "防隔日沖開高倒貨", "逼近融資斷頭警戒", "重大事件前夕觀望", "暫緩進場"
            ])
            has_valid_entry = bool(card.entry_range and card.entry_range[0] > 0)
            rr_val = float(card.rr_limit or card.rr_ratio or 1.0)

            # Fail-Closed 門禁：信號作廢或無有效進場區間者，絕對禁止排入候選名單
            plan_status_str = str(getattr(card, 'plan_status', '') or (card.raw_data.get('plan_status', '') if getattr(card, 'raw_data', None) else ''))
            is_void_signal = any(w in card.action or w in plan_status_str for w in ["作廢", "EXPIRED", "BROKEN", "破位", "失效", "VOID", "觀望"])
            if is_void_signal or not has_valid_entry:
                c.track_type = "INVALIDATED"
                c.tier_tag = "T4_VOID"
                continue

            if card.confidence >= 75.0 and is_action_active and not has_warning_action and rr_val >= 1.5:
                c.track_type = "ACTIVE"
                c.tier_tag = "T4_ACTIVE"
                active_candidates.append(c)
            elif card.confidence >= 55.0 and has_valid_entry:
                c.track_type = "DEFENSIVE"
                c.tier_tag = "T4_DEFENSIVE"
                defensive_candidates.append(c)

        active_candidates.sort(key=tier4_rank_key, reverse=True)
        defensive_candidates.sort(key=tier4_rank_key, reverse=True)

        # 雙軌智慧平衡補齊 (Top-K Portfolio Sizing)
        # 優先排入 ACTIVE 主攻標的；若不足 top_k，由 DEFENSIVE 逢低防禦標的補齊
        combined_pool = active_candidates + defensive_candidates

        # 實施族群集中度硬性約束 (同一二級產業族群上限 max_per_sector=2)
        try:
            from core.concentration_guard import enforce_twse_sector_limit
            allowed, blocked, sector_stats = enforce_twse_sector_limit(combined_pool, max_per_sector=2)
            top_picks = allowed[:top_k]
            if blocked:
                blocked_codes = [b['code'] for b in blocked]
                print(f"  [族群集中度風控生效] 已自動熔斷轉入觀察池 {len(blocked)} 檔過度集中同業標的: {blocked_codes}")
        except Exception as e_guard:
            print(f"  [WARN] 族群集中度防禦檢驗異常: {e_guard}，回退至基礎排序")
            top_picks = combined_pool[:top_k]

        n_active = sum(1 for p in top_picks if getattr(p, 'track_type', 'ACTIVE') == "ACTIVE")
        n_defensive = sum(1 for p in top_picks if getattr(p, 'track_type', 'ACTIVE') == "DEFENSIVE")
        print(f"  [雙軌平衡配置確立] [優選] 主攻核心 (ACTIVE): {n_active} 檔 ｜ [防守][警告] 逢低防禦 (DEFENSIVE): {n_defensive} 檔 (總計入選 {len(top_picks)}/{top_k} 檔)")

        # 實施 Phase 7 Ledoit-Wolf 投資組合風險拆解
        try:
            from core.factor_risk_model import FactorRiskEngine
            asset_models = []
            eq_w = 1.0 / len(top_picks) if top_picks else 1.0
            for item in top_picks:
                asset_models.append({
                    "symbol": item.code,
                    "weight": eq_w,
                    "exposures": FactorRiskEngine.compute_asset_factor_exposures(
                        beta=1.1,
                        momentum_return_pct=item.change_pct,
                        volatility_ann_pct=25.0
                    )
                })
            port_risk = FactorRiskEngine.decompose_portfolio_risk(asset_models)
            print(f"  [Phase 7 投資組合風險審計] 預期年化總波動: {port_risk['total_portfolio_vol_ann_pct']:.1f}% "
                  f"(因子風險: {port_risk['factor_risk_pct']:.1f}% ｜ 特異Alpha: {port_risk['specific_risk_pct']:.1f}%)")
        except Exception as e:
            print(f"  [WARN] Phase 7 投資組合風險審計失敗: {e}")

        # 實施 Phase 8 CVaR (Expected Shortfall) 與組合尾部風險預算審計
        # 2026-09-27 修復: 原實作以合成週期序列 (0.001 - 0.012×(i%3==0)) 造假報酬餵入
        # 審計，改為餵「真實歷史日報酬」(K 線收盤 → 日報酬序列)；拿不到資料者明確
        # 標示「無資料」跳過，絕不造假。real_rets 快取由 Phase 9 共用 (避免重複抓 K 線)；
        # scale_factor < 1 時於 Phase 9 權重寫回時逐檔真正套用縮減。
        real_rets, cvar_scale_factor = self._phase8_cvar_audit(top_picks)

        # 實施 Phase 9 Black-Litterman 投資組合最優資產配置審計
        # 2026-09-29 修復(debug-deep8): 舊碼連呼兩次 — 目前冪等(純浪費一次優化+重抓K線),
        #   但縮放一旦改成累加式即 double-shrink, 刪除重複呼叫。
        self._phase9_black_litterman(top_picks, real_rets, cvar_scale_factor)

        # 低基期反轉觀察名單併入最終輸出尾段 (位於常規 top_k 之後，
        # 不占名額、不進行 BL 配置權重；卡片行動語句已標示「低基期反轉觀察」)
        if lowbase_candidates:
            lowbase_candidates.sort(key=tier4_rank_key, reverse=True)
            top_picks.extend(lowbase_candidates)
            print(f"  [低基期反轉觀察通道] {len(lowbase_candidates)} 檔 LOWBASE 併入輸出尾段 "
                  f"(不占常規 top_k 名額): {[c.code for c in lowbase_candidates]}")

        elapsed = time.time() - t0
        n_regular = len(top_picks) - len(lowbase_candidates)
        print(f"[Tier 4 決策收斂完成] 最終獲選 {n_regular} 檔常規高確信標的 "
              f"+ {len(lowbase_candidates)} 檔低基期反轉觀察 (耗時 {elapsed:.2f}s)")
        return top_picks

    # ==========================================
    # Phase 8/9 輔助方法 (真實資料 CVaR 審計與 BL 配置)
    # ==========================================
    def _get_real_daily_rets(self, symbol: str, lookback: int = 40) -> Optional[List[float]]:
        """由真實 K 線收盤價計算日報酬序列 (供 CVaR 審計與 BL 共變異矩陣使用)。

        資料來源: tw_technical 三級路由 (官方端點 → Yahoo 退避 → 本地快取)。
        不足 11 根 (無法支撐 95% CVaR 尾部統計最低樣本) 或抓取失敗一律回傳 None，
        由呼叫端誠實標示「無資料」，絕不以合成序列替代。
        """
        try:
            import tw_technical as ta
            _d, _o, _h, _l, c_hist, _v = ta.fetch_ohlcv(symbol, range_="3mo")
            c_clean = ta.clean(c_hist)
            if len(c_clean) < 11:
                return None
            return [(c_clean[i] - c_clean[i - 1]) / (c_clean[i - 1] + 1e-9)
                    for i in range(1, len(c_clean))][-lookback:]
        except Exception:
            return None

    def _phase8_cvar_audit(self, top_picks: List[FunnelCandidate]) -> Tuple[Dict[str, List[float]], float]:
        """Phase 8: 以真實歷史日報酬執行組合尾部 CVaR 硬約束審計。

        回傳 (真實日報酬快取 {code: [日報酬...]} 供 Phase 9 共用, 組合層縮放乘數)。
        乘數 < 1.0 表示組合 CVaR 擊穿 2.5% 日預算，Phase 9 寫回權重時將
        逐檔乘上該乘數真正縮減曝險 (差額留存現金緩衝)，並寫入 DecisionCard。
        """
        real_rets: Dict[str, List[float]] = {}
        for item in top_picks:
            rets = self._get_real_daily_rets(item.code + item.board)
            if rets:
                real_rets[item.code] = rets

        scale_factor = 1.0
        try:
            from core.tail_risk_allocator import TailRiskAllocator
            if not real_rets:
                print("  [WARN] Phase 8 組合尾部 CVaR 審計: 全部標的皆無真實歷史日報酬資料，"
                      "審計跳過 (標示『無資料』，不使用合成報酬造假)")
            else:
                tail_audit = TailRiskAllocator.audit_portfolio_tail_risk(real_rets, max_portfolio_cvar_daily=0.025)
                scale_factor = float(tail_audit.get('scale_factor', 1.0) or 1.0)
                n_no_data = len(top_picks) - len(real_rets)
                print(f"  [Phase 8 組合極端尾部 CVaR 審計] 組合單日 95% CVaR: {tail_audit['portfolio_cvar_95_pct']:.2f}% "
                      f"(上限 2.50% ｜ 合規: {tail_audit['is_compliant']} ｜ 縮放乘數: {scale_factor:.2f}x ｜ "
                      f"真實資料標的: {len(real_rets)}/{len(top_picks)})"
                      + (f" ｜ 無資料跳過: {n_no_data} 檔" if n_no_data > 0 else ""))
        except Exception as e:
            print(f"  [WARN] Phase 8 CVaR 尾部風險審計異常 ({type(e).__name__}): {e}")

        # 寫回每檔 DecisionCard: 有真實資料者記錄審計結果與乘數；無資料者誠實標示 NO_DATA
        for item in top_picks:
            card = item.decision_card
            if not card:
                continue
            if item.code in real_rets:
                card.cvar_scale = scale_factor if scale_factor < 1.0 else 1.0
                card.cvar_risk = {
                    "status": "OK",
                    "source": "real_daily_returns",
                    "observations": len(real_rets[item.code]),
                    "portfolio_scale_factor": scale_factor,
                    "applied": bool(scale_factor < 1.0),
                    "verdict": (f"真實日報酬 CVaR 審計擊穿預算，曝險按乘數 {scale_factor:.2f}x 縮減"
                                if scale_factor < 1.0 else "真實日報酬 CVaR 審計合規，無需縮減")
                }
            else:
                card.cvar_scale = None
                card.cvar_risk = {
                    "status": "NO_DATA",
                    "source": "real_daily_returns",
                    "observations": 0,
                    "verdict": "無真實歷史日報酬資料，CVaR 審計跳過 (未使用合成資料)"
                }
        return real_rets, scale_factor

    def _phase9_black_litterman(
        self,
        top_picks: List[FunnelCandidate],
        real_rets: Dict[str, List[float]],
        cvar_scale_factor: float = 1.0
    ) -> None:
        """Phase 9: Black-Litterman 投資組合最優資產配置 (含權重寫回)。

        2026-09-27 修復:
        1. optimize() 呼叫對齊 core/portfolio_optimizer.py 真實簽名
           (objective='MAX_SHARPE', max_single_weight=0.60, **kwargs)；
           舊呼叫傳入的 portfolio_capital / benchmark_returns / regime_str
           均為不存在而被靜默忽略的參數 (含為此抓取 0050.TW 與 regime 判定的
           死碼)，一併移除。
        2. 例外 WARN 升級為含異常型別與內容的具體 log。
        3. 權重寫回真正生效 (原 :683-690 死碼接活)，並套用 Phase 8 CVaR
           縮減乘數 (card.cvar_scale < 1 時逐檔縮減，差額留存現金)。
        """
        if len(top_picks) < 2:
            return
        try:
            from core.portfolio_optimizer import BlackLittermanOptimizer
            from core.institutional_cost_engine import get_total_shares_from_tdcc

            # 2026-10-11 修復(不變量 5 — 數據真實性 / 合成冒充實證): 舊碼對「無真實日報酬」的
            #   標的灌入常數序列 [0.001]*20，並對「無真實市值」者偽造 10 元價格 × 1 億股。
            #   常數序列變異數為 0 → 共變異矩陣退化、BL 權重失真；偽造市值直接扭曲市場均衡先驗。
            #   這些權重會寫回 decision card 供實盤部位大小使用，屬「合成值驅動實盤」。
            #   改為：缺任一真實輸入的標的一律自優化中剔除（誠實降級），絕不以人造值灌入矩陣。
            eligible: List[FunnelCandidate] = []
            rets_matrix: List[List[float]] = []
            caps: List[float] = []
            excluded: List[str] = []
            for item in top_picks:
                r_series = real_rets.get(item.code) or self._get_real_daily_rets(item.code + item.board)
                s_tot = get_total_shares_from_tdcc(item.code)
                px = float(item.close) if item.close and item.close > 0 else 0.0
                if not r_series or not s_tot or s_tot <= 0 or px <= 0:
                    excluded.append(item.code)
                    continue
                real_shares = s_tot * 1000  # get_total_shares_from_tdcc always returns lots
                eligible.append(item)
                rets_matrix.append(list(r_series))
                caps.append(float(px * real_shares))

            if excluded:
                print(f"  [WARN] BL 投組優化: {', '.join(excluded)} 缺真實日報酬或真實市值 → 已剔除"
                      f"(不以人造中性序列/偽造市值灌入共變異矩陣)")
            if len(eligible) < 2:
                print("  [WARN] BL 有效標的不足 2 檔 → 跳過投組優化，權重維持原值(不偽造)")
                return

            symbols = [item.code for item in eligible]
            conf_scores = [float(item.decision_card.confidence) if (item.decision_card and item.decision_card.confidence) else 65.0 for item in eligible]

            bl_opt = BlackLittermanOptimizer(
                symbols=symbols,
                historical_returns=rets_matrix,
                market_caps=caps,
                confidence_scores=conf_scores,
                track_types=[getattr(item, 'track_type', 'ACTIVE') for item in eligible],
                risk_free_rate=RISK_FREE_RATE  # 與 core.macro_params 同源（可經 MACRO_RF 環境變數覆寫）
            )
            bl_res = bl_opt.optimize(objective='MAX_SHARPE')

            print(f"  [Phase 9 Black-Litterman 最優資產配置] 預期年化回報: {bl_res.expected_portfolio_return:.1f}% ｜ "
                  f"組合夏普: {bl_res.expected_sharpe_ratio:.2f} ｜ HHI集中度: {bl_res.herfindahl_index:.3f}")
            alloc_strs = [f"{s} ({getattr(item, 'track_type', 'ACTIVE')}): {w*100:.1f}%" for s, item, w in zip(symbols, eligible, bl_res.weights)]
            if getattr(bl_res, 'cash_weight', 0.0) > 0.001:
                alloc_strs.append(f"CASH (無風險現金緩衝): {bl_res.cash_weight*100:.1f}%")
            print(f"    ↳ 建議開倉資金權重分配: {' ｜ '.join(alloc_strs)}")

            # 宏觀避險 Overlay (真實欄位 PortfolioOptimizationResult.hedging_overlay，
            # 未傳入時為 None；以 isinstance 防禦非預期型別)
            hdg = getattr(bl_res, 'hedging_overlay', None)
            if isinstance(hdg, dict) and hdg.get('is_hedging_active'):
                print(f"    [防守]【系統性宏觀期貨避險 Overlay】{hdg.get('verdict')}")
                taifex = hdg.get('taifex_overlay')
                if taifex:
                    print(f"       ↳ {taifex.get('narrative')}")

            # 權重寫回 (原死碼接活): 逐檔套用 CVaR 縮減乘數後寫回 candidate 與 decision card
            # 2026-10-11: 僅對實際納入優化的 eligible 標的寫回，避免索引錯位。
            for idx_item, item in enumerate(eligible):
                card = item.decision_card
                cvar_scale = float(getattr(card, 'cvar_scale', None) or 1.0) if card else 1.0
                w_raw_pct = round(bl_res.weights[idx_item] * 100.0, 1)
                w_final_pct = round(w_raw_pct * cvar_scale, 1)
                item.portfolio_weight_pct = w_final_pct
                if card:
                    if not getattr(card, 'raw_data', None):
                        card.raw_data = {}
                    card.raw_data['bl_weight_raw_pct'] = w_raw_pct
                    card.raw_data['portfolio_weight_pct'] = w_final_pct
                    card.raw_data['cvar_scale'] = cvar_scale
                    card.raw_data['track_type'] = getattr(item, 'track_type', 'ACTIVE')

            if cvar_scale_factor < 1.0:
                print(f"    ↳ [Phase 8 聯動] CVaR 尾部風險預算縮減已套用: 各檔權重 ×{cvar_scale_factor:.2f} "
                      f"(總曝險 {cvar_scale_factor*100:.1f}%，餘額留存現金緩衝)")
        except Exception as e_bl:
            # WARN 升級: 含異常型別與內容的具體 log，不再靜默吞掉
            print(f"  [WARN] Black-Litterman 投組優化異常 ({type(e_bl).__name__}): {e_bl}")


    # ==========================================
    # 全流程執行器
    # ==========================================
    def run_funnel(self, target_tier3: int = 40, top_k: int = 5, drill_limit: int = 35) -> Dict[str, Any]:
        start_time = time.time()
        print("═" * 70)
        print("  [機構級全市場漏斗式篩選系統] (Institutional Funnel Screener v1.0)")
        print("  全市場 1,900+ 檔上市櫃 -> 流動性體質濾網 -> 核心 Alpha 觸發 -> 微觀結構決策")
        print("═" * 70)

        # 1. Tier 1 全市場海選
        u = self.tier1_full_market_universe()
        t1_count = len(u)

        # 2. Tier 2 流動性與償債能力
        t2_candidates = self.tier2_liquidity_and_solvency_filter(u)
        t2_count = len(t2_candidates)

        # 3. Tier 3 核心 Alpha 觸發
        t3_finalists = self.tier3_alpha_momentum_trigger(t2_candidates, target_count=target_tier3)
        t3_count = len(t3_finalists)

        # 4. Tier 4 深度微觀決策 (雙軌配置)
        t4_picks = self.tier4_deep_unified_drilling(t3_finalists, top_k=top_k, drill_limit=drill_limit)
        t4_count = len(t4_picks)
        lowbase_total = sum(1 for p in t4_picks if getattr(p, 'track_type', 'ACTIVE') == "LOWBASE")

        total_elapsed = time.time() - start_time
        print("═" * 70)
        print(f"[漏斗收斂成果總結] (總耗時: {total_elapsed:.2f}s):")
        print(f"   [Tier 1 全市場母池]:  {t1_count:5d} 檔 (上市櫃全覆蓋)")
        # 2026-09-18 修復: t1_count/t2_count 為 0(網路失敗或空母池)時不再 ZeroDivisionError
        print(f"   [Tier 2 流動性體質]:  {t2_count:5d} 檔 (淘汰殭屍股/虧損股, 淘汰率 {(1 - t2_count/max(1, t1_count))*100:.1f}%)")
        print(f"   [Tier 3 核心 Alpha]:  {t3_count:5d} 檔 (均線多頭/量能倍增/營收加成, 精鍊率 {(t3_count/max(1, t2_count))*100:.1f}%)")
        print(f"   [Tier 4 最終決策卡]:  {t4_count:5d} 檔 (微觀分點/SMC/逆向選擇/風控分配)")
        print(f"   [低基期反轉觀察]:     {lowbase_total:5d} 檔 (REVERSAL_CHANNEL 側通道, 不占常規名額)")
        print("═" * 70)

        return {
            "tier1_total": t1_count,
            "tier2_total": t2_count,
            "tier3_total": t3_count,
            "tier4_total": t4_count,
            "lowbase_total": lowbase_total,
            "total_elapsed_s": round(total_elapsed, 2),
            "top_picks": t4_picks
        }


if __name__ == "__main__":
    screener = InstitutionalFunnelScreener()
    res = screener.run_funnel(top_k=5)
    print(f"Done. Screened {len(res.get('top_picks', []))} top picks.")
