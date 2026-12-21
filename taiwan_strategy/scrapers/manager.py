"""
爬蟲總控與 RAW 快照管理模組 (manager.py)
========================================
負責控制所有替代數據爬蟲（TDCC 千張大戶、券商分點買賣超），
實作 RAW 快照持久化 (data/raw_snapshots/YYYYMMDD/)、
主/備用來源自動切換 (Automatic Failover) 與容錯降級處理。
"""

import json
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional

from .tdcc_scraper import fetch_tdcc_shareholder_distribution
from .branch_scraper import fetch_branch_net_flow

SNAPSHOT_BASE_DIR = Path(__file__).parent.parent.parent / "data" / "raw_snapshots"


class ScraperManager:
    """爬蟲總控管理器：主/備用切換與 RAW 快照備份"""

    def __init__(self, snapshot_dir: Path = SNAPSHOT_BASE_DIR):
        self.snapshot_dir = snapshot_dir
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)

    def get_todays_snapshot_dir(self, date_str: Optional[str] = None) -> Path:
        d_str = date_str or datetime.now().strftime("%Y%m%d")
        todays_dir = self.snapshot_dir / d_str
        todays_dir.mkdir(parents=True, exist_ok=True)
        return todays_dir

    def run_tdcc_scraping(self, stock_id: str, date_str: Optional[str] = None) -> Dict[str, Any]:
        """執行 TDCC 千張大戶爬蟲 (自動主/備切換與快照)"""
        res = fetch_tdcc_shareholder_distribution(stock_id, as_of_date=date_str)
        self.save_raw_snapshot(f"tdcc_{stock_id}.json", res, date_str=date_str)
        return res

    def run_branch_scraping(self, stock_id: str, date_str: Optional[str] = None) -> Dict[str, Any]:
        """執行券商分點爬蟲 (自動主/備切換與快照)"""
        res = fetch_branch_net_flow(stock_id, as_of_date=date_str)
        self.save_raw_snapshot(f"branch_{stock_id}.json", res, date_str=date_str)
        return res

    def save_raw_snapshot(self, filename: str, data: Any, date_str: Optional[str] = None):
        """將爬取資料寫入 RAW 快照資料夾"""
        try:
            target_dir = self.get_todays_snapshot_dir(date_str)
            file_path = target_dir / filename
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
