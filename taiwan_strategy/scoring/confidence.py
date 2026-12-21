"""
動態信心計算模組 (Confidence)
=============================

v5.0 Phase 6: 從固定信心進化為多因子動態信心。
目前 Phase 1/2 先使用 regime-aware 固定信心值來確保穩定性。

後續計劃接入：
    - 基本面品質 × 35%
    - 技術趨勢 × 25%
    - 相對強度 × 15%
    - 估值 × 10%
    - 籌碼 × 10%
    - 市場環境 × 5%

最終工具: LightGBM 輸出 probability * 100。
"""

CONF_WEIGHT_FUNDAMENTAL = 0.35
CONF_WEIGHT_TECHNICAL = 0.25
CONF_WEIGHT_RELATIVE_STRENGTH = 0.15
CONF_WEIGHT_VALUATION = 0.10
CONF_WEIGHT_INSTITUTIONAL = 0.10
CONF_WEIGHT_REGIME_DEFAULT = 0.05

REGIME_SCORE_BULL = 60.0
REGIME_SCORE_BEAR = 50.0
REGIME_SCORE_SIDEWAY = 55.0

REGIME_SCORE_MAP = {
    "bull": REGIME_SCORE_BULL,
    "bear": REGIME_SCORE_BEAR,
    "sideway": REGIME_SCORE_SIDEWAY,
}

FIXED_CONFIDENCE_MAP = {
    "bull": 75,
    "sideway": 75,
    "bear": 72,
}


def compute_confidence(
    regime: str = "sideway",
    fund_score: float = 50.0,
    technical_score: float = 50.0,
    rs_score: float = 50.0,
    valuation_score: float = 50.0,
    institutional_score: float = 50.0,
    regime_weight: float = CONF_WEIGHT_REGIME_DEFAULT,
    use_dynamic: bool = False,
) -> float:
    """
    計算動態信心值 (自動權重歸一化，杜絕溢出與硬編碼)

    Args:
        regime: 市場環境
        fund_score: 基本面評分
        technical_score: 技術趨勢評分
        rs_score: 相對強度評分
        valuation_score: 估值評分
        institutional_score: 籌碼評分
        regime_weight: 市場環境權重
        use_dynamic: 是否使用動態計算 (False 則退回固定值)

    Returns:
        float: 信心值 (0-100)
    """
    if not use_dynamic:
        return FIXED_CONFIDENCE_MAP.get(regime, 75)

    reg_score = REGIME_SCORE_MAP.get(regime, REGIME_SCORE_SIDEWAY)
    raw_weights = [
        CONF_WEIGHT_FUNDAMENTAL,
        CONF_WEIGHT_TECHNICAL,
        CONF_WEIGHT_RELATIVE_STRENGTH,
        CONF_WEIGHT_VALUATION,
        CONF_WEIGHT_INSTITUTIONAL,
        regime_weight,
    ]
    scores = [
        fund_score,
        technical_score,
        rs_score,
        valuation_score,
        institutional_score,
        reg_score,
    ]

    total_w = sum(raw_weights)
    if total_w <= 0:
        return 50.0

    confidence = sum(s * (w / total_w) for s, w in zip(scores, raw_weights))
    return round(float(confidence), 1)
