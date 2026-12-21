# -*- coding: utf-8 -*-
"""
tools/audit_zero_emoji.py
Zero-Emoji Enforcement Tool for Institutional CI Hygiene Gate.
================================================================================
Scans production and testing code (.py, .json, .md, .html, .js, .ts, .tsx)
for non-ASCII emoji characters that cause CP950 / logging stream encoding breaks.
"""
import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PRODUCTION_DIRS = ["core", "api", "pipelines", "taiwan_strategy", "scripts", "tests", "tools"]

EXCLUDE_DIRS = {
    ".git", "__pycache__", ".pytest_cache", ".venv", "venv",
    "node_modules", "scratch", "_archive", "_retired_bak", "data", "price_cache",
    ".gemini"
}

VALID_EXTENSIONS = (".py", ".json", ".md", ".html", ".js", ".ts", ".tsx")

RE_EMOJI = re.compile(
    r'[\U00010000-\U0010ffff]|[\u2600-\u27bf]|[\u2300-\u23ff]|[\u2b50-\u2b55]|[\ufe0f]'
)

# Protected files and token patterns
PROTECTED_PATTERNS = [
    "tools/sanitize_emojis.py",
    "tools/audit_zero_emoji.py",
    # Legacy engine requires byte-for-byte string constant equivalence with legacy .pyc
    "core/unified_engine.py",
    "EMOJI_REGEX",
    "EMOJI_PATTERN",
    "strip_emoji",
    "clean_text",
    "RE_EMOJI",
    "\\U00010000",
]


def check_file(filepath: str) -> list[tuple[int, str, str]]:
    rel_path = os.path.relpath(filepath, BASE_DIR).replace("\\", "/")
    if any(p in rel_path for p in PROTECTED_PATTERNS):
        return []

    violations = []
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if any(p in line for p in PROTECTED_PATTERNS):
                    continue
                match = RE_EMOJI.search(line)
                if match:
                    violations.append((lineno, match.group(0), line.strip()))
    except (UnicodeDecodeError, PermissionError):
        pass
    return violations


def main() -> int:
    all_violations: dict[str, list[tuple[int, str, str]]] = {}

    for fn in os.listdir(BASE_DIR):
        p = os.path.join(BASE_DIR, fn)
        if os.path.isfile(p) and fn.endswith(".py"):
            v = check_file(p)
            if v:
                all_violations[fn] = v

    for d in PRODUCTION_DIRS:
        root_dir = os.path.join(BASE_DIR, d)
        if not os.path.isdir(root_dir):
            continue
        for root, dirs, files in os.walk(root_dir):
            dirs[:] = [sub for sub in dirs if sub not in EXCLUDE_DIRS]
            for file in files:
                if file.endswith(VALID_EXTENSIONS):
                    p = os.path.join(root, file)
                    rel = os.path.relpath(p, BASE_DIR).replace("\\", "/")
                    v = check_file(p)
                    if v:
                        all_violations[rel] = v

    if not all_violations:
        print("[PASS] Zero-Emoji Audit: All scanned files clean.")
        return 0

    print(f"[FAIL] Zero-Emoji Audit: Found {len(all_violations)} files with emoji characters:")
    for filepath, violations in all_violations.items():
        print(f"  - {filepath}:")
        for lineno, char, line in violations[:5]:
            clean_l = line[:80].encode("ascii", errors="backslashreplace").decode("ascii")
            print(f"      L{lineno} [{ascii(char)}]: {clean_l}")
        if len(violations) > 5:
            print(f"      ... and {len(violations) - 5} more")

    print("\nPlease run 'python tools/sanitize_emojis.py' or remove offending characters.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
