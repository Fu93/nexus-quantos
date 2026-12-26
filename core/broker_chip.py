# -*- coding: utf-8 -*-
"""
core/broker_chip.py
券商分點主力籌碼深度量化引擎 (Broker Branch & Institutional Chip Engine)
精確計算多週期分點集中度、主力買賣家數差、主力錨定成本線、隔日沖特徵與籌碼安全邊際評級
"""
import os
import sys
import math
import json
import urllib.request
import ssl
import time
import threading
from datetime import date, timedelta
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field

from core.db_helper import get_db_connection, db_session
from core.paths import DATA_DIR, FROZEN_DEMO

# 台灣知名主力大戶與派系旗艦字典 (含精準主體 prefix、專屬後綴 suffix、主力類型與戰術風格)
INSTITUTIONAL_WHALE_DIRECTORY = {
    # --- 1. 知名極短線/隔日沖幫 (鎖漲停次日早盤無情摜壓倒貨) ---
    "SCALPER_KGI_TP": {"name": "凱基台北", "prefix": "凱基", "suffix": "台北", "type": "SCALPER", "faction": "凱基幫 (隔日沖總舵主)", "style": "鎖漲停大單、隔日 09:00~09:15 開高狂倒"},
    "SCALPER_YUANTA_TUCHENG": {"name": "元大土城永寧", "prefix": "元大", "suffix": "永寧", "type": "SCALPER", "faction": "土城幫 (永寧哥)", "style": "尾盤重金硬鎖漲停、隔日早盤開高無情倒貨"},
    "SCALPER_KGI_SONGSHAN": {"name": "凱基松山", "prefix": "凱基", "suffix": "松山", "type": "SCALPER", "faction": "松山幫 (松山哥)", "style": "專打題材強勢飆股、點火速度快狠準、極短線隔日沖"},
    "SCALPER_FUBON_JIANGUO": {"name": "富邦建國", "prefix": "富邦", "suffix": "建國", "type": "SCALPER", "faction": "建國幫", "style": "集中火力打亮燈、次日開高立即獲利下車"},
    "SCALPER_HUANAN_HUWEI": {"name": "華南永昌虎尾", "prefix": "華南", "suffix": "虎尾", "type": "SCALPER", "faction": "虎尾幫 (中南部大戶)", "style": "雲林在地實力大戶、慣性隔日沖與短波段混搭"},
    "SCALPER_MEGA_DATONG": {"name": "兆豐大同", "prefix": "兆豐", "suffix": "大同", "type": "SCALPER", "faction": "都會短線幫", "style": "專注中小型題材股、急拉爆量隔日倒"},
    "SCALPER_IBF_DUNBEI": {"name": "國票敦北", "prefix": "國票", "suffix": "敦北", "type": "SCALPER", "faction": "敦北幫", "style": "台北老牌大戶、短線狙擊飆股"},
    "SCALPER_CONCORD_YONGHE": {"name": "康和永和", "prefix": "康和", "suffix": "永和", "type": "SCALPER", "faction": "永和幫", "style": "地緣大戶、點火中小型股隔日沖"},
    "SCALPER_PRESIDENT_TAICHUNG": {"name": "統一台中", "prefix": "統一", "suffix": "台中", "type": "SCALPER", "faction": "中部主力幫", "style": "中部游資大戶、鎖碼短沖"},
    "SCALPER_CATHAY_DUNNAN": {"name": "國泰敦南", "prefix": "國泰", "suffix": "敦南", "type": "SCALPER", "faction": "敦南幫", "style": "老牌短線券商、尾盤點火次日調節"},

    # --- 2. 老牌波段莊家 / 地緣大戶 (高度純度買盤、波段抱牢、不輕易洗出) ---
    "SWING_HON_YUAN": {"name": "宏遠證券", "prefix": "宏遠", "suffix": "", "type": "SWING_WHALE", "faction": "宏遠老牌莊家", "style": "老牌波段莊家、鎖碼波段吃貨不輕易倒出"},
    "SWING_SINO_ZHONGXIAO": {"name": "永豐金忠孝", "prefix": "永豐", "suffix": "忠孝", "type": "SWING_WHALE", "faction": "忠孝實力大戶 (忠孝哥)", "style": "深度基本面鎖碼、大波段抱牢、高勝率波段旗艦"},
    "SWING_PRESIDENT_ZHONGLI": {"name": "統一中壢", "prefix": "統一", "suffix": "中壢", "type": "SWING_WHALE", "faction": "中壢波段幫", "style": "低調重倉進駐、中長波段持股"},
    "SWING_CAPITAL_HAISHAN": {"name": "群益金鼎海山", "prefix": "群益", "suffix": "海山", "type": "SWING_WHALE", "faction": "海山波段幫", "style": "特定中小型股主力大本營、慣性波段操作"},
    "SWING_HUANAN_NANJING": {"name": "華南永昌南京", "prefix": "華南", "suffix": "南京", "type": "SWING_WHALE", "faction": "南京實力大戶", "style": "大戶集散地、專攻成長波段股"},
    "SWING_IBF_ANHE": {"name": "國票安和", "prefix": "國票", "suffix": "安和", "type": "SWING_WHALE", "faction": "安和大戶 (市場傳奇大戶)", "style": "重金重倉、波段大格局佈局"},

    # --- 3. 外商量化高頻動量席位 (動量追價、高頻自沖、次日開高常出) ---
    "QUANT_JPMORGAN": {"name": "摩根大通", "prefix": "摩根大通", "suffix": "", "type": "QUANT_FOREIGN", "faction": "小摩量化高頻", "style": "高頻量化動量程式單、極速買賣雙向自沖"},
    "QUANT_MERRILL": {"name": "美林", "prefix": "美林", "suffix": "", "type": "QUANT_FOREIGN", "faction": "美林高頻隊", "style": "動量造市高頻、隔日沖與當沖混合、出脫極快"},
    "QUANT_GS": {"name": "高盛", "prefix": "高盛", "suffix": "", "type": "QUANT_FOREIGN", "faction": "高盛動量量化", "style": "動量追價、短線持倉、快速翻轉"},
    "QUANT_UBS": {"name": "瑞銀", "prefix": "瑞銀", "suffix": "", "type": "QUANT_FOREIGN", "faction": "瑞銀主動交易", "style": "機構與量化混合席位、短線動量進出"},

    # --- 4. 權證避險與自營造市總部 (大額進出、含權證 Delta 避險與法人代客，非單一隔日沖) ---
    "HQ_YUANTA": {"name": "元大證券", "prefix": "元大", "suffix": "總公司", "type": "INST_HQ", "faction": "元大總公司 (自營/避險/ETF)", "style": "自營操盤與權證避險重鎮、程式大額單密集"},
    "HQ_KGI": {"name": "凱基證券", "prefix": "凱基", "suffix": "總公司", "type": "INST_HQ", "faction": "凱基總公司 (自營/權證避險)", "style": "權證發行與造市避險主力席位、大額代客進出"},
    "HQ_FUBON": {"name": "富邦證券", "prefix": "富邦", "suffix": "總公司", "type": "INST_HQ", "faction": "富邦總部自營避險", "style": "權證與ETF避險大本營"},
    "HQ_MEGA": {"name": "兆豐證券", "prefix": "兆豐", "suffix": "總公司", "type": "INST_HQ", "faction": "兆豐總部操盤席位", "style": "官股自營與大額法人席位"},
    "HQ_CATHAY": {"name": "國泰證券", "prefix": "國泰", "suffix": "總公司", "type": "INST_HQ", "faction": "國泰總部自營避險", "style": "權證與ETF造市席位"},
    "HQ_PRESIDENT": {"name": "統一證券", "prefix": "統一", "suffix": "總公司", "type": "INST_HQ", "faction": "統一總部自營避險", "style": "自營部主力操盤席位"}
}

# 向後相容別名與列表
SCALPER_BROKER_MAP = INSTITUTIONAL_WHALE_DIRECTORY
SCALPER_BROKERS = list(INSTITUTIONAL_WHALE_DIRECTORY.keys()) + [v["name"] for v in INSTITUTIONAL_WHALE_DIRECTORY.values()]

@dataclass
class ChipAnalysisResult:
    code: str
    price: float
    chip_score: float                  # 0.0 ~ 100.0
    safety_grade: str                  # Legacy display field, no implied investment safety
    concentration_1d: float            # 1日推估集中度 %
    concentration_5d: float            # 5日推估集中度 %
    concentration_20d: Optional[float] # 20日推估集中度 % (無官方三大法人資料時為 None)
    broker_breadth_diff: Optional[int]  # Full-market counts cannot be inferred from ranked flows.
    anchor_cost: float                 # 主力/法人加權錨定成本 (20日 Typical Price VWAP)
    anchor_cost_60d: float = 0.0       # 季線長波段主力成本 (60日 Typical Price VWAP)
    defense_zone: str = ""             # 主力多週期成本防線區間
    deviation_pct: float = 0.0         # 現價距主力成本偏離度 %
    deviation_60d_pct: float = 0.0     # 現價距季線成本偏離度 %
    dev_z_20d: float = 0.0             # 現價偏離 20d VWAP 之統計標準差 Z-Score
    is_scalper_dominant: bool = False  # 是否有大量隔日沖介入
    scalper_penetration_pct: float = 0.0 # 隔日沖券商滲透率 %
    scalper_warning: str = ""          # 隔日沖警報與次日開盤防禦指引
    digestion_guide: str = ""          # 隔日沖開盤早盤消化判讀指南
    dominant_faction: str = ""         # 主力派別: 【真波段主力鎖碼】/ 【隔日沖極限短線】/ 【散戶渙散出貨】
    tactics_playbook: str = ""         # 主力操盤手起手式判讀
    obv_status: str = ""               # OBV 能量潮狀態 (頂背離 / 底背離 / 價量齊揚 / 常態)
    is_distributing: bool = False      # 是否出現高檔主力派發跡象
    volume_structure_desc: str = ""    # 量能結構與派發/吸籌診斷
    streak_days: int = 0               # 法人/主力連續買超天數
    summary: str = ""
    score_conc: float = 0.0            # 集中度子項得分 (max 20)
    score_dev: float = 0.0             # 成本偏離子項得分 (max 25)
    score_inst: float = 0.0            # 官方三大法人動向子項得分 (max 20)
    score_obv: float = 0.0             # 量能結構子項得分 (max 15)
    score_breadth: float = 0.0         # 買賣家數子項得分 (max 10)
    score_scalper: float = 0.0         # 隔日沖安全子項得分 (max 10)
    # 2026-10-20 (AUDIT): 分數必須標註哪些子項有真實輸入支撐，
    # 缺輸入時終端得以降級為 None，而非把中性預設分數當實測值。
    score_coverage_pct: float = 0.0    # 有真實輸入支撐的子權重總和 (0~100)
    score_components_missing: List[str] = field(default_factory=list)
    institutional_sessions: int = 0
    price_sessions: int = 0
    price_date: Optional[str] = None
    vwap_sessions: int = 0
    matched_inst_sessions: int = 0
    formula_detail: str = ""           # 第二層子權重明細公式
    # 官方三大法人交易所真實數據與真實集中度
    inst_date: str = ""                # 官方發布日期
    foreign_net_lots: float = 0.0      # 外陸資當日買賣超張數
    trust_net_lots: float = 0.0        # 投信當日買賣超張數
    dealer_net_lots: float = 0.0       # 自營商當日買賣超張數 (合計)
    dealer_prop_lots: float = 0.0      # 自營商自行買賣張數 (真實操盤手單)
    dealer_hedge_lots: float = 0.0     # 自營商避險張數 (權證/ETF Delta 避險單)
    dealer_tactics: str = ""           # 自營商真假買盤戰術解碼
    total_inst_lots: float = 0.0       # 三大法人合計當日買賣超張數
    inst_streak_foreign: int = 0       # 外資連買(+)或連賣(-)天數
    inst_streak_trust: int = 0         # 投信連買(+)或連賣(-)天數
    foreign_5d_lots: float = 0.0       # 外資近5日累計買賣超張數
    trust_5d_lots: float = 0.0         # 投信近5日累計買賣超張數
    total_5d_lots: float = 0.0         # 三大法人近5日累計買賣超張數
    foreign_20d_lots: float = 0.0      # 外資近20日波段累計買賣超張數
    trust_20d_lots: float = 0.0        # 投信近20日波段累計買賣超張數
    dealer_prop_5d_lots: float = 0.0   # 自營自行近5日累計買賣超張數
    dealer_hedge_5d_lots: float = 0.0  # 自營避險近5日累計買賣超張數
    inst_volume_ratio: float = 0.0     # 法人買賣超佔當日成交量比重 %
    inst_conviction_tag: str = ""      # 法人籌碼格局診斷標籤
    inst_conc_5d_pct: float = 0.0      # 真實三大法人籌碼集中度 (佔成交量%)
    foreign_conc_5d_pct: float = 0.0   # 外資淨買賣佔總成交量%
    trust_conc_5d_pct: float = 0.0     # 投信淨買賣佔總成交量%
    kline_vol_skew_5d: float = 0.0     # 5日K棒量能主動偏向 (價量動能輔助指標, %)
    kline_vol_skew_20d: float = 0.0    # 20日K棒量能主動偏向 (價量動能輔助指標, %)
    is_inst_backed: bool = False       # 籌碼集中度是否由官方三大法人真實數據支撐
    # 真・券商分點穿透細項 (Broker Branch Details)
    has_branch_data: bool = False
    branch_date: str = ""
    top_foreign_sellers: List[Dict[str, Any]] = field(default_factory=list)
    top_foreign_buyers: List[Dict[str, Any]] = field(default_factory=list)
    scalper_actions: List[Dict[str, Any]] = field(default_factory=list)
    swing_whales: List[Dict[str, Any]] = field(default_factory=list)
    quant_foreign_actions: List[Dict[str, Any]] = field(default_factory=list)
    inst_hq_actions: List[Dict[str, Any]] = field(default_factory=list)
    top_buyers: List[Dict[str, Any]] = field(default_factory=list)
    top_sellers: List[Dict[str, Any]] = field(default_factory=list)
    net_top15_diff: int = 0
    concentration_top15_pct: float = 0.0
    foreign_custody_divergence: bool = False
    foreign_divergence_note: str = ""
    # 分點陣營血統與次日早盤隔日沖衝擊波
    scalper_dump_lots: int = 0
    faction_purity: Optional[float] = None
    dump_impact_pct: float = 0.0
    early_morning_tactics: str = ""
    quant_foreign_pct: float = 0.0     # % of recent volume from quant/foreign HFT brokers
    swing_whale_pct: float = 0.0       # % concentration from swing whale brokers


class InstitutionalDataManager:
    """
    官方三大法人數據管理與快取引擎 (TWSE & TPEx)
    支援高速 SQLite 快取與多日連買連賣歷史追蹤
    """
    # 類級同步節流狀態 (engine 逐股建構, 狀態須跨實例共享):
    #   _no_new_data_date  : 交易所最新日報抓回後仍無法推進 max_date 的日期
    #                        (例: 假日曆與天真平日曆分歧) → 當日不再重抓
    #   _last_sync_ts      : 上次實際發出同步請求的 monotonic 時刻 → 30 分鐘內不重抓
    _no_new_data_date: Optional[str] = None
    _last_sync_ts: float = 0.0
    _SYNC_MIN_INTERVAL = 30 * 60  # 秒
    _sync_lock = threading.Lock()
    _is_syncing: bool = False

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._init_db()

    def _init_db(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        try:
            with db_session(self.db_path) as conn:
                conn.execute("""
                CREATE TABLE IF NOT EXISTS institutional_daily (
                    trade_date TEXT,
                    code TEXT,
                    foreign_net INTEGER,
                    trust_net INTEGER,
                    dealer_net INTEGER,
                    total_net INTEGER,
                    fetched_at TEXT,
                    dealer_prop_net INTEGER DEFAULT 0,
                    dealer_hedge_net INTEGER DEFAULT 0,
                    PRIMARY KEY (trade_date, code)
                )
                """)
                # 自動平滑遷移現有資料庫欄位
                cur = conn.cursor()
                cur.execute("PRAGMA table_info(institutional_daily)")
                cols = [r[1] for r in cur.fetchall()]
                if 'dealer_prop_net' not in cols:
                    conn.execute("ALTER TABLE institutional_daily ADD COLUMN dealer_prop_net INTEGER DEFAULT 0")
                if 'dealer_hedge_net' not in cols:
                    conn.execute("ALTER TABLE institutional_daily ADD COLUMN dealer_hedge_net INTEGER DEFAULT 0")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_inst_code_date ON institutional_daily (code, trade_date DESC)")
                conn.commit()
        except Exception:
            pass

    def _sync_market_if_needed(self, blocking: bool = False):
        """若快取尚無近期交易日資料，向交易所同步最新日報 (預設非阻塞背景執行，不卡頓查詢)"""
        if FROZEN_DEMO or os.getenv("QUANTOS_OFFLINE") == "1":
            return
        now = time.monotonic()
        if (now - InstitutionalDataManager._last_sync_ts) < InstitutionalDataManager._SYNC_MIN_INTERVAL:
            return
        if blocking:
            self._do_sync_market()
        else:
            with InstitutionalDataManager._sync_lock:
                if not InstitutionalDataManager._is_syncing:
                    InstitutionalDataManager._is_syncing = True
                    t = threading.Thread(target=self._do_sync_market, daemon=True)
                    t.start()

    def _do_sync_market(self):
        """內部執行實際市場同步作業"""
        with InstitutionalDataManager._sync_lock:
            InstitutionalDataManager._is_syncing = True
            try:
                with db_session(self.db_path) as conn:
                    cur = conn.cursor()
                    cur.execute("SELECT MAX(trade_date) FROM institutional_daily")
                    row = cur.fetchone()
                    max_d = row[0] if row else None
                    cur.execute("SELECT COUNT(DISTINCT trade_date) FROM institutional_daily")
                    row_cnt = cur.fetchone()
                    d_cnt = row_cnt[0] if row_cnt else 0

                import datetime as _dt
                now = _dt.datetime.now()
                # 計算當前預期最新交易日 (台灣平日 15:00 盤後發布三大法人日報)
                wd = now.weekday()
                if wd < 5:
                    if now.hour >= 15:
                        target_d = now.date()
                    else:
                        days_back = 3 if wd == 0 else 1
                        target_d = now.date() - _dt.timedelta(days=days_back)
                elif wd == 5:
                    target_d = now.date() - _dt.timedelta(days=1)
                else:
                    target_d = now.date() - _dt.timedelta(days=2)

                target_str = target_d.strftime("%Y-%m-%d")

                need_sync = False
                if not max_d or d_cnt < 3:
                    need_sync = True
                elif max_d < target_str:
                    need_sync = True

                if not need_sync:
                    InstitutionalDataManager._last_sync_ts = time.monotonic()
                    return

                now_str = now.date().isoformat()
                if InstitutionalDataManager._no_new_data_date == now_str:
                    InstitutionalDataManager._last_sync_ts = time.monotonic()
                    return  # 今日已驗證過: 交易所沒有更新的日報
                if (time.monotonic() - InstitutionalDataManager._last_sync_ts) < InstitutionalDataManager._SYNC_MIN_INTERVAL:
                    return  # 30 分鐘節流 (發布窗口前的正常等待期)

                InstitutionalDataManager._last_sync_ts = time.monotonic()
                ok_twse = self.fetch_and_store_twse()
                ok_tpex = self.fetch_and_store_tpex()

                with db_session(self.db_path) as conn:
                    cur2 = conn.cursor()
                    cur2.execute("SELECT MAX(trade_date) FROM institutional_daily")
                    max_after = cur2.fetchone()[0]
                if ok_twse and ok_tpex and (max_after or '') <= (max_d or ''):
                    if now.hour >= 16:
                        InstitutionalDataManager._no_new_data_date = now_str
            except Exception:
                pass
            finally:
                InstitutionalDataManager._is_syncing = False

    def fetch_and_store_twse(self, date_str: Optional[str] = None) -> bool:
        url = "https://www.twse.com.tw/rwd/zh/fund/T86?response=json&selectType=ALLBUT0999"
        if date_str:
            url += f"&date={date_str}"
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                if data.get('stat') != 'OK' or not data.get('data'):
                    return False
                
                title = data.get('title', '')
                import re
                m = re.search(r'(\d+)年(\d+)月(\d+)日', title)
                if m:
                    roc_y, mm, dd = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    iso_date = f"{roc_y + 1911}-{mm:02d}-{dd:02d}"
                elif date_str:
                    iso_date = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
                else:
                    iso_date = date.today().strftime("%Y-%m-%d")

                fld = data.get('fields', [])
                idx_code = fld.index('證券代號') if '證券代號' in fld else 0
                idx_foreign = next((i for i, f in enumerate(fld) if f == '外陸資買賣超股數(不含外資自營商)'), -1)
                if idx_foreign < 0:
                    idx_foreign = next((i for i, f in enumerate(fld) if '外陸資買賣超' in f), -1)
                idx_trust = next((i for i, f in enumerate(fld) if f == '投信買賣超股數'), -1)
                idx_dealer = next((i for i, f in enumerate(fld) if f == '自營商買賣超股數'), -1)
                idx_dealer_prop = next((i for i, f in enumerate(fld) if '自營商買賣超股數(自行買賣)' in f), -1)
                idx_dealer_hedge = next((i for i, f in enumerate(fld) if '自營商買賣超股數(避險)' in f), -1)
                idx_total = next((i for i, f in enumerate(fld) if f == '三大法人買賣超股數'), -1)

                def parse_num(v):
                    if not v: return 0
                    s = str(v).replace(',', '').strip()
                    # 2026-09-30: 裸 except 會連 KeyboardInterrupt / SystemExit
                    #   一起吞掉 —— 排程被 Ctrl-C 時這裡會把訊號吃掉並續跑。
                    #   只擋「轉型失敗」, 讓中斷能正常往上傳。
                    try: return int(s)
                    except (TypeError, ValueError): return 0

                records = []
                now_ts = time.strftime("%Y-%m-%d %H:%M:%S")
                for row in data.get('data', []):
                    c = row[idx_code].strip()
                    if not c or len(c) > 6: continue
                    fn = parse_num(row[idx_foreign]) if idx_foreign >= 0 else 0
                    tn = parse_num(row[idx_trust]) if idx_trust >= 0 else 0
                    dn = parse_num(row[idx_dealer]) if idx_dealer >= 0 else 0
                    dp = parse_num(row[idx_dealer_prop]) if idx_dealer_prop >= 0 else 0
                    dh = parse_num(row[idx_dealer_hedge]) if idx_dealer_hedge >= 0 else (dn - dp)
                    tot = parse_num(row[idx_total]) if idx_total >= 0 else (fn + tn + dn)
                    records.append((iso_date, c, fn, tn, dn, tot, now_ts, dp, dh))

                with db_session(self.db_path) as conn:
                    conn.executemany("""
                    INSERT OR REPLACE INTO institutional_daily
                    (trade_date, code, foreign_net, trust_net, dealer_net, total_net, fetched_at, dealer_prop_net, dealer_hedge_net)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, records)
                return True
        except Exception:
            return False

    def fetch_and_store_tpex(self) -> bool:
        url = "https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading"
        # 2026-10-12 修復(深度審計): 舊碼停用憑證驗證 (check_hostname=False +
        #   verify_mode=CERT_NONE) —— 餵給評分的法人籌碼可被中間人替換而不報錯。
        #   改回系統預設「已驗證」context: 憑證有問題時寧可請求失敗並誠實降級
        #   (外層 except → return False, 呼叫端視為未同步), 不得靜默接受未驗證資料。
        ctx = ssl.create_default_context()
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        try:
            with urllib.request.urlopen(req, timeout=5, context=ctx) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                if not isinstance(data, list) or len(data) == 0:
                    return False
                
                d_val = data[0].get('Date', '')
                import re
                m = re.match(r'(\d{3})(\d{2})(\d{2})', str(d_val))
                if m:
                    roc_y, mm, dd = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    iso_date = f"{roc_y + 1911}-{mm:02d}-{dd:02d}"
                else:
                    iso_date = date.today().strftime("%Y-%m-%d")

                def parse_num(v):
                    if not v: return 0
                    s = str(v).replace(',', '').strip()
                    # 2026-09-30: 同上, 裸 except 會吞掉 Ctrl-C
                    try: return int(s)
                    except (TypeError, ValueError): return 0

                records = []
                now_ts = time.strftime("%Y-%m-%d %H:%M:%S")
                for row in data:
                    c = row.get('SecuritiesCompanyCode', '').strip()
                    if not c: continue
                    fn = parse_num(row.get('Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference') or
                                   row.get('ForeignInvestorsInclude MainlandAreaInvestors-Difference'))
                    tn = parse_num(row.get('SecuritiesInvestmentTrustCompanies-Difference'))
                    dn = parse_num(row.get('Dealers-Difference'))
                    dp = parse_num(row.get('Dealer(Proprietary)-Difference') or row.get('Dealers(Proprietary)-Difference') or 0)
                    dh = parse_num(row.get('Dealer(Hedge)-Difference') or row.get('Dealers(Hedge)-Difference') or (dn - dp))
                    tot = parse_num(row.get('TotalDifference'))
                    records.append((iso_date, c, fn, tn, dn, tot, now_ts, dp, dh))

                with db_session(self.db_path) as conn:
                    conn.executemany("""
                    INSERT OR REPLACE INTO institutional_daily
                    (trade_date, code, foreign_net, trust_net, dealer_net, total_net, fetched_at, dealer_prop_net, dealer_hedge_net)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, records)
                return True
        except Exception:
            return False

    def get_stock_institutional(self, code: str, limit: int = 60) -> Dict[str, Any]:
        """查詢單檔股票官方法人多日歷史與多維動態分析 (支援20d波段與自營避險解碼)"""
        clean_code = code.upper().replace('.TWO', '').replace('.TW', '').strip()
        self._sync_market_if_needed()

        _db_error: Optional[str] = None
        try:
            with db_session(self.db_path) as conn:
                rows = conn.execute("""
                SELECT trade_date, foreign_net, trust_net, dealer_net, total_net,
                       COALESCE(dealer_prop_net, 0), COALESCE(dealer_hedge_net, 0)
                FROM institutional_daily
                WHERE code = ?
                ORDER BY trade_date DESC
                LIMIT ?
                """, (clean_code, limit)).fetchall()
        except Exception as e:
            # 2026-10-12 修復(深度審計): 舊碼把 DB 讀取失敗吞成 rows=[] —— 與「該股真的
            #   沒有法人著墨」無法區分, 下游 analyze_chips 會把「抓不到」當成 0 分。
            #   保留 has_data=False, 但加上 data_ok/error 讓上游能區辨 (不動任何分數)。
            _db_error = str(e)
            rows = []

        if not rows:
            return {
                "has_data": False,
                "data_ok": _db_error is None,
                "error": _db_error or "",
                "inst_date": "",
                "inst_days_available": 0,
                "foreign_net_lots": 0.0,
                "trust_net_lots": 0.0,
                "dealer_net_lots": 0.0,
                "dealer_prop_lots": 0.0,
                "dealer_hedge_lots": 0.0,
                "dealer_tactics": "無自營商數據",
                "total_inst_lots": 0.0,
                "inst_streak_foreign": 0,
                "inst_streak_trust": 0,
                "foreign_5d_lots": 0.0,
                "trust_5d_lots": 0.0,
                "dealer_prop_5d_lots": 0.0,
                "dealer_hedge_5d_lots": 0.0,
                "total_5d_lots": 0.0,
                "foreign_20d_lots": 0.0,
                "trust_20d_lots": 0.0,
                "total_20d_lots": 0.0,
                "inst_conviction_tag": "【無官方法人著墨】",
            }

        latest = rows[0]
        inst_date = latest[0]
        fn_lots = round(latest[1] / 1000.0, 1)
        tn_lots = round(latest[2] / 1000.0, 1)
        dn_lots = round(latest[3] / 1000.0, 1)
        tot_lots = round(latest[4] / 1000.0, 1)
        dp_lots = round(latest[5] / 1000.0, 1)
        dh_lots = round(latest[6] / 1000.0, 1)

        def calc_streak(col_idx):
            streak = 0
            for r in rows:
                v = r[col_idx]
                if v > 0:
                    if streak >= 0: streak += 1
                    else: break
                elif v < 0:
                    if streak <= 0: streak -= 1
                    else: break
                else:
                    break
            return streak

        streak_foreign = calc_streak(1)
        streak_trust = calc_streak(2)

        # 5日統計
        rows_5 = rows[:5]
        f_5d_lots = round(sum(r[1] for r in rows_5) / 1000.0, 1)
        t_5d_lots = round(sum(r[2] for r in rows_5) / 1000.0, 1)
        dp_5d_lots = round(sum(r[5] for r in rows_5) / 1000.0, 1)
        dh_5d_lots = round(sum(r[6] for r in rows_5) / 1000.0, 1)
        tot_5d_lots = round(sum(r[4] for r in rows_5) / 1000.0, 1)

        # 20日統計
        rows_20 = rows[:20]
        f_20d_lots = round(sum(r[1] for r in rows_20) / 1000.0, 1)
        t_20d_lots = round(sum(r[2] for r in rows_20) / 1000.0, 1)
        tot_20d_lots = round(sum(r[4] for r in rows_20) / 1000.0, 1)

        dealer_tactics = f"自營商自行 {dp_lots:+.1f} 張，避險 {dh_lots:+.1f} 張"
        tag = "法人淨買超" if tot_lots > 0 else "法人淨賣超" if tot_lots < 0 else "法人淨額為零"

        return {
            "has_data": True,
            "data_ok": True,                 # 2026-10-12 (深度審計): 對稱標記 — 讀取成功
            "error": "",
            "inst_date": inst_date,
            "inst_days_available": len(rows),
            "institutional_dates": [row[0] for row in rows[:20]],
            "foreign_net_lots": fn_lots,
            "trust_net_lots": tn_lots,
            "dealer_net_lots": dn_lots,
            "dealer_prop_lots": dp_lots,
            "dealer_hedge_lots": dh_lots,
            "dealer_tactics": dealer_tactics,
            "total_inst_lots": tot_lots,
            "inst_streak_foreign": streak_foreign,
            "inst_streak_trust": streak_trust,
            "foreign_5d_lots": f_5d_lots,
            "trust_5d_lots": t_5d_lots,
            "dealer_prop_5d_lots": dp_5d_lots,
            "dealer_hedge_5d_lots": dh_5d_lots,
            "total_5d_lots": tot_5d_lots,
            "foreign_20d_lots": f_20d_lots,
            "trust_20d_lots": t_20d_lots,
            "total_20d_lots": tot_20d_lots,
            "inst_conviction_tag": tag
        }

class BrokerChipEngine:
    def __init__(self, data_dir: Optional[str] = None):
        self.data_dir = data_dir or os.fspath(DATA_DIR)
        db_path = os.path.join(self.data_dir, "market_data.db")
        self.inst_mgr = InstitutionalDataManager(db_path)
        from .broker_branch_pipeline import BrokerBranchPipeline
        self.branch_pipeline = BrokerBranchPipeline(db_path)

    @classmethod
    def get_scalper_directory(cls) -> Dict[str, Dict[str, str]]:
        """回傳全市場核心隔日沖分點名冊與派系操盤手法特徵庫"""
        return SCALPER_BROKER_MAP

    def analyze_chips(self, code: str, o: Optional[List[float]] = None, h: Optional[List[float]] = None,
                      l: Optional[List[float]] = None, c: Optional[List[float]] = None, v: Optional[List[float]] = None,
                      inst_flow: Optional[int] = None, inst_streak: int = 0,
                      dates: Optional[List[str]] = None) -> ChipAnalysisResult:
        """
        全維度主力籌碼精確計算:
        包含官方三大法人真實進出、多週期 VWAP 主力加權成本、OBV 背離與隔日沖滲透率。
        """
        if c is None or len(c) == 0:
            try:
                from .data_router import DataRouter
                dates, o, h, l, c, v = DataRouter().get_ohlcv(code)
            except Exception:
                o, h, l, c, v = [], [], [], [], []

        n = len(c) if c else 0
        if (not n or any(not series or len(series) != n for series in (o, h, l, v))
                or any(not isinstance(x, (float, int)) or not math.isfinite(x) or x <= 0
                       for prices in (o, h, l, c) for x in prices)
                or any(not isinstance(x, (float, int)) or not math.isfinite(x) or x < 0 for x in v)):
            n, o, h, l, c, v, dates = 0, [], [], [], [], [], []
        price = c[-1] if c else 0.0
        v_clean = list(v) if v else []
        dates = [str(d)[:10] for d in dates] if dates and len(dates) == n else []
        if any(a >= b for a, b in zip(dates, dates[1:])):
            dates = []

        # 0. 讀取官方三大法人交易所日報快取
        inst_info = self.inst_mgr.get_stock_institutional(code)
        has_inst = inst_info.get("has_data", False)
        fn_lots = inst_info.get("foreign_net_lots", 0.0)
        tn_lots = inst_info.get("trust_net_lots", 0.0)
        dn_lots = inst_info.get("dealer_net_lots", 0.0)
        dp_lots = inst_info.get("dealer_prop_lots", 0.0)
        dh_lots = inst_info.get("dealer_hedge_lots", 0.0)
        dealer_tactics = inst_info.get("dealer_tactics", "")
        tot_inst_lots = inst_info.get("total_inst_lots", 0.0)
        s_foreign = inst_info.get("inst_streak_foreign", 0)
        s_trust = inst_info.get("inst_streak_trust", 0)
        f_5d_lots = inst_info.get("foreign_5d_lots", 0.0)
        t_5d_lots = inst_info.get("trust_5d_lots", 0.0)
        dp_5d_lots = inst_info.get("dealer_prop_5d_lots", 0.0)
        dh_5d_lots = inst_info.get("dealer_hedge_5d_lots", 0.0)
        tot_5d_lots = inst_info.get("total_5d_lots", 0.0)
        f_20d_lots = inst_info.get("foreign_20d_lots", 0.0)
        t_20d_lots = inst_info.get("trust_20d_lots", 0.0)
        tot_20d_lots = inst_info.get("total_20d_lots", 0.0)
        inst_date = inst_info.get("inst_date", "")
        inst_tag = inst_info.get("inst_conviction_tag", "")

        # 0.1 抓取與解析真實券商分點穿透明細 (Broker Branch Pipeline)
        branch_res = self.branch_pipeline.fetch_branch_details(code, SCALPER_BROKER_MAP)
        has_branch = branch_res.has_data

        # Match exact sessions before dividing a reported flow by trading volume.
        # The database may contain 60 reports, but its five-day sum uses only five.
        matched = 0
        if has_inst:
            for trade_day, report_day in zip(reversed(dates), inst_info.get("institutional_dates", ())):
                if trade_day != report_day:
                    break
                matched += 1

        # 計算法人佔當日成交量比例
        inst_vol_ratio = 0.0
        if matched and v_clean[-1] > 0:
            inst_vol_ratio = round(abs(tot_inst_lots * 1000.0) / v_clean[-1] * 100.0, 1)

        recent_5_vol = sum(v_clean[-5:]) if n >= 5 else sum(v_clean)
        recent_20_vol = sum(v_clean[-20:]) if n >= 20 else sum(v_clean)
        up_vol_5 = sum(v_clean[i] for i in range(max(0, n-5), n) if c[i] >= o[i])
        down_vol_5 = sum(v_clean[i] for i in range(max(0, n-5), n) if c[i] < o[i])
        # 價量動能輔助指標：K棒量能偏向 (-100% ~ +100%)，明確標註為動能，嚴禁偽裝為籌碼
        kline_vol_skew_5d = round(((up_vol_5 - down_vol_5) / (recent_5_vol + 1e-9)) * 100.0, 2)

        inst_days = inst_info.get("inst_days_available", 0)
        is_inst_backed = matched >= 5 and min(v_clean[-5:]) > 0

        if is_inst_backed:
            # 以實際官方法人日報對應天數之總成交量作為分母，計算真實三大法人集中度
            denom_vol = recent_5_vol
            inst_conc_5d_pct = round((tot_5d_lots * 1000.0) / (denom_vol + 1e-9) * 100.0, 2)
            foreign_conc_5d_pct = round((f_5d_lots * 1000.0) / (denom_vol + 1e-9) * 100.0, 2)
            trust_conc_5d_pct = round((t_5d_lots * 1000.0) / (denom_vol + 1e-9) * 100.0, 2)
            conc_5d = inst_conc_5d_pct
        else:
            inst_conc_5d_pct = 0.0
            foreign_conc_5d_pct = 0.0
            trust_conc_5d_pct = 0.0
            # 無官方法人資料時，僅以價量偏向作為次級推估參考 (不冒稱真實籌碼)
            conc_5d = round(kline_vol_skew_5d * 0.20, 2)

        # 1日真實三大法人集中度 (佔當日成交量%)
        if matched and v_clean[-1] > 0:
            conc_1d = round((tot_inst_lots * 1000.0) / v_clean[-1] * 100.0, 2)
        else:
            conc_1d = 0.0

        up_vol_20 = sum(v_clean[i] for i in range(max(0, n-20), n) if c[i] >= o[i])
        down_vol_20 = sum(v_clean[i] for i in range(max(0, n-20), n) if c[i] < o[i])
        kline_vol_skew_20d = round(((up_vol_20 - down_vol_20) / (recent_20_vol + 1e-9)) * 100.0, 2)
        if matched >= 20 and min(v_clean[-20:]) > 0:
            conc_20d = round((tot_20d_lots * 1000.0) / (recent_20_vol + 1e-9) * 100.0, 2)
        else:
            conc_20d = None

        # Two top-15 lists give net lots, not the count of buyers minus sellers.
        broker_breadth = None
        vwap_sessions = next((days for days in (60, 20) if n >= days and min(v_clean[-days:]) > 0), 0)

        # 3. 主力/法人錨定成本線計算 (Volume-Weighted Average Price, VWAP)
        # 業界嚴謹標準：採 Typical Price = (H + L + C) / 3 結合成交量加權
        if n >= 20:
            tp_20 = [(h[i] + l[i] + c[i]) / 3.0 for i in range(n-20, n)]
            v_20 = v_clean[n-20:n]
            v_sum = sum(v_20)
            anchor_cost = round(sum(tp_20[i] * v_20[i] for i in range(20)) / v_sum, 2) if v_sum > 0 else price
            var_vwap = sum(v_20[i] * ((tp_20[i] - anchor_cost) ** 2) for i in range(20)) / v_sum if v_sum > 0 else 1.0
            vwap_std_20d = math.sqrt(max(0.01, var_vwap))
        else:
            anchor_cost = round(sum(c) / len(c), 2) if c else price
            vwap_std_20d = price * 0.03

        if n >= 60:
            tp_60 = [(h[i] + l[i] + c[i]) / 3.0 for i in range(n-60, n)]
            v_60 = v_clean[n-60:n]
            v_sum_60 = sum(v_60)
            anchor_cost_60d = round(sum(tp_60[i] * v_60[i] for i in range(60)) / v_sum_60, 2) if v_sum_60 > 0 else anchor_cost
        else:
            anchor_cost_60d = anchor_cost

        dev_pct = round(((price - anchor_cost) / (anchor_cost + 1e-9)) * 100.0, 2)
        dev_60d_pct = round(((price - anchor_cost_60d) / (anchor_cost_60d + 1e-9)) * 100.0, 2)
        dev_z_20d = round((price - anchor_cost) / (vwap_std_20d + 1e-9), 2)
        defense_zone = f"{min(anchor_cost, anchor_cost_60d):.2f} ~ {max(anchor_cost, anchor_cost_60d):.2f}"

        # 4. 隔日沖特定分點量化滲透率 (Scalper Penetration Rate)
        scalper_penetration_pct = 0.0
        scalper_warning = ""
        is_scalper = False
        if n >= 5:
            day_gain = (c[-1] / (c[-2] + 1e-9) - 1.0) * 100.0
            prev_5_avg_v = (sum(v_clean[-5:-1]) / 4.0) + 1e-9
            vol_ratio = v_clean[-1] / prev_5_avg_v
            hl_range = h[-1] - l[-1]
            close_pos = (c[-1] - l[-1]) / (hl_range + 1e-9) if hl_range > 0 else 0.5
            
            if day_gain >= 5.0 and vol_ratio >= 1.5:
                gain_factor = min(2.5, max(0.5, (day_gain - 3.0) / 3.5))
                vol_factor = min(2.8, max(0.8, (vol_ratio - 1.0) / 1.5))
                close_factor = 1.25 if close_pos >= 0.80 else (0.85 if close_pos < 0.50 else 1.0)
                raw_penetration = gain_factor * vol_factor * close_factor * 15.0
                scalper_penetration_pct = round(min(75.0, raw_penetration), 1)
            elif day_gain > 1.5 and vol_ratio >= 1.2:
                scalper_penetration_pct = round(min(20.0, day_gain * 1.2 + (vol_ratio - 1.0) * 4.0), 1)
            else:
                scalper_penetration_pct = round(max(0.0, min(10.0, (vol_ratio - 1.0) * 3.0)), 1) if vol_ratio > 1.0 else 0.0

            is_scalper = scalper_penetration_pct >= 28.0
            scalper_warning = f"短線價量變化指標 {scalper_penetration_pct:.1f} 分，無法推斷交易人或次日委託。"

        # 5. OBV (能量潮指標) 與量能結構背離診斷
        obv = [0.0] * n
        for i in range(1, n):
            if c[i] > c[i-1]:
                obv[i] = obv[i-1] + v_clean[i]
            elif c[i] < c[i-1]:
                obv[i] = obv[i-1] - v_clean[i]
            else:
                obv[i] = obv[i-1]

        is_distributing = False
        obv_status = "樣本不足"
        vol_structure_desc = "需至少 20 筆量價資料。"
        if n >= 20 and recent_20_vol > 0:
            p_max_20 = max(c[-20:])
            p_curr = c[-1]
            # OBV has an arbitrary origin and can be negative. Compare its
            # distance from the rolling high to the *range*, not the level.
            obv_high = max(obv[-20:])
            span = obv_high - min(obv[-20:])
            drawdown = (obv_high - obv[-1]) / span if span > 0 else None
            obv_status = "無明顯背離"
            vol_structure_desc = "OBV 僅反映收盤方向與成交量，無法識別交易人。"
            if drawdown is not None:
                if (p_curr >= p_max_20 * 0.99 or dev_pct >= 5.0) and drawdown > 0.10:
                    is_distributing = True
                    obv_status = "量價頂背離"
                elif p_curr >= p_max_20 * 0.98 and drawdown <= 0.05:
                    obv_status = "價量齊揚"
                elif p_curr <= min(c[-20:]) * 1.03 and obv[-1] > obv[-10]:
                    obv_status = "量價底背離"
                vol_structure_desc = f"OBV 距 20 日高點為該期全距的 {drawdown:.1%}。"

        # 6. 多維籌碼評分 (0 ~ 100) — 100% 依據客觀真實數據，徹底剔除虛構分點指標
        # 集中度 25%, 成本偏離 25%, 官方法人 25%, OBV結構 15%, 短線急拉安全 10%
        if is_inst_backed:
            # 官方三大法人真實集中度：基準 12.5 分，每 +1% 淨買超加 1.5 分，每 -1% 淨賣超扣 1.5 分，範圍 0 ~ 25 分
            score_conc = round(max(0.0, min(25.0, 12.5 + inst_conc_5d_pct * 1.5)), 1)
        else:
            # 無法人資料時以價量偏向為次級動能參考，平滑映射至 5 ~ 20 分區間
            score_conc = round(max(0.0, min(25.0, 12.5 + (kline_vol_skew_5d / 100.0) * 6.5)), 1)

        # 偏離度連續評分 (貼近成本區最優，偏離過大扣分, 0 ~ 25 分)
        if -2.0 <= dev_pct <= 4.0:
            score_dev = 25.0
        elif dev_pct > 4.0:
            score_dev = round(max(0.0, 25.0 - (dev_pct - 4.0) * 1.3), 1)
        else:
            score_dev = round(max(0.0, 25.0 - abs(dev_pct - (-2.0)) * 1.5), 1)

        # 官方法人評分 (真實交易所數據, 0 ~ 25 分)
        if matched:
            if tn_lots >= 100.0 or (fn_lots >= 1000.0 and s_foreign >= 2):
                score_inst = 25.0
            elif tot_inst_lots > 0 and tn_lots >= 0:
                score_inst = 20.0
            elif abs(tot_inst_lots) < 50.0 and tn_lots == 0.0:
                score_inst = 15.0  # 中性內資盤
            elif tot_inst_lots < -300.0 or fn_lots < -300.0:
                score_inst = 5.0   # 法人大舉倒貨懲罰
            else:
                score_inst = 10.0   # 偏空調節
        else:
            score_inst = 15.0      # 無法人資料時預設中性

        # OBV量能結構評分 (0 ~ 15 分)
        if is_distributing:
            score_obv = 3.0
        elif "價量齊揚" in obv_status or "底背離" in obv_status:
            score_obv = 15.0
        else:
            score_obv = 10.0

        # 短線急拉沖銷安全評分 (0 ~ 10 分)
        if scalper_penetration_pct >= 28.0:
            score_scalper = 0.0
        elif scalper_penetration_pct >= 15.0:
            score_scalper = 5.0
        else:
            score_scalper = 10.0

        if has_branch:
            # 依前15大買超與賣超差額比率計算真實分點結構分 (0~10分)
            score_breadth = round(min(10.0, max(0.0, 5.0 + (branch_res.concentration_top15_pct * 0.3))), 1)
        else:
            score_breadth = 0.0

        total_score = round(score_conc + score_dev + score_inst + score_obv + score_scalper, 1)

        # 子項覆蓋率：只有 truly measured 的子項才算入。
        # 無法人資料時 score_conc 是 K 棒量能代理、score_inst 是中性 15 分，
        # 兩者都不得被當成實測籌碼分數。
        score_components = (
            ("concentration_institutional", 25.0, bool(is_inst_backed)),
            ("cost_anchor", 25.0, vwap_sessions >= 20),
            ("institutional_flow", 25.0, matched >= 1),
            ("obv_structure", 15.0, n >= 20 and recent_20_vol > 0),
            ("price_volume_spike", 10.0, n >= 5 and min(v_clean[-5:]) > 0),
        )
        score_coverage_pct = round(sum(w for _, w, ok in score_components if ok), 1)
        score_components_missing = [name for name, _, ok in score_components if not ok]

        # Retain the numeric model for compatibility, separate from observations.
        # Published branch rankings contain no account-level identities or orders.
        is_trust_buying = has_inst and tn_lots > 0
        dominant_faction = f"法人日報 {inst_date}" if has_inst else "缺少法人日報"
        grade = ""
        tactics_playbook = "分點排行榜僅涵蓋部分成交，無法還原持股、交易人或買賣意圖。"
        digestion_guide = f"模型輸入覆蓋率 {score_coverage_pct:g}%。"
        conc_label = (f"五日法人淨額占量 {conc_5d:+.2f}%" if is_inst_backed
                      else f"五日法人淨額占量缺少完整對應樣本（已對齊 {min(5, matched)}/5 日）")
        summary = f"{dominant_faction} | {conc_label} | {digestion_guide}"
        if vwap_sessions >= 20:
            summary += f" | 20 日成交量加權典型價 {anchor_cost:.2f} (偏離 {dev_pct:+.1f}%)"
        formula_detail = (
            f"法人淨額占量({score_conc:.1f}/25) + 成交均價偏離({score_dev:.1f}/25) + "
            f"法人淨額({score_inst:.1f}/25) + OBV({score_obv:.1f}/15) + "
            f"價量變化({score_scalper:.1f}/10) = {total_score:.1f}"
        ) if not score_components_missing else f"缺少輸入 {', '.join(score_components_missing)}"

        return ChipAnalysisResult(
            code=code,
            price=price,
            chip_score=total_score,
            safety_grade=grade,
            concentration_1d=conc_1d,
            concentration_5d=conc_5d,
            concentration_20d=conc_20d,
            broker_breadth_diff=broker_breadth,
            anchor_cost=anchor_cost,
            anchor_cost_60d=anchor_cost_60d,
            defense_zone=defense_zone,
            deviation_pct=dev_pct,
            deviation_60d_pct=dev_60d_pct,
            dev_z_20d=dev_z_20d,
            is_scalper_dominant=is_scalper,
            scalper_penetration_pct=scalper_penetration_pct,
            scalper_warning=scalper_warning,
            digestion_guide=digestion_guide,
            dominant_faction=dominant_faction,
            tactics_playbook=tactics_playbook,
            obv_status=obv_status,
            is_distributing=is_distributing,
            volume_structure_desc=vol_structure_desc,
            streak_days=s_trust if is_trust_buying else s_foreign,
            summary=summary,
            score_conc=score_conc,
            score_dev=score_dev,
            score_inst=score_inst,
            score_obv=score_obv,
            score_breadth=score_breadth,
            score_scalper=score_scalper,
            score_coverage_pct=score_coverage_pct,
            score_components_missing=score_components_missing,
            price_sessions=n, price_date=dates[-1] if dates else None,
            vwap_sessions=vwap_sessions, institutional_sessions=inst_days,
            matched_inst_sessions=matched,
            formula_detail=formula_detail,
            inst_date=inst_date,
            foreign_net_lots=fn_lots,
            trust_net_lots=tn_lots,
            dealer_net_lots=dn_lots,
            dealer_prop_lots=dp_lots,
            dealer_hedge_lots=dh_lots,
            dealer_tactics=dealer_tactics,
            total_inst_lots=tot_inst_lots,
            inst_streak_foreign=s_foreign,
            inst_streak_trust=s_trust,
            foreign_5d_lots=f_5d_lots,
            trust_5d_lots=t_5d_lots,
            total_5d_lots=tot_5d_lots,
            foreign_20d_lots=f_20d_lots,
            trust_20d_lots=t_20d_lots,
            dealer_prop_5d_lots=dp_5d_lots,
            dealer_hedge_5d_lots=dh_5d_lots,
            inst_volume_ratio=inst_vol_ratio,
            inst_conviction_tag=inst_tag,
            inst_conc_5d_pct=inst_conc_5d_pct,
            foreign_conc_5d_pct=foreign_conc_5d_pct,
            trust_conc_5d_pct=trust_conc_5d_pct,
            kline_vol_skew_5d=kline_vol_skew_5d,
            kline_vol_skew_20d=kline_vol_skew_20d,
            is_inst_backed=is_inst_backed,
            has_branch_data=has_branch,
            branch_date=branch_res.update_date if has_branch else "",
            top_foreign_sellers=[x.__dict__ for x in branch_res.top_foreign_sellers],
            top_foreign_buyers=[x.__dict__ for x in branch_res.top_foreign_buyers],
            scalper_actions=[x.__dict__ for x in branch_res.scalper_actions],
            swing_whales=[x.__dict__ for x in branch_res.swing_whales] if hasattr(branch_res, 'swing_whales') else [],
            quant_foreign_actions=[x.__dict__ for x in branch_res.quant_foreign_actions] if hasattr(branch_res, 'quant_foreign_actions') else [],
            inst_hq_actions=[x.__dict__ for x in branch_res.inst_hq_actions] if hasattr(branch_res, 'inst_hq_actions') else [],
            top_buyers=[x.__dict__ for x in branch_res.top_buyers],
            top_sellers=[x.__dict__ for x in branch_res.top_sellers],
            net_top15_diff=branch_res.net_top15_diff if has_branch else 0,
            concentration_top15_pct=branch_res.concentration_top15_pct if has_branch else 0.0,
            foreign_custody_divergence=False,
            foreign_divergence_note="",
            early_morning_tactics=""
        )




# Restored 2026-09-27 via transcript/pyc, bytecode-verified

# ---------------------------------------------------------------------------
# Broker Directory Dynamic Loading / Hot-Reload API
# ---------------------------------------------------------------------------

import pathlib as _pathlib

DEFAULT_BROKER_DIRECTORY_PATH: str = str(
    _pathlib.Path(__file__).parent.parent / "data" / "broker_directory.json"
)

_runtime_directory: Dict[str, Any] = {}


def _build_default_directory() -> Dict[str, Any]:
    """Return a copy of the built-in institutional whale directory."""
    return dict(INSTITUTIONAL_WHALE_DIRECTORY)


def load_broker_directory(path: Optional[str] = None) -> Dict[str, Any]:
    """Load broker directory from *path* (JSON file).
    Falls back to the built-in ``INSTITUTIONAL_WHALE_DIRECTORY`` if the file
    is missing or cannot be parsed.
    """
    target = path if path is not None else DEFAULT_BROKER_DIRECTORY_PATH
    try:
        with open(target, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data:
            return data
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        pass
    return _build_default_directory()


def save_broker_directory(data: Dict[str, Any], path: Optional[str] = None) -> bool:
    """Persist *data* as JSON to *path*.
    Returns ``True`` on success, ``False`` on error.
    """
    target = path if path is not None else DEFAULT_BROKER_DIRECTORY_PATH
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def reload_broker_directory(path: Optional[str] = None) -> Dict[str, Any]:
    """Reload broker directory from *path* and update the module-level runtime
    cache.  Returns the newly loaded directory dict.
    """
    global _runtime_directory
    _runtime_directory = load_broker_directory(path)
    return _runtime_directory
