#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / analyze.py
「三大源綜合分析」一鍵指令：輸入台股代號 → 基本面 + 法人 + 技術面 + 持續/反轉形態 + 整合研判

用法:
  python3 analyze.py 2330     # 上市
  python3 analyze.py 6907     # 上櫃 (自動判斷 .TW/.TWO)
  python3 analyze.py 6907 --chart   # 附加 K 線圖(需 stock-market-pro + uv)
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, json, urllib.request, subprocess
import ssl
import structure_filter as sf

# TPEx 官方 API 的 SSL 憑證在部分環境驗證失敗(缺 Subject Key Identifier), 用 curl 或忽略驗證
_ctx = ssl.create_default_context()
_ctx.check_hostname = False
_ctx.verify_mode = ssl.CERT_NONE

def http_get(url):
    """用 urllib 但忽略 SSL 驗證 (TPEx 憑證相容問題)"""
    req = urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=15, context=_ctx) as r:
        return r.read().decode('utf-8')

def detect_board(code):
    """判斷上市(.TW)/上櫃(.TWO)。加密代號(含-如BTC-USD)不加後綴, 回 None"""
    if '-' in code:  # 加密(如 BTC-USD/ETH-USD)
        return None
    try:
        pwd = os.path.dirname(os.path.abspath(__file__))
        pf = os.path.join(os.path.dirname(pwd), 'data', 'name_map.json')
        if os.path.exists(pf):
            with open(pf, encoding='utf-8') as f:
                nm = json.load(f)
            if code in nm and nm[code].get('board'):
                return nm[code]['board']
    except Exception:
        pass
    url=f"https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
    try:
        d=json.loads(http_get(url))
        if any(x.get('SecuritiesCompanyCode')==code for x in d): return ".TWO"
    except Exception as _e:
        print(f"[WARN] TPEx 主板即期行情查詢失敗({type(_e).__name__}): {_e}")
    return ".TW"

def fetch_tpex(path, code, key):
    """TPEx 官方 openapi。容錯(MEMORY 2026-08-18): API連線不穩時回傳 None 而非中斷。"""
    try:
        url=f"https://www.tpex.org.tw/openapi/v1/{path}"
        d=json.loads(http_get(url))
        return next((x for x in d if x.get(key)==code), None)
    except Exception:
        return None

def fetch_twse(path, code):
    try:
        url=f"https://openapi.twse.com.tw/v1/{path}"
        d=json.loads(http_get(url))
        return next((x for x in d if x.get('Code')==code), None)
    except Exception:
        return None

def num(x):
    return float(str(x).replace(',','').replace('－','-').strip()) if x and str(x).strip() not in ('-','－','') else None

def _analyze_header(code, is_crypto, board, sym, label, pwd):
    try:
        _nm = {}
        _pf = os.path.join(os.path.dirname(pwd), 'data', 'name_map.json')
        if os.path.exists(_pf):
            _nm = json.load(open(_pf, encoding='utf-8'))
        if is_crypto:
            print(f"  [定位] {code} (加密資產)")
        elif code in _nm:
            print(f"  [定位] {code} = {_nm[code]['name']} ({_nm[code]['board']})")
        else:
            print(f"  [WARN] {code} 不在官方 name_map(1824檔) 中 — 可能代碼錯誤或極冷門!")
    except Exception:
        pass
    print(f"{'═'*50}\n  {code} 綜合分析 ({label}, {sym})\n{'═'*50}")

def _analyze_technical(sym, pwd, do_multi):
    print(f"\n[技術分析]")
    r = subprocess.run([sys.executable, os.path.join(pwd, 'tw_technical.py'), sym, "backtest"],
                       capture_output=True, text=True, encoding='utf-8', errors='replace')
    tech_out = r.stdout if r.returncode == 0 else r.stderr
    print(tech_out.strip() if tech_out else "")
    if do_multi:
        print(f"\n[多週期共振]")
        rm = subprocess.run([sys.executable, os.path.join(pwd, 'multiframe.py'), sym],
                            capture_output=True, text=True, encoding='utf-8', errors='replace')
        tech_multi = rm.stdout if rm.returncode == 0 else rm.stderr
        print(tech_multi.strip() if tech_multi else "")

def _analyze_fundamentals(code, board, is_crypto, pwd):
    if is_crypto:
        print("  (加密資產無傳統基本面/本益比, 以技術面為主)")
        return None, None, None

    _syn_pe = None; _syn_yield = None; _syn_pb = None
    if board == '.TWO':
        pe = fetch_tpex('tpex_mainboard_peratio_analysis', code, 'SecuritiesCompanyCode')
        q = fetch_tpex('tpex_mainboard_daily_close_quotes', code, 'SecuritiesCompanyCode')
        info = fetch_tpex('mopsfin_t187ap03_O', code, 'SecuritiesCompanyCode')
        if pe:
            print(f"  本益比 {pe.get('PriceEarningRatio')} | 殖利率 {pe.get('YieldRatio')}% | 淨值比 {pe.get('PriceBookRatio')}")
            try: _syn_pe = float(str(pe.get('PriceEarningRatio')).replace(',', '').strip())
            except (ValueError, TypeError): _syn_pe = None
            try: _syn_yield = float(str(pe.get('YieldRatio')).replace('%', '').strip())
            except (ValueError, TypeError): _syn_yield = None
            try: _syn_pb = float(str(pe.get('PriceBookRatio')).replace(',', '').strip())
            except (ValueError, TypeError): _syn_pb = None
        if q: print(f"  收盤 {q.get('Close')} ({q.get('Change','').strip()}) | 開{q.get('Open')} 高{q.get('High')} 低{q.get('Low')}")
        if info:
            print(f"  公司 {info.get('CompanyName')} | 董事長 {info.get('Chairman')} | 產業代碼 {info.get('SecuritiesIndustryCode')}")
        try:
            rev = fetch_tpex('mopsfin_t187ap05_O', code, '公司代號')
            if rev:
                def to_int(x):
                    try: return int(str(x).replace(',', '').strip() or 0)
                    except (ValueError, TypeError): return 0
                def fmt(x):
                    try: return float(str(x).replace('%', '').strip())
                    except (ValueError, TypeError): return None
                cur = to_int(rev.get('營業收入-當月營收'))
                cum = to_int(rev.get('累計營業收入-當月累計營收'))
                ym = rev.get('資料年月')
                yoy = fmt(rev.get('營業收入-去年同月增減(%)'))
                mom = fmt(rev.get('營業收入-上月比較增減(%)'))
                cumpct = fmt(rev.get('累計營業收入-前期比較增減(%)'))
                yoy_s = f"年增{yoy:.1f}%" if yoy is not None else "年增N/A"
                mom_s = f"月增{mom:.1f}%" if mom is not None else ""
                cum_s = f"累計{cum/100000:.2f}億" if cum else ""
                cum_pct_s = f"年增{cumpct:.1f}%" if cumpct is not None else ""
                print(f"  營收({ym}月) 當月{cur/100000:.2f}億 {mom_s} {yoy_s} | {cum_s} {cum_pct_s}")
        except Exception as e:
            print(f"  (營收抓取失敗: {e})")
    else:
        pe = fetch_twse('exchangeReport/BWIBBU_ALL', code)
        if pe:
            print(f"  本益比 {pe.get('PEratio')} | 殖利率 {pe.get('DividendYield')}% | 淨值比 {pe.get('PBratio')}")
            try: _syn_pe = float(str(pe.get('PEratio')).replace(',', '').strip())
            except (ValueError, TypeError): _syn_pe = None
            try: _syn_yield = float(str(pe.get('DividendYield')).replace('%', '').strip())
            except (ValueError, TypeError): _syn_yield = None
            try: _syn_pb = float(str(pe.get('PBratio')).replace(',', '').strip())
            except (ValueError, TypeError): _syn_pb = None

    try:
        import importlib.util as _ilu
        _sp = _ilu.spec_from_file_location("external_data", os.path.join(pwd, 'external_data.py'))
        _ed = _ilu.module_from_spec(_sp); _sp.loader.exec_module(_ed)
        if _ed._token():
            _rt = _ed.realtime_snapshot(code)
            if _rt:
                _chg = _rt['change_price']; _cr = _rt['change_rate']
                print(f"  [FinMind即時] {_rt['close']} ({'' if _chg is None else _chg} {'' if _cr is None else str(_cr)+'%'}) 開{_rt['open']} 高{_rt['high']} 低{_rt['low']} 量比{_rt['volume_ratio']}")
                print(f"              買{_rt['buy_price']}x{_rt['buy_volume']} 賣{_rt['sell_price']}x{_rt['sell_volume']}")
            _fin = _ed.financial_statement(code)
            if _fin:
                _e = _fin['EPS']; _r = _fin['Revenue']; _n = _fin['IncomeAfterTaxes']
                def _fmtnum(x):
                    return f"{x/100000000:.2f}億" if x is not None else "N/A"
                print(f"  [FinMind財報] {_fin['date']} EPS {_e if _e is not None else 'N/A'} | 營收{_fmtnum(_r)} 稅後淨利{_fmtnum(_n)}")
    except Exception:
        pass
    return _syn_pe, _syn_yield, _syn_pb

def _analyze_institutional(code, board):
    _syn_inst = None
    print(f"\n[法人動向]")
    if board == '.TWO':
        inst = fetch_tpex('tpex_3insti_daily_trading', code, 'SecuritiesCompanyCode')
        if inst:
            fk = inst.get('ForeignInvestorsIncludeMainlandAreaInvestors-Difference') or \
                 inst.get('ForeignInvestorsInclude MainlandAreaInvestors-Difference')
            dk = next((v for k, v in inst.items() if k.strip() == 'Dealers-Difference'), None)
            tk = inst.get('TotalDifference')
            print(f"  外資 {fk} | 自營 {dk} | 三大法人合計 {tk}")
            try: _syn_inst = int(str(tk).replace(',', '').replace('+', '').strip()) if tk not in (None, '') else None
            except (ValueError, TypeError): _syn_inst = None
    else:
        try:
            from datetime import date, timedelta
            days = []
            d0 = date.today()
            for i in range(7):
                dd = d0 - timedelta(days=i)
                days.append(dd.strftime('%Y%m%d'))
            got = False
            for day in days:
                url = f"https://www.twse.com.tw/fund/T86?response=json&date={day}&selectType=ALLBUT0999"
                req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'})
                d = json.loads(urllib.request.urlopen(req, timeout=15).read().decode('utf-8'))
                if d.get('stat') != 'OK' or not d.get('data'): continue
                r = next((x for x in d['data'] if x and x[0] == code), None)
                if r:
                    fld = d['fields']
                    def gv(name):
                        return r[fld.index(name)] if name in fld else 'N/A'
                    fk = gv('外陸資買賣超股數(不含外資自營商)')
                    tk = gv('三大法人買賣超股數')
                    gd = day[4:6] + '/' + day[6:8]
                    print(f"  {gd} 外資 {fk} | 三大法人合計 {tk}")
                    try: _syn_inst = int(str(tk).replace(',', '').replace('+', '').strip()) if tk not in (None, '') else None
                    except (ValueError, TypeError): _syn_inst = None
                    got = True
                    break
            if not got: print("  (近7日無上市法人資料)")
        except Exception as e:
            print(f"  (上市法人抓取失敗: {e})")
    return _syn_inst

def _analyze_trend_structure(sym, pwd):
    print(f"\n[趨勢結構]")
    try:
        import importlib.util
        _spt = importlib.util.spec_from_file_location("tw_technical", os.path.join(pwd, 'tw_technical.py'))
        _ta2 = importlib.util.module_from_spec(_spt); _spt.loader.exec_module(_ta2)
        _sptt = importlib.util.spec_from_file_location("trend_tools", os.path.join(pwd, 'trend_tools.py'))
        _tt = importlib.util.module_from_spec(_sptt); _sptt.loader.exec_module(_tt)
        _d2, _o2, _h2, _l2, _c2, _v2 = _ta2.fetch_ohlcv(sym, '1y')
        _o2 = _ta2.clean(_o2); _h2 = _ta2.clean(_h2); _l2 = _ta2.clean(_l2); _c2 = _ta2.clean(_c2); _v2 = _ta2.clean(_v2)
        _ts = _tt.trend_summary(_h2, _l2, _c2, _o2)
        if _ts['trendlines']:
            for _tl in _ts['trendlines']:
                _lv = _tl['slope'] * (len(_c2) - 1) + _tl['intercept']
                _pos = "已跌破" if _tl['type'] == '下降' and _c2[-1] < _lv else ("站上" if _tl['type'] == '上升' and _c2[-1] > _lv else "貼近")
                print(f"  {_tl['type']}趨勢線 斜率{_tl['slope']:.3f} {_tl['touches']}次觸及 | 現價{_c2[-1]:.0f} {_pos}趨勢線({_lv:.0f})")
        else:
            print(f"  (近期無明顯3點趨勢線, 或處盤整)")
        if _ts['channel']:
            for _ch in _ts['channel']:
                print(f"  {_ch['type']} 寬度{_ch['width']}")
        _rd = _ts['reversal_day']
        if _rd['type'] != 'none':
            print(f"  [WARN] {_rd['type']} ({_rd.get('strength','')}) {_rd['note']}")
        _gap = _ts['gap']
        if _gap['type'] not in ('無缺口', '資料不足'):
            print(f"  {_gap['type']}缺口 大小{_gap['gap']} 方向{'向上' if _gap.get('dir',0)>0 else '向下'}" + (f" 量比{_gap.get('vol_ratio')}" if _gap.get('vol_ratio') else ""))
        if _ts['speed'] and _ts['speed'].get('levels'):
            _spd = _ts['speed']
            _lvs = ", ".join(f"{k}:{v}" for k, v in _spd['levels'].items())
            print(f"  速度線(扇形): {_lvs} | 現價{_spd['current']}")
        return _o2, _h2, _l2, _c2, _v2
    except Exception as _e:
        print(f"  (趨勢結構分析失敗: {_e})")
        return [], [], [], [], []

def _analyze_cost_distribution(_h2, _l2, _c2, _v2, pwd):
    print(f"\n[成本分佈]")
    try:
        try:
            import volume_profile as _vp
        except ImportError:
            import importlib.util
            _spvp = importlib.util.spec_from_file_location("volume_profile", os.path.join(pwd, 'volume_profile.py'))
            _vp = importlib.util.module_from_spec(_spvp)
            if _spvp.loader:
                _spvp.loader.exec_module(_vp)
            else:
                _vp = None

        if _vp:
            _vpr = _vp.volume_profile(_h2, _l2, _c2, _v2, lookback=120)
            if _vpr:
                _inva = "在價值區內" if _vpr['val'] <= _c2[-1] <= _vpr['vah'] else ("在價值區上方" if _c2[-1] > _vpr['vah'] else "在價值區下方")
                print(f"  主要成交價 POC={_vpr['poc']:.2f} (籌碼核心) | 價值區[{_vpr['val']:.2f}~{_vpr['vah']:.2f}] 現價{_c2[-1]:.2f} {_inva}")
                if _vpr['hvn']:
                    _hv = [f"{p:.0f}" for p, _ in _vpr['hvn'][:4]]
                    print(f"  高量區(支撐/阻力): {', '.join(_hv)}")
                if _vpr['lvn']:
                    _lv = [f"{p:.0f}" for p, _ in _vpr['lvn'][:4]]
                    print(f"  低量區(價格真空): {', '.join(_lv)}")
            else:
                print("  (成本分佈計算失敗)")
        else:
            print("  (成本分佈模組載入失敗)")
    except Exception as _e:
        print(f"  (成本分佈分析失敗: {_e})")

def _analyze_volume_momentum(_o2, _h2, _l2, _c2, _v2, pwd):
    print(f"\n[量能動態]")
    try:
        try:
            import volume_momentum as _vm
        except ImportError:
            import importlib.util
            _spvm = importlib.util.spec_from_file_location("volume_momentum", os.path.join(pwd, 'volume_momentum.py'))
            _vm = importlib.util.module_from_spec(_spvm)
            if _spvm.loader:
                _spvm.loader.exec_module(_vm)
            else:
                _vm = None

        if _vm:
            _vsummary = _vm.interpret(_o2, _h2, _l2, _c2, _v2, period=20)
            _vcfm = _vm.volume_confirm(_h2, _l2, _c2, _v2, period=20)
            print(f"  {_vsummary}")
            if _vcfm['breakout_vol']:
                print("  [上升] 突破配量 → 真突破機率高(量能確認)")
            elif _vcfm['breakdown_vol']:
                print("  [下降] 跌破配量 → 賣壓真實(風險確認)")
            elif _vcfm['vol_surge']:
                print("  [WARN] 異常放量但無明確方向 → 可能分歧/竭盡, 觀望")
        else:
            print("  (量能動態模組載入失敗)")
    except Exception as _e:
        print(f"  (量能動態分析失敗: {_e})")

def _analyze_trailing_stop(_h2, _l2, _c2, pwd):
    print(f"\n[追蹤止損]")
    try:
        try:
            import trailing_stop as _tsts
        except ImportError:
            import importlib.util
            _spts = importlib.util.spec_from_file_location("trailing_stop", os.path.join(pwd, 'trailing_stop.py'))
            _tsts = importlib.util.module_from_spec(_spts)
            if _tsts and _spts.loader:
                _spts.loader.exec_module(_tsts)
            else:
                _tsts = None

        if _tsts:
            _tres = _tsts.trailing_stop(_h2, _l2, _c2, direction="long")
            _atrlbl = f"ATR={_tres['atr']:.2f}({_tres['atr_pct']:.1f}%現價)" if _tres.get('atr') else "ATR=N/A"
            print(f"  {_atrlbl} | 多頭追蹤位(Chandelier)={_tres['chandelier']:.2f}" if _tres.get('chandelier') else f"  {_atrlbl} | 追蹤位計算失敗")
            print(f"  SuperTrend: {_tres.get('supertrend_dir','N/A')} (線 {_tres.get('supertrend')})" if _tres.get('supertrend') else f"  SuperTrend: N/A")
            if _tres.get('chandelier'):
                if _tres['direction'] == '多頭' and _c2[-1] < _tres['chandelier']:
                    print(f"   現價{_c2[-1]:.2f} 已在多頭追蹤位下方 → 趨勢轉空, 做多追蹤位失效")
                else:
                    _dd = (_c2[-1] - _tres['chandelier']) / _c2[-1] * 100
                    print(f"  [WARN] 距多頭追蹤位僅 {_dd:.1f}% (收盤跌破即出場)" if _dd < 3 else f"  距多頭追蹤位 尚{_dd:.1f}% 空間")
        else:
            print("  (追蹤止損模組載入失敗)")
    except Exception as _e:
        print(f"  (追蹤止損分析失敗: {_e})")

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def _resolve_dyn_module(pwd, name):
    """解析動態載入模組的路徑。

    2026-10-04: roe_filter / piotroski_filter 已由根目錄搬遷至 research/roe/
    與 research/piotroski/, 原本只找 <pwd>/<name>.py 會 FileNotFoundError 被外層
    except 吞掉, 使 ROE/Piotroski 分析與 forward log 全數失效。
    改為依序搜尋 pwd 與本檔所在目錄的根目錄/研究目錄。
    """
    for root in (pwd, _BASE_DIR, os.path.dirname(_BASE_DIR)):
        for rel in (f"{name}.py",
                    os.path.join("research", "roe", f"{name}.py"),
                    os.path.join("research", "piotroski", f"{name}.py")):
            cand = os.path.join(root, rel)
            if os.path.exists(cand):
                return cand
    return None

def _analyze_roe_and_piotroski(code, _c2, pwd):
    """ROE 防禦過濾 + Piotroski 品質。

    2026-10-04 重構: 兩者改為各自獨立的 try 區塊, 任一模組缺失/失敗不再連坐,
    forward log 只在對應結果存在時寫入。
    """
    _reg = "多頭"
    try:
        import importlib.util
        _sp2 = _resolve_dyn_module(pwd, 'market_regime')
        if _sp2:
            _m2 = importlib.util.spec_from_file_location("market_regime", _sp2)
            _mr = importlib.util.module_from_spec(_m2); _m2.loader.exec_module(_mr)
            _reg = _mr.market_regime().get("regime", "多頭")
    except Exception:
        pass

    _roedef = None
    _dlev = "無資料"
    _yy = None
    _imp = "未連兩季改善"
    try:
        import importlib.util
        _sp = _resolve_dyn_module(pwd, 'roe_filter')
        if not _sp:
            raise FileNotFoundError("roe_filter.py (已搜尋根目錄與 research/roe/)")
        _m = importlib.util.spec_from_file_location("roe_filter", _sp)
        _rf = importlib.util.module_from_spec(_m); _m.loader.exec_module(_rf)
        _roedef = _rf.roe_defense_check(code, regime=_reg)
        _dlev = _roedef.get("defense_level", "無資料")
        _yy = _roedef.get("roe_yoy")
        _imp = "連兩季改善" if _roedef.get("roe_improving") else "未連兩季改善"
        print(f"  [ROE防禦過濾] 大盤({_reg}) | 市場 {_dlev} | ROE同比 {_yy if _yy is not None else 'N/A'}% | {_imp}")
        if not _roedef.get("pass_filter"):
            print("  [WARN] ROE防禦不過關 → 建議降優先級/觀望(ROE同比負或趨勢未改善)")
    except Exception as _e:
        print(f"  (ROE防禦過濾失敗: {type(_e).__name__}: {_e})")

    _pdef = None
    _pfs = None
    _plv = "無資料"
    try:
        import importlib.util
        _psp = _resolve_dyn_module(pwd, 'piotroski_filter')
        if not _psp:
            raise FileNotFoundError("piotroski_filter.py (已搜尋根目錄與 research/piotroski/)")
        _pm = importlib.util.spec_from_file_location("piotroski_filter", _psp)
        _pf = importlib.util.module_from_spec(_pm); _pm.loader.exec_module(_pf)
        _pdef = _pf.piotroski_defense(code, regime=_reg)
        _pfs = _pdef.get('fscore')
        _plv = _pdef.get('level', '無資料')
        _ptag = "空頭嚴格" if _pdef.get('strict') else "多頭放寬"
        print(f"  [Piotroski品質] 大盤({_reg}) | F-Score {_pfs if _pfs is not None else 'N/A'}/9 | {_plv} ({_ptag})")
        if not _pdef.get('pass_filter'):
            print("  [禁止] 品質不過關(F-Score偏低) → 建議剔除/降優先級(會計品質差, 歷史超額最弱)")
    except Exception as _pe:
        print(f"  (Piotroski過濾失敗: {type(_pe).__name__}: {_pe})")

    if _roedef is not None:
        try:
            _flog = os.path.join(os.path.dirname(pwd), 'data', 'roe_forward.log')
            with open(_flog, 'a', encoding='utf-8') as _fl:
                _fl.write(f"{__import__('datetime').date.today()}|{code}|{_c2[-1] if _c2 else 0:.2f}|{_reg}|{_dlev}|{_yy if _yy is not None else 'N/A'}|{_imp}|{'PASS' if _roedef.get('pass_filter') else 'FAIL'}\n")
        except Exception:
            pass

    if _pdef is not None:
        try:
            _pflog = os.path.join(os.path.dirname(pwd), 'data', 'piotroski_forward.log')
            with open(_pflog, 'a', encoding='utf-8') as _pfh:
                _pfh.write(f"{__import__('datetime').date.today()}|{code}|{_c2[-1] if _c2 else 0:.2f}|{_reg}|{_pfs if _pfs is not None else 'N/A'}|{_plv}|{'PASS' if _pdef.get('pass_filter') else 'FAIL'}\n")
        except Exception:
            pass

def _analyze_synth_decision(_o2, _h2, _l2, _c2, _v2, code, sym, do_multi, _syn_inst, _syn_pe, _syn_yield, pwd):
    print(f"\n[綜合研判]")
    _analyze_roe_and_piotroski(code, _c2, pwd)
    try:
        import importlib.util
        _spsd = importlib.util.spec_from_file_location("synth_decision", os.path.join(pwd, 'synth_decision.py'))
        _sd = importlib.util.module_from_spec(_spsd)
        if _sd and _spsd.loader:
            _spsd.loader.exec_module(_sd)
            _sdres = _sd.synthesize(_o2, _h2, _l2, _c2, _v2, code=f"{code} ({sym})", do_multi=do_multi,
                                    inst_flow=_syn_inst, pe=_syn_pe, yield_pct=_syn_yield)
            _sd.print_synth(_sdres)
        else:
            print("  (綜合研判模組載入失敗)")
    except Exception as _e:
        print(f"  (綜合研判分析失敗: {_e})")

def _analyze_vwap_regime(_o2, _h2, _l2, _c2, _v2, pwd):
    print(f"\n[VWAP方向濾波]")
    try:
        import importlib.util
        _specvw = importlib.util.spec_from_file_location("vwap_regime", os.path.join(pwd, 'vwap_regime.py'))
        _vw = importlib.util.module_from_spec(_specvw)
        if _specvw.loader:
            _specvw.loader.exec_module(_vw)
            _vwreg = _vw.vwap_regime(_h2, _l2, _c2, _v2, period=20)
            _vwb = "多" if _vwreg['bias'] == '多' else ("空" if _vwreg['bias'] == '空' else "盤整")
            print(f"  VWAP={_vwreg['vwap']:.2f} | 現價{_vwreg['price']:.2f} 在{_vwreg['position']}(距{_vwreg['dist_pct']:+.1f}%) | 方向濾波: {_vwb}")
            if _vwreg['bias'] == '多':
                print("  → 順勢: 只考慮做多信號(價>VWAP); 空頭信號降級觀望")
            elif _vwreg['bias'] == '空':
                print("  → 順勢: 只考慮做空/觀望(價<VWAP); 多頭信號降級")
            else:
                print("  → 盤整: 不過濾(價貼VWAP, 方向不明)")
        else:
            print("  (VWAP濾波模組載入失敗)")
    except Exception as _e:
        print(f"  (VWAP濾波分析失敗: {_e})")

def _analyze_valuation(code, _c2, _o2, _syn_pe, _syn_yield, _syn_pb, _l2, _v2, pwd):
    print(f"\n[合理價估值]")
    try:
        import importlib.util
        _valp = os.path.join(os.path.dirname(pwd), 'core', 'valuation.py')
        _vmod = importlib.util.spec_from_file_location("valuation", _valp)
        _v = importlib.util.module_from_spec(_vmod)
        if not _vmod.loader:
            print("  (估值模組載入失敗)")
            return
        _vmod.loader.exec_module(_v)
        _cur = _c2[-1] if _c2 else _o2[-1]
        _eps = None; _growth = None; _div = None; _stype = None
        try:
            _eps_ttm = None; _eps_ann = None
            if _syn_pe and _syn_pe > 0 and _cur and _cur > 0:
                _eps_ttm = round(_cur / _syn_pe, 2)
            try:
                with open(os.path.join(os.path.dirname(pwd), 'data', 'eps_monthly.json'), encoding='utf-8') as f:
                    _edb = json.load(f)
                _eseq = _edb.get(code) or []
                _ea = [float(e[1]) for e in _eseq if e[1] not in (None, '')]
                if _ea: _eps_ann = round(_ea[-1], 2)
            except Exception:
                pass
            if _eps_ann and _syn_pe and _syn_pe >= 25:
                _eps = _eps_ann
            elif _eps_ttm and _eps_ttm > 0:
                _eps = _eps_ttm
            else:
                _eps = _eps_ann or _eps_ttm
            if _syn_yield and _syn_yield > 0:
                _div = _cur * _syn_yield / 100
        except Exception:
            pass

        try:
            with open(os.path.join(os.path.dirname(pwd), 'data', 'roe_monthly.json'), encoding='utf-8') as f:
                _ridge = json.load(f)
            _rs = _ridge.get(code)
            _roe_hist = [v for _, v in (_rs or []) if v not in (None, '')]
        except Exception:
            _roe_hist = []
        try:
            with open(os.path.join(os.path.dirname(pwd), 'data', 'eps_monthly.json'), encoding='utf-8') as f:
                _edb2 = json.load(f)
            _eseq2 = _edb2.get(code) or []
            _eps_years = [{'year': k, 'val': v} for k, v in _eseq2 if v not in (None, '')]
        except Exception:
            _eps_years = []

        _cyc = False; _cyc_conf = 0.0; _cyc_reasons = []
        try:
            import importlib.util
            _cyp = os.path.join(pwd, 'cyclical_detection.py')
            _cym = importlib.util.spec_from_file_location("cyclical_detection", _cyp)
            _cymod = importlib.util.module_from_spec(_cym)
            if _cym.loader:
                _cym.loader.exec_module(_cymod)
                _cycl_tag = _cymod.CYCLICAL_CODES.get(code)
                _cyc, _cyc_conf, _cyc_reasons = _cymod.is_cyclical(
                    roe_history=_roe_hist or None, eps_history=[e['val'] for e in _eps_years] or None,
                    dividend_yield=_syn_yield, pe=_syn_pe, industry_tag=_cycl_tag)
        except Exception:
            pass

        if _cyc:
            _stype = 'cyclical'
            print(f"  [景氣循環判定] 信心{_cyc_conf:.0%}: {'; '.join(_cyc_reasons)}")
            print("  → 改用 Damodaran 正常化估值(勿用 DDM/殖利率)")
        elif _syn_yield and _syn_yield >= 3.5:
            _stype = 'stable'
        elif _syn_pe and _syn_pe > 0:
            if _syn_pe >= 40:
                _stype = 'ai_premium'
            elif _syn_pe >= 18:
                _stype = 'high_growth'
            else:
                _stype = 'transforming'
        else:
            _stype = 'turnaround'

        try:
            import importlib.util
            _sgp = os.path.join(pwd, 'sustainable_growth.py')
            _sg = importlib.util.spec_from_file_location("sustainable_growth", _sgp)
            _sgm = importlib.util.module_from_spec(_sg)
            if _sg.loader: _sg.loader.exec_module(_sgm)
        except Exception:
            _sgm = None
        _pay_def = {'high_growth': 0.15, 'ai_premium': 0.4, 'transforming': 0.4, 'stable': 0.8, 'turnaround': 0.5}.get(_stype, 0.4)
        _growth = None; _gmethod = ""; _grel = None
        if _sgm is not None:
            try:
                _growth, _gmethod, _grel = _sgm.sustainable_growth(
                    roe_history=_roe_hist or None, payout_ratio=_pay_def,
                    eps_history=_eps_years or None, stock_type=_stype)
            except Exception:
                _growth = None
        if _growth is None or _growth <= 0:
            _growth = {'stable': 6, 'ai_premium': 35, 'high_growth': 20, 'transforming': 12, 'turnaround': 30}.get(_stype, 15)
            _gmethod = "type_default"
        if _growth is None or _growth <= 0 or _growth > 100:
            _growth = {'stable': 6, 'ai_premium': 35, 'high_growth': 20, 'transforming': 12, 'turnaround': 30}.get(_stype, 15)
        if _stype in ('turnaround',) and (_growth is not None and _growth < 15):
            _growth = 35

        _val_res = None
        if _stype == 'cyclical':
            _bvps = None
            try:
                if _syn_pb and _cur: _bvps = _cur / _syn_pb
            except Exception: _bvps = None
            _avg_roe = None
            if len(_roe_hist) >= 4:
                try: _avg_roe = (sum(_roe_hist) / len(_roe_hist)) / 100.0
                except Exception: _avg_roe = None
            _val_res = _v.fair_value('cyclical',
                                   eps_history=[e['val'] for e in _eps_years] or None,
                                   bvps=_bvps, avg_roe=_avg_roe, pe_override=None,
                                   current_price=_cur)
        elif _stype == 'stable':
            if _div:
                _val_res = _v.fair_value('stable', dividend=_div, div_growth=0.03, eps=_eps, growth=_growth, current_price=_cur)
        elif _eps and _eps > 0:
            _eps_in = _eps
            if _stype in ('ai_premium', 'high_growth'):
                _eps_fwd = _v.forward_eps_proj(_eps, _growth, 1)
                if _eps_fwd:
                    _eps_in = _eps_fwd
            _val_res = _v.fair_value(_stype, eps=_eps_in, growth=_growth, dividend=_div, current_price=_cur)

        if _val_res is None and _stype == 'turnaround':
            _opt_eps = float(os.environ.get(f"VALUE_EPS_{code}", "0") or 0)
            if _opt_eps > 0:
                _val_res = _v.fair_value('turnaround', eps=_opt_eps, growth=_growth, current_price=_cur)
            else:
                print("  (轉虧為盈股無本益比, 可設環境變數 VALUE_EPS_<代碼> 帶入前瞻EPS)")

        if _stype == 'cyclical' and (not _val_res or _val_res.get('fair') is None):
            print("  (景氣循環股缺正常化參數: ROE/BVPS資料不足, 無法Damodaran正常化, 估值僅參考)")

        if _val_res and _val_res.get('fair') is not None:
            _fvf = _val_res.get('fair'); _fvl, _fvh = _val_res.get('range', (None, None))
            _rel = _val_res.get('reliable')
            _relnote = ""
            if _rel is not None:
                if _rel >= 0.85: _relnote = f"| 可靠度 高({int(_rel*100)}%)"
                elif _rel >= 0.65: _relnote = f"| 可靠度 中({int(_rel*100)}%)"
                else: _relnote = f"| 可靠度 低({int(_rel*100)}%, 信仰成分高, 僅參考)"
            _gmethod_note = ""
            try:
                if _gmethod:
                    _gmethod_note = f" | 成長法:{_gmethod}"
                    if _grel is not None: _gmethod_note += f"(可靠{int(_grel*100)}%)"
            except Exception:
                pass
            print(f"  現價{_cur:.1f} | 合理價中樞 {_fvf:.0f} (區間{_fvl:.0f}~{_fvh:.0f}) | 類型[{_stype}] 成長{_growth}%{_relnote}{_gmethod_note}")
            for _m in _val_res.get('methods', []):
                if _m and _m.get('fair'):
                    _epsb = _m.get('eps', None)
                    _epsnote = f" (EPS {_epsb:.1f})" if _epsb else ""
                    print(f"    · {_m.get('method')}: {_m.get('fair'):.0f} (PE/參數 {_m.get('pe','-')}){_epsnote}")
            if _fvf:
                _disc = (_cur - _fvf) / _fvf * 100
                if _disc > 0:
                    _tag = f"[WARN] 現價高出合理價中樞 {_disc:.0f}% → 偏貴/需等回檔, 安全邊際低"
                    if _syn_pe and _syn_pe >= 30 and _growth and _growth < 30:
                        _tag += f" | [WARN] 本益比{_syn_pe:.0f}× 高於當前ROE成長{_growth:.0f}%能支持的估值 → 現價含較高『成長/轉型願景溢價』(憑證不足, 風險自評)"
                    print(f"  {_tag}")
                elif _disc > -10:
                    print(f"  [OK] 現價約在合理價附近({-_disc:.0f}%內) → 估值公允, 需技術面配合")
                else:
                    print(f"  [OK] 現價低於合理價中樞 {-_disc:.0f}% → 具安全邊際(但要確認公司基本面真支持)")

            try:
                import importlib.util
                _ccp = os.path.join(pwd, 'cross_check.py')
                _cc = importlib.util.spec_from_file_location("cross_check", _ccp)
                _m = importlib.util.module_from_spec(_cc)
                if _cc.loader:
                    _cc.loader.exec_module(_m)
                    _chip_p = os.path.join(pwd, 'chip_cost.py')
                    _chip_spec = importlib.util.spec_from_file_location("chip_cost", _chip_p)
                    _chip_m = importlib.util.module_from_spec(_chip_spec)
                    _chip_spec.loader.exec_module(_chip_m)
                    
                    _ohlcv_20 = list(zip(_c2[-20:], _v2[-20:])) if len(_c2) >= 20 else []
                    _insti_cost = _chip_m.estimate_insti_cost(_ohlcv_20, 3)
                    if _insti_cost:
                        _safety_txt = _chip_m.analyze_safety_alignment(_cur, _fvf, _insti_cost)
                        print(f"  [警告] 雙重定位: {_safety_txt}")
                        print(f"    · 法人成本線: {_insti_cost:.1f} (現價距離 {_cur-_insti_cost:+.1f} / {(_cur/_insti_cost-1)*100:+.1f}%)")
                    
                    _gtype = {'stable': 'stable', 'transforming': 'value', 'turnaround': 'value'}.get(_stype, ('momentum' if _stype == 'ai_premium' else 'growth'))
                    _tlo = min(_l2[-60:]) if len(_l2) >= 60 else min(_l2)
                    _chr = _m.cross_check(_cur, _fvf, tech_low=_tlo, tech_high=_fvf, growth_type=_gtype, warn_extreme=True)
                    print("  " + _m.cross_check_line(_chr, _cur))
                    for _cm in _chr['msgs'][:2]:
                        print(f"    · {_cm}")
            except Exception as _ce:
                print(f"  (法人成本聯動分析失敗: {_ce})")
        else:
            print("  (估值資料不足, 跳過)")
    except Exception as _e:
        print(f"  (合理價估值失敗: {_e})")

def _analyze_short_candidate(code, _c2, _o2, _h2, _l2, _v2, _syn_pe, pwd):
    print(f"\n[做空候選]")
    try:
        import importlib.util
        _scp = os.path.join(pwd, 'short_candidate.py')
        _scm = importlib.util.spec_from_file_location("short_candidate", _scp)
        _sm = importlib.util.module_from_spec(_scm)
        if _scm.loader:
            _scm.loader.exec_module(_sm)
            _sttm = None
            try:
                with open(os.path.join(os.path.dirname(pwd), 'data', 'eps_monthly.json'), encoding='utf-8') as f:
                    _sedb = json.load(f)
                _sseq = _sedb.get(code) or []
                if len(_sseq) >= 4:
                    _s4 = [e[1] for e in _sseq[-4:] if e[1] is not None]
                    if len(_s4) >= 3: _sttm = sum(_s4[-4:])
            except Exception as _e:
                print(f"  [WARN] 做空候選 TTM EPS 讀取失敗({type(_e).__name__}): {_e}")
            _sbear = False
            try:
                import importlib.util
                _mrp = os.path.join(pwd, 'market_regime.py')
                _mrm = importlib.util.spec_from_file_location("market_regime", _mrp)
                _mm = importlib.util.module_from_spec(_mrm); _mrm.loader.exec_module(_mm)
                _sreg = _mm.market_regime().get("regime", "多頭")
                _sbear = ('空' in _sreg)
            except Exception: _sbear = False
            _shp = (_syn_pe is not None and _syn_pe >= 60)
            _tis_t = False
            _scr = _sm.eval_short_candidate(_c2[-1] if _c2 else _o2[-1], _o2, _h2, _l2, _c2, _v2,
                                          eps_ttm=_sttm, high_pe=_shp, is_turnaround=_tis_t,
                                          market_bear=_sbear)
            _icon = {'SHORT': '[空]短', 'CANDI': '[中立]候選', 'BANNED': '[禁止]禁', '-': '[中立]'}.get(_scr['status'], '?')
            print(f"  {_icon} 做空候選: [{_scr['status']}]  TTM EPS={_sttm if _sttm is not None else 'N/A'} 大盤{'空' if _sbear else '多/盤整'}")
            for _m in _scr.get('msgs', [])[:3]:
                print(f"    · {_m}")
            for _s in _scr.get('signals', [])[:4]:
                print(f"    ▸ {_s}")
            for _b in _scr.get('banned', [])[:2]:
                print(f"    [禁止] {_b}")
            if _scr.get('status') == 'SHORT':
                print(f"    [WARN] 做空需: 單筆風險≤2%, 停損=破位位上方8-15% or 3xATR, 30日不跌離場, 避除息強制回補")
    except Exception as _e:
        print(f"  (做空候選評估失敗: {_e})")

def _analyze_trade_plan(code, sym, pwd):
    print(f"\n[交易計畫]")
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("tw_technical", os.path.join(pwd, 'tw_technical.py'))
        ta = importlib.util.module_from_spec(spec); spec.loader.exec_module(ta)
        spec2 = importlib.util.spec_from_file_location("patterns", os.path.join(pwd, 'patterns.py'))
        pt = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(pt)
        spec3 = importlib.util.spec_from_file_location("tradeplan", os.path.join(pwd, 'tradeplan.py'))
        tp = importlib.util.module_from_spec(spec3); spec3.loader.exec_module(tp)
        dates, o, h, l, c, v = ta.fetch_ohlcv(sym)
        c = ta.clean(c); h = ta.clean(h); l = ta.clean(l); o = ta.clean(o)
        _ststop = None
        try:
            spec4 = importlib.util.spec_from_file_location("trailing_stop", os.path.join(pwd, 'trailing_stop.py'))
            _tsmod = importlib.util.module_from_spec(spec4); spec4.loader.exec_module(_tsmod)
            _ststop = _tsmod.trailing_stop(h, l, c, direction="long")
        except Exception:
            _ststop = None
        ma60 = ta.sma(c, 60)[-1]
        _, up, lo = ta.bollinger(c)
        dif, dea, hist = ta.macd(c)
        vote = ta.vote_system(c, h, l, v, dif, dea, hist)
        sra = pt.support_resistance_advanced(h, l, c)
        hi60 = max(h[-60:]); lo60 = min(l[-60:])
        fib = pt.percent_retracement(hi60, lo60)
        sups = sra['supports'] or [lo[-1]]
        resis = sra['resistances'] or [up[-1]]
        trend_txt = "上升趨勢" if vote['total'] > 0 else ("下降趨勢" if vote['total'] < 0 else "盤整")
        _adx = None
        try:
            _adx = ta.adx(h, l, c)[0][-1] if hasattr(ta, 'adx') else None
        except Exception:
            _adx = None
        _struct_val = None
        try:
            _struct_val, _ = sf.structure_score(o, h, l, c, v)
        except Exception:
            _struct_val = None
        plan = tp.build_trade_plan(c[-1], sups, resis, ma60, lo[-1], up[-1], fib,
                                 vote['signal'], trend=trend_txt, trailing=_ststop,
                                 adx=_adx, struct_score=_struct_val)
        tp.print_plan(f"{code} ({sym})", plan, 1_000_000)
        if plan.get('mode') not in ('wait', 'chase'):
            print("\n[書面交易計畫 (可貼入交易日誌)]")
            print(tp.to_markdown(f"{code} ({sym})", plan, 1_000_000))
    except Exception as e:
        print(f"  (交易計畫生成失敗: {e})")

def _analyze_chart(sym, do_chart):
    if not do_chart:
        return
    print(f"\n[K線圖]")
    try:
        rm = subprocess.run(["uv", "run", "--script",
            os.path.expanduser("~/.openclaw/workspace/skills/stock-market-pro/scripts/yf.py"),
            "pro", sym, "6mo", "--rsi", "--macd", "--bb"],
            capture_output=True, text=True,
            env={**os.environ, "PATH": os.path.expanduser("~/.local/bin") + ":" + os.environ.get("PATH", "")})
        out = rm.stdout + rm.stderr
        for line in out.splitlines():
            if line.startswith("CHART_PATH"):
                print(f"  圖表: {line.split(':')[1]}")
                break
        else:
            print("  (圖表產生無路徑輸出)")
    except Exception as e:
        print(f"  圖表失敗: {e}")

def main(code, do_chart=False, do_multi=False):
    board = detect_board(code)
    is_crypto = ('-' in code)
    sym = code if is_crypto else code + board
    label = "加密" if is_crypto else ('上市' if board == '.TW' else '上櫃')
    pwd = os.path.dirname(os.path.abspath(__file__))

    # 1. 檔頭與定位
    _analyze_header(code, is_crypto, board, sym, label, pwd)
    # 2. 技術分析
    _analyze_technical(sym, pwd, do_multi)
    # 3. 基本面分析
    _syn_pe, _syn_yield, _syn_pb = _analyze_fundamentals(code, board, is_crypto, pwd)
    # 4. 法人動向
    _syn_inst = _analyze_institutional(code, board)
    # 5. 趨勢結構
    _o2, _h2, _l2, _c2, _v2 = _analyze_trend_structure(sym, pwd)
    # 6. 成本分佈
    _analyze_cost_distribution(_h2, _l2, _c2, _v2, pwd)
    # 7. 量能動態
    _analyze_volume_momentum(_o2, _h2, _l2, _c2, _v2, pwd)
    # 8. 追蹤止損
    _analyze_trailing_stop(_h2, _l2, _c2, pwd)
    # 9. 綜合研判
    _analyze_synth_decision(_o2, _h2, _l2, _c2, _v2, code, sym, do_multi, _syn_inst, _syn_pe, _syn_yield, pwd)
    # 10. VWAP 方向濾波
    _analyze_vwap_regime(_o2, _h2, _l2, _c2, _v2, pwd)
    # 11. 合理價估值
    _analyze_valuation(code, _c2, _o2, _syn_pe, _syn_yield, _syn_pb, _l2, _v2, pwd)
    # 12. 做空候選
    _analyze_short_candidate(code, _c2, _o2, _h2, _l2, _v2, _syn_pe, pwd)
    # 13. 交易計畫
    _analyze_trade_plan(code, sym, pwd)
    # 14. 圖表輸出
    _analyze_chart(sym, do_chart)
    print(f"\n{'═'*50}")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python3 analyze.py 2330 [--chart] [--multi]"); sys.exit(1)
    code = sys.argv[1]
    do_chart = '--chart' in sys.argv
    do_multi = '--multi' in sys.argv
    main(code, do_chart, do_multi)

