# -*- coding: utf-8 -*-
"""
技術債防護測試 (Tech Debt Guards)
2026-09-30

把已修復的技術債轉成自動化防護, 避免日後復發:

1. 內建休市表自我一致性 (曾有「2027-10-08 國慶日（週日）」實際是週五的錯誤)
2. 生產路徑不得有裸 `except:` (會吞掉 KeyboardInterrupt, 排程無法中斷)
3. 不得再有 modules/ 這種與主目錄重複的死碼副本
4. 關鍵模組不得以 0 bytes 空殼存在 (unified_engine 的既有教訓)
5. 設定檔不得有殘留 tmp 檔
"""

import ast
import contextlib
import importlib
import io
import os
from pathlib import Path
import py_compile
import sys
import tempfile
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.trading_calendar import (audit_default_holidays, _DEFAULT_HOLIDAYS,
                                    _parse_date, is_trading_day)

# 不掃描的路徑: 非執行路徑 (工具/存檔/研究稿/獨立子專案)
#
# modules/ 排除理由: 那是 6 個彼此獨立的子專案 (crypto-quantum-trading,
# researchmind, sentinel-ai-detector 等), 不是本專案的執行路徑 ——
# 實測 sys.path 只加入專案根目錄, 從不 import modules/ 下的任何東西。
# 其中原 taiwan-stock-engine 與主目錄重複的副本已於 2026-09-30 移除。
_SKIP_DIRS = {
    "__pycache__", ".git", ".pytest_cache", ".trae", ".freebuff",
    "scratch", "_archive", "_retired_bak", "research", "tools", "tests",
    "node_modules", "build", "dist", ".venv", "experiments",
    "models", "modules",
}

# 本專案實際的執行面: 頂層 .py、core/、api/、taiwan_strategy/
_PRODUCTION_ROOTS = ("core", "api", "pipelines", "taiwan_strategy", "scripts")


def _iter_production_py():
    """走訪生產路徑下的所有 .py 檔。

    只掃 _PRODUCTION_ROOTS 指定的子目錄與專案根層, 避免把獨立的子專案
    誤算進本專案的品質指標。
    """
    # 專案根層的 .py (排除子目錄)
    for fn in sorted(os.listdir(BASE_DIR)):
        if fn.endswith(".py"):
            yield os.path.join(BASE_DIR, fn)
    # 指定子目錄遞迴
    for sub in _PRODUCTION_ROOTS:
        root = os.path.join(BASE_DIR, sub)
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for fn in filenames:
                if fn.endswith(".py"):
                    yield os.path.join(dirpath, fn)


class TestDefaultHolidaySelfAudit(unittest.TestCase):
    """內建休市表的自我一致性"""

    def test_audit_reports_no_internal_contradiction(self):
        """稽核必須為空: 無週末冗餘、無星期註解錯誤、無法解析"""
        r = audit_default_holidays()
        self.assertEqual(r["weekend_entries"], [],
                         "內建休市表含週末日期 (由 is_weekend 負責, 冗餘且誤導)")
        self.assertEqual(r["mislabeled"], [],
                         "內建休市表的星期註解與實際日期不符")
        self.assertEqual(r["problems"], [], "內建休市表含無法解析的條目")

    def test_no_weekday_mislabeled_as_holiday_by_round_trip(self):
        """逐一驗證: 表內每個日期的註解星期都對得上。

        這條測試獨立於 audit_default_holidays, 防止稽核函式本身壞掉
        而讓所有檢查一起失效。
        """
        import re
        src = open(os.path.join(BASE_DIR, "core", "trading_calendar.py"),
                   encoding="utf-8").read()
        checked = 0
        for day in _DEFAULT_HOLIDAYS:
            m = re.search(r'"' + re.escape(day) + r'"[^\n]*', src)
            if not m:
                continue
            line = m.group(0)
            if "#" not in line:
                continue
            tail = line.split("#", 1)[1]
            dt = _parse_date(day)
            for w, idx in (("週一", 0), ("週二", 1), ("週三", 2), ("週四", 3),
                           ("週五", 4), ("週六", 5), ("週日", 6)):
                if w in tail:
                    self.assertEqual(
                        idx, dt.weekday(),
                        f"{day} 註解為 {w}, 但實際是週"
                        f"{['一','二','三','四','五','六','日'][dt.weekday()]}")
                    checked += 1
                    break
        self.assertGreater(checked, 10, "實際檢查到的條目太少, 稽核可能失效")

    def test_2027_october_national_day_is_correct(self):
        """2027-10-08 不得被列為休市日。

        原始碼註解寫「國慶日（週日）」, 但 10/08 是週五; 國慶日 10/10 才是
        週日 (週末本來就休市), 補假是 10/11 (週一)。
        """
        import datetime
        self.assertNotIn("2027-10-08", _DEFAULT_HOLIDAYS,
                         "2027-10-08 是週五且與國慶日無關, 憑空列為休市會整天漏掉排程")
        self.assertTrue(is_trading_day(datetime.date(2027, 10, 8)))
        # 補假 10/11 必須是休市日
        self.assertFalse(is_trading_day(datetime.date(2027, 10, 11)))
        # 國慶日 10/10 是週日, 週末本就非交易日
        self.assertFalse(is_trading_day(datetime.date(2027, 10, 10)))

    def test_predicted_years_are_declared(self):
        """尚未官方公布的年度必須被標記, 不得假裝精確。

        驗證的是「區塊標頭有標明預估」而非每一行都寫 ——
        2027 區塊的標頭已標 `[預估: 證交所尚未公布, 以官方同步為準]`,
        部分行另有「(預估)」註記。
        """
        import re
        p = os.path.join(BASE_DIR, "core", "trading_calendar.py")
        src = open(p, encoding="utf-8").read()
        r = audit_default_holidays()
        self.assertTrue(r["predicted_years"],
                        "應宣告哪些年度的休市表是預估值")
        for year in r["predicted_years"]:
            # 找該年度的區塊標頭 (含年份的預估標註)
            m = re.search(r"^.*" + str(year) + r".*預估.*$", src, re.M)
            self.assertIsNotNone(
                m, f"{year} 年屬預估年度, 原始碼必須有區塊級的預估標註")
        # 預估年度的條目數 > 0, 且區塊標註存在
        predicted_count = sum(1 for d in _DEFAULT_HOLIDAYS
                              if _parse_date(d).year in r["predicted_years"])
        self.assertGreater(predicted_count, 0)


def _day_comment(day):
    import re
    p = os.path.join(BASE_DIR, "core", "trading_calendar.py")
    src = open(p, encoding="utf-8").read()
    m = re.search(r'"' + re.escape(day) + r'"[^\n]*', src)
    if not m or "#" not in m.group(0):
        return ""
    return m.group(0).split("#", 1)[1]


class TestNoBareExcept(unittest.TestCase):
    """生產路徑不得有裸 except"""

    def test_no_bare_except_in_production_code(self):
        offenders = []
        for path in _iter_production_py():
            try:
                with open(path, "r", encoding="utf-8-sig") as f:
                    tree = ast.parse(f.read())
            except (SyntaxError, OSError, UnicodeDecodeError):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler) and node.type is None:
                    offenders.append(f"{os.path.relpath(path, BASE_DIR)}:{node.lineno}")
        self.assertEqual(offenders, [],
                         "裸 except 會連 KeyboardInterrupt/SystemExit 一起吞掉, "
                         "排程被 Ctrl-C 時無法中斷:\n" + "\n".join(offenders))

    def test_parser_can_actually_walk_the_tree(self):
        """防護本身要有效: 確認真的解析到檔案 (不是掃不到東西)"""
        count = sum(1 for _ in _iter_production_py())
        self.assertGreater(count, 100,
                           f"只掃到 {count} 個檔案, 掃描範圍可能設定錯誤")


class TestNoDuplicateCodeCopies(unittest.TestCase):
    """不得再有與主目錄重複的死碼副本"""

    def test_modules_taiwan_stock_engine_is_gone(self):
        """舊的 modules/taiwan-stock-engine/ 死碼副本必須已移除。

        該副本與主目錄 taiwan_strategy/ 有 12 個檔案內容分歧, 但從未被
        import (sys.path 只加專案根目錄)。保留它只會造成「改了沒生效」
        的錯覺 —— 維護者改了 modules 版, 行為完全不變。
        """
        path = os.path.join(BASE_DIR, "modules", "taiwan-stock-engine")
        self.assertFalse(os.path.exists(path),
                         "modules/taiwan-stock-engine 死碼副本已移除, "
                         "不應重新出現")
        self.assertFalse(os.path.exists(os.path.join(BASE_DIR, "modules")) and
                         os.path.exists(os.path.join(BASE_DIR, "modules",
                                                     "taiwan-stock-engine", "taiwan_strategy")),
                         "死碼副本路徑必須不存在")

    def test_legacy_assets_were_migrated(self):
        """modules/ 原本獨有的文件必須已遷移, 不得隨刪除遺失"""
        docs = os.path.join(BASE_DIR, "docs")
        if not (Path(BASE_DIR) / "tools/pyc_backup").exists():
            # Public source distribution. Verify the live documentation and
            # absence of a partial private archive.
            self.assertFalse((Path(docs) / "_modules_legacy").exists())
            for name in ("ARCHITECTURE.md", "INVARIANTS.md", "OPERATIONS.md"):
                self.assertTrue((Path(docs) / name).read_text(encoding="utf-8").strip())
            return
        migrated = [
            "B5_出場止血與因子回填_執行與風險評估.md",
            "StepB_ML置信度補全定案_最終檢討.md",
            "StepC_多空進場位置止血底線_定案.md",
            "StepH_midlong_alpha_定案.md",
            "StepI_CB週期感知_定案.md",
            "stepE_F_空方無alpha_定案.md",
        ]
        for fn in migrated:
            self.assertTrue(os.path.exists(os.path.join(docs, fn)),
                            f"docs/{fn} 應已從 modules/ 遷移過來")
        legacy = os.path.join(docs, "_modules_legacy")
        self.assertTrue(os.path.isdir(legacy), "稽核報告目錄應保留")
        self.assertTrue(os.path.exists(
            os.path.join(legacy, "REMOVED_MODULES_MANIFEST.md")),
            "移除清單應保留, 供日後追溯")

    def test_no_duplicate_taiwan_strategy_package(self):
        """專案內不得有第二份 taiwan_strategy 套件"""
        import glob
        hits = [p for p in glob.glob(
            os.path.join(BASE_DIR, "**", "taiwan_strategy", "__init__.py"),
            recursive=True)
            if "__pycache__" not in p]
        self.assertEqual(len(hits), 1,
                         f"應只有一份 taiwan_strategy 套件, 實際: {hits}")


@contextlib.contextmanager
def _synthetic_lost_core_module(base_dir, name="__zero_byte_probe__"):
    """在 core/ 下現場合成一個 0-byte 且無 .pyc 的模組，離開時清理乾淨。

    為什麼需要這個輔助
    ------------------------------------------------------------------
    「0-byte 原始碼必須被大聲拒絕」是**機制**，不是某一個檔案的性質。
    2026-10-04 之前唯一的實例是 core/market_pe_calculator.py，而該模組已重建，
    core/ 下不再有任何遺失原始碼的模組。若守門繼續綁在那個實例上，它會變成
    空轉 —— 下一個真的出現 0-byte 模組時，沒有人會發現。

    所以在這裡合成一個短暫的 0-byte 檔案，對**真實的 finder** 驗證真實行為。
    刻意不用 mock：mock 掉 finder 就等於不再驗證任何東西，而這個守門存在的
    理由正是 2026-10-03 那次「import 成功但拿到空模組」的實測事故。
    """
    core_dir = os.path.join(base_dir, "core")
    path = os.path.join(core_dir, name + ".py")
    pyc_dir = os.path.join(core_dir, "__pycache__")
    pycs = []
    if os.path.isdir(pyc_dir):
        pycs = [os.path.join(pyc_dir, fn) for fn in os.listdir(pyc_dir)
                if fn.startswith(name + ".")]
    if os.path.exists(path):
        raise AssertionError(f"{path} 已存在（上次測試未清理？）")
    with open(path, "wb"):
        pass
    try:
        importlib.invalidate_caches()
        yield f"core.{name}"
    finally:
        for f in [path] + pycs:
            try:
                os.remove(f)
            except OSError:
                pass
        importlib.invalidate_caches()


class TestNoEmptyStubModules(unittest.TestCase):
    """關鍵模組不得以 0 bytes 空殼存在"""

    # 2026-10-03: core/unified_engine.py 原始碼已 100% 等價重構並自 PYC_ONLY 畢業
    PYC_ONLY_MODULES = ()

    # 原始碼遺失、無法復原的空殼。這些**沒有** pyc 對應檔,
    # 與 PYC_ONLY_MODULES 是不同的情況:
    #   - unified_engine.py : 有 pyc, 正式引擎正常運作
    # 2026-10-04: 原本此處列有 core/market_pe_calculator.py (無 pyc, 功能不存在)。
    # 該模組已重建（檔頭載明復原來源與未經位元組碼驗證的部分），core/ 下已無
    # 0-byte 空殼，故此清單現在是空的。
    #
    # 空清單**不**代表守門失效：TestEmptyModuleFailsLoudly 改以
    # _synthetic_lost_core_module() 現場合成一個 0-byte 模組驗證同一個機制。
    # 把機制守門綁在單一實例上，等於讓「修復缺陷」直接變成「放棄保護」。
    LOST_SOURCE_MODULES = ()

    def test_pyc_only_modules_are_empty_or_absent(self):
        for rel in self.PYC_ONLY_MODULES:
            p = os.path.join(BASE_DIR, rel.replace("/", os.sep))
            if not os.path.exists(p):
                continue
            size = os.path.getsize(p)
            self.assertEqual(size, 0,
                             f"{rel} 是 pyc-only 模組, .py 必須維持 0 bytes "
                             f"(實際 {size} bytes, 有覆蓋正式 pyc 引擎的風險)")
            pyc = os.path.splitext(p)[0] + ".pyc"
            self.assertTrue(os.path.exists(pyc),
                            f"{rel} 為空殼, 必須存在對應的 .pyc 才有意義")

    def test_core_modules_are_not_empty(self):
        """core/ 下的一般模組不得為 0 bytes

        排除兩種刻意為空的正當情況:
          - PYC_ONLY_MODULES: 有 pyc, 正式實作在位元組碼裡
          - LOST_SOURCE_MODULES: 原始碼遺失, 無 pyc, 功能實際不存在
        兩者都另有專屬測試驗證其處置是否正確。
        """
        exempt = {os.path.basename(m) for m in
                  self.PYC_ONLY_MODULES + self.LOST_SOURCE_MODULES}
        empties = []
        core = os.path.join(BASE_DIR, "core")
        for fn in sorted(os.listdir(core)):
            if not fn.endswith(".py") or fn in exempt:
                continue
            p = os.path.join(core, fn)
            if os.path.isfile(p) and os.path.getsize(p) == 0:
                empties.append(fn)
        self.assertEqual(empties, [],
                         f"core/ 有未列入正當清單的 0 bytes 模組: {empties}")

    def test_rebuilt_pe_calculator_is_wired_not_faked(self):
        """重建後的 PE 自動重算必須真的接上, 且不得殘留「不可用」說法。

        這是 test_missing_source_modules_are_acknowledged 的**反向**契約。
        原本的守門要求 main.py 誠實宣告功能不存在; 重建之後, 繼續印
        「自動重算目前不可用」就是**新的說謊** —— 使用者會以為功能仍然是死的。
        兩者都是同一個原則: 對外說的必須是當下的事實。
        """
        import re
        text = open(os.path.join(BASE_DIR, "main.py"), encoding="utf-8").read()
        self.assertNotRegex(
            text, r"PE ?水位自動重算目前不可用",
            "market_pe_calculator 已重建, main.py 仍宣稱自動重算不可用 = 對外說謊")
        self.assertIn("market_pe_calculator", text,
                      "main.py 的 refresh-macro 應引用重建後的模組")
        self.assertIn("run_refresh", text,
                      "refresh-macro 應實際呼叫重算函式, 而不是只讀落盤檔")
        self.assertIsNotNone(re.search(r"skip.pe", text),
                             "應提供 --skip-pe 讓人工可退回只讀不寫")

    def test_missing_source_modules_are_acknowledged(self):
        """原始碼遺失的模組必須被呼叫端誠實說明, 不得假裝功能存在。

        對每個實例要求：(a) 原始碼維持 0 bytes、(b) 沒有 .pyc 對應檔、
        (c) 至少一個呼叫端檔案明白說出該功能不可用。
        2026-10-04 起此清單為空（market_pe_calculator 已重建），本測試保留為
        通用守門：未來若又有模組淪為空殼並被列入，它會立刻生效。
        """
        import re
        for rel in self.LOST_SOURCE_MODULES:
            mod = os.path.basename(rel)[:-3]
            p = os.path.join(BASE_DIR, rel.replace("/", os.sep))
            if os.path.exists(p):
                self.assertEqual(os.path.getsize(p), 0,
                                 f"{rel} 應維持空殼 (原始碼已遺失)")
            pyc = os.path.splitext(p)[0] + ".pyc"
            self.assertFalse(os.path.exists(pyc),
                             f"{pyc} 若已存在, 就不算遺失, 應改列為 PYC_ONLY")

            # 必須有檔案說明這個功能不可用
            found_acknowledgement = False
            for cand in ("main.py", os.path.join("core", "__init__.py")):
                cp = os.path.join(BASE_DIR, cand)
                if not os.path.exists(cp):
                    continue
                text = open(cp, encoding="utf-8", errors="replace").read()
                if mod in text and re.search(
                        r"(不可用|遺失|不存在|停用|無法)", text):
                    found_acknowledgement = True
                    break
            self.assertTrue(
                found_acknowledgement,
                f"{mod} 原始碼遺失, 必須有檔案說明該功能不可用, "
                f"不得讓使用者以為它能跑")


class TestNoStaleTempFiles(unittest.TestCase):
    """不得有原子寫入失敗留下的殘檔"""

    def test_no_tmp_files_in_config(self):
        import glob
        stale = glob.glob(os.path.join(BASE_DIR, "config", "*.tmp"))
        self.assertEqual(stale, [], f"config/ 有殘留 tmp: {stale}")

    def test_no_tmp_files_in_data_root(self):
        import glob
        stale = glob.glob(os.path.join(BASE_DIR, "data", "*.tmp"))
        self.assertEqual(stale, [], f"data/ 根目錄有殘留 tmp: {stale}")

    def test_no_tmp_files_in_tw_cache(self):
        import glob
        stale = glob.glob(os.path.join(BASE_DIR, "data", "tw_cache", "*.tmp"))
        self.assertEqual(stale, [], f"data/tw_cache/ 有殘留 tmp: {stale}")


class TestRecoveredCandidatesIsDocumented(unittest.TestCase):
    """重組殘檔必須有說明, 避免被誤當成可執行程式碼"""

    def test_recovered_candidates_has_readme(self):
        folder = Path(BASE_DIR) / "tools/recovered_candidates"
        if not folder.exists() and not (Path(BASE_DIR) / "tools/pyc_backup").exists():
            # Recovery candidates must not leak into the public import tree.
            self.assertFalse((Path(BASE_DIR) / "core/recovered_candidates").exists())
            self.assertIsNone(importlib.util.find_spec("tools.recovered_candidates"))
            return
        p = folder / "README.md"
        self.assertTrue(os.path.exists(p),
                        "tools/recovered_candidates/ 必須有 README 說明其性質")
        text = p.read_text(encoding="utf-8")
        for keyword in ("不是可執行程式碼", "MISSING", "recovered"):
            self.assertIn(keyword, text,
                          f"README 應說明 {keyword}")


class TestEmptyModuleFailsLoudly(unittest.TestCase):
    """0-byte 原始碼 + 無 pyc 的模組必須在 import 時就失敗 (2026-10-03 補)

    2026-10-03 審計實測發現: `import core.market_pe_calculator` 會**成功**，
    得到一個 public symbols = [] 的空模組。使用者要等到呼叫端取具體函式時才拿到
    `cannot import name ... from 'core.market_pe_calculator'`，完全看不出真正的
    問題是「這個功能在這個 repo 裡根本不存在」。

    空模組是最惡劣的失敗型態 —— 沒有任何錯誤訊息的那種。
    """

    def test_lost_source_module_import_raises_with_actionable_message(self):
        """0-byte 原始碼必須在 import 當下就失敗，且訊息說得出真正的原因。

        2026-10-04: 實例由 core/market_pe_calculator 換成現場合成的 0-byte 模組。
        守門保護的是「空模組不得靜靜地 import 成功」這個行為，與是哪個檔案無關 ——
        而 core/ 下已無任何 0-byte 模組可拿來當實例。
        """
        import importlib

        with _synthetic_lost_core_module(BASE_DIR) as fullname:
            with self.assertRaises(ImportError) as ctx:
                importlib.import_module(fullname)

            # ModuleNotFoundError 是 ImportError 的子類別，所以 assertRaises(ImportError)
            # 單獨用會連「根本沒造出這個檔案」的空轉也一起放行。這裡顯式排除。
            self.assertNotIsInstance(
                ctx.exception, ModuleNotFoundError,
                "拿到的是『模組不存在』而非『原始碼遺失』—— 合成檔可能沒真的建立")

            msg = str(ctx.exception)
            # 必須說出「真正的原因」，而不只是「找不到符號」
            for keyword in ("原始碼遺失", "0 bytes", "位元組碼"):
                self.assertIn(keyword, msg,
                              f"{fullname} 的錯誤訊息應說明 {keyword}，實得:\n{msg}")
            # 必須附上實際探測到的還原素材，而不是讓使用者自己找
            self.assertIn("修復", msg,
                          f"{fullname} 的錯誤訊息應附帶修復指引")

    def test_nonexistent_core_module_still_raises_module_not_found(self):
        """回歸防護: 空殼偵測不得影響「模組不存在」的標準行為。

        `find_spec` 對每個 core.* 都會被呼叫。若在那裡無條件拋錯，
        `import core.typo` 會拿到一個莫名其妙的訊息而不是 ModuleNotFoundError，
        讓真正打錯字的除錯變得更困難。
        """
        import importlib

        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("core.definitely_not_a_real_module_xyz")


class TestRuntimeVersionGuard(unittest.TestCase):
    """3.12 位元組碼依賴必須是顯性的，且宣告與實作不得漂移 (2026-10-03 補)

    過去 pyproject.toml 宣告 `requires-python = ">=3.11"`，而實際只有 CPython
    3.12 能載入 core/unified_engine.pyc。宣告的支援範圍比實際能跑的更寬，
    在 3.11/3.13 上會在決策引擎載入時靜默失敗。

    2026-10-03 引擎切換至原始碼後，`REQUIRED_PYTHON` 的語意由「唯一能載入 pyc
    的版本」改為「最低支援版本」，因此不再設 3.13 上限（見 core/runtime_guard.py）。
    """

    def test_pyproject_requires_python_matches_runtime_guard(self):
        """pyproject.toml 與 runtime_guard.REQUIRED_PYTHON 必須一致。

        這是本次審計找到的那類缺陷的通用防護: 同一個事實寫在兩個地方，
        總有一個會忘記更新。讓測試成為它們之間的契約。
        """
        import tomllib

        from core.runtime_guard import REQUIRED_PYTHON

        p = os.path.join(BASE_DIR, "pyproject.toml")
        with open(p, "rb") as f:
            cfg = tomllib.load(f)

        declared = cfg["project"]["requires-python"]
        major, minor = REQUIRED_PYTHON
        # 下限必須存在
        self.assertIn(f">={major}.{minor}", declared,
                      f"requires-python={declared!r} 應包含 {major}.{minor}")
        # 2026-10-03: 上限已移除。它原本的唯一理由是「只有 3.12 能載入 pyc 的
        #   magic」，而決策引擎已改由原始碼載入（docs/engine_bytecode_transition.md）。
        #   未實測的較新版本改由 runtime_guard.check_runtime() 以 warning 表達。
        #   若日後要重新加回上限，必須同時更新 runtime_guard 的說明與本測試。
        self.assertNotIn("<", declared,
                         f"requires-python={declared!r} 不應再對 3.13 設上限 —— "
                         f"原理由（pyc magic）已隨引擎切換消失")

    def test_guard_rejects_a_py_with_wrong_magic(self):
        """造一個 magic 不符的假 pyc，守衛必須拒絕載入。"""
        import tempfile

        from core.runtime_guard import BytecodeMagicMismatch, assert_bytecode_loadable

        with tempfile.TemporaryDirectory() as td:
            fake = os.path.join(td, "fake.pyc")
            with open(fake, "wb") as f:
                # 3.8 的 magic (0x0d55)，在本直譯器上必定不符
                f.write(b"\x55\x0d\x0d\x0a" + b"\x00" * 32)

            with self.assertRaises(BytecodeMagicMismatch):
                assert_bytecode_loadable(fake, "core.fake_engine")

    def test_guard_accepts_a_real_bytecode_asset(self):
        """由當前直譯器從正式原始碼生成的位元組碼必須通過守衛。"""
        from core.runtime_guard import assert_bytecode_loadable

        pyc = _compiled_engine(self)
        self.assertTrue(os.path.exists(pyc), f"編譯結果遺失 {pyc}")
        assert_bytecode_loadable(pyc, "core.unified_engine")


def _compiled_engine(case):
    """Exercise the running interpreter without writing bytecode to source directories."""
    folder = tempfile.TemporaryDirectory()
    case.addCleanup(folder.cleanup)
    return py_compile.compile(
        os.path.join(BASE_DIR, "core", "unified_engine.py"),
        cfile=os.path.join(folder.name, "unified_engine.pyc"), doraise=True,
    )


class TestPycClassificationIsHonest(unittest.TestCase):
    """位元組碼分類不得把「無法解析」說成「不是真位元組碼」 (2026-10-03 補)

    早期 `_is_real_bytecode()` 只回傳 bool，只拿 magic 比對當前直譯器。
    在 3.13 上執行診斷時，真正的 3.12 位元組碼會被判成垃圾，讓
    `_recovery_material()` 回報「沒有任何可用基準」—— 診斷工具在
    最需要它的時候說謊。
    """

    def test_classify_distinguishes_shell_from_real(self):
        from core.source_health import classify_pyc

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        source = Path(folder.name) / "empty.py"
        source.write_text("", encoding="utf-8")
        self.assertEqual(classify_pyc(py_compile.compile(str(source), doraise=True)), "shell")
        pyc = _compiled_engine(self)
        self.assertTrue(os.path.exists(pyc), f"編譯結果遺失 {pyc}")
        self.assertEqual(classify_pyc(pyc), "real",
                         "真實的引擎位元組碼副本必須被判為真實位元組碼")

    def test_classify_rejects_non_pyc_garbage(self):
        from core.source_health import classify_pyc

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            junk = os.path.join(td, "junk.pyc")
            with open(junk, "wb") as f:
                f.write(b"this is definitely not a pyc file")
            self.assertEqual(classify_pyc(junk), "not_pyc")

    def test_engine_bytecode_is_not_an_empty_shell(self):
        """檢查現行引擎的編譯內容，以及本機可能保存的舊備份。"""
        from core.source_health import classify_pyc

        pyc = _compiled_engine(self)
        size = os.path.getsize(pyc)
        self.assertGreater(size, 50_000,
                           f"引擎編譯結果僅 {size} bytes，可能已被空殼覆寫")
        self.assertEqual(classify_pyc(pyc), "real")
        backup = Path(BASE_DIR) / "tools/pyc_backup/unified_engine.core.pyc"
        if backup.exists():
            self.assertGreater(backup.stat().st_size, 50_000)
            self.assertIn(classify_pyc(str(backup)), ("real", "unverifiable"))

# =============================================================================
# 合併衝突標記守衛 (2026-10-10 補回)
# =============================================================================
# 原本的工作樹版本有這條，但 HEAD 版本沒有；兩邊合併時不得漏掉任何一條。


class TestNoMergeConflictMarkers(unittest.TestCase):
    """生產路徑不得留下未解決的合併衝突標記"""

    def test_no_conflict_markers_in_production_code(self):
        offenders = []
        for path in _iter_production_py():
            try:
                text = open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            for lineno, line in enumerate(text.splitlines(), start=1):
                s = line.strip()
                if s.startswith(("<<<<<<<", ">>>>>>>")) or (s == "=======" and len(s) == 7):
                    offenders.append(f"{os.path.relpath(path, BASE_DIR)}:{lineno}")
        self.assertEqual(offenders, [], "未解決的合併衝突標記:\n" + "\n".join(offenders))


# =============================================================================
# 硬編碼 / 機密 / 單源守衛 (2026-10-10 新增)
# =============================================================================
# 新增理由: 同一個「防線只存在於註解裡」的病又犯了三次 ——
#   * modules/researchmind/app.py 把一把真實 Google API key 寫死在原始碼並當作
#     執行期 fallback (已移除; 該把金鑰應視為已洩漏並立刻輪替)。
#   * core/market_pe_calculator.py 複製了一份 15.5 PE 錨點，並在註解宣稱由
#     tests/test_macro_params_dynamic.py 守門，而該檔從未存在 (已改為單源)。
#   * legacy test hardcoded a local Windows user path
#     (已改由 __file__ 反推)。
# 這幾條把上述保證從「註解」變成 CI 真的會擋的東西。

import re  # noqa: E402  (置於此處以讓本區塊自成一體、可獨立搬移)

_MACHINE_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/]"
    r"|/(?:Users|home)/[A-Za-z0-9._-]+/"
)

_CREDENTIAL_RE = re.compile(
    r"AIza[0-9A-Za-z_\-]{30,}"
    r"|sk-[A-Za-z0-9]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
)


def _iter_modules_py():
    """modules/ 下的 .py。

    modules/ 是 6 個彼此獨立的子專案，不在 _PRODUCTION_ROOTS 內 (見 _SKIP_DIRS
    的說明)。但「金鑰洩漏」不分子專案 —— 只要檔案在 repo 裡，那把金鑰就是洩漏的，
    所以機密掃描**刻意**多掃這一區，是本守衛唯一對 modules/ 的例外。
    """
    root = os.path.join(BASE_DIR, "modules")
    if not os.path.isdir(root):
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in ("__pycache__", ".git", ".venv", "node_modules")]
        for fn in filenames:
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn)


def _docstring_constant_ids(tree):
    """所有 docstring 的 ast.Constant 節點 id。

    用來把「說明文字」排除在路徑檢查之外 —— 註解與 docstring 描述歷史修復時
    引用舊路徑是正當的，只有真正的字串常量才代表程式會用到那個路徑。
    """
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                ids.add(id(body[0].value))
    return ids


class TestNoHardcodedArtifacts(unittest.TestCase):
    """不得寫死機器專屬路徑 / 供應商金鑰 / 複製常數 (2026-10-10)"""

    def test_no_machine_specific_paths_in_production_code(self):
        offenders = []
        for path in _iter_production_py():
            rel = os.path.relpath(path, BASE_DIR)
            try:
                text = open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            try:
                tree = ast.parse(text)
            except SyntaxError:
                # 語法錯誤的檔案不得被靜默略過 (那正是「守衛假裝掃過」的老毛病)。
                for lineno, line in enumerate(text.splitlines(), start=1):
                    code = line.split("#", 1)[0]
                    if _MACHINE_PATH_RE.search(code):
                        offenders.append(
                            f"{rel}:{lineno} (text fallback) -> {code.strip()[:60]}")
                continue
            doc_ids = _docstring_constant_ids(tree)
            for node in ast.walk(tree):
                if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                        and id(node) not in doc_ids
                        and _MACHINE_PATH_RE.search(node.value)):
                    offenders.append(f"{rel}:{node.lineno} -> {node.value[:60]}")
        self.assertEqual(
            offenders, [],
            "生產路徑出現寫死某台機器的絕對路徑 (換機 / 進容器 / CI 會靜默掃不到，"
            "且不報錯 —— 比沒有報告更危險):\n" + "\n".join(offenders[:10]))

    def test_no_committed_credential_literals(self):
        offenders = []
        for path in list(_iter_production_py()) + list(_iter_modules_py()):
            try:
                text = open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            for m in _CREDENTIAL_RE.finditer(text):
                lineno = text[: m.start()].count("\n") + 1
                offenders.append(
                    f"{os.path.relpath(path, BASE_DIR)}:{lineno} ({m.group()[:10]}...)")
        self.assertEqual(
            offenders, [],
            "原始碼出現硬編碼金鑰字面值。請改用環境變數 / 密鑰管理，並立刻輪替"
            "該把金鑰 (一旦入庫即視為已洩漏):\n" + "\n".join(offenders[:10]))

    def test_market_pe_anchor_is_single_sourced(self):
        """全市場 PE 錨點只能有一個權威源。

        歷史: market_pe_calculator.py 曾複製一份 15.5 字面值，並在註解宣稱由
        tests/test_macro_params_dynamic.py 守門 —— 該檔從未存在。
        """
        from core import macro_params, market_pe_calculator

        self.assertEqual(
            market_pe_calculator.ANCHOR_PE, macro_params.MARKET_PE_ANCHOR,
            f"PE 錨點漂移: market_pe_calculator={market_pe_calculator.ANCHOR_PE} vs "
            f"macro_params={macro_params.MARKET_PE_ANCHOR}")
        src = open(os.path.join(BASE_DIR, "core", "market_pe_calculator.py"),
                   encoding="utf-8").read()
        self.assertIsNone(
            re.search(r"^\s*ANCHOR_PE\s*=\s*[0-9]", src, re.MULTILINE),
            "market_pe_calculator.py 又把 ANCHOR_PE 寫成字面值數字；請維持 "
            "`from core.macro_params import MARKET_PE_ANCHOR as ANCHOR_PE` 單源。")


# =============================================================================
# 孤兒模組棘輪守衛 (2026-10-10 新增)
# =============================================================================
# 新增理由: `tools/audit_orphan_modules.py` 是「core/ 下不得有零生產呼叫者模組」
# 的棘輪, 但上一輪只有人工實測（注入假孤兒 → FAIL）。工具本身有三個
# 不是靠人工注意就能防住的失效模式：
#   1. **空轉**: 掃描範圍設錯時它會盤點到零個候選模組, 然後回報 PASS。
#      （工具自己有對應的 FAIL, 但那是靠工具而沒有靠測試。）
#   2. **基準腐化**: baseline 指向的檔案改名/刪除後, 該條目再也不會被比對,
#      baseline 看似完整卻少守一個模組。
#   3. **審核紀錄被清空**: `--update-baseline` 原本直接重建 payload, 把人工
#      triage 整塊刪掉 —— 一次合法收緊動作會靜默抹除所有判讀理由。
# 以下四條把上述三點變成 CI 真的會擋的東西。


def _load_ratchet_module():
    """載入棘輪工具模組（tools/ 不是套件的一部分, 用檔案路徑載入）。"""
    import importlib.util
    path = os.path.join(BASE_DIR, "tools", "audit_orphan_modules.py")
    spec = importlib.util.spec_from_file_location("audit_orphan_modules", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@contextlib.contextmanager
def _isolated_orphan_repo(ratchet_mod, seeded_name="seeded_orphan", probe_name="__orphan_probe__",
                          seeded_note="人工判讀：測試用的既有審核紀錄"):
    """在獨立暫存目錄建立真實檔案樹供棘輪掃描，絕不寫入 live core/。

    為什麼不用 mock 掃描器：仍讓真實的 scan_repo()/main() 走真實檔案系統，
    驗證「新孤兒會被擋、--update-baseline 會保留人工 triage」；同時徹底消除
    pytest-xdist 並行時污染 core/ 與 test_module_manifest_invariants 競態。
    """
    import json
    import tempfile

    orig_base = ratchet_mod.BASE_DIR
    orig_baseline = ratchet_mod.BASELINE_PATH
    with tempfile.TemporaryDirectory() as td:
        core_dir = os.path.join(td, "core")
        tools_dir = os.path.join(td, "tools")
        os.makedirs(core_dir, exist_ok=True)
        os.makedirs(tools_dir, exist_ok=True)

        with open(os.path.join(core_dir, "used_mod.py"), "w", encoding="utf-8") as f:
            f.write("VALUE = 1\n")
        with open(os.path.join(td, "app.py"), "w", encoding="utf-8") as f:
            f.write("from core.used_mod import VALUE\n")
        with open(os.path.join(core_dir, seeded_name + ".py"), "w", encoding="utf-8") as f:
            f.write("# 既有已審核孤兒\nSEED = 1\n")
        with open(os.path.join(core_dir, probe_name + ".py"), "w", encoding="utf-8") as f:
            f.write("# 合成孤兒探針（無人呼叫）\nVALUE = 42\n")

        seeded_rel = f"core/{seeded_name}"
        seeded_path = f"{seeded_rel}.py"
        probe_rel = f"core/{probe_name}"
        tmp_baseline = os.path.join(tools_dir, "orphan_modules_baseline.json")
        with open(tmp_baseline, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "note": "n",
                    "total": 1,
                    "orphans": {seeded_rel: {"path": seeded_path}},
                    "triage": {seeded_path: seeded_note},
                },
                f,
            )

        ratchet_mod.BASE_DIR = td
        ratchet_mod.BASELINE_PATH = tmp_baseline
        try:
            yield probe_rel, seeded_path, seeded_note, tmp_baseline
        finally:
            ratchet_mod.BASE_DIR = orig_base
            ratchet_mod.BASELINE_PATH = orig_baseline


class TestOrphanModuleRatchet(unittest.TestCase):
    """孤兒模組棘輪不得空轉、不得指向幽靈、不得清空審核紀錄 (2026-10-10)"""

    @classmethod
    def setUpClass(cls):
        cls.ratchet = _load_ratchet_module()
        cls.orphans, cls.stats = cls.ratchet.scan_repo()

    def test_scanner_is_not_vacuous(self):
        """掃描必須真的掃到東西 —— 零個候選模組時的 PASS 是假綠。

        工具的 main() 已經有同樣的 FAIL, 但那是工具的自檢；這裡是獨立的
        斷言, 防止掃描範圍（EXCLUDE_DIRS / SCAN_PACKAGES / 文字檔副檔名）
        被改壞而讓棘輪變成永遠通過。
        """
        self.assertGreater(
            self.stats["files_scanned"], 350,
            f"只掃到 {self.stats['files_scanned']} 個文字檔, 掃描範圍可能設定錯誤")
        self.assertGreater(
            self.stats["candidate_modules"], 100,
            f"只找到 {self.stats['candidate_modules']} 個候選模組, 棘輪可能已空轉")

    def test_baseline_entries_are_not_phantoms(self):
        """baseline 的每一條都必須指向真實存在的模組。

        檔案改名/刪除後若沒同步 baseline, 該條目就再也不會被比對 —— 表面上
        baseline 完好, 實際上少守一個模組。這種腐化不會有任何錯誤訊息。
        """
        import json
        with open(self.ratchet.BASELINE_PATH, "r", encoding="utf-8") as f:
            baseline = json.load(f)["orphans"]
        phantoms = []
        for rel, info in baseline.items():
            rel_path = info.get("path", rel + ".py") if isinstance(info, dict) else rel + ".py"
            if not os.path.exists(os.path.join(BASE_DIR, rel_path.replace("/", os.sep))):
                phantoms.append(rel_path)
        self.assertEqual(
            phantoms, [],
            "baseline 指向不存在的模組（改名或刪除後未同步）:" + "\n".join(phantoms))

    def test_every_baseline_orphan_has_a_human_review_note(self):
        """每個孤兒都必須有人工判讀理由, 且不得停在「待人工審核」。

        棘輪只擋「新增」孤兒；若允許用 --update-baseline 直接收錄一個未判讀的
        模組, 棘輪就會變成一個把技術債合法化的按鈕。此測試讓「未審核」無法
        通過 CI。
        """
        import json
        with open(self.ratchet.BASELINE_PATH, "r", encoding="utf-8") as f:
            triage = json.load(f).get("triage") or {}
        unreviewed = []
        for info in self.orphans.values():
            path = info.get("path")
            note = triage.get(path)
            if not note or self.ratchet.DEFAULT_TRIAGE_NOTE in str(note):
                unreviewed.append(path)
        self.assertEqual(
            unreviewed, [],
            "下列孤兒尚未經人工判讀（或仍停在預設值），請在 baseline 的 triage "
            "寫下處置理由：" + "\n".join(unreviewed))

    def test_build_only_generator_chain_stays_wired(self):
        """建置期產生器的產物鏈不得被「清理孤兒」時誤斷。

        `core/pure_factors_engine.py` 是棘輪永遠會列出的孤兒（沒有任何生產
        import 它），但它是**建置期產生器**：
            tools/build_factor_benchmarks.py → data/pure_factor_benchmarks.json
            → api/routers/terminal.py 的 /api/terminal/factors/pure_benchmarks
        所以「棘輪說它是孤兒」不等於「可以刪」。這條把三方契約鎖在一起：
        產生器仍 import 它、產物檔名兩邊一致、且生產路由真的在讀該檔。
        任何一環被單向改掉都不會在別的地方報錯 —— 只會靜默回傳 pending。
        """
        builder = open(os.path.join(BASE_DIR, "tools", "build_factor_benchmarks.py"),
                       encoding="utf-8").read()
        self.assertIn("from core.pure_factors_engine import PureFactorsBacktester", builder,
                      "build_factor_benchmarks 不再使用 pure_factors_engine，"
                      "triage 的『建置期產生器』判定需重新檢視")

        engine = os.path.join(BASE_DIR, "core", "pure_factors_engine.py")
        self.assertTrue(os.path.exists(engine),
                        "pure_factors_engine 被刪除，但建置器仍在 import 它")
        self.assertIn("PureFactorsBacktester",
                      open(engine, encoding="utf-8").read())

        router = open(os.path.join(BASE_DIR, "api", "routers", "terminal.py"),
                      encoding="utf-8").read()
        for token in ("pure_factor_benchmarks.json",
                      "/api/terminal/factors/pure_benchmarks"):
            self.assertIn(token, router, f"生產路由不再引用 {token} —— 產物鏈斷了，"
                                          f"但不會有任何錯誤訊息")

    def test_new_orphan_fails_the_ratchet(self):
        """注入一個真的沒人呼叫的模組 → 棘輪必須以 exit 1 觸發。"""
        with _isolated_orphan_repo(self.ratchet) as (token, _seeded, _note, _bp):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = self.ratchet.main([])
            out = buf.getvalue()
        self.assertEqual(rc, 1, f"新孤兒未被擋下，輸出:\n{out}")
        self.assertIn(token, out, f"輸出未指出被擋下的模組:\n{out}")

    def test_update_baseline_preserves_human_triage(self):
        """--update-baseline 必須沿用人工 triage, 並標記新孤兒為待審核。

        舊行為是重建 payload → triage 整塊消失。這裡在隔離的真實檔案樹對
        真實的 main() 驗證：既有審核紀錄逐字保留, 且新收錄的孤兒被標上
        DEFAULT_TRIAGE_NOTE（讓「未審核」在檔案裡看得見）。
        """
        import json

        with _isolated_orphan_repo(self.ratchet) as (token, reviewed_path, note, tmp_baseline):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = self.ratchet.main(["--update-baseline"])
            self.assertEqual(rc, 0, f"更新 baseline 失敗，輸出:\n{buf.getvalue()}")

            with open(tmp_baseline, "r", encoding="utf-8") as f:
                written = json.load(f)

            # 既有審核紀錄逐字保留
            self.assertEqual(written["triage"].get(reviewed_path), note,
                             "--update-baseline 覆寫掉了人工審核紀錄")
            # 新孤兒被明確標示為待審核, 不是留白
            self.assertIn(token + ".py", written["triage"],
                          "新孤兒未被寫入 triage，未審核狀態將無法被看見")
            self.assertEqual(
                written["triage"][token + ".py"],
                self.ratchet.DEFAULT_TRIAGE_NOTE)
            # baseline 的 orphans 以「不含 .py 的模組路徑」為鍵
            self.assertIn(token, written["orphans"],
                          "新孤兒未被收錄進 baseline")

            # 收錄後（尚待人工判讀）棘輪本身必須恢復 PASS,
            # 否則無法區分「棘輪壞掉」與「真的有新孤兒」。
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = self.ratchet.main([])
            self.assertEqual(rc2, 0, f"收錄後仍 FAIL，輸出:\n{buf2.getvalue()}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
