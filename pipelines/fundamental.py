#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / fundamental.py
「基本面 + 法人」抓取模組 — 供 pipeline 深度分析(階段4)用

資料來源(同 analyze.py):
  上市: TWSE BWIBBU_ALL(本益比/殖利率/淨值比) + T86(法人買賣超)
  上櫃: TPEx tpex_mainboard_peratio_analysis + tpex_3insti_daily_trading

用法(程式內呼叫):
  import fundamental as fund
  fd = fund.get_fundamental('2330')   # → dict 或 None
  inst = fund.get_institutional('2330')  # → dict 或 None

供 pipeline 納入信心評分: 基本面(本益比/殖利率) + 法人(外資/投信買賣超)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import json, urllib.request, ssl

def _ctx():
    c=ssl.create_default_context(); c.check_hostname=False; c.verify_mode=ssl.CERT_NONE
    return c

def _http(url):
    req=urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0'})
    if 'tpex.org.tw' in url:
        with urllib.request.urlopen(req, timeout=15, context=_ctx()) as r:
            return json.loads(r.read().decode('utf-8'))
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)

def _http_short(url, timeout=3):
    """短超時抓取, 用於法人等非關鍵資料, 避免拖累 pipeline"""
    req=urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)

def _num(x):
    try:
        s=str(x).replace(',','').replace('－','-').replace('%','').strip()
        if s in ('','-','－','N/A'): return None
        return float(s)
    except Exception:
        return None

import json, urllib.request, ssl, os, time

# ── board_of 快取: 同一 session 內只抓一次 TPEx 上櫃列表 ──
_TWO_CODES=None
def _load_two_codes():
    global _TWO_CODES
    if _TWO_CODES is not None: return _TWO_CODES
    try:
        d=_http("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes")
        _TWO_CODES={x.get('SecuritiesCompanyCode') for x in d}
    except Exception:
        _TWO_CODES=set()
    return _TWO_CODES

def board_of(code):
    return ".TWO" if code in _load_two_codes() else ".TW"

def get_fundamental(code):
    """回傳 dict: pe/yield/pb 或 None(抓不到)"""
    board=board_of(code)
    try:
        if board==".TWO":
            pe=_http(f"https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis")
            row=next((x for x in pe if x.get('SecuritiesCompanyCode')==code), None)
            if row:
                return {"pe":_num(row.get('PriceEarningRatio')),
                        "yield":_num(row.get('YieldRatio')),
                        "pb":_num(row.get('PriceBookRatio'))}
        else:
            d=_http("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL")
            row=next((x for x in d if x.get('Code')==code), None)
            if row:
                return {"pe":_num(row.get('PEratio')),
                        "yield":_num(row.get('DividendYield')),
                        "pb":_num(row.get('PBratio'))}
    except Exception:
        pass
    return None

def get_institutional(code):
    """回傳 dict: 外資買賣超/投信(自營)/合計(股或張) 或 None"""
    board=board_of(code)
    try:
        if board==".TWO":
            d=_http("https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading")
            row=next((x for x in d if x.get('SecuritiesCompanyCode')==code), None)
            if row:
                fk=_num(row.get('ForeignInvestorsIncludeMainlandAreaInvestors-Difference') or
                        row.get('ForeignInvestorsInclude MainlandAreaInvestors-Difference'))
                tk=_num(next((v for k,v in row.items() if k.strip()=='Dealers-Difference'), None))
                tot=_num(row.get('TotalDifference'))
                return {"foreign":fk, "dealer":tk, "total":tot}
        else:
            # 上市: 只抓當日 T86, 短超時(3s), 失敗回 None 不拖累
            from datetime import date
            day=date.today().strftime('%Y%m%d')
            try:
                d=_http_short(f"https://www.twse.com.tw/fund/T86?response=json&date={day}&selectType=ALLBUT0999")
                if d.get('stat')=='OK' and d.get('data'):
                    r=next((x for x in d['data'] if x and x[0]==code), None)
                    if r:
                        fld=d['fields']
                        def gv(nm):
                            return _num(r[fld.index(nm)]) if nm in fld else None
                        return {"foreign":gv('外陸資買賣超股數(不含外資自營商)'),
                                "dealer":None,
                                "total":gv('三大法人買賣超股數')}
            except Exception:
                pass
    except Exception:
        pass
    return None

if __name__=="__main__":
    import sys
    if len(sys.argv)<2: print("用法: python3 fundamental.py 2330"); sys.exit(1)
    code=sys.argv[1]
    fd=get_fundamental(code); inst=get_institutional(code)
    print(f"{code} 基本面: {fd}")
    print(f"{code} 法人: {inst}")
