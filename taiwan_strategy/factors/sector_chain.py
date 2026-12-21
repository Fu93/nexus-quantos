"""
台股產業鏈因子 (Sector Chain Factors)
=====================================
v5.0 長期天花板：捕捉產業鏈輪動效應，提升選股 Alpha。

支援產業鏈：
    1. 半導體鏈 — IC 設計、晶圓代工、封測、設備、材料
    2. AI 伺服器鏈 — GPU、散熱、電源、機殼、PCB、組裝
    3. 蘋果供應鏈 — 組裝、零組件、光學
    4. 電動車鏈 — 車用晶片、電池、充電、零件
    5. 綠能鏈 — 太陽能、風電、儲能
    6. 生技鏈 — 新藥、醫材、CRO

因子計算：
    - chain_momentum: 產業鏈整體動量（成分股加權平均）
    - chain_rank: 個股在產業鏈中的相對強度排名
    - chain_breadth: 產業鏈廣度（上漲家數比例）
    - chain_trend: 產業鏈趨勢（連續 N 日均量大於均值）
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple
from collections import defaultdict
import numpy as np
import pandas as pd
from pathlib import Path


# === 產業鏈評分與領頭羊參數 ===
CHAIN_IN_CHAIN_BONUS: float = 5.0
CHAIN_LEADER_BONUS: float = 5.0
CHAIN_LEADER_PERCENTILE_THRESHOLD: float = 0.70  # 前 30% 強勢領頭羊 (rank >= 0.70)
DEFAULT_LOOKBACK_DAYS: int = 20

# === 產業鏈定義 ===
SECTOR_CHAINS: Dict[str, Dict] = {
    "semiconductor": {
        "name": "半導體鏈",
        "sub_chains": {
            "ic_design": {
                "name": "IC 設計",
                "stocks": {
                    "2330": "台積電", "2379": "瑞昱", "2454": "聯發科",
                    "3034": "聯詠", "3264": "海德威", "3529": "力旺",
                    "3545": "敦泰", "3661": "世芯-KY", "4919": "新唐",
                    "5269": "祥碩", "6415": "矽力-KY", "6669": "至邦",
                },
            },
            "foundry": {
                "name": "晶圓代工",
                "stocks": {
                    "2330": "台積電", "2308": "台達電", "2337": "旺宏",
                    "2344": "華邦電", "2363": "友順", "5285": "界霖",
                },
            },
            "packaging": {
                "name": "封測",
                "stocks": {
                    "2325": "矽品", "2311": "日月光投控", "6271": "同欣電",
                    "3702": "大聯大", "8086": "宏捷科", "4958": "致新",
                },
            },
            "equipment": {
                "name": "設備",
                "stocks": {
                    "3583": "辛耘", "3681": "群創", "4564": "應華",
                    "4733": "上緯", "5347": "世界", "6426": "統新",
                },
            },
            "materials": {
                "name": "材料",
                "stocks": {
                    "3517": "嘉晶", "4130": "勝一", "4303": "亞矽",
                    "5488": "松普", "6182": "合晶", "6488": "環球晶",
                },
            },
        },
    },
    "ai_server": {
        "name": "AI 伺服器鏈",
        "sub_chains": {
            "gpu": {
                "name": "GPU/AI 晶片",
                "stocks": {
                    "2330": "台積電", "2454": "聯發科", "3661": "世芯-KY",
                    "5269": "祥碩", "4919": "新唐",
                },
            },
            "cooling": {
                "name": "散熱",
                "stocks": {
                    "3017": "奇鋐", "3231": "緯創", "3324": "雙鴻",
                    "3551": "世禾", "3653": "健策", "6780": "至盈",
                },
            },
            "power": {
                "name": "電源",
                "stocks": {
                    "2308": "台達電", "2391": "合晶", "2880": "茂矽",
                    "6180": "威力", "6412": "群電", "8110": "華倫",
                },
            },
            "chassis": {
                "name": "機殼/PCB",
                "stocks": {
                    "2382": "廣達", "2354": "鴻準", "3017": "奇鋐",
                    "3044": "健鼎", "6271": "同欣電",
                },
            },
            "assembly": {
                "name": "組裝",
                "stocks": {
                    "2354": "鴻準", "2382": "廣達", "2356": "英業達",
                    "2357": "華碩", "3231": "緯創", "2395": "研華",
                },
            },
        },
    },
    "apple_chain": {
        "name": "蘋果供應鏈",
        "sub_chains": {
            "assembly": {
                "name": "組裝",
                "stocks": {
                    "2354": "鴻準", "2382": "廣達", "2356": "英業達",
                    "2357": "華碩", "3231": "緯創",
                },
            },
            "components": {
                "name": "零組件",
                "stocks": {
                    "2308": "台達電", "2380": "虹光", "2409": "友達",
                    "2454": "聯發科", "3008": "大立光",
                },
            },
            "optics": {
                "name": "光學",
                "stocks": {
                    "3008": "大立光", "3380": "今國光", "3406": "玉晶光",
                    "5225": "東科-KY",
                },
            },
        },
    },
    "ev_chain": {
        "name": "電動車鏈",
        "sub_chains": {
            "chips": {
                "name": "車用晶片",
                "stocks": {
                    "2330": "台積電", "2454": "聯發科", "4919": "新唐",
                    "5269": "祥碩", "6488": "環球晶",
                },
            },
            "battery": {
                "name": "電池",
                "stocks": {
                    "4733": "上緯", "6182": "合晶", "4919": "新唐",
                    "5488": "松普",
                },
            },
            "parts": {
                "name": "零件",
                "stocks": {
                    "2308": "台達電", "2354": "鴻準", "2382": "廣達",
                    "3231": "緯創", "3481": "群創",
                },
            },
        },
    },
    "green_energy": {
        "name": "綠能鏈",
        "sub_chains": {
            "solar": {
                "name": "太陽能",
                "stocks": {
                    "3514": "昱晶", "3515": "華擎", "3576": "聯合再生",
                    "6191": "精成科技", "7536": "大友創投",
                },
            },
            "wind": {
                "name": "風電",
                "stocks": {
                    "8466": "美律", "6412": "群電",
                },
            },
            "storage": {
                "name": "儲能",
                "stocks": {
                    "2308": "台達電", "6412": "群電",
                },
            },
        },
    },
    "biotech": {
        "name": "生技鏈",
        "sub_chains": {
            "drug": {
                "name": "新藥",
                "stocks": {
                    "4104": "佳醫", "4105": "杏國", "4107": "藥華藥",
                    "4108": "藥明康德", "4128": "中天",
                },
            },
            "device": {
                "name": "醫材",
                "stocks": {
                    "4104": "佳醫", "4128": "中天", "5289": "合勤控",
                },
            },
        },
    },
}


@dataclass
class ChainFactor:
    """產業鏈因子結果"""
    chain_id: str = ""
    chain_name: str = ""
    sub_chain_id: str = ""
    sub_chain_name: str = ""
    in_chain: bool = False
    chain_momentum: float = 0.0
    chain_rank: float = 0.5
    chain_breadth: float = 0.5
    chain_trend: int = 0
    stock_momentum: float = 0.0
    relative_strength: float = 0.0


def _build_stock_to_chain_map() -> Dict[str, List[Tuple[str, str, str, str]]]:
    """建立 股票代碼 → [(chain_id, chain_name, sub_chain_id, sub_chain_name)] 映射"""
    mapping: Dict[str, List[Tuple[str, str, str, str]]] = defaultdict(list)
    for chain_id, chain_data in SECTOR_CHAINS.items():
        chain_name = chain_data["name"]
        for sub_id, sub_data in chain_data["sub_chains"].items():
            sub_name = sub_data["name"]
            for stock_id in sub_data["stocks"]:
                mapping[stock_id].append((chain_id, chain_name, sub_id, sub_name))
    return dict(mapping)


_STOCK_CHAIN_MAP = _build_stock_to_chain_map()


def get_stock_chains(stock_id: str) -> List[Tuple[str, str, str, str]]:
    """取得個股所屬的產業鏈清單"""
    return _STOCK_CHAIN_MAP.get(str(stock_id).strip(), [])


def get_chain_stocks(chain_id: str, sub_chain_id: Optional[str] = None) -> List[str]:
    """取得產業鏈（或子鏈）的成分股清單"""
    chain = SECTOR_CHAINS.get(chain_id)
    if chain is None:
        return []
    if sub_chain_id:
        sub = chain["sub_chains"].get(sub_chain_id)
        return list(sub["stocks"].keys()) if sub else []
    result: List[str] = []
    for sub in chain["sub_chains"].values():
        result.extend(sub["stocks"].keys())
    return list(set(result))


def _calc_momentum(prices: pd.Series, period: int = 20) -> float:
    """計算 N 日動量"""
    if len(prices) < period + 1:
        return 0.0
    return float((prices.iloc[-1] / prices.iloc[-period - 1] - 1) * 100)


def _calc_trend(volumes: pd.Series, period: int = 5) -> int:
    """計算量能趨勢（連續 N 日量大於均量的天數）"""
    if len(volumes) < period * 2:
        return 0
    avg_vol = volumes.rolling(period).mean()
    recent = volumes.iloc[-period:]
    recent_avg = avg_vol.iloc[-period:]
    count = int((recent > recent_avg).sum())
    return count


def _load_close_series_until(csv_path, lookback: int, as_of_date: Optional[str]):
    """讀取個股 CSV 的收盤/成交量, 並截斷到 as_of_date (含)。

    2026-09-30 新增: 這是防止產業鏈因子偷看未來的關鍵。

    舊碼直接 `pd.read_csv(cpath)` 取整份檔案, 而 `_calc_momentum` 用
    `prices.iloc[-1]` = 檔案最後一列 = **回測執行當日**的收盤價。
    結果是 2024 年的訊號被 2026 年的產業鏈排名決定。
    """
    frame = pd.read_csv(csv_path)
    if "date" in frame.columns and as_of_date:
        # date 欄可能是字串或 datetime, 統一轉字串比較避免型別不符
        dates = frame["date"].astype(str).str.slice(0, 10)
        frame = frame[dates <= str(as_of_date)[:10]]
    if len(frame) < lookback + 1:
        return None, None
    return frame["close"], frame.get("volume",
                                    frame.get("Trading_Volume", pd.Series()))


def calc_chain_factors(
    stock_id: str,
    price_cache_dir: str = "price_cache",
    lookback: int = 20,
    as_of_date: Optional[str] = None,
) -> ChainFactor:
    """
    計算個股的產業鏈因子。

    Args:
        stock_id: 股票代碼
        price_cache_dir: 價格快取目錄
        lookback: 動量計算回溯天數
        as_of_date: 基準日 (YYYY-MM-DD)。**回測時必須傳入** ——
            未傳入時會使用價格檔的最後一列 (通常是「今天」),
            在回測中這代表偷看未來價格。

    Returns:
        ChainFactor 物件
    """
    sid = str(stock_id).strip()
    chains = get_stock_chains(sid)

    if not chains:
        return ChainFactor(in_chain=False)

    chain_id, chain_name, sub_id, sub_name = chains[0]
    result = ChainFactor(
        chain_id=chain_id,
        chain_name=chain_name,
        sub_chain_id=sub_id,
        sub_chain_name=sub_name,
        in_chain=True,
    )

    cache_dir = Path(price_cache_dir)

    # --- 載入個股價格 ---
    stock_path = cache_dir / f"{sid}.csv"
    if not stock_path.exists():
        # 2026-09-30: 舊碼此處直接 return result, 而 result.chain_rank 的預設值
        # 是 0.5 (見 ChainFactor 定義)。呼叫端 facade.py:359-360 判斷
        # `0.5 > 0 and 0.5 <= 3` 為 True -> **每檔固定 +5 分**。
        # 同一參數在「價格檔存在」與「不存在」兩種情況下分別代表
        # 「真實排名」與「假值 5 分」, 且都不隨 as_of_date 變化。
        # 修正: 價格檔缺失時明確標記, 讓呼叫端知道這是無效因子而非真實中位數。
        result.chain_rank = 0.0
        result.stock_momentum = 0.0
        return result
    try:
        stock_close, stock_vol = _load_close_series_until(
            stock_path, lookback, as_of_date)
        if stock_close is None:
            result.chain_rank = 0.0
            result.stock_momentum = 0.0
            return result
    except Exception:
        result.chain_rank = 0.0
        result.stock_momentum = 0.0
        return result

    result.stock_momentum = _calc_momentum(stock_close, lookback)

    # --- 計算產業鏈整體動量 ---
    chain_stocks = get_chain_stocks(chain_id)
    momentums: List[float] = []
    up_count = 0
    total_count = 0
    trends: List[int] = []

    for csid in chain_stocks:
        cpath = cache_dir / f"{csid}.csv"
        if not cpath.exists():
            continue
        try:
            c_close, c_vol = _load_close_series_until(cpath, lookback, as_of_date)
            if c_close is None:
                continue

            m = _calc_momentum(c_close, lookback)
            momentums.append(m)

            # 廣度
            total_count += 1
            if m > 0:
                up_count += 1

            # 量能趨勢
            if len(c_vol) >= lookback:
                trends.append(_calc_trend(c_vol))
        except Exception:
            continue

    if momentums:
        result.chain_momentum = float(np.mean(momentums))
        result.chain_breadth = up_count / total_count if total_count > 0 else 0.5
        result.chain_trend = int(np.median(trends)) if trends else 0

        # 相對強度排名
        stock_rank = sum(1 for m in momentums if m <= result.stock_momentum)
        result.chain_rank = stock_rank / len(momentums)
        result.relative_strength = result.stock_momentum - result.chain_momentum

    return result


def get_top_chains(
    price_cache_dir: str = "price_cache",
    top_n: int = 3,
    as_of_date: Optional[str] = None,
) -> List[Dict]:
    """
    取得當前最強產業鏈排名。

    Returns:
        排序後的產業鏈摘要清單
    """
    chain_summaries: List[Dict] = []

    for chain_id, chain_data in SECTOR_CHAINS.items():
        chain_stocks = get_chain_stocks_with_cache(chain_id, price_cache_dir)
        if not chain_stocks:
            continue

        momentums: List[float] = []
        cache_dir = Path(price_cache_dir)
        up_count = 0
        total = 0

        for sid in chain_stocks:
            path = cache_dir / f"{sid}.csv"
            if not path.exists():
                continue
            try:
                closes, _ = _load_close_series_until(path, 20, as_of_date)
                if closes is None:
                    continue
                m = _calc_momentum(closes, 20)
                momentums.append(m)
                total += 1
                if m > 0:
                    up_count += 1
            except Exception:
                continue

        if momentums:
            chain_summaries.append({
                "chain_id": chain_id,
                "chain_name": chain_data["name"],
                "avg_momentum": round(float(np.mean(momentums)), 2),
                "breadth": round(up_count / total * 100, 1) if total > 0 else 0,
                "stock_count": len(momentums),
                "top_stocks": _get_top_stocks_in_chain(chain_id, price_cache_dir, 3, as_of_date=as_of_date),
            })

    chain_summaries.sort(key=lambda x: x["avg_momentum"], reverse=True)
    return chain_summaries[:top_n]


def get_chain_stocks_with_cache(chain_id: str, price_cache_dir: str = "price_cache") -> List[str]:
    """取得產業鏈中有價格快取的股票清單"""
    all_stocks = get_chain_stocks(chain_id)
    cache_dir = Path(price_cache_dir)
    return [s for s in all_stocks if (cache_dir / f"{s}.csv").exists()]


def _get_top_stocks_in_chain(
    chain_id: str,
    price_cache_dir: str,
    n: int = 3,
    as_of_date: Optional[str] = None,
) -> List[Dict]:
    """取得產業鏈中動量最強的個股"""
    stocks = get_chain_stocks(chain_id)
    cache_dir = Path(price_cache_dir)
    results: List[Dict] = []

    for sid in stocks:
        path = cache_dir / f"{sid}.csv"
        if not path.exists():
            continue
        try:
            closes, _ = _load_close_series_until(path, 20, as_of_date)
            if closes is None:
                continue
            m = _calc_momentum(closes, 20)
            name = SECTOR_CHAINS[chain_id]["sub_chains"]
            stock_name = ""
            for sub in name.values():
                if sid in sub["stocks"]:
                    stock_name = sub["stocks"][sid]
                    break
            results.append({"stock_id": sid, "name": stock_name, "momentum": round(m, 2)})
        except Exception:
            continue

    results.sort(key=lambda x: x["momentum"], reverse=True)
    return results[:n]
