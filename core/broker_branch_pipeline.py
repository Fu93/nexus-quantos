# -*- coding: utf-8 -*-
"""
core/broker_branch_pipeline.py
券商分點買賣日報穿透管線 (Broker Branch Detail Pipeline)
=========================================================
功能:
  1. 盤後即時抓取證券端個別股券商分點進出明細 (MoneyDJ / Fubon BrokerBS)
  2. 提取買超前 15 大與賣超前 15 大分點之完整買進/賣出/淨額/佔比
  3. 精確識別外商法人分點 (瑞銀、高盛、大摩、小摩、美林、野村、麥格理等)，穿透外資賣超名單
  4. 自動比對核心隔日沖與主力派系名冊 (凱基台北、元大土城永寧、國票敦北等)
  5. 計算真實前 15 大集中度與買賣家數差指標
"""
import os
import re
import sys
import json
import urllib.request
import ssl
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, field
from core.db_helper import db_session

# 外資/外商券商分點特徵關鍵字庫
FOREIGN_BROKER_KEYWORDS = [
    "美林", "摩根大通", "台灣摩根士丹利", "摩根士丹利", "美商高盛", "高盛",
    "新加坡商瑞銀", "瑞銀", "港商野村", "野村", "港商麥格理", "麥格理",
    "法興", "法國興業", "花旗環球", "花旗", "瑞士信貸", "法巴", "法國巴黎",
    "大和國泰", "大和", "香港上海匯豐", "匯豐", "上海匯豐"
]

@dataclass
class BrokerTradeItem:
    bhid: str
    name: str
    buy_lots: int
    sell_lots: int
    net_lots: int
    ratio_pct: float
    is_foreign: bool = False
    scalper_tag: Optional[str] = None
    faction_desc: Optional[str] = None
    whale_type: str = "REGULAR"        # "SCALPER", "SWING_WHALE", "QUANT_FOREIGN", "INST_HQ", "DYNAMIC_SWING", "REGULAR"
    lock_purity_pct: float = 0.0       # 實質鎖碼純度 %: (Buy - Sell) / (Buy + Sell) * 100%
    turnover_lots: int = 0             # 買賣自沖洗量張數: min(Buy, Sell) * 2

@dataclass
class BrokerBranchAnalysisResult:
    code: str
    update_date: str
    has_data: bool
    top_buyers: List[BrokerTradeItem] = field(default_factory=list)
    top_sellers: List[BrokerTradeItem] = field(default_factory=list)
    top_foreign_sellers: List[BrokerTradeItem] = field(default_factory=list)
    top_foreign_buyers: List[BrokerTradeItem] = field(default_factory=list)
    scalper_actions: List[BrokerTradeItem] = field(default_factory=list)          # 純極短線/隔日沖分點
    swing_whales: List[BrokerTradeItem] = field(default_factory=list)             # 老牌與動態波段鎖碼莊家
    quant_foreign_actions: List[BrokerTradeItem] = field(default_factory=list)    # 外商量化高頻動量席位
    inst_hq_actions: List[BrokerTradeItem] = field(default_factory=list)          # 權證避險與自營總公司
    buy_top15_sum: int = 0
    sell_top15_sum: int = 0
    net_top15_diff: int = 0
    concentration_top15_pct: float = 0.0
    summary_text: str = ""


class BrokerBranchPipeline:
    _fail_cooldown: Dict[str, float] = {}

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "market_data.db"
        )
        self._init_db()

    def _init_db(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        try:
            with db_session(self.db_path) as conn:
                conn.execute("""
                CREATE TABLE IF NOT EXISTS broker_branch_daily (
                    trade_date TEXT,
                    code TEXT,
                    direction TEXT,
                    rank INTEGER,
                    broker_id TEXT,
                    broker_name TEXT,
                    buy_lots INTEGER,
                    sell_lots INTEGER,
                    net_lots INTEGER,
                    ratio_pct REAL,
                    fetched_at TEXT,
                    PRIMARY KEY (trade_date, code, direction, rank)
                )
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_branch_code_date ON broker_branch_daily (code, trade_date DESC)")
                conn.commit()
        except Exception:
            pass

    @staticmethod
    def _is_foreign_broker(name: str) -> bool:
        """判定分點名稱是否屬於外商/外資分點"""
        for kw in FOREIGN_BROKER_KEYWORDS:
            if kw in name:
                return True
        return False

    @staticmethod
    def _check_scalper_broker(bhid: str, name: str, scalper_map: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """
        比對是否命中隔日沖/波段莊家/量化外資名冊
        精確匹配規則：
          1. 總公司判定 (自營/避險/代客總部)：若名稱為券商總部或不帶任何分行後綴，優先識別為 INST_HQ，絕不誤判為隔日沖！
          2. 分點大戶判定：名稱必須同時包含所屬券商主幹 (prefix) 與專屬分點名稱 (suffix)！
             例如：必須包含「凱基」且包含「台北」才判定為凱基台北；僅有「凱基」絕不誤判！
        """
        if not scalper_map:
            return None

        clean_name = name.replace(" ", "").replace("-", "")

        # 1. 券商總部/自營避險席位優先識別 (避免誤殺為旗下任一分點)
        hq_brokers = {
            "元大": "HQ_YUANTA", "凱基": "HQ_KGI", "富邦": "HQ_FUBON",
            "兆豐": "HQ_MEGA", "國泰": "HQ_CATHAY", "統一": "HQ_PRESIDENT"
        }
        for hq_key, hq_id in hq_brokers.items():
            if hq_id in scalper_map:
                cfg = scalper_map[hq_id]
                if clean_name in (cfg["name"], f"{hq_key}證券", hq_key) or clean_name.endswith("總公司"):
                    return cfg

        # 2. 精確主幹 (prefix) + 後綴 (suffix) 雙重校驗
        for k, v in scalper_map.items():
            if v.get("type") == "INST_HQ":
                continue

            target_name = v.get("name", "").replace(" ", "").replace("-", "")
            prefix = v.get("prefix", "").replace(" ", "").replace("-", "")
            suffix = v.get("suffix", "").replace(" ", "").replace("-", "")

            # (a) 全名完全吻合 (例如 "宏遠證券" == "宏遠證券")
            if clean_name == target_name:
                return v

            # (b) 雙重校驗：必須同時包含主幹 (prefix) 與專屬後綴 (suffix)
            if prefix and prefix in clean_name:
                if suffix and suffix in clean_name:
                    return v
                elif not suffix and target_name in clean_name:
                    return v

        return None

    @classmethod
    def _classify_and_build_item(
        cls,
        bhid: str,
        name_clean: str,
        b_val: int,
        s_val: int,
        signed_net: int,
        pct_val: float,
        is_seller_col: bool,
        is_foreign: bool,
        scalper_info: Optional[Dict[str, Any]],
        rank: int = 1
    ) -> BrokerTradeItem:
        total_activity = b_val + s_val
        turnover_wash = min(b_val, s_val) * 2
        lock_purity = 0.0
        if not is_seller_col and total_activity > 0:
            # 實質鎖碼純度: (買 - 賣) / (買 + 賣) * 100%
            lock_purity = round(((b_val - s_val) / float(total_activity)) * 100.0, 1)

        w_type = scalper_info.get("type", "REGULAR") if scalper_info else "REGULAR"
        scalper_tag = scalper_info.get("faction") if scalper_info else None
        faction_desc = scalper_info.get("style") if scalper_info else None

        # 動態波段主力識別：若非賣方、非已知隔日沖、淨買超 >= 40 張且鎖碼純度 >= 75%
        if not is_seller_col and w_type == "REGULAR" and signed_net >= 40 and lock_purity >= 75.0:
            w_type = "DYNAMIC_SWING"
            scalper_tag = "【高純度波段鎖碼】"
            faction_desc = f"單日買進 {b_val}張/賣出僅 {s_val}張，鎖碼純度 {lock_purity:.1f}%，實質波段吸籌無當沖洗量"

        return BrokerTradeItem(
            bhid=bhid,
            name=name_clean,
            buy_lots=b_val,
            sell_lots=s_val,
            net_lots=signed_net,
            ratio_pct=pct_val,
            is_foreign=is_foreign,
            scalper_tag=scalper_tag,
            faction_desc=faction_desc,
            whale_type=w_type,
            lock_purity_pct=lock_purity,
            turnover_lots=turnover_wash
        )

    def fetch_branch_details(
        self,
        code: str,
        scalper_map: Optional[Dict[str, Dict[str, Any]]] = None,
        force_live: bool = False
    ) -> BrokerBranchAnalysisResult:
        """
        抓取並解析特定標的之盤後分點進出表。
        採 DB-Cache-First 架構: 若本地資料庫已有該標的分點數據，直接秒級回傳，
        避免連線外部網頁超時造成數秒請求卡頓。
        """
        import time as _t
        clean_code = code.replace(".TWO", "").replace(".TW", "").strip().upper()
        scalper_map = scalper_map or {}

        # 1. 優先讀取本地 DB 快取
        if not force_live:
            cached_res = self._load_from_db(clean_code, scalper_map)
            if cached_res.has_data:
                return cached_res

        # 2. 外部網路抓取節流防護 (若失敗過則 10 分鐘冷卻，避免每次請求都承受超時)
        now_mono = _t.monotonic()
        last_fail_ts = self._fail_cooldown.get(clean_code, 0.0)
        if (now_mono - last_fail_ts) < 600.0 and not force_live:
            return self._load_from_db(clean_code, scalper_map)

        url = f"https://fubon-ebrokerdj.fbs.com.tw/z/zc/zco/zco_{clean_code}.djhtm"
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        })

        html = ""
        try:
            with urllib.request.urlopen(req, timeout=3, context=ctx) as resp:
                raw = resp.read()
                try:
                    html = raw.decode("cp950")
                except Exception:
                    html = raw.decode("utf-8", errors="replace")
        except Exception:
            self._fail_cooldown[clean_code] = now_mono
            return self._load_from_db(clean_code, scalper_map)

        if not html:
            self._fail_cooldown[clean_code] = now_mono
            return self._load_from_db(clean_code, scalper_map)

        date_match = re.search(r"最後更新[日]?\s*[：:]\s*(\d{4}/\d{1,2}/\d{1,2})", html)
        if date_match:
            parts = date_match.group(1).split("/")
            update_date = f"{parts[0]}-{int(parts[1]):02d}-{int(parts[2]):02d}"
        else:
            update_date = "Unknown"

        pattern = re.compile(
            r'BHID=([0-9a-zA-Z]+)[^>]*>([^<]+)</a></TD>\s*'
            r'<TD class="t3n1">([\d,]+)</TD>\s*'
            r'<TD class="t3n1">([\d,]+)</TD>\s*'
            r'<TD class="t3n1">([\d,]+)</TD>\s*'
            r'<TD class="t3n1">([\d\.]+)%</TD>',
            re.I
        )

        matches = pattern.findall(html)
        if not matches:
            return self._load_from_db(clean_code, scalper_map)

        top_buyers: List[BrokerTradeItem] = []
        top_sellers: List[BrokerTradeItem] = []
        top_foreign_sellers: List[BrokerTradeItem] = []
        top_foreign_buyers: List[BrokerTradeItem] = []
        scalper_actions: List[BrokerTradeItem] = []
        swing_whales: List[BrokerTradeItem] = []
        quant_foreign_actions: List[BrokerTradeItem] = []
        inst_hq_actions: List[BrokerTradeItem] = []

        for i, (bhid, name, b, s, net, pct) in enumerate(matches):
            try:
                b_val = int(b.replace(",", ""))
                s_val = int(s.replace(",", ""))
                net_val = int(net.replace(",", ""))
                pct_val = float(pct)
            except Exception:
                continue

            name_clean = name.strip()
            is_foreign = self._is_foreign_broker(name_clean)
            scalper_info = self._check_scalper_broker(bhid, name_clean, scalper_map)
            is_seller_col = (i % 2 == 1)
            signed_net = -net_val if is_seller_col else net_val
            rk = (i // 2) + 1

            item = self._classify_and_build_item(
                bhid=bhid,
                name_clean=name_clean,
                b_val=b_val,
                s_val=s_val,
                signed_net=signed_net,
                pct_val=pct_val,
                is_seller_col=is_seller_col,
                is_foreign=is_foreign,
                scalper_info=scalper_info,
                rank=rk
            )

            if not is_seller_col and len(top_buyers) < 15:
                top_buyers.append(item)
                if is_foreign:
                    top_foreign_buyers.append(item)
            elif is_seller_col and len(top_sellers) < 15:
                top_sellers.append(item)
                if is_foreign:
                    top_foreign_sellers.append(item)

            # 依大戶類型精確分流
            if item.whale_type == "SCALPER":
                scalper_actions.append(item)
            elif item.whale_type in ("SWING_WHALE", "DYNAMIC_SWING"):
                swing_whales.append(item)
            elif item.whale_type == "QUANT_FOREIGN":
                quant_foreign_actions.append(item)
            elif item.whale_type == "INST_HQ":
                inst_hq_actions.append(item)

        # 4. 計算統計數值
        buy_sum = sum(x.net_lots for x in top_buyers)
        sell_sum = sum(abs(x.net_lots) for x in top_sellers)
        diff = buy_sum - sell_sum
        tot_conc = round(sum(x.ratio_pct for x in top_buyers) - sum(x.ratio_pct for x in top_sellers), 2)

        if update_date != "Unknown":
            self._save_to_db(clean_code, update_date, top_buyers, top_sellers)

        res = BrokerBranchAnalysisResult(
            code=clean_code,
            update_date=update_date,
            has_data=True,
            top_buyers=top_buyers,
            top_sellers=top_sellers,
            top_foreign_sellers=top_foreign_sellers,
            top_foreign_buyers=top_foreign_buyers,
            scalper_actions=scalper_actions,
            swing_whales=swing_whales,
            quant_foreign_actions=quant_foreign_actions,
            inst_hq_actions=inst_hq_actions,
            buy_top15_sum=buy_sum,
            sell_top15_sum=sell_sum,
            net_top15_diff=diff,
            concentration_top15_pct=tot_conc
        )
        return res

    def _save_to_db(self, code: str, trade_date: str, buyers: List[BrokerTradeItem], sellers: List[BrokerTradeItem]):
        try:
            import time
            now_ts = time.strftime("%Y-%m-%d %H:%M:%S")
            records = []
            for rk, item in enumerate(buyers, start=1):
                records.append((trade_date, code, "BUY", rk, item.bhid, item.name, item.buy_lots, item.sell_lots, item.net_lots, item.ratio_pct, now_ts))
            for rk, item in enumerate(sellers, start=1):
                records.append((trade_date, code, "SELL", rk, item.bhid, item.name, item.buy_lots, item.sell_lots, item.net_lots, item.ratio_pct, now_ts))

            with db_session(self.db_path) as conn:
                conn.executemany("""
                INSERT OR REPLACE INTO broker_branch_daily 
                (trade_date, code, direction, rank, broker_id, broker_name, buy_lots, sell_lots, net_lots, ratio_pct, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, records)
                conn.commit()
        except Exception:
            pass

    def _load_from_db(self, code: str, scalper_map: Dict[str, Dict[str, str]]) -> BrokerBranchAnalysisResult:
        try:
            with db_session(self.db_path) as conn:
                cur = conn.cursor()
                cur.execute("SELECT MAX(trade_date) FROM broker_branch_daily WHERE code=?", (code,))
                row = cur.fetchone()
                if not row or not row[0]:
                    return BrokerBranchAnalysisResult(code=code, update_date="", has_data=False)
                max_d = row[0]

                cur.execute("""
                SELECT direction, rank, broker_id, broker_name, buy_lots, sell_lots, net_lots, ratio_pct
                FROM broker_branch_daily 
                WHERE code=? AND trade_date=?
                ORDER BY direction, rank
                """, (code, max_d))
                rows = cur.fetchall()

            top_buyers = []
            top_sellers = []
            top_foreign_sellers = []
            top_foreign_buyers = []
            scalper_actions = []
            swing_whales = []
            quant_foreign_actions = []
            inst_hq_actions = []

            for d, rk, bhid, name, b, s, net, pct in rows:
                is_foreign = self._is_foreign_broker(name)
                scalper_info = self._check_scalper_broker(bhid, name, scalper_map)
                is_seller_col = (d == "SELL")

                item = self._classify_and_build_item(
                    bhid=bhid,
                    name_clean=name,
                    b_val=b,
                    s_val=s,
                    signed_net=net,
                    pct_val=pct,
                    is_seller_col=is_seller_col,
                    is_foreign=is_foreign,
                    scalper_info=scalper_info,
                    rank=rk
                )

                if d == "BUY":
                    top_buyers.append(item)
                    if is_foreign: top_foreign_buyers.append(item)
                else:
                    top_sellers.append(item)
                    if is_foreign: top_foreign_sellers.append(item)

                # 依大戶類型精確分流
                if item.whale_type == "SCALPER":
                    scalper_actions.append(item)
                elif item.whale_type in ("SWING_WHALE", "DYNAMIC_SWING"):
                    swing_whales.append(item)
                elif item.whale_type == "QUANT_FOREIGN":
                    quant_foreign_actions.append(item)
                elif item.whale_type == "INST_HQ":
                    inst_hq_actions.append(item)

            buy_sum = sum(x.net_lots for x in top_buyers)
            sell_sum = sum(abs(x.net_lots) for x in top_sellers)
            diff = buy_sum - sell_sum
            tot_conc = round(sum(x.ratio_pct for x in top_buyers) - sum(x.ratio_pct for x in top_sellers), 2)

            return BrokerBranchAnalysisResult(
                code=code,
                update_date=max_d,
                has_data=True,
                top_buyers=top_buyers,
                top_sellers=top_sellers,
                top_foreign_sellers=top_foreign_sellers,
                top_foreign_buyers=top_foreign_buyers,
                scalper_actions=scalper_actions,
                swing_whales=swing_whales,
                quant_foreign_actions=quant_foreign_actions,
                inst_hq_actions=inst_hq_actions,
                buy_top15_sum=buy_sum,
                sell_top15_sum=sell_sum,
                net_top15_diff=diff,
                concentration_top15_pct=tot_conc
            )
        except Exception:
            return BrokerBranchAnalysisResult(code=code, update_date="", has_data=False)

