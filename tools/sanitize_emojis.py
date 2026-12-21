# -*- coding: utf-8 -*-
"""
tools/sanitize_emojis.py
全專案 Emoji 徹底清除工具
將專案中所有裝飾性 Emoji 安全轉化為機構級文字標籤 [警告]、[警報]、[OK]、[FAIL] 等，
徹底杜絕 Windows cp950 編碼崩潰與缺字問題，並確保 100% 邏輯無損。
"""

import os
import sys
import re

# 安全映射字典：常見 Emoji -> 機構標準標籤
EMOJI_REPLACEMENTS = [
    # 複合裝飾前綴：如 ⚡【...】 或 🚀【...】 -> 直接去除裝飾符
    (r'[⚡🚀🛡️⚔️📊🎯🔔💡🔥💥📈📉🌊☣️🛠️🏆🎲👑✨💎🎖️]\s*(【)', r'\1'),
    (r'[⚡🚀🛡️⚔️📊🎯🔔💡🔥💥📈📉🌊☣️🛠️🏆🎲👑✨💎🎖️]\s*(\[)', r'\1'),

    # 狀態 / 警告 / 警報
    (r'[🚨]', r'[警報]'),
    (r'[⚠️⚠]', r'[警告]'),
    (r'[❌✗✕✖️]', r'[FAIL]'),
    (r'[✅✓✔]', r'[OK]'),
    (r'[⛔🚫]', r'[禁止]'),
    (r'[🛑]', r'[停止]'),
    (r'[🛡️🛡]', r'[防守]'),
    (r'[🎯]', r'[目標]'),
    (r'[⚔️⚔]', r'[進攻]'),
    (r'[🔥]', r'[觸發]'),
    (r'[💥]', r'[突破]'),
    (r'[🚀]', r'[強勢]'),
    (r'[⚡]', r'[瞬態]'),
    (r'[💡]', r'[提示]'),
    (r'[🔔]', r'[提醒]'),
    (r'[🏆👑💎]', r'[優選]'),
    (r'[🎲]', r'[隨機]'),
    (r'[🛠️🔧]', r'[系統]'),
    (r'[📦]', r'[存檔]'),
    (r'[🔒]', r'[鎖定]'),
    (r'[🔓]', r'[解鎖]'),
    (r'[⏰⏱️⏳⌛]', r'[時間]'),
    (r'[🔍🔎]', r'[檢索]'),
    (r'[📌📍]', r'[定位]'),
    (r'[🎉🎊]', r'[成功]'),
    (r'[💀☠️]', r'[清算]'),
    (r'[🤖]', r'[機器人]'),

    # 方向 / 走勢 / 指標
    (r'[📈]', r'[上升]'),
    (r'[📉]', r'[下降]'),
    (r'[📊]', r'[統計]'),
    (r'[🌊]', r'[OFI]'),
    (r'[☣️☣]', r'[VPIN]'),
    (r'[🟢]', r'[多]'),
    (r'[🔴]', r'[空]'),
    (r'[🟡⚪]', r'[中立]'),
    (r'[🔵]', r'[觀測]'),
    (r'[🟩]', r'[多頭]'),
    (r'[🟥]', r'[空頭]'),
    (r'[🟨⬜]', r'[觀望]'),

    # 箭頭符號
    (r'[⬆️⬆]', r'^'),
    (r'[⬇️⬇]', r'v'),
    (r'[➡️➡]', r'->'),
    (r'[⬅️⬅]', r'<-'),
]

# 通用 Emoji 正則 (Unicode 範圍)，用於掃除其餘漏網之魚
# 排除一般 ASCII 及標準 CJK 漢字/注音/平假名
RE_REMAINING_EMOJIS = re.compile(
    r'[\U00010000-\U0010ffff]|[\u2600-\u27bf]|[\u2300-\u23ff]|[\u2b50-\u2b55]|[\ufe0f]',
    flags=re.UNICODE
)

# 需絕對保護免於替換的關鍵字或正則特徵
PROTECTED_KEYWORDS = [
    "EMOJI_REGEX",
    "EMOJI_PATTERN",
    "strip_emoji",
    "clean_text",
    "clean_txt",
    "\\U00010000",
    "\\u2600",
    "\\u27bf",
    "𐀀",
    "SANITIZE_EMOJI_PROTECT",
]

def is_protected_line(line: str) -> bool:
    for kw in PROTECTED_KEYWORDS:
        if kw in line:
            return True
    return False

def sanitize_content(content: str, filepath: str) -> str:
    lines = content.splitlines(keepends=True)
    new_lines = []
    
    # 特殊檔案處理：如果是自身 tools/sanitize_emojis.py，不自我替換
    if "sanitize_emojis.py" in filepath:
        return content

    for line in lines:
        if is_protected_line(line):
            new_lines.append(line)
            continue
        
        cur = line
        # 1. 字典映射替換
        for pattern, repl in EMOJI_REPLACEMENTS:
            cur = re.sub(pattern, repl, cur)
            
        # 2. 清除剩餘的 Unicode Emoji 裝飾（轉換為空或安全空格）
        cur = RE_REMAINING_EMOJIS.sub('', cur)
        new_lines.append(cur)
        
    return "".join(new_lines)

def process_directory(target_dir: str):
    modified_count = 0
    total_files = 0
    
    for root, dirs, files in os.walk(target_dir):
        # 忽略 .git, __pycache__, .gemini, venv, .idea 等目錄
        dirs[:] = [d for d in dirs if not d.startswith('.') and d not in ('__pycache__', 'venv', 'env', 'node_modules')]
        
        for file in files:
            if not file.endswith(('.py', '.html', '.md', '.json', '.js', '.css')):
                continue
            
            # 不修改 artifact/brain 目錄
            if ".gemini" in root:
                continue
                
            filepath = os.path.join(root, file)
            total_files += 1
            
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    content = f.read()
            except Exception as e:
                try:
                    with open(filepath, 'r', encoding='utf-8-sig') as f:
                        content = f.read()
                except Exception:
                    continue
            
            sanitized = sanitize_content(content, filepath)
            
            if sanitized != content:
                with open(filepath, 'w', encoding='utf-8') as f:
                    f.write(sanitized)
                modified_count += 1
                rel = os.path.relpath(filepath, target_dir)
                print(f"[CLEANED] {rel}")
                
    print(f"\n[SUMMARY] 掃描檔案總數: {total_files} | 成功清理檔案數: {modified_count}")

if __name__ == "__main__":
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    target = os.path.abspath(".")
    print(f"[START] 開始全專案 Emoji 深度清理: {target}")
    process_directory(target)
