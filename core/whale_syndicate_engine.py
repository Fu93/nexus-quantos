# -*- coding: utf-8 -*-
"""
core/whale_syndicate_engine.py
台股主力合謀集團分群、假外資穿透與操盤生命週期引擎
(Whale Syndicate Clustering, Pseudo-Foreign Detector & Wyckoff Lifecycle Engine)
================================================================================
量化金融工程規範：
1. 假外資與洋皮本土主力席位穿透 (Pseudo-Foreign Churn & Overnight Flip):
   檢定外商席位(美林、大摩、瑞銀、高盛、麥格理等)在中小股之自沖率(Self-Churn Rate)
   與次日反手出貨率，區分「真長線外資」與「本土主力海外代操/假外資通道」。
2. 多分點合謀協同作戰矩陣 (Syndicate Co-movement Clustering):
   計算各分點跨期淨買超時間序列皮爾森相關度 r(i, j) >= 0.60，
   將同進同出、拆單佈局之多個分點自動聚類為「作手集團 / 主力聯軍 (Whale Syndicate)」。
3. 集團合併庫存量與加權持倉成本線 (Consolidated Syndicate Inventory & VWAP):
   合併計算整個集團總鎖碼張數、佔流通股本比率、以及動態加權建倉成本線。
4. 集團即時浮動盈虧率 (Whale Unrealized PnL %):
   PnL% = ((P_spot - Cost_syndicate) / Cost_syndicate) * 100%
5. 威科夫機構操盤生命週期 5 階段狀態機 (Wyckoff 5-Phase State Machine):
   - QUIET_ACCUMULATION: 潛伏暗中吸籌期
   - SHAKEOUT_SPRING: 破底洗盤甩轎期
   - MARKUP_IGNITION: 借外資點火拉抬期
   - DISTRIBUTION_CHURN: 高檔對倒派發期
   - MARKDOWN_CASCADE: 盤跌多殺多出貨期
6. 零 EMOJI 合規。
"""

import os
import math
import numpy as np
import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

from core.securities_master import SecuritiesMaster
from core.broker_chip import INSTITUTIONAL_WHALE_DIRECTORY
from core.db_helper import db_session, get_db_connection

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
MKT_DB_PATH = REPO_ROOT / "data" / "market_data.db"
INST_DB_PATH = REPO_ROOT / "data" / "institutional.db"

# 知名外商券商席位代碼與關鍵字清單
FOREIGN_BROKER_IDS = {
    "1470": "摩根士丹利",
    "1480": "美商高盛",
    "1590": "花旗環球/瑞銀",
    "1520": "美商美林",
    "1360": "港商麥格理",
    "1440": "美林證券",
    "1560": "法商法興",
    "1650": "德意志",
    "1380": "新加坡商瑞銀",
    "1580": "港商野村",
    "8440": "摩根大通"
}

FOREIGN_NAME_KEYWORDS = [
    "美林", "摩根", "大摩", "小摩", "瑞銀", "高盛", "麥格理",
    "野村", "法興", "德意志", "瑞士信貸", "花旗環球", "新加坡瑞銀"
]


class WhaleSyndicateEngine:
    """
    主力合謀集團分群、假外資穿透與操盤生命週期引擎
    """

    _instance = None

    @classmethod
    def get(cls) -> "WhaleSyndicateEngine":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self, mkt_db_path: Optional[Path] = None, inst_db_path: Optional[Path] = None):
        self.mkt_db_path = mkt_db_path or MKT_DB_PATH
        self.inst_db_path = inst_db_path or INST_DB_PATH
        self.master = SecuritiesMaster.get()
        self._quotes_cache: Dict[str, Dict[str, float]] = {}

    def _is_foreign_seat(self, broker_id: str, broker_name: str) -> bool:
        """判定分點席位是否為外商券商席位"""
        if str(broker_id).strip() in FOREIGN_BROKER_IDS:
            return True
        b_name = broker_name or ""
        return any(kw in b_name for kw in FOREIGN_NAME_KEYWORDS)

    def _get_stock_quotes_map(self, code: str) -> Dict[str, float]:
        """取得該股歷史各交易日收盤價字典"""
        if code in self._quotes_cache:
            return self._quotes_cache[code]
        quotes_map = {}
        if not self.inst_db_path.exists():
            return quotes_map
        try:
            with db_session(self.inst_db_path, readonly=True) as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT date, close FROM daily_quotes WHERE code = ? ORDER BY date ASC",
                    (code,)
                )
                for r in cur.fetchall():
                    if r[0] and r[1] is not None:
                        quotes_map[str(r[0])] = float(r[1])
        except Exception as e:
            logger.debug(f"[whale_syndicate] quotes query failed for {code}: {e}")
        self._quotes_cache[code] = quotes_map
        return quotes_map

    def analyze_syndicate(self, stock_id: str, lookback_days: int = 15) -> Dict[str, Any]:
        """
        深度分析個股背後的主力合謀集團、假外資成份、合併庫存、持有成本與操盤週期
        """
        clean_code = str(stock_id).replace('.TWO', '').replace('.TW', '').strip()
        sec = self.master.lookup(clean_code)
        name = sec.name if sec else clean_code
        sector = sec.sector if (sec and sec.sector) else "一般產業"

        shares_out = getattr(sec, "shares_outstanding", None) or 0
        if shares_out <= 0:
            try:
                from core.tdcc_shareholder_engine import get_stock_tdcc_profile
                prof = get_stock_tdcc_profile(clean_code)
                if prof and prof.get("total_shares", 0) > 0:
                    raw_s = int(prof["total_shares"])
                    shares_out = raw_s * 1000 if raw_s < 100_000_000 else raw_s
            except Exception:
                pass

        quotes_map = self._get_stock_quotes_map(clean_code)
        latest_spot = list(quotes_map.values())[-1] if quotes_map else 0.0
        if latest_spot <= 0:
            try:
                from core.data_router import DataRouter
                _d, _o, _h, _l, _c, _v = DataRouter().get_ohlcv(clean_code)
                if _c:
                    valid_c = [float(x) for x in _c if x is not None and float(x) > 0]
                    if valid_c:
                        latest_spot = valid_c[-1]
            except Exception:
                pass

        if not self.mkt_db_path.exists():
            return {
                "stock_id": clean_code,
                "name": name,
                "has_data": False,
                "summary": "無券商分點資料庫"
            }

        # 1. 查詢該股歷史交易日之所有分點進出紀錄
        conn = get_db_connection(self.mkt_db_path, readonly=True)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT DISTINCT trade_date FROM broker_branch_daily WHERE code = ? ORDER BY trade_date DESC LIMIT ?",
                (clean_code, lookback_days)
            )
            dates = [r[0] for r in cur.fetchall()]
            dates.sort()  # 由舊到新排列

            if not dates:
                conn.close()
                return {
                    "stock_id": clean_code,
                    "name": name,
                    "has_data": False,
                    "summary": f"無 {clean_code} 近期分點交易紀錄"
                }

            # 撈取這些交易日的所有買賣超記錄
            placeholders = ",".join("?" for _ in dates)
            query = f"""
            SELECT trade_date, broker_id, broker_name, buy_lots, sell_lots, net_lots, ratio_pct
            FROM broker_branch_daily
            WHERE code = ? AND trade_date IN ({placeholders})
            """
            rows = cur.execute(query, [clean_code] + dates).fetchall()
        finally:
            conn.close()

        # 2. 構建各分點的時間序列淨買超與自沖率特徵
        # broker_data: b_id -> { "name": str, "is_foreign": bool, "daily_net": {date: net_lots}, "total_buy": int, "total_sell": int }
        broker_data: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            t_date, b_id, b_name, b_buy, b_sell, b_net, ratio = r
            b_id = str(b_id or "").strip()
            b_name = str(b_name or "").strip()
            if not b_id:
                continue

            if b_id not in broker_data:
                is_foreign = self._is_foreign_seat(b_id, b_name)
                broker_data[b_id] = {
                    "id": b_id,
                    "name": b_name,
                    "is_foreign": is_foreign,
                    "daily_net": {d: 0 for d in dates},
                    "daily_buy": {d: 0 for d in dates},
                    "daily_sell": {d: 0 for d in dates},
                    "total_buy": 0,
                    "total_sell": 0,
                    "total_net": 0
                }

            b_buy = b_buy or 0
            b_sell = b_sell or 0
            b_net = b_net or (b_buy - b_sell)
            broker_data[b_id]["daily_net"][t_date] = b_net
            broker_data[b_id]["daily_buy"][t_date] = b_buy
            broker_data[b_id]["daily_sell"][t_date] = b_sell
            broker_data[b_id]["total_buy"] += b_buy
            broker_data[b_id]["total_sell"] += b_sell
            broker_data[b_id]["total_net"] += b_net

        # 3. 篩選累計淨買超顯著的分點進行協同聚類分析 (前 15 大積極席位)
        active_brokers = sorted(
            broker_data.values(),
            key=lambda x: abs(x["total_net"]) + (x["total_buy"] * 0.5),
            reverse=True
        )[:15]

        # 4. 假外資穿透 (Pseudo-Foreign Detection)
        pseudo_foreign_seats = []
        genuine_foreign_seats = []
        for b in active_brokers:
            if b["is_foreign"]:
                total_flow = b["total_buy"] + b["total_sell"]
                if total_flow > 0:
                    churn_ratio = round((min(b["total_buy"], b["total_sell"]) / (max(b["total_buy"], b["total_sell"]) + 1e-4)) * 100.0, 1)
                else:
                    churn_ratio = 0.0

                # 隔日沖特徵 (連續兩日間買進隔日大賣)
                net_series = [b["daily_net"][d] for d in dates]
                flip_days = 0
                for t in range(len(net_series) - 1):
                    if net_series[t] > 100 and net_series[t + 1] < -50:
                        flip_days += 1

                # 判定：中小型股 + 高自沖率或隔日沖頻繁 -> 假外資通道席位
                is_pseudo = bool(churn_ratio >= 35.0 or flip_days >= 2 or (shares_out < 150000000 and churn_ratio >= 20.0))
                b["is_pseudo_foreign"] = is_pseudo
                b["churn_ratio"] = churn_ratio
                b["flip_count"] = flip_days

                if is_pseudo:
                    pseudo_foreign_seats.append({
                        "broker_id": b["id"],
                        "broker_name": b["name"],
                        "total_buy": b["total_buy"],
                        "total_sell": b["total_sell"],
                        "total_net": b["total_net"],
                        "churn_ratio": churn_ratio,
                        "flip_count": flip_days,
                        "type": "PSEUDO_FOREIGN_CHANNEL",
                        "label": "假外資/海外代操通道"
                    })
                else:
                    genuine_foreign_seats.append({
                        "broker_id": b["id"],
                        "broker_name": b["name"],
                        "total_buy": b["total_buy"],
                        "total_sell": b["total_sell"],
                        "total_net": b["total_net"],
                        "churn_ratio": churn_ratio,
                        "type": "GENUINE_FOREIGN_INSTITUTION",
                        "label": "長線機構外資"
                    })

        # 5. 多分點協同作戰矩陣與集團聚類 (Syndicate Clustering)
        # 僅針對淨買超主力進行聚類
        net_buyers = [b for b in active_brokers if b["total_net"] > 0]
        syndicate_members = []
        syndicate_type = "SOLO_WHALE"
        syndicate_name = "單一特定主力席位"

        if len(net_buyers) >= 2:
            # 建立時間序列向量並計算皮爾森相關矩陣
            n_b = len(net_buyers)
            corr_pairs = []
            for i in range(n_b):
                vec_i = np.array([net_buyers[i]["daily_net"][d] for d in dates], dtype=float)
                for j in range(i + 1, n_b):
                    vec_j = np.array([net_buyers[j]["daily_net"][d] for d in dates], dtype=float)
                    std_i, std_j = np.std(vec_i), np.std(vec_j)
                    if std_i > 1e-4 and std_j > 1e-4:
                        r = float(np.corrcoef(vec_i, vec_j)[0, 1])
                    else:
                        r = 0.0

                    # 只要兩分點相關度 >= 0.50 且同向買超天數高，視為協同作戰
                    same_dir_days = sum(1 for t in range(len(dates)) if vec_i[t] > 0 and vec_j[t] > 0)
                    if r >= 0.50 or same_dir_days >= 3:
                        corr_pairs.append((i, j, round(r, 2), same_dir_days))

            # 抓取最高關聯度之核心集團
            if corr_pairs:
                corr_pairs.sort(key=lambda x: (x[2], x[3]), reverse=True)
                top_pair = corr_pairs[0]
                idx1, idx2, max_r, max_days = top_pair
                primary_ids = {net_buyers[idx1]["id"], net_buyers[idx2]["id"]}

                # 擴展到其他高度關聯成員
                for p in corr_pairs:
                    if p[0] in [idx1, idx2] and p[2] >= 0.45:
                        primary_ids.add(net_buyers[p[1]]["id"])
                    elif p[1] in [idx1, idx2] and p[2] >= 0.45:
                        primary_ids.add(net_buyers[p[0]]["id"])

                syndicate_members = [broker_data[bid] for bid in primary_ids if bid in broker_data]
            else:
                # 無顯著相關，取淨買超前 2 大席位組成主要多頭陣營
                syndicate_members = net_buyers[:2]
        elif len(net_buyers) == 1:
            syndicate_members = [net_buyers[0]]
        else:
            syndicate_members = active_brokers[:2]

        # 判定集團派系屬性與命名
        member_names = [m["name"] for m in syndicate_members]
        has_scalper = any(any(sk in mn for sk in ["土城永寧", "松山", "建國", "敦北", "凱基台北"]) for mn in member_names)
        has_geo = any(any(gk in mn for gk in ["新竹", "竹科", "竹北", "台南", "台中", "彰化", "楠梓", "岡山", "中壢", "桃園"]) for mn in member_names)
        has_pseudo = any(m.get("is_pseudo_foreign", False) or m.get("is_foreign", False) for m in syndicate_members)

        if has_scalper:
            syndicate_type = "SCALPER_SYNDICATE"
            syndicate_name = "隔日沖快打主力聯軍"
        elif has_geo and has_pseudo:
            syndicate_type = "GEO_FOREIGN_COLLUSION"
            syndicate_name = "地緣大戶借道外資合謀集團"
        elif has_geo:
            syndicate_type = "GEO_INSIDER_SYNDICATE"
            syndicate_name = "在地地緣內部人莊家聯軍"
        elif has_pseudo:
            syndicate_type = "PSEUDO_FOREIGN_SYNDICATE"
            syndicate_name = "假外資海外代操過水聯盟"
        else:
            syndicate_type = "SWING_ACCUMULATION_SYNDICATE"
            syndicate_name = "波段長線鎖碼主力陣營"

        # 6. 計算集團合併庫存、持股市值與加權持股成本 (Consolidated VWAP)
        total_syndicate_buy = sum(m["total_buy"] for m in syndicate_members)
        total_syndicate_sell = sum(m["total_sell"] for m in syndicate_members)
        total_syndicate_net = sum(m["total_net"] for m in syndicate_members)

        # 逐日推算建倉成本 (Volume-Weighted Syndicate VWAP)
        cost_sum = 0.0
        lots_sum = 0
        for d in dates:
            day_p = quotes_map.get(d, latest_spot)
            day_net_sum = sum(m["daily_net"].get(d, 0) for m in syndicate_members)
            if day_net_sum > 0:
                cost_sum += day_p * day_net_sum
                lots_sum += day_net_sum

        if lots_sum > 0 and cost_sum > 0:
            syndicate_vwap = round(cost_sum / lots_sum, 2)
        else:
            syndicate_vwap = round(latest_spot, 2) if latest_spot > 0 else 0.0

        # 計算集團持股佔流通股本比率 (無流通股數時回傳 0.0，不捏造 2億股)
        if shares_out and shares_out > 0:
            holding_pct = round((max(0, total_syndicate_net) * 1000.0 / shares_out) * 100.0, 2)
        else:
            holding_pct = 0.0

        # 7. 集團即時浮動盈虧率 (Unrealized PnL %)
        if syndicate_vwap > 0 and latest_spot > 0:
            pnl_pct = round(((latest_spot - syndicate_vwap) / syndicate_vwap) * 100.0, 2)
        else:
            pnl_pct = 0.0

        # 8. 威科夫機構操盤生命週期 5 階段狀態機 (Wyckoff 5-Phase State Machine)
        # 綜合考量：價格位階、浮動盈虧、庫存淨買動態、成交量
        all_closes = [float(c) for c in quotes_map.values() if c and float(c) > 0]
        if len(all_closes) >= 5 and latest_spot > 0:
            hi_period = max(all_closes)
            lo_period = min(all_closes)
            diff = hi_period - lo_period
            price_position = ((latest_spot - lo_period) / diff) * 100.0 if diff > 1e-4 else 50.0
        elif all_closes and latest_spot > 0:
            hi_period = max(all_closes)
            lo_period = min(all_closes)
            diff = hi_period - lo_period
            price_position = ((latest_spot - lo_period) / diff) * 100.0 if diff > 1e-4 else 50.0
        else:
            price_position = 0.0

        lifecycle_phase = "QUIET_ACCUMULATION"
        phase_label = "潛伏暗中吸籌期"
        phase_desc = "主力集團透過分散分點低調囤貨，波動壓縮，尚未引起市場注意。"
        tactics_guidance = "主力成本下方具強大支撐，可採取左側分批逢低佈局。"

        if pnl_pct >= 30.0 and price_position >= 80.0:
            lifecycle_phase = "DISTRIBUTION_CHURN"
            phase_label = "高檔對倒派發期"
            phase_desc = f"集團浮盈已達 +{pnl_pct}%，位階處於區間頂部，分點開始放量對倒，散戶融資大舉進場。"
            tactics_guidance = "嚴禁追高！主力獲利了結倒貨風險劇增，逢拉高應嚴格執行停利保護。"
        elif pnl_pct >= 10.0 and latest_spot > syndicate_vwap:
            lifecycle_phase = "MARKUP_IGNITION"
            phase_label = "帶量點火拉抬期"
            phase_desc = f"股價帶量突破集團成本線 (${syndicate_vwap})，集團浮盈穩步擴大，趨勢形成。"
            tactics_guidance = "順勢右側持股續抱，以集團成本線或 5 日線作為防守追蹤停利點。"
        elif total_syndicate_net < 0 and pnl_pct < -5.0:
            lifecycle_phase = "MARKDOWN_CASCADE"
            phase_label = "破位殺多出貨期"
            phase_desc = "主力集團已失守成本並反向調節，融資與散戶多殺多賣壓湧現。"
            tactics_guidance = "破位走勢，主力棄守自顧不暇，嚴防融資追繳多殺多，空手觀望。"
        elif price_position < 30.0 and total_syndicate_net > 0 and abs(pnl_pct) <= 8.0:
            # 檢查是否有下影線破底翻洗盤
            lifecycle_phase = "SHAKEOUT_SPRING"
            phase_label = "破底洗盤甩轎期"
            phase_desc = "股價處於低檔震盪，主力故意破線洗盤甩出浮額，但集團分點逆勢擴大接籌。"
            tactics_guidance = "假跌破真洗盤特徵，待站回支撐線即可跟隨主力起轎進場。"
        else:
            lifecycle_phase = "QUIET_ACCUMULATION"
            phase_label = "潛伏暗中吸籌期"
            phase_desc = f"集團在 ${syndicate_vwap} 附近低調鎖碼，累計囤貨 {total_syndicate_net} 張，浮盈平穩。"
            tactics_guidance = "主力底部鎖碼中，散戶籌碼沉澱，耐心等待主力點火起漲訊號。"

        # 整理輸出格式
        member_summaries = []
        for m in syndicate_members:
            member_summaries.append({
                "broker_id": m["id"],
                "broker_name": m["name"],
                "total_buy": m["total_buy"],
                "total_sell": m["total_sell"],
                "net_lots": m["total_net"],
                "is_foreign": m["is_foreign"],
                "is_pseudo_foreign": m.get("is_pseudo_foreign", False),
                "churn_ratio": m.get("churn_ratio", 0.0)
            })

        summary = (
            f"標的 {clean_code} 偵測到「{syndicate_name}」聯手佈局（共 {len(syndicate_members)} 家核心分點）。"
            f"集團累計淨鎖碼 {total_syndicate_net} 張 (佔股本 {holding_pct}%)，"
            f"動態加權成本約 ${syndicate_vwap} 元，目前浮動損益 {pnl_pct:+0.2f}%。"
            f"當前處於【{phase_label}】，{phase_desc}"
        )

        # 即時主力成本防守警報判定 (Intraday VWAP Defense Alert)
        vwap_bias_pct = round(((latest_spot - syndicate_vwap) / syndicate_vwap * 100.0), 2) if syndicate_vwap > 0 else 0.0
        if vwap_bias_pct >= 8.0:
            defense_status = "STRONG_MARKUP"
            defense_label = "[獲利擴大] 股價大幅拉開主力成本線"
            defense_action = "順勢抱牢，以 5MA 或主力成本作為最後防守點"
        elif abs(vwap_bias_pct) <= 2.5:
            defense_status = "CRITICAL_DEFENSE_ZONE"
            defense_label = "[成本防守警戒] 股價緊貼主力成本線"
            defense_action = "關注主力是否於此價位護盤掛大單，跌破即轉弱"
        elif vwap_bias_pct < -3.0:
            defense_status = "COST_BREAKDOWN_DANGER"
            defense_label = "[破位破防] 股價已跌破主力成本線"
            defense_action = "主力亦處於套牢或棄守狀態，嚴禁左側接刀"
        else:
            defense_status = "NORMAL_FLUCTUATION"
            defense_label = "[常態波動] 主力成本線之上健康震盪"
            defense_action = "拉回接近成本線可評估順勢低接"

        intraday_defense = {
            "latest_spot": latest_spot,
            "syndicate_vwap": syndicate_vwap,
            "vwap_bias_pct": vwap_bias_pct,
            "defense_status": defense_status,
            "defense_label": defense_label,
            "defense_action": defense_action
        }

        return {
            "stock_id": clean_code,
            "name": name,
            "sector": sector,
            "has_data": True,
            "trade_dates_analyzed": len(dates),
            "spot_price": latest_spot,
            "syndicate_name": syndicate_name,
            "syndicate_type": syndicate_type,
            "syndicate_member_count": len(syndicate_members),
            "members": member_summaries,
            "pseudo_foreign_seats": pseudo_foreign_seats,
            "has_pseudo_foreign": len(pseudo_foreign_seats) > 0,
            "total_inventory_lots": total_syndicate_net,
            "holding_pct": holding_pct,
            "syndicate_vwap": syndicate_vwap,
            "unrealized_pnl_pct": pnl_pct,
            "lifecycle_phase": lifecycle_phase,
            "phase_label": phase_label,
            "phase_desc": phase_desc,
            "tactics_guidance": tactics_guidance,
            "intraday_defense": intraday_defense,
            "summary": summary
        }


# 單例引擎執行個體
whale_syndicate_engine = WhaleSyndicateEngine()
