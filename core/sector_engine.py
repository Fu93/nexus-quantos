# -*- coding: utf-8 -*-
"""
core/sector_engine.py
台股產業族群三級概念樹與供應鏈圖譜引擎 (Sector Tree & Supply Chain Engine)
================================================================================
由上而下 (Top-Down) 產業族群強弱分析、三級供應鏈 (上中下游) 深度圖譜、
核心題材標籤 (GB200/CPO/CoWoS/PCIe 6.0) 與同業即時聯動矩陣
"""

import os
import sys
import json
from typing import Dict, Any, List, Optional

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
TREE_PATH = os.path.join(DATA_DIR, "sector_tree.json")
CHAIN_PATH = os.path.join(DATA_DIR, "stock_supply_chain.json")
UNIVERSE_PATH = os.path.join(DATA_DIR, "universe_100.json")
OFFICIAL_SECTOR_PATH = os.path.join(DATA_DIR, "stock_official_sectors.json")

OFFICIAL_SECTOR_NAMES = {
    '01': '水泥工業',
    '02': '食品工業',
    '03': '塑膠工業',
    '04': '紡織纖維',
    '05': '電機機械',
    '06': '電器電纜',
    '08': '玻璃陶瓷',
    '09': '造紙工業',
    '10': '鋼鐵工業',
    '11': '橡膠工業',
    '12': '汽車工業',
    '14': '建材營造',
    '15': '航運業',
    '16': '觀光餐旅',
    '17': '金融保險業',
    '18': '貿易百貨業',
    '20': '其他業',
    '21': '化學工業',
    '22': '生技醫療業',
    '23': '油電燃氣業',
    '24': '半導體業',
    '25': '電腦及週邊設備業',
    '26': '光電業',
    '27': '通信網路業',
    '28': '電子零組件業',
    '29': '電子通路業',
    '30': '資訊服務業',
    '31': '其他電子業',
    '32': '文化創意業',
    '33': '農業科技業',
    '35': '綠能環保',
    '36': '數位雲端',
    '37': '運動休閒',
    '38': '居家生活',
    '91': '存託憑證'
}

class SectorEngine:
    """高精度產業族群與三級供應鏈圖譜引擎"""

    def __init__(self, tree_path: str = TREE_PATH, chain_path: str = CHAIN_PATH, official_path: str = OFFICIAL_SECTOR_PATH):
        self.tree_path = tree_path
        self.chain_path = chain_path
        self.official_path = official_path
        self.sectors = self._load_tree()
        self.supply_chains = self._load_chains()
        self.official_sectors = self._load_official_sectors()

    def _load_tree(self) -> Dict[str, Any]:
        if not os.path.exists(self.tree_path):
            return {}
        try:
            with open(self.tree_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError) as e:
            print(f"[WARN] 產業樹載入失敗 ({self.tree_path}): {e}")
            return {}

    def _load_chains(self) -> Dict[str, Any]:
        if not os.path.exists(self.chain_path):
            return {}
        try:
            with open(self.chain_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError) as e:
            print(f"[WARN] 供應鏈載入失敗 ({self.chain_path}): {e}")
            return {}

    def _load_official_sectors(self) -> Dict[str, Any]:
        if not os.path.exists(self.official_path):
            return {}
        try:
            with open(self.official_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError) as e:
            print(f"[WARN] 官方分類載入失敗 ({self.official_path}): {e}")
            return {}

    def get_stock_profile(self, code: str) -> Dict[str, Any]:
        """查詢單檔股票的精確三級供應鏈圖譜、產品節點與核心題材標籤"""
        # 1. 優先查詢精確供應鏈圖譜
        if code in self.supply_chains:
            prof = dict(self.supply_chains[code])
            off = self.official_sectors.get(code, {})
            prof["sector_code"] = off.get("sector_code", "")
            prof["official_sector_name"] = off.get("sector_name", "")
            # 補齊同業即時真實行情與漲跌 (保證 100% 同步即時盤後最新收盤與漲跌幅)
            import tw_technical as ta
            name_map_path = os.path.join(DATA_DIR, "name_map.json")
            name_map = {}
            if os.path.exists(name_map_path):
                try:
                    with open(name_map_path, "r", encoding="utf-8") as nf:
                        name_map = json.load(nf)
                except (OSError, ValueError) as e:
                    print(f"[WARN] 名稱對照表載入失敗: {e}")

            peers_info = []
            for p_code in prof.get("direct_peers", []):
                p_name = name_map.get(p_code, {}).get("name", p_code) if p_code in name_map else p_code
                board = name_map.get(p_code, {}).get("board", None) if p_code in name_map else None

                p_close, p_pct = 0.0, 0.0
                try:
                    from core.data_provider import UnifiedDataProvider
                    kline = UnifiedDataProvider.get_kline_data(p_code, auto_sync=False)
                    if kline and len(kline.closes) >= 2:
                        p_close = round(kline.closes[-1], 2)
                        p_prev = kline.closes[-2]
                        p_pct = round(((p_close - p_prev) / p_prev) * 100.0, 2) if p_prev > 0 else 0.0
                except Exception:
                    pass

                if p_close > 0:
                    peers_info.append({
                        "code": p_code,
                        "name": p_name,
                        "pct": p_pct,
                        "close": p_close
                    })
            prof["peers_matrix"] = peers_info
            return prof


        # 2. 若無獨立圖譜，從大類族群樹自動衍生 (Auto-Derive Peers & Live Matrix)
        matched_secs = self.get_stock_sectors(code)
        import tw_technical as ta
        name_map_path = os.path.join(DATA_DIR, "name_map.json")
        name_map = {}
        try:
            with open(name_map_path, "r", encoding="utf-8") as nf:
                name_map = json.load(nf)
        except Exception:
            pass

        if matched_secs and matched_secs[0]["id"] in self.sectors:
            sec = matched_secs[0]
            sec_stocks = self.sectors[sec["id"]].get("stocks", [])
            peers = [s for s in sec_stocks if s != code][:5]
            peers_info = []
            for p_code in peers:
                p_name = name_map.get(p_code, {}).get("name", p_code) if p_code in name_map else p_code
                board = name_map.get(p_code, {}).get("board", None) if p_code in name_map else None
                if not board:
                    try:
                        import scanner as sc
                        board = sc.board_of(p_code)
                    except Exception:
                        pass
                other_board = ".TW" if board == ".TWO" else ".TWO"
                boards_to_try = [board, other_board] if board else [".TW", ".TWO"]

                p_close, p_pct = 0.0, 0.0
                for b_try in boards_to_try:
                    try:
                        dates, o, h, l, c, v = ta.fetch_ohlcv(p_code + b_try)
                        if c and len(c) >= 2:
                            p_close = round(c[-1], 2)
                            p_prev = c[-2]
                            p_pct = round(((c[-1] - p_prev) / p_prev) * 100.0, 2) if p_prev > 0 else 0.0
                            break
                    except Exception:
                        continue

                if p_close > 0:
                    peers_info.append({
                        "code": p_code,
                        "name": p_name,
                        "pct": p_pct,
                        "close": p_close
                    })

            s_name = name_map.get(code, {}).get("name", code)
            off = self.official_sectors.get(code, {})
            sec_code = off.get("sector_code", "")
            return {
                "name": s_name,
                "sector_id": sec["id"],
                "sector_name": sec["name"],
                "sector_code": sec_code,
                "category": sec["category"],
                "tier": "中游 (關鍵模組/元件製造)",
                "node_detail": f"【{sec['name']}】關鍵核心產品供應商 / 支援產業高階應用",
                "thematic_tags": [sec["name"].split("/")[0].strip(), sec["category"]],
                "direct_peers": peers,
                "peers_matrix": peers_info,
                "supply_chain_chain": f"供應鏈上游原材料 -> 【{s_name}】關鍵製造/模組 -> 下游系統廠與終端客戶"
            }

        s_name = name_map.get(code, {}).get("name", code)
        # 3. 若無主題概念樹匹配，從官方 34 類法定產業代碼精準解析 (100% 全市場覆蓋)
        if code in self.official_sectors:
            off = self.official_sectors[code]
            sec_code = off.get("sector_code", "00")
            sec_name = off.get("sector_name", "一般產業")
            s_name = off.get("name", s_name)
            peers = [c for c, inf in self.official_sectors.items() if inf.get("sector_code") == sec_code and c != code][:5]
            peers_info = []
            for p_code in peers:
                p_name = self.official_sectors.get(p_code, {}).get("name", p_code)
                board = self.official_sectors.get(p_code, {}).get("board", None)
                if not board:
                    try:
                        import scanner as sc
                        board = sc.board_of(p_code)
                    except Exception:
                        pass
                other_board = ".TW" if board == ".TWO" else ".TWO"
                boards_to_try = [board, other_board] if board else [".TW", ".TWO"]
                for b_try in boards_to_try:
                    try:
                        dates, o, h, l, c, v = ta.fetch_ohlcv(p_code + b_try)
                        if c and len(c) >= 2:
                            p_close = round(c[-1], 2)
                            p_prev = c[-2]
                            p_pct = round(((c[-1] - p_prev) / p_prev) * 100.0, 2) if p_prev > 0 else 0.0
                            break
                    except Exception:
                        continue
                if p_close > 0:
                    peers_info.append({
                        "name": p_name,
                        "pct": p_pct,
                        "close": p_close
                    })

            return {
                "name": s_name,
                "sector_id": f"official_{sec_code}",
                "sector_name": sec_name,
                "sector_code": sec_code,
                "category": sec_name,
                "tier": "二級產業分類",
                "node_detail": f"【{sec_name}】證交所產業分類成分股",
                "thematic_tags": [sec_name],
                "direct_peers": peers,
                "peers_matrix": peers_info,
                "supply_chain_chain": f"證交所【{sec_name}】標準體系  【{s_name}】"
            }

        return {
            "name": s_name,
            "sector_id": "other",
            "sector_name": "獨立利基題材",
            "category": "其他產業",
            "tier": "專業利基領域",
            "node_detail": f"【{s_name}】利基型產品與特殊應用領域專業供應商",
            "thematic_tags": ["利基題材", "專業應用"],
            "direct_peers": [],
            "peers_matrix": [],
            "supply_chain_chain": f"獨立專業供應鏈  【{s_name}】特化產品  垂直利基市場"
        }

    def get_stock_sectors(self, code: str) -> List[Dict[str, str]]:
        """查詢某檔個股所屬的產業族群"""
        results = []
        for sec_id, info in self.sectors.items():
            if code in info.get("stocks", []):
                results.append({
                    "id": sec_id,
                    "name": info.get("name", sec_id),
                    "category": info.get("category", ""),
                    "desc": info.get("description", "")
                })
        # 若未在概念樹中，自官方產業資料庫補齊
        if not results and code in self.official_sectors:
            off = self.official_sectors[code]
            results.append({
                "id": f"official_{off.get('sector_code', '00')}",
                "name": off.get("sector_name", "一般產業"),
                "sector_code": off.get("sector_code", "00"),
                "category": off.get("sector_name", "一般產業"),
                "desc": off.get("sector_name", "一般產業")
            })
        return results

    def suggest_val_type(
        self,
        code: str,
        roe: float = None,
        growth: float = None,
        eps: float = None,
        eps_prev: float = None,
        market_cap_b: float = None,
        gross_margin: float = None,
        stock_name: str = None,
    ) -> dict:
        """
        根據產業代碼 + 財務指標自動推薦估值類型 (val_type)。
        ================================================================
        回傳:
          {
            'val_type':          str,   # 推薦的 valuation type
            'confidence':        str,   # 'high' / 'medium' / 'low'
            'reasons':           list,  # 推薦理由列表
            'country_risk_prem': float, # 建議 ke 加碼 (KY/中國業務 → 0.015)
            'sector_code':       str,
            'sector_name':       str,
          }
        """
        reasons = []
        val_type = 'market_median'
        confidence = 'low'
        country_risk_prem = 0.0

        # 取得官方產業代碼
        off = self.official_sectors.get(code, {})
        sector_code = off.get('sector_code', '')
        sector_name = off.get('sector_name', '一般產業')

        # 股名若未傳入，從 name_map 取
        if not stock_name:
            name_map_path = os.path.join(DATA_DIR, 'name_map.json')
            if os.path.exists(name_map_path):
                try:
                    with open(name_map_path, 'r', encoding='utf-8') as nf:
                        nm = json.load(nf)
                    stock_name = nm.get(code, {}).get('name', '')
                except (OSError, ValueError):
                    stock_name = ''

        # ── KY 股偵測 (名稱含 -KY / 公司業務集中中國) ──
        is_ky = (stock_name or '').upper().endswith('-KY') or str(code).endswith('KY')
        if is_ky:
            country_risk_prem = 0.015   # KY 股建議加 1.5% ke
            reasons.append('KY 股：中國業務集中，建議加計政治風險溢價 +1.5% ke')

        g = float(growth or 0)
        r = float(roe or 0)
        e = float(eps or 0)
        ep = float(eps_prev or 0)
        mcap = float(market_cap_b or 0)
        gm = float(gross_margin or 0)

        # ── 規則樹 (優先序由高到低) ──

        # 半導體晶圓代工龍頭 (超大權值股或 2330)
        if sector_code == '24' and (mcap >= 5000 or code in ('2330',)):
            val_type = 'foundry_leader'
            confidence = 'high'
            reasons.append('半導體超大權值晶圓代工龍頭：適用 foundry_leader 估值模型')

        # 半導體 (24) 高成長 → high_growth / ai_premium
        elif sector_code == '24':
            if g >= 50 and r >= 25:
                val_type = 'ai_premium'
                confidence = 'high'
                reasons.append(f'半導體業，YoY 成長率 {g:.0f}% + ROE {r:.0f}% → AI 溢價成長股')
            elif g >= 25 or r >= 30:
                val_type = 'high_growth'
                confidence = 'high'
                reasons.append(f'半導體業 (sector_code=24)，成長率 {g:.0f}% / ROE {r:.0f}% → 高成長型')
            else:
                val_type = 'high_growth'
                confidence = 'medium'
                reasons.append('半導體業預設 high_growth，成長率 / ROE 偏低時信心 medium')

        # 數位雲端 / AI (36) → ai_premium
        elif sector_code == '36':
            val_type = 'ai_premium'
            confidence = 'high'
            reasons.append('數位雲端業 (sector_code=36)，AI/雲端題材 → ai_premium')

        # 航運 (15) → cyclical
        elif sector_code == '15':
            val_type = 'cyclical'
            confidence = 'high'
            reasons.append('航運業 (sector_code=15)，景氣循環股')

        # 金融保險 (17) → stable
        elif sector_code == '17':
            val_type = 'stable'
            confidence = 'high'
            reasons.append('金融保險業 (sector_code=17)，穩定殖利率型')

        # 電信 (27) → stable
        elif sector_code == '27':
            val_type = 'stable'
            confidence = 'high'
            reasons.append('通信網路業 (sector_code=27)，穩定現金流型')

        # 資訊服務 / SI (30) -> it_service
        elif sector_code == '30':
            val_type = 'it_service'
            confidence = 'high'
            reasons.append('資訊服務業 (sector_code=30)，低本益比 IT 服務估值')

        # 其他電子 + 高成長 (25,26,28,31) → high_growth
        elif sector_code in ('25', '26', '28', '31'):
            if g >= 30 or r >= 20:
                val_type = 'high_growth'
                confidence = 'medium'
            else:
                val_type = 'market_median'
                confidence = 'low'
                reasons.append(f'電子族群 (sector_code={sector_code})，未達高成長門檻')
        else:
            val_type = 'market_median'
            confidence = 'low'
            reasons.append(f'未特別歸類產業 ({sector_name})，採全市場中位數')

        return {
            'val_type': val_type,
            'confidence': confidence,
            'reasons': reasons,
            'country_risk_prem': country_risk_prem,
            'sector_code': sector_code,
            'sector_name': sector_name,
        }

    def _get_cached_stock_stats(self) -> Dict[str, Dict[str, Any]]:
        """讀取全市場即時快照數據 (優先讀取每日由 TWSE/TPEx OpenAPI 產出的 live universe.json)"""
        stock_stats = {}
        u_file = os.path.join(DATA_DIR, "universe.json")
        if os.path.exists(u_file):
            try:
                with open(u_file, "r", encoding="utf-8") as uf:
                    u_data = json.load(uf)
                if isinstance(u_data, dict):
                    all_items = u_data.get("core", []) + u_data.get("satellite", [])
                elif isinstance(u_data, list):
                    all_items = u_data
                for s in all_items:
                    c = s.get("code")
                    close = float(s.get("close", 0) or 0)
                    change = float(s.get("change", 0) or 0)
                    prev = close - change if (close - change) > 0 else close
                    pct = round((change / prev * 100.0), 2) if prev > 0 else 0.0
                    stock_stats[c] = {
                        "name": s.get("name", c),
                        "close": close,
                        "change": change,
                        "pct": pct,
                        "trade_val": float(s.get("trade_value", 0) or 0)
                    }
            except (KeyError, TypeError, ValueError) as e:
                print(f"[WARN] 統計項目解析跳過: {e}")
        return stock_stats


    def rank_sectors(self) -> List[Dict[str, Any]]:
        """掃描全市場各產業族群的當日動能、成交金額與多頭擴散度排行"""
        stock_stats = self._get_cached_stock_stats()
        name_map_path = os.path.join(DATA_DIR, "name_map.json")
        name_map = {}
        if os.path.exists(name_map_path):
            try:
                with open(name_map_path, "r", encoding="utf-8") as nf:
                    name_map = json.load(nf)
            except (OSError, ValueError) as e:
                print(f"[WARN] 名稱對照表載入失敗: {e}")

        total_market_val = sum(st.get("trade_val", 0.0) for st in stock_stats.values()) or 1.0

        rankings = []
        for sec_id, info in self.sectors.items():
            sec_name = info.get("name", sec_id)
            stocks = info.get("stocks", [])
            if not stocks:
                continue

            pcts = []
            total_val = 0
            pos_count = 0
            detail_stocks = []

            for c in stocks:
                st = stock_stats.get(c)
                if st and float(st.get("close", 0) or 0) > 0 and float(st.get("trade_val", 0) or 0) > 0:
                    pct = float(st.get("pct", 0.0) or 0.0)
                    val = float(st.get("trade_val", 0.0) or 0.0)
                    name = st.get("name", c)
                    close = float(st.get("close", 0.0) or 0.0)
                    is_active = True
                else:
                    name = name_map.get(c, {}).get("name", c) if c in name_map else (st.get("name", c) if st else c)
                    pct = 0.0
                    val = 0.0
                    close = 0.0
                    is_active = False

                if is_active:
                    pcts.append(pct)
                    total_val += val
                    if pct > 0:
                        pos_count += 1

                detail_stocks.append({
                    "code": c,
                    "name": name,
                    "pct": pct,
                    "close": close,
                    "val": val,
                    "is_active": is_active,
                    "status": "正常交易" if is_active else "未列入核心池/無即時快照"
                })

            avg_pct = sum(pcts) / len(pcts) if pcts else 0.0
            breadth = (pos_count / len(pcts) * 100.0) if pcts else 0.0
            momentum_score = avg_pct * 10 + (breadth * 0.3)

            turnover_share = round((total_val / total_market_val) * 100.0, 1)
            if turnover_share >= 15.0:
                turnover_level = "[觸發] 超級吸金主戰場"
            elif turnover_share >= 5.0:
                turnover_level = "[瞬態] 主流資金聚集區"
            elif turnover_share >= 2.0:
                turnover_level = "常態輪動板塊"
            else:
                turnover_level = "[WARN] 邊緣冷門板塊 (防假突破)"

            sorted_by_pct = sorted(detail_stocks, key=lambda x: x["pct"], reverse=True)
            leader = sorted_by_pct[0] if sorted_by_pct else None
            laggard = sorted_by_pct[-1] if sorted_by_pct else None

            rankings.append({
                "id": sec_id,
                "name": sec_name,
                "category": info.get("category", ""),
                "description": info.get("description", ""),
                "avg_pct": round(avg_pct, 2),
                "breadth_pct": round(breadth, 1),
                "total_val_億": round(total_val / 1e8, 1),
                "turnover_share_pct": turnover_share,
                "turnover_level": turnover_level,
                "momentum_score": round(momentum_score, 1),
                "leader": leader,
                "laggard": laggard,
                "stocks": detail_stocks
            })

        rankings.sort(key=lambda x: x["momentum_score"], reverse=True)
        return rankings

    def analyze_sector(self, query: str) -> Optional[Dict[str, Any]]:
        """
        深度剖析指定族群 (支援族群名稱模糊搜尋 或 股票代碼反查，成分股即時連動刷新)
        包含：
        1. 族群多週期相對強度 (RS vs TAIEX 5d/20d)
        2. 全市場成交金額吸金比重 (Turnover Share %)
        3. 族群均線多頭健康度 (MA20 Breadth %)
        4. 族群生命週期階段判定 (Regime & Tactics)
        5. 標的在族群內的戰略角色定位 (Leader / Core Pillar / Inline / Drag)
        """
        matched_sec = None
        target_code = query.strip() if (query.strip().isdigit() and len(query.strip()) >= 4) else None

        for sec_id, info in self.sectors.items():
            if query in sec_id or query in info.get("name", "") or query in info.get("category", ""):
                matched_sec = sec_id
                break
            if query in info.get("stocks", []):
                matched_sec = sec_id
                target_code = query.strip()
                break

        if not matched_sec:
            return None

        rankings = self.rank_sectors()
        target_r = None
        for idx, r in enumerate(rankings):
            if r["id"] == matched_sec:
                r["rank"] = idx + 1
                r["total_sectors"] = len(rankings)
                target_r = r
                break

        if not target_r:
            return None

        # 針對目標族群成分股進行即時行情精確刷新 (保證領頭羊、同業連動與漲跌幅 100% 同步即時)
        import tw_technical as ta
        name_map_path = os.path.join(DATA_DIR, "name_map.json")
        name_map = {}
        if os.path.exists(name_map_path):
            try:
                with open(name_map_path, "r", encoding="utf-8") as nf:
                    name_map = json.load(nf)
            except (OSError, ValueError) as e:
                print(f"[WARN] 名稱對照表載入失敗: {e}")

        stocks = self.sectors[matched_sec].get("stocks", [])
        detail_stocks = []
        pcts = []
        pos_count = 0
        ma20_count = 0
        total_val = target_r.get("total_val_億", 0.0) * 1e8

        for c in stocks:
            p_name = name_map.get(c, {}).get("name", c) if c in name_map else c
            board = name_map.get(c, {}).get("board", None) if c in name_map else None
            if not board:
                try:
                    import scanner as sc
                    board = sc.board_of(c)
                except Exception:
                    pass
            other_board = ".TW" if board == ".TWO" else ".TWO"
            boards_to_try = [board, other_board] if board else [".TW", ".TWO"]

            p_close, p_pct, p_val = 0.0, 0.0, 0.0
            ret5, ret20 = 0.0, 0.0
            is_above_ma20 = False
            for b_try in boards_to_try:
                try:
                    dates, o, h, l, cl, v = ta.fetch_ohlcv(c + b_try)
                    if cl and len(cl) >= 2:
                        p_close = round(cl[-1], 2)
                        p_prev = cl[-2]
                        p_pct = round(((cl[-1] - p_prev) / p_prev) * 100.0, 2) if p_prev > 0 else 0.0
                        p_val = (cl[-1] * (v[-1] or 0)) if v else 0.0
                        ret5 = round(((cl[-1] / cl[-6]) - 1.0) * 100.0, 2) if len(cl) >= 6 else p_pct
                        ret20 = round(((cl[-1] / cl[-21]) - 1.0) * 100.0, 2) if len(cl) >= 21 else ret5
                        ma20 = sum(cl[-20:]) / 20.0 if len(cl) >= 20 else cl[-1]
                        is_above_ma20 = (cl[-1] >= ma20)
                        break
                except Exception as e:
                    continue

            is_active = (p_close > 0)
            if is_active:
                pcts.append(p_pct)
                if p_pct > 0:
                    pos_count += 1
                if is_above_ma20:
                    ma20_count += 1

            detail_stocks.append({
                "code": c,
                "name": p_name,
                "pct": p_pct,
                "close": p_close,
                "val": p_val,
                "ret5": ret5,
                "ret20": ret20,
                "is_above_ma20": is_above_ma20,
                "is_active": is_active,
                "status": "正常交易" if is_active else "無行情/暫無資料"
            })

        if detail_stocks:
            active_stocks = [s for s in detail_stocks if s.get("is_active", True)]
            sorted_by_pct = sorted(active_stocks, key=lambda x: x["pct"], reverse=True) if active_stocks else detail_stocks
            target_r["leader"] = sorted_by_pct[0] if sorted_by_pct else None
            target_r["laggard"] = sorted_by_pct[-1] if sorted_by_pct else None
            avg_pct = round(sum(pcts) / len(pcts), 2) if pcts else 0.0
            target_r["avg_pct"] = avg_pct
            target_r["breadth_pct"] = round((pos_count / len(active_stocks)) * 100, 1) if active_stocks else 0.0
            
            ma20_breadth_pct = round((ma20_count / len(active_stocks)) * 100.0, 1) if active_stocks else 0.0
            target_r["ma20_breadth_pct"] = ma20_breadth_pct

            sec_5d_ret = round(sum(s.get("ret5", 0.0) for s in active_stocks) / len(active_stocks), 2) if active_stocks else 0.0
            sec_20d_ret = round(sum(s.get("ret20", 0.0) for s in active_stocks) / len(active_stocks), 2) if active_stocks else 0.0
            target_r["sec_5d_ret"] = sec_5d_ret
            target_r["sec_20d_ret"] = sec_20d_ret

            # 抓取加權指數計算相對強度 (RS vs TAIEX)
            market_5d_ret = 0.0
            market_20d_ret = 0.0
            try:
                d_m, o_m, h_m, l_m, cl_m, v_m = ta.fetch_ohlcv('^TWII')
                c_clean = ta.clean(cl_m)
                if len(c_clean) >= 6:
                    market_5d_ret = round(((c_clean[-1] / c_clean[-6]) - 1.0) * 100.0, 2)
                if len(c_clean) >= 21:
                    market_20d_ret = round(((c_clean[-1] / c_clean[-21]) - 1.0) * 100.0, 2)
            except (IndexError, TypeError, ZeroDivisionError) as e:
                print(f"[WARN] 大盤報酬計算跳過: {e}")

            rs_5d = round(sec_5d_ret - market_5d_ret, 2)
            rs_20d = round(sec_20d_ret - market_20d_ret, 2)
            target_r["rs_5d"] = rs_5d
            target_r["rs_20d"] = rs_20d

            # 族群生命週期與所屬階段判定
            turnover_share = target_r.get("turnover_share_pct", 0.0)
            breadth = target_r.get("breadth_pct", 0.0)

            if rs_5d >= 1.0 and ma20_breadth_pct >= 65.0 and turnover_share >= 3.0:
                sector_regime = "【強勢主流 (主升段強共振)】"
                stage = "Stage 2 (主升段)"
                tactics = "板塊全面吸金走強，均線多頭共振，回測支撐皆為優質買點"
            elif rs_5d >= 0.0 and ma20_breadth_pct >= 50.0:
                sector_regime = "【資金點火 (初升突破)】"
                stage = "Stage 1 (初升期)"
                tactics = "買氣聚集放量突破，跟隨族群領頭羊順勢操作"
            elif avg_pct > 0.0 and (breadth < 45.0 or ma20_breadth_pct < 45.0):
                sector_regime = "【高檔分歧 (內部結構分化)】"
                stage = "Stage 3 (分歧期)"
                tactics = "[WARN] 族群內部結構嚴重分化，僅少數個股拉抬，切忌盲目追高"
            elif rs_5d < -1.0 or ma20_breadth_pct < 35.0:
                sector_regime = "【弱勢修正 (退潮沉澱)】"
                stage = "Stage 4 (修正期)"
                tactics = "板塊資金失血整理，非市場重心，建議觀望或僅作跌深短打"
            else:
                sector_regime = "【多空均衡 (橫盤換手)】"
                stage = "橫盤整理"
                tactics = "多空勢均力敵，等待放量突破表態"

            target_r["sector_regime"] = sector_regime
            target_r["stage"] = stage
            target_r["tactics"] = tactics

            # 個股在族群內的戰略角色判定
            if target_code:
                target_stock = next((s for s in detail_stocks if s["code"] == target_code), None)
                stock_role = "【成分股】"
                role_desc = ""
                alpha_vs_sec = 0.0
                if target_stock:
                    t_pct = target_stock["pct"]
                    t_val = target_stock["val"]
                    tot_val = sum(s["val"] for s in detail_stocks) or 1.0
                    alpha_vs_sec = round(t_pct - avg_pct, 2)
                    
                    sorted_by_val = sorted(detail_stocks, key=lambda x: x["val"], reverse=True)
                    is_pillar = (sorted_by_val and sorted_by_val[0]["code"] == target_code) or (t_val >= tot_val * 0.35 and tot_val > 0)
                    is_leader = (sorted_by_pct and sorted_by_pct[0]["code"] == target_code and t_pct >= 2.0)
                    is_laggard = (t_pct >= avg_pct and target_stock.get("ret5", 0) < sec_5d_ret)
                    is_drag = (avg_pct >= 0.8 and (t_pct < 0 or t_pct < avg_pct - 2.0))

                    if is_leader:
                        stock_role = "【族群領頭羊 (Sector Leader)】"
                        role_desc = f"今日大漲 {t_pct:+.1f}% 冠絕全族群，具備動態定錨領先指標意義"
                    elif is_pillar:
                        val_share = round((t_val / tot_val) * 100.0, 1)
                        stock_role = "【中軍核心權重 (Core Pillar)】"
                        role_desc = f"成交額佔全族群 {val_share}%，為法人大資金重鎮，決定族群趨勢基調"
                    elif is_drag:
                        stock_role = "【族群拖累者 (Sector Drag)】"
                        role_desc = f"族群均漲 {avg_pct:+.1f}%，該股逆勢走弱 ({t_pct:+.1f}%)，提防特定賣壓或個股隱憂"
                    elif is_laggard:
                        stock_role = "【低檔落後補漲 (Laggard Catch-up)】"
                        role_desc = f"前期漲幅落後，今日補漲噴出 ({t_pct:+.1f}%)，留意族群高檔輪動節奏"
                    elif t_pct >= avg_pct:
                        stock_role = "【強勢同步推進 (Inline Leader)】"
                        role_desc = f"緊扣族群多頭節奏同步推進，結構穩健"
                    else:
                        stock_role = "【區間跟隨整理 (Follower)】"
                        role_desc = f"漲跌幅走勢貼合族群 ({t_pct:+.1f}% vs {avg_pct:+.1f}%)，等待放量突破"

                target_r["stock_role"] = stock_role
                target_r["role_desc"] = role_desc
                target_r["alpha_vs_sec"] = alpha_vs_sec

                # 深入診斷：板塊全面失血 vs 族群內部分流 (Intra-Sector Capital Rotation & Diversion)
                leader_s = target_r.get("leader")
                diff_leader = round(t_pct - (leader_s["pct"] if leader_s else t_pct), 2)
                target_r["diff_vs_leader"] = diff_leader

                if leader_s and leader_s["pct"] >= 3.5 and diff_leader <= -3.5:
                    target_r["intra_flow_diagnosis"] = f"[WARN] 族群內部分流抽血：板塊非全面失血，資金高度聚集於領頭羊 [{leader_s['name']} ({leader_s['pct']:+.1f}%)]，本標的落後 {abs(diff_leader):.1f}pp，處於族群內部被抽血狀態"
                    target_r["is_intra_divergence"] = True
                elif rs_5d < -2.0:
                    target_r["intra_flow_diagnosis"] = "板塊全面退潮沉澱，資金集體失血觀望"
                    target_r["is_intra_divergence"] = False
                else:
                    target_r["intra_flow_diagnosis"] = "族群內部資金流動常態，個股走勢緊扣板塊中樞"
                    target_r["is_intra_divergence"] = False

            target_r["stocks"] = detail_stocks

        return target_r

    def detect_index_squeeze_divergence(self, tsmc_pct: float = None, breadth_pct: float = None, target_date: str = None) -> dict:
        """
        「拉積盤」掩護出貨防護機制 (Index Squeeze Shield)
        台積電/權值股獨強大漲，而市場漲跌家數或族群多頭擴散度大幅低落時，
        觸發結構背離警報，防範追高。
        """
        if tsmc_pct is None:
            tsmc_prof = self.get_stock_profile("2330")
            tsmc_pct = float(tsmc_prof.get("pct", 0.0))

        if breadth_pct is None:
            rankings = self.rank_sectors()
            if rankings:
                breadth_pct = sum(r.get("breadth_pct", 50.0) for r in rankings) / len(rankings)
            else:
                breadth_pct = None

        if breadth_pct is None:
            return {
                "is_squeeze": False,
                "squeeze_level": "DATA_UNAVAILABLE",
                "penalty_multiplier": 1.0,
                "tsmc_pct": tsmc_pct,
                "breadth_pct": None,
                "warning_msg": "[資訊不足] 無法取得板塊擴散度，拉積盤模型標記為 DATA_UNAVAILABLE"
            }

        if tsmc_pct >= 3.0 and breadth_pct <= 30.0:
            is_squeeze = True
            squeeze_level = 'EXTREME_SQUEEZE'
            penalty_multiplier = 0.50
            warning_msg = f"[警報] 極端假拉積掩護出貨警報 (台積電 {tsmc_pct:+.2f}% 獨強 ｜ 全市場多頭擴散度僅 {breadth_pct:.1f}% <= 30%)"
        elif tsmc_pct >= 1.5 and breadth_pct < 40.0:
            is_squeeze = True
            squeeze_level = 'MODERATE_SQUEEZE'
            penalty_multiplier = 0.75
            warning_msg = f"[注意] 拉積盤掩護出貨背離警戒 (台積電 {tsmc_pct:+.2f}% 獨強 ｜ 全市場多頭擴散度僅 {breadth_pct:.1f}% < 40%)"
        else:
            is_squeeze = False
            squeeze_level = 'NORMAL'
            penalty_multiplier = 1.0
            warning_msg = ""

        return {
            "is_squeeze": is_squeeze,
            "squeeze_level": squeeze_level,
            "penalty_multiplier": penalty_multiplier,
            "tsmc_pct": tsmc_pct,
            "breadth_pct": round(breadth_pct, 1),
            "warning_msg": warning_msg
        }

def detect_index_squeeze_divergence(tsmc_pct: float = None, breadth_pct: float = None, target_date: str = None) -> dict:
    """模組級捷徑函式：調用 SectorEngine 檢測拉積盤背離"""
    return SectorEngine().detect_index_squeeze_divergence(tsmc_pct=tsmc_pct, breadth_pct=breadth_pct, target_date=target_date)

if __name__ == "__main__":
    eng = SectorEngine()
    print("Sectors loaded:", len(eng.rank_sectors()))
