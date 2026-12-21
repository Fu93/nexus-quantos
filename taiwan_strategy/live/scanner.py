"""
即時掃描模組 (Scanner)
======================
負責每日全市場掃描流程。

v5.0 從 strategy_v4_5.py 的 scan_market() 抽取，逐步模組化。
"""
import os
import json
import numpy as np
import pandas as pd
from datetime import datetime
from typing import Optional, Callable, Dict, List, Tuple

# 維持與 strategy_v4_5.py 的向後相容
# 實際使用時 import strategy_v4_5 as strat 來取得所有功能
# 此檔案是 facade，最終會改為直接使用新的 taiwan_strategy.* 模組


def scan_market(progress_callback=None, force_fresh=False):
    """
    全市場掃描入口。

    已升級為直接委派給 taiwan_strategy.facade.scan_market()。
    """
    from taiwan_strategy.facade import scan_market as facade_scan_market
    return facade_scan_market(apply_risk_controls=True, offline=not force_fresh)