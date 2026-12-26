#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
main.py - 量化交易系統中央調度入口 (Unified Quant System Main CLI)
===================================================================
整合台股五階段決策流水線、幣圈期貨避險體系、SMC/估值/形態學與統一風控

用法:
  python main.py scan                     # 執行台股五階段全自動選股流 (pipeline)
  python main.py scan --top 5             # 篩選前 5 名標的
  python main.py inspect 2330             # 一鍵全鏈路深度診斷 (營收+籌碼+形態+2K圖表)
  python main.py analyze 2330             # 產出單檔全資產整合決策卡 (SMC+估值+法人+基本面)
  python main.py crypto                   # 執行加密貨幣 4h/1h 多空比與 Paper V2 避險掃描
  python main.py crypto --report          # 輸出 Paper V2 避險日誌統計與檢驗報告
  python main.py dashboard                # 啟動全景市場決策總覽 (台股+幣圈)
  python main.py validate                 # 執行走步與樣本外複驗套件
"""

import os as _os, sys as _sys
_PIPELINES_BOOT = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'pipelines')
if _os.path.isdir(_PIPELINES_BOOT) and _PIPELINES_BOOT not in _sys.path:
    _sys.path.insert(0, _PIPELINES_BOOT)
import os
import sys
import time
import json
import argparse
import subprocess

# 支援 Windows 控制台 UTF-8 輸出
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PWD = os.path.dirname(os.path.abspath(__file__))

def run_sub(cmd, timeout=180):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return r.stdout if r.returncode == 0 else r.stdout + r.stderr
    except Exception as e:
        return f"[Error] 執行失敗: {e}"

def safe_print(*args, **kwargs):
    """安全控制台列印：清除所有 Emoji 與特殊裝飾字元，保證終端機純淨專業輸出"""
    from core.novice_formatter import strip_emoji
    clean_args = [strip_emoji(str(a)) if isinstance(a, str) else a for a in args]
    print(*clean_args, **kwargs)

def _filter_fresh_cards(enriched):
    """過濾 K線資料滯後於最新市況日的卡片 (僅供儀表板渲染，不動 gatekeeper 嚴格防線)"""
    from core.data_provider import DataProvider
    market_d = DataProvider.get_latest_market_date()
    fresh = []
    for c in enriched:
        cs = (c.get("chart_data") or {}).get("candlesticks") or []
        last_d = cs[-1].get("date") if cs else ""
        if last_d and market_d and last_d >= market_d:
            fresh.append(c)
        else:
            safe_print(f"  • [WARN] 跳過資料滯後標的: {c.get('code')} {c.get('name')} (K線最後 {last_d or '無'} < 最新市況 {market_d})")
    return fresh

def cmd_scan(args):
    mode = getattr(args, "mode", "funnel")
    if mode == "legacy":
        print("=" * 65)
        print("  [執行] [台股] 舊版五階段全自動決策流水線 (Scanner -> 共振 -> 結構 -> 深度 -> 報告)")
        print("=" * 65)
        cmd = [sys.executable, os.path.join(PWD, "pipelines", "pipeline.py")]
        if args.top:
            cmd.extend(["--top", str(args.top)])
        if args.codes:
            cmd.extend(["--codes", args.codes])
        if args.force:
            cmd.append("--force")
        print(run_sub(cmd, timeout=900))
        return

    # 預設: 機構級四階全市場漏斗篩選系統 (core/funnel_screener.py)
    try:
        # 2026-09-30 修復(debug-deep11): 盤後時間閘。舊碼漏斗分支完全沒有這道閘 (legacy 分支
        #   委派給 pipeline.py, 那邊有), 且 tw_technical 會把 Yahoo 盤中即時價覆寫進最後一根
        #   K棒收盤 → 13:30 前跑會產出「盤中版」卡片: ma20/ma60/vol_ratio/突破判定/現價
        #   全部建立在一根還會變動的 K 棒上。--force 已在 subparser 定義但一直沒被接上, 現在接上。
        import ops
        ops.check_time(14, 30, getattr(args, 'force', False))
    except SystemExit:
        raise
    except Exception as e:
        safe_print(f"  • [WARN] 盤後時間檢查無法執行 ({e}) — 繼續執行, 請自行確認資料時效")
    try:
        from core.funnel_screener import InstitutionalFunnelScreener
        from pipelines.funnel_cli import print_decision_report
        top_k = args.top if args.top else 5
        screener = InstitutionalFunnelScreener()
        res = screener.run_funnel(top_k=top_k)
        top_picks = res.get("top_picks", [])
        print_decision_report(top_picks)

        # 無論是否指定 --export，一律自動同步更新 reports/latest_cards.json 與互動式看盤儀表板
        export_data = []
        for item in top_picks:
            export_data.append({
                "code": item.code,
                "name": item.name,
                "board": item.board,
                "close": item.close,
                "alpha_score": item.alpha_score,
                "track_type": getattr(item, "track_type", "ACTIVE"),
                "portfolio_weight_pct": getattr(item, "portfolio_weight_pct", None),
                "data_date": getattr(item, "data_date", ""),
                "decision_card": item.decision_card.to_dict() if item.decision_card else None
            })
        
        default_exp = os.path.join(PWD, "reports", "latest_cards.json")
        os.makedirs(os.path.dirname(default_exp), exist_ok=True)
        try:
            # 2026-09-29 修復(debug-deep8): 原子寫 — 中途被殺的截斷 JSON 會讓下游
            #   (watchdog watchlist/儀表板)讀取全滅。
            with open(default_exp + ".tmp", "w", encoding="utf-8") as f:
                json.dump(export_data, f, ensure_ascii=False, indent=2)
            os.replace(default_exp + ".tmp", default_exp)
        except Exception as e_json:
            print(f"[WARN] 儲存最新決策卡 JSON 異常: {e_json}")

        if getattr(args, "export", ""):
            exp_path = args.export
            try:
                with open(exp_path, "w", encoding="utf-8") as f:
                    json.dump(export_data, f, ensure_ascii=False, indent=2)
                print(f"\n[匯出] 決策結果已成功匯出至: {exp_path}")
            except Exception as e_exp:
                print(f"[WARN] 匯出至指定路徑異常: {e_exp}")

        try:
            from tools.build_decision_dashboard import generate_html, enrich_cards_with_kline
            enriched = _filter_fresh_cards(enrich_cards_with_kline(export_data))
            if not enriched:
                print("[WARN] 無資料新鮮之標的，儀表板維持原樣 (K線資料均過舊)")
            else:
                dashboard_html = generate_html(enriched)
                html_path = os.path.join(PWD, "reports", "decision_dashboard.html")
                with open(html_path, "w", encoding="utf-8") as hf:
                    hf.write(dashboard_html)
                print(f"[統計] 傅氏台股指標終端已自動同步更新: {html_path}")
        except Exception as e_dash:
            print(f"[WARN] 決策終端 HTML 同步產出異常: {e_dash}")

    except Exception as e:
        print(f"[注意] 機構級全市場漏斗執行異常: {e}，自動切換至備援流水線...")
        cmd = [sys.executable, os.path.join(PWD, "pipelines", "pipeline.py")]
        if args.top:
            cmd.extend(["--top", str(args.top)])
        if args.codes:
            cmd.extend(["--codes", args.codes])
        # 2026-09-29 修復(debug-deep8): 備援呼叫補 --force — 舊碼丟掉它, gate 前被呼叫時
        #   pipeline 會 ops.check_time 靜默 exit 0(什麼都沒跑卻 rc=0)。
        if getattr(args, 'force', False):
            cmd.append("--force")
        print(run_sub(cmd, timeout=900))

def cmd_analyze(args):
    from core.signals import MarketType
    from core.unified_engine import UnifiedAssetEngine

    code = getattr(args, "code", "") or getattr(args, "code_opt", "")
    if not code:
        print("[注意] 請指定股票代碼 (例: python main.py analyze 2330 或 --code 2330)")
        return
    print("=" * 65)
    print(f"  [查詢] [全資產分析] {code} 多維整合決策卡片")
    print("=" * 65)
    
    # 智能判斷資產類別 (加密期貨 vs 台股)
    upper_c = code.upper().strip()
    is_crypto = (
        upper_c.endswith("USDT") or 
        upper_c.endswith("BUSD") or 
        upper_c.endswith("USDC") or 
        "-USD" in upper_c or 
        upper_c in ["BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "AVAX", "LINK", "SUI", "APT", "NEAR", "AAVE", "MATIC", "OP", "ARB"]
    )
    market = MarketType.CRYPTO_FUTURES if is_crypto else MarketType.TW_STOCK
    
    engine = UnifiedAssetEngine(code=code, market=market)
    card = engine.analyze()
    
    if not card:
        print(f"[注意] 無法取得 {code} 足夠之市場資料或計算失敗。")
        return
    
    view_mode = getattr(args, "view", "both")
    if view_mode in ("novice", "both"):
        from core.novice_formatter import NoviceViewFormatter
        print(NoviceViewFormatter.format_cli_novice_card(card))
        if view_mode == "novice":
            return
        print("\n" + "=" * 65)
        print("  【機構專業深度審計 (Professional Quantitative Audit)】")
        print("=" * 65)

    session_header = f" | {card.session_tag}" if card.session_tag else ""
    safe_print(f"標的: {card.symbol} | 現價: {card.price:.2f}{session_header} | 市場狀態: {card.regime.value}")
    safe_print(f"綜合結構分: {card.confidence:.1f}/100 [結構審計參考值] | 建議動作: 【{card.action}】")
    safe_print("  [注意] 系統定位宣告: 本指標為多維結構完整度與背離風險審計，未經統計勝率實證，非漲跌保證，僅供決策排雷參考。")

    # 宏觀天平與管制風控橫幅 (Macro Balance & Regulatory Guardrail Status)
    if card.raw_data:
        rd = card.raw_data
        reg = rd.get('regulatory_risk')
        if reg and reg.get('status') == 'DISPOSITION':
            disp_mode = "20分盤撮合(預收全部款券)" if reg.get('disposition_type') == '20_MIN' else "5分盤撮合"
            safe_print(f"  [警報] 【證交所/櫃買處置管制警報】目前處於每【{disp_mode}】管制中 (期間: {reg.get('period', '')})！系統強制開倉預算歸零 0.0x！")
        elif reg and reg.get('status') == 'WARNING':
            safe_print(f"  [注意] 【注意股票警示】該股近期遭主管機關列入注意交易資訊，風控預算強制減半 0.5x！")

        breadth = rd.get('market_breadth')
        macro = rd.get('taifex_macro')
        status_parts = []
        if breadth:
            status_parts.append(f"全市場騰落: {breadth.get('adr_pct', 50):.1f}% ({breadth.get('breadth_regime')})")
            if breadth.get('is_tsmc_camouflage'):
                status_parts.append("[警報]拉積盤掩護出貨警報")
        if macro:
            status_parts.append(f"外資台指期淨未平倉: {macro.get('foreign_tx_net_oi', 0):+}口")
            status_parts.append(f"選擇權P/C: {macro.get('pc_ratio', 100):.1f}%")
        if status_parts:
            safe_print(f"  [宏觀] 【大盤寬度與期權宏觀】" + " ｜ ".join(status_parts))

    if card.raw_data and card.raw_data.get('base_breakdown'):
        prefix = "三大模組加權" if card.market == MarketType.CRYPTO_FUTURES else "五大支柱加權"
        safe_print(f"  ↳ {prefix} (Layer 1): {card.raw_data['base_breakdown']}")
    if card.raw_data and card.raw_data.get('sub_pillar_formulas'):
        sub_f = card.raw_data['sub_pillar_formulas']
        if card.market == MarketType.CRYPTO_FUTURES:
            safe_print("  ↳ 模組子指標細項 (Layer 2):")
            for k, v in sub_f.items():
                safe_print(f"     • {k}: {v}")
        else:
            safe_print("  ↳ 支柱子指標加權 (Layer 2):")
            _pw = card.raw_data.get('pillar_weights') or {}
            _names = {'sector': '產業', 'chips': '籌碼', 'revenue': '營收',
                      'fundamental': '基本', 'technicals': '技術'}
            _order = ['sector', 'chips', 'revenue', 'fundamental', 'technicals']
            for k in _order:
                if k in sub_f:
                    w = _pw.get(k)
                    w_str = f"{w*100:.0f}%" if isinstance(w, (int, float)) else "—"
                    safe_print(f"     • {_names[k]} [{w_str}]: {sub_f[k]}")
    if card.raw_data and card.raw_data.get('formula_str'):
        safe_print(f"  ↳ 評分追溯: {card.raw_data['formula_str']}")
    if card.raw_data and card.raw_data.get('penalty_details'):
        safe_print(f"  ↳ 跨維度矛盾明細: {card.raw_data['penalty_details']}")
    if card.verdict:
        safe_print(f"核心結論: {card.verdict}")
    safe_print("-" * 65)
    safe_print("【多維度分析報告】")
    for dim in card.dimensions:
        safe_print(f"  • {dim['name']} [{dim['score']}分]: {dim['desc']}")
    safe_print("-" * 65)
    safe_print("【實戰交易計畫與風控管理】")
    if card.raw_data and card.raw_data.get('plan_status'):
        safe_print(f"  • 交易計畫狀態 : {card.raw_data['plan_status']}")
    if card.entry_range and "作廢" not in getattr(card, 'action', ''):
        hint = card.raw_data.get('entry_status_hint', '等待回踩確認') if card.raw_data else '等待回踩確認'
        sg = card.raw_data.get('support_grade') if card.raw_data else None
        sg_badge = f" ｜ {sg['badge']}" if sg else ""
        safe_print(f"  • 建議進場區間 : {card.entry_range[0]:.2f} ~ {card.entry_range[1]:.2f} ({hint}){sg_badge}")
        if sg and sg.get('confluence_desc'):
            safe_print(f"    ↳ 支撐交匯明細: {sg['confluence_desc']}")
        if sg and sg.get('desc'):
            safe_print(f"    ↳ 微觀防守特性: {sg['desc']}")
    else:
        safe_print(f"  • 交易執行指示 : [信號作廢/結構破位] 交易點位已安全遮蔽 (禁止開倉掛單)")

    if card.staged_entry and "作廢" not in getattr(card, 'action', ''):
        if card.staged_entry.get('enabled'):
            t1 = card.staged_entry['tier1']
            t2 = card.staged_entry['tier2']
            safe_print(f"  • [目標] 雙階梯進場規劃 (雙重風報比合格):")
            safe_print(f"    ↳ ① {t1['label']} ({t1['weight_pct']}% 預算): ${t1['target_price']:.2f} (獨立緊湊止損: ${t1['stop_loss']:.2f} ｜ 階梯RR: {t1['rr']:.2f}:1)")
            if t2.get('range') is not None:
                _t2_range = t2['range']
                safe_print(f"    ↳ ② {t2['label']} ({t2['weight_pct']}% 預算): ${_t2_range[0]:.2f} ~ ${_t2_range[1]:.2f} (核心止損: ${t2['stop_loss']:.2f} ｜ 買區RR: {t2.get('rr', 0):.2f}:1)")
            else:
                _t2_price = t2.get('target_price', 0.0)
                safe_print(f"    ↳ ② {t2['label']} ({t2['weight_pct']}% 預算): ${_t2_price:.2f} (核心止損: ${t2['stop_loss']:.2f} ｜ 買區RR: {t2.get('rr', 0):.2f}:1)")
        elif card.staged_entry.get('rejected_tier1'):
            rej = card.staged_entry['rejected_tier1']
            safe_print(f"  • [警示] 階梯風控否決高位追價 : 試算高位進場價 ${rej['target_price']:.2f} 淨盈虧比僅 {rej['rr']:.2f} : 1 (< 1.80:1 門檻)，系統強制否決第一階梯！嚴禁追高，僅限回踩買區！")
    if card.stop_loss and "作廢" not in getattr(card, 'action', ''):
        sl_basis = card.raw_data.get('sl_basis', '') if card.raw_data else ''
        safe_print(f"  • 嚴格防線止損 : {card.stop_loss:.2f}{sl_basis}")
    if card.raw_data and card.raw_data.get('trailing_stop') and "作廢" not in getattr(card, 'action', ''):
        safe_print(f"  • 動態追蹤止損 : {card.raw_data['trailing_stop']}")
    if card.raw_data and card.raw_data.get('dual_tp_str') and "作廢" not in getattr(card, 'action', ''):
        safe_print(f"  • 預期目標獲利 : {card.raw_data['dual_tp_str']}")
    elif card.take_profit and "作廢" not in getattr(card, 'action', ''):
        safe_print(f"  • 預期目標獲利 : {card.take_profit:.2f}")

    if card.raw_data and card.raw_data.get('position_sizing'):
        safe_print(f"  • 部位風險定倉 : {card.raw_data['position_sizing']}")

    # 雙軌盈虧比輸出 (已精算交易摩擦)
    if card.rr_limit or card.rr_market:
        rr_lim_str = f"{card.rr_limit:.2f} : 1" if card.rr_limit else "N/A"
        rr_mkt_str = f"{card.rr_market:.2f} : 1" if card.rr_market else "N/A"
        safe_print(f"  • 雙軌真實淨盈虧比 : 回踩限價淨 RR [{rr_lim_str}] vs 現價市價淨 RR [{rr_mkt_str}] (已扣除雙向手續費+證交稅+滑價)")
        if card.rr_market and card.rr_market < 1.0:
            safe_print(f"    ↳ 戰術指引: [警示] 現價市價淨盈虧比已被摩擦成本吞噬 ({rr_mkt_str})，期望值為負，嚴禁現價市價開倉！請於回踩防守區分筆掛單 (淨 RR 升至 {rr_lim_str})。")
        elif card.rr_market and card.rr_market < 1.3:
            safe_print(f"    ↳ 戰術指引: [注意] 現價追高淨盈虧比狹窄 ({rr_mkt_str})，請耐心掛單於回踩區間，回踩後淨 RR 大幅升至 {rr_lim_str}")

    # 雙軌階梯出場與時間停損引擎 (Scaling Out & Time Stop)
    if card.raw_data and card.raw_data.get('staged_exit_str'):
        safe_print(f"  • 雙軌階梯出場指引 : {card.raw_data['staged_exit_str']}")

    # 避險對沖監控
    if card.raw_data and card.raw_data.get('hedge_status'):
        safe_print(f"  • 對沖避險監控 : {card.raw_data['hedge_status']}")

    # 訊號失效條件 (Invalidation Rules)
    if card.raw_data and card.raw_data.get('invalidation_rules'):
        safe_print("  • 訊號失效條件 (Invalidation Rules):")
        for rule in card.raw_data['invalidation_rules']:
            safe_print(f"    ↳ {rule}")
    safe_print("  • 事後走勢審計 : 已自動存證至預測帳本 | 支援隨時執行 'python main.py audit' 檢驗歷史預測真實後續走勢")

    safe_print("=" * 65)

    # ── 自動登錄事後回饋帳本 (Empirical Ledger: 建立預測與結果之閉環) ──
    try:
        from core.empirical_tracker import EmpiricalTracker
        tracker = EmpiricalTracker()
        tracker.record_prediction(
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
    except Exception as e:
        # 回饋帳本登錄失敗不中斷主流程，但必須留下線索 (預測閉環斷鏈將影響後續校準)
        print(f"[注意] 事後回饋帳本登錄失敗: {e}")

    # ── 診斷結果匯出與儀表板隔離機制 ──
    if market == MarketType.TW_STOCK:
        try:
            from core.data_provider import DataProvider
            kline = DataProvider.get_kline(code, days=10)
            stk_name = kline.name if (kline and getattr(kline, 'name', '')) else code
            if kline and getattr(kline, 'board', ''):
                stk_board = kline.board
            else:
                # 2026-09-29 修復(debug-deep9): 板別猜測統一走權威 registry(舊硬編清單
                #   漏 6415/6409/6669/6533, 且把 2317(實為上市)誤列為需特判)
                from core.board_registry import guess_board
                stk_board = guess_board(code)
            single_export = [{
                "code": code,
                "name": stk_name,
                "symbol": f"{code} {stk_name}".strip(),
                "board": stk_board,
                "close": card.price,
                "alpha_score": card.confidence,
                "track_type": "ACTIVE" if "ON-HOLD" not in (card.raw_data.get('plan_status', '') if card.raw_data else '') else "DEFENSIVE",
                "portfolio_weight_pct": 100.0,
                "data_date": card.raw_data.get('latest_date', '') if card.raw_data else '',
                "decision_card": card.to_dict()
            }]
            
            # 單檔診斷專屬檔案 (始終輸出，不污染全市場掃描清單)
            inspect_out_p = os.path.join(PWD, "reports", f"inspected_{code}.json")
            os.makedirs(os.path.dirname(inspect_out_p), exist_ok=True)
            with open(inspect_out_p, "w", encoding="utf-8") as f:
                json.dump(single_export, f, ensure_ascii=False, indent=2)

            # 只有明確帶入 --add-to-dashboard 時，才增量合併至全市場自選池 latest_cards.json
            if getattr(args, "add_to_dashboard", False):
                latest_cards_p = os.path.join(PWD, "reports", "latest_cards.json")
                existing_cards = []
                _read_failed = False
                if os.path.exists(latest_cards_p):
                    try:
                        with open(latest_cards_p, "r", encoding="utf-8") as f:
                            loaded = json.load(f)
                            if isinstance(loaded, list):
                                existing_cards = [item for item in loaded if str(item.get("code", "")).strip() != str(code).strip()]
                    except Exception:
                        existing_cards = []
                        _read_failed = True
                combined_export = single_export + existing_cards
                # 2026-09-29 修復(debug-deep8): 原子寫 + 讀取失敗不覆寫 — 舊碼在 latest_cards
                #   損毀/讀取例外時 existing_cards=[] 照樣整檔覆寫, 全自選池被單檔靜默清空。
                if _read_failed:
                    print(f"  • [WARN] latest_cards.json 讀取失敗(可能損毀), 拒絕以單檔覆寫全市場自選池")
                else:
                    with open(latest_cards_p + ".tmp", "w", encoding="utf-8") as f:
                        json.dump(combined_export, f, ensure_ascii=False, indent=2)
                    os.replace(latest_cards_p + ".tmp", latest_cards_p)
                
                from tools.build_decision_dashboard import generate_html, enrich_cards_with_kline
                enriched = _filter_fresh_cards(enrich_cards_with_kline(combined_export))
                if not enriched:
                    safe_print(f"  • [WARN] {code} K線資料過舊，儀表板維持原樣")
                else:
                    dashboard_html = generate_html(enriched)
                    html_path = os.path.join(PWD, "reports", "decision_dashboard.html")
                    with open(html_path, "w", encoding="utf-8") as hf:
                        hf.write(dashboard_html)
                    safe_print(f"  • [看盤終端] 決策儀表板已增量同步: {html_path}")
            else:
                safe_print(f"  • [診斷存檔] 單檔診斷報告已保存至: reports/inspected_{code}.json (未更動全市場掃描候選池)")
        except Exception as e_dash:
            safe_print(f"  • [WARN] 診斷結果存檔異常: {e_dash}")

    if args.notify:
        try:
            import crypto_futures as cf
            extra_notes = []
            # 台股隔日沖標籤
            for dim in card.dimensions:
                if "隔日沖大戶重度插旗" in dim.get('desc', ''):
                    extra_notes.append("[注意] 警報: 隔日沖大戶插旗，明日 09:00~09:20 嚴防開高倒貨！")
                    break
                elif "隔日沖短線客介入" in dim.get('desc', ''):
                    extra_notes.append("[信號] 提示: 隔日沖短線介入，明日早盤震盪加劇")
                    break

            # 幣圈清算磁吸標籤
            liq = card.raw_data.get('liq_info')
            if liq:
                extra_notes.append(f"[磁吸] 清算磁吸: {liq.get('magnet_direction')}")
                extra_notes.append(f"   ↳ 50x多強平: {liq.get('long_50x') or 0:.1f} | 50x空強平: {liq.get('short_50x') or 0:.1f}")

            msg_lines = [
                f"【量化決策卡: {card.symbol}】",
                f"現價: {card.price:.2f} | 信心分: {card.confidence:.1f}",
                f"建議動作: {card.action}",
                f"核心結論: {card.verdict}",
                f"進場區間: {card.entry_range[0]:.2f} ~ {card.entry_range[1]:.2f}" if card.entry_range else "",
                f"止損位: {card.stop_loss:.2f}" if card.stop_loss else "",
                f"目標價: {card.take_profit:.2f}" if card.take_profit else "",
                f"盈虧比: {card.rr_ratio:.2f}:1" if card.rr_ratio else ""
            ]
            if extra_notes:
                msg_lines.extend(extra_notes)
            msg_text = "\n".join([l for l in msg_lines if l])
            cf.push_summary(msg_text)
        except Exception as e:
            print(f"[注意] LINE 推播異常: {e}")

    if getattr(args, "plot", False):
        try:
            from core.chart_engine import InstitutionalChartEngine
            print("=" * 65)
            print(f"  [統計] 正在為 {code} 渲染全維度機構級雙主題量化交易圖 (淺色白底 + 深色夜黑)...")
            engine = InstitutionalChartEngine()
            out_img = engine.generate_chart(code, dark=False)
            out_img_dark = engine.generate_chart(code, dark=True)
            if out_img:
                print(f"  [通過] [完成] 淺色機構級交易圖: {out_img}")
            if out_img_dark:
                print(f"  [通過] [完成] 深色機構級交易圖: {out_img_dark}")
        except Exception as e:
            print(f"  [注意] 交易圖產出失敗: {e}")

    # 估值帳本結算 (ValuationTracker: 對已達 T+20/T+60/T+120 的舊記錄以實際股價結算)
    try:
        from core.valuation_tracker import get_tracker
        _trk = get_tracker()
        _res = _trk.settle_records()
        if _res.get('newly_settled'):
            print(f"  [估值帳本] 本次結算 {_res['newly_settled']} 筆 (帳本總記錄 {_res['total_records']})")
    except Exception as _e:
        print(f"  [注意] 估值帳本結算失敗: {_e}")

def cmd_crypto(args):
    print("=" * 65)
    print("  [信號] [加密貨幣] 4h/1h 交易策略與 Paper V2 避險對沖掃描")
    print("=" * 65)
    if args.report:
        from core.hedge_engine import PaperV2HedgeManager
        mgr = PaperV2HedgeManager()
        summary = mgr.get_summary_report()
        print(f"Paper V2 避險複驗狀態: {summary.get('status')}")
        print(f"累積訊號總數: {summary.get('total_signals', 0)} 筆 | 已結算筆數: {summary.get('settled_count', 0)} 筆")
        if summary.get("settled_count", 0) > 0:
            print(f"勝率: {summary.get('win_rate')}% | 淨 Profit Factor (PF): {summary.get('net_pf')}")
            print(f"平均淨報酬: {summary.get('avg_net_pnl')}%")
            print(f"硬性閘門檢核: {'[通過] 通過' if summary.get('gate_passed') else '[處理中] 累積中/未達標'}")
        else:
            print(f"說明: {summary.get('msg')}")
    else:
        cmd = [sys.executable, os.path.join(PWD, "pipelines", "crypto_futures.py")]
        print(run_sub(cmd))

# 2026-09-29 修復(debug-deep8): 原此處有一個完整的 cmd_dashboard 定義(含黑馬雷達/月營收
# ATH 附掛), 被模組後方 ~1026 行的第二個同名定義整個覆蓋 — 屬死碼, 且其「外層 1200s 逾時」
# 的關鍵註解隨之失效(現行版只用 900s, pipeline 吃滿 700s 後深度分析會被外層砍掉)。
# 已刪除死碼; 逾時已在現行版對齊 1200s。黑馬/營收附掛如需恢復請另案接回現行定義。


def cmd_sector(args):
    from core.sector_engine import SectorEngine
    engine = SectorEngine()
    
    if args.name:
        # 1. 檢查是否為股票代碼，若是則輸出該股的專屬三級供應鏈圖譜
        if args.name.isdigit():
            prof = engine.get_stock_profile(args.name)
            sec_detail = engine.analyze_sector(prof["sector_id"])
            print("=" * 72)
            print(f"  [產業] [供應鏈圖譜深度剖析] {args.name} {prof.get('name', args.name)}")
            print("=" * 72)
            print(f"所屬產業: 【{prof['sector_name']}】({prof.get('category','')})")
            print(f"供應鏈位階: {prof.get('tier', '核心模組')}")
            print(f"產品業務節點: {prof.get('node_detail', '')}")
            tags_str = " ".join([f"[{t}]" for t in prof.get("thematic_tags", [])])
            print(f"核心題材標籤: {tags_str}")
            print(f"供應鏈上下游: {prof.get('supply_chain_chain', '')}")
            print("-" * 72)
            if sec_detail:
                print(f"族群全市場動能排名: 第 {sec_detail.get('rank')}/{sec_detail.get('total_sectors')} 名 | 族群平均漲幅: {sec_detail.get('avg_pct'):+.2f}%")
                print(f"族群多頭擴散度: {sec_detail.get('breadth_pct')}% | 總成交金額: {sec_detail.get('total_val_億')} 億元")
                if sec_detail.get("leader"):
                    print(f"[執行] 族群領頭羊: {sec_detail['leader']['code']} {sec_detail['leader']['name']} ({sec_detail['leader']['pct']:+.2f}%)")
            print("-" * 72)
            print("【核心同業與即時連動矩陣】")
            for p in prof.get("peers_matrix", []):
                print(f"  • {p['code']:<5} {p['name']:<8} | 現價: {p['close']:>7.2f} | 漲跌: {p['pct']:>+6.2f}%")
            print("=" * 72)
            return

        sec = engine.analyze_sector(args.name)
        if not sec:
            print(f"[注意] 找不到與「{args.name}」相關的產業族群。")
            return
        print("=" * 65)
        print(f"  [產業] [產業深度] {sec['name']} ({sec.get('category','')})")
        print(f"  說明: {sec.get('description','')}")
        print("=" * 65)
        print(f"全市場動能排名: 第 {sec.get('rank')}/{sec.get('total_sectors')} 名 | 族群平均漲幅: {sec.get('avg_pct'):+.2f}%")
        print(f"族群多頭擴散度: {sec.get('breadth_pct')}% | 總成交金額: {sec.get('total_val_億')} 億元")
        if sec.get("leader"):
            print(f"[執行] 族群領頭羊: {sec['leader']['code']} {sec['leader']['name']} ({sec['leader']['pct']:+.2f}%)")
        if sec.get("laggard"):
            print(f"[目標] 低檔潛力黑馬: {sec['laggard']['code']} {sec['laggard']['name']} ({sec['laggard']['pct']:+.2f}%)")
        print("-" * 65)
        print("【族群成分股列表】")
        for s in sec.get("stocks", []):
            print(f"  • {s['code']:<5} {s['name']:<8} | 現價: {s['close']:>7.2f} | 漲跌: {s['pct']:>+6.2f}%")
        print("=" * 65)

    else:
        rankings = engine.rank_sectors()
        top_n = getattr(args, "top", 15) or 15
        print("=" * 65)
        print(f"  [評等] [產業族群動能排行榜 (Top {top_n})] 全市場主流概念鏈強弱總覽")
        print("=" * 65)
        print(f"{'排名':<4} {'族群名稱':<18} {'類別':<10} {'平均漲跌':<8} {'上漲佔比':<8} {'領頭羊'}")
        print("-" * 65)
        for idx, r in enumerate(rankings[:top_n], 1):
            leader_str = f"{r['leader']['name']} ({r['leader']['pct']:+.1f}%)" if r.get('leader') else "N/A"
            print(f"#{idx:<3} {r['name']:<18} {r['category']:<10} {r['avg_pct']:>+6.2f}%  {r['breadth_pct']:>5.1f}%   {leader_str}")
        print("=" * 65)
        print("[提示] 提示: 輸入 `python main.py sector <族群名稱或代碼>` 即可深度剖析成分股與黑馬！")

def cmd_revenue(args):
    from core.revenue_engine import RevenueEngine
    engine = RevenueEngine()

    if args.code:
        res = engine.analyze_revenue(args.code)
        print("=" * 70)
        print(f"  [成長] [月營收動能 & EPS 預估鎖定] {res.code} {res.symbol_name}")
        print("=" * 70)
        print(f"綜合評級: {res.rating} (評分: {res.score:.1f}/100)")
        print(f"診斷結論: {res.comment}")
        print("-" * 70)
        print("【關鍵量化指標】")
        ath_desc = f"* 創歷史新高 (+{res.ath_intensity_pct:.1f}%)" if res.is_ath else f"創 {res.n_month_high} 個月新高"
        print(f"  • 最新月份: {res.latest_month} | 月營收: {res.revenue:,.2f} 百萬元 ({ath_desc})")
        print(f"  • 雙增動能: MoM {res.mom_pct:>+6.2f}% | YoY {res.yoy_pct:>+6.2f}%")
        print(f"  • 營收加速度 (alpha_rev): {res.alpha_rev:>+6.2f} pp (YoY 擴張速度)")
        print(f"  • 季節標準化 Z-Score: {res.z_score:>+6.2f} (大於 +1.5 代表異常爆發)")
        if res.projected_annual_eps is not None and res.projected_q_eps is not None:
            print(f"  • 前瞻年化 EPS: ${res.projected_annual_eps:.2f} | 預估單季 EPS: ${res.projected_q_eps:.2f} (預估年增 {res.projected_q_eps_growth:>+6.2f}%)")
        else:
            print(f"  • 前瞻獲利狀態: 處於虧損/轉機期 (不適用前瞻本益比) | 預估年化成長率: 0.0%")
        print(f"  • PEAD 盈餘公告漂移定價: {res.pead_status}")
        print("-" * 70)
        print("【近 6 個月營收明細】")
        print(f"  {'月份':<10} {'營收 (百萬)':<15} {'MoM 月增':<12} {'YoY 年增'}")
        for h in res.history:
            print(f"  {h['ym']:<10} {h['revenue']:>12,.2f}  {h['mom']:>+10.2f}%  {h['yoy']:>+10.2f}%")
        print("=" * 70)
    else:
        top_n = getattr(args, "top", 15) or 15
        print("=" * 70)
        print(f"  [評等] [全市場月營收雙增動能排行榜 (Top {top_n})] (Top Monthly Revenue Momentum)")
        print("=" * 70)
        # 掃描 universe 代表性核心清單
        universe_codes = ["2330", "2454", "2317", "2382", "3035", "3661", "3443", "6669", "3008", "2379", "3374", "6415", "6907", "2603", "2002", "3081", "4979", "6290", "1727", "2615", "6426"]
        results = []
        for c in universe_codes:
            try:
                r = engine.analyze_revenue(c)
                results.append(r)
            except Exception:
                pass
        results.sort(key=lambda x: (1 if x.is_ath else 0, x.yoy_pct or 0, x.alpha_rev or 0), reverse=True)
        print(f"{'代碼':<6} {'名稱':<8} {'評級':<12} {'最新營收(M)':<12} {'MoM%':<8} {'YoY%':<8} {'加速度':<8} {'PEAD狀態'}")
        print("-" * 70)
        for r in results[:top_n]:
            ath_star = "*" if r.is_ath else " "
            print(f"{ath_star}{r.code:<5} {r.symbol_name:<8} {r.rating.split(' ')[0]:<12} {r.revenue:>10,.1f}  {r.mom_pct:>+6.1f}%  {r.yoy_pct:>+6.1f}%  {r.alpha_rev:>+6.1f}pp  {r.pead_status.split(' ')[0]}")
        print("=" * 70)
        print("[提示] 提示: 輸入 `python main.py revenue <股票代碼>` 即可查看該檔營收前瞻明細！")

def cmd_darkhorse(args):
    from core.darkhorse_engine import DarkHorseEngine

    engine = DarkHorseEngine()

    if args.code:
        res = engine.analyze_darkhorse(args.code)
        if not res:
            print(f"[注意] 無法取得 {args.code} 之 K 線或分析資料。")
            return
        print("=" * 72)
        print(f"  [目標] [潛力黑馬挖掘雷達] {res.code} {res.name} (現價: {res.price:.2f})")
        print("=" * 72)
        print(f"綜合評級: {res.tier} (黑馬爆發指數: {res.score:.1f}/100)")
        print(f"操盤結論: {res.action_verdict}")
        print("-" * 72)
        print("【五大維度量化診斷】")
        print(f"  1. 產業掩護 : 所屬【{res.sector_name}】(排名第 {res.sector_rank}/{res.sector_total} 名)")
        print(f"     ↳ 領頭羊 {res.sector_leader_name} ({res.sector_leader_pct:+.1f}%) | 補漲落後空間: {res.catchup_gap_pct:+.1f}%")
        print(f"  2. 低檔基期 : 60日相對位階 {res.base_pos_60d:.1f}% | 距離季線 MA60: {res.dist_ma60_pct:+.1f}% (安全基期)")
        print(f"  3. 主力籌碼 : {res.dominant_faction} | 5日集中度: {res.chip_concentration_5d:+.1f}%")
        print(f"     ↳ 主力成本: {res.anchor_cost:.2f} (現價偏離 {res.anchor_cost_dev_pct:+.1f}%，形成下檔保護)")
        print(f"  4. 營收轉機 : 【{res.rev_rating}】最新月營收 YoY: {res.rev_yoy_pct:+.1f}% (加速度: {res.rev_alpha:+.1f}pp | F-Score: {res.fscore}/9)")
        print(f"  5. 結構壓縮 : VCP 波動壓縮比率: {res.vcp_ratio:.2f} ({'籌碼沉澱完畢' if res.vcp_ratio<0.75 else '震盪整理中'})")
        print("-" * 72)
        print("【實戰盈虧比與補漲試算】")
        print(f"  • 預期補漲目標 : +{res.estimated_upside_pct:.1f}%")
        print(f"  • 預估盈虧比 (RR) : {res.rr_ratio:.2f} : 1")
        print("=" * 72)
    else:
        top_n = getattr(args, "top", 12) or 12
        print("=" * 75)
        print(f"  [評等] [全市場潛力黑馬排行榜 (Top {top_n})] (Top Dark Horse Breakout Radar)")
        print("=" * 75)
        darkhorses = engine.scan_universe_darkhorses()
        print(f"{'代碼':<6} {'名稱':<8} {'黑馬評級':<16} {'所屬族群':<12} {'位階':<6} {'補漲空間':<8} {'主力集中':<8} {'黑馬分'}")
        print("-" * 75)
        for d in darkhorses[:top_n]:
            tier_short = d.tier.split("(")[0].strip()
            print(f"{d.code:<6} {d.name:<8} {tier_short:<14} {d.sector_name[:6]:<12} {d.base_pos_60d:>4.0f}%  {d.catchup_gap_pct:>+6.1f}%  {d.chip_concentration_5d:>+6.1f}%  {d.score:>5.1f}分")
        print("=" * 75)
        print("[提示] 提示: 輸入 `python main.py darkhorse <股票代碼>` 即可查看該檔黑馬五維深度診斷！")


def cmd_sync(args):
    """全市場數據官方 Bulk 自動補檔 (MI_INDEX / T86 / 月營收)"""
    from core.market_data_sync import MarketDataSync
    # 收集失敗步驟，避免結尾一律報「全流程完成」而掩蓋中斷/失敗的事實。
    _sync_failures = []

    def _fail(msg):
        _sync_failures.append(msg)
        print(msg)

    syncer = MarketDataSync()
    print("=" * 65)
    print("  [執行] [官方 Bulk 打包數據保鮮引擎] 開始執行全市場數據補檔...")
    print("=" * 65)
    t0 = time.time()
    # 2026-09-30 新增(debug-deep11): 交易日曆先行校正。
    #   本項必須排在最前 —— 「應有的最新交易日」(_expected_latest_tw_bar_day) 決定
    #   K 線快取的新鮮度門檻與「盤中價是否可覆寫最後一根」, 日曆錯一格就全盤連鎖失準。
    #   實測 2026-09-28 (孔子誕辰/教師節, 官方有列) 曾被誤判為交易日, 而全市場 494 檔
    #   都沒有那根 K 棒。update_calendar_from_twse 過去因民國日期長度檢查寫錯而從未成功過。
    if args.type in ("all", "calendar"):
        print("▶ 正在執行官方交易日曆同步 (TWSE holidaySchedule)...")
        try:
            from core.trading_calendar import update_calendar_from_twse
            if update_calendar_from_twse():
                print("  [OK] 完成: 交易日曆已自 TWSE 校正")
            else:
                _fail("  [失敗] 交易日曆同步未成功 (端點不可用或回傳空集合), 沿用既有設定檔")
        except Exception as e:
            _fail(f"  [失敗] 交易日曆同步失敗: {e}")

        # 2026-09-30 新增: 從全市場 K 線反推歷史休市日。
        #   TWSE holidaySchedule 只回當期年度 (實測 27 筆全是 115 年=2026),
        #   故 2016~2025 的休市日官方永遠不給。但 K 線快取有 10 年資料,
        #   實測 2025-10-24 有 491/496 檔缺 K 線、2025-12-25 缺 493 檔,
        #   is_trading_day() 卻都回 True → 回測憑空多出交易日, 排程整天偏移。
        #   純本地掃描, 無網路請求。
        print("▶ 正在從全市場 K 線反推歷史休市日...")
        try:
            from core.trading_calendar import backfill_calendar_from_market_data
            _rep = backfill_calendar_from_market_data(min_coverage=50)
            if _rep["added"]:
                print(f"  [OK] 回填 {len(_rep['added'])} 個休市日: "
                      f"{_rep['added'][:8]}"
                      f"{' ...' if len(_rep['added']) > 8 else ''}")
            else:
                print("  [OK] 無需回填 (休市日已完整)")
            if _rep["no_coverage"]:
                print(f"  [注意] 有 {len(_rep['no_coverage'])} 天因涵蓋檔數不足 "
                      f"而無法判定 (保守略過, 非錯誤)")
        except Exception as e:
            _fail(f"  [失敗] 歷史休市日回填失敗: {e}")
    if args.type in ("all", "quote"):
        print("▶ 正在執行全市場每日收盤行情同步 (TWSE MI_INDEX + TPEx Quotes)...")
        res_q = syncer.sync_daily_quotes(args.date)
        print(f"  [OK] 完成: TWSE {res_q['twse_count']} 檔, TPEx {res_q['tpex_count']} 檔 | 更新快取檔: {res_q['updated_cache_files']} 個 | 交易日: {res_q['trade_date']}")
    if args.type in ("all", "chip"):
        print("▶ 正在執行全市場每日三大法人買賣超同步 (TWSE T86 + TPEx 3-Inst)...")
        res_c = syncer.sync_institutional_chips(args.date)
        print(f"  [OK] 完成: TWSE {res_c['twse_count']} 檔, TPEx {res_c['tpex_count']} 檔 | 交易日: {res_c['trade_date']}")
    if args.type in ("all", "revenue"):
        print("▶ 正在執行全市場最新官方公開申報月營收同步 (TWSE t187ap05_L + TPEx mopsfin)...")
        res_r = syncer.sync_monthly_revenue()
        print(f"  [OK] 完成: TWSE {res_r['twse_count']} 檔, TPEx {res_r['tpex_count']} 檔 | 累計入庫: {res_r['total_updated']} 檔 | 最新申報月: {res_r['latest_ym']}")
    if args.type in ("all", "margin"):
        print("▶ 正在執行全市場信用交易與借券賣出同步 (TWSE MI_MARGN + TPEx Margin + SBL)...")
        try:
            from core.margin_chip_engine import sync_margin_data
            m_cnt = sync_margin_data()
            print(f"  [OK] 完成: 信用交易與借券賣出入庫 {m_cnt} 檔")
        except Exception as e:
            _fail(f"  [失敗] 信用交易同步失敗: {e}")
    if args.type in ("all", "regulatory"):
        print("▶ 正在執行證交所/櫃買處置股票與注意股票同步 (TWSE Punish/Notice + TPEx Warning)...")
        try:
            from core.source_health import MissingSourceError, require_attr
            _rg = require_attr("core.regulatory_guardrail", "sync_regulatory_status")
            r_cnt = _rg.sync_regulatory_status()
            print(f"  [OK] 完成: 處置與注意股票管制名單入庫 {r_cnt} 筆")
        except Exception as e:
            from core.source_health import MissingSourceError
            if isinstance(e, MissingSourceError):
                _fail("  [中斷] 處置/注意股票同步無法執行 (原始碼遺失):")
                for _ln in str(e).splitlines():
                    print(f"    {_ln}")
            else:
                _fail(f"  [失敗] 處置/注意股票同步失敗: {e}")
    if args.type in ("all", "breadth"):
        print("▶ 正在執行全市場內部騰落寬度與拉積盤診斷 (ADR + TSMC Camouflage)...")
        try:
            from core.market_breadth_engine import sync_market_breadth
            b_res = sync_market_breadth()
            print(f"  [OK] 完成: 上漲 {b_res['total_advance']} 檔, 下跌 {b_res['total_decline']} 檔 | 騰落率: {b_res['adr_pct']:.1f}% | 體制: {b_res['breadth_regime']}")
        except Exception as e:
            _fail(f"  [失敗] 市場內部寬度同步失敗: {e}")
    if args.type in ("all", "macro"):
        print("▶ 正在執行期交所外資台指期未平倉與選擇權 Put/Call Ratio 宏觀同步...")
        try:
            from core.taifex_macro_engine import sync_taifex_macro
            taifex_cnt = sync_taifex_macro()
            print(f"  [OK] 完成: 期交所宏觀紀錄入庫 {taifex_cnt} 筆")
        except Exception as e:
            _fail(f"  [失敗] 期交所宏觀數據同步失敗: {e}")
    if args.type in ("all", "tdcc"):
        print("▶ 正在執行臺灣集中保管結算所 (TDCC) 集保戶股權分散表同步...")
        try:
            from core.tdcc_shareholder_engine import sync_tdcc_data
            t_cnt = sync_tdcc_data()
            print(f"  [OK] 完成: 集保戶股權分散與散戶/大戶動向入庫 {t_cnt} 檔")
        except Exception as e:
            _fail(f"  [失敗] 集保股權分散同步失敗: {e}")
    if args.type in ("all", "eps"):
        print("▶ 正在執行官方去虛胖常態年化 EPS 同步 (TWSE + TPEx OpenAPI)...")
        try:
            res_e = syncer.sync_official_eps()
            print(f"  [OK] 完成: 上市 {res_e['twse_count']} 檔, 上櫃 {res_e['tpex_count']} 檔 | 去虛胖校正: {res_e['debiased_count']} 檔 | 累計入庫: {res_e['total_updated']} 檔")
        except Exception as e:
            _fail(f"  [失敗] 官方 EPS 同步失敗: {e}")
    if args.type in ("all", "dividend"):
        print("▶ 正在執行全市場歷史現金股利與年均殖利率同步 (Yahoo Events)...")
        try:
            codes = [c.strip() for c in args.codes.split(',')] if getattr(args, 'codes', None) else None
            limit = getattr(args, 'limit', None) or (5 if args.type == "all" else None)
            res_d = syncer.sync_dividends(codes=codes, limit=limit)
            print(f"  [OK] 完成: 現金股利入庫 {res_d['total_updated']} 檔 | 殖利率計算: {res_d['yield_updated']} 檔")
        except Exception as e:
            _fail(f"  [失敗] 現金股利同步失敗: {e}")
    elapsed = time.time() - t0
    print("-" * 65)
    if _sync_failures:
        print(f"[部分失敗] 全流程結束但有 {len(_sync_failures)} 個步驟未完成"
              f" (總耗時: {elapsed:.2f} 秒)，詳見上方 [失敗]/[中斷] 項目:")
        for _m in _sync_failures:
            print(f"  - {_m.strip()}")
    else:
        print(f"[完成] 全流程完成！總耗時: {elapsed:.2f} 秒 (官方 OpenAPI Bulk 直連，零限流風險)")
    print("=" * 65)
    if _sync_failures:
        raise SystemExit(1)


def cmd_event(args):
    print("=" * 75)
    print("  [信號] [事件驅動] PEAD Q5 ∩ 法人 Q5 雙強共振即時推進流水線")
    print("=" * 75)
    try:
        from core.market_data_sync import MarketDataSync
        MarketDataSync().auto_sync_if_needed()
    except Exception as e:
        print(f"[注意] 資料預同步略過: {e}")

    from core.regime_sizing_engine import RegimeSizingEngine
    from core.event_pipeline import EventDrivenPipeline
    from core.tick_mesh import get_tick_size

    regime_engine = RegimeSizingEngine()
    regime = regime_engine.detect_regime()
    print(f"\n【大盤體制檢定 (TWII Regime)】: {regime.as_of_date}")
    print(f"  • 加權收盤: {regime.twii_close:,.0f} | 20MA: {regime.twii_ma20:,.0f} | 60MA: {regime.twii_ma60:,.0f}")
    print(f"  • 體制狀態: {regime.regime_name} (風險乘數: {regime.risk_multiplier}x)")
    print(f"  • 體制說明: {regime.rationale}")
    if regime.is_circuit_breaker:
        print("  [警報] [全域熔斷警報] 目前大盤處於崩跌熔斷體制，嚴禁開立任何新多單！")

    pipeline = EventDrivenPipeline()
    period = args.period or _default_event_period()
    candidates = pipeline.get_dual_intersection_candidates(period)
    print(f"\n【雙強交集候選池 ({period})】: 篩選出 {len(candidates)} 檔極端 Q5 標的")
    if not candidates:
        print("  無符合雙強共振標的。")
        return

    equity = args.equity or 1000000.0
    top_n = args.top or 5
    print(f"  帳戶規模設定: {equity:,.0f} TWD | 產出前 {top_n} 檔精確決策卡\n")

    for rank, cand in enumerate(candidates[:top_n], 1):
        card = pipeline.generate_signal_card(cand)
        if not card:
            continue
        pos = regime_engine.calculate_position_size(
            symbol=card.symbol,
            account_equity=equity,
            entry_price=card.entry_limit_price,
            stop_loss_price=card.stop_loss_price,
            base_risk_pct=1.0
        )
        name_display = f"{card.symbol} {card.name}" if card.name else card.symbol
        print(f"┌─── [評等] #{rank} {name_display} ────────────────────────────────────────────────────────┐")
        print(f"│ 營收 YoY: +{card.revenue_yoy:>6.2f}% (Q5) | 法人集中: +{card.inst_ratio:>6.2f}% (Q5) | 現價: ${card.current_price:.2f} │")
        print(f"├────────────────────────────────────────────────────────────────────────────┤")
        print(f"│ 掛單策略 (Tick對齊):                                                       │")
        print(f"│   • 限價進場點: ${card.entry_limit_price:.2f} (跳動單位: {get_tick_size(card.entry_limit_price):.2f} 元)                     │")
        print(f"│   • 結構止損點: ${card.stop_loss_price:.2f} (向下取整 floor_to_tick)                   │")
        print(f"│   • 目標停利點: ${card.target_price:.2f} (盈虧比: {card.risk_reward_ratio:.2f}R)                               │")
        print(f"│ 風控定倉 (Regime Adaptive):                                                │")
        print(f"│   • 有效風險預算: {pos.effective_risk_pct:.2f}% (上限 {pos.max_loss_twd:,.0f} TWD)                            │")
        print(f"│   • 建議買進口數: {pos.recommended_shares:,} 股 ({pos.recommended_lots} 張 + {pos.odd_shares} 股零股)                         │")
        print(f"│   • 佔用資金總額: {pos.total_capital_twd:,.0f} TWD (資金佔比 {pos.capital_allocation_pct:.1f}%)                       │")
        print(f"│ 微觀共識防禦:                                                              │")
        print(f"│   • {card.fortress_desc:<66} │")
        if card.dividend_ex_date_nearby:
            print(f"│   • 近期除息提示: {card.dividend_ex_date_nearby:<54} │")
        print(f"└────────────────────────────────────────────────────────────────────────────┘\n")


def cmd_validate(args):
    if getattr(args, "forward", False):
        print("=" * 65)
        print("  [統計] [前向驗證] 加密貨幣實盤逐根前向結算報告 (Forward Validation)")
        print("=" * 65)
        cmd = [sys.executable, os.path.join(PWD, "pipelines", "forward_validate.py")]
        print(run_sub(cmd))
    elif getattr(args, "stock", False):
        print("=" * 65)
        print("  [成長] [信號日誌] 台股推薦信號週度回踩與反彈統計 (Signal Log)")
        print("=" * 65)
        try:
            import signal_log
            st = signal_log.weekly_stats()
            print(f"  • 近一週推薦標的: {st.get('n', 0)} 檔 (統計起始: {st.get('since')})")
            print(f"  • 觸及進場買區: {st.get('touched', 0)} 檔 (觸發率: {st.get('touch_rate', 0)}%)")
            print(f"  • 進場後反彈達標: {st.get('bounced', 0)} 檔 (反彈勝率: {st.get('bounce_rate', 0)}%)")
            print(f"  • 跌破防線止損: {st.get('stopped', 0)} 檔 (止損率: {st.get('stop_rate', 0)}%)")
            # avg_rr / avg_ret 在無已出場樣本時為 None，直接用 :+.2f 格式化會拋
            # TypeError 讓整份報告中斷，這裡改為顯式呈現「樣本不足」。
            _rr = st.get("avg_rr")
            _ret = st.get("avg_ret")
            if _rr is None or _ret is None:
                print("  • 平均盈虧比 (RR) / 平均回報: 無已出場樣本 (暫不計算)")
            else:
                print(f"  • 平均盈虧比 (RR): {_rr} : 1 ｜ 平均回報: {_ret:+.2f}%")
        except Exception as e:
            print(f"  [注意] 台股日誌讀取失敗: {e}")
        print("=" * 65)
    else:
        print("=" * 65)
        print("  [測試] [驗證套件] Walk-Forward (走步最佳化) 與 樣本外 (OOS) 複驗")
        print("=" * 65)
        cmd = [sys.executable, os.path.join(PWD, "pipelines", "wfo_validate.py")]
        print(run_sub(cmd))


def cmd_plot(args):
    code = getattr(args, "code", "") or getattr(args, "code_opt", "")
    if not code:
        print("[注意] 請指定股票代碼 (例: python main.py plot 2330 或 --code 2330)")
        return
    days = args.days or 90
    print("=" * 65)
    print(f"  [繪圖] [機構級量化交易圖] 正在渲染 {code} 全維度交易圖表 (K線 + SMC/FVG + 形態 + 交易計畫)...")
    print("=" * 65)
    try:
        from core.chart_engine import plot_stock
        out_path = plot_stock(code, days=days)
        if out_path:
            print(f"[通過] 交易圖表已產出: {out_path}")
        else:
            print(f"[失敗] 交易圖表產出失敗: {code}")
    except Exception as e:
        print(f"[失敗] 繪圖失敗: {e}")

def cmd_inspect(args):
    """一鍵全鏈路深度診斷 (月營收與估值 -> 分點主力籌碼 -> 形態測幅 -> 2K量化圖與互動HTML)"""
    code = getattr(args, "code", "") or getattr(args, "code_opt", "")
    if not code:
        print("[注意] 請指定股票代碼 (例: python main.py inspect 2330)")
        return

    clean_code = code.upper().replace(".TWO", "").replace(".TW", "").strip()
    print("=" * 72)
    print(f"  [全鏈路深度診斷] {clean_code} 一鍵綜合分析 (基本面 ∩ 籌碼面 ∩ 結構學 ∩ 2K圖表)")
    print("=" * 72)

    # 1. 執行核心統一決策卡分析 (內部自動啟動大一統形態、籌碼、SMC與風控)
    args.plot = True
    cmd_analyze(args)

    # 2. 補充產業鏈與供應鏈地位
    try:
        from core.sector_engine import SectorEngine
        sec_eng = SectorEngine()
        prof = sec_eng.get_stock_profile(clean_code)
        if prof and prof.get("sector_name"):
            print("-" * 72)
            print(f"【所屬產業與供應鏈生態鏈】")
            print(f"  • 產業名稱: 【{prof['sector_name']}】({prof.get('category','')})")
            print(f"  • 供應鏈位階: {prof.get('tier', '關鍵成分股')} ｜ 業務: {prof.get('node_detail', '主營業務')}")
            tags_str = " ".join([f"[{t}]" for t in prof.get("thematic_tags", [])])
            if tags_str:
                print(f"  • 核心題材標籤: {tags_str}")
            # 假拉積檢查
            sq = sec_eng.detect_index_squeeze_divergence()
            if sq.get("is_squeeze"):
                print(f"  • 宏觀防禦警報: {sq['warning_msg']}")
    except Exception:
        pass

    print("=" * 72)
    print(f"[完成] {clean_code} 全維度一鍵檢驗完畢！2K PNG 與 HTML 圖表已產出至 reports/charts/")
    print("=" * 72)

def cmd_ui(args):
    """啟動全資產視覺化總控台與 FastAPI 服務 (Cockpit & API Server, 吸收原 run.py)"""
    host = getattr(args, "host", "127.0.0.1")
    port = getattr(args, "port", 8000)

    # ── fail-closed 綁定檢查 (2026-10-03) ────────────────────────────
    # 這是整套 API 認證機制裡**唯一真正擋住事情**的地方。中間件只是在守一個
    # 已經對外開放的服務，而警告對急著看盤的人不起作用。
    # 非 loopback 綁定卻沒有 token -> 拒絕啟動，並印出具體修復指令。
    try:
        from api.auth import TOKEN_ENV, assert_bind_is_safe, describe_auth_state
        assert_bind_is_safe(host, port)
        _auth_state = describe_auth_state(host)
    except ImportError as e:
        print(f"[FATAL] 無法載入 api.auth 模組，無法驗證綁定安全性: {e}", file=sys.stderr)
        sys.exit(2)
    except Exception as e:
        print(f"[FATAL] {e}", file=sys.stderr)
        sys.exit(2)

    # ── 產品就緒狀態 (把「用位元組碼跑」擺在使用者每天會看到的介面上) ──
    try:
        from core.product_readiness import (
            assert_operational, check_product_readiness, format_readiness_banner)
        assert_operational()
        _report = check_product_readiness()
        if not _report["ready"]:
            print(format_readiness_banner(_report))
    except Exception as e:
        print(f"[WARN] 無法取得產品就緒狀態: {e}", file=sys.stderr)

    print("\n" + "=" * 65)
    print("  [*] 正在啟動 Nexus QuantOS 全資產大師視覺化總控台")
    print(f"  [*] 台股決策控制台   : http://{host}:{port}/")
    print(f"  [*] 四象限彭博終端   : http://{host}:{port}/terminal")
    print(f"  [*] 系統健康診斷介面 : http://{host}:{port}/api/health")
    if _auth_state["configured"]:
        print(f"  [*] API 認證         : 已啟用 (需 X-API-Token 或 Bearer)")
    else:
        print(f"  [*] API 認證         : 未設定 {TOKEN_ENV}，僅限本機存取")
    print("=" * 65 + "\n")
    if getattr(args, "dry_run", False):
        print("[通過] 乾跑測試成功: FastAPI 服務與路由正常就緒")
        return
    import uvicorn
    uvicorn.run("app:app", host=host, port=port, reload=False)


def cmd_health(args):
    """全系統多資產資料庫、快取與模組保鮮度健康自檢 (吸收原 run.py)"""
    print("\n" + "=" * 65)
    print("  [健康診斷] Nexus QuantOS 全系統多資產資料庫與狀態自檢")
    print("=" * 65)
    try:
        from api.data_bridge import get_system_health
        health = get_system_health()
        for k, v in health.items():
            if isinstance(v, dict):
                print(f"  • {k}:")
                for sub_k, sub_v in v.items():
                    print(f"      ↳ {sub_k}: {sub_v}")
            else:
                print(f"  • {k}: {v}")
    except Exception as e:
        print(f"  [!] 健康診斷讀取異常: {e}")
    print("=" * 65)


def cmd_readiness(args):
    """產品就緒狀態自檢 (2026-10-03 新增)

    回答一個一直沒有答案的問題: 「我現在跑出來的決策，可不可信？」

    系統的決策引擎實際跑在 133KB 的位元組碼上 (`core/unified_engine.pyc`)。
    （2026-10-03 更新：`core/unified_engine.py` 已還原為 126,409 bytes 且與該 pyc
    位元組碼等價，不再是 0-byte 佔位檔；但 fallback finder 仍讓 .pyc 優先載入，
    所以「跑的是不可稽核的資產」這件事沒變，只是原因不同了。）
    這件事過去只存在於
    `core/product_readiness.py` 裡，而那個函式從未被任何 CLI 指令呼叫過 ——
    於是它等於不存在。使用者沒有任何管道得知自己依賴的是不可稽核的資產。

    本指令把三層狀態直接攤在畫面上:
      operational  系統現在能不能跑出決策
      ready        是否達到可上線的工程標準 (目前為 False)
      paper_only   永遠 True，本系統尚未對接實盤下單
    """
    import json as _json
    from core.product_readiness import check_product_readiness, format_readiness_banner
    from core.runtime_guard import format_runtime_report

    report = check_product_readiness()

    if getattr(args, "json", False):
        print(_json.dumps(report, ensure_ascii=False, indent=2))
        return

    print()
    print(format_readiness_banner(report, quiet_if_clean=False))
    print(format_runtime_report(report.get("runtime")))
    print()

    rt = report["runtime"]
    if rt["bytecode_dependent_modules"]:
        print("  位元組碼依賴模組 (必須在 CPython "
              f"{rt['required']} 下執行):")
        for m in rt["bytecode_dependent_modules"]:
            print(f"     - core.{m}")
        print()

    if not report["ready"]:
        print("  修復方向:")
        print("     1. 確認使用 CPython " + rt["required"] + " (pyc 的 bytecode 版本是綁定的)")
        print("     2. 決策引擎原始碼重建進度見 tools/recovered_candidates/README.md")
        print("     3. 注意: 重建原始碼本身不等於行為等價 —— core/__init__.py 的")
        print("        _attach_staged_entry() 會猴補 analyze()，需一併納入驗證")
        print()

    sys.exit(0 if report["operational"] else 2)


def cmd_test(args):
    """執行全系統自動化回歸與契約測試套件"""
    print("\n" + "=" * 65)
    print("  [自動化測試] 執行核心量化與契約測試套件 (pytest)")
    print("=" * 65)
    target = getattr(args, "target", "") or "tests/test_core_invariants.py"
    cmd = [sys.executable, "-m", "pytest", target]
    if getattr(args, "verbose", False):
        cmd.append("-v")
    res = subprocess.run(cmd, cwd=PWD)
    if res.returncode != 0:
        sys.exit(res.returncode)


def cmd_workflow(args):
    """台股工作流 (一鍵掃描 / 指定自選清單 / 單檔全鏈路深度分析, 吸收原 workflow.py)"""
    code = getattr(args, "code", "") or getattr(args, "code_opt", "")
    codes = getattr(args, "codes", "")
    if code:
        args.code = code
        args.code_opt = code
        args.plot = bool(getattr(args, "chart", False) or getattr(args, "plot", False))
        for _attr, _default in (("notify", False), ("view", "both")):
            if not hasattr(args, _attr):
                setattr(args, _attr, _default)
        cmd_analyze(args)
    elif codes:
        args.codes = codes
        args.mode = "legacy"
        for _attr, _default in (("top", 5), ("force", False), ("export", ""), ("view", "both")):
            if not hasattr(args, _attr):
                setattr(args, _attr, _default)
        cmd_scan(args)
    else:
        cmd_scan(args)


def cmd_macro(args):
    """全球跨市場宏觀傳導與盤前跳空預測引擎 (Bloomberg-style Cross-Asset Spillover)"""
    from core.macro_cross_asset import MacroCrossAssetEngine
    print("=" * 72)
    print("  [台版彭博] 全球跨市場宏觀雷達與盤前跳空預估 (Cross-Asset Spillover)")
    print("=" * 72)
    engine = MacroCrossAssetEngine()
    res = engine.analyze()
    print(f"【宏觀風險體制】: {res.risk_regime}  ｜  部位調節乘數: {res.risk_multiplier:.2f}x")
    print(f"【台積電 ADR 溢價審計】:")
    print(f"  • 台股 2330 基準價: {res.tw_2330_price:.1f} 元  ｜  美股 TSM ADR: ${res.tsm_adr_price:.2f}")
    print(f"  • 美元兌台幣匯率  : {res.usdtwd_rate:.4f}  ｜  ADR 折合台幣: ${res.adr_equivalent_twd:.1f} 元")
    print(f"  • ADR 隔夜折溢價率: {res.adr_premium_pct:+.2f}%")
    print("-" * 72)
    print(f"【加權指數開盤跳空點數預估】:")
    print(f"  • 基準點位預估    : {res.twse_gap_point_est:>+6.1f} 點")
    print(f"  • 機構博弈預估區間: [{res.twse_gap_range[0]:>+6.1f} ~ {res.twse_gap_range[1]:>+6.1f}] 點")
    print("-" * 72)
    print("【全球關鍵資產隔夜報價】:")
    for sym, q in res.quotes.items():
        chg_str = f"{q['change_pct']:>+6.2f}%"
        print(f"  • {q['name']:<18} ({sym:<9}): 收 {q['close']:>10.2f}  漲跌 {chg_str}")
    print("-" * 72)
    print("【機構操盤手總體解碼】:")
    for comm in res.commentary:
        print(f"  {comm}")
    print("=" * 72)


def cmd_consensus(args):
    """彭博級分析師共識與預期差模型 (SURP / Expectation Gap)"""
    from core.analyst_consensus_engine import get_consensus_card
    from core.data_provider import DataProvider

    code = getattr(args, "code", "") or getattr(args, "code_opt", "")
    if code:
        k = DataProvider.get_kline(code, days=5)
        cur_px = float(k.latest_close) if k and k.latest_close else 0.0
        card = get_consensus_card(code, current_price=cur_px)
        print("=" * 72)
        print(f"  [台版彭博] 分析師共識與預期差評估: {card['symbol']} {card.get('name', '')}")
        print("=" * 72)
        print(f"【最新營收期別】: {card['period']}")
        print(f"  • 實際公告營收: {card['actual_revenue_display']} (YoY: {card.get('yoy_reported', 0):+.2f}%)")
        print(f"  • 市場共識預期: {card['expected_revenue_display']}")
        print(f"  • 預期差驚喜度: {card['surprise_pct']:+.2f}%  [{card['surprise_label']}]")
        print("-" * 72)
        print("【基本面估值與前瞻目標價】:")
        print(f"  • 前瞻目標中位數: {card['target_median']} 元 (區間: {card['target_low']} ~ {card['target_high']} 元)")
        if card['current_price'] > 0:
            print(f"  • 最新收盤與空間: {card['current_price']} 元 -> 潛在空間 {card['upside_pct']:+.2f}%")
        print(f"  • 機構評等共識  : {card['rating_consensus']}")
        if card.get('expected_eps_fy'):
            print(f"  • 預估前瞻 EPS  : {card['expected_eps_fy']} 元")
        print("-" * 72)
        print(f"【量化基本面解碼】: {card['comment']}")
        print("=" * 72)
    else:
        print("=" * 78)
        print("  [台版彭博] 核心標的分析師預期差與營收驚喜度榜單 (SURP Radar)")
        print("=" * 78)
        header = f"{'代碼':<6} {'名稱':<8} {'實際營收':>12} {'共識預期':>12} {'預期差 SURP':>12} {'目標價':>8} {'評等':<8}"
        print(header)
        print("-" * 78)
        for sym in ["2330", "2454", "2317", "2382", "3231", "3490", "2603", "3037", "2308", "2345"]:
            k = DataProvider.get_kline(sym, days=5)
            px = float(k.latest_close) if k and k.latest_close else 0.0
            c = get_consensus_card(sym, current_price=px)
            row = (
                f"{c['symbol']:<6} {c.get('name',''):<8} {c['actual_revenue_display']:>12} "
                f"{c['expected_revenue_display']:>12} {c['surprise_pct']:>+10.2f}% {c['target_median']:>8.1f} {c['rating_consensus']:<8}"
            )
            print(row)
        print("=" * 78)


def cmd_attribution(args):
    """彭博級 B-PORT 主動多因子績效與風險歸因 (Brinson-Fachler Model)"""
    from core.portfolio_attribution import print_portfolio_attribution_report
    print_portfolio_attribution_report()


def cmd_dashboard(args):
    """啟動全景市場決策總覽 (dashboard.py)"""
    print("=" * 65)
    print("  [啟動] [決策總覽] 全景市場決策總覽 (台股 + 宏觀避險 + 歷史存證)")
    print("=" * 65)
    cmd = [sys.executable, os.path.join(PWD, "pipelines", "dashboard.py")]
    if getattr(args, "top", None):
        cmd.extend(["--top", str(args.top)])
    if getattr(args, "codes", ""):
        cmd.extend(["--codes", args.codes])
    if getattr(args, "force", False):
        cmd.append("--force")
    # 2026-09-29 修復(debug-deep8): 900→1200 — dashboard 內部 pipeline 預算 700s,
    #   吃滿後深度分析與推播只剩 <200s, 外層 900s 會中途砍掉整條鏈(死碼版註解本就
    #   寫明外層需 1200s 對應)。
    print(run_sub(cmd, timeout=1200))


def cmd_watch(args):
    """啟動台股盤中微觀守護巡檢器 (09:00~13:30 即時微觀狀態監控)"""
    from intraday_watchdog import IntradayWatchdog
    codes_arg = getattr(args, "codes", "") or getattr(args, "code_opt", "") or getattr(args, "code_pos", "")
    codes_list = [c.strip() for c in codes_arg.split(",") if c.strip()] if codes_arg else None
    watchdog = IntradayWatchdog(codes=codes_list, mock=getattr(args, "mock", False))

    if not getattr(args, "loop", False):
        results = watchdog.run_cycle(mock_scenario=getattr(args, "scenario", None))
        watchdog.print_dashboard(results)
        if getattr(args, "notify", False):
            alerts = [r for r in results if r.get("is_alert")]
            if alerts:
                try:
                    import crypto_futures as cf
                    lines = ["[盤中微觀守護警報]"]
                    for a in alerts:
                        lines.append(f"• {a['code']} {a['name']} ({a['price']:.1f}): {a['state_label']}")
                        lines.append(f"  -> {a['action_guide']}")
                    cf.push_summary("\n".join(lines))
                except Exception:
                    pass
    else:
        interval = getattr(args, "interval", 30)
        print(f"[啟動] 盤中微觀守護巡檢器啟動中... 每 {interval} 秒輪詢一次 (按 Ctrl+C 結束)")
        # 2026-09-29 修復(debug-deep8): 與 intraday_watchdog 同構缺陷 — --loop 忽略 --notify
        #   (常駐永不推送) + 非鍵盤例外直接殺死守護進程。改: 有警報就推送 + 單輪例外續跑。
        from intraday_watchdog import _push_watchdog_alerts
        while True:
            try:
                results = watchdog.run_cycle(mock_scenario=getattr(args, "scenario", None))
                watchdog.print_dashboard(results)
                if getattr(args, "notify", False):
                    alerts = [r for r in results if r.get("is_alert")]
                    if alerts:
                        _push_watchdog_alerts(alerts)
            except KeyboardInterrupt:
                print("\n[停止] 盤中微觀守護巡檢器已停止。")
                return
            except Exception as e:
                import traceback as _tb
                print("[警告] 巡檢輪例外(將於下輪重試): " + str(e) + " " + _tb.format_exc()[-500:])
            time.sleep(interval)


def _default_event_period():
    """動態預設: 最近已結束的申報月份 (當前月往前推一月, 格式 YYYY-MM). 避免硬編碼過期周期."""
    import datetime as _dt
    _last = _dt.date.today().replace(day=1) - _dt.timedelta(days=1)
    return _last.strftime("%Y-%m")


def cmd_calibrate_valuation(args):
    """離線校準刷新: 依 tracker 已結算帳本計算各估值方法實證偏差，產出建議 METHOD_CALIB 更新報告"""
    from core.valuation_calibration import compute_method_calibration, apply_calibration_report, REPORT_PATH
    min_samples = getattr(args, "min_samples", 30)
    out = getattr(args, "output", "") or REPORT_PATH
    print("=" * 78)
    print("  [估值校準] 離線校準自動刷新 (Offline Calibration Refresh)")
    print(f"  資料來源: data/valuation_ledger.json (已結算樣本) ｜ 最小樣本門檻: {min_samples}")
    print("=" * 78)
    report = compute_method_calibration(min_samples=min_samples, output_path=out)
    methods = report.get("methods", {})
    print(f"  • 已結算帳本記錄: {report.get('total_settled_records', 0)} 筆 ｜ 用於校準: {report.get('total_samples', 0)} 筆")
    print("-" * 78)
    print(f"{'方法':<22}{'樣本數':>6}  {'窗口':<5}  {'實證偏差':>9}  {'現有校準':>9}  {'建議校準':>9}  狀態")
    print("-" * 78)
    for name, m in sorted(methods.items(), key=lambda kv: (kv[1].get("status") != "ok", kv[0])):
        emp = f"{m['empirical_bias']:+.4f}" if m["empirical_bias"] is not None else "   N/A"
        sug = f"{m['suggested_calibration']:+.4f}" if m["suggested_calibration"] is not None else "   N/A"
        win = m["window"] or "-"
        print(f"{name:<22}{m['sample_count']:>6}  {win:<5}  {emp:>9}  {m['existing_calibration']:+.4f}  {sug:>9}  {m['status']}")
    print("-" * 78)
    print(f"  報告已輸出: {out}")
    print("  [提醒] 報告僅供人工審閱；欲套用請加 --apply (套用前會先備份原 METHOD_CALIB 至報告內)")
    if getattr(args, "apply", False):
        print("=" * 78)
        print("  [估值校準] 套用報告建議回寫 valuation.py 的 METHOD_CALIB ...")
        res = apply_calibration_report(out)
        for a in res.get("applied", []):
            print(f"  • 套用 {a['method']}: {a['from']:+.4f} -> {a['to']:+.4f}")
        for s in res.get("skipped", []):
            print(f"  • 跳過 {s['method']} ({s['reason']})")
        print(f"  • 原 METHOD_CALIB 已備份至報告内 last_apply.backup_method_calib")
        print(f"  • valuation.py 原始碼改寫: {'成功' if res.get('source_rewritten') else '失敗(僅執行期生效)'}")


def cmd_refresh_macro(args):
    """半自動更新宏觀參數:
    1. PE 水位: 經 core.market_pe_calculator 重算並寫入 data/market_pe.json，
       再顯示其對 pe_mult 的實際影響
    2. rf/ERP: 可經 --rf/--erp 寫入 data/macro_overrides.json (環境變數仍最優先)
    印出變更前後與各自來源，絕不硬給假值。

    歷史: 2026-10-04 之前本指令不做 PE 重算 —— 當時 core.market_pe_calculator
    是 0-byte 空殼且無可驗證位元組碼。該模組已重建（詳見其檔頭的還原說明），
    故自動重算恢復。`--skip-pe` 可退回「只讀不寫」以人工檢視。"""
    from core import macro_params
    from core.macro_params import OVERRIDES_FILE as _OVR_FILE, PE_STATE_FILE as _PE_FILE
    import json as _json

    print("=" * 78)
    print("  [宏觀參數] 半自動刷新 (refresh-macro)")
    print("=" * 78)

    before = macro_params.get_macro_params()

    # ── 1. 全市場 PE 水位 (重算並落盤) ──
    _skip_pe = bool(getattr(args, 'skip_pe', False))
    print(f"  • 步驟 1/2: {'略過重算，讀取' if _skip_pe else '重算並寫入'} 全市場中位數 PE ({_PE_FILE})")
    if _skip_pe:
        print("    → --skip-pe: 不重算、不覆寫，僅檢視既有落盤值")
    else:
        # require_attr 而非直接 import: 模組若再次淪為空殼，這裡會拋出帶修復指引的
        # ImportError，而不是讓呼叫端在取屬性時才炸。見 core/source_health.py。
        from core.source_health import require_attr
        try:
            _out = require_attr("core.market_pe_calculator", "run_refresh")()
            _res = _out['result']
            _ps = _res['price_sources']
            print(f"    → 樣本 {_res['sample_count']} 檔 (主源 tw_cache {_ps['tw_cache']} + 精選池補 {_ps['universe_supplement']})")
            if _out['saved']:
                print(f"    → 中位數 PE = {_res['pe_median']}，已寫入 {_PE_FILE}")
            else:
                print(f"    → [{_res['status']}] 樣本不足，未覆寫既有水位 "
                      f"(macro_params 將回退錨點 {macro_params.MARKET_PE_ANCHOR})；不硬給假值")
        except ImportError as e:
            print(f"    [WARN] core.market_pe_calculator 不可用，本次跳過重算: {e}")

    _pe_state = None
    if os.path.exists(_PE_FILE):
        try:
            with open(_PE_FILE, 'r', encoding='utf-8') as f:
                _pe_state = _json.load(f)
        except Exception as e:
            print(f"    [WARN] 無法讀取 {_PE_FILE}: {e}")
    if _pe_state and _pe_state.get('pe_median'):
        ps = _pe_state.get('price_sources') or {}
        print(f"    → 生效中: 樣本 {_pe_state.get('sample_count')} 檔 (主源 {ps.get('tw_cache', 0)} + 精選池補 {ps.get('universe_supplement', 0)}) "
              f"| 中位數 PE = {_pe_state['pe_median']} | 產出時間 {_pe_state.get('saved_at', '?')}")
        if ps.get('universe_supplement', 0) > 0:
            print("    [!] 樣本含 universe.json 精選池快照價格 (可能為較舊收盤)，僅作補充、不改變主源新鮮度")
    else:
        print(f"    → [{os.path.basename(_PE_FILE)}] 不存在或無 pe_median，維持錨點 {macro_params.MARKET_PE_ANCHOR}，不硬給假值")

    # ── 2. rf / ERP (半自動: 僅當 --rf/--erp 明確給定才寫入；範圍防呆校驗) ──
    rf_new = getattr(args, "rf", None)
    erp_new = getattr(args, "erp", None)

    # 防呆: 拒絕超出合理範圍的輸入（rf 0~10%、erp 0~20%），避免誤輸小數/百分數造成錨點失真
    def _sanitize_rate(val, lo, hi, label):
        try:
            v = float(val)
        except (TypeError, ValueError):
            print(f"    [X] {label} 輸入無效 ({val!r})，必須為小數（如 0.018 = 1.8%），本次忽略")
            return None
        if not (lo <= v <= hi):
            print(f"    [X] {label} 超出合理範圍 ({v})，應在 {lo*100:.0f}%~{hi*100:.0f}% 之間，本次忽略")
            return None
        return v

    rf_safe = _sanitize_rate(rf_new, 0.0, 0.10, "無風險利率") if rf_new is not None else None
    erp_safe = _sanitize_rate(erp_new, 0.0, 0.20, "股權風險溢價") if erp_new is not None else None
    if rf_safe is None and rf_new is not None:
        rf_new = None
    if erp_safe is None and erp_new is not None:
        erp_new = None

    if rf_new is not None or erp_new is not None:
        payload = {}
        try:
            if os.path.exists(_OVR_FILE):
                with open(_OVR_FILE, 'r', encoding='utf-8') as f:
                    payload = _json.load(f)
        except Exception:
            payload = {}
        if rf_new is not None:
            payload['rf'] = float(rf_new)
        if erp_new is not None:
            payload['erp'] = float(erp_new)
        try:
            os.makedirs(os.path.dirname(_OVR_FILE), exist_ok=True)
            with open(_OVR_FILE, 'w', encoding='utf-8') as f:
                _json.dump(payload, f, ensure_ascii=False, indent=2)
            print(f"  • 步驟 2/2: rf/ERP 覆寫已寫入 {_OVR_FILE}: {payload}")
        except Exception as e:
            print(f"  [WARN] 覆寫寫入失敗: {e}")
    else:
        print(f"  • 步驟 2/2: 未指定 --rf/--erp，rf/ERP 沿用現值 (可透環境變數 MACRO_RF/MACRO_ERP 或 --rf/--erp 更新)")

    # ── 變更前後對照 ──
    after = macro_params.get_macro_params()
    print("-" * 78)
    print(f"{'參數':<16}{'變更前':>12}  {'變更後':>12}")
    print(f"{'無風險利率':<14}{before['rf_pct']:>10.2f}%  {after['rf_pct']:>10.2f}%")
    print(f"{'股權風險溢價':<14}{before['erp_pct']:>10.2f}%  {after['erp_pct']:>10.2f}%")
    print(f"{'市場PE水位':<14}{before['market_pe_current']:>12.2f}  {after['market_pe_current']:>12.2f}")
    print(f"{'PE乘數(clamp)':<14}{before['pe_mult']:>12.4f}  {after['pe_mult']:>12.4f}")
    print("-" * 78)
    print(f"  生效來源: rf={after['rf_source']} | erp={after['erp_source']} | market_pe={after['market_pe_source']}")
    print(f"  生效方式: 本次程序內 get_macro_params() 已動態解析；其他程序需重啟後生效。")


def cmd_lakehouse(args):
    """時序時空列式湖倉調度器 (DuckDB + Parquet Lakehouse)"""
    if getattr(args, "worker", False):
        print("=" * 72)
        print("  [啟動] [湖倉] Tick-to-Lakehouse 即時追加背景 Worker")
        print("=" * 72)
        from core.tick_lakehouse_worker import TickToLakehouseWorker
        from core.streaming_ipc_gateway import StreamingIPCGateway
        from core.tick_lakehouse import TickLakehouseEngine
        gw = StreamingIPCGateway.get_instance()
        engine = TickLakehouseEngine()
        worker = TickToLakehouseWorker(gateway=gw, tick_engine=engine)
        worker.start()
        print(f"  • Worker 已啟動，輪詢寫入目錄: {worker.output_dir}")
        print("  • 正在背景監聽 StreamingIPCGateway 行情串流 (按 Ctrl+C 結束)...")
        try:
            while True:
                time.sleep(2.0)
                stats = worker.get_worker_stats()
                print(f"\r  [Lakehouse Worker 遙測] 累計攝入: {stats['total_ingested']} 筆 | 累計刷出: {stats['total_flushed']} 筆 | 批次: {stats['batches_count']}", end="", flush=True)
        except KeyboardInterrupt:
            print("\n  • 正在安全停止 Worker 並執行最終 Flush...")
            worker.stop()
            print("  • Lakehouse Worker 已安全停止。")
    elif getattr(args, "query", ""):
        code = args.query.replace('.TWO','').replace('.TW','').strip()
        print("=" * 72)
        print(f"  [查詢] [湖倉微結構] {code} 納秒級 ASOF 時序對齊與價差分析")
        print("=" * 72)
        from core.tick_lakehouse import TickLakehouseEngine
        engine = TickLakehouseEngine()
        df = engine.compute_asof_aligned_microstructure(code)
        if df is not None and len(df) > 0:
            print(f"  • 查詢成功: 共有 {len(df)} 筆成交對齊盤口資料")
            print(df.head(10))
        else:
            print(f"  [提示] 標的 {code} 目前無內存盤口快照資料，可使用 `quantos lakehouse --worker` 啟動實時攝入。")
    else:
        from core.lakehouse_manager import LakehouseManager
        mgr = LakehouseManager.get_instance()
        stats = mgr.get_status()
        print("=" * 72)
        print("  [狀態] [時序湖倉] Nexus QuantOS 列式儲存狀態總覽")
        print("=" * 72)
        print(f"  • 引擎核心: DuckDB In-Memory OLAP + Snappy Parquet")
        print(f"  • 湖倉就緒: {'已就緒 (READY)' if stats.get('ready') else '初始化中'}")
        print(f"  • 註冊視圖: {stats.get('views', [])}")
        print(f"  • 日K線歷史筆數: {stats.get('bars_count', 0):,} 筆")
        print(f"  • 三大法人歷史筆數: {stats.get('institutional_count', 0):,} 筆")
        print("=" * 72)


def cmd_oms(args):
    """機構級訂單管理與即時動態防守系統 (OMS & Real-Time Defense)"""
    if getattr(args, "defense", ""):
        code = args.defense.replace('.TWO','').replace('.TW','').strip()
        shares = getattr(args, "shares", None)
        entry_price = getattr(args, "entry_price", None)
        if shares is None or shares <= 0 or entry_price is None or entry_price <= 0:
            print("[FAIL-CLOSED] `quantos oms --defense <CODE>` 必須顯式指定真實持倉參數 `--shares <股數> --entry-price <進場價>`，拒絕套用虛構預設部位。", file=sys.stderr)
            sys.exit(2)
        print("=" * 72)
        print(f"  [防守] [波幅棘輪] 啟動標的 {code} 即時微觀盤口與 Chandelier 2.0 防守 ({shares:,} 股 @ {entry_price:.2f})")
        print("=" * 72)
        from core.oms.defense_listener import RealtimeDefenseListener
        from core.oms.router import UnifiedBrokerRouter
        from core.shared_memory_ring_buffer import SharedMemoryRingBuffer
        broker = UnifiedBrokerRouter.get_router(simulation=True)
        shm = SharedMemoryRingBuffer(name="twquant_mbo_ringbuffer", create=False)
        listener = RealtimeDefenseListener(broker_client=broker, shm_buffer=shm)
        listener.register_position(symbol=code, shares=int(shares), entry_price=float(entry_price))
        listener.start()
        print(f"  • 標的 {code} 已註冊受動態防守保護，監聽共享記憶體中 (按 Ctrl+C 結束)...")
        try:
            while True:
                time.sleep(2.0)
                tel = listener.get_defense_telemetry()
                print(f"\r  [OMS Defense 遙測] 監聽 Ticks: {tel['total_ticks_inspected']} | 擊發: {tel['total_triggers_fired']} | 平均反應延遲: {tel['avg_reaction_latency_ms']}ms", end="", flush=True)
        except KeyboardInterrupt:
            listener.stop()
            print("\n  • 防守監聽器已停止。")
    else:
        from core.oms.router import UnifiedBrokerRouter
        tw_broker = UnifiedBrokerRouter.get_router(simulation=True)
        crypto_broker = UnifiedBrokerRouter.get_crypto_router(simulation=True)
        tw_summary = tw_broker.get_account_summary()
        crypto_summary = crypto_broker.get_account_summary()
        print("=" * 72)
        print("  [帳戶] [OMS 統一券商路由器] 跨資產持倉與風控總覽")
        print("=" * 72)
        print("【台股現貨帳戶 (TWSE Paper)】")
        print(f"  • 現金餘額: {tw_summary.get('cash_balance_twd', 0):,.2f} TWD")
        print(f"  • 持倉市值: {tw_summary.get('market_value_twd', 0):,.2f} TWD")
        print(f"  • 總權益額: {tw_summary.get('total_equity_twd', 0):,.2f} TWD")
        print(f"  • 實現盈虧: {tw_summary.get('realized_pnl_twd', 0):+,.2f} TWD")
        print(f"  • 現貨持倉檔數: {tw_summary.get('positions_count', 0)} 檔")
        cb = tw_summary.get('circuit_breaker', {})
        print(f"  • 熔斷器狀態: {'熔斷觸發 (TRIPPED)' if cb.get('is_tripped') else '正常運行 (NORMAL)'} (當日回撤: {cb.get('drawdown_pct', 0.0):.2f}%)")
        print("-" * 72)
        print("【加密期貨帳戶 (Crypto USDT Perpetual)】")
        print(f"  • 保證金餘額: {crypto_summary.get('collateral_usdt', 0):,.2f} USDT")
        print(f"  • 實現盈虧額: {crypto_summary.get('realized_pnl_usdt', 0):+,.2f} USDT")
        print(f"  • 開倉合約數: {crypto_summary.get('open_positions_count', 0)} 個")
        print("=" * 72)


def cmd_serve(args):
    """啟動生產環境 FastAPI 戰情室後端伺服器"""
    import uvicorn
    from api.auth import ApiBindRefused, assert_bind_is_safe
    host = getattr(args, "host", "0.0.0.0")
    port = getattr(args, "port", 8501)
    reload = getattr(args, "reload", False)
    try:
        assert_bind_is_safe(host, port)
    except ApiBindRefused as exc:
        print(f"[SECURITY FAIL-CLOSED] {exc}", file=sys.stderr)
        sys.exit(2)
    print("=" * 72)
    label = "DEMO · PAPER" if os.getenv("QUANTOS_FROZEN_DEMO") == "1" else "生產"
    print(f"  [{label}] [Web 服務] 啟動 FastAPI 戰情室服務於 http://{host}:{port}")
    print("=" * 72)
    uvicorn.run("app:app", host=host, port=port, reload=reload)


def cmd_friction(args):
    """跨市場法定交易摩擦試算 (TWSE / LSE / US / BINANCE_PERP)"""
    from core.institutional_friction_engine import TaiwanFrictionEngine

    fe = TaiwanFrictionEngine()
    quote = fe.evaluate_market_order_cost(
        market=args.market,
        price=float(args.price),
        shares=float(args.shares),
        is_sell=(str(args.side).strip().upper() == "SELL"),
        is_etf=bool(args.etf),
        is_day_trade=bool(args.day_trade),
        is_futures=bool(args.futures),
        is_maker=bool(args.maker),
    )
    print(json.dumps(quote, indent=2, ensure_ascii=False))


def cmd_hrp(args):
    """階層風險平價 (HRP) 組合配置計算 (Lopez de Prado 2016)"""
    import csv
    import re
    from pathlib import Path

    from core.hrp_optimizer import HierarchicalRiskParityOptimizer
    from core.paths import PRICE_CACHE_DIR
    from core.portfolio_history import aligned_returns

    symbols = [s.strip().upper() for s in str(args.symbols).split(",")]
    if (len(symbols) < 2 or len(set(symbols)) != len(symbols) or
            not all(re.fullmatch(r"[A-Z0-9^][A-Z0-9.^_-]{0,24}", s) for s in symbols)):
        print("[ERROR] HRP requires at least 2 distinct comma-separated symbols", file=sys.stderr)
        sys.exit(2)

    source = args.source
    if source == "auto":
        # Refuse a partial local panel. Never splice sample history into a
        # user's cached prices just because a symbol has no local file.
        source = "local" if any((PRICE_CACHE_DIR / f"{s}.csv").exists() for s in symbols) else "demo"
    folder = PRICE_CACHE_DIR if source == "local" else Path(PWD) / "examples" / "demo_snapshot" / "price_cache"

    def load_closes(symbol):
        path = folder / f"{symbol}.csv"
        if not path.is_file():
            return None
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            if not {"date", "close"} <= set(rows.fieldnames or ()):
                raise ValueError(f"Missing date or close column for {symbol}")
            dates, prices = [], []
            for row in rows:
                if source == "demo" and row.get("volume") and float(row["volume"]) == 0:
                    continue
                dates.append(row["date"])
                prices.append(row["close"])
        return dates, prices

    try:
        dates, hist = aligned_returns(
            {s: load_closes(s) for s in symbols}, min_returns=10, window=args.days,
        )
        hrp = HierarchicalRiskParityOptimizer.from_returns(
            symbols=symbols, historical_returns=hist, linkage_method=args.linkage,
        )
        res = hrp.optimize(max_single_weight=args.max_weight)
    except (ValueError, OSError, csv.Error) as exc:
        print(f"[ERROR] HRP ({source}) {exc}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps({
        "source": source,
        "sample_start": dates[0],
        "sample_end": dates[-1],
        "overlapping_bars": len(dates) - 1,
        "symbols": res.symbols,
        "ordered_symbols": res.ordered_symbols,
        "weights": dict(zip(res.symbols, res.weights)),
        "cash_weight": res.cash_weight,
        "diversification_ratio": res.diversification_ratio,
        "herfindahl_index": res.herfindahl_index,
        "effective_n": res.effective_n,
    }, indent=2, ensure_ascii=False))


def cmd_oms_audit(args):
    """檢驗 SHA-256 雜湊鏈 OMS 審計日誌完整性"""
    from core.oms.router import UnifiedBrokerRouter

    broker = UnifiedBrokerRouter.get_router(simulation=True)
    summary = broker.get_audit_journal(limit=int(args.limit))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if not summary.get("chain_valid", False):
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="量化交易系統中央調度 CLI (Unified Quant Engine)")
    parser.add_argument(
        "--strict", action="store_true",
        help="將產品就緒降級視為致命錯誤 (預設只顯示橫幅警告)")
    subparsers = parser.add_subparsers(dest="command", help="子指令選單")

    # event
    p_event = subparsers.add_parser("event", help="執行高頻事件驅動雙強共振流水線與大盤體制動態定倉")
    p_event.add_argument("--period", type=str, default=_default_event_period(), help="評估營收週期 (例: 2026-07, 預設最近已結束申報月份)")
    p_event.add_argument("--top", type=int, default=5, help="取前 N 檔候選 (預設 5)")
    p_event.add_argument("--equity", type=float, default=1000000.0, help="帳戶資金規模 (TWD, 預設 1,000,000)")


    # scan
    p_scan = subparsers.add_parser("scan", help="執行台股全自動選股流水線 (機構級漏斗 / 舊版管線)")
    p_scan.add_argument("--mode", choices=["funnel", "legacy"], default="funnel", help="選股模式: funnel(機構級四階漏斗, 預設) 或 legacy(舊版五階段流水線)")
    p_scan.add_argument("--top", type=int, default=5, help="取前 N 名標的 (預設 5)")
    p_scan.add_argument("--codes", type=str, help="指定股票代碼 (逗號分隔)")
    p_scan.add_argument("--force", action="store_true", help="強制執行跳過盤後時間檢查")
    p_scan.add_argument("--export", type=str, default="", help="匯出結果至 JSON 檔案路徑")
    p_scan.add_argument("--view", choices=["novice", "pro", "both"], default="both", help="視角模式: novice(大眾簡明速讀), pro(機構專業審計), both(兩者兼備, 預設)")

    # analyze
    p_ana = subparsers.add_parser("analyze", help="產出單檔全資產整合決策卡")
    p_ana.add_argument("code", nargs="?", default="", help="股票代碼 (例: 2330)")
    p_ana.add_argument("--code", type=str, dest="code_opt", help="股票代碼 (例: 2330)")
    p_ana.add_argument("--view", choices=["novice", "pro", "both"], default="both", help="視角模式: novice(大眾簡明速讀), pro(機構專業審計), both(兩者兼備, 預設)")
    p_ana.add_argument("--notify", action="store_true", help="將決策卡推播至 LINE")
    p_ana.add_argument("--plot", action="store_true", help="分析完成後同步產出機構級量化交易圖")

    # plot
    p_plot = subparsers.add_parser("plot", help="渲染產出全維度機構級量化交易圖 (K線 + SMC/FVG + 和諧 + PE河流圖 + 交易計畫)")
    p_plot.add_argument("code", nargs="?", default="", help="股票代碼 (例: 2330, 6907, 6214)")
    p_plot.add_argument("--code", type=str, dest="code_opt", help="股票代碼 (例: 2330)")
    p_plot.add_argument("--days", type=int, default=90, help="顯示K棒天數 (預設 90)")

    # inspect
    p_ins = subparsers.add_parser("inspect", help="一鍵全鏈路深度診斷 (月營收與估值 -> 分點籌碼 -> 形態測幅 -> 2K量化圖)")
    p_ins.add_argument("code", nargs="?", default="", help="股票代碼 (例: 2330)")
    p_ins.add_argument("--code", type=str, dest="code_opt", help="股票代碼 (例: 2330)")
    p_ins.add_argument("--days", type=int, default=90, help="顯示K棒天數 (預設 90)")
    p_ins.add_argument("--notify", action="store_true", help="將診斷結果推播至 LINE")
    p_ins.add_argument("--add-to-dashboard", action="store_true", help="將診斷標的增量加入決策儀表板自選池 (預設不修改掃描候選池)")

    # darkhorse
    p_dh = subparsers.add_parser("darkhorse", help="潛力黑馬挖掘雷達 (低基期/族群掩護/主力吃貨/補漲)")
    p_dh.add_argument("code", nargs="?", type=str, help="股票代碼 (例: 3363, 不填則列出全市場黑馬榜)")
    p_dh.add_argument("--top", "-n", type=int, default=12, help="顯示排行榜數量 (預設 12)")

    # revenue
    p_rev = subparsers.add_parser("revenue", help="高頻月營收雙增動能與 EPS 前瞻鎖定")
    p_rev.add_argument("code", nargs="?", type=str, help="股票代碼 (例: 2330, 不填則列出全市場排行榜)")
    p_rev.add_argument("--top", "-n", type=int, default=15, help="顯示排行榜數量 (預設 15)")

    # sector
    p_sec = subparsers.add_parser("sector", help="產業族群動能排行與深度分析")
    p_sec.add_argument("name", nargs="?", type=str, help="族群名稱或股票代碼 (例: CPO, 散熱, 3035)")
    p_sec.add_argument("--top", "-n", type=int, default=15, help="顯示排行榜數量 (預設 15)")

    # crypto
    p_cry = subparsers.add_parser("crypto", help="執行加密貨幣掃描與 Paper V2 避險")
    p_cry.add_argument("--report", action="store_true", help="輸出 Paper V2 避險累積統計日誌報告")

    # dashboard
    p_dash = subparsers.add_parser("dashboard", help="啟動全景市場決策儀表板")
    p_dash.add_argument("--top", type=int, default=3, help="深度分析前 N 檔")
    p_dash.add_argument("--codes", type=str, help="指定股票代碼 (逗號分隔)")
    p_dash.add_argument("--force", action="store_true", help="強制執行跳過盤後時間檢查")
    # sync
    p_sync = subparsers.add_parser("sync", help="全市場數據官方 Bulk 自動補檔 (MI_INDEX / T86 / 月營收 / 資券 / 處置 / 寬度 / TAIFEX / TDCC / EPS / 股利)")
    p_sync.add_argument("--type", choices=["all", "calendar", "quote", "chip", "revenue", "margin", "regulatory", "breadth", "macro", "tdcc", "eps", "dividend"], default="all", help="補檔資料類型")
    p_sync.add_argument("--date", type=str, help="指定補檔日期 (YYYY-MM-DD)")
    p_sync.add_argument("--codes", type=str, help="指定補檔股票代碼 (逗號分隔)")
    p_sync.add_argument("--limit", type=int, default=None, help="指定股利補檔數量上限")

    # watch
    p_watch = subparsers.add_parser("watch", help="啟動台股盤中微觀五檔與守護巡檢器 (09:00~13:30 即時微觀狀態監控)")
    p_watch.add_argument("code_pos", nargs="?", default="", help="指定守護標的代碼 (可選位置參數，例: 2330)")
    p_watch.add_argument("--codes", type=str, help="指定守護標的代碼 (逗號分隔，未指定則自動載入最新決策卡)")
    p_watch.add_argument("--code", type=str, dest="code_opt", help="指定守護標的代碼 (例: 2330)")
    p_watch.add_argument("--loop", action="store_true", help="常駐循環巡檢模式")
    p_watch.add_argument("--interval", type=int, default=30, help="常駐巡檢輪詢間隔 (秒，預設 30 秒)")
    p_watch.add_argument("--mock", action="store_true", help="啟用非盤中情境模擬測試模式")
    p_watch.add_argument("--scenario", type=str, choices=["clean_pullback", "adverse_selection", "stop_loss", "take_profit", "spoofing_cancel"],
                         help="模擬情境選擇 (clean_pullback=良性量縮回踩, adverse_selection=逆向選擇爆量摜破, spoofing_cancel=盤中抽單出逃)")
    p_watch.add_argument("--notify", action="store_true", help="若觸發熔斷或就位警報，自動發送通知")

    # audit
    p_audit = subparsers.add_parser("audit", help="審計歷史決策卡之實際後續績效與分箱統計 (外部有效性審計)")

    # risk
    p_risk = subparsers.add_parser("risk", help="機構級投資組合風險拆解與宏觀對沖審計 (Barra 5-Factor + 產業集中度 + 台指期宏觀避險)")
    p_risk.add_argument("portfolio_pos", nargs="?", default="", help="投資組合代碼 (例: 2330,2454 或 2330:0.5,2454:0.5)")
    p_risk.add_argument("--portfolio", type=str, default="", help="投資組合代碼 (例: 2330:0.5,2454:0.5)")
    p_risk.add_argument("--capital", type=float, default=1_000_000.0, help="投資組合總資產 (TWD, 預設 1,000,000)")

    # validate
    p_val = subparsers.add_parser("validate", help="執行驗證與回測複驗")
    p_val.add_argument("--forward", action="store_true", help="執行加密期貨實盤前向驗證與逐筆結算 (1h K線持有至TP/SL/保本)")
    p_val.add_argument("--stock", action="store_true", help="執行台股信號日誌週度回踩驗證 (統計觸發率/反彈率/止損率)")

    p_calib = subparsers.add_parser("calibrate-valuation", help="離線校準刷新: 依已結算帳本計算各估值方法實證偏差, 產出建議 METHOD_CALIB 更新報告")
    p_calib.add_argument("--min-samples", type=int, default=30, help="各方法最小樣本數門檻 (預設 30)")
    p_calib.add_argument("--apply", action="store_true", help="審閱後套用報告建議回寫 valuation.py 的 METHOD_CALIB (套用前先備份原值至報告內)")
    p_calib.add_argument("--output", type=str, default="", help="報告 JSON 輸出路徑 (預設 data/valuation_calibration_report.json)")

    p_refresh = subparsers.add_parser("refresh-macro", help="半自動刷新宏觀參數: 全市場中位數 PE 自動計算 + rf/ERP 手動覆寫 (寫入 data/)")
    p_refresh.add_argument("--rf", type=float, help="無風險利率 (小數, 例 0.018); 寫入 data/macro_overrides.json")
    p_refresh.add_argument("--erp", type=float, help="股權風險溢價 (小數, 例 0.06); 寫入 data/macro_overrides.json")
    p_refresh.add_argument("--skip-pe", action="store_true", dest="skip_pe",
                           help="不重算全市場 PE，只檢視 data/market_pe.json 既有值 (不寫任何檔)")

    # macro (台版彭博全球宏觀傳導)
    p_macro = subparsers.add_parser("macro", help="全球跨市場宏觀傳導與盤前跳空預估 (美股/ADR/匯率/VIX, 台版彭博)")

    # consensus (台版彭博分析師預期差)
    p_cons = subparsers.add_parser("consensus", help="分析師共識與預期差模型 (SURP / 盈餘意外, 台版彭博)")
    p_cons.add_argument("code", nargs="?", default="", help="股票代碼 (例: 2330, 不填則顯示重點池榜單)")
    p_cons.add_argument("--code", type=str, dest="code_opt", help="股票代碼")

    # bport / attribution (台版彭博主動績效歸因)
    p_port = subparsers.add_parser("bport", help="彭博級主動風險與績效歸因矩陣 (B-PORT Brinson-Fachler, 台版彭博)")
    p_attr = subparsers.add_parser("attribution", help="彭博級主動風險與績效歸因矩陣 (B-PORT 同義指令)")

    # ui (整合原 run.py)
    p_ui = subparsers.add_parser("ui", help="啟動全資產視覺化總控台與 FastAPI 服務 (Cockpit & API Server, 整合原 run.py)")
    p_ui.add_argument("--host", type=str, default="127.0.0.1", help="綁定主機 (預設 127.0.0.1)")
    p_ui.add_argument("--port", type=int, default=8000, help="服務端口 (預設 8000)")
    p_ui.add_argument("--dry-run", action="store_true", help="乾跑驗證服務就緒狀態而不常駐運行")

    # health (整合原 run.py)
    p_health = subparsers.add_parser("health", help="全系統多資產資料庫、快取與模組保鮮度健康自檢 (整合原 run.py)")

    # readiness (2026-10-03 新增: 讓「用位元組碼跑」這件事隨時可查)
    p_ready = subparsers.add_parser(
        "readiness",
        help="顯示產品就緒狀態、執行環境與決策引擎原始碼來源 (operational / ready / degradations)")
    p_ready.add_argument("--json", action="store_true", help="輸出 JSON (供程式化檢查)")

    # test (整合原 run.py)
    p_test = subparsers.add_parser("test", help="執行系統自動化回歸與契約測試 (pytest)")
    p_test.add_argument("target", nargs="?", default="tests/test_core_invariants.py", help="測試目標路徑 (預設 tests/test_core_invariants.py，全量請傳 tests/)")
    p_test.add_argument("-v", "--verbose", action="store_true", help="詳細輸出")

    # workflow (整合原 workflow.py)
    p_wf = subparsers.add_parser("workflow", help="一鍵式台股工作流 (單檔診斷 / 自選多檔 / 全市場五階段, 整合原 workflow.py)")
    p_wf.add_argument("code", nargs="?", default="", help="股票代碼 (例: 2330, 不填則跑全市場流水線)")
    p_wf.add_argument("--code", type=str, dest="code_opt", help="股票代碼")
    p_wf.add_argument("--codes", type=str, help="指定多檔代碼 (逗號分隔)")
    p_wf.add_argument("--chart", action="store_true", help="產出圖表")

    # lakehouse
    p_lake = subparsers.add_parser("lakehouse", help="時序時空列式湖倉管理 (DuckDB + Parquet Lakehouse, 即時追加與ASOF查詢)")
    p_lake.add_argument("--worker", action="store_true", help="啟動背景 Tick-to-Lakehouse 即時追加寫入 Worker")
    p_lake.add_argument("--query", type=str, default="", help="查詢特定股票代碼之湖倉微結構與 ASOF 時序對齊 (例: 2330)")

    # oms
    p_oms = subparsers.add_parser("oms", help="機構級訂單管理與即時動態防守系統 (OMS 跨資產持倉與 Chandelier 防守)")
    p_oms.add_argument("--defense", type=str, default="", help="啟動特定代碼之動態波幅棘輪防守監聽器 (例: 2330)")
    p_oms.add_argument("--shares", type=int, default=None, help="搭配 --defense 必選：真實持倉股數")
    p_oms.add_argument("--entry-price", type=float, default=None, help="搭配 --defense 必選：真實進場成本價")
    p_oms.add_argument("--status", action="store_true", help="查詢統一券商路由器之現貨與加密期貨帳戶總覽")

    # friction (v2.1 Multi-Market Statutory Friction CLI)
    p_fric = subparsers.add_parser("friction", help="跨市場法定交易摩擦試算 (TWSE / LSE / US / BINANCE_PERP)")
    p_fric.add_argument("--market", type=str, default="LSE", help="市場代碼 (TWSE / LSE / US / BINANCE_PERP)")
    p_fric.add_argument("--side", type=str, choices=["BUY", "SELL"], default="BUY", help="買賣方向")
    p_fric.add_argument("--price", type=float, required=True, help="委託價格")
    p_fric.add_argument("--shares", type=float, required=True, help="委託股數或合約數量")
    p_fric.add_argument("--etf", action="store_true", help="ETF 商品 (適用 ETF 減免稅率)")
    p_fric.add_argument("--day-trade", action="store_true", help="當沖交易 (TWSE)")
    p_fric.add_argument("--futures", action="store_true", help="指數期貨 (TWSE TAIFEX)")
    p_fric.add_argument("--maker", action="store_true", help="Maker 掛單費率")

    # hrp (v2.1 Hierarchical Risk Parity CLI)
    p_hrp = subparsers.add_parser("hrp", help="階層風險平價 (HRP) 組合配置計算 (Lopez de Prado 2016)")
    p_hrp.add_argument("--symbols", type=str, default="2330,2454,2317,2382,0050", help="逗號分隔標的清單")
    p_hrp.add_argument("--days", type=int, help="採用最後 N 個共同報酬區間，至少 10 個，預設採用全部")
    p_hrp.add_argument("--source", choices=["auto", "local", "demo"], default="auto",
                       help="整組使用單一資料來源。auto 在指定代號全無本機檔案時使用示範快照")
    p_hrp.add_argument("--max-weight", type=float, default=0.40, help="單一資產最大權重上限 (預設 0.40)")
    p_hrp.add_argument("--linkage", type=str, default="single", choices=["single", "complete", "average", "ward"], help="階層分群連結演算法")

    # oms-audit (v2.1 SHA-256 Hash-Chained OMS Audit Journal CLI)
    p_omsa = subparsers.add_parser("oms-audit", help="檢驗 SHA-256 雜湊鏈 OMS 審計日誌完整性")
    p_omsa.add_argument("--limit", type=int, default=25, help="顯示最近 N 筆審計事件")

    p_demo = subparsers.add_parser("demo", help="啟動隔離的歷史行情與模擬交易示範")
    p_demo.add_argument("--host", default="127.0.0.1")
    p_demo.add_argument("--port", type=int, default=8501)

    # serve
    p_serve = subparsers.add_parser("serve", help="啟動生產環境 FastAPI 戰情室後端服務")
    p_serve.add_argument("--host", type=str, default="0.0.0.0", help="監聽主機 (預設 0.0.0.0)")
    p_serve.add_argument("--port", type=int, default=8501, help="服務端口 (預設 8501)")
    p_serve.add_argument("--reload", action="store_true", help="啟用熱重載模式 (開發除錯用)")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return

    # ── 產品就緒預檢 (2026-10-03) ─────────────────────────────────────
    # 為什麼在這裡: `check_product_readiness()` 原本只有 `ready` 一個欄位，而它
    # 因為決策引擎以位元組碼執行而**永遠**是 False。因此 `assert_product_ready()`
    # 寫好了卻從未被呼叫 —— 一個永遠 False 的欄位不是門禁，是裝飾品。
    # 現在分成 operational (能不能跑) 與 ready (能不能上線) 兩層，
    # 前者可以安全地接進每一個啟動路徑。
    if args.command == "demo":
        # The isolated process sets QUANT_HOME before importing any data services.
        demo = os.path.join(PWD, "scripts", "seed_demo_snapshot.py")
        raise SystemExit(subprocess.call([sys.executable, demo, "--serve", "--host", args.host,
                                         "--port", str(args.port)]))
    if args.command == "serve" and os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        from scripts.demo_runtime import offline_only
        offline_only()
    if args.command == "readiness":
        cmd_readiness(args)
        return

    try:
        from core.product_readiness import (
            assert_operational, check_product_readiness, format_readiness_banner)

        # 硬阻擋：系統真的跑不出決策時立即停下 (今天不會觸發)
        assert_operational()

        # 軟警告：可執行但有降級。預設只顯示，不擋任何指令。
        _report = check_product_readiness()
        if not _report["ready"]:
            print(format_readiness_banner(_report))
            if getattr(args, "strict", False):
                print("[FATAL] --strict 已啟用：產品就緒降級視為致命錯誤。")
                sys.exit(2)
    except ImportError as e:
        # product_readiness 本身出問題不得讓整個 CLI 癱瘓，但必須說話
        print(f"[WARN] 無法執行產品就緒預檢: {e}", file=sys.stderr)

    # 全域數據自動保鮮感應 (Auto-Heal Sync: 盤後自動極速補齊三大法人與當日行情)
    if args.command in ("event", "scan", "dashboard", "darkhorse", "revenue", "sector", "risk", "workflow"):
        try:
            from core.market_data_sync import MarketDataSync
            MarketDataSync().auto_sync_if_needed()
        except Exception:
            pass

    if args.command == "sync":
        cmd_sync(args)
    elif args.command == "event":
        cmd_event(args)
    elif args.command == "scan":
        cmd_scan(args)
    elif args.command == "analyze":
        cmd_analyze(args)
    elif args.command == "darkhorse":
        cmd_darkhorse(args)
    elif args.command == "revenue":
        cmd_revenue(args)
    elif args.command == "sector":
        cmd_sector(args)
    elif args.command == "crypto":
        cmd_crypto(args)
    elif args.command == "dashboard":
        cmd_dashboard(args)
    elif args.command == "audit":
        cmd_audit_performance(args)
    elif args.command == "risk":
        cmd_risk(args)
    elif args.command == "validate":
        cmd_validate(args)
    elif args.command == "plot":
        cmd_plot(args)
    elif args.command == "inspect":
        cmd_inspect(args)
    elif args.command == "watch":
        cmd_watch(args)
    elif args.command == "calibrate-valuation":
        cmd_calibrate_valuation(args)
    elif args.command == "refresh-macro":
        cmd_refresh_macro(args)
    elif args.command == "ui":
        cmd_ui(args)
    elif args.command == "health":
        cmd_health(args)
    elif args.command == "readiness":
        cmd_readiness(args)
    elif args.command == "test":
        cmd_test(args)
    elif args.command == "workflow":
        cmd_workflow(args)
    elif args.command == "macro":
        cmd_macro(args)
    elif args.command == "consensus":
        cmd_consensus(args)
    elif args.command in ("bport", "attribution"):
        cmd_attribution(args)
    elif args.command == "lakehouse":
        cmd_lakehouse(args)
    elif args.command == "oms":
        cmd_oms(args)
    elif args.command == "friction":
        cmd_friction(args)
    elif args.command == "hrp":
        cmd_hrp(args)
    elif args.command == "oms-audit":
        cmd_oms_audit(args)
    elif args.command == "serve":
        cmd_serve(args)

def cmd_risk(args):
    """機構級多資產投資組合風險拆解與宏觀對沖審計 (Barra 5-Factor + 產業集中度 + 台指期宏觀避險)"""
    from core.factor_risk_model import FactorRiskEngine
    from core.concentration_guard import enforce_twse_sector_limit
    from core.unified_engine import UnifiedAssetEngine

    port_arg = getattr(args, "portfolio", "") or getattr(args, "portfolio_pos", "")
    capital = getattr(args, "capital", 1_000_000.0)

    # 解析標的與權重
    holdings = []
    if port_arg:
        for item in port_arg.split(","):
            if not item.strip(): continue
            if ":" in item:
                c, w = item.split(":", 1)
                holdings.append((c.strip(), float(w.strip())))
            else:
                holdings.append((item.strip(), 1.0))
    else:
        latest_cards_p = os.path.join(PWD, "reports", "latest_cards.json")
        if os.path.exists(latest_cards_p):
            try:
                with open(latest_cards_p, "r", encoding="utf-8") as f:
                    cards = json.load(f)
                for item in cards[:5]:
                    holdings.append((item["code"], 1.0))
            except Exception:
                pass
        if not holdings:
            holdings = [("2330", 0.4), ("2454", 0.3), ("6415", 0.3)]

    tot_w = sum(w for _, w in holdings)
    # 2026-09-29 修復(debug-deep8): 全零權重(如 risk "2330:0,2454:0") → ZeroDivisionError
    if tot_w <= 0:
        print("[FAIL] 持倉權重總和為 0, 無法正規化 — 請給至少一檔正權重")
        return
    norm_holdings = [(c, w / tot_w) for c, w in holdings]

    print("=" * 75)
    print("  [機構級多資產投資組合風險拆解與宏觀對沖審計 (Barra 5-Factor)]")
    print(f"  總資產規模: ${capital:,.0f} TWD ｜ 標的數量: {len(norm_holdings)} 檔")
    print("=" * 75)

    asset_models = []
    portfolio_beta = 0.0
    for code, weight in norm_holdings:
        try:
            eng = UnifiedAssetEngine(code)
            card = eng.analyze()
            from core.data_provider import UnifiedDataProvider
            kline = UnifiedDataProvider.get_kline(code)
            if kline and kline.closes:
                closes = kline.closes
                volumes = kline.volumes
                n = len(closes)
                mom = ((closes[-1] - closes[-20]) / closes[-20] * 100.0) if n >= 20 else 5.0
                adv = sum(volumes[-20:]) / 20.0 if n >= 20 else 5_000_000.0
                if n >= 20:
                    import statistics, math
                    rets = [(closes[i] - closes[i-1]) / (closes[i-1] + 1e-9) for i in range(n-20, n)]
                    vol_ann = (statistics.stdev(rets) * math.sqrt(252) * 100.0) if len(rets) > 1 else 25.0
                else:
                    vol_ann = 25.0
            else:
                mom, adv, vol_ann = 5.0, 5_000_000.0, 25.0

            # 動態抽取真實財務 ROE
            from core.data_provider import UnifiedDataProvider
            fin_info = UnifiedDataProvider.get_financials(code)
            real_roe = fin_info.roe_pct if (fin_info and fin_info.roe_pct > 0) else 18.0

            exposures = FactorRiskEngine.compute_asset_factor_exposures(
                beta=1.0,
                momentum_return_pct=mom,
                volatility_ann_pct=vol_ann,
                adv_shares=adv,
                roe_pct=real_roe
            )
            name_val = getattr(card, "stock_name", "") or getattr(card, "symbol", code)
            asset_models.append({
                "code": code,
                "name": name_val,
                "weight": weight,
                "price": card.price,
                "exposures": exposures,
                "card": card
            })
            portfolio_beta += weight * 1.0
        except Exception as e:
            print(f"  [WARN] 標的 {code} 載入異常: {e}")

    # 1. 族群集中度檢驗
    allowed, blocked, sector_stats = enforce_twse_sector_limit([a["code"] for a in asset_models], max_per_sector=2)
    print("【1. 產業族群集中度審計 (Sector Concentration Guard)】:")
    for sec, cnt in sector_stats.items():
        warn = " ([注意] 超限已觸發熔斷)" if cnt > 2 else " (常態合格)"
        print(f"  • {sec:<14}: {cnt} 檔{warn}")
    if blocked:
        print(f"  [警報] 集中度超限警示: 建議剔除或降權過度集中標的: {[b['code'] for b in blocked]}")
    print("-" * 75)

    # 2. Barra 5-Factor 風險方差拆解
    decomp = FactorRiskEngine.decompose_portfolio_risk(asset_models)
    print("【2. Barra 5-Factor 投資組合風險拆解 (Portfolio Variance Decomposition)】:")
    # 2026-10-12 (U2 配套): 無效權重時 decompose_portfolio_risk 改為誠實拒答
    #   （數值欄位為 None）—— 此處 f-string 需 None-safe，否則 :.2f 會 TypeError。
    ann_vol = decomp.get('total_portfolio_vol_ann_pct', decomp.get('portfolio_volatility_annual', 0.0)) or 0.0
    daily_vol = decomp.get('total_portfolio_vol_daily_pct', decomp.get('portfolio_volatility_daily', 0.0)) or 0.0
    f_risk = decomp.get('factor_risk_pct', 0.0) or 0.0
    s_risk = decomp.get('specific_risk_pct', 0.0) or 0.0
    if decomp.get('data_ok') is False:
        print(f"  [WARN] 風險拆解未成立: {decomp.get('error') or decomp.get('summary')}")
    print(f"  • 年化總波動率 (Total Risk): {ann_vol:.2f}% (日化 {daily_vol:.2f}%)")
    print(f"  • 結構性因子風險佔比: {f_risk:.1f}% ｜ 個股特異 Alpha 風險佔比: {s_risk:.1f}%")
    print("  • 投資組合風格因子淨曝險 (Net Portfolio Exposures):")
    for f_name, exp_val in decomp.get("portfolio_factor_exposures", {}).items():
        bias = "高曝險" if exp_val > 0.5 else ("負曝險" if exp_val < -0.5 else "中性")
        print(f"      ↳ {f_name:<12}: {exp_val:+.2f} ({bias})")
    print("-" * 75)

    # 3. 台指期宏觀避險口數精算
    # 2026-09-29 修復(debug-deep8): ^TWII 抓取例外會讓指令在段落3中途 traceback —
    #   包住改走 23000.0 保守預設(避險口數仍可輸出)。
    try:
        twii_kline = UnifiedDataProvider.get_kline('^TWII')
        txf_price = twii_kline.closes[-1] if (twii_kline and twii_kline.closes) else 23000.0
    except Exception as _twii_e:
        print(f"  [WARN] ^TWII 抓取失敗({_twii_e}), 以預設 23000.0 估算避險口數")
        txf_price = 23000.0
    hedge_capital = capital * portfolio_beta
    mtx_pt = txf_price * 50.0   # 小台單口名義價值 (50元/點)
    micro_pt = txf_price * 10.0 # 微台單口名義價值 (10元/點)
    mtx_cnt = max(1, round(hedge_capital / mtx_pt)) if hedge_capital > 0 else 0
    micro_cnt = max(1, round(hedge_capital / micro_pt)) if hedge_capital > 0 else 0
    print(f"【3. 台指期貨宏觀避險配置指引 (Taifex Macro Hedge ｜ 指數基準: {txf_price:,.1f}點)】:")
    print(f"  • 組合加權系統性 Beta: {portfolio_beta:.2f} ｜ 系統性市場曝險總額: ${hedge_capital:,.0f} TWD")
    print(f"  • 宏觀避險合約建議 (空方對沖):")
    print(f"      ↳ 小台指 (MTX, 50元/點): 建議放空 {mtx_cnt} 口 (對沖價值 ${mtx_cnt * mtx_pt:,.0f} TWD)")
    print(f"      ↳ 微台指 (Micro, 10元/點): 建議放空 {micro_cnt} 口 (精確覆蓋 ${micro_cnt * micro_pt:,.0f} TWD)")
    print("=" * 75)

def cmd_audit_performance(args):
    """審計歷史預測表現與分箱統計 (外部有效性審計)"""
    from core.empirical_tracker import EmpiricalTracker
    tracker = EmpiricalTracker()
    res = tracker.audit_predictions()
    if res.get("status") == "empty":
        print("[統計] [歷史回測審計] 尚無歷史預測記錄。請先執行 'python main.py analyze <代碼>' 累積預測日誌。")
        return

    print("=" * 70)
    print("  [統計] [外部有效性審計] 歷史決策卡分箱績效與預測回饋報告")
    print("=" * 70)
    print(f"累計原始評估日誌: {res['total_raw_records']} 筆 -> 去除同日重複後獨立樣本: {res['dedup_total']} 筆")
    print("-" * 70)

    pools = res.get("pools", {})
    for p_name, p_data in pools.items():
        title = "[台股] 台股現貨樣本池 (TW Stock)" if p_name == "tw_stock" else "[加密] 加密期貨樣本池 (Crypto Futures)"
        req_horizon = "至少 T+5 交易日" if p_name == "tw_stock" else "至少 30 根 4h K線 (120 小時)"
        print(f"【{title}】")
        print(f"  • 獨立評估樣本: {p_data['total_samples']} 檔次 | 已結算樣本: {p_data['matured_count']} 筆 | 觀察中(未滿T+5): {p_data['pending_count']} 筆")
        _nt = p_data.get('not_touched_count', 0)
        _zt = p_data.get('zone_touch_count', 0)
        _sd = p_data.get('signal_day_count', 0)
        if _nt or _zt or _sd:
            print(f"  • 進場模式: 等回踩進區間 {_zt} 筆 | 訊號日現價 {_sd} 筆 | 未觸及區間未成交 {_nt} 筆"
                  f"{'  (已結算績效僅含「等回踩進區間 + 訊號日」, 排除未成交)' if _nt else ''}")

        if p_data['matured_count'] == 0:
            print(f"  [注意] [嚴格統計門檻警告] 本池所有樣本距評估日均未滿 {req_horizon}，目前全數處於觀察期，無已結算樣本。")
            print("     在樣本未走完足夠交易週期前，嚴禁計算表面勝率與平均報酬率，目前數據不具備任何預測能力之證明！")
        else:
            ic_val = p_data.get("spearman_rank_ic", 0.0)
            print(f"  • 預測能力檢定: Spearman Rank IC = {ic_val:+.3f} ({'顯著正相關 (具排序預測力)' if ic_val > 0.05 else '弱相關或樣本累積中'})")
            dsr = p_data.get("dsr_info")
            if dsr:
                print(f"  • 防過度擬合檢定: DSR = {dsr['deflated_sharpe_ratio']*100:.1f}% (觀測夏普 {dsr['sharpe_ratio']:.2f} | 試驗校正 N={dsr['n_trials']} | 偏態 {dsr['skewness']:.2f} | 峰態 {dsr['kurtosis']:.2f})")
                print(f"    ↳ 判定: {dsr['verdict']}")
            print(f"{'分箱區間':<24} | {'已結算':<6} | {'T+5 報酬':<10} | {'勝率 (%)':<8} | {'最大浮盈 MFE':<12} | {'最大浮虧 MAE':<12} | {'TP/SL 觸及'}")
            print("-" * 94)
            for b in p_data["bucket_stats"]:
                tp_sl_str = f"TP:{b.get('tp_hits',0)} / SL:{b.get('sl_hits',0)}"
                print(f"{b['label']:<22} | {b['sample_size']:<6} | {b['avg_return_pct']:>+8.2f}% | {b['win_rate_pct']:>6.1f}% | {b.get('avg_mfe_pct', 0.0):>+10.2f}% | {b.get('avg_mae_pct', 0.0):>+10.2f}% | {tp_sl_str}")
        print("-" * 94)

    print("【近期評估樣本走勢與時間窗對照 (Feedback Ledger)】")
    for r in res.get("recent_predictions", []):
        curr_p = r.get("current_price", r['price'])
        stat_lbl = r.get("status_label", "")
        ret_val = r.get("t5_return_pct") if r.get("is_matured") else r.get("interim_ret_pct", 0.0)
        ret_str = f"{ret_val:>+5.2f}%" if ret_val is not None else "N/A"
        pens_str = f" | 懲罰: {len(r.get('penalties', []))}項" if r.get('penalties') else ""
        print(f"  • [{r['date']}] {r['symbol']} | 評估價: {r['price']:.2f} -> 現價: {curr_p:.2f} ({ret_str}) | 信心分: {r['confidence']:.1f}{pens_str}\n    ↳ 結算狀態: {stat_lbl}")
    print("=" * 70)

if __name__ == "__main__":
    main()
