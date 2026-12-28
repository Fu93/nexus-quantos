# -*- coding: utf-8 -*-
"""Sector membership, declared supply-chain relationships and dated quote aggregates."""

import json
import logging
import math
import os
from datetime import date
from pathlib import Path
import sqlite3
from typing import Dict, Any, List, Optional

from core.db_helper import db_session
from core.paths import DATA_DIR
from core.securities_master import SecuritiesMaster
from core import sector_sessions
from core.twse_industries import OFFICIAL_SECTOR_NAMES

logger = logging.getLogger(__name__)

TREE_PATH = os.path.join(DATA_DIR, "sector_tree.json")
CHAIN_PATH = os.path.join(DATA_DIR, "stock_supply_chain.json")
UNIVERSE_PATH = os.path.join(DATA_DIR, "universe_100.json")
OFFICIAL_SECTOR_PATH = os.path.join(DATA_DIR, "stock_official_sectors.json")


def _code(value):
    return str(value or "").strip().upper().removesuffix(".TWO").removesuffix(".TW")


def _day(value):
    try:
        day = str(value)[:10]
        return date.fromisoformat(day).isoformat() if len(day) == 10 else None
    except ValueError:
        return None


def _num(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _json(path, default=None):
    try:
        with Path(path).open(encoding="utf-8") as src:
            return json.load(src)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        logger.warning("SECTOR_FILE_UNAVAILABLE file=%s reason=%s", Path(path).name, exc)
        return default


def _mapping(path):
    data = _json(path)
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _members(values):
    if not isinstance(values, (tuple, list)):
        return []
    return list(dict.fromkeys(_code(s) for s in values if isinstance(s, (str, int)) and _code(s)))


def observed_industry_breadth(profile, detail, as_of):
    """A company and its peer sample must use the same dated industry classification."""
    stamp = profile.get("classification_date")
    if not stamp or _day(stamp) != stamp:
        return None, "缺少可核對的產業分類日期，未納入評分。"
    if stamp > as_of:
        return None, "產業分類晚於分析日，未納入評分。"
    if (not detail or detail.get("date") != as_of or detail.get("scope") != "INDUSTRY"
            or not profile.get("sector_code") or detail.get("sector_code") != profile["sector_code"]
            or detail.get("classification_period") != profile.get("classification_period")):
        return None, "缺少同日可比產業樣本，未納入評分。"
    count = detail.get("ma20_samples")
    above = detail.get("ma20_above_count")
    if (type(count) is not int or count < 2 or type(above) is not int or not 0 <= above <= count
            or type(detail.get("ma20_breadth_pct")) not in (int, float)
            or detail["ma20_breadth_pct"] != round(100 * above / count, 1)):
        return None, "缺少同日可比產業樣本，未納入評分。"
    pct = detail["ma20_breadth_pct"]
    return pct, f"產業內 {count} 檔具足額日線，收盤高於 20 日均線占 {pct:.1f}%。"


class SectorEngine:
    """Read local membership and point-in-time price panels without refreshing on query."""

    def __init__(self, tree_path=None, chain_path=None, official_path=None, *, data_dir=None, as_of=None):
        self.root = Path(data_dir or DATA_DIR)
        self.as_of = _day(as_of)
        if as_of is not None and self.as_of != as_of:
            raise ValueError("INVALID_SECTOR_DATE")
        self._end = self.as_of
        self._receipted = False
        self.tree_path = tree_path or self.root / "sector_tree.json"
        self.chain_path = chain_path or self.root / "stock_supply_chain.json"
        self.official_path = official_path or self.root / "stock_official_sectors.json"
        self.sectors = _mapping(self.tree_path)
        self.supply_chains = _mapping(self.chain_path)
        self.official_sectors = self._load_official_sectors()
        self.master = SecuritiesMaster.get()
        self.names = _mapping(self.root / "name_map.json")
        self._groups = {}
        for code, row in self.official_sectors.items():
            sector = row.get("sector_code")
            if not sector:
                continue
            key = f"official_{sector}"
            group = self._groups.setdefault(key, {
                "name": row["sector_name"], "category": "產業分類", "stocks": [],
                "sector_code": sector, "source": "INDUSTRY",
            })
            group["stocks"].append(code)
        self._quotes = None
        self.quote_date = self.previous_date = None
        self.turnover_basis = None
        self._history = {}

    def _load_official_sectors(self):
        records = {}
        archive = self.root / "institutional.db"
        if archive.is_file():
            try:
                with db_session(str(archive), readonly=True) as db:
                    db.execute("BEGIN")
                    if self._end is None and db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='daily_quotes'"
                    ).fetchone():
                        self._end = _day(db.execute("SELECT MAX(date) FROM daily_quotes").fetchone()[0])
                    # Never patch missing issuers from a different vintage.
                    if self._end:
                        month = sector_sessions.industries(db, self._end)
                        if month:
                            return month
            except (OSError, sqlite3.Error, ValueError) as exc:
                logger.warning("SECTOR_ARCHIVE_UNAVAILABLE reason=%s", exc)
        db_path = self.root / "market_data.db"
        if db_path.is_file():
            try:
                with db_session(str(db_path), readonly=True) as db:
                    columns = {r[1] for r in db.execute("PRAGMA table_info(market)")}
                    if {"code", "industry"} <= columns:
                        day = ("industry_date" if "industry_date" in columns else
                               "snapshot_date" if "snapshot_date" in columns else "NULL")
                        for code, sector, as_of in db.execute(f"SELECT code, industry, {day} FROM market"):
                            key = str(sector).zfill(2)
                            if self._end and _day(as_of) and _day(as_of) > self._end:
                                continue
                            if key in OFFICIAL_SECTOR_NAMES:
                                records[_code(code)] = {
                                    "sector_code": key, "sector_name": OFFICIAL_SECTOR_NAMES[key],
                                    "classification_date": _day(as_of), "source": "MARKET_INDUSTRY",
                                }
            except (OSError, sqlite3.Error) as exc:
                logger.warning("SECTOR_MARKET_UNAVAILABLE reason=%s", exc)
        for code, item in _mapping(self.official_path).items():
            key = str(item.get("sector_code") or "").zfill(2)
            name = item.get("sector_name") or OFFICIAL_SECTOR_NAMES.get(key)
            stamp = _day(item.get("snapshot_date") or item.get("date"))
            if name and key != "00" and not (self._end and stamp and stamp > self._end):
                records[_code(code)] = {
                    **item, "sector_code": key, "sector_name": name, "source": "OFFICIAL_FILE",
                    "classification_date": stamp,
                }
        return records

    def _name(self, code):
        security = self.master.lookup(code)
        return (self.official_sectors.get(code, {}).get("name") or self.names.get(code, {}).get("name")
                or (security.name if security else None) or code)

    def get_stock_sectors(self, code: str) -> List[Dict[str, str]]:
        code = _code(code)
        results = []
        for sec_id, info in self.sectors.items():
            if code in _members(info.get("stocks")):
                results.append({"id": sec_id, "name": info.get("name") or sec_id,
                                "category": info.get("category", ""), "desc": info.get("description", "")})
        if not results and code in self.official_sectors:
            off = self.official_sectors[code]
            results.append({
                "id": f"official_{off['sector_code']}", "name": off["sector_name"],
                "category": "產業分類", "desc": "", "sector_code": off["sector_code"],
            })
        return results

    def get_stock_profile(self, code: str, *, include_peers: bool = True) -> Dict[str, Any]:
        """A classification alone does not identify products, customers or suppliers."""
        code = _code(code)
        security = self.master.lookup(code)
        official = self.official_sectors.get(code, {})
        fund = security is not None and security.kind == "ETF"
        chain = self.supply_chains.get(code, {})
        sectors = self.get_stock_sectors(code)
        sector = sectors[0] if sectors else {}
        sec_id = chain.get("sector_id") or sector.get("id") or ("ETF" if fund else "other")
        sec_name = (chain.get("sector_name") or sector.get("name") or ("ETF" if fund else None)
                    or (security.sector if security else None))
        group = self.sectors.get(sec_id) or self._groups.get(sec_id) or {}
        direct = [x for x in _members(chain.get("direct_peers")) if x != code]
        members = [x for x in _members(group.get("stocks")) if x != code]
        # Keep sector constituents separate from any explicitly supplied direct peers.
        peers = []
        if include_peers and (direct or members):
            quotes = self._get_cached_stock_stats()
            if code in quotes:
                peers = [quotes[c] for c in direct or members if c in quotes]
                peers.sort(key=lambda r: (-(r.get("trade_val") or 0), r["code"]))
                peers = peers[:5]
        return {
            **chain, "code": code, "name": chain.get("name") or self._name(code),
            "symbol": code + (official.get("board") or (security.board if security else "")),
            "sector_id": sec_id, "sector_name": sec_name, "sector_code": official.get("sector_code", ""),
            "official_sector_name": official.get("sector_name"),
            "classification_date": official.get("classification_date"),
            "classification_period": official.get("classification_period"),
            "classification_exported": official.get("classification_exported"),
            "classification_source": ("CHAIN_FILE" if chain else "SECTOR_TREE" if sec_id in self.sectors else
                                      official.get("source") or ("SECURITY_MASTER" if sec_name else None)),
            "category": chain.get("category") or sector.get("category") or "",
            "tier": chain.get("tier") or None, "node_detail": chain.get("node_detail") or None,
            "supply_chain_chain": chain.get("supply_chain_chain") or None,
            "thematic_tags": chain.get("thematic_tags") if isinstance(chain.get("thematic_tags"), list) else [],
            "direct_peers": direct, "peers_matrix": peers, "peer_basis": "DECLARED" if direct else "SECTOR",
            "peer_date": self.quote_date if peers else None,
            "peer_previous_date": self.previous_date if peers else None,
            "peer_candidates": len(direct or members),
        }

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

        code = _code(code)
        # 取得官方產業代碼
        off = self.official_sectors.get(code, {})
        sector_code = off.get('sector_code', '')
        sector_name = off.get('sector_name', '一般產業')

        stock_name = stock_name or self._name(code)
        is_ky = (stock_name or '').upper().endswith('-KY') or str(code).endswith('KY')
        if is_ky:
            country_risk_prem = 0.015   # KY 股建議加 1.5% ke
            reasons.append('KY 類別的模型折現率情境加計 1.5 個百分點，未推估營業地區')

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

    def _legacy_quotes(self, db):
        history = {}
        expected = sector_sessions.window(self._end)
        observed = set()
        for code, day, px, vol in db.execute(
            "SELECT code,date,close,volume FROM daily_quotes WHERE date BETWEEN ? AND ?",
            (expected[-1], self._end)
        ):
            close, volume = _num(px), _num(vol)
            if (day in expected and close and close > 0 and volume and volume > 0
                    and math.isfinite(close * volume)):
                observed.add(day)
                history.setdefault(_code(code), {})[day] = close, volume
        days = []
        for day in expected:
            if day not in observed:
                break
            days.append(day)
        return days, history

    def _get_cached_stock_stats(self) -> Dict[str, Dict[str, Any]]:
        """Use one cross-section, with a common preceding session for returns.

        Full exchange reports supply amounts and a dated benchmark. Older
        offline datasets may only support a labelled close × shares estimate.
        """
        if self._quotes is not None:
            return self._quotes
        quotes = {}
        path = self.root / "institutional.db"
        history, details, days = {}, {}, []
        if path.is_file():
            try:
                with db_session(str(path), readonly=True) as db:
                    db.execute("BEGIN")
                    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    self._receipted = "daily_quote_sessions" in tables
                    if self._receipted and self._end:
                        days, history, details = sector_sessions.read_panel(db, self._end)
                    elif "daily_quotes" in tables and self._end:
                        days, history = self._legacy_quotes(db)
            except (OSError, sqlite3.Error, ValueError) as exc:
                logger.warning("SECTOR_QUOTES_UNAVAILABLE reason=%s", exc)
        if days:
            self.quote_date = days[0]
            self.previous_date = days[1] if len(days) >= 2 else None
            self.turnover_basis = "REPORTED_TURNOVER" if self._receipted else "CLOSE_TIMES_SHARES"
            self._history = history
            self._days = days
            for code, rows in history.items():
                if days[0] not in rows or code in ("TWII", "^TWII"):
                    continue
                close, volume = rows[days[0]]
                previous = rows.get(self.previous_date)
                amount, name, board = details.get(code, (None, None, None))
                expected_board = self.official_sectors.get(code, {}).get("board")
                if expected_board and board and expected_board != board:
                    continue
                quotes[code] = {
                    "code": code, "name": name or self._name(code), "date": self.quote_date,
                    "close": close, "trade_val": amount if self._receipted else close * volume,
                    "pct": round(100 * (close / previous[0] - 1), 4) if previous else None,
                }
        if not quotes and not self._receipted:
            data = _json(self.root / "universe.json", {})
            day = _day(data.get("date") or data.get("as_of") or data.get("snapshot_date")) if isinstance(data, dict) else None
            records = data if isinstance(data, list) else []
            if isinstance(data, dict):
                records = [r for k in ("core", "satellite") if isinstance(data.get(k), list) for r in data[k]]
            for row in records:
                if not isinstance(row, dict):
                    continue
                code = _code(row.get("code"))
                close, change, value = (_num(row.get(k)) for k in ("close", "change", "trade_value"))
                stamp = _day(row.get("date") or row.get("snapshot_date") or day)
                if not code or not close or close < 0 or not stamp or (self.as_of and stamp != self.as_of):
                    continue
                if not quotes or stamp > self.quote_date:
                    quotes.clear()
                    self.previous_date = None
                    self.quote_date = stamp
                if stamp == self.quote_date:
                    quotes[code] = {
                        "code": code, "date": stamp, "name": row.get("name") or self._name(code),
                        "close": close, "trade_val": value if value and value > 0 else None,
                        "pct": round(change / (close - change) * 100, 4)
                        if change is not None and close > change else None,
                    }
            if quotes:
                self.turnover_basis = "REPORTED_TURNOVER"
        self._quotes = quotes
        return quotes

    def rank_sectors(self) -> List[Dict[str, Any]]:
        """Rank by turnover across unique covered members of the selected universe."""
        quotes = self._get_cached_stock_stats()
        groups = self.sectors or self._groups
        membership = {k: _members(info.get("stocks")) for k, info in groups.items()}
        covered = {c for codes in membership.values() for c in codes if c in quotes}
        denominator = math.fsum(quotes[c]["trade_val"] or 0 for c in covered)
        rankings = []
        for group_id, codes in membership.items():
            info = groups[group_id]
            rows = [quotes[code] for code in codes if code in quotes]
            if not rows:
                continue
            rows.sort(key=lambda row: (-(row["trade_val"] or 0), row["code"]))
            comparable = [row for row in rows if row["pct"] is not None]
            n = len(comparable)
            values = [r["trade_val"] for r in rows if r["trade_val"] is not None]
            total = math.fsum(values) if values else None
            share = 100 * total / denominator if total and denominator else None
            avg = math.fsum(r["pct"] for r in comparable) / n if n else None
            breadth = 100 * sum(r["pct"] > 0 for r in comparable) / n if n else None
            sample = self.official_sectors.get(rows[0]["code"], {}) if not self.sectors else {}
            rankings.append({
                "classification_period": sample.get("classification_period"),
                "classification_source": sample.get("source"),
                "id": group_id, "name": info.get("name") or group_id,
                "category": info.get("category", ""), "description": info.get("description", ""),
                "sector_code": info.get("sector_code"), "date": self.quote_date,
                "previous_date": self.previous_date, "basis": self.turnover_basis,
                "scope": "THEMES" if self.sectors else "INDUSTRY",
                "covered_universe_count": len(covered), "members": len(codes),
                "observed": len(rows), "return_samples": n, "turnover_samples": len(values),
                "avg_pct": round(avg, 2) if avg is not None else None,
                "breadth_pct": round(breadth, 1) if breadth is not None else None,
                "total_val_億": round(total / 1e8, 2) if total else None,
                "turnover_share_pct": round(share, 4) if share is not None else None,
                "turnover_twd": total, "turnover_level": None,
                "leader": max(comparable, key=lambda s: s["pct"]) if n >= 2 else None,
                "laggard": min(comparable, key=lambda s: s["pct"]) if n >= 2 else None,
                "stocks": rows,
            })
        rankings.sort(key=lambda s: (-(s["turnover_twd"] or 0), s["id"]))
        for rank, row in enumerate(rankings, 1):
            row["rank"] = rank if row["turnover_twd"] else None
            row["total_sectors"] = len(rankings)
        return rankings

    def analyze_sector(self, query: str) -> Optional[Dict[str, Any]]:
        """Return dated observations for a sector or one of its constituents."""
        query = str(query or "").strip()
        if not query:
            return None
        code = _code(query)
        memberships = self.get_stock_sectors(code)
        key = memberships[0]["id"] if memberships else query
        rankings = self.rank_sectors()
        match = next((row for row in rankings if key in (row["id"], row["name"])), None)
        if not match and not code.isdigit():
            matches = [row for row in rankings if query.casefold() in row["name"].casefold()]
            match = matches[0] if len(matches) == 1 else None
        if match is None:
            return None
        days = getattr(self, "_days", [])
        benchmark = self._history.get("^TWII") or self._history.get("TWII") or {}
        for period in (5, 20):
            key = f"rs_{period}d"
            match[key] = None
            match[key + "_samples"] = 0
            if len(days) <= period or not all(d in benchmark for d in days[:period + 1]):
                continue
            returns = [r["close"] / self._history[r["code"]][days[period]][0] - 1 for r in match["stocks"]
                       if all(d in self._history.get(r["code"], {}) for d in days[:period + 1])]
            if returns:
                index_return = benchmark[days[0]][0] / benchmark[days[period]][0] - 1
                match[key] = round((math.fsum(returns) / len(returns) - index_return) * 100, 3)
                match[key + "_samples"] = len(returns)
        above = []
        for row in match["stocks"]:
            data = self._history.get(row["code"], {})
            if len(days) >= 20 and all(day in data for day in days[:20]):
                above.append(row["close"] > math.fsum(data[d][0] for d in days[:20]) / 20)
        match["ma20_samples"] = len(above)
        match["ma20_above_count"] = sum(above) if above else None
        match["ma20_breadth_pct"] = round(100 * sum(above) / len(above), 1) if above else None
        stock = next((r for r in match["stocks"] if r["code"] == code), None)
        if stock and stock["pct"] is not None and match["leader"]:
            match["alpha_vs_sec"] = round(stock["pct"] - match["avg_pct"], 2)
            match["diff_vs_leader"] = round(stock["pct"] - match["leader"]["pct"], 2)
        return match

    def detect_index_squeeze_divergence(self, tsmc_pct=None, breadth_pct=None, target_date=None) -> dict:
        """Compare a single return to a cross-section of distinct stocks on one date."""
        if tsmc_pct is None or breadth_pct is None:
            quotes = self._get_cached_stock_stats()
            if not target_date or self.quote_date == target_date:
                if tsmc_pct is None:
                    tsmc_pct = quotes.get("2330", {}).get("pct")
                if breadth_pct is None:
                    observations = [row["pct"] for c, row in quotes.items()
                                    if c in self.official_sectors and row["pct"] is not None]
                    if len(observations) > 1:
                        breadth_pct = 100 * sum(v > 0 for v in observations) / len(observations)
        ret, breadth = _num(tsmc_pct), _num(breadth_pct)
        if ret is None or breadth is None or not 0 <= breadth <= 100:
            level, multiplier, warning = "DATA_UNAVAILABLE", 1., "缺少同日台積電報酬或上漲家數占比"
        elif ret >= 3 and breadth <= 30:
            level, multiplier, warning = "EXTREME_SQUEEZE", .5, "台積電漲幅達 3%，上漲占比不超過 30%"
        elif ret >= 1.5 and breadth < 40:
            level, multiplier, warning = "MODERATE_SQUEEZE", .75, "台積電漲幅達 1.5%，上漲占比低於 40%"
        else:
            level, multiplier, warning = "NORMAL", 1., ""
        return {"is_squeeze": level.endswith("_SQUEEZE"), "squeeze_level": level,
                "penalty_multiplier": multiplier, "tsmc_pct": ret, "breadth_pct": breadth, "warning_msg": warning}


def detect_index_squeeze_divergence(tsmc_pct: float = None, breadth_pct: float = None, target_date: str = None) -> dict:
    """模組級捷徑函式：調用 SectorEngine 檢測拉積盤背離"""
    return SectorEngine().detect_index_squeeze_divergence(tsmc_pct=tsmc_pct, breadth_pct=breadth_pct, target_date=target_date)

if __name__ == "__main__":
    eng = SectorEngine()
    print("Sectors loaded:", len(eng.rank_sectors()))
