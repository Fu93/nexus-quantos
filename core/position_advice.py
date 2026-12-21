# -*- coding: utf-8 -*-
"""
core/position_advice.py
信心分 → 校準勝率 P(win) → 建議風險 的「誠實版」部位建議引擎
================================================================================
純 Python 標準庫，零第三方依賴。

資料源 (只讀，不寫回):
    data/prediction_ledger.json — EmpiricalTracker 決策賬本
    只取「已結算」且「T+5 報酬已知」的記錄:
        settled == True 且 t5_return_pct 為數值
    win := t5_return_pct > 0 (台股 T+5 收盤 > 入場價，與
    experiments/calibration_kelly/data_loader.py 及 core/empirical_tracker 同口徑)

誠實原則:
    1. 樣本 n >= MIN_CALIBRATION_SAMPLES (100) 才啟用 PAV 保序回歸校準
       (實驗報告自身標準: n < 100 不可信)。
    2. n < 100 時輸出「樣本不足，維持基礎倉位 0.75%，校準中 xx/100」，
       絕不假裝有校準能力。
    3. 信心分本身已被實證缺乏預測力 (Brier 幾乎零改善)，故 n 達標前
       一律以基礎倉位呈現，避免偽精確。

風險映射公式 (與實驗設計一致，保留於此):
    eff_risk(%) = 0.75% × clamp((P - 0.35) / 0.30, 0.5, 1.5)
      - P <= 0.35  → 乘數下限 0.5  → 0.375%
      - P >= 0.65  → 乘數上限 1.5  → 1.125%
      - 中間線性內插；P(win) 來自 PAV 校準後的實證勝率
"""

import json
import os
import threading
from typing import Any, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_LEDGER_PATH = os.path.join(BASE_DIR, "data", "prediction_ledger.json")

BASE_RISK_PCT = 0.75            # 基礎單筆風險預算 (%)
MIN_CALIBRATION_SAMPLES = 100   # 校準最低樣本數 (實驗報告標準: <100 不可信)
P_FLOOR = 0.35                  # 風險乘數線性段的勝率下界
P_SPAN = 0.30                   # 線性段寬度 (0.35 → 0.65)
RISK_MULT_MIN = 0.5             # 乘數下限
RISK_MULT_MAX = 1.5             # 乘數上限


class _LocalMonotoneCalibrator:
    """PAV (Pool Adjacent Violators) 保序回歸最小實作 (~30 行)。

    與 experiments/calibration_kelly/calibration.py 的 MonotoneCalibrator
    同構 (該檔已確認為純標準庫，僅依賴 bisect；此為套件路徑不可用時的
    在地備援)。將 confidence(0~100) 映射為單調非遞減的實證勝率 (0~1)。
    """

    def __init__(self):
        self.boundaries: List[float] = []
        self.values: List[float] = []

    def fit(self, confidence_list, win_list):
        pts = sorted(zip(confidence_list, win_list), key=lambda t: t[0])
        # PAV 核心: 相鄰塊均值違反單調即合併 (取加權均值)，直至收斂
        blocks: List[List[float]] = []          # 每塊 [x_sum, count, y_sum]
        for x, y in pts:
            blocks.append([float(x), 1, float(y)])
        changed = True
        while changed:
            changed = False
            i = 0
            while i < len(blocks) - 1:
                l_mean = blocks[i][2] / blocks[i][1]
                r_mean = blocks[i + 1][2] / blocks[i + 1][1]
                if l_mean > r_mean + 1e-12:
                    merged = [blocks[i][0] + blocks[i + 1][0],
                              blocks[i][1] + blocks[i + 1][1],
                              blocks[i][2] + blocks[i + 1][2]]
                    blocks[i:i + 2] = [merged]
                    changed = True
                else:
                    i += 1
        # 展開回逐點擬合值，再壓縮成階梯映射 (每塊一個值)
        fitted: List[float] = []
        for blk in blocks:
            fitted.extend([blk[2] / blk[1]] * int(blk[1]))
        i = 0
        while i < len(pts):
            x0 = pts[i][0]
            val = fitted[i]
            j = i
            while j < len(pts) and abs(fitted[j] - val) < 1e-12:
                j += 1
            self.boundaries.append(x0)
            self.values.append(val)
            i = j
        return self

    def predict(self, confidence) -> float:
        if not self.boundaries:
            return 0.5
        # 二分找最後一個 boundary <= confidence (最近鄰階梯值)
        lo, hi = 0, len(self.boundaries)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.boundaries[mid] <= confidence:
                lo = mid + 1
            else:
                hi = mid
        idx = max(0, min(lo - 1, len(self.values) - 1))
        return self.values[idx]


def _load_calibrator_cls():
    """優先使用實驗室版 MonotoneCalibrator (已確認純標準庫)；
    套件路徑不可用時回退本地同構實作。"""
    try:
        from experiments.calibration_kelly.calibration import MonotoneCalibrator
        return MonotoneCalibrator
    except Exception:
        return _LocalMonotoneCalibrator


class PositionAdvisor:
    """以已結算 T+5 賬本校準信心分，輸出誠實版部位建議字串。"""

    def __init__(self, ledger_path: Optional[str] = None,
                 min_samples: int = MIN_CALIBRATION_SAMPLES):
        self.ledger_path = ledger_path or DEFAULT_LEDGER_PATH
        self.min_samples = max(1, int(min_samples))
        self.n_settled = 0
        self._calibrator = None
        self._calibrator_cls = _load_calibrator_cls()
        self._fitted = False
        self._lock = threading.Lock()

    # ---------- 賬本載入 ----------
    def _load_settled_samples(self) -> Tuple[List[float], List[int]]:
        """讀取賬本，回傳 (信心分列表, 0/1 勝負列表)。檔案缺失/毀損回空。"""
        confs: List[float] = []
        wins: List[int] = []
        try:
            with open(self.ledger_path, "r", encoding="utf-8") as f:
                records = json.load(f)
        except (OSError, ValueError):
            return confs, wins
        if not isinstance(records, list):
            return confs, wins
        for rec in records:
            if not isinstance(rec, dict):
                continue
            if not rec.get("settled"):
                continue  # 只取已結算 (T+5 matured)
            ret = rec.get("t5_return_pct")
            conf = rec.get("confidence")
            if not isinstance(ret, (int, float)) or isinstance(ret, bool):
                continue
            if not isinstance(conf, (int, float)) or isinstance(conf, bool):
                continue
            confs.append(float(conf))
            wins.append(1 if float(ret) > 0.0 else 0)  # win := T+5 收盤 > 入場價
        return confs, wins

    def _ensure_fitted(self) -> None:
        with self._lock:
            if self._fitted:
                return
            confs, wins = self._load_settled_samples()
            self.n_settled = len(confs)
            if self.n_settled >= self.min_samples:
                try:
                    self._calibrator = self._calibrator_cls().fit(confs, wins)
                except Exception:
                    self._calibrator = None  # 擬合失敗一律回退「樣本不足」誠實路徑
            self._fitted = True

    def reload(self) -> None:
        """強制下次 advise() 重新讀檔擬合 (賬本每日成長/測試用)。"""
        with self._lock:
            self._fitted = False
            self._calibrator = None

    # ---------- 輸出 ----------
    @staticmethod
    def risk_from_probability(p: float) -> float:
        """eff_risk(%) = 0.75 × clamp((P-0.35)/0.30, 0.5, 1.5)"""
        mult = max(RISK_MULT_MIN, min(RISK_MULT_MAX, (p - P_FLOOR) / P_SPAN))
        return round(BASE_RISK_PCT * mult, 2)

    def advise(self, confidence: Any) -> str:
        """依校準狀態輸出部位建議:
        - n >= 100: 「P(win)=0.58 (n=132) → 建議風險 0.90%」
        - n <  100: 「樣本不足(n=65)，維持基礎倉位 0.75%，校準中 65/100」
        """
        self._ensure_fitted()
        try:
            conf = float(confidence)
        except (TypeError, ValueError):
            return f"無有效信心分，維持基礎倉位 {BASE_RISK_PCT:.2f}%"
        if conf != conf:  # NaN 防禦
            return f"無有效信心分，維持基礎倉位 {BASE_RISK_PCT:.2f}%"
        if self._calibrator is None:
            return (f"樣本不足(n={self.n_settled})，維持基礎倉位 {BASE_RISK_PCT:.2f}%，"
                    f"校準中 {self.n_settled}/{self.min_samples}")
        p = float(self._calibrator.predict(conf))
        eff = self.risk_from_probability(p)
        return f"P(win)={p:.2f} (n={self.n_settled}) → 建議風險 {eff:.2f}%"

    @property
    def is_calibrated(self) -> bool:
        self._ensure_fitted()
        return self._calibrator is not None


# ---------- 程序級單例 (漏斗多執行緒共用，避免重複讀檔擬合) ----------
_ADVISOR: Optional[PositionAdvisor] = None
_SINGLETON_LOCK = threading.Lock()


def get_advisor(ledger_path: Optional[str] = None,
                force_reload: bool = False) -> PositionAdvisor:
    """取得程序級共用 advisor (首次呼叫時讀檔擬合一次)。"""
    global _ADVISOR
    with _SINGLETON_LOCK:
        if _ADVISOR is None or force_reload:
            _ADVISOR = PositionAdvisor(ledger_path=ledger_path)
        return _ADVISOR


def advise(confidence: Any, ledger_path: Optional[str] = None) -> str:
    """便捷函數: 直接取得建議字串。"""
    return get_advisor(ledger_path=ledger_path).advise(confidence)


__all__ = ["PositionAdvisor", "get_advisor", "advise",
           "BASE_RISK_PCT", "MIN_CALIBRATION_SAMPLES"]
