"""
爬蟲基底模組 (Base Crawler)
============================
提供所有爬蟲共用的 HTTP 請求、限流、重試、回應驗證與 HTML 解析功能。

核心功能：
1. User-Agent 輪替 — 模擬真實瀏覽器行為，降低被ban風險
2. 速率限制 — 預設 0.5 秒間隔，避免短時間大量請求
3. 指數退避重試 — 預設 3 次重試，失敗間隔倍數增長
4. 回應驗證 — 檢查 HTTP status code 與內容長度
5. HTML 解析輔助 — 封裝 BeautifulSoup 常用操作

設計原則：
- 所有網路請求均經過 get()/post() 統一入口
- 任何例外都會被捕獲並記錄，呼叫端收到 None 或空 DataFrame
- 與 strategy_v4_5.py 的 MIN_REQUEST_INTERVAL / MAX_RETRIES 一致
"""

import os
import time
import random
import logging
from typing import Optional, Dict, Any, List
from dataclasses import dataclass, field

import requests
from requests.exceptions import RequestException, Timeout, ConnectionError

try:
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover — requirements.txt 已包含 beautifulsoup4
    BeautifulSoup = None


# ====================== 常數設定 ======================
#: 每次請求最小間隔（秒），與 data_loader.MIN_REQUEST_INTERVAL 一致
MIN_REQUEST_INTERVAL: float = 0.5

#: 最大重試次數，與 data_loader.MAX_RETRIES 一致
MAX_RETRIES: int = 3

#: 重試初始等待秒數
INITIAL_BACKOFF: float = 1.0

#: 請求逾時秒數
REQUEST_TIMEOUT: int = 15

#: User-Agent 候選清單（涵蓋主流瀏覽器，輪替使用）
USER_AGENTS: List[str] = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) "
    "Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
]


# ====================== 模組 Logger ======================
logger = logging.getLogger("taiwan_strategy.crawler")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(
        logging.Formatter("[%(asctime)s] %(levelname)s [crawler] %(message)s")
    )
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)


@dataclass
class CrawlConfig:
    """
    爬蟲設定（可由呼叫端覆寫預設值）。

    Attributes:
        request_interval: 每次請求最小間隔（秒）
        max_retries: 最大重試次數
        initial_backoff: 重試初始等待秒數
        timeout: 請求逾時秒數
        user_agents: User-Agent 候選清單
    """

    request_interval: float = MIN_REQUEST_INTERVAL
    max_retries: int = MAX_RETRIES
    initial_backoff: float = INITIAL_BACKOFF
    timeout: int = REQUEST_TIMEOUT
    user_agents: List[str] = field(default_factory=lambda: list(USER_AGENTS))


class BaseCrawler:
    """
    爬蟲基底類別。

    使用方式::

        crawler = BaseCrawler()
        resp = crawler.get("https://www.twse.com.tw/exchangeReport/STOCK_DAY",
                           params={"response": "json", "date": "20240801",
                                   "stockNo": "2330"})
        if resp is not None:
            data = resp.json()

    所有子類別（TWSECrawler、MOPSCrawler…）皆繼承此類別，
    共用限流、重試、User-Agent 輪替邏輯。
    """

    def __init__(self, config: Optional[CrawlConfig] = None) -> None:
        self.config: CrawlConfig = config or CrawlConfig()
        self._session: requests.Session = requests.Session()
        self._last_request_time: float = 0.0
        # 固定 session 層級的 header，降低被識別機率
        self._session.headers.update(
            {
                "Accept": "application/json, text/html, */*",
                "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
                "Connection": "keep-alive",
            }
        )
        # 注意：不設定 Accept-Encoding，讓 requests 自動處理壓縮/解壓縮

    # ------------------------------------------------------------------
    # 公開方法
    # ------------------------------------------------------------------
    def get(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Optional[requests.Response]:
        """
        發送 GET 請求（含限流、重試、User-Agent 輪替）。

        Args:
            url: 目標網址
            params: 查詢參數
            headers: 額外請求標頭（會與輪替的 User-Agent 合併）

        Returns:
            requests.Response 物件，失敗時回傳 None
        """
        return self._request(
            method="GET", url=url, params=params, headers=headers, data=None
        )

    def post(
        self,
        url: str,
        data: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Optional[requests.Response]:
        """
        發送 POST 請求（含限流、重試、User-Agent 輪替）。

        主要供 MOPS（公開資訊觀測站）使用，因其 API 多為表單 POST。

        Args:
            url: 目標網址
            data: 表單資料
            headers: 額外請求標頭
            params: 查詢參數

        Returns:
            requests.Response 物件，失敗時回傳 None
        """
        return self._request(
            method="POST", url=url, params=params, headers=headers, data=data
        )

    # ------------------------------------------------------------------
    # 回應驗證
    # ------------------------------------------------------------------
    @staticmethod
    def validate_response(resp: Optional[requests.Response]) -> bool:
        """
        驗證回應是否有效。

        檢查項目：
        1. resp 不為 None
        2. HTTP status code 為 2xx
        3. 回應內容長度大於 0

        Args:
            resp: requests.Response 物件

        Returns:
            True 表示回應有效
        """
        if resp is None:
            return False
        if not (200 <= resp.status_code < 300):
            logger.warning("HTTP %s — 回應狀態異常", resp.status_code)
            return False
        if len(resp.content) == 0:
            logger.warning("回應內容為空")
            return False
        return True

    # ------------------------------------------------------------------
    # HTML 解析輔助
    # ------------------------------------------------------------------
    @staticmethod
    def parse_html(html: str, parser: str = "lxml") -> Optional["BeautifulSoup"]:
        """
        將 HTML 字串解析為 BeautifulSoup 物件。

        Args:
            html: HTML 原始字串
            parser: 解析器（預設 lxml，回退 html.parser）

        Returns:
            BeautifulSoup 物件，失敗時回傳 None
        """
        if BeautifulSoup is None:
            logger.error("BeautifulSoup 未安裝，無法解析 HTML")
            return None
        try:
            return BeautifulSoup(html, parser)
        except Exception as exc:  # lxml 不可用時回退
            logger.debug("解析器 %s 失敗，回退 html.parser: %s", parser, exc)
            try:
                return BeautifulSoup(html, "html.parser")
            except Exception as exc2:
                logger.error("HTML 解析失敗: %s", exc2)
                return None

    @staticmethod
    def parse_table(
        soup: "BeautifulSoup",
        table_index: int = 0,
    ) -> List[List[str]]:
        """
        從 BeautifulSoup 物件中擷取指定表格的二維資料。

        Args:
            soup: BeautifulSoup 物件
            table_index: 表格索引（預設第 0 個）

        Returns:
            二維字串列表（含表頭），失敗時回傳空列表
        """
        try:
            tables = soup.find_all("table")
            if len(tables) <= table_index:
                logger.warning("找不到第 %d 個表格（共 %d 個）", table_index, len(tables))
                return []
            table = tables[table_index]
            rows: List[List[str]] = []
            for tr in table.find_all("tr"):
                cells = [td.get_text(strip=True) for td in tr.find_all(["td", "th"])]
                if cells:
                    rows.append(cells)
            return rows
        except Exception as exc:
            logger.error("表格解析失敗: %s", exc)
            return []

    # ------------------------------------------------------------------
    # 內部方法
    # ------------------------------------------------------------------
    def _get_user_agent(self) -> str:
        """隨機選取一個 User-Agent。"""
        return random.choice(self.config.user_agents)

    def _rate_limit(self) -> None:
        """速率限制：確保兩次請求間隔不小於設定值。"""
        now = time.time()
        elapsed = now - self._last_request_time
        if elapsed < self.config.request_interval:
            time.sleep(self.config.request_interval - elapsed)
        self._last_request_time = time.time()

    def _build_headers(self, extra: Optional[Dict[str, str]]) -> Dict[str, str]:
        """合併輪替 User-Agent 與額外標頭。"""
        headers: Dict[str, str] = {"User-Agent": self._get_user_agent()}
        if extra:
            headers.update(extra)
        return headers

    def _request(
        self,
        method: str,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        data: Optional[Dict[str, Any]] = None,
    ) -> Optional[requests.Response]:
        """
        統一請求入口：限流 → 重試 → 驗證。

        重試策略：指數退避（1s, 2s, 4s…），逾時與連線錯誤才重試；
        HTTP 4xx/5xx 不重試（多為參數錯誤，重試無益）。

        Args:
            method: "GET" 或 "POST"
            url: 目標網址
            params: 查詢參數
            headers: 額外標頭
            data: 表單資料（POST 用）

        Returns:
            requests.Response 物件，所有重試皆失敗時回傳 None
        """
        if os.getenv("QUANTOS_OFFLINE") == "1" or os.getenv("QUANTOS_FROZEN_DEMO") == "1":
            return None
        merged_headers = self._build_headers(headers)

        for attempt in range(1, self.config.max_retries + 1):
            try:
                self._rate_limit()
                if method.upper() == "GET":
                    resp = self._session.get(
                        url,
                        params=params,
                        headers=merged_headers,
                        timeout=self.config.timeout,
                    )
                else:
                    resp = self._session.post(
                        url,
                        params=params,
                        data=data,
                        headers=merged_headers,
                        timeout=self.config.timeout,
                    )

                # HTTP 層級成功但需檢查業務層級（由 validate_response 處理）
                if self.validate_response(resp):
                    return resp

                # 4xx 通常是參數錯誤，不重試
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "HTTP %s（用戶端錯誤，不重試）— %s", resp.status_code, url
                    )
                    return None

                # 5xx 伺服器錯誤 → 重試
                logger.warning(
                    "HTTP %s（伺服器錯誤），第 %d/%d 次重試",
                    resp.status_code,
                    attempt,
                    self.config.max_retries,
                )

            except (Timeout, ConnectionError) as exc:
                logger.warning(
                    "網路錯誤（%s），第 %d/%d 次重試 — %s",
                    type(exc).__name__,
                    attempt,
                    self.config.max_retries,
                    exc,
                )
            except RequestException as exc:
                logger.warning(
                    "請求例外（%s），第 %d/%d 次重試 — %s",
                    type(exc).__name__,
                    attempt,
                    self.config.max_retries,
                    exc,
                )
            except Exception as exc:  # noqa: BLE001 — 最後防線，避免爬蟲崩潰
                logger.error(
                    "未預期錯誤，第 %d/%d 次重試 — %s",
                    attempt,
                    self.config.max_retries,
                    exc,
                )

            # 指數退避：等待 backoff * 2^(attempt-1)
            if attempt < self.config.max_retries:
                wait = self.config.initial_backoff * (2 ** (attempt - 1))
                time.sleep(wait)

        logger.error("所有重試皆失敗 — %s %s", method, url)
        return None

    def close(self) -> None:
        """關閉 session，釋放連線資源。"""
        self._session.close()

    def __del__(self) -> None:  # pragma: no cover — 最佳努力清理
        try:
            self.close()
        except Exception:
            pass
