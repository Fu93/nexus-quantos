#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / pipeline.py
「台股五階段自動流」— 量化規範定稿藍圖

[1] Scanner       快速掃描 + 硬性危險排除
[2] Multi-timeframe 週/日方向共振(方向閘門)
[3] Structure     結構學確認(形態/進場閘門)
[4] Deep Analyze  深度分析(基本面/法人/進場區/信心)
[5] Final Report  彙整成最終報告

用法:
  python3 pipeline.py                 # 跑完整五階段
  python3 pipeline.py --top 3         # 最終報告取前3名
  python3 pipeline.py --codes 3034,2881  # 指定清單
  python3 pipeline.py --report out.txt  # 報告寫檔
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, subprocess, time
from pathlib import Path
import math

from core.card_publication import CardSnapshot, scan_record
from core.decision_policy import last_closed_session, scan_rejection, withhold_scan_entry
from core.market_time import market_now

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scanner as sc, structure_filter as sf


def _arbitrate_card(card):
    """全域決策仲裁閘 (Fail-Closed)。

    2026-09-30 新增(debug-deep11): core/sanity_arbitration.SanityArbitrationGateway 是本系統
    最後一道安全網 (作廢/破位/觀望/OFI毒性/監理排雷 → 把 entry_range/stop_loss/take_profit/
    staged_entry/rr_* 全部設 None), 但實測全庫零呼叫端 → 從未被執行過。此處接上。

    風險檢查失敗時僅保留觀察資料。
    """
    if card is None:
        return None
    try:
        from core.sanity_arbitration import SanityArbitrationGateway
        return SanityArbitrationGateway.arbitrate(card)
    except Exception as exc:
        from core.decision_policy import mask_execution
        card.action = "觀望"
        card.verdict = f"風險檢查失敗 ({type(exc).__name__})"
        masked = mask_execution(card)
        masked.raw_data["plan_status"] = "BLOCKED"
        return masked

pwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def run(cmd, tm=90):
    try:
        r=subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=tm)
        return r.stdout if r.returncode==0 else r.stderr, r.returncode==0
    except Exception as e:
        return str(e), False

def _benchmark(session):
    """Use the exact same index series for the regime and five-session excess return."""
    from datetime import date
    import market_regime
    import tw_technical as ta
    from core.trading_calendar import previous_trading_day

    bars = ta.fetch_ohlcv("^TWII")
    regime = market_regime.market_regime(as_of_date=session, bars=bars)
    if regime.get("as_of_date") != session or regime.get("regime") not in ("多頭", "盤整", "空頭"):
        raise RuntimeError(f"DATA_UNAVAILABLE • 缺少 {session} 的大盤狀態")
    days = [date.fromisoformat(session)]
    for _ in range(5):
        days.append(previous_trading_day(days[-1]))
    required = [d.isoformat() for d in reversed(days)]
    observations = [(d, v) for d, v in zip(bars[0], bars[4], strict=True) if d <= session][-6:]
    if ([d for d, _ in observations] != required
            or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for _, v in observations)):
        raise RuntimeError("DATA_UNAVAILABLE • 大盤缺少連續六個交易日的收盤價")
    return regime, (required, 100 * (observations[-1][1] / observations[0][1] - 1))


def _stock_history(sym, reference):
    import tw_technical as ta
    from datetime import date

    # The weekly vote includes a 60-week moving average. Build both horizons
    # from the same settled daily bars and keep this snapshot for structure.
    data = ta.fetch_ohlcv(sym, range_="2y")
    dates, o, h, l, c, v = data
    if (len(dates) < 60 or any(len(x) != len(dates) for x in (o, h, l, c, v))
            or dates[-6:] != reference or any(a >= b for a, b in zip(dates, dates[1:]))):
        raise ValueError("個股樣本不足或與指數交易日不符")
    weeks = {}
    for day, op, high, low, close, shares in zip(*data, strict=True):
        if (not all(type(x) in (int, float) and math.isfinite(x) for x in (op, high, low, close, shares))
                or not 0 < low <= min(close, op) <= max(close, op) <= high or shares < 0):
            raise ValueError("個股量價資料缺失或無效")
        weeks[date.fromisoformat(day).isocalendar()[:2]] = close
    return data, list(weeks.values())


def _check_stage1(code, benchmark):
    import tw_technical as ta
    from core.decision_policy import dated_quarter_series

    try:
        reference, index_change = benchmark
        sym = code + sc.board_of(code)
        bars, weekly = _stock_history(sym, reference)
        dates, o, h, l, c, v = bars
        bull, info = sc.quick_bull(c)
        exc, reason = sf.hard_exclude(o, h, l, c, v, ta.sma(c, 60)[-1])
        if not bull or exc:
            return ("exc" if exc else "notbull", code, sym, None, reason if exc else "非多頭")
        strength = (c[-1] / c[-6] - 1) * 100 - index_change
        if strength < 5.0:
            return ("strength", code, sym, None, f"RS {strength:.1f}% < 5%")
        if not c[-1] > ta.sma(c, 5)[-1] > ta.sma(c, 20)[-1]:
            return ("ma", code, sym, None, "未達收盤 > MA5 > MA20")
        import fetch_piotroski as fp
        scores = dated_quarter_series(fp.get_fscore(code), reference[-1], fscore=True)
        if not scores:
            return ("fail", code, sym, None, "無當期已公布的 F-Score")
        score = scores[-1][1]
        if score < 4:
            return ("fscore", code, sym, None, f"F-Score {score} < 4")
        info.update(rs5=strength, fscore=score, bars=bars, weekly=weekly)
        return ("pass", code, sym, info, None)
    except Exception as exc:
        return ("fail", code, None, None, f"資料不可用 ({type(exc).__name__}) {exc}")


def stage1(codes, benchmark):
    """日線快篩，分開列出無法判定與正常排除的標的。"""
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor

    print("  [1/5] 趨勢、五日相對強度與財報品質")
    passed = []
    counts = Counter()
    with ThreadPoolExecutor(max_workers=8) as ex:
        for tag, code, sym, info, reason in ex.map(lambda code: _check_stage1(code, benchmark), codes):
            counts[tag] += 1
            if tag == "pass":
                passed.append((code, sym, info))
                print(f"  [通過] {code} 收盤 {info['close']} RS {info['rs5']:.1f}%")
            else:
                print(f"  [{'缺資料' if tag == 'fail' else '排除'}] {code} {reason}")
    if counts["fail"] == len(codes):
        raise RuntimeError("DATA_UNAVAILABLE • 所有標的均無法完成快篩")
    print(f"  通過 {len(passed)} ｜ 缺資料 {counts['fail']} ｜ 已排除 {len(codes) - len(passed) - counts['fail']}")
    return passed


def stage2(candidates):
    """Daily and week-to-date trend votes use identical, already validated closes."""
    from multiframe import layer_trend

    print("\n  [2/5] 日線與週線方向")
    keep = []
    failures = 0
    for code, sym, info in candidates:
        weekly, daily = info["weekly"], info["bars"][4]
        if len(weekly) < 60:
            print(f"  [缺資料] {code} 未滿 60 週，無法計算長期均線")
            failures += 1
            continue
        if layer_trend(weekly, "週線")["方向分"] > 0 and layer_trend(daily, "日線")["方向分"] > 0:
            keep.append((code, sym, info))
            print(f"  [通過] {code} 週線與日線均偏多")
        else:
            print(f"  [排除] {code} 方向未共振")
    if candidates and failures == len(candidates):
        raise RuntimeError("DATA_UNAVAILABLE • 無法完成週線比較")
    return keep


def stage3(candidates):
    from concurrent.futures import ThreadPoolExecutor

    print("\n  [3/5] 結構確認")

    def analyze(item):
        code, sym, info = item
        try:
            score, description = sf.structure_score(*info["bars"][1:])
            if not _valid_score(score):
                raise ValueError("無效結構分")
            return code, sym, info, score, description
        except Exception as exc:
            print(f"  [缺資料] {code} 結構分析失敗 ({type(exc).__name__})")
            return None

    with ThreadPoolExecutor(max_workers=8) as ex:
        observed = [row for row in ex.map(analyze, candidates) if row is not None]
    if candidates and not observed:
        raise RuntimeError("DATA_UNAVAILABLE • 所有結構分析均失敗")
    for code, _, _, score, desc in observed:
        print(f"  {code} 結構 {score}/100 {desc[:40]}")
    return sorted(observed, key=lambda row: -row[3])


def _valid_score(number):
    return type(number) in (float, int) and 0 <= number <= 100 and math.isfinite(number)


def _refresh_candidate(item, session, refusal=None):
    """Discard earlier copied levels and project only the final decision."""
    item.update(zone={}, entry_allowed=False)
    card = item.get("card")
    if item.get("engine_ok") is False or card is None or not _valid_score(card.confidence):
        item.update(engine_ok=False, score=None, conf=None, action=None, price=None)
        return
    card = item["card"] = _arbitrate_card(card)
    if card is None:
        item.update(engine_ok=False, score=None, conf=None, action=None, price=None)
        return
    reason = refusal or scan_rejection(card, session, code=item["code"])
    if reason:
        withhold_scan_entry(card, reason)
    else:
        item.update(entry_allowed=True, zone={
            "price": card.price, "entry_low": card.entry_range[0], "entry_high": card.entry_range[1],
            "staged_entry": card.staged_entry, "stop": card.stop_loss,
            "target": card.take_profit, "rr": card.rr_ratio,
        })
    item.update(engine_ok=True, price=card.price, action=card.action, score=card.confidence,
                conf=card.confidence, desc=card.verdict)


def _final_decisions(candidates, session):
    from core import unified_engine

    degraded = bool(getattr(unified_engine, "__bytecode_fallback__", False))
    for item in candidates:
        _refresh_candidate(item, session, "分析引擎降級" if degraded else None)
    eligible = [item for item in candidates if item["entry_allowed"]]
    if not eligible:
        return
    try:
        from core.concentration_guard import enforce_twse_sector_limit
        _, blocked, _ = enforce_twse_sector_limit(eligible, max_per_sector=2)
    except Exception as exc:
        blocked = [{"item": item, "reason": f"族群集中度檢查失敗 ({type(exc).__name__})"} for item in eligible]
    for rejection in blocked:
        _refresh_candidate(rejection["item"], session, rejection["reason"])


def _analyze_candidate(it):
    code = it[0]
    sym = it[1]
    ss = it[3] if len(it) > 3 else None
    logs = []
    try:
        from core.unified_engine import UnifiedAssetEngine
        engine = UnifiedAssetEngine(code=code)
        card = engine.analyze()
        if card:
            reference = it[2] if len(it) > 2 and isinstance(it[2], dict) else {}
            bars = reference.get("bars")
            if bars and (card.price != bars[4][-1] or (card.raw_data or {}).get("data_date") != bars[0][-1]
                         or code + str((card.raw_data or {}).get("board")) != sym):
                raise ValueError("快篩與決策卡的行情來源不一致")
            # The short-candidate screen requires a valuation. Stage one
            # has no earnings or price scenario and cannot run this test.
            if bars and (card.raw_data or {}).get("fair_price") is not None:
                import short_candidate as sk
                downside = sk.eval_short_candidate(card.price, *bars[1:], fair_value=card.raw_data["fair_price"])
                if downside.get("candidate"):
                    withhold_scan_entry(card, "同時觸發空方候選條件")
            # Snapshot the public fields only after the final veto and
            # regulatory checks. A separate "zone" copy can otherwise leak
            # levels even when the card itself has been cleared.
            if not _valid_score(card.confidence):
                return {"code": code, "sym": sym, "score": None, "conf": None, "struct": ss,
                        "desc": "未取得有效研究卡", "engine_ok": False}, logs

            # Ⓜ MACD 規格策略掃描 (依據《MACD 技術分析與交易策略規格》)
            macd_strat = {}
            try:
                from core.macd_strategy_engine import MACDStrategyEngine
                from core.data_provider import UnifiedDataProvider
                session = (card.raw_data or {}).get("data_date")
                kl = UnifiedDataProvider.get_kline(code, days=90) if session else None
                if kl and len(kl.closes) >= 45 and kl.dates[-1] == session and kl.closes[-1] == card.price:
                    macd_strat = MACDStrategyEngine.scan_symbol(
                        kl.dates, list(kl.opens), list(kl.highs), list(kl.lows), list(kl.closes), list(kl.volumes)
                    )
                    if not getattr(card, 'raw_data', None):
                        card.raw_data = {}
                    card.raw_data['macd_strategy'] = macd_strat
            except Exception:
                pass

            item = {"code": code, "sym": sym, "card": card, "struct": ss, "macd_strat": macd_strat}
            _refresh_candidate(item, last_closed_session())
            card = item["card"]
            logs.append(f"  {'[OK]' if card.confidence>=60 else '[WARN]'} {card.symbol} 結構分: {card.confidence:.1f}/100 | 【{card.action}】 | {card.verdict[:35]}")
            return item, logs
        else:
            return {"code": code, "sym": sym, "score": None, "conf": None, "struct": ss,
                    "desc": "引擎無足夠資料", "engine_ok": False}, logs
    except Exception as e:
        logs.append(f"  [WARN] {code} 引擎評估失敗: {e}")
        # 2026-09-30 修復(debug-deep11): 同上 — 例外不再給 50 分假分數。
        return {"code": code, "sym": sym, "score": None, "conf": None, "struct": ss,
                "desc": f"引擎評估失敗: {e}", "engine_ok": False}, logs

def stage4(struct_list, max_workers=4):
    """深度分析: 全面升級為 UnifiedAssetEngine (五大支柱與跨維度審計, 並行加速)"""
    print("\n"+"═"*58); print("  [4/5] 深度分析 (UnifiedAssetEngine 五大支柱與跨維度審計, 並行)"); print("═"*58)
    from concurrent.futures import ThreadPoolExecutor
    final = []
    workers = min(max_workers, max(1, len(struct_list)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for item, logs in ex.map(_analyze_candidate, struct_list):
            for log in logs:
                print(log)
            final.append(item)

    # 2026-09-30 (debug-deep11): engine_ok=False 的標的一律沉底, 不與真實評分競爭排名
    final.sort(key=lambda x: (0, -x["score"]) if x.get("engine_ok", True) and _valid_score(x.get("score"))
               else (1, 0))
    return final

def sym_label(it):
    """[優選]/[跳過] 標籤用的標的名稱 (pipeline.py 內部小工具)。"""
    card = it.get('card') if isinstance(it, dict) else None
    if card is not None and getattr(card, 'symbol', None):
        return str(card.symbol)
    return str(it.get('sym') or it.get('code') or '')


def stage5(final, report_path=None, top=3, regime=None, index_close=None, *, session=None, view="pro"):
    """最終報告 (對齊 UnifiedAssetEngine 多維決策卡)"""
    print("\n"+"═"*62); print(f"  [5/5] 最終決策報告 (TOP {top} 多維整合卡片)"); print("═"*62)
    lines=[]
    lines.append("═"*62)
    lines.append("  台股五階段自動流 最終報告 (Unified 多維共振決策)")
    if regime:
        lines.append(f"   大盤狀態: {regime} (收{index_close})")
    lines.append("═"*62)

    session = session or last_closed_session()
    _final_decisions(final, session)
    lines.append(f"   最近收盤日 {session} ｜ 研究卡 {sum(x['engine_ok'] for x in final)} 檔 ｜ 可模擬 {sum(x['entry_allowed'] for x in final)} 檔")
    for rank, it in enumerate(final[:top], 1):
        code = it['code']
        # 2026-09-30 修復(debug-deep11): engine_ok=False (引擎無資料/評估失敗) 的標的一律
        #   不得輸出任何交易點位 — 舊碼這裡會重跑引擎, 跑成功就直接印進場/止損/目標。
        if not it.get("engine_ok", True):
            lines.append(f"\n[跳過]#{rank} 標的: {sym_label(it)} | {it.get('desc', '引擎無資料')}")
            lines.append(f"   [風控] 引擎未產出有效決策卡, 不予輸出進場/止損/目標 (不得以假分數混入排名)")
            continue
        card = it.get('card')
        if card and view in ("novice", "both"):
            from core.novice_formatter import NoviceViewFormatter
            lines.append(NoviceViewFormatter.format_cli_novice_card(card))
            if view == "novice":
                continue
        if card and _valid_score(card.confidence):
            session_tag = f" | {card.session_tag}" if card.session_tag else ""
            label = "可模擬" if it["entry_allowed"] else "觀察"
            lines.append(f"\n[{label}]#{rank} 標的: {card.symbol} | 收盤: {card.price}{session_tag} | 狀態: {card.regime.value}")
            lines.append(f"   研究分數: {card.confidence:.1f}/100 | 狀態: 【{card.action}】")
            if card.verdict:
                lines.append(f"   核心結論: {card.verdict}")
            # 2026-09-30 (debug-deep11): 被遮蔽的卡必須明確告知「不可下單」, 不可只留一句話
            if (card.raw_data or {}).get("execution_masked"):
                lines.append(f"    【禁止開倉】 {(card.raw_data or {}).get('masked_notice', '信號已失效, 交易點位已遮蔽')}")
            if (card.entry_range and len(card.entry_range) == 2
                    and all(type(p) in (int, float) and math.isfinite(p) and p > 0
                            for p in (*card.entry_range, card.stop_loss, card.take_profit))
                    and not (card.raw_data or {}).get("execution_masked")):
                lines.append(f"    建議進場: {card.entry_range[0]:.2f} ~ {card.entry_range[1]:.2f} | 止損: {card.stop_loss:.2f} | 目標: {card.take_profit:.2f}")
                if card.staged_entry and card.staged_entry.get('enabled'):
                    if card.staged_entry.get("scenario_only"):
                        lines.append(f"   [分段試算] {card.staged_entry['pyramiding']['rule']}")
                    t1 = card.staged_entry.get('tier1', {})
                    t2 = card.staged_entry.get('tier2', {})
                    t3 = card.staged_entry.get('tier3', {})
                    if t3 and t3.get('target_price'):
                        lines.append(f"   [試算] 三段限價 ① 探針({t1.get('weight_pct', 20)}%) ${t1.get('target_price', 0):.2f} | ② 核心({t2.get('weight_pct', 50)}%) ${t2.get('target_price', 0):.2f} | ③ 防守({t3.get('weight_pct', 30)}%) ${t3.get('target_price', 0):.2f}")
                    elif t1 and t2:
                        lines.append(f"   [目標] 雙階梯進場: ① 底倉({t1.get('weight_pct')}%) ${t1.get('target_price', 0):.2f} (獨立止損: ${t1.get('stop_loss', 0):.2f} ｜ RR {t1.get('rr', 0)}:1) | ② 核心({t2.get('weight_pct')}%) ${t2.get('range', (0,0))[0]:.2f}~${t2.get('range', (0,0))[1]:.2f}")
                elif card.staged_entry and card.staged_entry.get("scenario_only"):
                    lines.append(f"   [分段試算未通過] {card.staged_entry.get('reason') or '條件不足'}")
                elif card.staged_entry and card.staged_entry.get('rejected_tier1'):
                    rej = card.staged_entry['rejected_tier1']
                    lines.append(f"   [禁止] 階梯風控否決高位追價: 試算價 ${rej.get('target_price')} 階梯RR僅 {rej.get('rr')}:1 (<1.8:1)，空間不足，強制僅限回踩買區！")
            if card.rr_limit or card.rr_market:
                rr_lim_str = f"{card.rr_limit:.2f}:1" if card.rr_limit else "N/A"
                rr_mkt_str = f"{card.rr_market:.2f}:1" if card.rr_market else "N/A"
                lines.append(f"   [目標] 雙軌盈虧比: 限價回踩 RR [{rr_lim_str}] vs 市價追高 RR [{rr_mkt_str}]")
            for d in card.dimensions:
                if any(k in d['name'] for k in ["產業族群", "主力分點", "月營收", "SMC", "ROE"]):
                    first_l = d['desc'].splitlines()[0]
                    lines.append(f"   • {d['name']} [{d['score']}分]: {first_l}")
                    if "主力分點" in d['name']:
                        for sub_l in d['desc'].splitlines():
                            if "外資賣超分點穿透" in sub_l or "知名主力/隔日沖" in sub_l:
                                lines.append(f"     {sub_l.strip()}")
            cm_info = getattr(card, "inst_plugin_signals", None)
            if cm_info and cm_info.get("triggered"):
                cm_names = "、".join(d["name"] for d in cm_info.get("triggered_detail", []))
                lines.append(f"   • [S級] 機構主力共振信號 [+{cm_info.get('score', 0):.1f}]: 觸發「{cm_names}」")
            lines.append(f"   → 完整多維決策卡: python main.py analyze {code}")
            if not it["entry_allowed"] or not _valid_score(card.raw_data.get("base_score")):
                continue
            try:
                from core.empirical_tracker import EmpiricalTracker
                EmpiricalTracker().record_prediction(
                    symbol=card.symbol,
                    price=card.price,
                    confidence=card.confidence,
                    action=card.action,
                    base_score=card.raw_data["base_score"], observation_date=session,
                    board=card.raw_data.get("board"),
                    evidence=card.raw_data.get("evidence"),
                    penalties=card.raw_data.get('penalties', []) if card.raw_data else [],
                    plan_status=card.raw_data.get('plan_status', '') if card.raw_data else '',
                    entry_range=card.entry_range,
                    stop_loss=card.stop_loss,
                    take_profit=card.take_profit,
                    rr_ratio=card.rr_ratio
                )
            except Exception as exc:
                lines.append(f"   [警告] 無法記錄前瞻驗證 ({type(exc).__name__})")
        else:
            lines.append(f"\n[跳過]#{rank} 代碼 {code}，未取得有效決策卡。")

    lines.append("\n"+"═"*62)
    lines.append("[WARN] 多因子評分僅供參考 | 實單前請自行確認基本面/法人/停損")
    lines.append("[空] 誠實警語: 綜合/信心分為描述性指標, 歷史回測顯示短期無顯著預測力(甚至低分反彈更多), 請勿作為買賣依據; 方向/進場以結構、資金面、大盤狀態為核心")
    report="\n".join(lines)
    print(report)
    if report_path:
        with open(report_path,"w", encoding="utf-8") as f:
            f.write(report+"\n")
        print(f"\n   報告已寫入 {report_path}")
    return report

def main():
    import ops
    args=sys.argv[1:]
    top=3
    report_path=None
    force=False
    if '--top' in args: top=int(args[args.index('--top')+1])
    if top < 1:
        raise ValueError("--top 必須為正整數")
    export = args[args.index("--export")+1] if "--export" in args else None
    if export:
        from core.card_publication import check_export
        check_export(Path(pwd) / "reports", export)
    view = args[args.index("--view")+1] if "--view" in args else "pro"
    if view not in ("novice", "pro", "both"):
        raise ValueError("--view 必須為 novice、pro 或 both")
    if '--report' in args: report_path=args[args.index('--report')+1]
    if '--force' in args: force=True
    ops.setup_log("pipeline")
    ops.log(" 台股五階段自動流 啟動")
    # 盤後檢查(<14:30 警告退出, 除 --force)
    ops.check_time(14,30, force)
    t0=time.time()
    started = market_now()
    session = last_closed_session()
    if '--funnel' in args:
        from core.funnel_screener import InstitutionalFunnelScreener
        print("先依已收盤的台股普通股資料篩選")
        fs = InstitutionalFunnelScreener()
        u = fs.tier1_full_market_universe()
        if "--codes" in args:
            from core.funnel_screener import ordinary_share
            requested = set(x.strip() for x in args[args.index("--codes")+1].split(","))
            if not all(ordinary_share(c) for c in requested):
                raise ValueError("漏斗模式僅支援四位普通股代號")
            u = {k: v for k, v in u.items() if k in requested}
        if not u:
            raise RuntimeError("DATA_UNAVAILABLE • 無可用普通股行情")
        c2 = fs.tier2_liquidity_and_solvency_filter(u)
        c3 = fs.tier3_alpha_momentum_trigger(c2, target_count=35)
        codes = [item.code for item in c3 if item.track_type != "LOWBASE"]
        print(f"  [目標] 漏斗篩選精鍊出 {len(codes)} 檔動能候選進入主管線")
    elif '--codes' in args:
        import re
        codes = list(dict.fromkeys(c.strip().upper() for c in args[args.index('--codes')+1].split(',')))
        if any(not re.fullmatch(r"[0-9]{4,6}[A-Z]?", code) for code in codes):
            raise ValueError("--codes 須提供以逗號分隔的台股代號")
    elif '--all' in args or '--pool' in args:
        # 動態股票池(需先跑 universe_builder)
        import universe_builder
        codes=[c for c,_ in universe_builder.load_pool()]
        print("  [存檔] 使用動態股票池 (universe_builder)")
    elif '--mainstream' in args:
        codes = sc.UNIVERSE
        print(f"  [權值] 使用主流權值清單 ({len(codes)} 檔)")
    else:
        # 預設自適應: 若有動態股票池則自動採用動態池 (300檔), 否則退回主流清單
        try:
            import universe_builder
            pool = universe_builder.load_pool()
            if pool and len(pool) > 0:
                codes = [c for c, _ in pool]
                print(f"  [動態池] 自動載入動態活躍股票池 ({len(codes)} 檔)")
            else:
                codes = sc.UNIVERSE
                print(f"  [權值] 載入主流權值清單 ({len(codes)} 檔)")
        except Exception:
            codes = sc.UNIVERSE
    print(f"{'═'*58}\n   台股五階段自動流  初始 {len(codes)} 檔\n{'═'*58}")
    ops.log(f"初始 {len(codes)} 檔")
    if not codes and "--funnel" not in args:
        raise RuntimeError("DATA_UNAVAILABLE • 股票池為空")
    regime_info, benchmark = _benchmark(session)
    reg=regime_info.get('regime','unknown')
    print(f"   大盤狀態: {reg} (日:{regime_info.get('day_trend')} 週:{regime_info.get('week_trend')} MA20:{regime_info.get('ma20')})")
    ops.log(f"大盤狀態: {reg}")
    s1 = stage1(codes, benchmark) if codes else []
    s2 = stage2(s1) if s1 else []
    if reg == "空頭":
        kept = [x for x in s2 if x[2].get("rs5") is not None and x[2]["rs5"] >= 8.0]
        print(f"   大盤空頭閘門 {len(s2)} → {len(kept)}（僅保留 RS ≥ 8 的逆勢強股）")
        s2 = kept
    s3 = stage3(s2) if s2 else []
    s4 = stage4(s3) if s3 else []
    if s4 and not any(item.get("engine_ok", True) and item.get("card") for item in s4):
        raise RuntimeError("DATA_UNAVAILABLE • 所有候選的深度分析均失敗")
    if not s4:
        print(f"\n  本次掃描完成，無候選。初始 {len(codes)} → 快篩 {len(s1)} → 方向 {len(s2)} → 結構 {len(s3)}")

    if session != last_closed_session():
        raise RuntimeError("掃描跨越收盤時間，請使用同一交易日重新執行")
    report_text = stage5(s4, report_path, top, regime=reg, index_close=regime_info.get("index_close"),
                         session=session, view=view)
    observed = [item for item in s4 if item["engine_ok"]]
    eligible = [item for item in observed if item["entry_allowed"]]
    if s4 and not observed:
        raise RuntimeError("DATA_UNAVAILABLE • 沒有可核對的分析結果")

    from core import unified_engine
    source = str(getattr(unified_engine, "__engine_source__", "core.unified_engine"))
    degraded = bool(getattr(unified_engine, "__bytecode_fallback__", False))
    rows = [scan_record(item["card"], session, degraded=degraded, engine_source=source)
            for item in observed[:top]]
    snapshot = CardSnapshot.publish(Path(pwd) / "reports", rows)
    if export:
        snapshot.export(export)
    if snapshot.refresh_views():
        print("[終端] 已更新決策報告")

    from pipelines import signal_log
    recorded = signal_log.record_signals(eligible, reg, session=session)
    ops.log(f"研究卡 {len(observed)} 檔，可模擬 {len(eligible)} 檔，新記錄 {recorded} 檔")
    dur = round(time.time() - t0, 1)
    counts = {"regime": reg, "initial": len(codes), "stage1": len(s1), "stage2": len(s2), "final": len(observed)}
    ops.archive("pipeline", report_text, extras={
        **counts, "session": session, "index_close": regime_info.get("index_close"),
        "signal_count": len(eligible), "recorded": recorded,
        "top": [{"code": x["code"], "score": x["alpha_score"], "track_type": x["track_type"]} for x in rows],
    })
    ops.record_run("pipeline", {**counts, "duration_s": dur, "top": ",".join(row["code"] for row in rows)})

    from taiwan_strategy.db.store import insert_pipeline_run
    finished = market_now()
    insert_pipeline_run({
        "run_id": f"pipeline-{finished:%Y%m%dT%H%M%S%f}",
        "run_date": finished.date().isoformat(),
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": finished.isoformat(timespec="seconds"),
        "status": "success", "stage": "stage5", "universe_size": len(codes),
        "regime": reg, "signal_count": len(eligible),
        "blocked_count": len(s2) - len(eligible),
        "data_completeness": len(observed) / len(s2) if s2 else None,
        "error_message": None,
    })
    if "--receipt" in args:
        snapshot.acknowledge(args[args.index("--receipt") + 1], regime=reg, session=session)
    ops.log(f"[OK] 掃描完成，共 {dur:.1f} 秒")
    return snapshot


if __name__=="__main__":
    main()
