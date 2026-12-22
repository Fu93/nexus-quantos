#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / dashboard.py
「深度整合總覽」— 一條龍決策流程，把散落模組串成完整決策

量化規範(14:58)：深度整合，不再各自為政。跑一次 → 完整決策。

流程 (串起所有已建能力):
  0. 大盤狀態 (market_regime)     → 判斷順/逆勢, 決定今日要不要做
  1. 動態股票池 (universe_builder) → 全市場粗篩
  2. 五階段 pipeline               → 強度/方向/結構/多因子/進場區 → TOP
  3. 深度分析 (analyze.py --multi) → 對 TOP 跑完整三源深度(技術+基本面+法人+交易計畫)
  4. 決策卡片合併                  → 每檔收斂成「進場/止損/目標/盈虧比/一句話建議」
  5. 信號記錄 + 歸檔 + 執行歷史     → 週五驗證 / 回溯

用法:
  python3 dashboard.py                   # 完整深度整合(動態池)
  python3 dashboard.py --codes 3034,2881 # 指定清單
  python3 dashboard.py --top 5           # 深度分析前5檔(預設3)
  python3 dashboard.py --force           # 跳過盤後時間檢查

整合模組: market_regime/ops/signal_log/pipeline/analyze.py
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, subprocess, time, json
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ops, signal_log
from core.db_helper import get_db_connection

pwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def run(cmd, timeout=120):
    """跑子程序, 回傳 (stdout文字, rc)。
    2026-09-29 修復(debug-deep8): 舊碼回傳值只當文字、rc 全吞 — dashboard 幾乎只會
    exit 0, pipeline/建池/基本面重建整段崩潰時 heartbeat 仍記「成功」, doctor 對
    台股鏈全面失明。呼叫端只取文字處不受影響; 需要判斷成敗處改用 [1]。"""
    try:
        r=subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        text=(r.stdout or "") if r.returncode==0 else ((r.stdout or "") + (r.stderr or ""))
        return text, r.returncode
    except Exception as e:
        return f"(子程序失敗: {e})", 1



def main():
    import ops
    args=sys.argv[1:]
    top=3; force=False; codes=None; push=False; funnel=False
    if '--top' in args: top=int(args[args.index('--top')+1])
    if '--force' in args: force=True
    if '--codes' in args: codes=args[args.index('--codes')+1]
    if '--push' in args: push=True
    if '--funnel' in args: funnel=True
    ops.setup_log("dashboard")
    ops.log(" 深度整合總覽 啟動")
    ops.check_time(14,30, force)
    t0=time.time()

    print("\n"+"═"*65)
    print("  [目標] 台股深度整合總覽 (大盤 → 選股 → Unified 多維決策)")
    print("═"*65)

    # [0] 大盤狀態
    import market_regime
    rg=market_regime.market_regime()
    reg=rg.get('regime','unknown')
    print(f"\n[0]  大盤狀態: {reg} (日:{rg.get('day_trend')} 週:{rg.get('week_trend')} 收:{rg.get('index_close')})")
    ops.log(f"大盤狀態: {reg}")
    if reg=="空頭":
        print("    [WARN] 大盤空頭, 建議觀望或僅看逆勢極強股")

    # [1] 動態股票池 (進程內原生建池)
    try:
        import universe_builder
        core_pool, sat_pool, all_ = universe_builder.build(size=300)
        universe_builder.save(core_pool, sat_pool)
        print(f"\n[1] [存檔] 動態股票池: 全市場掃過 {len(all_)} 檔 (核心 {len(core_pool)} 檔, 衛星 {len(sat_pool)} 檔)")
    except Exception as e:
        print(f"\n[1] [存檔] 動態股票池建池略過或失敗 ({e})")

    # [1.5] 基本面資料新鮮度檢查+重建
    import datetime as _dt
    _fd=os.path.join(pwd,'data','market_data.db')
    def _fund_stale():
        try:
            con=get_db_connection(_fd)
            row=con.execute("SELECT MAX(fetched_at) FROM market").fetchone()[0]
            con.close()
            if not row: return True
            ft=_dt.datetime.fromisoformat(row)
            age=(_dt.datetime.now()-ft).total_seconds()
            return age>24*3600 or ft.date()!=_dt.date.today()
        except Exception as _se:
            print(f"    [WARN] 基本面新鮮度檢查失敗 ({_se})，視為過舊以觸發重建")
            return True
    if _fund_stale():
        print(f"\n[1.5]  基本面資料過舊, 自動重建(fetch_daily_data)...")
        ops.log("基本面資料過舊, 重建中")
        try:
            import fetch_daily_data
            fetch_daily_data.main(args=[])
            print("    [OK] 基本面+法人已更新(UNIVERSE 子集)")
        except Exception as _fe:
            print(f"    [FAIL] 基本面重建失敗({_fe}), 沿用舊值")
    else:
        print(f"\n[1.5] [OK] 基本面資料新鮮, 直接沿用")

    # [2] 五階段 pipeline → TOP
    pipe_mode = '--funnel' if funnel else '--pool'
    print(f"\n[2]  五階段 pipeline (選股篩選: {pipe_mode}) ...")
    pipe_cmd=[sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)),'pipeline.py'), pipe_mode, '--top', str(top)]
    if codes:
        pipe_cmd=[sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)),'pipeline.py'),'--codes',codes,'--top',str(top)]
    if force:
        pipe_cmd.append('--force')
    pipe_out, pipe_rc = run(pipe_cmd, 700)
    PIPELINE_RC = pipe_rc   # 2026-09-29 (debug-deep8): rc 上拋 — pipeline 崩潰時 dashboard 不得 exit 0
    if pipe_rc != 0:
        ops.log(f"pipeline 子程序失敗 (rc={pipe_rc})")
    ops.log(f"pipeline 完成 ({pipe_out.count('[優選]')} 檔)")

    # 解析 TOP 代號
    import re
    tops = [m.group(1) for m in re.finditer(r'\[優選\]\#\d+\s+(?:標的:\s*|代碼:\s*)?(\d{4,6})', pipe_out)]
    if not tops:
        # 雙重保險：嘗試自今日 pipeline 最新 json 歸檔中提取 TOP 代號
        try:
            date_dir = os.path.join(pwd, "reports", time.strftime("%Y-%m-%d"))
            if os.path.exists(date_dir):
                json_files = sorted([os.path.join(date_dir, f) for f in os.listdir(date_dir) if f.startswith("pipeline_") and f.endswith("_data.json")])
                if json_files:
                    with open(json_files[-1], "r", encoding="utf-8") as jf:
                        p_data = json.load(jf)
                        tops = [s["code"] for s in p_data.get("top", []) if s.get("code")][:top]
        except Exception:
            pass
    if codes and not tops:
        # 若指定 codes 但在 pipeline 某關卡被過濾, 仍保留指定標的做深度剖析
        tops = [c.strip() for c in codes.split(',') if c.strip()][:top]

    # [3] 深度分析 TOP (全面換裝為 UnifiedAssetEngine，優先複用管線已產出之決策卡)
    import core.unified_engine as _unified_module
    from core.unified_engine import UnifiedAssetEngine
    engine_degraded = bool(getattr(_unified_module, "__bytecode_fallback__", False))
    engine_source = str(getattr(_unified_module, "__engine_source__", ""))
    if engine_degraded:
        print(f"    [警告] UnifiedAssetEngine 使用 bytecode fallback，輸出標記為降級: {engine_source}")
    print(f"\n[3] [檢索] 深度分析 TOP{len(tops)} (UnifiedAssetEngine 多維整合引擎) ...")
    cards=[]
    # 建立管線快取檢索表，若已在 pipeline.py 分析完成則無需重跑五大支柱計算
    cached_cards_map = {}
    latest_cards_file = os.path.join(pwd, "reports", "latest_cards.json")
    if os.path.exists(latest_cards_file):
        try:
            with open(latest_cards_file, "r", encoding="utf-8") as lcf:
                lcards = json.load(lcf)
                for item in lcards:
                    if item.get("code") and item.get("decision_card"):
                        cached_cards_map[str(item["code"]).strip()] = item["decision_card"]
        except Exception:
            pass

    for code in tops:
        code_str = str(code).strip()
        print(f"    → {code_str} 深度分析中...")
        card = None
        try:
            engine = UnifiedAssetEngine(code=code_str)
            card = engine.analyze()
            if card:
                cards.append(card)
            else:
                print(f"      [WARN] {code_str} 無足夠數據生成決策卡")
        except Exception as e:
            print(f"      [WARN] {code_str} 分析失敗: {e}")

    # [3.5] 族群集中度硬性熔斷 (Sector Concentration Guard: 同族群上限 2 檔)
    try:
        from core.concentration_guard import enforce_twse_sector_limit
        allowed_cards, blocked_cards, sec_stats = enforce_twse_sector_limit(cards, max_per_sector=2)
        if blocked_cards:
            print("\n  [防守]【族群集中度熔斷攔截】")
            for b in blocked_cards:
                print(f"    [WARN] {b['code']} ({b['sector']}): {b['reason']}")
        cards = allowed_cards
    except Exception as e:
        print(f"  (族群集中度檢查略過: {e})")

    # [4] 今日多維整合決策卡片

    print("\n"+"═"*65)
    print("   今日多維整合決策卡片 (大盤 + SMC + 主力籌碼 + 營收 + 雙軌RR)")
    print("═"*65)
    for card in cards:
        session_header = f" | {card.session_tag}" if card.session_tag else ""
        print(f"\n[優選] 標的: {card.symbol} | 現價: {card.price}{session_header} | 市場狀態: {card.regime.value}")
        print(f"   綜合信心分: {card.confidence:.1f}/100 | 建議動作: 【{card.action}】")
        if card.verdict:
            print(f"   核心結論: {card.verdict}")
        print("   " + "-" * 58)
        print("   【多維核心因子】")
        for dim in card.dimensions:
            desc_lines = dim['desc'].split("\n")
            print(f"   • {dim['name']} [{dim['score']}分]: {desc_lines[0]}")
            for extra in desc_lines[1:]:
                print(f"     {extra}")
        print("   " + "-" * 58)
        print("   【實戰交易計畫與風控管理】")
        if card.entry_range:
            print(f"   • 建議進場區間 : {card.entry_range[0]:.2f} ~ {card.entry_range[1]:.2f} (等待回踩確認)")
        if card.stop_loss:
            print(f"   • 嚴格防線止損 : {card.stop_loss:.2f}")
        if card.take_profit:
            print(f"   • 預期目標獲利 : {card.take_profit:.2f}")
        if card.rr_limit or card.rr_market:
            rr_lim_str = f"{card.rr_limit:.2f} : 1" if card.rr_limit else "N/A"
            rr_mkt_str = f"{card.rr_market:.2f} : 1" if card.rr_market else "N/A"
            print(f"   • 雙軌盈虧比   : 回踩限價 RR [{rr_lim_str}] vs 現價市價 RR [{rr_mkt_str}]")
            if card.rr_market and card.rr_market < 1.3:
                print(f"     ↳ 戰術指引: [WARN] 現價追高盈虧比狹窄 ({rr_mkt_str})，請耐心掛單於回踩區間，回踩後 RR 大幅升至 {rr_lim_str}")
        if card.raw_data and card.raw_data.get('staged_exit_str'):
            print(f"   • 雙軌階梯出場 : {card.raw_data['staged_exit_str']}")
        if card.position_advice:
            print(f"   • 動態部位規模 : {card.position_advice}")
        if card.liquidity_cap:
            print(f"   • 訂單流安全容量 : {card.liquidity_cap}")
        if card.raw_data and card.raw_data.get('playbook_warnings'):
            print("   【操盤手劇本警示】")
            for pw in card.raw_data['playbook_warnings']:
                print(f"   [WARN] {pw}")

        # ── 自動登錄事後回饋帳本 (Empirical Ledger) ──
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

    # 誠實警語
    print("\n"+"═"*65)
    print("[空] 誠實警語: 綜合研判/信心分為描述性指標, 歷史回測顯示短期無顯著預測力。")
    print("   方向/進場請以結構、資金面、大盤狀態為核心判斷; 綜合分僅供多維結構化概覽。")
    print("═"*65)
    ops.log("深度整合完成, 信號已由 pipeline 記錄")
    dur=time.time()-t0
    summary_txt="\n".join(f"[優選] {c.symbol} {c.action} (信心 {c.confidence:.0f}分)" for c in cards)
    ops.archive("dashboard", summary_txt, extras={"regime":reg,"top":top,"duration_s":round(dur,1)})
    ops.record_run("dashboard", {"regime":reg,"initial":len(tops),"final":len(cards),
                                 "duration_s":round(dur,1),"top":",".join(c.symbol.split()[0] for c in cards)})
    print(f"\n{'═'*65}\n[OK] 深度整合完成 耗時{dur:.0f}s | 回溯: python3 ops.py history\n{'═'*65}")

    # ── 自動結算歷史帳本（雙保險：不依賴 cron 也能結算到期信號）──
    try:
        from core.empirical_tracker import EmpiricalTracker
        tracker = EmpiricalTracker()
        dedup_res = tracker.deduplicate_pending()
        settle_res = tracker.auto_settle_ledger(persist=True)
        if dedup_res["removed"] > 0 or settle_res["newly_settled"] > 0:
            print(f"[統計] 預測帳本: 去重 -{dedup_res['removed']} 筆重複 | 新增結算 {settle_res['newly_settled']} 筆 | 累計 {settle_res['total_settled']}/{settle_res['total_records']}")
    except Exception:
        pass

    # ── 台股紙上交易同步：決策卡片 → 虛擬訂單（T+1 進場）──
    try:
        import pandas as _pd
        from datetime import datetime as _now
        from taiwan_strategy.live.paper_trading import sync_signals_to_paper_trades

        _REGIME_MAP = {"多頭": "bull", "空頭": "bear", "震盪": "sideway", "高波動": "highvol"}

        def _atr14(code):
            from core.data_loader import get_price_cached
            df = get_price_cached(str(code), offline=False)
            if df is None or len(df) < 15:
                return None
            high = df["high"] if "high" in df.columns else df["max"]
            low = df["low"] if "low" in df.columns else df["min"]
            close = df["close"].astype(float)
            prev_close = close.shift(1)
            tr = _pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
            atr = tr.rolling(14).mean().iloc[-1]
            return None if _pd.isna(atr) or atr <= 0 else round(float(atr), 2)

        paper_signals = []
        for c in cards:
            parts = str(c.symbol).split()
            code = parts[0].strip() if parts else str(c.symbol).strip()
            name = parts[1].strip() if len(parts) > 1 else code
            raw = c.raw_data or {}
            act = str(c.action)
            if "買進" in act or "做多" in act:
                flags = {"short": 0, "mid": 0, "long": 1}
            elif "做空" in act or "放空" in act:
                flags = {"short": -1, "mid": 0, "long": 0}
            else:
                continue
            paper_signals.append({
                "stock_id": code, "stock_name": name,
                "industry": raw.get("industry", ""),
                "fund_score": raw.get("base_score", c.confidence),
                "confidence": c.confidence, "confidence_effective": c.confidence,
                "lgbm_confidence": raw.get("lgbm_confidence", 0.0),
                "xgb_confidence": raw.get("xgb_confidence", 0.0),
                "lz_prediction": raw.get("lz_prediction", 0.0),
                "concentration_warning": raw.get("concentration_warning", 0),
                "signal_details": {
                    **flags,
                    "atr_percentile": raw.get("atr_percentile"),
                    "atr_at_entry": _atr14(code),
                    "valuation_position": raw.get("valuation_position"),
                    "weekly_trend": raw.get("weekly_trend"),
                    "close": c.price,
                },
            })
        if paper_signals:
            n_pt = sync_signals_to_paper_trades(
                paper_signals,
                as_of_date=_now.now().strftime("%Y-%m-%d"),
                regime=_REGIME_MAP.get(reg, "sideway"),
            )
            if n_pt:
                print(f"[紙上] 同步 {n_pt} 筆台股虛擬訂單")
    except Exception as e:
        print(f"[紙上] 同步失敗: {e}")

    # ── 自動導出 reports/latest_cards.json 並編譯機構 2K 決策終端 ──
    try:
        exp_cards = []
        for c in cards:
            parts = str(c.symbol).split()
            code_str = parts[0].strip() if parts else str(c.symbol).strip()
            name_str = parts[1].strip() if len(parts) > 1 else code_str
            board_val = getattr(c, "board", None)
            if not board_val or board_val not in (".TW", ".TWO"):
                try:
                    from scanner import board_of
                    board_val = board_of(code_str)
                except Exception:
                    board_val = ".TW"
            exp_cards.append({
                "code": code_str,
                "name": name_str,
                "board": board_val,
                "close": getattr(c, "price", 0.0),
                "alpha_score": getattr(c, "confidence", 0.0),
                "track_type": "DEGRADED_BYTECODE" if engine_degraded else "ACTIVE",
                "portfolio_weight_pct": None,
                "data_date": (c.raw_data.get("data_date", c.raw_data.get("as_of_date", ""))
                              if getattr(c, "raw_data", None) else ""),
                "engine_source": engine_source,
                "degraded": engine_degraded,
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
                html_out = generate_html(enriched)
                dash_p = os.path.join(pwd, "reports", "decision_dashboard.html")
                with open(dash_p, "w", encoding="utf-8") as hf:
                    hf.write(html_out)
                print(f"[終端] 機構 2K 決策終端已自動同步更新: {dash_p}")
    except Exception as e_dash:
        print(f"[WARN] 決策終端自動編譯略過: {e_dash}")

    # ── 自動預熱與持久化全市場 MACD 候選快照至 data/cache/latest_macd_candidates.json ──
    try:
        from api.routers.signals import refresh_macd_candidates_cache
        cand_res, _ = refresh_macd_candidates_cache(limit_universe=300, persist=True)
        print(f"[MACD規格] 全市場 MACD 候選已預熱持久化 (共 {len(cand_res)} 檔待突破/持倉標的)")
    except Exception as e_macd:
        print(f"[WARN] MACD 快取預熱略過: {e_macd}")



    # ── --push: LINE 精簡推播 (整合供應鏈、主力籌碼、雙軌RR與月營收) ──
    if push:
        try:
            from crypto_futures import notify_line
            buf=[]
            buf.append(f"[機器人] 台股深度整合總覽 {_dt.datetime.now().strftime('%m-%d %H:%M')}")
            buf.append(f"大盤狀態: {reg} (耗時 {dur:.0f}s)")
            buf.append("──"*18)

            # ── empty cards 警告（分析全失敗時明確告知，不假裝無機會）──
            if not cards:
                buf.append("[WARN] 系統警告：本次深度分析全部失敗，無任何決策卡輸出。")
                buf.append("   → 請檢查 logs/ 目錄排查原因，勿以「今日無機會」解讀。")
                buf.append("──"*18)

            for c in cards:
                buf.append(f"[優選] {c.symbol} 【{c.action}】(信心 {c.confidence:.0f}分)")
                if c.verdict:
                    buf.append(f"   ↳ {c.verdict}")
                if c.entry_range:
                    buf.append(f"    進場區: {c.entry_range[0]:.1f}~{c.entry_range[1]:.1f} | 止損: {c.stop_loss:.1f}")
                rr_lim_str = f"{c.rr_limit:.2f}:1" if c.rr_limit else "N/A"
                rr_mkt_str = f"{c.rr_market:.2f}:1" if c.rr_market else "N/A"
                buf.append(f"   [目標] 限價 RR: {rr_lim_str} (現價市價 RR: {rr_mkt_str})")
                if c.raw_data and c.raw_data.get('staged_exit'):
                    se = c.raw_data['staged_exit']
                    t1_p = se.get('tier1_1r', {}).get('target_price')
                    if t1_p:
                        buf.append(f"    出場: 1R ${t1_p}鎖利40%+移保本 ｜ 7日時間停損")
                if c.position_advice:
                    buf.append(f"    部位: {c.position_advice}")
                if c.liquidity_cap:
                    buf.append(f"    容量: {c.liquidity_cap}")
                if c.raw_data and c.raw_data.get('playbook_warnings'):
                    for pw in c.raw_data['playbook_warnings'][:2]:   # 最多2條，防訊息爆長
                        buf.append(f"   [WARN] 劇本: {pw}")
                
                # 抓取關鍵維度亮點 (營收、籌碼、族群)
                highlights = []
                for d in c.dimensions:
                    dname = d['name']
                    if "月營收" in dname:
                        first_l = d['desc'].split("\n")[0]
                        highlights.append(f"[上升] 營收: {first_l}")
                    elif "主力分點" in dname:
                        first_l = d['desc'].split("\n")[0]
                        highlights.append(f"[優選] 籌碼: {first_l}")
                        for sub_l in d['desc'].splitlines():
                            if "外資賣超分點穿透" in sub_l:
                                highlights.append(f"   {sub_l.strip()}")
                                break
                    elif "產業族群" in dname:
                        first_l = d['desc'].split("\n")[0]
                        highlights.append(f" 族群: {first_l}")
                for hl in highlights[:3]:
                    buf.append(f"   {hl}")
                buf.append("──"*18)
            
            # 過去信號追蹤（不限 regime，追蹤所有體制下記錄的歷史信號）
            try:
                tr = signal_log.track_recent_signals(days=5, limit=8, regimes=None)
                hits = tr['at_zone'] + tr['near_zone']
                if hits or tr['stopped']:
                    buf.append(f"[定位] 過去 5 天信號追蹤(現價vs進場區):")
                    for x in tr['at_zone']:
                        buf.append(f"  [目標] {x['code']} 已到進場區[{x['entry_low']}~{x['entry_high']}] 現價{x['price']}")
                    for x in tr['near_zone']:
                        buf.append(f"   {x['code']} 接近進場區[{x['entry_low']}~{x['entry_high']}] 現價{x['price']}")
                    for x in tr['stopped']:
                        buf.append(f"  [禁止] {x['code']} 已跌破止損{x['stop']} 現價{x['price']}")
                else:
                    buf.append(f"[定位] 過去 5 天信號: {tr['n']} 筆皆未到進場區 (續等回撤)")
            except Exception as _tr:
                buf.append(f"[定位] 信號追蹤: (略, {_tr})")
            
            msg = "\n".join(buf)
            ok=notify_line(msg)
            ops.log(f"LINE推送: {'成功' if ok else '失敗'} (訊息 {len(msg)} 字元)")
            print(f"   LINE推送: {'成功' if ok else '失敗'} ({len(msg)} 字元)")
        except Exception as _e:
            ops.log(f"LINE推送失敗: {_e}")
            print(f"   LINE推送失敗: {_e}")

    # 2026-09-29 修復(debug-deep8): pipeline 子程序崩潰時不再 exit 0 — twse 排程鏈的
    #   heartbeat/doctor 只認 rc, 全吞會讓「台股鏈已壞」在監控上永遠等於「正常」。
    if PIPELINE_RC != 0:
        sys.exit(1)

if __name__=="__main__":
    main()
