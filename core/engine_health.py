# -*- coding: utf-8 -*-
"""
core/engine_health.py
引擎健康度追蹤器 (Engine Health Tracker)
追蹤各子引擎的執行結果，計算資料完整性分數，
當完整性低於閾值時觸發自動降級。
"""
import logging
from datetime import datetime

logger = logging.getLogger('EngineHealth')


class EngineHealthTracker:
    """引擎健康度追蹤器 — 記錄每個子引擎的執行狀態並計算完整性分數"""

    def __init__(self, total_engines: int = 10):
        self.total_engines = total_engines
        self._results: dict[str, dict] = {}

    def record(self, engine_name: str, success: bool, error: Exception = None):
        """記錄引擎執行結果"""
        self._results[engine_name] = {
            'success': success,
            'error': error,
            'timestamp': datetime.now().isoformat()
        }
        if not success:
            logger.info("記錄引擎 %s 狀態: 失敗 (%s)", engine_name, error)

    def effective_total(self) -> int:
        """分母 = max(宣告總數, 實際已記錄引擎數)，避免宣告值低於實際註冊數導致分數 > 1。"""
        return max(int(self.total_engines), len(self._results))

    def completeness_score(self) -> float:
        """計算完整度分數 (0.0 - 1.0)，保證不超過 1.0"""
        denom = self.effective_total()
        if denom <= 0:
            return 0.0
        success_count = len(self.succeeded_engines())
        return min(1.0, max(0.0, success_count / denom))

    def failed_engines(self) -> list[str]:
        """獲取失敗的引擎列表"""
        return [name for name, data in self._results.items() if not data['success']]

    def succeeded_engines(self) -> list[str]:
        """獲取成功的引擎列表"""
        return [name for name, data in self._results.items() if data['success']]

    def should_downgrade(self, threshold: float = 0.7) -> bool:
        """是否應該降級 — 完整性低於閾值時返回 True"""
        return self.completeness_score() < threshold

    def summary(self) -> str:
        """生成人類可讀的摘要"""
        success_count = len(self.succeeded_engines())
        score_pct = self.completeness_score() * 100
        failed = self.failed_engines()
        failed_str = f" | 失敗: [{', '.join(failed)}]" if failed else ""
        return f"引擎健康: {success_count}/{self.effective_total()} ({score_pct:.1f}%){failed_str}"

    def to_dict(self) -> dict:
        """轉換為字典格式，方便序列化"""
        return {
            'total_engines': self.effective_total(),
            'completeness_score': self.completeness_score(),
            'succeeded_engines': self.succeeded_engines(),
            'failed_engines': self.failed_engines(),
            'details': {
                name: {
                    'success': data['success'],
                    'error': str(data['error']) if data['error'] else None,
                    'timestamp': data['timestamp']
                } for name, data in self._results.items()
            }
        }
