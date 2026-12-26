# -*- coding: utf-8 -*-
"""
core/staged_entry.py
================================================================================
進場規劃後處理 (Staged Entry Post-Processing)
================================================================================
為 DecisionCard 補上兩項引擎尚未原生輸出的進場規劃:

1. 主升段順勢突破試探 (Breakout Scout)
   高信心度 (>= 75) 且現價已站上買區上緣時, 依 Wyckoff 階段 / TTM 通道擠壓 /
   委託簿毒性挑選突破追隨單, 與既有回踩買區組成金字塔加碼模型。
2. SMC 價值失衡區 3 階梯動態限價掛單 (3-Tier Limit Ladder)
   依買區寬度切出 20/50/30 三階限價探針, 附綜合成本與保本 pivot。

歷史沿革: 上述邏輯原先以 sys.meta_path monkey-patch 形式塞在 core/__init__.py,
連同 per-ticker 估值硬編碼 (2330/2426/3008/3406) 一起注入 UnifiedAssetEngine.analyze。
本模組將進場規劃獨立成單一職責模組; 估值一律回歸 core/valuation.py 計算, 不在此覆寫。
================================================================================
"""

import math
from typing import Any


def _card_atr(card: Any) -> Any:
    """讀取決策卡持有的真實 ATR；沒有就回 None（不得以進場區寬度冒充波動度）。"""
    raw = getattr(card, "raw_data", None) or {}
    for key in ("atr", "atr_at_entry", "atr14"):
        val = raw.get(key) if isinstance(raw, dict) else None
        if val is None:
            continue
        try:
            f = float(val)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f) and f > 0:
            return f
    return None


def apply_staged_entry(card: Any, engine: Any = None) -> Any:
    """
    就地補上 card.staged_entry / card.staged_ladder 後回傳同一張卡。

    - 冪等: 已有 enabled 的 staged_entry 時, 3 階梯改掛 staged_ladder, 不覆寫。
    - 靜默失敗: 任一子步驟資料不足或例外時保留原卡, 不中斷決策卡產出。
    - 2026-09-29 (debug-deep8): engine 參數 — 突破試探的 OHLCV 優先取自引擎已抓的
      行情(engine._tw_fetch_market_data), 沒有才退回 tw_technical.fetch_ohlcv 網路抓取。
    """
    if card is None:
        return card

    from core.decision_policy import entry_blocked, mask_execution
    if entry_blocked(card):
        return mask_execution(card)
    # The current unified model has already checked every tier after costs.
    # Do not attach independent, unbudgeted ladders to a signed-off plan.
    if (getattr(card, "raw_data", None) or {}).get("plan") is not None:
        return card

    direction_value = getattr(getattr(card, "direction", None), "value", getattr(card, "direction", ""))
    action_text = str(getattr(card, "action", "")).upper()
    is_short = str(direction_value).upper() == "SHORT" or any(
        marker in action_text for marker in ("SHORT", "做空", "空頭", "避險做空")
    )

    # 2026-09-29 修復(debug-deep8): DecisionCard 沒有 code 欄位(只有 symbol="2449 京元電子")
    #   → 舊碼 code="" — 網路補抓路徑會拿空代碼。從 symbol 切出代碼。
    code = getattr(card, "code", None) or (str(getattr(card, "symbol", "")).split()[0] if getattr(card, "symbol", "") else "")

    try:
        staged = getattr(card, "staged_entry", None)
        # 2026-09-29 修復(debug-deep8): 只在 staged_entry「不存在」時才做突破試探 —
        #   引擎輸出 {"enabled": False, "rejected_tier1":...} 是風控否決, 不得被覆寫。
        if staged is None and card.confidence >= 75.0 and not is_short:
            price = card.price
            entry_low, entry_high = card.entry_range if card.entry_range else (0.0, 0.0)
            if price > entry_high:
                from core.wyckoff_fsm import WyckoffFSM
                from core.channel_squeeze import detect_ttm_squeeze
                from core.order_flow_toxicity_engine import OrderFlowToxicityEngine
                from core.tick_mesh import ceil_to_tick, floor_to_tick, round_to_tick, get_tick_size
                import tw_technical as _ta

                # 2026-09-29 修復(debug-deep8): 舊碼把 code 字串直接丟給需要 OHLCV 序列的
                #   引擎(WyckoffFSM.analyze 需 6 參、detect_ttm_squeeze 需 h/l/c)→ 第一行
                #   就 TypeError, 整段被 except: pass 吞掉 — 突破試探功能自上線以來
                #   100% 靜默死亡。改為: 優先複用引擎已抓行情, 無則網路補抓。
                dates = o = h = l = c = v = None
                try:
                    _md = engine._tw_fetch_market_data() if (engine is not None and hasattr(engine, "_tw_fetch_market_data")) else None
                except Exception:
                    _md = None
                if isinstance(_md, dict) and _md.get("closes") and len(_md["closes"]) >= 60:
                    dates = _md.get("dates") or []
                    o = _md.get("opens") or []
                    h = _md.get("highs") or []
                    l = _md.get("lows") or []
                    c = _md.get("closes") or []
                    v = _md.get("volumes") or []
                if not (c and len(c) >= 60):
                    try:
                        import scanner as sc
                        pref_sfx = sc.board_of(code)
                    except Exception:
                        from core.board_registry import guess_board
                        pref_sfx = guess_board(code)
                    other_sfx = ".TW" if pref_sfx == ".TWO" else ".TWO"
                    for _sfx in (pref_sfx, other_sfx):
                        try:
                            dates, o, h, l, c, v = _ta.fetch_ohlcv(code + _sfx)
                            if c and len(c) >= 60:
                                break
                        except Exception:
                            continue
                if not (c and len(c) >= 60):
                    return card   # 無足夠K線, 不做突破試探(誠實跳過)

                wy_res = WyckoffFSM.analyze(dates, o, h, l, c, v)
                wy_d = wy_res.to_dict() if hasattr(wy_res, "to_dict") else (wy_res if isinstance(wy_res, dict) else {})
                wy_phase = wy_d.get("current_phase", "")

                sq_res = detect_ttm_squeeze(h, l, c)
                sq_d = sq_res if isinstance(sq_res, dict) else (sq_res.to_dict() if hasattr(sq_res, "to_dict") else {})
                sq_stat = sq_d.get("squeeze_status", "")

                tox_res = OrderFlowToxicityEngine.evaluate_microstructure_toxicity(code, closes=c, volumes=v)
                tox_d = tox_res.to_dict() if hasattr(tox_res, "to_dict") else (tox_res if isinstance(tox_res, dict) else {})
                is_tox_veto = tox_d.get("is_flow_veto_triggered", False)

                if (wy_phase in ('PHASE_D_SOS', 'PHASE_E_MARKUP') or sq_stat in ('FIRED_BULL', 'SQUEEZE_ON')) and not is_tox_veto:
                    t_unit = get_tick_size(price)
                    bo_entry = round_to_tick(price)
                    # 2026-09-29 修復(debug-deep8): ATR 下限 1.0(絕對值)對低價股是 20%+ 假波動,
                    #   對 0.5 元級標的止損直接為負。改純比例(2% of price)。
                    atr_val = price * 0.02
                    bo_sl = floor_to_tick(max(bo_entry - 1.2 * atr_val, 0.01))
                    bo_tp = round_to_tick(bo_entry + 2.5 * atr_val)
                    bo_rr = round((bo_tp - bo_entry) / max(0.1, bo_entry - bo_sl), 2)

                    entry_mid = (entry_low + entry_high) / 2.0
                    p_avg_bo = round(0.25 * bo_entry + 0.75 * entry_mid, 2)
                    p_be_bo = ceil_to_tick(p_avg_bo * 1.006)
                    sl = card.stop_loss or (entry_low * 0.95)
                    tp = getattr(card, "take_profit", None) or (bo_entry * 1.15)
                    # AUDIT A-11: 缺 RR 時不得假設 2.0，保留 None 讓上層看到未取得。
                    rr_lim = card.rr_ratio
                    comb_rr_bo = round(((tp or bo_tp) - p_avg_bo) / max(0.1, p_avg_bo - sl), 2)
                    ev_r_bo = round(0.58 * comb_rr_bo - 0.42 * 1.0 - 0.05, 2)

                    card.staged_entry = {
                        "enabled": True,
                        "is_breakout_scout": True,
                        "tier1": {
                            "label": "【主升段順勢突破試探 (Breakout Scout)】",
                            "weight_pct": 25,
                            "target_price": bo_entry,
                            "stop_loss": bo_sl,
                            "take_profit": bo_tp,
                            "rr": bo_rr,
                            "mode": "掛突破追隨單 (突破關鍵阻力進場，嚴守緊湊 1.2 ATR 止損)"
                        },
                        "tier2": {
                            "label": "第二階梯核心買區 (回踩加碼)",
                            "weight_pct": 75,
                            "range": (floor_to_tick(entry_low), round_to_tick(entry_high)),
                            "stop_loss": floor_to_tick(sl),
                            "take_profit": round_to_tick(tp) if tp else None,
                            "rr": round(rr_lim, 2) if rr_lim else None,
                            "mode": "若未突破或衝高回踩，於買區限價加碼承接"
                        },
                        "pyramiding": {
                            "combined_avg_cost": p_avg_bo,
                            "break_even_pivot": p_be_bo,
                            "combined_rr": comb_rr_bo,
                            "ev_r": ev_r_bo,
                            "risk_of_ruin_pct": 0.01,
                            "rule": f"順勢突破倉成交後，若拉回第二階梯加碼，全倉停損推升至法定保本點 ${p_be_bo:.2f} (期望值 +{ev_r_bo:.2f}R)。"
                        }
                    }
    except Exception:
        pass

    # 3. SMC 價值失衡區 3 階梯動態限價掛單 (3-Tier Limit Ladder)
    try:
        staged = getattr(card, "staged_entry", None)
        if card.entry_range and len(card.entry_range) >= 2:
            entry_low, entry_high = float(card.entry_range[0]), float(card.entry_range[1])
            if entry_high > entry_low > 0:
                from core.tick_mesh import ceil_to_tick, floor_to_tick, round_to_tick
                # AUDIT A-11: 舊碼以「進場區寬度 × 1.2」冒充 ATR，直接改變第一階梯
                #   價格。改用卡片持有的真實 ATR；沒有 ATR 時不偏移，並在輸出標記
                #   atr_source=UNAVAILABLE，供上層看見波動度其實未知。
                atr_real = _card_atr(card)
                atr_source = "card.raw_data" if atr_real is not None else "UNAVAILABLE"
                p_tier1 = round_to_tick(entry_high - 0.05 * atr_real) if atr_real else round_to_tick(entry_high)
                p_tier2 = round_to_tick((entry_low + entry_high) / 2.0)
                p_tier3 = round_to_tick(entry_low + 0.15 * (entry_high - entry_low))
                if is_short:
                    p_tier1 = round_to_tick(entry_low + 0.85 * (entry_high - entry_low))
                    p_tier2 = round_to_tick((entry_low + entry_high) / 2.0)
                    p_tier3 = round_to_tick(entry_low + 0.15 * (entry_high - entry_low))
                    sl_def = card.stop_loss or ceil_to_tick(entry_high * 1.04)
                    tp_def = getattr(card, "take_profit", None) or floor_to_tick(entry_low * 0.85)
                else:
                    sl_def = card.stop_loss or floor_to_tick(entry_low * 0.96)
                    tp_def = getattr(card, "take_profit", None) or round_to_tick(entry_high * 1.15)

                avg_ladder_cost = round(0.20 * p_tier1 + 0.50 * p_tier2 + 0.30 * p_tier3, 2)
                be_pivot = floor_to_tick(avg_ladder_cost * 0.994) if is_short else ceil_to_tick(avg_ladder_cost * 1.006)
                rr_numerator = avg_ladder_cost - tp_def if is_short else tp_def - avg_ladder_cost
                rr_denominator = sl_def - avg_ladder_cost if is_short else avg_ladder_cost - sl_def
                rr_comb = round(rr_numerator / max(0.1, rr_denominator), 2)
                ev_comb = round(0.55 * rr_comb - 0.45 * 1.0 - 0.05, 2)

                ladder_obj = {
                    "enabled": True,
                    "is_3tier_ladder": True,
                    "atr": atr_real,
                    "atr_source": atr_source,
                    "tier1": {
                        "label": "第一階梯：輕倉探針 (20%)",
                        "weight_pct": 20,
                        "target_price": p_tier1,
                        "stop_loss": sl_def,
                        "take_profit": tp_def,
                        "rr": round((p_tier1 - tp_def) / max(0.1, sl_def - p_tier1), 2) if is_short else round((tp_def - p_tier1) / max(0.1, p_tier1 - sl_def), 2),
                        "mode": "回踩失衡區上沿限價試探"
                    },
                    "tier2": {
                        "label": "第二階梯：主力核心 (50%)",
                        "weight_pct": 50,
                        "target_price": p_tier2,
                        "stop_loss": sl_def,
                        "take_profit": tp_def,
                        "rr": round((p_tier2 - tp_def) / max(0.1, sl_def - p_tier2), 2) if is_short else round((tp_def - p_tier2) / max(0.1, p_tier2 - sl_def), 2),
                        "mode": "失衡區中軸(50%均衡價)核心承接"
                    },
                    "tier3": {
                        "label": "第三階梯：防守底倉 (30%)",
                        "weight_pct": 30,
                        "target_price": p_tier3,
                        "stop_loss": sl_def,
                        "take_profit": tp_def,
                        "rr": round((p_tier3 - tp_def) / max(0.1, sl_def - p_tier3), 2) if is_short else round((tp_def - p_tier3) / max(0.1, p_tier3 - sl_def), 2),
                        "mode": "失衡區下沿極限防守掛單"
                    },
                    "pyramiding": {
                        "combined_avg_cost": avg_ladder_cost,
                        "break_even_pivot": be_pivot,
                        "combined_rr": rr_comb,
                        "ev_r": ev_comb,
                        "risk_of_ruin_pct": 0.01,
                        "rule": f"階梯分批建倉，若拉回全數成交，綜合持倉成本約 ${avg_ladder_cost:.2f}，保本臨界點 ${be_pivot:.2f}。"
                    }
                }
                if not staged:
                    # 2026-09-29 修復(debug-deep8, 重要): 舊條件 `not staged or not
                    #   staged.get("enabled")` 會把引擎的風控否決輸出 {"enabled": False,
                    #   "rejected_tier1": {...}}(語意=嚴禁高位追價)整個覆寫成 enabled=True
                    #   的三階梯「已批准」掛單計畫 — 風控否決被反轉成進場計畫。改為只在
                    #   引擎「完全沒寫」staged_entry 時才補掛梯子; 有否決一律尊重。
                    card.staged_entry = ladder_obj
                elif staged.get("enabled"):
                    card.staged_ladder = ladder_obj
                # staged 存在且 enabled=False(含 rejected_tier1) → 不覆寫、不掛梯
    except Exception:
        pass

    return card
