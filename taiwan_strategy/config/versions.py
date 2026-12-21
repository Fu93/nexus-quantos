"""
版本控制模組
============
每次掃描/回測都會記錄 strategy_version 與 params_version，便於追蹤、可退回。
"""

STRATEGY_VERSION = "v5.0.0"
PARAMS_VERSION = "v5.0.0-2026-08"

VERSION_HISTORY = [
    {"version": "v4.5", "date": "2025-Q4", "notes": "基本面改用同業百分位排名，新增 ML 動態信心開關"},
    {"version": "v5.0", "date": "2026-Q3", "notes": "模組化、共用 generate_signal、SQLite 化、組合回測、每日排程"},
]


def get_version_tag():
    return f"{STRATEGY_VERSION}/{PARAMS_VERSION}"
