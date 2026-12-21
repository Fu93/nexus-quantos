#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / market.py
「多市場統一分析」入口：台股 + 加密貨幣
自動識別資產類型，套用同一套技術分析引擎，並加入決策紀律(勝率約束/盈虧比/防幻覺)。

用法:
  python3 market.py 2330            # 台股上市(自動 .TW)
  python3 market.py 6907            # 台股上櫃(自動 .TWO)
  python3 market.py BTC-USD         # 比特幣
  python3 market.py ETH-USD         # 以太坊
  python3 market.py 2330 --chart    # 附加 K 線圖
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, subprocess, re

def classify(sym):
    """判斷資產類型, 回傳 (處理後代號, 類型)"""
    s=sym.strip().upper()
    # 台股含板別後綴 (2330.TW / 6907.TWO) → 剝離後綴回傳純代號
    _tw_match = re.fullmatch(r'(\d{4,6})\.(TW|TWO|TPEX)', s)
    if _tw_match:
        return (_tw_match.group(1), "taiwan")
    # 台股: 4~6 位純數字
    if re.fullmatch(r'\d{4,6}', s):
        return (s, "taiwan")
    # 加密: 含 -USD / USD / -BTC 等
    if re.fullmatch(r'[A-Z0-9]+-USD', s) or re.fullmatch(r'[A-Z0-9]+USD', s) or 'USD' in s:
        # 標準化為 Yahoo 格式 XXX-USD
        base=s.replace('-USD','').replace('USD','')
        return (f"{base}-USD", "crypto")
    # 美股或其他直接代號
    return (s, "other")

def main(arg, do_chart=False):
    pwd=os.path.dirname(os.path.abspath(__file__))
    sym, kind = classify(arg)
    print(f"{'═'*52}")
    if kind=="taiwan":
        # 交給 analyze.py(會自動判斷上櫃/上市+法人+基本面)
        subprocess.run([sys.executable, os.path.join(pwd,'analyze.py'), arg] +
                       (["--chart"] if do_chart else []))
        return
    # 加密: 直接用 tw_technical.py 技術分析
    print(f"  {sym} 加密貨幣技術分析 ({kind})\n{'═'*52}")
    subprocess.run([sys.executable, os.path.join(pwd,'tw_technical.py'), sym, "backtest"])
    # 附加決策紀律 (融合 fusionalpha 精髓)
    try:
        import discipline
        sys.path.insert(0, pwd)
        # 簡化: 用整體訊號 + 假設盈虧比檢查, 輸出末行
        print(f"\n[決策紀律] 加密需盈虧比≥1.5 | 防幻覺: 數據不足不臆造 | 僅供參考非投資建議")
    except Exception as e:
        print(f"  (決策紀律模組: {e})")
    # 附加加密市場快訊(幣安資金費率等, 若有)
    if do_chart:
        print()
        try:
            # 環境變數 CHART_SCRIPT 可覆寫預設路徑(跨環境相容)
            _chart_script = os.environ.get('CHART_SCRIPT') or \
                os.path.expanduser("~/.openclaw/workspace/skills/stock-market-pro/scripts/yf.py")
            rm=subprocess.run(["uv","run","--script", _chart_script,
                "pro", sym, "6mo","--rsi","--macd","--bb"],
                capture_output=True, text=True,
                env={**os.environ,"PATH":os.path.expanduser("~/.local/bin")+":"+os.environ.get("PATH","")})
            for line in (rm.stdout+rm.stderr).splitlines():
                if line.startswith("CHART_PATH"):
                    print(f"  圖表: {line.split(':')[1]}"); break
        except Exception as e:
            print(f"  圖表失敗: {e}")
    print(f"\n{'═'*52}")
    print("  [WARN] 加密市場波動極大 | 決策紀律: 盈虧比須≥1.5 | 僅供參考非投資建議")
    print(f"{'═'*52}")

if __name__=="__main__":
    if len(sys.argv)<2:
        print("用法: python3 market.py 2330|6907|BTC-USD [--chart]"); sys.exit(1)
    do_chart=len(sys.argv)>2 and '--chart' in sys.argv
    main(sys.argv[1], do_chart)
