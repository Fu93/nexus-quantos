"""
功能開關（Feature Flags）
========================
所有可切換的策略/工程開關集中於此。
key 命名一律使用 snake_case，無尾部空格。
"""

FEATURE_FLAGS = {
    # 核心分層
    "market_regime_filter": True,
    "sector_rotation": True,
    "peer_percentile_scoring": True,
    "valuation_overlay": True,
    "correlation_control": True,
    "regime_switching_params": True,
    # 技術過濾
    "atr_spike_filter": True,
    "vwap_filter": True,
    "weekly_trend_filter": True,
    "volatility_cluster_adjustment": True,
    "price_range_overlay": True,
    # 風控強化
    "regime_offset_decay": True,
    "ml_split_horizon": False,
    "pb_valuation_for_finance": True,
    "partial_take_profit": True,
    # [ML confidence 總開關] True = facade 以 LightGBM/XGBoost/Meta-Learner 覆寫信心值；
    #   False(預設) = 完全沿用 generate_signal 的啟發式信心，與 B4 驗證回測設定一致。
    #   B5 診斷：此旗標原先為 dead flag（facade 由「模型檔是否存在」硬決定覆寫，脫鉤），已接回。
    #   重新啟用前的前置：factor_snapshots DB 目前僅覆蓋 2026-08(11日)，無 2024-26 歷史特徵，
    #   且 Stage-1 顯示 ML 否決器在現有薄特徵下 OOS AUC≈0.51(無鑑別力)；
    #   需先 backfill 歷史因子快照並以一致 NaN 約定重訓，才有意義。
    "use_ml_confidence": False,
    "use_lorentzian_filter": True,
    # [B4 多方 alpha 強化] 短線多方 lorentzian 預估下限。
    #   A/B（CB OFF, T1_open）結論：lz>=0.05 勝出（PF 0.36→0.47、勝率 47.1→54.4%、
    #   MaxDD −76.9→−43.6%、Sharpe −4.04→−1.96）。
    # 僅套用於 short 週期多路徑——mid/long 高品質多方 lz 幾乎皆為 0，
    #   若同樣加門檻會餓死中長線訊號（記憶:conf≥68 後 lz 組合僅剩 1 筆）。
    "lz_long_min": 0.05,
    # [Step C 止血底線] 短線多方「距 20 日高點」進場位置下限（%，-3 = 距高點 -3%）。
    #   root-cause(Step C)：short 多方死單/停損根因是「抄底」——訊號多在距高點 -8~-9%
    #   低檔發多方訊號。A/B(CB OFF, T1_open) 證明排除「距高點<-3%」可止血：
    #   勝率 47.1→50.5%、淨損 -729k→-658k（stall 失血 -554k→-386k，但 stop 失血
    #   -455k→-612k，屬「抄底↔追高」單向平移，無法轉正，僅止血）。
    #   僅套用於 short 週期多路徑，與 lz_long_min 同作用域；不上移 mid/long 以免餓死訊號。
    # 計算方式:dist = (close / max(high,近20日) - 1) * 100；NaN(樣本不足)不剔除。
    "dist_hi20_min": -3.0,
    # [Step H/I] mid-long alpha 路徑（E3/F1 驗證的「EMA9>EMA21 + SuperTrend 多頭軌道」技術面 alpha）
    #   E3 訊號層：long_L_ema_above 隨持有期增強——H=15 PF 1.541 / H=20 PF 1.767（含成本 0.7%）
    #   F1 引擎層：M2_ema_supertrend 為 mid-long 最佳變體（勝率 62.7%、淨損 -101k 最小、
    #   均勝 +1,513 / 均損 -3,527，優於純 EMA -303k 與 +ADX -263k）
    #   生產原 mid 閘門（score≥75 + conf≥thr+5 + adx>25 + 週線）過度收緊餓死訊號：
    #   e2e snapshot 僅 1,166 筆多_mid vs 71,806 筆多_short。
    #
    #   [定案]（2026-08-23，Step H 否定後由 Step I 逆轉）：預設開啟。
    #   Step H 曾定論「mid-long 在生產組態為負貢獻」——那是建立在「單一全域 CB + 豁免」的
    #   錯誤架構上（exempt 讓 mid-long 無自己的防護直接暴露，-72,828 有害）。
    #   Step I 改為「每週期獨立監控」（engine.cb_mode="per_period"，生產預設）
    #   後，同一批 mid-long alpha 轉為正向：零漂移 A/B -236,293→-205,996（+30,297），
    #   對生產基線 global_cb -280,352 → -205,996 = +74,356（-26%）、勝率 51.5%。
    #   訊號源已驗證：signal.py 的 supertrend_dir==1 與 factor 快照 supertrend_mom==1
    #   同為 supertrend(period=10,mult=3.0)，生產啟用之訊號與 A/B 一致。
    #   風險：2024-26 為多頭主導窗口、mid-long 健康度假設具前向風險；per_period 監控
    #   若偵測 mid-long 自身衰減會自動切斷，具自我保護。見 docs/StepI_CB週期感知_定案.md。
    "midlong_alpha_enabled": True,
    "midlong_alpha_score_min": 50.0,     # 基本面下限（原 mid 閘門為 75）
    "midlong_alpha_conf_floor": 55.0,    # 信心下限（原 mid 閘門為 conf_threshold+5）
    # [Step H→I] 已被 engine.cb_mode="per_period" 取代（obsolete）。
    #   Step H 的「單一全域 CB + 豁免」為 -72,828 有害已棄；Step I 每週期獨立監控才是正解。
    #   保留此鍵僅為回溯相容，engine 已不再讀取。勿再依此判斷。
    "midlong_cb_exempt": False,
    # v5.0 新增
    "trailing_stop_runner": True,
    "position_sizing_v2": True,
    "t1_open_entry": True,
    "factor_snapshot_persistence": True,
    "data_source_fallback": True,
    "deadline_guard": True,
}
