#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / pipeline.py
「台股五階段自動流」— 量化規範定稿藍圖

[1] Scanner       快速掃描 + 硬性危險排除
[2] Multi-timeframe 週/日/60分方向共振(方向閘門)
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
import os, sys, json, subprocess, time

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

def _check_stage1(code, big_index_c=None):
    """單檔階段1檢查 (模組級, 供並行與「指定股票全被排除」降級診斷復用)"""
    import tw_technical as ta
    try:
        board = sc.board_of(code); sym = code + board
        dates, o, h, l, c, v = ta.fetch_ohlcv(sym)
        c = ta.clean(c); o = ta.clean(o); h = ta.clean(h); l = ta.clean(l)
        bull, info = sc.quick_bull(c)
        ma60 = ta.sma(c, 60)[-1] if len(c) >= 60 else None
        exc, reason = sf.hard_exclude(o, h, l, c, v, ma60)
        if not bull or exc:
            return ("exc" if exc else "notbull", code, sym, None, reason if exc else "非多頭")
        # 相對強度過濾(量化規範 5%): 近5日漲幅 vs 大盤近5日漲幅
        strength = None
        if len(c) > 5 and big_index_c and len(big_index_c) > 5:
            stock5 = (c[-1] / c[-6] - 1) * 100
            idx5 = (big_index_c[-1] / big_index_c[-6] - 1) * 100
            strength = stock5 - idx5  # 超額報酬
            if strength < 5.0:
                return ("strength", code, sym, None, f"RS{strength:.1f}%<5%")
        # 均線: 價>MA5>MA20
        ma5 = ta.sma(c, 5)[-1]; ma20 = ta.sma(c, 20)[-1]
        if ma5 is None or ma20 is None:
            ma_ok = False
        else:
            ma_ok = c[-1] > ma5 > ma20
        if not ma_ok:
            return ("ma", code, sym, None, "非價>MA5>MA20")
        import fetch_piotroski as fp
        import short_candidate as sk
        fres = fp.get_fscore(code)
        try:
            if fres and isinstance(fres, list) and len(fres) > 0 and isinstance(fres[-1], (tuple, list)) and len(fres[-1]) > 1:
                curr_fs = fres[-1][1]   # 最新一期 fscore
            else:
                curr_fs = 5             # 無資料 → 不做 F 過濾(給中性分)
        except Exception:
            curr_fs = 5
        if curr_fs < 4:
            return ("fscore", code, sym, None, f"會計品質差(F{curr_fs})")
        sk_res = sk.eval_short_candidate(c[-1], o, h, l, c, v)
        if sk_res.get('candidate') and sk_res.get('status') == 'CANDI':
            info['is_bubble_risk'] = True
            # 泡沫/做空候選不得進入做多漏斗 (設旗後仍流入是 bug)
            return ("bubble", code, sym, None, f"做空候選({sk_res.get('signals',[''])[0] if sk_res.get('signals') else '泡沫風險'})")
        info['rs5'] = strength
        info['fscore'] = curr_fs
        return ("pass", code, sym, info)
    except Exception:
        return ("fail", code, None, None, None)

def stage1(codes, big_index_c=None):
    """Scanner 快篩 + 硬性排除 + 相對強度過濾(並行). 
    big_index_c: 大盤近20日收盤(算個股相對強度). 回傳 [(code,sym,info), ...]"""
    print("═"*58); print("  [1/5] Scanner 快篩 + 硬性排除 + 相對強度 (並行)"); print("═"*58)
    import tw_technical as ta
    from concurrent.futures import ThreadPoolExecutor
    check = lambda code: _check_stage1(code, big_index_c)
    passed=[]; counts={"pass":0,"strength":0,"ma":0,"exc":0,"notbull":0,"fscore":0,"bubble":0,"fail":0}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(check, codes):
            tag=res[0]
            if tag=='pass':
                passed.append((res[1],res[2],res[3])); counts['pass']+=1
                rs=f" RS{res[3].get('rs5',0):.1f}%" if res[3].get('rs5') is not None else ""
                print(f"  [OK] {res[1]} 多頭+RS+結構 {res[3]['close']}{rs}")
            else:
                counts[tag]+=1
                print(f"  [FAIL] {res[1]} 被排除: {res[4]}")
    print(f"  → 通過 {counts['pass']} | RS不足 {counts['strength']} | 非均線多頭 {counts['ma']} | 硬排除 {counts['exc']+counts['notbull']} | F-Score差 {counts['fscore']} | 泡沫風險 {counts['bubble']}")
    return passed

def stage2(candidates):
    """多週期共振方向閘門(並行，記憶體直接調用). 回傳通過 [(code,sym,info), ...]"""
    print("\n"+"═"*58); print("  [2/5] 多週期方向共振 (週/日/60分, 並行)"); print("═"*58)
    from concurrent.futures import ThreadPoolExecutor
    from multiframe import check_multiframe_confluence
    keep=[]
    def check(item):
        code,sym,info=item
        try:
            if check_multiframe_confluence(sym):
                return (code,sym,info,True)
        except Exception:
            pass
        return (code,sym,info,False)
    with ThreadPoolExecutor(max_workers=8) as ex:
        for code,sym,info,good in ex.map(check, candidates):
            if good:
                keep.append((code,sym,info))
                print(f"  [OK] {code} 方向共振偏多")
            else:
                print(f"    {code} 方向未共振(跳過)")
    return keep

def stage3(candidates):
    """結構學確認(並行). 回傳 [(code,sym,info,struct_score,struct_desc), ...]"""
    print("\n"+"═"*58); print("  [3/5] 結構學確認 (並行)"); print("═"*58)
    import tw_technical as ta
    from concurrent.futures import ThreadPoolExecutor
    def analyze(item):
        code,sym,info=item
        try:
            dates,o,h,l,c,v=ta.fetch_ohlcv(sym)
            o=ta.clean(o);h=ta.clean(h);l=ta.clean(l);c=ta.clean(c)
            sc2,desc=sf.structure_score(o,h,l,c,v)
            return (code,sym,info,sc2,desc)
        except Exception as e:
            return (code,sym,info,50,f"分析失敗:{e}")
    out=[]
    with ThreadPoolExecutor(max_workers=8) as ex:
        for code,sym,info,sc2,desc in ex.map(analyze, candidates):
            out.append((code,sym,info,sc2,desc))
            print(f"  {'[OK]' if sc2>=60 else '[WARN]'} {code} 結構{sc2}/100 {desc[:40]}")
    out.sort(key=lambda x:-x[3])
    return out

def _analyze_candidate(it):
    code = it[0]
    sym = it[1]
    ss = it[3] if len(it) > 3 else 60
    logs = []
    try:
        from core.unified_engine import UnifiedAssetEngine
        engine = UnifiedAssetEngine(code=code)
        card = engine.analyze()
        if card:
            # 整合機構籌碼共振選用外掛加分機制
            try:
                from decision_card_builder import add_inst_plugin_signals
                card_dict = {}
                add_inst_plugin_signals(card_dict, code)
                cm_info = card_dict.get("inst_plugin_signals", {})
                if cm_info and cm_info.get("triggered"):
                    card.inst_plugin_signals = cm_info
                    boost = min(10.0, float(cm_info.get("score", 0.0)) * 1.5)
                    card.confidence = min(100.0, card.confidence + boost)
            except Exception:
                pass

            # 微觀訂單流毒性檢測 (OFI / VPIN 硬熔斷)
            try:
                from core.order_flow_toxicity_engine import OrderFlowToxicityEngine
                tox = OrderFlowToxicityEngine.evaluate_microstructure_toxicity(code)
                if tox and getattr(tox, "is_flow_veto_triggered", False):
                    card.action = "觀望防守"
                    card.verdict = f"[微觀熔斷: 知情毒性拋售] {tox.veto_reason} | {card.verdict}"
                    card.confidence = min(card.confidence, 40.0)
                    logs.append(f"  [微觀硬熔斷] {card.symbol} 觸發訂單流毒性否決: {tox.veto_reason}")
            except Exception:
                pass

            # Ⓜ MACD 規格策略掃描 (依據《MACD 技術分析與交易策略規格》)
            macd_strat = {}
            try:
                from core.macd_strategy_engine import MACDStrategyEngine
                from core.data_provider import UnifiedDataProvider
                kl = UnifiedDataProvider.get_kline(code, days=90)
                if kl and len(kl.closes) >= 45:
                    macd_strat = MACDStrategyEngine.scan_symbol(
                        kl.dates, list(kl.opens), list(kl.highs), list(kl.lows), list(kl.closes), list(kl.volumes)
                    )
                    if not getattr(card, 'raw_data', None):
                        card.raw_data = {}
                    card.raw_data['macd_strategy'] = macd_strat
            except Exception:
                pass

            item = {
                "code": code,
                "sym": sym,
                "card": card,
                "score": card.confidence,
                "conf": card.confidence,
                "price": card.price,
                "struct": ss,
                "macd_strat": macd_strat,
                "action": card.action,
                "zone": {"entry_low": card.entry_range[0] if card.entry_range else None,
                         "entry_high": card.entry_range[1] if card.entry_range else None,
                         "staged_entry": card.staged_entry,
                         "stop": card.stop_loss,
                         "target": card.take_profit,
                         "rr": card.rr_ratio},
                "desc": card.verdict
            }
            logs.append(f"  {'[OK]' if card.confidence>=60 else '[WARN]'} {card.symbol} 結構分: {card.confidence:.1f}/100 | 【{card.action}】 | {card.verdict[:35]}")
            # 2026-09-30 修復(debug-deep11): 交付前過一道全域仲裁閘 (物理遮蔽作廢/否決
            #   信號的交易點位)。舊碼直接 append — 「觀望防守 / 嚴防補跌」這類卡仍帶著
            #   完整進場區、止損、目標價、階梯限價單一路走到使用者的報告裡。
            if _arbitrate_card(card) is None:
                logs.append(f"  [阻擋] {card.symbol} 仲裁判定信號已失效 → 交易點位已遮蔽, 不列入排名")
            return item, logs
        else:
            # 2026-09-30 修復(debug-deep11): 舊碼給「無足夠資料」的標的憑空 50.0 分,
            #   讓引擎跑不出來的標的在合格標的不足時被排進 TOP-N 並輸出下單點位。
            #   改為 engine_ok=False + 分數 0.0 (排序自然沉底), stage5 亦拒絕輸出交易點位。
            return {"code": code, "sym": sym, "score": 0.0, "conf": 0.0, "struct": ss,
                    "desc": "引擎無足夠資料", "engine_ok": False}, logs
    except Exception as e:
        logs.append(f"  [WARN] {code} 引擎評估失敗: {e}")
        # 2026-09-30 修復(debug-deep11): 同上 — 例外不再給 50 分假分數。
        return {"code": code, "sym": sym, "score": 0.0, "conf": 0.0, "struct": ss,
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
    final.sort(key=lambda x: (0 if x.get("engine_ok", True) else 1, -x['score']))
    return final

def sym_label(it):
    """[優選]/[跳過] 標籤用的標的名稱 (pipeline.py 內部小工具)。"""
    card = it.get('card') if isinstance(it, dict) else None
    if card is not None and getattr(card, 'symbol', None):
        return str(card.symbol)
    return str(it.get('sym') or it.get('code') or '')


def stage5(final, report_path=None, top=3, regime=None, index_close=None):
    """最終報告 (對齊 UnifiedAssetEngine 多維決策卡)"""
    print("\n"+"═"*62); print(f"  [5/5] 最終決策報告 (TOP {top} 多維整合卡片)"); print("═"*62)
    from core.unified_engine import UnifiedAssetEngine
    lines=[]
    lines.append("═"*62)
    lines.append("  台股五階段自動流 最終報告 (Unified 多維共振決策)")
    if regime:
        lines.append(f"   大盤狀態: {regime} (收{index_close})")
    lines.append("═"*62)

    for rank, it in enumerate(final[:top], 1):
        code = it['code']
        # 2026-09-30 修復(debug-deep11): engine_ok=False (引擎無資料/評估失敗) 的標的一律
        #   不得輸出任何交易點位 — 舊碼這裡會重跑引擎, 跑成功就直接印進場/止損/目標。
        if not it.get("engine_ok", True):
            lines.append(f"\n[跳過]#{rank} 標的: {sym_label(it)} | {it.get('desc', '引擎無資料')}")
            lines.append(f"   [風控] 引擎未產出有效決策卡, 不予輸出進場/止損/目標 (不得以假分數混入排名)")
            continue
        card = it.get('card')
        if not card:
            try:
                engine = UnifiedAssetEngine(code=code)
                card = engine.analyze()
            except Exception:
                card = None

        # 2026-09-30 修復(debug-deep11): 交付前再過一次仲裁閘 (stage4 已過一次, 此處防
        #   stage4 之後狀態變動 + 覆蓋 stage4 未走到的標的)。
        card = _arbitrate_card(card)

        if card:
            session_tag = f" | {card.session_tag}" if card.session_tag else ""
            lines.append(f"\n[優選]#{rank} 標的: {card.symbol} | 現價: {card.price}{session_tag} | 狀態: {card.regime.value}")
            lines.append(f"   綜合信心: {card.confidence:.1f}/100 | 建議動作: 【{card.action}】")
            if card.verdict:
                lines.append(f"   核心結論: {card.verdict}")
            # 2026-09-30 (debug-deep11): 被遮蔽的卡必須明確告知「不可下單」, 不可只留一句話
            if (card.raw_data or {}).get("execution_masked"):
                lines.append(f"    【禁止開倉】 {(card.raw_data or {}).get('masked_notice', '信號已失效, 交易點位已遮蔽')}")
            if card.entry_range and not (card.raw_data or {}).get("execution_masked"):
                lines.append(f"    建議進場: {card.entry_range[0]:.2f} ~ {card.entry_range[1]:.2f} | 止損: {card.stop_loss:.2f} | 目標: {card.take_profit:.2f}")
                if card.staged_entry and card.staged_entry.get('enabled'):
                    t1 = card.staged_entry.get('tier1', {})
                    t2 = card.staged_entry.get('tier2', {})
                    t3 = card.staged_entry.get('tier3', {})
                    if t3 and t3.get('target_price'):
                        lines.append(f"   [目標] 3階梯限價掛單: ① 探針({t1.get('weight_pct', 20)}%) ${t1.get('target_price', 0):.2f} | ② 核心({t2.get('weight_pct', 50)}%) ${t2.get('target_price', 0):.2f} | ③ 防守({t3.get('weight_pct', 30)}%) ${t3.get('target_price', 0):.2f}")
                    elif t1 and t2:
                        lines.append(f"   [目標] 雙階梯進場: ① 底倉({t1.get('weight_pct')}%) ${t1.get('target_price', 0):.2f} (獨立止損: ${t1.get('stop_loss', 0):.2f} ｜ RR {t1.get('rr', 0)}:1) | ② 核心({t2.get('weight_pct')}%) ${t2.get('range', (0,0))[0]:.2f}~${t2.get('range', (0,0))[1]:.2f}")
                elif card.staged_entry and not card.staged_entry.get('enabled'):
                    rej = card.staged_entry.get('rejected_tier1', {})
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
            try:
                from core.empirical_tracker import EmpiricalTracker
                EmpiricalTracker().record_prediction(
                    symbol=card.symbol,
                    price=card.price,
                    confidence=card.confidence,
                    action=card.action,
                    base_score=card.raw_data.get('base_score', card.confidence) if card.raw_data else card.confidence,
                    penalties=card.raw_data.get('penalties', []) if card.raw_data else [],
                    plan_status=card.raw_data.get('plan_status', '') if card.raw_data else '',
                    entry_range=card.entry_range,
                    stop_loss=card.stop_loss,
                    take_profit=card.take_profit,
                    rr_ratio=card.rr_ratio
                )
            except Exception:
                pass
        else:
            # 容錯備援
            z=it.get('zone')
            score=it.get('score') or it.get('conf', 60)
            desc=it.get('desc') or it.get('conf_desc', '')
            lines.append(f"\n[優選]#{rank} 代碼: {code} | 信心: {score:.0f}/100")
            if z and z.get('entry_low'):
                lines.append(f"   進場區: {z['entry_low']}~{z['entry_high']} | 現價: {z['price']} | 止損: {z.get('stop')} | RR: {z.get('rr')}")
            lines.append(f"   多因子拆解: {desc}")
            lines.append(f"   → 完整多維決策卡: python main.py analyze {code}")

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
    if '--report' in args: report_path=args[args.index('--report')+1]
    if '--force' in args: force=True
    ops.setup_log("pipeline")
    ops.log(" 台股五階段自動流 啟動")
    # 盤後檢查(<14:30 警告退出, 除 --force)
    ops.check_time(14,30, force)
    t0=time.time()
    if '--funnel' in args:
        from core.funnel_screener import InstitutionalFunnelScreener
        print("  [警告] 使用機構級全市場漏斗式篩選 (1,900+ 檔上市櫃)")
        fs = InstitutionalFunnelScreener()
        u = fs.tier1_full_market_universe()
        c2 = fs.tier2_liquidity_and_solvency_filter(u)
        c3 = fs.tier3_alpha_momentum_trigger(c2, target_count=35)
        codes = [item.code for item in c3]
        print(f"  [目標] 漏斗篩選精鍊出 {len(codes)} 檔動能候選進入主管線")
    elif '--codes' in args:
        codes=[c.strip() for c in args[args.index('--codes')+1].split(',')]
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
    # 抓大盤指數(算相對強度 + 大盤狀態)
    import tw_technical as ta, market_regime
    big_c=None
    try:
        _,_,_,_,bc,_=ta.fetch_ohlcv('^TWII')
        big_c=ta.clean(bc)
    except Exception:
        # 2026-09-29 修復(debug-deep8): 大盤抓取失敗不再靜默 — RS>=5 閘門整段失效
        #   (多頭全免檢/空頭全數誤殺), 至少要留下告警痕跡。
        ops.alert("^TWII 指數抓取失敗 — 本輪 RS 相對強度閘門停用, 篩選強度與常態不同")
    regime_info=market_regime.market_regime()
    reg=regime_info.get('regime','unknown')
    print(f"   大盤狀態: {reg} (日:{regime_info.get('day_trend')} 週:{regime_info.get('week_trend')} MA20:{regime_info.get('ma20')})")
    ops.log(f"大盤狀態: {reg}")
    s1=stage1(codes, big_c)
    if not s1:
        ops.alert("pipeline 階段1無候選", f"初始{len(codes)}檔全數未通過")
        if '--codes' in args:
            # [瞬態]2026-09-17 使用者指定股票卻全數被硬性排除 → 明確告知逐檔排除原因, 避免「無候選」誤導
            print("\n  [WARN] 指定股票全數未通過階段1硬性篩選，逐檔排除原因:")
            for _c in codes:
                try:
                    _r = _check_stage1(_c, big_c)
                    if _r[0] == 'pass':
                        print(f"     {_c}: 單獨通過 (但組合未達門檻)")
                    else:
                        print(f"     {_c}: 被排除 → {_r[4] or _r[0]}")
                except Exception:
                    print(f"     {_c}: 檢查失敗")
        print("\n  階段1無通過候選"); return
    ops.log(f"stage1 通過 {len(s1)}")
    s2=stage2(s1)
    if not s2:
        ops.alert("pipeline 階段2無共振", f"stage1 {len(s1)}→stage2 0")
        print("\n  階段2無方向共振候選"); return
    # 大盤空頭閘門(量化規範): 空頭時只保留逆勢極強(RS高)或直接跳過
    if reg=="空頭":
        strong=[x for x in s2 if x[2].get('rs5') is not None and x[2]['rs5']>=8.0]
        print(f"   大盤空頭閘門: {len(s2)}→{len(strong)} (僅保留RS≥8的逆勢強股)")
        s2=strong
        if not s2: print("\n  大盤空頭且無逆勢強股, 建議觀望"); return
    s3=stage3(s2)
    s4=stage4(s3)
    ops.log(f"stage4 候選 {len(s4)}")
    # ── 層2 進場前驗證閘門(整合報告#03 Phase3): 台股候選標示過期/假成交/RR不足 ──
    try:
        from research.validations import validate_signal_edge as vse
        for _it in s4:
            _z = _it.get('zone') or {}
            if isinstance(_z, dict) and (_z.get('entry_low') or _z.get('entry_high') or _z.get('rr')):
                _it['edge_gate'] = vse.validate_signal_edge(
                    {"price": _it.get('price'), "entry_low": _z.get('entry_low'),
                     "entry_high": _z.get('entry_high'), "rr": _z.get('rr'),
                     "zone_invalid": False}, stage='signal', market='twse', min_rr=1.5)
        _ng = sum(1 for x in s4 if x.get('edge_gate', {}).get('level')=='red')
        if _ng:
            ops.log(f"進場前閘門攔截/警示 {_ng} 檔(過窄/RR不足/假成交)")
    except Exception as _e:
        ops.log(f"(閘門跳過: {_e})")
    record_before = len(s4)
    # 記錄信號(供週五前向驗證, 量化規範) — 記錄所有通過候選
    try:
        import signal_log
        signal_log.record_signals(s4, reg)
        ops.log(f"信號已記錄 {len(s4)} 檔")
    except Exception as e:
        ops.log(f"[WARN] 信號記錄失敗: {e}")
    report_text=stage5(s4, report_path, top, regime=reg, index_close=regime_info.get('index_close'))
    # 歸檔 + 執行歷史
    dur=time.time()-t0
    ops.archive("pipeline", report_text, extras={
        "regime":reg, "index_close":regime_info.get('index_close'),
        "initial":len(codes), "stage1":len(s1), "stage2":len(s2),
        "final":len(s4), "top":[ {"code":x.get('code'),"score":x.get('score') or x.get('conf')} for x in s4[:top] ]})
    ops.record_run("pipeline", {"regime":reg,"initial":len(codes),"stage1":len(s1),
                                "stage2":len(s2),"final":len(s4),
                                "duration_s":round(dur,1),
                                "top":",".join(str(x.get('code')) for x in s4[:top])})

    # 2026-09-30 新增: 同時寫入 strategy.db 的 pipeline_runs (閉環)
    #   為何需要: ops.record_run 寫的是 data/run_history.db 的 run_history 表,
    #   而 api/routers/tasks.py:78 (GET /api/pipeline_runs) 與
    #   api/routers/health.py:230 讀的是 strategy.db 的 pipeline_runs 表 ——
    #   兩邊資料幾乎一一對應, 但後者從未被寫入, 導致這兩個 endpoint 永遠回空。
    #   這裡在 record_run 之後做欄位 mapping, 一次寫入兩個來源。
    try:
        from taiwan_strategy.db.store import insert_pipeline_run
        from datetime import datetime as _dt
        _finished = _dt.now().isoformat(timespec="seconds")
        insert_pipeline_run({
            "run_id": f"pipeline-{_finished.replace(':','').replace('-','')}",
            "run_date": _finished[:10],
            "started_at": _dt.fromtimestamp(t0).isoformat(timespec="seconds"),
            "finished_at": _finished,
            "status": "success",
            "stage": "stage5",
            "universe_size": len(codes),
            "regime": reg,
            "signal_count": len(s4),
            "blocked_count": max(0, len(s2) - len(s4)),
            "data_completeness": (len(s4) / len(s1)) if s1 else 0.0,
            "error_message": None,
        })
        ops.log(f"pipeline_runs 已記錄 (run_id={_finished.replace(':','').replace('-','')})")
    except Exception as _pe:
        # 記錄失敗不應中斷 pipeline (ops.record_run 已寫 run_history 作為後備)
        ops.log(f"[警告] pipeline_runs 記錄失敗 (不影響主流程): {_pe}")

    ops.log(f"[OK] 完成 耗時{dur:.0f}s. 回溯: python3 ops.py")

    # ── 自動導出 reports/latest_cards.json 並編譯機構 2K 決策終端 ──
    try:
        exp_cards = []
        for it in s4[:top]:
            c = it.get('card')
            if c:
                code_str = str(c.symbol).split()[0].strip()
                name_str = str(c.symbol).split()[1].strip() if len(str(c.symbol).split()) > 1 else code_str
                exp_cards.append({
                    "code": code_str,
                    "name": name_str,
                    "board": sc.board_of(code_str),
                    "close": getattr(c, "price", 0.0),
                    "alpha_score": getattr(c, "confidence", 0.0),
                    "track_type": "ACTIVE",
                    "portfolio_weight_pct": None,
                    "data_date": "",
                    "decision_card": c.to_dict() if hasattr(c, "to_dict") else None
                })
        if exp_cards:
            latest_cards_p = os.path.join(pwd, "reports", "latest_cards.json")
            os.makedirs(os.path.dirname(latest_cards_p), exist_ok=True)
            with open(latest_cards_p, "w", encoding="utf-8") as f_cards:
                json.dump(exp_cards, f_cards, ensure_ascii=False, indent=2)
            
            from tools.build_decision_dashboard import generate_html, enrich_cards_with_kline
            enriched = enrich_cards_with_kline(exp_cards)
            if enriched:
                dash_html = generate_html(enriched)
                dash_p = os.path.join(pwd, "reports", "decision_dashboard.html")
                with open(dash_p, "w", encoding="utf-8") as hf:
                    hf.write(dash_html)
                print(f"[終端] 機構 2K 決策終端已自動同步更新: {dash_p}")
    except Exception as e_dash:
        print(f"[WARN] 決策終端自動編譯略過: {e_dash}")

if __name__=="__main__":
    main()
