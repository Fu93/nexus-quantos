#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / tradeplan.py
「交易計畫生成器」- 用系統既有技術分析數據, 自動輸出 買點/止盈(TP)/停損(SL)/倉位/盈虧比/分批計畫

框架: 萃取 Brent Penfold《交易聖經》(trading-plan-generator skill) 的交易總則
  - 單筆風險 ≤ 帳戶2% (硬規則)
  - 盈虧比 ≥2:1 (理想3:1)
  - 永遠帶止損, 止損設在關鍵支撐下方
  - 預案三步驟: 趨勢確認 → 回撤價位 → 確認K線
  - 分批: 首批/突破加碼/目標1減倉/目標2清倉

用法:
  python3 tradeplan.py 6907          # 台股
  python3 tradeplan.py 6907 1000000  # 指定帳戶資金100萬
  python3 tradeplan.py BTC-USD
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, math
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# [SSOT 門面整合] 導出策略權威風控與倉位規模計算函式，統一全系統部位演算法
try:
    from taiwan_strategy.risk.position_sizing import (
        calc_atr_position_size,
        calc_kelly_confidence_multiplier,
        calc_portfolio_risk_budget_sizing,
        calc_kelly_size,
        calc_risk_parity_weights,
    )
except ImportError:
    pass

# ── P0 風控: 帳戶級硬斷路器 ──
# 2026-09-30 修復(debug-deep11): 舊碼 except ImportError 靜默把 _CIRCUIT_BREAKER 設 None,
#   連一聲都不吭 → 帳戶級 L2 日損 8% / L3 週損 12% 熔斷可整條消失且零輸出。
#   改為大聲告警 (Fail-Open 仍保留, 但不可靜默)。
_CIRCUIT_BREAKER_UNAVAILABLE = False
try:
    from core.circuit_breaker import CircuitBreaker
    _CIRCUIT_BREAKER = CircuitBreaker()
except Exception as _cb_import_err:   # ImportError 只是其中一種 (sys.path/模組本身壞掉同樣會炸)
    _CIRCUIT_BREAKER = None
    _CIRCUIT_BREAKER_UNAVAILABLE = True
    print(f"\033[91m[風控降級] 帳戶級硬斷路器載入失敗 ({type(_cb_import_err).__name__}: {_cb_import_err})"
          f" — 日損/週損熔斷本輪不生效, 其餘風控仍照常計算\033[0m")

def _struct_batch(struct_score=None):
    """分批由結構分數驅動(2026-08-18, TV台灣版研究#1)。
    取代固定 1/3。結構強(≥60)→首批大/加碼積極; 中(40-60)→標準; 弱(<40)→小倉等確認。
    回傳批次列表: 首批建倉(_b1%)→站穩MA60加碼(_ba%)→TP1減_ hal→TP2清倉。"""
    try:
        ss = struct_score if struct_score is not None else 50
        if ss >= 60:   _b1, _ba, _lab = 40, 20, "結構強(積極建倉)"
        elif ss >= 40: _b1, _ba, _lab = 30, 10, "結構中(標準)"
        else:          _b1, _ba, _lab = 20, 20, "結構弱(小倉等確認)"
    except Exception:
        _b1, _ba, _lab = 30, 10, "結構?"
    return [
        {"condition": f"首批(確認K線)·{_lab}", "action": "建倉", "pct": _b1},
        {"condition": "站穩MA60", "action": "加碼", "pct": _ba},
        {"condition": "TP1", "action": "減倉", "pct": -(_b1//2)},
        {"condition": "TP2", "action": "清倉", "pct": -1},
    ]


def build_trade_plan(price, supports, resistances, ma60, boll_low, boll_up,
                     fib, signal, capital=1_000_000, trend="oscillating",
                     is_crypto=False, trailing=None, adx=None, winrate_cap=None,
                     combo=None, drawdown_pct=None, system_stop_level=None,
                     week_trend=None, strategy_type="主策略", avg_hold_days=None,
                     min_rr=1.5, atr_value=None, confirmation=None,
                     alt_scenario=None, invalidation=None, struct_score=None,
                     allow_odd_lot=None):
    """
    依技術數據生成交易計畫
    price: 現價
    supports/resistances: 支撐壓力列表(升序)
    ma60/boll_low/ultra: 均線/布林
    fib: 費波納奇回撤 dict
    signal: 三維投票方向
    trailing: (新增) dict from trailing_stop.trailing_stop(direction='long')
              含 chandelier/supertrend/supertrend_dir/atr
              當多頭追蹤位有效且比「支撐下2%」更貼近時優先採用(替代固定%停損)
    """
    # ── 共用集層框欄位計算 (wait/chase/正常三分支都帶) ──
    def _disc():
        d = {}
        if combo:
            _n = combo.get('holdings'); _sec = combo.get('sector_pct'); _tag = combo.get('sector_tag','?')
            _notes = []
            if _n is not None: _notes.append(f"持倉{_n}隻({'≤7 OK' if _n<=7 else '[WARN]>7 超限'})")
            if _sec is not None: _notes.append(f"板塊[{_tag}]權重{_sec:.0f}%({'≤50% OK' if _sec<=50 else '[WARN]>50% 超限'})")
            d['combo_check'] = " | ".join(_notes) if _notes else None
        else:
            d['combo_check'] = None
        if drawdown_pct is not None:
            if drawdown_pct < 10: d['drawdown'] = f"回撤{drawdown_pct:.1f}% (輕度) 可正常開新倉"
            elif drawdown_pct < 15: d['drawdown'] = f"回撤{drawdown_pct:.1f}% (中度) 停止開新倉"
            else: d['drawdown'] = f"回撤{drawdown_pct:.1f}% (重度) 停止交易10-20日"
        else: d['drawdown'] = None
        if system_stop_level is not None:
            d['system_stop'] = ("[空] 權益已跌破系統終止點, 停止新倉" if price < system_stop_level
                                else "[多] 權益在系統終止點之上, 可交易")
        else: d['system_stop'] = None
        d['scenario'] = "黑天鵝/跳空/漲跌停: 以實際成交價市價止損, 嚴禁攤平加倉; 若無流動性則等開盤第一根重新評估"
        d['time_stop'] = (f"若{avg_hold_days}日內無實質收益(按計畫方向), 重新評估; 趨勢未變可續抱, 趨勢反轉立即出場"
                          if avg_hold_days is not None else None)
        d['strategy_type'] = strategy_type
        d['week_trend'] = week_trend if week_trend else "(未提供周線)"
        return d
    _disc_fields = _disc()

    # 訊號偏空(下降趨勢)時: 下跌趨勢不接刀, 做多需等止跌確認, 只給觀察位
    if ('賣出' in signal or '(偏空)' in signal) and trend=="下降趨勢":
        plan = {
            "mode": "wait",
            "entry_range": None, "entry_price": None,
            "stop_loss": None, "tp1": None, "tp2": None,
            "trend": trend, "signal": signal,
            "levels": {
                "support": [round(s,1) for s in supports],
                "resistance": [round(r,1) for r in resistances],
                "ma60": round(ma60,1) if ma60 else None,
                "boll_low": round(boll_low,1), "boll_up": round(boll_up,1),
            },
            "watch": f"空头下跌中勿接刀: 等待价格止跌并站稳(如出现锤子/吞没确认K + 放量), 同时需站回 MA60({round(ma60,1) if ma60 else 'N/A'}) 才考虑做多",
            "stop_plan": f"跌破最近支撑{round(supports[-1],1) if supports else 'N/A'} 加速下探, 回避; 站上{round(resistances[0],1) if resistances else 'N/A'}才转观察做多",
        }
        plan.update(_disc_fields)
        return plan
    # 正常做多計畫: 支撐/壓力定義
    sup_line = supports[-1] if supports else boll_low  # 最近支撐
    res_line = resistances[0] if resistances else boll_up  # 最近壓力
    # 目標/止損
    tp1 = res_line
    tp2 = fib.get(0.618, res_line*1.1) if price<fib.get(0.618,res_line) else res_line*1.08
    # 止損: 預設「最近支撐下方 2%」(留緩衝防假跌破)
    stop = sup_line * 0.98
    stop_mode = "fixed2%"
    # ── TV框架5: 結構止損 + ATR下限 sanity check(止損不可比進場價±1xATR更近, 防雜訊掃損) ──
    # 多單止損在下方: 若結構止損離進場 < 1xATR(太近), 下移到 ATR 下限(放寬, 防被雜訊掃)
    _atr_min = None
    if atr_value and atr_value > 0:
        _atr_floor = price - atr_value  # 多單 ATR 下限位
        if stop > _atr_floor:  # 結構止損比 ATR 下限更高(=離進場更近) → 需放寬到 ATR 下限
            _atr_min = round(_atr_floor, 1)
    if _atr_min:
        stop = _atr_min
        stop_mode = f"ATR下限(1xATR, 距{atr_value:.1f})"
    # ── V2 進階: ATR 追蹤止損 (Chandelier) 若有效, 優先採用更貼近的追蹤位 ──
    if trailing and trailing.get('chandelier') and trailing.get('supertrend_dir')=='多頭':
        _ce = trailing['chandelier']
        # 多頭追蹤位必須在現價下方(才有效) 且 高於固定2%位(更貼近, 保護更多利潤)
        if _ce < price and _ce > stop:
            stop = _ce
            stop_mode = f"ATR追蹤({trailing.get('atr_pct',0):.1f}%現價)"
    entry = price  # 現價附近進場(等待回撤更佳)
    # 盈虧比
    reward = tp1 - entry; risk = entry - stop
    rr = reward/risk if risk>0 else 0
    # 追高判定: 盈虧比<1 表示現價離支撐遠、離壓力近, 追高不划算 → 轉等待回撤
    if rr < 1:
        plan = {
            "mode": "chase",
            "trend": trend, "signal": signal,
            "levels": {
                "support": [round(s,1) for s in supports],
                "resistance": [round(r,1) for r in resistances],
                "ma60": round(ma60,1) if ma60 else None,
                "boll_low": round(boll_low,1), "boll_up": round(boll_up,1),
            },
            "chase_warn": f"現價{price:.1f} → 盈虧比僅{rr:.2f}:1(reward{reward:.1f}/risk{risk:.1f}), 追高不划算",
            "watch": f"建議等待回撤至支撐區 {round(sup_line,1)}~{round(max(sup_line*1.04,stop),1)} 再評估, 或待突破壓力{round(res_line,1)}後回踩確認; 現價附近進場違反盈虧比紀律",
            # 2026-09-30 修復(debug-deep11): 這條分支是「不可執行」語意 (現價進場違反紀律),
            #   但舊碼沒有任何旗標, 上層無從判斷。加上與主分支同名的執行閘。
            "risk_reward": round(rr, 2),
            "discipline_block": True,
            "execution_blocked": True,
            "block_reasons": [f"現價進場盈虧比僅 {rr:.2f}:1 (<1:1), 違反盈虧比紀律, 禁止於現價開倉"],
            "shares": 0,
            "invest_amount": 0.0,
        }
        plan.update(_disc_fields)
        return plan
    # ── P0: 帳戶級斷路器閘門 ──
    if _CIRCUIT_BREAKER:
        _tt = 'crypto' if is_crypto else 'tw_stock'
        _cb_ok, _cb_reason = _CIRCUIT_BREAKER.check_pre_trade(capital, trade_type=_tt)
        if not _cb_ok:
            print(f"\033[91m[緊急警戒] [斷路器] {_cb_reason} — 交易計劃已凍結\033[0m")
            return {"blocked": True, "reason": _cb_reason, "breaker": True}
    # 單筆風險: 預設 0.5% SSOT (可由環境變數 RISK_PCT_PER_TRADE 覆寫)
    from core.trading_constants import DASHBOARD_RISK_BUDGET_PCT
    _default_risk = DASHBOARD_RISK_BUDGET_PCT

    try:
        _risk_pct = float(os.environ.get("RISK_PCT_PER_TRADE", str(_default_risk)))
    except (ValueError, TypeError):
        _risk_pct = _default_risk
    risk_amount = capital * max(0.001, min(0.10, _risk_pct))
    # ── 紀律框架: 預期值(expectation) 用 discipline.winrate_cap 或傳入值 ──
    # 註: discipline.final_decision 的實際呼叫移到 winrate_cap 解析之後 (下方),
    #     因為它內部會做 winrate_cap*100 運算 — 在 winrate_cap 還是 None 時呼叫必拋 TypeError。
    if winrate_cap is None:
        # 依 ADX(若有) 估勝率上限: 弱趨勢/盤整較低, 強趨勢較高
        try:
            if adx is not None:
                if adx >= 25: winrate_cap = 0.5
                elif adx >= 20: winrate_cap = 0.45
                elif adx >= 15: winrate_cap = 0.4
                else: winrate_cap = 0.35
            else:
                winrate_cap = 0.4
        except Exception:
            winrate_cap = 0.4
    # 2026-09-30 修復(debug-deep11): discipline 紀律閘 — 舊碼呼叫位置在 winrate_cap 解析
    #   「之前」且參數數量錯誤 (簽章 6 參數), 每次必拋 TypeError 被 except 吞掉 →
    #   discipline 整套閘門在台股下單路徑零執行。現在於 winrate_cap 就緒後正確呼叫。
    _discipline_note = None
    # 2026-09-30 修復(debug-deep11): discipline.final_decision 實際回傳 4 元組
    #   (direction, winrate, ok, reason) — 舊碼寫成 3 個變數, 與「參數數量錯誤」、
    #   「呼叫位置早於 winrate_cap 解析」疊加, 這條紀律閘從未真正執行過。
    try:
        import discipline
        _d = discipline.final_decision(
            signal, winrate_cap, adx, rr > min_rr, ("crypto" if is_crypto else "tw_stock"),
            level=(None if adx is not None else "未評級"),
        )
        _sig, _wr, _ok, _why = _d[0], _d[1], _d[2], _d[3]
        _discipline_direction, _discipline_reason = _sig, _why
    except Exception as _d_err:
        _sig, _wr, _ok, _why = None, None, None, None
        _discipline_direction, _discipline_reason = None, None
        _discipline_note = f"discipline 閘門未執行 ({type(_d_err).__name__}: {_d_err})"
        print(f"\033[91m[風控降級] {_discipline_note} — 僅以本檔 RR 紀律閘為準\033[0m")
    if allow_odd_lot is None:
        allow_odd_lot = os.environ.get("ALLOW_ODD_LOT", "1").strip().lower() not in ("0", "false", "f", "no")

    # 統一調用 RiskBudgetEngine 計算部位大小
    if risk > 0 and entry > 0 and stop > 0:
        from core.risk_budget import RiskBudgetEngine
        pos_calc = RiskBudgetEngine.calculate_position(
            capital=capital,
            entry_price=entry,
            stop_price=stop,
            risk_pct=_risk_pct,
            max_position_pct=0.20,
            allow_odd_lot=allow_odd_lot,
            is_crypto=is_crypto
        )
        shares = pos_calc.shares
        _risk_wanted = shares > 0
    elif risk > 0:
        raw_shares = risk_amount / risk
        shares = int(raw_shares) if (allow_odd_lot or is_crypto) else int(raw_shares // 1000) * 1000
        _risk_wanted = shares > 0
    else:
        shares = 0
        _risk_wanted = False
    if entry <= 0:
        return {'execution_blocked': True, 'reason': '無法取得進場價'}
    invest = shares * entry
    if invest > capital:  # 防投入超預算
        if is_crypto or allow_odd_lot:
            shares = int(capital / entry)
        else:
            shares = int(capital / entry / 1000) * 1000
        invest = shares * entry
    # 單票倉位上限 預設 20% (Penfold 硬規則, 可由環境變數 MAX_POSITION_PCT 覆寫):
    try:
        _max_pos_pct = float(os.environ.get("MAX_POSITION_PCT", "0.20"))
    except (ValueError, TypeError):
        _max_pos_pct = 0.20
    cap_invest = capital * max(0.01, min(1.0, _max_pos_pct))
    if invest > cap_invest:
        if is_crypto or allow_odd_lot:
            shares = int(cap_invest / entry)
        else:
            shares = int(cap_invest / entry / 1000) * 1000
        invest = shares * entry
        pos_capped = True
    else:
        pos_capped = False
    lot_size = (1 if (is_crypto or allow_odd_lot) else 1000)
    lot_too_small = bool(shares == 0 and _risk_wanted)
    if invest > cap_invest + 1e-9:
        shares = 0
        invest = 0.0
        pos_capped = True
        lot_too_small = True
    reward = tp1 - entry; risk = entry - stop
    rr = reward/risk if risk>0 else 0
    # ── 預期值 expectation = winrate_cap × RR − (1 − winrate_cap) ──
    try:
        expectation = round(winrate_cap*rr - (1-winrate_cap), 2)
    except Exception:
        expectation = None
    # ── 紀律閘門: 盈虧比未達 min_rr → discipline_block ──
    discipline_block = bool(rr < min_rr)
    block_reasons = []
    if discipline_block:
        block_reasons.append(f"盈虧比 {rr:.2f}:1 未達紀律門檻 {min_rr}:1")
    if lot_too_small:
        if not is_crypto and not allow_odd_lot:
            block_reasons.append(f"整股模式下帳戶規模不足以在 20% 單票倉位上限內成立 1 手(1,000股)部位 (資本 {capital:,.0f})")
        else:
            block_reasons.append(f"帳戶規模或風控額度不足以買入 1 股 (資本 {capital:,.0f}, 入場價 {entry:,.1f})")
    execution_blocked = bool(block_reasons)
    plan = {
        "entry_range": [round(min(entry, sup_line),1), round(entry,1)],
        "entry_price": round(entry,1),
        "stop_loss": round(stop,1),
        "tp1": round(tp1,1),
        "tp2": round(tp2,1),
        "stop_mode": stop_mode,
        "risk_reward": round(rr,2),
        "risk_amount": round(risk_amount,0),
        "shares": shares,
        "invest_amount": round(invest,0),
        "position_pct": round(invest/capital*100,1) if capital else 0,
        # 2026-09-30 (debug-deep11): 下單執行層級的總閘。上層 (analyze.py / 儀表板 / 券商
        #   委託單產生) 一律以這個旗標判斷, 不得只讀 discipline_block 當提示字串。
        "execution_blocked": execution_blocked,
        "block_reasons": block_reasons,
        "levels": {
            "support": [round(s,1) for s in supports],
            "resistance": [round(r,1) for r in resistances],
            "ma60": round(ma60,1) if ma60 else None,
            "boll_low": round(boll_low,1),
            "boll_up": round(boll_up,1),
        },
        "trend": trend,
        "signal": signal,
        "pos_capped": pos_capped if "pos_capped" in dir() else False,
        # ── 分層吸收自 trading-plan-generator 的紀律框架 ──
        "expectation": expectation,
        "winrate_cap": winrate_cap,
        "discipline_block": discipline_block,
        # ── 分批由結構驅動(2026-08-18, TV台灣版研究#1): 結構強→積極/中→標準/弱→小倉等確認 ──
        "batch_plan": _struct_batch(struct_score),
        # ── TV框架: No confirmation no trade / 情境規劃/失效(實盤校準 2026-08-18) ──
        "confirmation": confirmation if confirmation else "等待確認",
        "confirmation_hint": ("價到進場區＋低週期確認(rejection/MSS/CHoCH/放量K) 才算確認進場; 未確認不追高 (TV鐵律: No confirmation, no trade)"),
        "alt_scenario": alt_scenario or f"若跌破止損{round(stop,1) if stop else 'N/A'}或現價走弱, 轉觀望/反彈至{round(res_line,1) if res_line else 'N/A'}再評估",
        "invalidation": invalidation or f"收盤跌破 {round(stop,1) if stop else 'N/A'} = 分析失效(結構破壞), 離場"
    }
    # 補齊紀律框欄位 (组合/回撤/系统终止/情境/时间止损/策略/周线)
    plan.update(_disc_fields)
    # 盈虧比未達標警示
    if rr < 2:
        plan["warning"] = f"盈虧比只有 {rr:.1f}:1, 未達 Penfold 建議的≥2:1; 建議等更接近支撐再進場, 或降低倉位"
    else:
        plan["warning"] = f"盈虧比 {rr:.1f}:1 達標 (≥2:1)"
    return plan


def build_trade_plan_from_macd(
    macd_signal: dict,
    capital: float = 1_000_000.0,
    risk_pct: float = 0.005,
    is_crypto: bool = False,
    allow_odd_lot: bool = True
) -> dict:
    """
    依據《MACD 技術分析與交易策略規格》將 MACD 策略候選/確認訊號轉化為高執行力交易計畫。
    進場點為突破 key_high，防守點為 key_low - 1.0 * ATR，單筆風險預算 0.5% (可自訂)。
    """
    entry = macd_signal.get("entry_trigger") or macd_signal.get("key_high", 0.0)
    stop = macd_signal.get("stop_price", 0.0)
    if entry <= 0 or stop <= 0 or entry <= stop:
        return {"execution_blocked": True, "reason": "MACD 點位異常 (entry <= stop)"}

    from core.risk_budget import RiskBudgetEngine
    pos_res = RiskBudgetEngine.calculate_position(
        capital=capital,
        entry_price=entry,
        stop_price=stop,
        risk_pct=risk_pct,
        max_position_pct=0.20,
        allow_odd_lot=allow_odd_lot,
        is_crypto=is_crypto
    )
    if pos_res.is_blocked:
        return {"execution_blocked": True, "reason": pos_res.block_reason}

    shares = pos_res.shares
    invest = pos_res.invest_amount
    risk_per_share = pos_res.risk_per_share
    tp1 = round(entry + 1.5 * risk_per_share, 2)
    tp2 = round(entry + 2.5 * risk_per_share, 2)
    rr = round((tp1 - entry) / max(0.01, risk_per_share), 2)

    return {
        "strategy": "MACD_SPEC_V1",
        "active_strategies": macd_signal.get("active_strategies", []),
        "symbol_status": macd_signal.get("symbol_status", "SIGNAL_PENDING"),
        "entry_price": entry,
        "entry_trigger": entry,
        "stop_loss": stop,
        "tp1": tp1,
        "tp2": tp2,
        "risk_reward": rr,
        "shares": shares,
        "invest_amount": round(invest, 0),
        "position_pct": round(invest / capital * 100.0, 1) if capital else 0.0,
        "key_high": macd_signal.get("key_high"),
        "key_low": macd_signal.get("key_low"),
        "atr": macd_signal.get("atr"),
        "execution_blocked": False,
        "confirmation_hint": f"收盤突破關鍵K高點 {entry} 成立多頭進場，次根開盤成交；若收盤跌破 {macd_signal.get('key_low')} 立即失效作廢。"
    }


def compute_expectation(winrate_cap, rr):
    """預期值 = 勝率×盈虧比 − (1−勝率)。>0 才值得進場。"""
    try:
        return round(winrate_cap*rr - (1-winrate_cap), 2)
    except Exception:
        return None


def build_checklist(plan):
    """下單前檢查清單（分層吸收自 trading-plan-generator 的 12 項檢查）。
    不足/未傳入的標「未提供→人工確認」而非硬編 N/A（防幻覺原則）。"""
    items = []
    combo = plan.get('combo_check')
    items.append(("組合層", "同時持倉 ≤7 隻", combo or "未提供→人工確認"))
    items.append(("組合層", "板塊權重 ≤50%", combo or "未提供→人工確認"))
    mode = plan.get('mode', '')
    items.append(("預案", "趨勢已確認(不逆勢)", plan.get('trend') or "未提供"))
    rr_ok = "--"
    if mode == "wait": rr_ok = "[禁止]等待"
    elif mode == "chase": rr_ok = "[WARN]追高"
    elif plan.get('risk_reward') is not None: rr_ok = f"{plan['risk_reward']}:1"
    items.append(("預案", "回撤/進場區合理(不追高)", rr_ok))
    items.append(("計畫", "進場區/SL/TP1/TP2 已設", "[OK]" if plan.get('entry_price') else "wait/chase"))
    items.append(("計畫", "永遠帶止損", f"{plan.get('stop_loss')}({plan.get('stop_mode','')})" if plan.get('stop_loss') else "wait/chase"))
    items.append(("資金", "單筆風險 ≤2%", f"{plan.get('risk_amount','?')}"))
    items.append(("資金", "盈虧比達標", f"{plan.get('risk_reward')}:1 {'[OK]' if not plan.get('discipline_block') else '[WARN]未達'}"))
    items.append(("系統", "回撤層級未觸停", plan.get('drawdown') or "未提供→人工確認"))
    items.append(("系統", "權益在系統終止點上", plan.get('system_stop') or "未提供→人工確認"))
    exp = plan.get('expectation')
    items.append(("心理", "為預期值交易(非情緒)", "[OK]" if (exp is not None and exp > 0) else "[WARN]觀察"))
    return items


def build_journal_entries(plan):
    """持倉日誌初始列（供每日更新）。"""
    from datetime import date
    today = date.today().isoformat()
    rows = []
    if plan.get('entry_price'):
        rows.append({"date": today, "price": plan['entry_price'], "event": "進場", "status": "持倉"})
        rows.append({"date": "", "price": plan.get('stop_loss'), "event": "止損(SL)", "status": "待觸發"})
        rows.append({"date": "", "price": plan.get('tp1'), "event": "目標1(減倉)", "status": "待觸發"})
        rows.append({"date": "", "price": plan.get('tp2'), "event": "目標2(清倉)", "status": "待觸發"})
    else:
        rows.append({"date": today, "price": "", "event": "觀察(未進場)", "status": plan.get('mode', 'wait')})
    return rows


def to_markdown(asset, plan, capital):
    """輸出 TPG 風格的書面交易計畫模板(含檢查單+日誌+分批), 兼顧即時與可歸檔。"""
    L = []
    L.append(f"# {asset} 交易計畫 ({plan.get('strategy_type', '主策略')})")
    L.append(f"- 趨勢: {plan.get('trend')} | 訊號: {plan.get('signal')} | 周線: {plan.get('week_trend')}")
    mode = plan.get('mode')
    if mode == 'wait':
        L.append(f"\n[禁止] 空頭下跌, 未達做多條件:\n> {plan.get('watch')}")
    elif mode == 'chase':
        L.append(f"\n[WARN] 追高警告:\n> {plan.get('chase_warn')}")
    else:
        L.append(f"- 進場區: {plan['entry_range']} | SL: {plan['stop_loss']}({plan.get('stop_mode')}) | TP1: {plan['tp1']} TP2: {plan['tp2']}")
        L.append(f"- 盈虧比: {plan.get('risk_reward')}:1 | 預期值: {plan.get('expectation')} | 風險額: {plan.get('risk_amount')} (帳戶{capital:,.0f})")
        L.append(f"- 倉位: {plan.get('shares')}股 / {plan.get('invest_amount'):,.0f}元 / {plan.get('position_pct')}%")
        L.append("\n## 分批計畫")
        for b in plan.get('batch_plan', []):
            act = "賣出" if b['pct'] < 0 else "買入"
            L.append(f"- {b['condition']}: {act} {abs(b['pct'])}/3")
    L.append("\n## 紀律檢查")
    for layer, item, val in build_checklist(plan):
        L.append(f"- [{layer}] {item}: {val}")
    L.append("\n## 情境/時間止損")
    if plan.get('confirmation'): L.append(f"- 確認狀態: {plan['confirmation']}")
    if plan.get('alt_scenario'): L.append(f"- 替代情境: {plan['alt_scenario']}")
    if plan.get('invalidation'): L.append(f"- 失效條件: {plan['invalidation']}")
    if plan.get('scenario'): L.append(f"- {plan['scenario']}")
    if plan.get('time_stop'): L.append(f"- {plan['time_stop']}")
    L.append("\n## 持倉日誌")
    L.append("| 日期 | 價格 | 事件 | 狀態 |")
    L.append("|---|---|---|---|")
    for r in build_journal_entries(plan):
        L.append(f"| {r['date']} | {r['price']} | {r['event']} | {r['status']} |")
    L.append("\n---\n[WARN] 僅供參考非投資建議 | 永遠帶止損 | 為預期值交易")
    return "\n".join(L)


def print_plan(asset, plan, capital):
    print(f"\n{'═'*52}\n  {asset} 交易計畫 (Penfold《交易聖經》框架)\n{'═'*52}")
    print(f"\n[趨勢] {plan.get('trend')} | 訊號: {plan.get('signal')}")
    if plan.get('mode')=='wait':
        # 等待模式(空头勿接刀)
        print(f"\n[禁止] 空頭下跌趨勢, 未達做多條件 → 等待止跌確認")
        print(f"   {plan.get('watch')}")
        print(f"   {plan.get('stop_plan')}")
        lv=plan['levels']
        print(f"\n[觀察位] 支撐{lv['support']} 壓力{lv['resistance']} MA60={lv['ma60']} 布林[{lv['boll_low']}~{lv['boll_up']}]")
        print(f"\n[進場觸發] 需出現止跌確認(反轉K線+放量) 且 站回 MA60 才轉多單評估")
    elif plan.get('mode')=='chase':
        # 追高警告
        print(f"\n[WARN] 追高警告: 現價已離支撐區過遠, 此時進場盈虧比極差")
        print(f"   {plan.get('chase_warn')}")
        print(f"   {plan.get('watch')}")
        lv=plan['levels']
        print(f"\n[關鍵位] 支撐{lv['support']} 壓力{lv['resistance']} MA60={lv['ma60']} 布林[{lv['boll_low']}~{lv['boll_up']}]")
    else:
        print(f"\n[進場] 建議區間: {plan['entry_range'][0]} ~ {plan['entry_range'][1]} (回撤到支撐更佳)")
        print(f"[止損 SL] {plan['stop_loss']}  ({plan.get('stop_mode','固定支撐下2%')})")
        print(f"[止盈 TP1] {plan['tp1']} | [TP2] {plan['tp2']}  (分批了結)")
        print(f"[盈虧比] {plan['risk_reward']}:1  {plan['warning']}")
        # 2026-09-30 修復(debug-deep11): 執行閘的大聲提示 — 舊碼 discipline_block 只印
        #   一行「未達 min_rr」就繼續把部位/進場區當可執行輸出。
        if plan.get('execution_blocked'):
            print(f"\n\033[91m[禁止開倉] 本計畫未通過執行閘, 不得據此下單:\033[0m")
            for _r in (plan.get('block_reasons') or []):
                print(f"   - {_r}")
        exp = plan.get('expectation')
        if exp is not None:
            print(f"[預期值] {exp:+.2f} (勝率上限{plan.get('winrate_cap',0.4):.0%}) {'[OK]>0可進' if exp>0 else '[WARN]≤0 勝率未足'}")
        if plan.get('discipline_block'):
            print(f"[空] 紀律閘門: 盈虧比{plan['risk_reward']:.1f} 未達 min_rr 門檻")
        print(f"\n[倉位-單筆風險2%規則] 帳戶{capital:,.0f} → 風險額{plan['risk_amount']:,.0f}")
        print(f"  可買 {plan['shares']:,} 股, 投入 {plan['invest_amount']:,.0f} 元, 佔倉位 {plan['position_pct']}%")
        _bp = plan.get('batch_plan', [])
        _bs = [b for b in _bp if b['action']=='建倉']
        _ba = [b for b in _bp if b['action']=='加碼']
        _b1 = _bs[0]['pct'] if _bs else 33
        _ba_pct = _ba[0]['pct'] if _ba else 0
        print(f"\n[分批計畫] 首批{plan['shares']*_b1//100:,}股({_b1}%,確認時) → 站穩MA60加碼{_ba_pct}% → TP1減1/{max(1,round(100/max(1,_b1)))} → TP2清倉")
        lv=plan['levels']
        print(f"\n[關鍵位] 支撐{lv['support']} 壓力{lv['resistance']} MA60={lv['ma60']} 布林[{lv['boll_low']}~{lv['boll_up']}]")
        # ── 紀律框架輸出 (分層吸收) ──
        if plan.get('combo_check'): print(f"\n[組合] {plan['combo_check']}")
        if plan.get('drawdown'): print(f"[回撤] {plan['drawdown']}")
        if plan.get('system_stop'): print(f"[系統終止] {plan['system_stop']}")
        if plan.get('scenario'): print(f"[情境] {plan['scenario']}")
        if plan.get('time_stop'): print(f"[時間止損] {plan['time_stop']}")
        print(f"[注意] {plan.get('strategy_type','主策略')} | 周線: {plan.get('week_trend','(未提供)')}")
        if plan.get('confirmation'):
            print(f"[目標] 確認狀態: {plan['confirmation']} — {plan.get('confirmation_hint','')}")
        if plan.get('alt_scenario'):
            print(f" 替代情境: {plan['alt_scenario']}")
        if plan.get('invalidation'):
            print(f"[禁止] 失效條件: {plan['invalidation']}")
        print(f"\n┌─ 下單前檢查清單 ─┐")
        for layer, item, val in build_checklist(plan):
            print(f"  [{layer}] {item}: {val}")
        print(f"└{'─'*20}┘")
    print(f"\n[WARN] 僅供參考非投資建議 | 永遠帶停損 | 心理: 為預期值交易, 不為預期利潤")
    print(f"{'═'*52}")

if __name__=="__main__":
    if len(sys.argv)<2:
        print("用法: python3 tradeplan.py 6907 [帳戶資金] [--markdown]")
        print("      python3 tradeplan.py BTC-USD [--markdown]"); sys.exit(1)
    _md = "--markdown" in sys.argv
    assets = [a for a in sys.argv[1:] if not a.startswith('--')]
    if not assets:
        print("請提供股票代號或資產名稱")
        sys.exit(1)
    asset = assets[0]
    capital=1000000
    for a in sys.argv[1:]:
        if a.isdigit() and not a.startswith('--'): capital=int(a); break
    # 決定代號: 純數字=台股, 其他(含-USD)=直用
    if asset.isdigit():
        # 台股: 讓 analyze.py 判斷前綴
        import subprocess
        r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'analyze.py'), asset],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        # 印出綜合分析後, 再補交易計畫
        print(r.stdout)
    else:
        import tw_technical as ta
        import patterns as pt
        sym=asset.upper()
        dates,o,h,l,c,v=ta.fetch_ohlcv(sym)
        c=ta.clean(c); h=ta.clean(h); l=ta.clean(l)
        ma60=ta.sma(c,60)[-1]
        _,up,lo=ta.bollinger(c)
        vote=ta.vote_system(c,h,l,v,*ta.macd(c))
        sra=pt.support_resistance_advanced(h,l,c)
        hi60=max(h[-60:]); lo60=min(l[-60:])
        fib=pt.percent_retracement(hi60,lo60)
        sups=sra['supports']; resis=sra['resistances']
        plan=build_trade_plan(c[-1], sups, resis, ma60, lo[-1], up[-1], fib,
                              vote['signal'], capital, trend="不明/盘整", is_crypto=True)
        if _md:
            print(to_markdown(sym, plan, capital))
        else:
            print_plan(sym, plan, capital)
