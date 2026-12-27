# -*- coding: utf-8 -*-
"""
core/empirical_tracker.py
決策事後追蹤與預測驗證引擎 (Empirical Tracker and Prediction Ledger)
================================================================
建立「預測」與「實際後續走勢」的閉環回饋線 (Feedback Loop)
記錄每一次分析時點 (Timestamp, Price, Confidence, Action, Penalties, Entry, SL, TP)
並自動結算 T+1, T+3, T+5 的實際報酬率、MFE(最大浮盈)/MAE(最大浮虧) 與生命週期勝負。
結算結果永久持久化覆寫回 prediction_ledger.json，杜絕重複抓取與未來函數。
"""

import os
import sys
import json
import logging
import datetime
import math
from typing import Dict, Any, List, Optional, Tuple

logger = logging.getLogger("twquant.empirical")

# 2026-09-30 新增(debug-deep11): auto_settle 產出的欄位清單。重算前必須整組清除,
#   否則 rec.update() 只覆寫部分欄位, 舊的 t5/mfe/mae 會被新分支(尤其
#   ZONE_NOT_TOUCHED 不寫報酬欄)殘留 → 統計被未成交樣本污染。
_SETTLEMENT_FIELDS = (
    "settled", "exit_date", "exit_price", "entry_ref", "entry_mode", "fill_date",
    "cost_pct", "t1_return_pct", "t3_return_pct", "t5_return_pct", "t5_net_return_pct",
    "benchmark_return_pct", "t5_alpha_pct", "mfe_pct", "mae_pct",
    "outcome", "settled_at",
)
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
LEDGER_FILE = os.path.join(DATA_DIR, "prediction_ledger.json")


def tw_round_trip_cost_pct(code: str) -> float:
    """台股來回交易摩擦成本 (百分點, 單一事實來源, 標的別感知)。

    2026-10-11 修復(摩擦 SSOT / 不變量 4): 舊碼於 _settle 內硬編
    `cost_pct = 0.585`（= 法定佣金 0.1425% × 2 + 個股證交稅 0.3%），是專案第三份
    稅費真相；且完全不辨標的別 → ETF 被當個股多課 3 倍稅 (0.3% vs 0.1%)、
    可轉債更誤課稅。此值直接決定 t5_net_return_pct / t5_alpha_pct，
    而該實證統計正是漏斗校準與信心分箱的依據，失真即回饋汙染。

    佣金沿用法定 0.1425% × 2（維持歷史保守口徑不變）；證交稅改查 SSOT 權威表：
      一般個股 = 0.285 + 0.300 = 0.585（與歷史值完全一致）
      ETF     = 0.285 + 0.100 = 0.385
      可轉債   = 0.285 + 0.000 = 0.285
    """
    from core.trading_constants import STATUTORY_COMMISSION_RATE, sell_tax_rate
    return round(STATUTORY_COMMISSION_RATE * 100.0 * 2.0 + sell_tax_rate(code=code) * 100.0, 3)


def calc_spearman_rank_ic(x: List[float], y: List[float]) -> float:
    """純 Python 標準庫實現 Spearman Rank 相關係數 (Rank IC)，零第三方依賴"""
    if len(x) < 5 or len(y) < 5 or len(x) != len(y):
        return 0.0
    def rank(arr):
        s = sorted(range(len(arr)), key=lambda i: arr[i])
        r = [0.0] * len(arr)
        for rank_idx, orig_idx in enumerate(s):
            r[orig_idx] = float(rank_idx + 1)
        return r
    rx = rank(x)
    ry = rank(y)
    n = len(x)
    d_sq = sum((rx[i] - ry[i]) ** 2 for i in range(n))
    denom = n * (n * n - 1)
    if denom == 0:
        return 0.0
    return round(1.0 - (6.0 * d_sq) / denom, 3)


class EmpiricalTracker:
    def __init__(self, ledger_path: str = LEDGER_FILE):
        self.ledger_path = ledger_path
        self.records = self._load_ledger()

    def _load_ledger(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.ledger_path):
            return []
        try:
            with open(self.ledger_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            # 2026-09-29 修復(debug-deep8): 損毀不得無聲歸零整本預測帳本 — 隔離壞檔
            #   為 .corrupt 留證, 並印出警告(舊碼 return [] 讓歷史預測全消失、id 從1重編)。
            try:
                os.replace(self.ledger_path, self.ledger_path + ".corrupt")
                print(f"[警告] 預測帳本 {self.ledger_path} 損毀({e}), 已隔離為 .corrupt")
            except OSError:
                print(f"[警告] 預測帳本損毀且無法隔離: {e}")
            return []

    def _save_ledger(self):
        try:
            # 2026-09-29 修復(debug-deep8): 原子寫 — 裸 open('w') 在 dump 途中被殺
            #  (cron 1800s timeout/斷電)會落下半截 JSON, 下次 load 整本帳本無聲歸零。
            # 2026-10-13 修復(方案B): 暫存檔名加入 PID 與 ThreadID，杜絕 Windows 跨進程 PermissionError [WinError 32] 競態。
            import threading
            tmp = f"{self.ledger_path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.records, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.ledger_path)
        except Exception as e:
            print(f"[警告] 預測帳本寫入失敗: {e}")

    def deduplicate_pending(self) -> Dict[str, Any]:
        """
        主動清理歷史積累的重複 pending 記錄（同日同標的只保留最後一筆）。
        已結算記錄（settled=True）不受影響。
        回傳：{'removed': N, 'remaining': M}
        """
        seen: Dict[str, int] = {}          # key → last index in self.records
        for i, r in enumerate(self.records):
            if r.get("settled") is True:
                continue
            sym_key = r.get("symbol", "").strip().split()[0].upper()
            key = f"{sym_key}|{r.get('date', '')}"
            seen[key] = i                  # 後面的蓋掉前面的

        keep_indices = set(range(len(self.records)))
        for i, r in enumerate(self.records):
            if r.get("settled") is True:
                continue
            sym_key = r.get("symbol", "").strip().split()[0].upper()
            key = f"{sym_key}|{r.get('date', '')}"
            if seen.get(key) != i:         # 不是該 key 保留的最後一筆 → 去除
                keep_indices.discard(i)

        before = len(self.records)
        self.records = [r for i, r in enumerate(self.records) if i in keep_indices]
        removed = before - len(self.records)
        if removed > 0:
            self._save_ledger()
        return {"removed": removed, "remaining": len(self.records)}

    def record_prediction(self, symbol: str, price: float, confidence: float,
                          action: str, base_score: float, penalties: List[Any],
                          plan_status: str,
                          entry_range: Optional[tuple] = None,
                          stop_loss: Optional[float] = None,
                          take_profit: Optional[float] = None,
                          rr_ratio: Optional[float] = None, *, observation_date: Optional[str] = None) -> Dict[str, Any]:
        from core.market_time import market_now
        now = market_now()
        timestamp_str = now.strftime("%Y-%m-%d %H:%M:%S")
        observed = datetime.date.fromisoformat(observation_date) if observation_date is not None else now.date()
        if observed > now.date():
            raise ValueError("Future prediction date")
        date_str = observed.isoformat()

        clean_penalties = [p[0] if isinstance(p, (list, tuple)) else str(p) for p in penalties]

        # ── Upsert 防重語意 (同日同標的只保留一筆，避免多次 run 污染統計) ──
        # 去重鍵：取 symbol 第一個 token（去掉名稱部分）+ 日期
        sym_key = symbol.strip().split()[0].upper()
        for existing in self.records:
            if (existing.get("settled") is not True and
                    existing.get("date") == date_str and
                    existing.get("symbol", "").strip().split()[0].upper() == sym_key):
                # 同日同標的已有未結算記錄 → 更新最新分析數值，保留首次記錄的 id/timestamp
                existing.update({
                    "price":       round(price, 2),
                    "confidence":  round(confidence, 1),
                    "base_score":  round(base_score, 1),
                    "action":      action,
                    "plan_status": plan_status,
                    "penalties":   clean_penalties,
                    "entry_range": list(entry_range) if entry_range else None,
                    "stop_loss":   round(stop_loss, 2) if stop_loss else None,
                    "take_profit": round(take_profit, 2) if take_profit else None,
                    "rr_ratio":    round(rr_ratio, 2) if rr_ratio else None,
                    "updated_at":  timestamp_str,
                })
                self._save_ledger()
                return existing

        entry = {
            "id": len(self.records) + 1,
            "timestamp": timestamp_str,
            "date": date_str,
            "symbol": symbol,
            "price": round(price, 2),
            "confidence": round(confidence, 1),
            "base_score": round(base_score, 1),
            "action": action,
            "plan_status": plan_status,
            "penalties": clean_penalties,
            "entry_range": list(entry_range) if entry_range else None,
            "stop_loss": round(stop_loss, 2) if stop_loss else None,
            "take_profit": round(take_profit, 2) if take_profit else None,
            "rr_ratio": round(rr_ratio, 2) if rr_ratio else None,
            "settled": False
        }
        self.records.append(entry)
        self._save_ledger()
        return entry


    def auto_settle_ledger(self, persist: bool = True) -> Dict[str, Any]:
        """
        自動結算歷史預測帳本中已滿 T+5 的標的：
        計算 T+1, T+3, T+5 報酬、MFE(最大浮盈)、MAE(最大浮虧) 與 TP/SL 觸及判定。
        若 persist=True，永久寫回 prediction_ledger.json。
        """
        import tw_technical as ta

        newly_settled = 0
        total_settled = 0

        # 預先抓取/快取台股大盤 (TWII) 基準指數，供事後 Alpha 結算
        dates_bm, c_bm = [], []
        try:
            _bm_res = ta.fetch_ohlcv('^TWII')
            if _bm_res and len(_bm_res) >= 5 and _bm_res[0] and _bm_res[4]:
                dates_bm, c_bm = _bm_res[0], _bm_res[4]
        except Exception:
            dates_bm, c_bm = [], []

        # 預先快取加密貨幣 BTC 基準指數
        btc_ohlcv = None
        try:
            import crypto_futures as cf
            btc_ohlcv = cf.get_ohlcv("BTCUSDT", "4h", "2mo", prefer_binance=True)
        except Exception:
            btc_ohlcv = None

        for rec in self.records:
            sym_raw = rec.get("symbol", "").split(" ")[0].strip()
            entry_p = float(rec.get("price", 0.0))
            conf = float(rec.get("confidence", 50.0))
            action = rec.get("action", "")
            is_short = ("空" in action or "short" in action.lower())
            rec_date = rec.get("date", "")
            sl = rec.get("stop_loss")
            tp = rec.get("take_profit")
            is_crypto = (
                sym_raw.endswith("USDT") or sym_raw.endswith("BUSD") or sym_raw.endswith("USDC") or
                sym_raw.startswith("CRYPTO:")
            )

            if rec.get("settled") is True:
                _em = rec.get("entry_mode")
                # 2026-09-30 修復(debug-deep11): "signal_day" 是前視基準的進場模式
                #   (訊號日收盤價成交, 且進場區觸及搜尋含訊號日當根)。這些已結算紀錄的
                #   勝率/T+5 報酬不可信 → 與舊版無 entry_mode 者一併重算, 不得直接沿用。
                _needs_resettle = (_em is None and not is_crypto) or _em == "signal_day"
                if _needs_resettle:
                    # 2026-09-30 修復(debug-deep11): 重算前必須清掉舊的結算產出欄位 —
                    #   rec.update() 只覆寫新值, 上一輪的 t1/t3/t5/mfe/mae 會殘留。
                    #   例如改成 ZONE_NOT_TOUCHED 的分支不寫 t5_return_pct, 殘留值會讓
                    #   「平均 T+5 報酬」把未成交的樣本也算進去 (實測 1.84% → 3.49% 假上升)。
                    for _k in _SETTLEMENT_FIELDS:
                        rec.pop(_k, None)
                    rec["settled"] = False
                else:
                    total_settled += 1
                    continue

            is_matured = False

            if is_crypto:
                if sym_raw.startswith("CRYPTO:"):
                    continue
                try:
                    import crypto_futures as cf
                    ohlcv = cf.get_ohlcv(sym_raw, "4h", "2mo", prefer_binance=True)
                    if ohlcv and ohlcv[3] and len(ohlcv[3]) > 0:
                        c_arr = ohlcv[3]
                        h_arr = ohlcv[1]
                        l_arr = ohlcv[2]
                        rec_ts = rec.get("timestamp", "")
                        dt_rec = datetime.datetime.strptime(rec_ts, "%Y-%m-%d %H:%M:%S")
                        dt_now = datetime.datetime.now()
                        hours_elapsed = (dt_now - dt_rec).total_seconds() / 3600.0
                        bars_elapsed = int(hours_elapsed / 4.0)

                        # 記錄時間超過序列涵蓋範圍時不得結算（避免對整個序列誤算）
                        # 2026-09-18 修復: bars_elapsed≥31 才能保證 t5_p=c_arr[idx_start+30] 落在「已收盤」K棒 —
                        # 序列最後一根(c_arr[-1])常是當下未走完的 forming K棒, 原 bars_elapsed==30 時
                        # idx_start+30==len(c_arr)-1 讀到未收盤收盤價會污染 T+5 結算。
                        if 31 <= bars_elapsed < len(c_arr):
                            is_matured = True
                            idx_start = len(c_arr) - 1 - bars_elapsed
                            # 2026-09-30 修復(debug-deep11): 進場基準改用「次根」而非記錄當根。
                            #   idx_start 那根是記錄時尚未收完的 forming bar, 訊號不存在於它之中;
                            #   crypto_futures.get_ohlcv 未提供開盤價, 故以次根收盤為保守替代。
                            _entry_idx = idx_start + 1
                            if _entry_idx >= len(c_arr):
                                continue
                            ref_p = c_arr[_entry_idx]
                            t5_p = c_arr[idx_start + 30]

                            t5_ret = round(((ref_p - t5_p)/ref_p*100.0) if is_short else ((t5_p - ref_p)/ref_p*100.0), 2)
                            # 加密貨幣交易摩擦成本 (預設雙邊手續費 ~0.08%)
                            cost_pct = 0.08
                            t5_net_ret = round(t5_ret - cost_pct, 2)

                            bm_ret = None
                            alpha_ret = None
                            if btc_ohlcv and btc_ohlcv[3] and len(btc_ohlcv[3]) > idx_start + 30 and _entry_idx < len(btc_ohlcv[3]):
                                p0 = btc_ohlcv[3][_entry_idx]
                                p1 = btc_ohlcv[3][idx_start + 30]
                                if p0 and p1 and p0 > 0:
                                    bm_ret = round(((p1 - p0) / p0) * 100.0, 2)
                                    alpha_ret = round(t5_net_ret - (bm_ret if not is_short else -bm_ret), 2)

                            # 遵守回測反作弊鐵律 #1: 嚴禁豁免進場當根 K 棒止損 (No Intrabar Stop Loss Immunity)
                            sub_h = h_arr[_entry_idx:_entry_idx + 31]
                            sub_l = l_arr[_entry_idx:_entry_idx + 31]
                            max_h = max(sub_h) if sub_h else ref_p
                            min_l = min(sub_l) if sub_l else ref_p

                            mfe = round(((ref_p - min_l)/ref_p*100.0) if is_short else ((max_h - ref_p)/ref_p*100.0), 2)
                            mae = round(((max_h - ref_p)/ref_p*100.0) if is_short else ((ref_p - min_l)/ref_p*100.0), 2)

                            outcome = "T5_SETTLED"
                            # 逐根判定 TP/SL，同根同時觸及時採先觸損 (Adverse Selection) 口徑
                            for _bh, _bl in zip(sub_h, sub_l):
                                if _bh is None or _bl is None:
                                    continue
                                if is_short:
                                    if sl and _bh >= sl:
                                        outcome = "SL_HIT"
                                        break
                                    if tp and _bl <= tp:
                                        outcome = "TP_HIT"
                                        break
                                else:
                                    if sl and _bl <= sl:
                                        outcome = "SL_HIT"
                                        break
                                    if tp and _bh >= tp:
                                        outcome = "TP_HIT"
                                        break

                            rec.update({
                                "settled": True,
                                "exit_date": f"4h+{bars_elapsed}",
                                "exit_price": round(t5_p, 4),
                                "entry_ref": round(ref_p, 4),
                                "cost_pct": cost_pct,
                                "t5_return_pct": t5_ret,
                                "t5_net_return_pct": t5_net_ret,
                                "benchmark_return_pct": bm_ret,
                                "t5_alpha_pct": alpha_ret,
                                "mfe_pct": mfe,
                                "mae_pct": mae,
                                "outcome": outcome,
                                "settled_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            })

                            # 斷路器 PnL 實證回填 (Circuit Breaker PnL Feed)
                            try:
                                import importlib
                                _cb_mod = importlib.import_module("core.circuit_breaker")
                                _CircuitBreaker = getattr(_cb_mod, "CircuitBreaker")
                                _cb = _CircuitBreaker()
                                _eq = 10000.0
                                _pnl_val = round(_eq * (t5_net_ret / 100.0), 2)
                                _dedup_k = f"empirical|{sym_raw}|{rec.get('date')}|{rec.get('exit_date')}"
                                _cb.record_trade(
                                    symbol=sym_raw,
                                    pnl_usdt=_pnl_val,
                                    equity=_eq,
                                    trade_type="crypto_empirical",
                                    dedup_key=_dedup_k
                                )
                            except Exception:
                                pass

                            newly_settled += 1
                            total_settled += 1
                except Exception:
                    pass
            else:
                clean_code = sym_raw.upper().replace(".TWO", "").replace(".TW", "").strip()
                if not clean_code.isdigit():
                    continue
                try:
                    import scanner as sc
                    pref_b = sc.board_of(clean_code)
                except Exception:
                    pref_b = ".TWO" if int(clean_code) >= 6000 and clean_code != "8046" else ".TW"
                other_b = ".TW" if pref_b == ".TWO" else ".TWO"
                boards = [pref_b, other_b]
                for b in boards:
                    try:
                        dates, o, h, l, c, v = ta.fetch_ohlcv(clean_code + b)
                        if c and len(c) > 0 and c[-1] is not None:
                            if rec_date in dates:
                                idx_rec = dates.index(rec_date)
                            else:
                                past_indices = [i for i, d in enumerate(dates) if d <= rec_date]
                                if not past_indices:
                                    break
                                idx_rec = past_indices[-1]

                            bars_elapsed = (len(dates) - 1) - idx_rec
                            # 2026-09-30 修復(debug-deep11): 進場最早只能是訊號日的「次根」。
                            #   舊碼 ref_p=c[idx_rec] 且 fill_idx=idx_rec → 視為訊號日收盤價成交,
                            #   而那一根正是用來算出進場區的 K 棒, 訊號在收盤後才存在,
                            #   且進場區觸及搜尋迴圈也從 idx_rec 起 → 實測勝率/觸及率系統性灌水。
                            #   對照本專案正確實作: forward_validate.py:93 (t_ms < k.ts_ms)、
                            #   research/backtests/tw_forward_validate.py:91 (dates[start+1:])。
                            entry_from = idx_rec + 1
                            if entry_from >= len(c):
                                break          # 尚無次根 → 這筆還不能結算，且板別已確認，直接 break 結束板別嘗試
                            _sig_close = float(c[idx_rec]) if idx_rec < len(c) and c[idx_rec] else float(entry_p or 0)
                            _next_open = float(o[entry_from]) if (o and entry_from < len(o) and o[entry_from]) else None
                            ref_p = _next_open if _next_open else (float(c[entry_from]) if c[entry_from] else _sig_close)

                            if bars_elapsed >= 5 and entry_from + 5 < len(c):
                                # [即時]2026-09-17 區間計劃衡量: 決策卡有進場區間(entry_range)時,
                                #   模擬「等回踩進區間」才進場, 而非訊號日現價無腦進場。
                                entry_range = rec.get("entry_range")
                                entry_mode = "next_bar_open"
                                fill_idx = entry_from
                                er_low = er_high = None
                                if isinstance(entry_range, (list, tuple)) and len(entry_range) >= 2 and entry_range[0] and entry_range[1]:
                                    er_low, er_high = float(entry_range[0]), float(entry_range[1])
                                    if er_high > er_low > 0:
                                        # 2026-09-18 修復: 進場區觸發需感知方向 —
                                        # 做多: 價格回檔下跌, 低點觸及/跌破上緣(l ≤ er_high) → 限價買單成交
                                        # 做空: 價格反彈上漲, 高點觸及/漲破下緣(h ≥ er_low) → 限價空單成交
                                        # 原寫法不分方向一律用 l ≤ er_high, 做空信號會把「未回到區間」誤判為已成交。
                                        # 2026-09-30 修復(debug-deep11): 搜尋起點 entry_from(次根),
                                        #   舊碼從 idx_rec(訊號日) 起 → 訊號前的盤中低點就算觸及。
                                        touched = None
                                        if is_short:
                                            for i in range(entry_from, min(entry_from + 6, len(h))):
                                                if h[i] is not None and h[i] >= er_low:
                                                    touched = i
                                                    break
                                        else:
                                            for i in range(entry_from, min(entry_from + 6, len(l))):
                                                if l[i] is not None and l[i] <= er_high:
                                                    touched = i
                                                    break
                                        if touched is not None:
                                            fill_idx = touched
                                            # 2026-10-11 修復(P0-6, 深度審計 / 反作弊鐵律 #2): 禁止無償贈送中點成交紅利。
                                            #   舊碼一律 ref_p = (er_low+er_high)/2.0，等於「未確認價格到達中點就認定在中點成交」，
                                            #   對限價單高估成交價(做多)或低估成本(做空)，虛增 T+5 報酬與勝率。
                                            #   正確口徑(對齊 forward_validate.py:93 的 t_ts<k.ts_ms 同根嚴格先觸損 + 成交價取觸及邊界)：
                                            #     做多 → 限價買單在 er_high 被觸及，成交價必為 er_high(或更優，但嚴守邊界不可憑空給中點優待)；
                                            #     做空 → 限價空單在 er_low 被觸及，成交價必為 er_low。
                                            #   唯有該根 K 棒的真實高低點確實跨過中點(做多 L<=中點<=H / 做空 L<=中點<=H)時，才以中點成交。
                                            mid_p = (er_low + er_high) / 2.0
                                            bar_h, bar_l = (h[touched], l[touched])
                                            if bar_h is not None and bar_l is not None and bar_l <= mid_p <= bar_h:
                                                ref_p = mid_p
                                            else:
                                                ref_p = er_high if not is_short else er_low
                                            entry_mode = "zone_touch"
                                        else:
                                            # 5 根內從未回踩進區間 → 視為未成交, 不計入已結算績效
                                            rec.update({
                                                "settled": True,
                                                "exit_date": dates[idx_rec + 5],
                                                "entry_ref": round(ref_p, 2),
                                                "entry_mode": "zone_not_touched",
                                                "outcome": "ZONE_NOT_TOUCHED",
                                                "settled_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                            })
                                            newly_settled += 1
                                            total_settled += 1
                                            break

                                t1_p = c[fill_idx + 1] if fill_idx + 1 < len(c) else ref_p
                                t3_p = c[fill_idx + 3] if fill_idx + 3 < len(c) else ref_p
                                # 2026-09-18 修復: fill_idx 可達 idx_rec+5(回踩觸發在窗口末), 須備足 fill 後 5 根
                                # K線才算 T+5, 否則 c[fill_idx+5]/dates[fill_idx+5] 越界被 except 吞掉→該筆永遠靜默遺漏。
                                # 資料不足時跳過此 board(留待下次 audit 續結), 不製造假 0% 結算。
                                if fill_idx + 5 >= len(c):
                                    break
                                t5_p = c[fill_idx + 5]

                                t1_ret = round(((ref_p - t1_p)/ref_p*100.0) if is_short else ((t1_p - ref_p)/ref_p*100.0), 2)
                                t3_ret = round(((ref_p - t3_p)/ref_p*100.0) if is_short else ((t3_p - ref_p)/ref_p*100.0), 2)
                                t5_ret = round(((ref_p - t5_p)/ref_p*100.0) if is_short else ((t5_p - ref_p)/ref_p*100.0), 2)
                                # 台股交易摩擦成本 (單一事實來源, 標的別感知):
                                #   買+賣佣金 0.1425%×2 + 賣出證交稅(依標的別查 SSOT)。
                                #   2026-10-11 修復(摩擦 SSOT): 舊碼硬編 0.585% 把 ETF/可轉債一律當個股課稅,
                                #   已對齊權威表 (個股仍為 0.585%, 值不變; 僅 ETF/CB 修正)。
                                cost_pct = tw_round_trip_cost_pct(sym_raw)
                                t5_net_ret = round(t5_ret - cost_pct, 2)

                                bm_ret = None
                                alpha_ret = None
                                if dates_bm and c_bm and len(dates_bm) == len(c_bm):
                                    fill_d = dates[fill_idx]
                                    exit_d = dates[fill_idx + 5]
                                    idx_bm_start = None
                                    idx_bm_end = None
                                    if fill_d in dates_bm:
                                        idx_bm_start = dates_bm.index(fill_d)
                                    else:
                                        p_starts = [i for i, d in enumerate(dates_bm) if d <= fill_d]
                                        if p_starts:
                                            idx_bm_start = p_starts[-1]

                                    if exit_d in dates_bm:
                                        idx_bm_end = dates_bm.index(exit_d)
                                    else:
                                        p_ends = [i for i, d in enumerate(dates_bm) if d <= exit_d]
                                        if p_ends:
                                            idx_bm_end = p_ends[-1]

                                    if idx_bm_start is not None and idx_bm_end is not None and idx_bm_end >= idx_bm_start:
                                        p0 = c_bm[idx_bm_start]
                                        p1 = c_bm[idx_bm_end]
                                        if p0 and p1 and p0 > 0:
                                            bm_ret = round(((p1 - p0) / p0) * 100.0, 2)
                                            alpha_ret = round(t5_net_ret - (bm_ret if not is_short else -bm_ret), 2)

                                sub_h = [x for x in h[fill_idx:fill_idx+6] if x is not None]
                                sub_l = [x for x in l[fill_idx:fill_idx+6] if x is not None]
                                max_h = max(sub_h) if sub_h else ref_p
                                min_l = min(sub_l) if sub_l else ref_p

                                mfe = round(((ref_p - min_l)/ref_p*100.0) if is_short else ((max_h - ref_p)/ref_p*100.0), 2)
                                mae = round(((max_h - ref_p)/ref_p*100.0) if is_short else ((ref_p - min_l)/ref_p*100.0), 2)

                                outcome = "T5_SETTLED"
                                # 遵守回測反作弊鐵律 #1: 包含進場當根 fill_idx，且同根同時觸及時採先觸損 (Adverse Selection) 口徑
                                for i in range(fill_idx, min(fill_idx + 6, len(h))):
                                    bar_h, bar_l = h[i], l[i]
                                    if bar_h is None or bar_l is None:
                                        continue
                                    if is_short:
                                        if sl and bar_h >= sl:
                                            outcome = "SL_HIT"
                                            break
                                        if tp and bar_l <= tp:
                                            outcome = "TP_HIT"
                                            break
                                    else:
                                        if sl and bar_l <= sl:
                                            outcome = "SL_HIT"
                                            break
                                        if tp and bar_h >= tp:
                                            outcome = "TP_HIT"
                                            break

                                rec.update({
                                    "settled": True,
                                    "exit_date": dates[fill_idx + 5],
                                    "exit_price": round(t5_p, 2),
                                    "entry_ref": round(ref_p, 2),
                                    "entry_mode": entry_mode,
                                    "fill_date": dates[fill_idx],
                                    "cost_pct": cost_pct,
                                    "t1_return_pct": t1_ret,
                                    "t3_return_pct": t3_ret,
                                    "t5_return_pct": t5_ret,
                                    "t5_net_return_pct": t5_net_ret,
                                    "benchmark_return_pct": bm_ret,
                                    "t5_alpha_pct": alpha_ret,
                                    "mfe_pct": mfe,
                                    "mae_pct": mae,
                                    "outcome": outcome,
                                    "settled_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                })

                                # 斷路器 PnL 實證回填 (Circuit Breaker PnL Feed)
                                try:
                                    import importlib
                                    _cb_mod = importlib.import_module("core.circuit_breaker")
                                    _CircuitBreaker = getattr(_cb_mod, "CircuitBreaker")
                                    _cb = _CircuitBreaker()
                                    _eq = 1000000.0
                                    _pnl_val = round(_eq * (t5_net_ret / 100.0), 2)
                                    _dedup_k = f"empirical|{sym_raw}|{rec_date}|{dates[fill_idx + 5]}"
                                    _cb.record_trade(
                                        symbol=sym_raw,
                                        pnl_usdt=_pnl_val,
                                        equity=_eq,
                                        trade_type="tw_empirical",
                                        dedup_key=_dedup_k
                                    )
                                except Exception:
                                    pass

                                newly_settled += 1
                                total_settled += 1
                            break
                    except Exception:
                        continue

        if persist and newly_settled > 0:
            self._save_ledger()

            # 2026-10-13 P0 閉環: 當有新結算時，自動觸發滾動 IC 因子動態權重更新與 Brinson 績效歸因
            try:
                self.calculate_rolling_rank_ic_and_factor_weights(lookback=50)
            except Exception as _fe:
                logger.debug(f"[auto_settle_ledger] 滾動因子權重更新跳過: {_fe}")

            try:
                from core.portfolio_attribution import PortfolioAttributionEngine
                attr_engine = PortfolioAttributionEngine()
                attr_engine.run_attribution()
            except Exception as _ae:
                logger.debug(f"[auto_settle_ledger] 組合績效歸因更新跳過: {_ae}")

        return {
            "newly_settled": newly_settled,
            "total_settled": total_settled,
            "total_records": len(self.records)
        }

    def audit_predictions(self) -> Dict[str, Any]:
        """完整審計歷史決策卡：自動結算成熟樣本、精算分箱單調性與 Spearman Rank IC"""
        self.auto_settle_ledger(persist=True)

        total_raw = len(self.records)
        if total_raw == 0:
            return {"status": "empty", "message": "尚無歷史預測記錄"}

        dedup_map = {}
        for r in self.records:
            k = (r.get("symbol", "").strip(), r.get("date", "").strip())
            dedup_map[k] = r
        records = list(dedup_map.values())

        pools = {"tw_stock": [], "crypto_futures": []}
        for r in records:
            sym_raw = r.get("symbol", "").split(" ")[0].upper()
            if sym_raw.endswith("USDT") or sym_raw.endswith("BUSD") or sym_raw.endswith("USDC") or sym_raw.startswith("CRYPTO:"):
                pools["crypto_futures"].append(r)
            else:
                pools["tw_stock"].append(r)

        pool_results = {}
        all_inspected = []

        for p_name, pool_records in pools.items():
            buckets = {
                "B1_under_50": {"label": "< 50分 (重度背離/空方)", "count": 0, "returns": [], "net_returns": [], "alphas": [], "mfes": [], "maes": [], "tp_hits": 0, "sl_hits": 0},
                "B2_50_to_60": {"label": "50~60分 (觀望防守)", "count": 0, "returns": [], "net_returns": [], "alphas": [], "mfes": [], "maes": [], "tp_hits": 0, "sl_hits": 0},
                "B3_60_to_75": {"label": "60~75分 (逢低防禦)", "count": 0, "returns": [], "net_returns": [], "alphas": [], "mfes": [], "maes": [], "tp_hits": 0, "sl_hits": 0},
                "B4_over_75":  {"label": ">= 75分 (強勢共振)", "count": 0, "returns": [], "net_returns": [], "alphas": [], "mfes": [], "maes": [], "tp_hits": 0, "sl_hits": 0},
            }
            matured_count = 0
            pending_count = 0
            zone_touch_count = 0
            signal_day_count = 0
            not_touched_count = 0
            conf_series = []
            ret_series = []

            _live_cache = {}
            def _live_price(sym_raw):
                """抓最新收盤價(每符號快取一次)。失敗回 None"""
                if sym_raw in _live_cache:
                    return _live_cache[sym_raw]
                try:
                    if p_name == "tw_stock":
                        import tw_technical as _t
                        clean = sym_raw.upper().replace(".TWO", "").replace(".TW", "").strip()
                        boards = [".TWO", ".TW"] if (clean.isdigit() and int(clean) >= 6000 and clean != "8046") else [".TW", ".TWO"]
                        for b in boards:
                            try:
                                _d, _o, _h, _l, c, _v = _t.fetch_ohlcv(clean + b)
                                if c and c[-1] is not None:
                                    _live_cache[sym_raw] = float(c[-1])
                                    return _live_cache[sym_raw]
                            except Exception:
                                continue
                    else:
                        import crypto_futures as _cf
                        _o, _h, _l, c, _v = _cf.get_ohlcv(sym_raw, "4h", "2mo", prefer_binance=True)
                        if c and c[-1] is not None:
                            _live_cache[sym_raw] = float(c[-1])
                            return _live_cache[sym_raw]
                except Exception:
                    pass
                _live_cache[sym_raw] = None
                return None

            for rec in pool_records:
                rec_copy = dict(rec)
                # [即時]2026-09-17 修正: sym_raw 須逐筆取自該記錄 (原先誤用分池迴圈末筆=2330, 導致全部現價抓到台積電)
                sym_raw = rec.get("symbol", "").split(" ")[0].upper()
                conf = float(rec_copy.get("confidence", 50.0))
                is_settled = rec_copy.get("settled", False)

                if is_settled and rec_copy.get("t5_return_pct") is not None:
                    matured_count += 1
                    t5_ret = float(rec_copy["t5_return_pct"])
                    # 舊紀錄未落 cost_pct 時以 SSOT 標的別成本回填(取代硬編 0.585)。
                    cost_pct = float(rec_copy.get("cost_pct", tw_round_trip_cost_pct(sym_raw) if p_name == "tw_stock" else 0.08))
                    t5_net_ret = float(rec_copy.get("t5_net_return_pct", round(t5_ret - cost_pct, 2)))
                    t5_alpha = rec_copy.get("t5_alpha_pct")
                    mfe = float(rec_copy.get("mfe_pct", 0.0))
                    mae = float(rec_copy.get("mae_pct", 0.0))
                    outcome = rec_copy.get("outcome", "T5_SETTLED")
                    # [即時]2026-09-17 進場模式分類: zone_touch=等回踩進區間 /
                    # next_bar_open=訊號日次根開盤 (2026-09-30 debug-deep11 取代舊的 signal_day 前視基準)
                    if rec_copy.get("entry_mode") == "zone_touch":
                        zone_touch_count += 1
                    elif rec_copy.get("entry_mode") in ("next_bar_open", "signal_day"):
                        signal_day_count += 1

                    conf_series.append(conf)
                    ret_series.append(t5_ret)

                    if conf < 50.0: b_key = "B1_under_50"
                    elif conf < 60.0: b_key = "B2_50_to_60"
                    elif conf < 75.0: b_key = "B3_60_to_75"
                    else: b_key = "B4_over_75"

                    buckets[b_key]["count"] += 1
                    buckets[b_key]["returns"].append(t5_ret)
                    buckets[b_key]["net_returns"].append(t5_net_ret)
                    if t5_alpha is not None:
                        buckets[b_key]["alphas"].append(float(t5_alpha))
                    buckets[b_key]["mfes"].append(mfe)
                    buckets[b_key]["maes"].append(mae)
                    if outcome == "TP_HIT": buckets[b_key]["tp_hits"] += 1
                    elif outcome == "SL_HIT": buckets[b_key]["sl_hits"] += 1

                    rec_copy["status_label"] = f"已結算 (T+5: {rec_copy.get('exit_date')} 價位 {rec_copy.get('exit_price', 0):.2f})"
                    # 已結算: 現價 = 實際出場價 (取代錄入時價格, 避免「現價=評估價 +0.00%」誤導)
                    rec_copy["current_price"] = rec_copy.get("exit_price") or rec_copy.get("price")
                elif is_settled and rec_copy.get("outcome") == "ZONE_NOT_TOUCHED":
                    # [即時]2026-09-17 區間計劃衡量: 5 根內從未回踩進場區間 → 未成交, 不計入績效
                    not_touched_count += 1
                    rec_copy["status_label"] = "已結算 (未觸及進場區間, 未成交)"
                    rec_copy["current_price"] = rec_copy.get("price")
                    rec_copy["is_matured"] = False
                else:
                    pending_count += 1
                    rec_copy["status_label"] = "觀察中 (歷經中，未滿T+5)"
                    # 未結算: 抓最新收盤價作現價, 並算即時浮動報酬 (取代固定 +0.00%)
                    _lp = _live_price(sym_raw)
                    if _lp is not None:
                        rec_copy["current_price"] = round(_lp, 4)
                        _ref = float(rec_copy.get("price") or 0.0)
                        if _ref > 0:
                            rec_copy["interim_ret_pct"] = round((_lp / _ref - 1.0) * 100.0, 2)

                # 供 main.py / 外部消費者直接判斷結算狀態，避免各自重複解析 status_label
                rec_copy["is_matured"] = bool(is_settled and rec_copy.get("t5_return_pct") is not None)
                all_inspected.append(rec_copy)

            bucket_stats = []
            for k, b in buckets.items():
                cnt = b["count"]
                rets = b["returns"]
                net_rets = b["net_returns"]
                mfes = b["mfes"]
                maes = b["maes"]
                avg_ret = round(sum(rets) / cnt, 2) if cnt > 0 else 0.0
                avg_net_ret = round(sum(net_rets) / cnt, 2) if cnt > 0 else 0.0
                avg_alpha = round(sum(b["alphas"]) / len(b["alphas"]), 2) if b["alphas"] else 0.0
                avg_mfe = round(sum(mfes) / cnt, 2) if cnt > 0 else 0.0
                avg_mae = round(sum(maes) / cnt, 2) if cnt > 0 else 0.0
                win_rate = round(len([r for r in rets if r > 0.0]) / cnt * 100.0, 1) if cnt > 0 else 0.0
                win_rate_net = round(len([r for r in net_rets if r > 0.0]) / cnt * 100.0, 1) if cnt > 0 else 0.0
                bucket_stats.append({
                    "bucket": k,
                    "label": b["label"],
                    "sample_size": cnt,
                    "avg_return_pct": avg_ret,
                    "avg_net_return_pct": avg_net_ret,
                    "avg_alpha_pct": avg_alpha,
                    "avg_mfe_pct": avg_mfe,
                    "avg_mae_pct": avg_mae,
                    "win_rate_pct": win_rate,
                    "net_win_rate_pct": win_rate_net,
                    "tp_hits": b["tp_hits"],
                    "sl_hits": b["sl_hits"]
                })

            spearman_ic = calc_spearman_rank_ic(conf_series, ret_series) if len(conf_series) >= 5 else 0.0

            # 2026-10-13 P0 閉環: 計算 Marcos López de Prado DSR (Deflated Sharpe Ratio) 檢定
            dsr_info = None
            if len(ret_series) >= 5:
                try:
                    from core.deflated_sharpe import DEFAULT_TRIAL_VARIANCE, analyze_returns_dsr
                    # 將百分比收益轉為小數收益
                    decimal_rets = [r / 100.0 for r in ret_series]
                    # 2026-10-20: 試驗夏普變異數必須顯式給定 (年化口徑)。此處沿用全庫
                    #   唯一的預設常數，不再讓本模組自己決定 0.5/1.0。
                    dsr_res = analyze_returns_dsr(
                        decimal_rets,
                        n_trials=max(1, len(bucket_stats) * 5),
                        var_trials=DEFAULT_TRIAL_VARIANCE,
                    )
                    dsr_info = {
                        "sharpe_ratio": dsr_res.get("annualized_sharpe_ratio", dsr_res.get("sharpe_ratio", 0.0)),
                        "deflated_sharpe_ratio": dsr_res.get("deflated_sharpe_ratio", 0.0),
                        "is_significant": dsr_res.get("is_significant", False),
                        "n_trials": dsr_res.get("n_trials", 1),
                        "skewness": dsr_res.get("skewness", 0.0),
                        "kurtosis": dsr_res.get("kurtosis", 0.0),
                        "verdict": dsr_res.get("verdict", "")
                    }
                except Exception as _e:
                    logger.debug(f"[audit_predictions] DSR 檢定計算降級: {_e}")

            pool_results[p_name] = {
                "total_samples": len(pool_records),
                "matured_count": matured_count,
                "pending_count": pending_count,
                "not_touched_count": not_touched_count,
                "zone_touch_count": zone_touch_count,
                "signal_day_count": signal_day_count,
                "spearman_rank_ic": spearman_ic,
                "dsr_info": dsr_info,
                "bucket_stats": bucket_stats
            }

        return {
            "total_raw_records": total_raw,
            "dedup_total": len(records),
            "pools": pool_results,
            "recent_predictions": all_inspected[-8:]
        }

    @classmethod
    def get_empirical_priors(
        cls,
        market: str = "tw_stock",
        confidence: float = 65.0,
        min_samples: int = 5,
        ledger_path: str = LEDGER_FILE
    ) -> Dict[str, Any]:
        """
        從歷史預測帳本中提取對應信心分區間的經驗貝葉斯先驗參數 (Empirical Bayesian Priors)
        供凱利公式 (Fractional Kelly Multiplier) 進行自適應動態定倉。
        """
        # 理論基礎先驗
        if confidence >= 75.0:
            p_prior, b_prior, b_key = 0.58, 2.0, "B4_over_75"
        elif confidence >= 60.0:
            p_prior, b_prior, b_key = 0.52, 1.8, "B3_60_to_75"
        elif confidence >= 50.0:
            p_prior, b_prior, b_key = 0.46, 1.5, "B2_50_to_60"
        else:
            p_prior, b_prior, b_key = 0.35, 1.2, "B1_under_50"

        records: List[Dict[str, Any]] = []
        if os.path.exists(ledger_path):
            try:
                with open(ledger_path, "r", encoding="utf-8") as f:
                    records = json.load(f)
            except Exception:
                records = []

        is_crypto_target = (market == "crypto_futures")
        matched_rets: List[float] = []

        for r in records:
            if not r.get("settled") or r.get("t5_return_pct") is None:
                continue
            sym = str(r.get("symbol", "")).split()[0].upper()
            is_crypto = sym.endswith("USDT") or sym.endswith("BUSD") or sym.endswith("USDC")
            if is_crypto != is_crypto_target:
                continue

            conf = float(r.get("confidence", 50.0))
            ret_val = float(r["t5_net_return_pct"]) if r.get("t5_net_return_pct") is not None else float(r["t5_return_pct"])
            if b_key == "B4_over_75" and conf >= 75.0:
                matched_rets.append(ret_val)
            elif b_key == "B3_60_to_75" and 60.0 <= conf < 75.0:
                matched_rets.append(ret_val)
            elif b_key == "B2_50_to_60" and 50.0 <= conf < 60.0:
                matched_rets.append(ret_val)
            elif b_key == "B1_under_50" and conf < 50.0:
                matched_rets.append(ret_val)

        n = len(matched_rets)
        if n == 0:
            return {
                "market": market,
                "confidence_score": confidence,
                "bucket": b_key,
                "sample_size": 0,
                "prior_win_rate": p_prior,
                "prior_payoff_ratio": b_prior,
                "realized_win_rate": None,
                "realized_payoff_ratio": None,
                "shrinkage_weight": 0.0,
                "effective_win_rate": p_prior,
                "effective_payoff_ratio": b_prior,
                "is_empirical": False,
                "status": "純理論先驗 (無歷史結算樣本)"
            }

        wins = [x for x in matched_rets if x > 0]
        losses = [abs(x) for x in matched_rets if x <= 0]
        p_real = len(wins) / n

        avg_w = (sum(wins) / len(wins)) if wins else (p_prior * 2.0)
        avg_l = (sum(losses) / len(losses)) if losses else 1.0
        b_real = max(0.5, round(avg_w / max(0.01, avg_l), 2))

        # 經驗貝葉斯收縮權重: w = n / (n + min_samples)
        w = n / (n + float(min_samples))
        p_post = round(w * p_real + (1.0 - w) * p_prior, 3)
        b_post = round(w * b_real + (1.0 - w) * b_prior, 2)

        return {
            "market": market,
            "confidence_score": confidence,
            "bucket": b_key,
            "sample_size": n,
            "prior_win_rate": p_prior,
            "prior_payoff_ratio": b_prior,
            "realized_win_rate": round(p_real, 3),
            "realized_payoff_ratio": b_real,
            "shrinkage_weight": round(w, 2),
            "effective_win_rate": p_post,
            "effective_payoff_ratio": b_post,
            "is_empirical": n >= min_samples,
            "status": f"經驗貝葉斯自適應 (N={n}, 實證權重 {w*100:.0f}%)"
        }

    def calculate_rolling_rank_ic_and_factor_weights(
        self,
        lookback: int = 50,
        output_path: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        計算歷史預測帳本之滾動 Spearman Rank IC (Information Coefficient)，
        並依據實證 IC 表現進行貝葉斯因子權重收縮 (Empirical Factor Shrinkage)，
        將動態因子權重持久化寫入 data/dynamic_factor_weights.json。
        """
        settled_records = [
            r for r in self.records 
            if r.get("settled") and r.get("t5_return_pct") is not None
        ]
        
        target_path = output_path or os.path.join(DATA_DIR, "dynamic_factor_weights.json")
        default_weights = {
            "institutional_chip": 0.30,
            "sector_industry": 0.25,
            "smc_structure": 0.25,
            "revenue_valuation": 0.20
        }

        if len(settled_records) < 5:
            res = {
                "status": "insufficient_data",
                "sample_count": len(settled_records),
                "rank_ic": {"overall_confidence": 0.0},
                "factor_weights": default_weights,
                "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            res["weights_persisted"] = True
            try:
                with open(target_path, "w", encoding="utf-8") as f:
                    json.dump(res, f, ensure_ascii=False, indent=2)
            except Exception as e:
                # 2026-10-18 (靜默失敗可觀測化): 寫檔失敗舊碼直接吞掉 → 呼叫端以為
                #   權重已落盤，下一輪仍讀到舊檔。改為明確標記未落盤與原因。
                res["weights_persisted"] = False
                res["persist_error"] = f"{type(e).__name__}: {e}"
                logger.warning(
                    "dynamic_factor_weights PERSIST_FAILED path=%s error=%s: %s",
                    target_path, type(e).__name__, e
                )
            return res

        recent = settled_records[-lookback:]
        actual_returns = [float(r["t5_return_pct"]) for r in recent]
        conf_scores = [float(r.get("confidence", 50.0)) for r in recent]
        base_scores = [float(r.get("base_score", 50.0)) for r in recent]
        
        # 因子代理序列 (Proxy factor series)
        # 1. 法人籌碼 (Institutional): base_score 減去外資/主力扣分項
        inst_scores = []
        for r in recent:
            b = float(r.get("base_score", 50.0))
            pen = sum(5.0 for p in r.get("penalties", []) if any(k in str(p) for k in ["法人", "外資", "主力"]))
            inst_scores.append(b - pen)

        # 2. SMC結構 (Structure): 依據 rr_ratio 與 entry_range 緊密程度
        smc_scores = []
        for r in recent:
            rr = float(r.get("rr_ratio") or 2.0)
            smc_scores.append(rr * 20.0)

        # 3. 營收估值 (Valuation): 依據本益比/營收扣分
        val_scores = []
        for r in recent:
            pen = sum(5.0 for p in r.get("penalties", []) if any(k in str(p) for k in ["營收", "估值", "虧損", "衰退"]))
            val_scores.append(70.0 - pen)

        # 4. 產業動能 (Sector Momentum): 綜合信心與基底分之超額分量
        sector_scores = [c - b + 50.0 for c, b in zip(conf_scores, base_scores)]

        ic_overall = calc_spearman_rank_ic(conf_scores, actual_returns)
        ic_inst = calc_spearman_rank_ic(inst_scores, actual_returns)
        ic_smc = calc_spearman_rank_ic(smc_scores, actual_returns)
        ic_val = calc_spearman_rank_ic(val_scores, actual_returns)
        ic_sector = calc_spearman_rank_ic(sector_scores, actual_returns)

        # 權重收縮：基準權重 60% + 實證正 IC 導向調整 40% (負 IC 收縮至底線 0.05)
        raw_weights = {
            "institutional_chip": max(0.05, default_weights["institutional_chip"] * (1.0 + ic_inst)),
            "sector_industry": max(0.05, default_weights["sector_industry"] * (1.0 + ic_sector)),
            "smc_structure": max(0.05, default_weights["smc_structure"] * (1.0 + ic_smc)),
            "revenue_valuation": max(0.05, default_weights["revenue_valuation"] * (1.0 + ic_val))
        }
        tot_w = sum(raw_weights.values()) or 1.0
        final_weights = {k: round(v / tot_w, 3) for k, v in raw_weights.items()}

        result = {
            "status": "success",
            "sample_count": len(recent),
            "lookback_window": lookback,
            "rank_ic": {
                "overall_confidence": ic_overall,
                "institutional_chip": ic_inst,
                "sector_industry": ic_sector,
                "smc_structure": ic_smc,
                "revenue_valuation": ic_val
            },
            "factor_weights": final_weights,
            "baseline_weights": default_weights,
            "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }

        result["weights_persisted"] = True
        try:
            with open(target_path, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
        except Exception as e:
            # 2026-10-18 (靜默失敗可觀測化): 同 insufficient_data 分支，留下落盤狀態。
            result["weights_persisted"] = False
            result["persist_error"] = f"{type(e).__name__}: {e}"
            logger.warning(
                "dynamic_factor_weights PERSIST_FAILED path=%s error=%s: %s",
                target_path, type(e).__name__, e
            )

        return result

