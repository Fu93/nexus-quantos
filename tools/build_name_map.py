#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_name_map.py — 建立官方「代碼↔名稱」映射 (純標準庫)
================================================================
來源: TWSE(上市 967) + TPEx(上櫃 857) 官方 OpenAPI 財報/公司基本資料。
產出: data/name_map.json {"code": {name, board}} — 供 analyze 做「代碼↔名稱校驗」。

用途(2026-08-18): 量化規範要求確保股價/名稱/代碼絕對正確 → 加一層硬校驗,
  輸入代碼即顯示官方名稱, 代碼錯/不存在當場警示。
用法: python3 build_name_map.py   (可加進 cron 定期更新)
"""
import json, ssl, os, sys, urllib.request

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, 'data')
CTX = ssl._create_unverified_context()

def http_json(url, timeout=25):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    return json.loads(urllib.request.urlopen(req, timeout=timeout, context=CTX).read())

def main():
    name_map = {}
    # 上市 (t187ap06_L_ci: 含公司代號+公司名稱, 覆蓋最廣)
    try:
        rows = http_json('https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci')
        for r in rows:
            c = str(r.get('公司代號', '')).strip(); n = r.get('公司名稱')
            if c and n: name_map[c] = {'name': n, 'board': '.TW'}
        print(f'上市: {len(rows)} 檔')
    except Exception as e:
        print(f'上市抓取失敗: {e}')
    # 上櫃 (mopsfin_t187ap06_O_ci)
    try:
        rows = http_json('https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_ci')
        for r in rows:
            c = str(r.get('SecuritiesCompanyCode', '')).strip(); n = r.get('CompanyName')
            if c and n and c not in name_map:   # 上市優先, 避免代碼衝突
                name_map[c] = {'name': n, 'board': '.TWO'}
        print(f'上櫃: {len(rows)} 檔')
    except Exception as e:
        print(f'上櫃抓取失敗: {e}')

    # 3. 雙向融合: 讀取官方 34 類法定產業資料庫 (補齊金融保險、投控與特種上市櫃標的)
    sec_path = os.path.join(DATA, 'stock_official_sectors.json')
    if os.path.exists(sec_path):
        try:
            with open(sec_path, 'r', encoding='utf-8') as f:
                sec_data = json.load(f)
            sec_added = 0
            for c, info in sec_data.items():
                if c not in name_map and info.get('name'):
                    name_map[c] = {'name': info['name'], 'board': info.get('board', '.TW')}
                    sec_added += 1
            print(f'官方產業資料庫補充融合: {sec_added} 檔 (含金融控股與銀行等全體上市櫃公司)')
        except Exception as e:
            print(f'[WARN] 官方產業資料庫融合失敗: {e}')

    # 按代碼字母排序保持乾淨一致
    name_map = {k: name_map[k] for k in sorted(name_map.keys())}

    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, 'name_map.json'), 'w', encoding='utf-8') as f:
        json.dump(name_map, f, ensure_ascii=False, indent=1)
    print(f'[OK] 完成: 共 {len(name_map)} 檔代碼↔名稱映射 → data/name_map.json')
    for probe in ('2330', '3231', '6907', '3017'):
        if probe in name_map:
            print(f'  抽查 {probe}: {name_map[probe]["name"]} ({name_map[probe]["board"]})')

if __name__ == '__main__':
    sys.exit(main())
