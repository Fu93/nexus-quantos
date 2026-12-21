"""
市場環境參數
============
依據 bull / sideway / bear 切換信心門檻、停損倍數、最大持有天數等。
key 命名無尾部空格，存取時請使用 .get(key, default) 確保相容性。
"""

REGIME_BASE = {
    "bull": {
        "CONFIDENCE_THRESHOLD": 68,
        "MIN_FUND_SCORE_SHORT": 50,  # 還原為 50
        "ATR_STOP_MULTIPLIER": {"short": 2.5, "mid": 3.0, "long": 3.5},
        # 停利目標倍數（ATR 倍數）：TP1 部分停利 / TP2 全部停利。
        # 依 08-18 回測損益分解調整：原 TP1=1.5/TP2=3 導致「贏小輸大」，
        # 提高至 TP1=2.0/TP2=4 以改善賠率不對稱（停損 2.5~3.5×ATR）。
        # 引擎 engine.py 與紙上單 paper_trading.py 均由此讀取，確保一致。
        "TP_MULT": {"tp1": 2.0, "tp2": 4.0},
        # 08-20 A3：short 多頭持有期由 15 縮短至 5，對齊放空 SHORT_DIR_MAX_HOLD_DAYS。
        # 診斷：short 多頭持有期滿(15天)45筆虧 -84k(勝率17.8%)，屬最大單一損失來源；
        # 持有 1~3 天勝率 63~71% 獲利，愈久愈難賺，縮短持有強制慢刀子訊號提早認錯。
        # 08-20 B3-1：曾實驗 bull 多方 short 持有期 5→3。結果：單筆品質提升
        # (勝率45.9%/PF 0.38/RR 0.45) 但週轉暴增(long 30→116筆、成本+30k)，
        # 總損 -52k→-91k 退步。結論：過度週轉之成本傷害 > 提早認錯之效益，
        # 故維持 5 天。後續改由「提高進場門檻」降低進場次數著手。
        "MAX_HOLD_DAYS": {"short": 5, "mid": 90, "long": 240},
        "allow_short_buy": True,
        # E. 大盤開關：08-20 A5 診斷——bull 市放空 38 筆停損全數虧損(-155k)，
        #    多頭市逆勢做空淨虧損，關閉以符合「多頭市不逆勢放空」原則。
        "allow_shorting": False,
        "position_size_multiplier": 1.0,
        # 放空方向專用持有期（依 A/B 回測：空頭 alpha 集中於短持有期 3~5 日，
        # 故不受 short 週期 MAX_HOLD_DAYS 影響，獨立縮短以捕捉短期動能反轉）
        "SHORT_DIR_MAX_HOLD_DAYS": 5,
    },
    "sideway": {
        "CONFIDENCE_THRESHOLD": 68,
        "MIN_FUND_SCORE_SHORT": 50,  # 還原為 50
        "ATR_STOP_MULTIPLIER": {"short": 2.5, "mid": 3.0, "long": 3.5},
        "TP_MULT": {"tp1": 2.0, "tp2": 4.0},
        "MAX_HOLD_DAYS": {"short": 7, "mid": 45, "long": 150},
        "allow_short_buy": True,
        # E. 大盤開關：08-20 A7 情境化縮降空單——放空拆解(166筆)淨損 -174k，
        #    停損空單 34 筆全數虧損 -116k，確認邏輯已嚴(ADX≥20)仍系統性錯向，
        #    判定放空在本 data window 不具 alpha。盤整市不再放行放空，
        #    僅保留 bear 市放空以維持空頭避險（且部位乘數本就縮至 0.5）。
        "allow_shorting": False,
        "position_size_multiplier": 1.0,
        "SHORT_DIR_MAX_HOLD_DAYS": 5,
    },
    "bear": {
        "CONFIDENCE_THRESHOLD": 72,
        "MIN_FUND_SCORE_SHORT": 60,  # 還原為 60
        "ATR_STOP_MULTIPLIER": {"short": 3.0, "mid": 3.5, "long": 4.0},
        "TP_MULT": {"tp1": 2.0, "tp2": 4.0},
        "MAX_HOLD_DAYS": {"short": 5, "mid": 30, "long": 120},
        "allow_short_buy": False,
        # E. 大盤開關：空頭市放行放空（ADX/確認從嚴在 bear 亦適用）
        "allow_shorting": True,
        "position_size_multiplier": 0.5,
        "SHORT_DIR_MAX_HOLD_DAYS": 3,
    },
}



LIMITS = {
    "conf_offset": (-10, 10),
    "fund_offset": (-15, 15),
    "POSITION_SIZE_MULTIPLIER": (0.3, 1.5),
}
