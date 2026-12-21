#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""掃描股票池, 找出「現價落在進場區內」的股票(可當下進場, 展示 V2 ATR追蹤效果)
用法: python3 scan_in_zone.py [--limit N] [--sat]
"""
import os, sys, json, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tw_technical as ta
import entryzone_v4 as ez
import patterns as pt

# 看跌三角/楔形 關鍵字
_BEAR_MARKERS=("下降三角","上升楔形","跌破","下跌中繼","看跌")

def main():
    lim = 300
    incl_sat = True
    for a in sys.argv:
        if a.startswith("--limit="):
            lim = int(a.split("=")[1])
        if a == "--core":
            incl_sat = False
    d = json.load(open("data/universe.json"))
    pool = (d.get("core") or []) + (d.get("satellite") or []) if incl_sat else (d.get("core") or [])
    # 去重、截斷
    seen = {}
    for s in pool:
        if s["code"] not in seen:
            seen[s["code"]] = s
    pool = list(seen.values())[:lim]

    in_zone = []
    bear_list = []
    errors = []
    t0 = time.time()
    for i, s in enumerate(pool):
        sym = f'{s["code"]}{s["board"]}'
        try:
            dates, o, h, l, c, v = ta.fetch_ohlcv(sym, "6mo")
            c = ta.clean(c); h = ta.clean(h); l = ta.clean(l)
            if not c or len(c) < 30:
                continue
            # 只用最近 90 根(6mo 資料但有時含 None)
            n = min(90, len(c))
            z = ez.entry_zone_v4(o[-n:], h[-n:], l[-n:], c[-n:], v[-n:] if v else None,
                                 price=c[-1], use_120=False)
            if not z:
                continue
            price = c[-1]
            el, eh = z["entry_low"], z["entry_high"]
            # 只偵測看跌的三角/楔形(提醒:即使進場區內也可能有結構陷阱)
            _bear_note=""
            try:
                _cont=pt.detect_continuation(h[-90:],l[-90:],c[-90:])
                _bear=[ct for ct in _cont if any(m in ct.get("type","") or m in ct.get("dir","") for m in _BEAR_MARKERS)]
                if _bear:
                    _bear_note=" [WARN]看跌形態: " + "、".join(ct["type"] for ct in _bear)
                    bear_list.append((s["code"], s.get("name", sym), "、".join(ct["type"] for ct in _bear)))
            except Exception:
                pass
            if el <= price <= eh:  # 現價在進場區內
                in_zone.append({
                    "code": s["code"], "name": s.get("name", sym),
                    "price": price, "entry_low": el, "entry_high": eh,
                    "stop": z.get("stop"), "rr": z.get("rr"),
                    "strength": z.get("support_strength"),
                    "types": z.get("support_types", []),
                    "vp_poc": z.get("vp_poc"),
                    "bear": _bear_note,
                })
        except Exception as e:
            errors.append((sym, str(e)[:50]))
        # 輕量節流
        if (i + 1) % 25 == 0:
            time.sleep(0.3)
    dt = time.time() - t0

    print(f"掃描 {len(pool)} 檔, 耗時 {dt:.0f}s, 現價在進場區內 {len(in_zone)} 檔\n")
    in_zone.sort(key=lambda x: -(x["rr"] or 0))
    for z in in_zone:
        name = z["name"]
        poc = f" | POC {z['vp_poc']}" if z["vp_poc"] else ""
        bear = z.get("bear", "")
        warn = f"\n        {bear}" if bear else ""
        print(f"{z['code']} {name:8s} 現價{z['price']:.1f} 進場區[{z['entry_low']}~{z['entry_high']}] "
              f"止損{z['stop']} RR={z['rr']} 強度{z['strength']} {z['types']}{poc}{warn}")
    if errors:
        print(f"\n[WARN] 抓取失敗 {len(errors)} 檔: {[e[0] for e in errors[:8]]}")
    # ── 看跌形態警示清單 (三角/楔形看跌, 提醒勿只看進場區) ──
    if bear_list:
        print(f"\n[空] 看跌形態警示 (掃描池 {len(bear_list)} 檔):")
        for code, name, typ in bear_list:
            print(f"   {code} {name:8s} [WARN] {typ}")

if __name__ == "__main__":
    main()
