# -*- coding: utf-8 -*-
"""
core/crypto/constants.py
================================================================================
加密期貨模組統一常數與設定 (Crypto Futures Constants & Mappings)
================================================================================
"""

# 交易成本假設 (Binance VIP0)
COST_TAKER = 0.0005     # 吃單手續費 0.05%
COST_MAKER = 0.0002     # 掛單 0.02%
COST_SLIP = 0.0008      # 滑點假設 0.08%
COST_HOLD_DAYS = 1      # 持倉天數 (算資金費率)
FUNDING_PER_8H = 0.0001 # 資金費率近似 (0.01% 每 8h)
CURRENT_REGIME = "趨勢" # 預設模組全域市場狀態

# 風控參數
_RISK_PCT = 0.0075      # 預設單筆風險 0.75%
_TIME_STOP_BARS = 4     # 時間停損: 4根 4h (16小時)

# 觸發機率實證常數
_TRIG_PROB_EMPIRICAL = [
    (1.5, 70.0),
    (3.0, 33.0),
    (6.0, 13.0),
    (10.0, 2.0),
    (float('inf'), 1.0),
]

# 幣池代碼對照表 (避開合成資產，只留已知加密)
SYM2CODE = {
    "BTCUSDT": "BTC-USD", "ETHUSDT": "ETH-USD", "BNBUSDT": "BNB-USD", "SOLUSDT": "SOL-USD",
    "XRPUSDT": "XRP-USD", "ADAUSDT": "ADA-USD", "AVAXUSDT": "AVAX-USD", "DOGEUSDT": "DOGE-USD",
    "LINKUSDT": "LINK-USD", "DOTUSDT": "DOT-USD", "TRXUSDT": "TRX-USD", "SUIUSDT": "SUI-USD",
    "UNIUSDT": "UNI-USD", "PEPEUSDT": "PEPE-USD", "SHIBUSDT": "SHIB-USD", "APTUSDT": "APT-USD",
    "ARBUSDT": "ARB-USD", "OPUSDT": "OP-USD", "NEARUSDT": "NEAR-USD", "INJUSDT": "INJ-USD",
    "TIAUSDT": "TIA-USD", "SEIUSDT": "SEI-USD", "FETUSDT": "FET-USD", "LTCUSDT": "LTC-USD",
    "ATOMUSDT": "ATOM-USD", "ETCUSDT": "ETC-USD", "FILUSDT": "FIL-USD", "AAVEUSDT": "AAVE-USD",
    "MKRUSDT": "MKR-USD", "CRVUSDT": "CRV-USD", "SUSDT": "S-USD", "TWTUSDT": "TWT-USD",
}
