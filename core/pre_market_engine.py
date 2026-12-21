#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
core/pre_market_engine.py
盤前國際全景、開盤落點預測與標的掛單導航核心引擎
================================================
1. 跨市場行情：美股四大盤、台積電 ADR、已開盤之日韓亞股（08:00起）、陸港股
2. 開盤缺口模型：240日歷史 OLS 迴歸預測台股加權指數開盤點位與 1σ 波動區間
3. 大盤體制判定：日/週 MA20 動態操盤指引
4. 候選標的分級導航：依進場區回踩狀態分為已到/接近/等待/止損
5. 專項防線追蹤（依 QUANTOS_FOCUS_SYMBOLS 動態載入）
"""
import os
import sys
import math
from datetime import datetime, timedelta

# 確保根目錄可引用
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import tw_technical as ta
import market_regime
import signal_log

# 240 日實證 OLS 迴歸係數 (TSM ADR + SOX -> TWII Open Gap%)
# Gap% = b0 + b1 * TSM% + b2 * SOX%
OLS_B0 = 0.101
OLS_B1 = 0.065
OLS_B2 = 0.087
OLS_SIGMA = 0.56  # 1σ 殘差標準差 (約 68% 置信度)


class PreMarketEngine:
    def __init__(self):
        self.markets = {}
        self.prediction = {}
        self.regime_info = {}
        self.watchlist = {}
        self.special_projects = {}

    def fetch_global_markets(self):
        """抓取全球跨市場最新行情"""
        symbols = [
            ("TSM_ADR", "TSM", "美股"),
            ("SOX_費半", "^SOX", "美股"),
            ("IXIC_那指", "^IXIC", "美股"),
            ("GSPC_標普", "^GSPC", "美股"),
            ("N225_日經", "^N225", "亞股(已開盤)"),
            ("KS11_韓股", "^KS11", "亞股(已開盤)"),
            ("SSEC_上證", "000001.SS", "陸港股"),
            ("HSI_恆生", "^HSI", "陸港股"),
            ("TWII_加權", "^TWII", "台股大盤"),
        ]

        results = {}
        for key, sym, region in symbols:
            try:
                dates, o, h, l, c, v = ta.fetch_ohlcv(sym)
                c_clean = ta.clean(c)
                if c_clean and len(c_clean) >= 2:
                    curr = c_clean[-1]
                    prev = c_clean[-2]
                    chg = curr - prev
                    pct = (chg / prev) * 100.0 if prev else 0.0
                    results[key] = {
                        "symbol": sym,
                        "region": region,
                        "date": dates[-1] if dates else "",
                        "close": round(curr, 2),
                        "change": round(chg, 2),
                        "pct": round(pct, 2),
                        "status": "OK"
                    }
                else:
                    results[key] = {"symbol": sym, "status": "NO_DATA"}
            except Exception as e:
                results[key] = {"symbol": sym, "status": f"ERROR: {e}"}

        self.markets = results
        return results

    def predict_opening_gap(self):
        """計算台股加權指數開盤點位與置信區間"""
        twii = self.markets.get("TWII_加權")
        tsm = self.markets.get("TSM_ADR")
        sox = self.markets.get("SOX_費半")

        if not twii or twii.get("status") != "OK":
            return {"status": "ERROR", "msg": "無法取得台股昨日收盤數據"}

        last_close = twii["close"]
        r_tsm = tsm.get("pct", 0.0) if (tsm and tsm.get("status") == "OK") else 0.0
        r_sox = sox.get("pct", 0.0) if (sox and sox.get("status") == "OK") else 0.0

        pred_gap_pct = OLS_B0 + (OLS_B1 * r_tsm) + (OLS_B2 * r_sox)
        pred_open = round(last_close * (1.0 + pred_gap_pct / 100.0), 1)
        pred_pts = round(pred_open - last_close, 1)

        low_band = round(last_close * (1.0 + (pred_gap_pct - OLS_SIGMA) / 100.0), 1)
        high_band = round(last_close * (1.0 + (pred_gap_pct + OLS_SIGMA) / 100.0), 1)

        self.prediction = {
            "last_close": last_close,
            "tsm_pct": r_tsm,
            "sox_pct": r_sox,
            "pred_gap_pct": round(pred_gap_pct, 2),
            "pred_open": pred_open,
            "pred_pts": pred_pts,
            "low_band": low_band,
            "high_band": high_band,
            "band_low_pts": round(low_band - last_close, 1),
            "band_high_pts": round(high_band - last_close, 1),
            "confidence": "68% (1σ 實證殘差區間)"
        }
        return self.prediction

    def check_market_regime(self):
        """讀取台股目前大盤體制與日週趨勢"""
        try:
            res = market_regime.market_regime()
            self.regime_info = res
            return res
        except Exception as e:
            self.regime_info = {"regime": "未知", "error": str(e)}
            return self.regime_info

    def get_watchlist_status(self):
        """從信號資料庫分級比對進場狀態"""
        try:
            tr = signal_log.track_recent_signals(days=5, limit=15, regimes=None)
            self.watchlist = tr
            return tr
        except Exception as e:
            self.watchlist = {"error": str(e), "at_zone": [], "near_zone": [], "waiting": [], "stopped": []}
            return self.watchlist

    def check_special_projects(self):
        """專項防線監測（由環境變數 QUANTOS_FOCUS_SYMBOLS 指定，預設空以維持機構中立）"""
        raw = os.environ.get("QUANTOS_FOCUS_SYMBOLS", "").strip()
        if not raw:
            return self.special_projects
        from core.securities_master import SecuritiesMaster
        sm = SecuritiesMaster()
        for tok in (x.strip() for x in raw.split(",") if x.strip()):
            code = tok.replace(".TWO", "").replace(".TW", "")
            sec = sm.lookup(code)
            name = sec.name if sec and sec.name else code
            board = (sec.board if sec and sec.board else (".TWO" if tok.endswith(".TWO") else ".TW"))
            res = {"code": code, "name": name, "condition": False}
            try:
                d, o, h, l, c, v = ta.fetch_ohlcv(f"{code}{board}")
                c = ta.clean(c)
                if c and len(c) >= 60:
                    close = c[-1]
                    prev = c[-2]
                    ma60 = ta.sma(c, 60)[-1]
                    cond = (close > ma60) and (close > prev)
                    res.update({
                        "close": round(close, 1),
                        "prev": round(prev, 1),
                        "ma60": round(ma60, 1),
                        "diff_ma60": round(close - ma60, 1),
                        "condition": cond,
                        "desc": "[通過] 站回 MA60 且上漲" if cond else f"[觀望] 未達標 (現價 {close} < MA60 {ma60:.1f})"
                    })
            except Exception as e:
                res["error"] = str(e)
            self.special_projects[code] = res
        return self.special_projects

    def build_full_report(self):
        """執行全套檢查並生成數據字典與排版文字"""
        self.fetch_global_markets()
        self.predict_opening_gap()
        self.check_market_regime()
        self.get_watchlist_status()
        self.check_special_projects()

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

        # ── 終端詳細報表 ──
        term_lines = [
            "=" * 68,
            f"[通知] 台股盤前核心速報與開盤落點預測  [{now_str}]",
            "=" * 68,
        ]

        # 1. 國際外圍全景
        term_lines.append("【一、國際市場昨夜與亞股先行指標】")
        m = self.markets
        for k in ["TSM_ADR", "SOX_費半", "IXIC_那指", "GSPC_標普"]:
            if k in m and m[k].get("status") == "OK":
                term_lines.append(f"  • {m[k]['region']} {k:<10}: 收 {m[k]['close']:>9.2f} | 漲跌: {m[k]['pct']:>+6.2f}%")
        for k in ["N225_日經", "KS11_韓股", "SSEC_上證", "HSI_恆生"]:
            if k in m and m[k].get("status") == "OK":
                term_lines.append(f"  • {m[k]['region']} {k:<10}: 現 {m[k]['close']:>9.2f} | 漲跌: {m[k]['pct']:>+6.2f}%")

        # 2. 開盤落點量化預測
        term_lines.append("\n【二、台股開盤落點實證 OLS 預測】")
        p = self.prediction
        if p.get("pred_open"):
            term_lines.append(f"  • 昨日加權收盤: {p['last_close']:.1f}")
            term_lines.append(f"  • 預估開盤點位: {p['pred_open']:.1f} ({p['pred_pts']:+.1f} 點, 跳空 {p['pred_gap_pct']:+.2f}%)")
            term_lines.append(f"  • 68% 置信區間: {p['low_band']:.1f} ~ {p['high_band']:.1f} ({p['band_low_pts']:+.1f} ~ {p['band_high_pts']:+.1f} 點)")
            term_lines.append(f"  • 模型依據: 240日實證迴歸 [TSM ADR: {p['tsm_pct']:+.2f}%, 費半: {p['sox_pct']:+.2f}%]")

        # 3. 大盤體制與指引
        term_lines.append("\n【三、大盤體制與今日作戰紀律】")
        reg = self.regime_info
        term_lines.append(f"  • 大盤狀態: 【{reg.get('regime', '未知')}】 (日趨勢: {reg.get('day_trend', '-')}, 週趨勢: {reg.get('week_trend', '-')})")
        term_lines.append(f"  • 20MA 防線: {reg.get('ma20', '-')} (現價與月線乖離: {reg.get('index_close', 0) - reg.get('ma20', 0):+.1f} 點)")
        if reg.get('regime') == '盤整':
            term_lines.append("  • 作戰指引: 啟動盤整防禦加權 (籌碼35% 營收20% 估值20% 族群15% 技術10%)，不追高，嚴守回踩。")
        elif reg.get('regime') == '多頭':
            term_lines.append("  • 作戰指引: 順勢多頭進攻 (族群30% 籌碼25% 營收20% 技術15% 估值10%)，跟隨主流突破。")
        else:
            term_lines.append("  • 作戰指引: 嚴格空頭防禦，現金為王，逢彈減碼。")

        # 4. 候選標的分級導航
        term_lines.append("\n【四、候選標的分級掛單導航】")
        w = self.watchlist
        if w.get('at_zone'):
            term_lines.append("  [目標價] 第一梯隊：已抵達進場區 (早盤回踩可伺機布局)")
            for x in w['at_zone']:
                term_lines.append(f"     -> {x['code']} ({x['sym']}): 現價 {x['price']} | 區間 [{x['entry_low']} ~ {x['entry_high']}] | 止損 {x['stop']}")
        if w.get('near_zone'):
            term_lines.append("   第二梯隊：接近進場區 (距上緣 < 2.5%, 壓低留意承接)")
            for x in w['near_zone']:
                term_lines.append(f"     -> {x['code']} ({x['sym']}): 現價 {x['price']} | 區間 [{x['entry_low']} ~ {x['entry_high']}] | 止損 {x['stop']}")
        if w.get('waiting'):
            term_lines.append("   第三梯隊：暫時拉開 (溢價 > 3%, 嚴禁追高)")
            wait_str = ", ".join(f"{x['code']} ({x['gap_pct']:+.1f}%)" for x in w['waiting'][:6])
            term_lines.append(f"     -> {wait_str}")
        if w.get('stopped'):
            term_lines.append("   破線警戒 (已跌破止損位)")
            for x in w['stopped']:
                term_lines.append(f"     -> {x['code']} ({x['sym']}): 現價 {x['price']} < 止損 {x['stop']}")

        # 5. 專項追蹤（僅在設定 QUANTOS_FOCUS_SYMBOLS 時輸出）
        if self.special_projects:
            term_lines.append("\n【五、專項防線追蹤】")
            for sp in self.special_projects.values():
                term_lines.append(f"  • {sp['name']} ({sp['code']}): {sp.get('desc', '-')}")

        term_lines.append("=" * 68)

        # ── LINE 推播精簡版 ──
        p_line = [
            f"[通知] 台股盤前速報 {now_str[5:]}",
            f"大盤體制: 【{reg.get('regime', '未知')}】",
            "──" * 15,
        ]
        if p.get("pred_open"):
            p_line.append(f"[目標價] 預估開盤: {p['pred_open']:.0f} ({p['pred_pts']:+.0f}點, {p['pred_gap_pct']:+.2f}%)")
            p_line.append(f"   區間: {p['low_band']:.0f} ~ {p['high_band']:.0f} (68%置信)")
        p_line.append("──" * 15)
        p_line.append(" 外圍走勢:")
        if "TSM_ADR" in m and m["TSM_ADR"].get("status") == "OK":
            p_line.append(f"  · TSM ADR: {m['TSM_ADR']['close']} ({m['TSM_ADR']['pct']:+.2f}%)")
        if "SOX_費半" in m and m["SOX_費半"].get("status") == "OK":
            p_line.append(f"  · 費半: {m['SOX_費半']['close']} ({m['SOX_費半']['pct']:+.2f}%)")
        if "KS11_韓股" in m and m["KS11_韓股"].get("status") == "OK":
            p_line.append(f"  · 韓股: {m['KS11_韓股']['close']} ({m['KS11_韓股']['pct']:+.2f}%)")
        if "N225_日經" in m and m["N225_日經"].get("status") == "OK":
            p_line.append(f"  · 日經: {m['N225_日經']['close']} ({m['N225_日經']['pct']:+.2f}%)")

        p_line.append("──" * 15)
        p_line.append(" 候選股掛單導航:")
        if w.get('at_zone'):
            for x in w['at_zone']:
                p_line.append(f"[目標價] {x['code']} 已到進場區[{x['entry_low']}~{x['entry_high']}] 止損{x['stop']}")
        if w.get('near_zone'):
            for x in w['near_zone']:
                p_line.append(f" {x['code']} 接近進場區[{x['entry_low']}~{x['entry_high']}] 現價{x['price']}")
        if not w.get('at_zone') and not w.get('near_zone'):
            p_line.append(" 候選股皆暫未到進場區，耐心等待回踩")

        for sp in self.special_projects.values():
            p_line.append(f"[備註] {sp['code']} {sp['name']}: {sp.get('desc', '-')}")

        return {
            "terminal_text": "\n".join(term_lines),
            "line_text": "\n".join(p_line),
            "raw_data": {
                "markets": self.markets,
                "prediction": self.prediction,
                "regime": self.regime_info,
                "watchlist": self.watchlist,
                "special_projects": self.special_projects
            }
        }


if __name__ == "__main__":
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    engine = PreMarketEngine()
    rep = engine.build_full_report()
    print(rep["terminal_text"])

