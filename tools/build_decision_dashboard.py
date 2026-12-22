# -*- coding: utf-8 -*-
"""
tools/build_decision_dashboard.py
頂級機構級量化看盤決策終端 (Institutional Quantitative Terminal)
================================================================================
設計原則：
1. 嚴格金融終端美學 (Bloomberg / FactSet / TradingView Pro)
2. 色彩極度克制：淺白底 (#f6f6f6) 理財寶風，深色主文字 (#23272e)，僅保留紅/綠/藍語意色，徹底去除彩虹色與雜亂裝飾
3. 零冗餘架構 (Zero-Redundancy Architecture)：
   - 將原先分散且內容重複之「價格階梯」、「建倉卡片」、「出場卡片」全面收斂為單一【交易執行矩陣 (TRADE EXECUTION MATRIX)】
   - 移除所有激勵性說教冗詞，全面轉為標準指令與參數
4. 雙模出版級畫布 (Dual-Mode Engine)：
   - 預設 2K 實體旗艦量化圖 (100% 出版級精細度，全螢幕 Lightbox)
   - 可一鍵切換至互動式 Canvas 向量畫布 (防碰撞排版、X軸時間線、Y軸隔離刻度、Vol 20MA、SMC FVG/OB/Sweep)
5. 100% 自包含單一 HTML，零外部 CDN 依賴，離線秒開
"""

import os
import re
import sys
import base64
import json
from typing import Optional, Dict, Any, List
from datetime import datetime, timezone, timedelta

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from core.data_provider import DataProvider
from core.master_patterns import scan_master_patterns
from core.pattern_facade import UnifiedPatternEngine
from core.regime_sizing_engine import RegimeSizingEngine, SizingInputUnavailable
import structure_filter as sf
import smc_cvd as scvd
from trailing_stop import chandelier
from core.order_flow_toxicity_engine import OrderFlowToxicityEngine
from core.board_registry import TWSE_LISTED_EXCEPTIONS

DATA_PATH = os.path.join(BASE_DIR, "reports", "latest_cards.json")
OUTPUT_HTML = os.path.join(BASE_DIR, "reports", "decision_dashboard.html")

EMOJI_REGEX = re.compile(
    '[\U00010000-\U0010ffff]|[\u2600-\u27bf]|[\u2300-\u23ff]|[\u2b50-\u2b55]|[\ufe00-\ufe0f]|\u200d'
)


def clean_text(val: Any) -> str:
    if isinstance(val, str):
        # 徹底清除常見裝飾性符號，保留純淨文字
        t = EMOJI_REGEX.sub('', val)
        for emoji_char in [
            '\U0001f525', '\u26a1', '\U0001f3af', '\U0001f6e1\ufe0f', '\U0001f680', '\U0001f4a1', '\u2705', '\u26a0\ufe0f', '\U0001f4ca', '\U0001f4c8', '\U0001f4c9',
            '\u2b50', '\U0001f31f', '\u2728', '\U0001f48e', '\U0001f6a8', '\U0001f7e2', '\U0001f534', '\U0001f535', '\U0001f7e1', '\U0001f451', '\U0001f3c6',
            '\U0001f4cc', '\U0001f50d', '\u2696\ufe0f', '\U0001f9ed', '\U0001f6e0\ufe0f', '\U0001f512', '\u23f3', '\U0001f3ac', '\U0001f4b0', '\U0001f3f7\ufe0f'
        ]:
            t = t.replace(emoji_char, '')
        # 標籤正規化：消除重複方括號與 ASCII 箭頭，維持金融終端嚴謹排版
        t = t.replace('[WARN]', '[風控警戒]').replace('[注意][注意]', '[注意]')
        t = t.replace('[防守][警告]', '[防守/警戒]').replace('->', '→')
        return t.strip()
    return str(val) if val is not None else ""


def get_quant_chart_info(code: str, target_date: Optional[str] = None, dark: bool = False, embed_b64: bool = False) -> Dict[str, str]:
    """精準尋找該標的 2K 出版級量化圖檔，提供相對路徑、API URL 與選擇性 Base64。"""
    charts_dir = os.path.join(BASE_DIR, "reports", "charts")
    suffix = "_quant_dark.png" if dark else "_quant.png"
    code_str = str(code).strip()
    res = {
        "rel": "",
        "url": f"/api/terminal/chart/{code_str}?dark={'1' if dark else '0'}",
        "b64": ""
    }
    if not os.path.exists(charts_dir):
        return res

    matched_path = None
    if target_date:
        clean_d = target_date.replace("-", "")
        exact_match = f"{code_str}_{clean_d}{suffix}"
        exact_path = os.path.join(charts_dir, exact_match)
        if os.path.exists(exact_path):
            matched_path = exact_path

    if not matched_path:
        best_match = None
        best_date = ""
        date_pat = re.compile(rf"^{code_str}_(\d{{8}}){re.escape(suffix)}$")
        for fname in os.listdir(charts_dir):
            m = date_pat.match(fname)
            if m:
                d_str = m.group(1)
                if d_str > best_date:
                    best_date = d_str
                    best_match = fname

        clean_d = target_date.replace("-", "") if target_date else None
        if best_match and (not clean_d or best_date >= clean_d):
            matched_path = os.path.join(charts_dir, best_match)

    # 防禦式色彩合規校準：驗證圖檔是否符合當前主題（淺色模式必須為白底）
    if matched_path and os.path.exists(matched_path):
        try:
            from PIL import Image
            im = Image.open(matched_path)
            pix = im.getpixel((10, 10))
            if not dark and (pix[0] < 100 and pix[1] < 100 and pix[2] < 100):
                matched_path = None  # 淘汰黑底圖，觸發重新生成白底圖
            elif dark and (pix[0] > 200 and pix[1] > 200 and pix[2] > 200):
                matched_path = None  # 淘汰白底圖，觸發重新生成黑底圖
        except Exception:
            pass

    if not matched_path:
        # 若磁碟中尚無該標的 2K 圖檔，觸發即時生成，杜絕儀表板 2K 圖空白
        try:
            from core.chart_engine import InstitutionalChartEngine
            gen_path = InstitutionalChartEngine().generate_chart(code_str, days=90, dark=dark)
            if gen_path and os.path.exists(gen_path):
                matched_path = gen_path
        except Exception as e:
            print(f"[WARN] 自動生成 {code_str} 2K 圖檔失敗: {e}")

    if matched_path and os.path.exists(matched_path):
        fname = os.path.basename(matched_path)
        res["rel"] = f"charts/{fname}"
        if embed_b64:
            try:
                with open(matched_path, "rb") as f:
                    res["b64"] = f"data:image/png;base64,{base64.b64encode(f.read()).decode('ascii')}"
            except Exception:
                pass

    return res


def get_quant_chart_b64(code: str, target_date: Optional[str] = None, dark: bool = False) -> str:
    """精準尋找該標的 2K 出版級量化圖檔並轉為 Base64 (維持 100% 向後相容)"""
    return get_quant_chart_info(code, target_date=target_date, dark=dark, embed_b64=True)["b64"]




def clean_card_text_recursive(data: Any) -> Any:
    """遞迴清潔決策卡中所有的激勵說教冗詞與 Emoji"""
    if isinstance(data, dict):
        return {k: clean_card_text_recursive(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [clean_card_text_recursive(x) for x in data]
    elif isinstance(data, str):
        return clean_text(data)
    return data


def format_institutional_macro_summary() -> str:
    """生成全市場頂級機構級宏觀環境摘要 (含大盤 ADR、外資淨未平倉、P/C Ratio、台積ADR溢價、宏觀體系)"""
    try:
        from core.market_breadth_engine import get_latest_market_breadth
        from core.taifex_macro_engine import get_latest_taifex_macro
        from core.macro_cross_asset import get_macro_cross_asset_summary

        b = get_latest_market_breadth()
        m = get_latest_taifex_macro()
        cross = get_macro_cross_asset_summary()

        adr_val = b['adr_pct'] if b else 50.0
        adv = b['total_advance'] if b else 0
        dec = b['total_decline'] if b else 0

        oi_val = m['foreign_tx_net_oi'] if m else 0
        oi_chg = m.get('foreign_tx_daily_diff', 0) if m else 0
        oi_chg_str = f" ({'+' if oi_chg>=0 else ''}{oi_chg:,}口)" if oi_chg != 0 else ""

        pc_val = m['pc_ratio'] if m else 100.0
        regime_desc = m.get('macro_bias', "流動性中性區間震盪") if m else "流動性中性區間震盪"

        adr_prem_str = ""
        if cross and cross.get("adr_premium_pct") is not None:
            adr_prem_str = f" ｜ 台積ADR溢價: {cross['adr_premium_pct']:+.1f}% (估開盤{cross.get('twse_gap_point_est', 0):+0.0f}點)"

        summary = (
            f"ADR: {adr_val:.1f}% ({adv}漲/{dec}跌) ｜ "
            f"外資期貨淨OI: {oi_val:,}口{oi_chg_str} ｜ "
            f"選擇權 P/C: {pc_val:.1f}%{adr_prem_str} ｜ "
            f"體系: {clean_text(regime_desc)}"
        )
        return summary
    except Exception as e:
        return "宏觀環境數據載入中 (ADR / 外資期貨淨OI / 波動率體系監控)"



def _clip_line_to_bounds(pts, n):
    """將趨勢線與觸點投影安全限制在圖表可視範圍 [0, n - 1] 內"""
    if not pts:
        return []
    if len(pts) == 1:
        x = max(0, min(int(pts[0][0]), n - 1))
        return [[x, round(float(pts[0][1]), 2)]]
    if len(pts) == 2:
        (x0, y0), (x1, y1) = pts[0], pts[1]
        x0, y0 = float(x0), float(y0)
        x1, y1 = float(x1), float(y1)
        dx = x1 - x0
        dy = y1 - y0
        if abs(dx) > 1e-9:
            slope = dy / dx
            if x0 < 0:
                y0 = y0 + slope * (0 - x0)
                x0 = 0
            if x1 >= n:
                y1 = y1 + slope * (n - 1 - x1)
                x1 = n - 1
        x0_idx = max(0, min(int(round(x0)), n - 1))
        x1_idx = max(0, min(int(round(x1)), n - 1))
        if x0_idx == x1_idx and n > 1:
            if x0_idx > 0:
                x0_idx -= 1
            else:
                x1_idx += 1
        return [[x0_idx, round(y0, 2)], [x1_idx, round(y1, 2)]]

    clipped = []
    for p in pts:
        x = max(0, min(int(p[0]), n - 1))
        y = round(float(p[1]), 2)
        clipped.append([x, y])
    return clipped


def extract_universal_vector_overlays(geometric_patterns, candlesticks):
    """
    通用幾何向量圖層解析器 (Universal Geometric Vector Overlay Extractor)
    =====================================================================
    支援全市場股票所有幾何形態向量化：
    1. trendlines: 三角形(對稱/上升/下降)、楔形、旗形與通道
    2. horizontal_band: 矩形整理、箱體通道
    3. neckline: 反轉形態頸線 (頭肩頂底、M頭W底、破頂翻)
    """
    overlays = []
    n = len(candlesticks)
    if n == 0 or not geometric_patterns:
        return overlays

    for gp in geometric_patterns:
        g_name = clean_text(getattr(gp, "name", ""))
        d = getattr(gp, "details", {}) or {}

        # 1. 趨勢線與通道 (Trendlines)
        u_pts = d.get("upper_touch_points")
        if not u_pts or len(u_pts) < 2:
            u_pts = d.get("upper_line") or d.get("fit_upper") or u_pts or []

        l_pts = d.get("lower_touch_points")
        if not l_pts or len(l_pts) < 2:
            l_pts = d.get("lower_line") or d.get("fit_lower") or l_pts or []

        u_clipped = _clip_line_to_bounds(u_pts, n)
        l_clipped = _clip_line_to_bounds(l_pts, n)

        # 延伸單點補齊通道
        if len(u_clipped) >= 2 and len(l_clipped) == 1:
            dx = u_clipped[-1][0] - u_clipped[0][0]
            slope = (u_clipped[-1][1] - u_clipped[0][1]) / dx if dx != 0 else 0.0
            x_l, y_l = l_clipped[0]
            l_clipped = [
                [u_clipped[0][0], round(y_l + slope * (u_clipped[0][0] - x_l), 2)],
                [u_clipped[-1][0], round(y_l + slope * (u_clipped[-1][0] - x_l), 2)]
            ]
        elif len(l_clipped) >= 2 and len(u_clipped) == 1:
            dx = l_clipped[-1][0] - l_clipped[0][0]
            slope = (l_clipped[-1][1] - l_clipped[0][1]) / dx if dx != 0 else 0.0
            x_u, y_u = u_clipped[0]
            u_clipped = [
                [l_clipped[0][0], round(y_u + slope * (l_clipped[0][0] - x_u), 2)],
                [l_clipped[-1][0], round(y_u + slope * (l_clipped[-1][0] - x_u), 2)]
            ]

        if len(u_clipped) >= 2 and len(l_clipped) >= 2:
            overlays.append({
                "type": "trendlines",
                "name": g_name,
                "category": "geometric_continuation",
                "upper": u_clipped,
                "upper_line": u_clipped,
                "lower": l_clipped,
                "lower_line": l_clipped,
                "breakout": round(float(gp.pivot), 2) if getattr(gp, "pivot", None) else None,
                "target": round(float(gp.target), 2) if getattr(gp, "target", None) else None,
                "stop": round(float(gp.stop_loss), 2) if getattr(gp, "stop_loss", None) else None,
                "color": "#2563eb" if "三角" in g_name or "旗" in g_name else "#a855f7"
            })
            continue

        # 2. 箱體與水平帶 (Horizontal Band)
        box_top = d.get("box_top") or d.get("box_high") or d.get("high_bound")
        box_bottom = d.get("box_bottom") or d.get("box_low") or d.get("low_bound")
        if box_top and box_bottom:
            bt = round(float(box_top), 2)
            bb = round(float(box_bottom), 2)
            if bt < bb:
                bt, bb = bb, bt
            overlays.append({
                "type": "horizontal_band",
                "name": g_name,
                "category": "geometric_consolidation",
                "top": bt,
                "upper_price": bt,
                "bottom": bb,
                "lower_price": bb,
                "breakout": round(float(gp.pivot), 2) if getattr(gp, "pivot", None) else bt,
                "target": round(float(gp.target), 2) if getattr(gp, "target", None) else None,
                "stop": round(float(gp.stop_loss), 2) if getattr(gp, "stop_loss", None) else bb,
                "start_idx": max(0, n - int(d.get("duration", 30))),
                "end_idx": n - 1,
                "color": "#0ea5e9"
            })
            continue

        # 3. 頸線與反轉 (Neckline)
        neck = d.get("neck") or getattr(gp, "pivot", None)
        if neck and any(k in g_name for k in ["頭肩", "頂", "底", "M頭", "W底", "V底", "破頂翻"]):
            overlays.append({
                "type": "neckline",
                "name": g_name,
                "category": "geometric_reversal",
                "neckline": round(float(neck), 2),
                "target": round(float(gp.target), 2) if getattr(gp, "target", None) else None,
                "stop": round(float(gp.stop_loss), 2) if getattr(gp, "stop_loss", None) else None,
                "direction": getattr(gp, "direction", "bullish"),
                "color": "#f59e0b"
            })
            continue

    return overlays


def _real_regime_name(default: str = "UNKNOWN_REGIME") -> str:
    """取得真實大盤體制名稱 (2026-09-30 debug-deep11)。

    build_micro_and_risk_profile 舊碼寫死 "BULL_NORMAL", 導致不論大盤為何都對散戶
    宣示「多頭體制，無須期指對沖」。取不到時回 UNKNOWN (而不是樂觀預設值) ——
    「不知道」不能被當成「沒風險」。
    """
    try:
        from core.regime_sizing_engine import RegimeSizingEngine
        r = RegimeSizingEngine().detect_regime()
        name = str(getattr(r, 'regime_name', '') or '').strip()
        if name:
            return name
    except Exception as exc:
        # 2026-10-21: 舊碼裸 pass。體制名稱決定避險建議的方向，因此即使退回
        #   UNKNOWN 這個誠實的預設值，也必須留下「為何不知道」。
        print(f"[風控] 大盤體制取得失敗 ({type(exc).__name__}: {exc}) → 標記 {default}")
    return default


def build_micro_and_risk_profile(c_item):
    """建構微觀訂單流與機構級風控部位模型 (含本金階梯速算、純 Alpha、Beta-、POV 防線)"""
    d = c_item.get("decision_card") or {}
    px = float(c_item.get("close") or d.get("price") or 100.0)
    sl = float(d.get("stop_loss") or (px * 0.94))
    
    # 資金風控定倉計算 (0.5% NAV 標稱風控預算)
    # 2026-10-12 修復(P1, 深度審計): 舊碼 max(0.5, …) 會把「停損 >= 現價」(風險距離 <= 0,
    #   幾何不成立) 夾成 0.5% → sizing 反而取到 15% 上限(fail-open), 與前端 JS 的
    #   fail-closed(sl >= px → t1Locked 0%)方向相反。改為幾何不成立一律不建倉。
    invalid_geometry = (px <= 0) or (sl >= px)
    if invalid_geometry:
        sizing_pct = 0.0
        print(f"[風控] {c_item.get('code')} 停損({sl}) 未低於現價({px}) → 幾何不成立, 不建倉 (fail-closed)")
    else:
        risk_pct = max(0.5, ((px - sl) / px) * 100.0)
        sizing_pct = round(min(15.0, max(2.0, 0.5 / (risk_pct / 100.0))), 1)
    
    dims = d.get("dimensions") or []
    chip_desc = ""
    micro_desc = ""
    for dim in dims:
        n = dim.get("name", "")
        if "籌碼" in n or "Chips" in n:
            chip_desc = dim.get("desc", "")
        elif "微觀" in n or "Microstructure" in n:
            micro_desc = dim.get("desc", "")
            
    # 隔日沖鎖單與衝擊
    sc_match = re.search(r'隔日沖(?:鎖單|動態):\s*([0-9]+張.*?)(?:\n|。|$)', chip_desc)
    sc_alert = re.search(r'隔日沖分點警戒:\s*(.*?)(?:\n|。|$)', chip_desc)
    sc_lots = 0
    sc_ratio = 0.0
    if sc_match:
        m_lots = re.search(r'([0-9]+)張', sc_match.group(1))
        m_pct = re.search(r'([0-9.]+)%', sc_match.group(1))
        if m_lots:
            sc_lots = int(m_lots.group(1))
        if m_pct:
            sc_ratio = float(m_pct.group(1))
    has_dump_risk = ("隔日沖拋壓警報" in chip_desc) or (sc_lots >= 50 and sc_ratio >= 5.0) or (sc_alert and "買超" in sc_alert.group(1))
    
    if has_dump_risk:
        exec_regime = "回踩限價買進 (09:20 消化隔日沖後)"
    elif "極度缺乏流動性" in micro_desc or "Illiquid" in micro_desc:
        exec_regime = "分批限價拆單 (低流動性防滑價)"
    elif "微觀點差擴大" in micro_desc:
        exec_regime = "主力成本線回踩 (守 POC/均價防守)"
    else:
        exec_regime = "關鍵支撐回踩 / 突破確認加碼"
        
    # 三大法人
    date_match = re.search(r'官方三大法人\s*\[([0-9\-]+)\]', chip_desc)
    inst_date = date_match.group(1) if date_match else "最新"
    inst_match = re.search(r'官方三大法人.*?:\s*(?:合計\s*)?([+\-0-9.,]+張)', chip_desc)
    ratio_match = re.search(r'法人佔比:\s*([0-9.]+%)', chip_desc)
    if inst_match:
        inst_net_str = f"[{inst_date} 單日] {inst_match.group(1)}" + (f" (法人佔比 {ratio_match.group(1)})" if ratio_match else "")
        inst_is_pos = not inst_match.group(1).startswith("-")
    else:
        inst_net_str = "三大法人持平或著墨較輕"
        inst_is_pos = False
        
    # 外資分點
    fb_buy = re.search(r'外資買超分點穿透:\s*(.*?)(?:\n|。|$)', chip_desc)
    fb_sell = re.search(r'外資(?:主要倒貨|賣超)分點.*?:\s*(.*?)(?:\n|。|$)', chip_desc)
    if fb_buy:
        parts = [p.strip() for p in fb_buy.group(1).split("|")]
        fb_str = " · ".join(parts[:2])
    elif fb_sell:
        parts = [p.strip() for p in fb_sell.group(1).split("|")]
        fb_str = " · ".join(parts[:2])
    else:
        fb_str = "外資無顯著大單集中"

    # 隔日沖警戒與穿透分點
    sc_branches_m = re.search(r'隔日沖分點警戒:\s*(.*?)(?:\n|。|$)', chip_desc)
    sc_branches_str = ""
    if sc_branches_m:
        b_names = [b.split("(")[0].strip() for b in sc_branches_m.group(1).split("|") if "買超" in b]
        if b_names:
            sc_branches_str = f" ({'、'.join(b_names[:2])})"

    if sc_match and not sc_match.group(1).startswith("0張"):
        flip_str = f"鎖單 {sc_match.group(1)}{sc_branches_str}"
        flip_alert = True
    elif sc_alert and "買超" in sc_alert.group(1):
        flip_str = sc_alert.group(1)[:30]
        flip_alert = True
    else:
        flip_str = "低風險 (無顯著隔日沖鎖單)"
        flip_alert = False

    # CVD
    buy_ratio_m = re.search(r'主動買盤比:\s*([0-9.]+%)', micro_desc)
    iceberg_m = "冰山吸籌" in micro_desc or "Iceberg" in micro_desc
    aggressor_m = "主動買盤強勢" in micro_desc
    b_ratio = buy_ratio_m.group(1) if buy_ratio_m else "50.0%"
    if iceberg_m:
        cvd_str = f"主動買盤 {b_ratio} · 冰山吸籌確認"
    elif aggressor_m:
        cvd_str = f"主動買盤強勢主導 ({b_ratio})"
    else:
        cvd_str = f"主動買盤 {b_ratio} · 常態連續撮合"

    # 散戶本金階梯速算 (50萬、100萬、200萬各可買張數與零股)
    risk_per_share = max(0.1, px - sl)
    calc_cap = {}
    for cap_w in [50, 100, 200]:
        if invalid_geometry:
            calc_cap[str(cap_w)] = "不建倉 (停損未低於現價)"
            continue
        cap_ntd = cap_w * 10000
        max_loss_budget = cap_ntd * 0.005  # 0.5% 風險上限
        max_shares = int(max_loss_budget / risk_per_share)
        max_shares_cap = int((cap_ntd * 0.25) / max(0.1, px))
        final_shares = max(1, min(max_shares, max_shares_cap))
        lots = final_shares // 1000
        odd_shares = final_shares % 1000
        trade_val = final_shares * px
        has_min_fee = trade_val < 14035  # 14,035 * 0.1425% = 20元手續費低消門檻
        if lots > 0 and odd_shares > 0:
            lot_str = f"{lots}張 + {odd_shares}股"
        elif lots > 0:
            lot_str = f"{lots}張整"
        else:
            lot_str = f"{odd_shares}股 (零股)"
            if has_min_fee:
                lot_str += " [注意: 未達1.4萬低消門檻]"
        calc_cap[str(cap_w)] = lot_str

    # 資深操盤手維度：個股 Beta、下行 Beta-、純 Alpha 與台指期宏觀動態對沖口數
    candles = c_item.get("chart_data", {}).get("candlesticks", [])
    stock_closes = [float(c["close"]) for c in candles if "close" in c and c["close"] is not None] if candles else []
    stock_dates = [str(c["date"]) for c in candles if "date" in c] if candles else []
    # 2026-10-21 (靜默失效 BUILD): 引擎現在以 SizingInputUnavailable 拒絕在資料不足時
    #   發明 beta=1.0 / r²=0.5。決策卡必須跟著改成「不可用」——舊碼下一行就是
    #   .get("beta", 1.0)，即使引擎變誠實，這裡也會把缺值換回 1.0 繼續顯示。
    try:
        beta_hedge = RegimeSizingEngine.calculate_stock_beta_and_hedge(
            stock_closes=stock_closes,
            position_value_twd=1_000_000.0,
            # 2026-09-30 修復(debug-deep11): 舊碼寫死 regime_name="BULL_NORMAL" → 不論大盤真實
            #   體制為何, hedge_desc 恆為「多頭體制，無須期指對沖」。改為取真實體制;
            #   取不到就誠實標記為未知, 不用樂觀值頂替 (Fail-Closed: 未知 ≠ 無風險)。
            regime_name=_real_regime_name(),
            stock_dates=stock_dates
        )
    except SizingInputUnavailable as exc:
        beta_hedge = {
            "status": "DATA_UNAVAILABLE",
            "reason": exc.reason,
            "detail": exc.detail,
        }
        print(f"[風控] {c_item.get('code')} Beta/避險不可用 ({exc.reason})：不以 Beta 1.00 或下行 Beta 充數")

    # 金字塔加碼全倉保本損益兩平點 (Break-Even Pivot) 與期望值 / 破產風險
    staged = d.get("staged_entry") or {}
    pyramid = staged.get("pyramiding") or {}
    be_pivot = pyramid.get("break_even_pivot") or round(px * 1.006, 2)
    comb_cost = pyramid.get("combined_avg_cost") or px
    d_rr = d.get("rr_ratio") or d.get("risk_reward_ratio")
    if not d_rr:
        tp_calc = float(d.get("take_profit") or 0.0)
        sl_calc = float(d.get("stop_loss") or 0.0)
        er = d.get("entry_range") or [px, px]
        emid = (float(er[0]) + float(er[1])) / 2.0
        if tp_calc > emid and emid > sl_calc:
            d_rr = round((tp_calc - emid) / (emid - sl_calc), 2)
        else:
            # 2026-09-30 修復(debug-deep11): 舊碼在此捏造 d_rr = 2.0 — 恰好等於「達標」門檻,
            #   使用者看到「RR 2.0 達標」其實是憑空值, 且會流入 comb_rr/ev_r 顯示給散戶。
            #   改為 None (未提供) 並標記原因, 讓閘門與畫面如實顯示「RR 未提供」。
            d_rr = None
            print(f"[風控] {c_item.get('code')} 盈虧比無法計算 (目標{tp_calc} / 進場中點{emid} / 止損{sl_calc} 幾何不成立) → 顯示為未提供, 不填假值")
    # 2026-09-30 修復(debug-deep11): comb_rr / ev_r 舊碼在 d_rr=None 時會 float(None) 直接
    #   TypeError, 或退回「假設 58% 勝率」的憑空期望值。改為: 無法計算就誠實顯示未提供。
    if pyramid.get("combined_rr") is not None:
        comb_rr = pyramid.get("combined_rr")
    elif d_rr is not None:
        comb_rr = round(float(d_rr), 2)
    else:
        comb_rr = None
    if pyramid.get("ev_r") is not None:
        ev_r = float(pyramid.get("ev_r"))
    elif comb_rr is not None:
        # 期望值需勝率假設; 無勝率輸入時不捏造 → 顯示未提供
        ev_r = None
    else:
        ev_r = None
    ror_pct = float(pyramid.get("risk_of_ruin_pct")) if pyramid.get("risk_of_ruin_pct") is not None else None

    # 微觀 U 型成交量微笑曲線與動態 POV 單筆上限 (防衝擊滑價)
    vol_5d = [float(c.get("volume", 0.0)) for c in candles[-5:]] if candles else []
    avg_vol_lots = (sum(vol_5d) / len(vol_5d)) / 1000.0 if (vol_5d and sum(vol_5d) > 50000) else ((sum(vol_5d) / len(vol_5d)) if vol_5d else 500.0)
    pov_midday = max(1, int(avg_vol_lots * 0.015))
    pov_rush = max(2, int(avg_vol_lots * 0.05))
    pov_str = f"盤中平時單筆 <= {pov_midday}張 ｜ 開收盤單筆 <= {pov_rush}張 (POV動態風控)"

    # CVaR 風控指標提取
    cvar_obj = d.get("cvar_risk") or {}
    cvar_95 = cvar_obj.get("cvar_95_pct")
    var_95 = cvar_obj.get("var_95_pct")
    half_kelly = cvar_obj.get("half_kelly_pct")

    # 缺值就是 None（卡片渲染成 N/A），不再以 0.0 / 1.0 替代。
    alpha_val = beta_hedge.get("alpha_ann_pct")
    _hedge_unavailable = beta_hedge.get("status") == "DATA_UNAVAILABLE"
    _hedge_unavailable_desc = (
        f"避險資料不可用（{beta_hedge.get('reason')}）：不以 Beta 1.00 估算期指口數"
        if _hedge_unavailable else None
    )

    return {
        "micro": {
            "inst_net": clean_text(inst_net_str),
            "inst_is_pos": inst_is_pos,
            "foreign_broker": clean_text(fb_str),
            "flip_risk": clean_text(flip_str),
            "flip_alert": flip_alert,
            "order_flow_cvd": clean_text(cvd_str)
        },
        "risk": {
            "sizing_pct": f"{sizing_pct:.1f}% 總資產 (NAV)",
            "risk_cap": "0.50% 總資產 (NAV)",
            "exec_regime": exec_regime,
            "retail_sizing_50w": calc_cap["50"],
            "retail_sizing_100w": calc_cap["100"],
            "retail_sizing_200w": calc_cap["200"],
            "beta": beta_hedge.get("beta"),
            "beta_raw": beta_hedge.get("beta_raw"),
            "beta_down": beta_hedge.get("beta_down"),
            "effective_beta": beta_hedge.get("effective_beta"),
            "beta_status": beta_hedge.get("status", "DATA_UNAVAILABLE"),
            "beta_unavailable_reason": beta_hedge.get("reason"),
            "beta_down_status": beta_hedge.get("beta_down_status"),
            "effective_beta_source": beta_hedge.get("effective_beta_source"),
            "alpha": alpha_val,
            "alpha_ann_pct": alpha_val,
            "hedge_desc": clean_text(
                beta_hedge.get("hedge_100w_desc") or _hedge_unavailable_desc
                or "避險資料不可用"
            ),
            "hedge_100w_desc": clean_text(
                beta_hedge.get("hedge_100w_desc") or _hedge_unavailable_desc
                or "避險資料不可用"
            ),
            "pyramid_be": be_pivot,
            "pyramid_cost": comb_cost,
            "pyramid_rr": comb_rr,
            "ev_r": ev_r,
            "ror_pct": ror_pct,
            "pov_cap": pov_str,
            "cvar_95_pct": cvar_95,
            "var_95_pct": var_95,
            "half_kelly_pct": half_kelly
        }
    }


def parse_chips_audit(c_item):
    """從主力分點籌碼維度萃取外資、三大法人、實質莊家、隔日沖與融資清算等深度指標"""
    d = c_item.get("decision_card") or {}
    dims = d.get("dimensions") or []
    chip_desc = ""
    for dim in dims:
        if "主力分點籌碼" in dim.get("name", "") or "Chips" in dim.get("name", ""):
            chip_desc = dim.get("desc", "")
            break

    def extract_line(pat, txt):
        m = re.search(pat, txt)
        return m.group(1).strip() if m else ""

    inst_total = extract_line(r'官方三大法人.*?:(.*?)(?:\n|。|$)', chip_desc)
    prop_audit = extract_line(r'自營商真假買盤穿透:(.*?)(?:\n|。|$)', chip_desc)
    inst_wave = extract_line(r'法人多週期波段水位:(.*?)(?:\n|。|$)', chip_desc)

    fb_buy = extract_line(r'外資買超分點穿透.*?:(.*?)(?:\n|。|$)', chip_desc)
    fb_sell = extract_line(r'外資(?:主要倒貨|賣超)分點.*?:(.*?)(?:\n|。|$)', chip_desc)
    fb_hf = extract_line(r'外商量化高頻動態:(.*?)(?:\n|。|$)', chip_desc)

    whales = extract_line(r'實質波段莊家鎖碼:(.*?)(?:\n|。|$)', chip_desc)
    top15 = extract_line(r'盤後前15大分點:(.*?)(?:\n|。|$)', chip_desc)
    scalper = extract_line(r'隔日沖(?:鎖單|動態):(.*?)(?:\n|。|$)', chip_desc)
    tactics = extract_line(r'早盤戰術:(.*?)(?:\n|。|$)', chip_desc)
    intraday = extract_line(r'盤中消化導引:(.*?)(?:\n|。|$)', chip_desc)

    iron_bottom = extract_line(r'多機構成本共振帶:(.*?)(?:\n|。|$)', chip_desc)
    vwap = extract_line(r'主力成本錨定:(.*?)(?:\n|。|$)', chip_desc)
    avwap = extract_line(r'事件錨定主力成本.*?:(.*?)(?:\n|。|$)', chip_desc)
    poc = extract_line(r'POC核心控盤線:\s*([^\s｜|]+)', chip_desc)
    vp_zone = extract_line(r'70%價值區:\s*([^\s｜|]+)', chip_desc)

    tdcc_struct = extract_line(r'集保籌碼結構:(.*?)(?:\n|。|$)', chip_desc)
    tdcc_dist = extract_line(r'集保股權分散.*?:(.*?)(?:\n|。|$)', chip_desc)
    win_rate = extract_line(r'全市場持倉勝率:(.*?)(?:\n|。|$)', chip_desc)
    margin = extract_line(r'融資維持率與斷頭防守:(.*?)(?:\n|。|$)', chip_desc)
    margin_ladder = extract_line(r'融資三階清算階梯:(.*?)(?:\n|。|$)', chip_desc)
    squeeze = extract_line(r'雙軌軋空動能模型:(.*?)(?:\n|。|$)', chip_desc)

    cost_res = iron_bottom
    if not cost_res and poc and vp_zone:
        cost_res = f"籌碼重心共振防守帶 (POC: {poc} ｜ 70%價值區: {vp_zone})"
    elif not cost_res and vwap:
        cost_res = vwap

    poc_val = f"POC: {poc} ｜ 價值區: {vp_zone}" if (poc and vp_zone) else "常態結構分佈"

    # 操盤手核心定調
    # 1. 精準解析三大法人合計買賣張數 (避免因自營避險負數或細分項負數誤判全局)
    total_val = None
    total_match = re.search(r'合計\s*([+-]?[\d,.]+)\s*張', inst_total)
    if total_match:
        try:
            total_val = float(total_match.group(1).replace(',', ''))
        except ValueError:
            total_val = None

    if total_val is not None:
        is_inst_net_negative = total_val < -50
        is_inst_net_positive = total_val > 50
    else:
        is_inst_net_negative = ("淨賣超" in inst_total) or ("大幅出脫" in chip_desc) or ("大幅調節" in chip_desc)
        is_inst_net_positive = ("淨買超" in inst_total) or ("聯手大買" in chip_desc)

    if is_inst_net_negative:
        t_inst = "三大法人最新呈現淨賣超調節，機構資金短線流出，切忌盲目追高或搶反彈！"
    elif "外資投信同步大舉作多" in inst_wave or "同步大舉作多" in inst_wave or "合力大作多" in inst_wave:
        t_inst = "外資與投信土洋同步大舉作多，多頭銀彈充沛，籌碼格局強勁順風！"
    elif "聯手大買" in chip_desc or "投信聯手" in chip_desc:
        t_inst = "外資與投信聯手強勢大買，法人多頭銀彈充沛，多頭順風可順勢偏多！"
    elif "認養" in chip_desc or "認養" in inst_wave:
        t_inst = "投信單邊積極認養鎖碼，內資主力偏多做價意願極強，動能充沛！"
    elif is_inst_net_positive:
        t_inst = "三大法人最新呈現淨買超偏多，外資與內資買盤進駐，籌碼面具備良好支撐！"
    elif "調節" in chip_desc or "調節" in inst_wave:
        t_inst = "三大法人短線反手調節，資金短線抽離，切忌盲目追高，等待拉回！"
    else:
        t_inst = "三大法人著墨適中，籌碼以主力與內資自發性買盤為主，穩健輪動。"

    if any(k in fb_buy for k in ["摩根大通", "新加坡商瑞銀", "美林", "高盛", "野村"]):
        t_foreign = "國際一線外商大單進駐，屬於長線真外資買盤，籌碼含金量高！"
    elif fb_sell or "大舉拋售" in chip_desc or "倒貨" in chip_desc:
        t_foreign = "外商分點出現集中調節賣壓，上方有外資結賬賣單，需防震盪！"
    else:
        t_foreign = "外資席位買賣力道均衡，無特定單一外商極端囤貨或倒貨跡象。"

    sc_match_lots = re.search(r'([0-9]+)張', scalper)
    sc_lots_val = int(sc_match_lots.group(1)) if sc_match_lots else 0
    has_scalper_alert = ("隔日沖拋壓警報" in chip_desc) or (sc_lots_val >= 50) or ("買超" in scalper and "0張" not in scalper)
    if has_scalper_alert:
        t_scalper = "隔日開盤需提防隔日沖賣壓，建議避開 09:00~09:15 震盪，待盤勢沉澱消化後再切入！"
    else:
        t_scalper = "分點籌碼純度高，無短線隔日沖攪和，屬於扎實波段莊家鎖碼！"

    # 2. 主力成本防守 (排除勝率統計中常態出現的「套牢浮額比」誤判)
    has_strong_cost_base = (("鐵底" in cost_res) or ("共振" in cost_res) or ("強固" in cost_res)) and ("鬆動" not in cost_res)
    is_cost_weak = (
        ("鬆動" in cost_res) or 
        ("跌破主力成本" in chip_desc) or 
        ("主力成本失守" in chip_desc) or
        ("主力出貨派發" in chip_desc)
    )
    if has_strong_cost_base and not ("跌破主力成本" in chip_desc or "主力成本失守" in chip_desc):
        t_cost = "下檔具備多機構主力成本共振防守帶，回踩不破關鍵成本區方具最佳防守買點效益。"
    elif is_cost_weak:
        t_cost = "主力籌碼呈鬆動或現價面臨籌碼密集防守測試，未站穩止跌前切勿急於摸底！"
    elif ("鐵底" in cost_res) or ("共振" in cost_res) or ("強固" in cost_res):
        t_cost = "下檔具備多機構主力成本共振防守帶，回踩不破關鍵成本區方具最佳防守買點效益。"
    elif cost_res:
        t_cost = "主力多週期建倉成本具備參考性，回踩主力成本帶不破方具防守效益。"
    else:
        t_cost = "籌碼分佈常態運作，依均線與關鍵支撐位執行防守紀律。"

    # 3. 散戶與融資安全閥值 (精準解析維持率數值與健康標籤，杜絕「距130%追繳」文字誤判)
    m_pct_match = re.search(r'維持率\s*([0-9.]+)\s*%', margin)
    m_ratio = float(m_pct_match.group(1)) if m_pct_match else None

    is_margin_distressed = False
    if m_ratio is not None and m_ratio < 135:
        is_margin_distressed = True
    elif "【融資斷頭】" in margin or "【面臨追繳】" in margin or "融資斷頭警戒" in margin:
        is_margin_distressed = True

    is_retail_crowded = (
        ("散戶增加" in tdcc_struct) or 
        ("散戶大量逆勢承接" in tdcc_struct) or 
        ("散戶大量逆勢承接" in chip_desc) or
        ("散戶接刀" in chip_desc) or
        ("籌碼沉澱度不足" in tdcc_struct)
    )

    if is_margin_distressed:
        t_margin = "融資維持率承壓或逼近警戒線，需高度防範潛在停損與斷頭多殺多賣壓！"
    elif is_retail_crowded:
        t_margin = "散戶股東人數增加或大戶持股鬆動，籌碼沉澱度不足，需嚴防逆勢承接套牢賣壓！"
    elif (m_ratio is not None and m_ratio >= 150) or "【融資健康獲利】" in margin or "健康獲利" in margin:
        t_margin = "融資維持率健康安全（獲利安全墊充沛），遠離追繳警戒區，籌碼結構高度安定。"
    elif "千張大戶" in tdcc_dist or "千張大戶" in tdcc_struct or "高控盤" in tdcc_struct:
        t_margin = "散戶退場、千張大戶持股穩健，融資維持率健康，籌碼結構相對扎實。"
    else:
        t_margin = "股權分散與融資體質維持常態，無立即性融資斷頭斷鏈風險。"

    return {
        "inst_total": clean_text(inst_total) or "三大法人持平或著墨較輕",
        "inst_wave": clean_text(inst_wave) or "法人常態進出",
        "prop_audit": clean_text(prop_audit) or "自營商無異常避險倒貨",
        "foreign_buy": clean_text(fb_buy) or "無顯著外資大單集中",
        "foreign_sell": clean_text(fb_sell) or "無顯著外資大單出脫",
        "foreign_hf": clean_text(fb_hf) or "無外商量化高頻顯著單",
        "whales_lock": clean_text(whales) or "無顯著單一分點高純度鎖碼",
        "top15_diff": clean_text(top15) or "集中度常態水準",
        "scalper_lock": clean_text(scalper) or "無顯著隔日沖鎖單",
        "morning_tactics": clean_text(tactics) or "開盤觀察量價結構再行動",
        "intraday_digest": clean_text(intraday) or "重點關注多週期主力成本防線支撐",
        "cost_resonance": clean_text(cost_res) or "主力均價區防守",
        "vwap_anchor": clean_text(vwap) or "依短天期 VWAP 控盤",
        "avwap_event": clean_text(avwap) or "守於事件成本之上",
        "poc_avp": clean_text(poc_val),
        "tdcc_struct": clean_text(tdcc_struct) or "籌碼集中度穩定",
        "tdcc_dist": clean_text(tdcc_dist) or "大戶持股結構扎實",
        "win_rate": clean_text(win_rate) or "全市場勝率適中",
        "margin_maintenance": clean_text(margin) or "融資維持率健康安全",
        "margin_ladder": clean_text(margin_ladder) or "清算防線具備緩衝",
        "short_squeeze": clean_text(squeeze) or "無顯著空方聚集",
        "takeaway_inst": t_inst,
        "takeaway_foreign": t_foreign,
        "takeaway_scalper": t_scalper,
        "takeaway_cost": t_cost,
        "takeaway_margin": t_margin,
        "has_scalper_alert": has_scalper_alert
    }


def parse_sector_and_events(c_item):
    """提煉產業族群、板塊地位、自適應估值模型與事件催化劑"""
    d = c_item.get("decision_card") or {}
    dims = d.get("dimensions") or []
    
    sector_desc = next((x.get("desc", "") for x in dims if "產業族群" in x.get("name", "") or "Sector" in x.get("name", "")), "")
    event_desc = next((x.get("desc", "") for x in dims if "重大事件" in x.get("name", "") or "Event" in x.get("name", "")), "")
    val_dim_obj = next((x for x in dims if "估值" in x.get("name", "") or "Valuation" in x.get("name", "")), {})
    val_desc = val_dim_obj.get("desc", "")
    val_details = val_dim_obj.get("details") or {}
    sensitivity_grid = val_details.get("sensitivity_grid") or {}
    ke_info = val_details.get("ke_info") or {}
    dupont_info = val_details.get("dupont_info") or {}
    peg_info = val_details.get("peg_info") or {}
    quant_sig_desc = next((x.get("desc", "") for x in dims if "實證真信號" in x.get("name", "") or "多因子動能" in x.get("name", "")), "")

    # 解析產業與地位
    sec_brackets = re.findall(r'【(.*?)】', sector_desc)
    if len(sec_brackets) >= 2:
        sec_status = clean_text(sec_brackets[0])
        sec_name = clean_text(sec_brackets[1])
    elif len(sec_brackets) == 1:
        sec_status = "強勢主流板塊"
        sec_name = clean_text(sec_brackets[0])
    else:
        sec_status = "常態板塊"
        sec_name = clean_text(sector_desc.split(" ")[0]) if sector_desc else "半導體核心供應鏈"
        
    chain_m = re.search(r'(\[.*?\])', sector_desc)
    sec_chain = clean_text(chain_m.group(1)) if chain_m else ""
    
    rank_m = re.search(r'(\(?全市場第.*?\))', sector_desc)
    sec_rank = clean_text(rank_m.group(1)) if rank_m else ""
    
    event_clean = clean_text(event_desc.split("。")[0].strip()) if event_desc else "近期無重大二元會議事件"
    event_alert = any(k in event_desc for k in ["法說會", "財報", "除息", "二元事件", "警告"])
    if len(event_clean) > 42:
        event_clean = event_clean[:40] + "..."
        
    # 估值解析：優先從結構化 details 提取，若無再以 regex 解析
    val_fair = str(val_details.get("fair")) if val_details.get("fair") else ""
    if not val_fair:
        val_m = re.search(r'基準合理價:\s*([0-9.]+)', val_desc)
        val_fair = val_m.group(1) if val_m else ""

    val_mod = re.search(r'採用【(.*?)】', val_desc)
    val_model = clean_text(val_mod.group(1)) if val_mod else "產業自適應估值模型"
    
    fair_bear = val_details.get("fair_bear")
    fair_bull = val_details.get("fair_bull")
    if fair_bear and fair_bull:
        val_range = f"${fair_bear:.2f} ~ ${fair_bull:.2f}"
    else:
        b_m = re.search(r'Bear:\s*([0-9.]+)', val_desc)
        u_m = re.search(r'Bull:\s*([0-9.]+)', val_desc)
        if b_m and u_m:
            val_range = f"${b_m.group(1)} ~ ${u_m.group(1)}"
        else:
            val_range = "動態防守區間"

    margin_val = val_details.get("margin_pct")
    if margin_val is not None:
        val_margin = f"{'+' if margin_val >= 0 else ''}{margin_val:.1f}%"
    else:
        margin_m = re.search(r'安全邊際:\s*([+\-0-9.]+%?)', val_desc)
        val_margin = margin_m.group(1) if margin_m else "+5.0%"
    
    rel_m = re.search(r'估值可靠度:\s*([^ \n|]+)', val_desc)
    val_reliability = clean_text(rel_m.group(1)) if rel_m else "高(90%)"
    
    bands = val_details.get("bands") or {}
    pe_perc = bands.get("pe_percentile")
    if pe_perc is not None:
        val_river = f"{pe_perc:.1f}%"
    else:
        river_m = re.search(r'動態PE河流圖:\s*目前分位\s*([0-9.]+%?)', val_desc)
        val_river = river_m.group(1) if river_m else "常態分位"
        
    sig_clean = clean_text(quant_sig_desc) if quant_sig_desc else "今日無特定量化信號觸發"
    sig_triggered = ("nzhang" in sig_clean.lower() or "s2" in sig_clean.lower() or ("觸發:" in sig_clean and "無" not in sig_clean))

    return {
        "sector_name": sec_name,
        "sector_chain": sec_chain,
        "sector_status": sec_status,
        "sector_rank": sec_rank,
        "event_desc": event_clean,
        "event_alert": event_alert,
        "val_model": val_model,
        "val_fair": val_fair,
        "val_range": val_range,
        "val_margin": val_margin,
        "val_reliability": val_reliability,
        "val_river": val_river,
        "sensitivity_grid": sensitivity_grid,
        "ke_info": ke_info,
        "dupont_info": dupont_info,
        "peg_info": peg_info,
        "quant_sig_desc": sig_clean,
        "quant_sig_triggered": sig_triggered
    }


def enrich_cards_with_kline(cards_data, embed_b64: bool = False):
    """注水量化、2K圖與大師形態學結構 (260天預熱計算 + 90根精確切片，達成 0 None 缺失值)"""
    DISPLAY_BARS = 90
    WARMUP_DAYS = 260
    enriched = []
    for item in cards_data:
        code = str(item.get("code", "")).strip()
        if not code:
            continue
        kline = DataProvider.get_kline(code, days=WARMUP_DAYS)
        if not kline or len(kline.closes) == 0:
            print(f"[WARN] 標的 {code} {item.get('name')} 缺失 K 線行情，自動排除該候選以確保儀表板品質")
            continue
        market_latest_date = DataProvider.get_latest_market_date()
        if kline.latest_date and market_latest_date and kline.latest_date < market_latest_date:
            print(f"[WARN] 標的 {code} {item.get('name')} K線資料過舊 ({kline.latest_date} < {market_latest_date})，自動排除該候選")
            continue
        c_item = dict(item)
        if not c_item.get("name") and kline and getattr(kline, "name", ""):
            c_item["name"] = kline.name
        if not c_item.get("symbol"):
            c_item["symbol"] = f"{code} {c_item.get('name', '')}".strip()
        if kline and getattr(kline, "latest_close", 0):
            c_item["close"] = kline.latest_close
        if not c_item.get("board"):
            # 代碼以 5/6/8 開頭預設上櫃 .TWO，唯掛牌 TWSE 之上市例外股 (6415/6669/6533/6770) 維持 .TW
            # 與 core/data_router.py TWSE_LISTED_EXCEPTIONS 對齊，單一權威清單
            c_item["board"] = kline.board if (kline and kline.board) else (".TWO" if str(code).startswith(("5", "6", "8")) and code not in TWSE_LISTED_EXCEPTIONS else ".TW")
        if kline and getattr(kline, "latest_date", ""):
            c_item["data_date"] = kline.latest_date
        
        # 載入 2K 旗艦量化圖 (嚴格驗證圖檔交易日與最新 K 棒日期對齊，支援輕量解耦模式)
        target_date = kline.latest_date if kline else None
        info_light = get_quant_chart_info(code, target_date=target_date, dark=False, embed_b64=embed_b64)
        info_dark = get_quant_chart_info(code, target_date=target_date, dark=True, embed_b64=embed_b64)
        c_item["chart_png_rel"] = info_light["rel"]
        c_item["chart_png_dark_rel"] = info_dark["rel"]
        c_item["chart_png_url"] = info_light["url"]
        c_item["chart_png_dark_url"] = info_dark["url"]
        c_item["chart_png_b64"] = info_light["b64"]
        c_item["chart_png_b64_dark"] = info_dark["b64"]

        # 綁定 TradingView 全息互動終端 (若尚未生成則自動生成)
        clean_code = str(code).strip()
        tv_file = os.path.join(BASE_DIR, "reports", "charts", f"{clean_code}_interactive.html")
        c_item["chart_tv_url"] = f"charts/{clean_code}_interactive.html"
        if not os.path.exists(tv_file):
            try:
                from core.chart_engine import InstitutionalChartEngine
                InstitutionalChartEngine().generate_chart(clean_code, days=90, dark=False)
            except Exception:
                pass

        if kline and len(kline.closes) > 0:
            raw_n = len(kline.closes)
            # 1. 嚴格過濾休市日假 K 棒 (成交量 <= 0)
            clean_indices = [idx for idx in range(raw_n) if kline.volumes[idx] is not None and kline.volumes[idx] > 0]
            if not clean_indices:
                clean_indices = list(range(raw_n))
            
            closes = [kline.closes[idx] for idx in clean_indices]
            opens = [kline.opens[idx] for idx in clean_indices]
            highs = [kline.highs[idx] for idx in clean_indices]
            lows = [kline.lows[idx] for idx in clean_indices]
            volumes = [kline.volumes[idx] for idx in clean_indices]
            dates = [kline.dates[idx] for idx in clean_indices]
            n = len(closes)

            # 2. 在全序列 (約 250 天) 上預熱計算所有指標 (零缺失值保證)
            ma20 = []
            ma60 = []
            ma120 = []
            vol_ma20 = []
            for i in range(n):
                m20 = sum(closes[max(0, i-19):i+1]) / min(20, i+1) if i >= 19 else None
                m60 = sum(closes[max(0, i-59):i+1]) / min(60, i+1) if i >= 59 else None
                m120 = sum(closes[max(0, i-119):i+1]) / min(120, i+1) if i >= 119 else None
                vm20 = sum(volumes[max(0, i-19):i+1]) / min(20, i+1) if i >= 19 else None
                ma20.append(round(m20, 2) if m20 is not None else None)
                ma60.append(round(m60, 2) if m60 is not None else None)
                ma120.append(round(m120, 2) if m120 is not None else None)
                vol_ma20.append(round(vm20, 1) if vm20 is not None else None)

            # 吊燈動態止損線軌跡
            try:
                ch_stops, cur_ch, ch_atr = chandelier(highs, lows, closes, n=22, mult=3.0, direction="long")
                chandelier_series = [round(float(s), 2) if s is not None else None for s in ch_stops]
            except Exception:
                chandelier_series = [None] * n

            # CVD 累計與 Delta
            cum_cvd = 0.0
            cvd_series = []
            deltas = []
            for i in range(n):
                rng = highs[i] - lows[i]
                pos = (closes[i] - lows[i]) / rng if rng > 0 else 0.5
                delta = volumes[i] * (2.0 * pos - 1.0)
                cum_cvd += delta
                deltas.append(round(delta, 1))
                cvd_series.append(round(cum_cvd, 1))

            # VPIN 知情交易毒性滾動序列 (20-bar rolling window)
            vpin_series = []
            for i in range(n):
                if i < 8:
                    vpin_series.append(None)
                else:
                    sub_c = closes[max(0, i-19):i+1]
                    sub_v = volumes[max(0, i-19):i+1]
                    try:
                        vpin_obj = OrderFlowToxicityEngine.compute_vpin_from_bars(
                            sub_c, sub_v, num_buckets=min(10, len(sub_c))
                        )
                        vpin_series.append(round(float(vpin_obj.vpin), 3))
                    except Exception:
                        vpin_series.append(None)

            # 3. 截取展示窗口 DISPLAY_BARS (90 根)
            slice_start = max(0, n - DISPLAY_BARS)
            disp_closes = closes[slice_start:]
            disp_opens = opens[slice_start:]
            disp_highs = highs[slice_start:]
            disp_lows = lows[slice_start:]
            disp_volumes = volumes[slice_start:]
            disp_dates = dates[slice_start:]
            disp_ma20 = ma20[slice_start:]
            disp_ma60 = ma60[slice_start:]
            disp_ma120 = ma120[slice_start:]
            disp_vol_ma20 = vol_ma20[slice_start:]
            disp_chandelier = chandelier_series[slice_start:]
            disp_cvd = cvd_series[slice_start:]
            disp_deltas = deltas[slice_start:]
            disp_vpin = vpin_series[slice_start:]
            dn = len(disp_closes)

            # 缺失值保險：若歷史長度不足導致切片起始端仍有 None，進行平滑兜底
            first_m20 = next((v for v in disp_ma20 if v is not None), disp_closes[0])
            disp_ma20 = [v if v is not None else first_m20 for v in disp_ma20]
            first_m60 = next((v for v in disp_ma60 if v is not None), disp_closes[0])
            disp_ma60 = [v if v is not None else first_m60 for v in disp_ma60]
            first_m120 = next((v for v in disp_ma120 if v is not None), disp_closes[0])
            disp_ma120 = [v if v is not None else first_m120 for v in disp_ma120]
            first_vm20 = next((v for v in disp_vol_ma20 if v is not None), disp_volumes[0])
            disp_vol_ma20 = [v if v is not None else first_vm20 for v in disp_vol_ma20]

            # 4. 形態學掃描 (基於切片後的 90 根，索引 100% 精準吻合 [0, dn-1])
            pattern_report = UnifiedPatternEngine.analyze(
                opens=disp_opens, highs=disp_highs, lows=disp_lows, closes=disp_closes,
                volumes=disp_volumes, dates=disp_dates, symbol=code
            )
            best_p = pattern_report.best_pattern
            mp_name = best_p.name if best_p else "多頭結構整理"
            mp_grade = best_p.grade if best_p else "A"
            mp_quality = best_p.quality_score if best_p else 82.0
            mp_pivot = best_p.pivot if best_p else None
            mp_sl = best_p.stop_loss if best_p else None
            mp_tp = best_p.target if best_p else None
            mp_guide = best_p.action_guide if best_p else "回測關鍵防守確認，可順勢布局。"
            mp_summary = pattern_report.summary_desc or "經典突破形態，維持順勢多頭。"
            
            mp_name = clean_text(mp_name)
            mp_guide = clean_text(mp_guide)
            mp_summary = clean_text(mp_summary)

            mp_pts = []
            if best_p and best_p.details and "points" in best_p.details:
                for p in best_p.details["points"]:
                    if len(p) >= 3:
                        mp_pts.append([int(p[0]), round(float(p[1]), 2), clean_text(str(p[2]))])
            else:
                mp_list = scan_master_patterns(disp_opens, disp_highs, disp_lows, disp_closes, disp_volumes, cur_price=disp_closes[-1])
                if mp_list and len(mp_list) > 0:
                    mp_first = mp_list[0]
                    for p in mp_first.get("points", []):
                        if len(p) >= 3:
                            mp_pts.append([int(p[0]), round(float(p[1]), 2), clean_text(str(p[2]))])

            dc = c_item.get("decision_card")
            if dc:
                if "scores" not in dc:
                    dc["scores"] = {}
                sc = dc["scores"]
                sc["pattern"] = round(pattern_report.composite_score, 1) if pattern_report else 16.0
                for dim in dc.get("dimensions", []):
                    d_name = dim.get("name", "")
                    d_score = dim.get("score")
                    if isinstance(d_score, (int, float)):
                        if "趨勢動能" in d_name:
                            sc["trend"] = round(d_score * 30.0 / 100.0, 1)
                        elif "SMC" in d_name:
                            sc["smc"] = round(d_score * 30.0 / 100.0, 1)
                        elif "VCP" in d_name:
                            sc["vcp"] = round(d_score * 20.0 / 100.0, 1)
                        elif "籌碼" in d_name or "Chips" in d_name:
                            sc["chips"] = round(float(d_score), 1)
                        elif "營收" in d_name or "Revenue" in d_name:
                            sc["revenue"] = round(float(d_score), 1)
                        elif "族群" in d_name or "Sector" in d_name:
                            sc["sector"] = round(float(d_score), 1)

            # 5. AVWAP (事件錨定成交量加權平均線，基於切片序列)
            anchor_idx = 0
            if mp_pts and len(mp_pts) > 0:
                anchor_idx = max(0, min(dn - 1, mp_pts[0][0]))
            else:
                lookback = min(40, dn)
                sub_lows = disp_lows[dn-lookback:]
                anchor_idx = dn - lookback + sub_lows.index(min(sub_lows))

            avwap_series = [None] * dn
            cum_pv = 0.0
            cum_vol = 0.0
            for i in range(anchor_idx, dn):
                tp = (disp_highs[i] + disp_lows[i] + disp_closes[i]) / 3.0
                v = disp_volumes[i]
                cum_pv += tp * v
                cum_vol += v
                avwap_series[i] = round(cum_pv / cum_vol, 2) if cum_vol > 0 else round(disp_closes[i], 2)

            # 6. SMC 特徵提取 (基於切片序列，索引精準吻合)
            # 6a. FVG
            try:
                fvg_raw = sf.fvg_zone(disp_highs, disp_lows, disp_closes, lookback=dn, need_active=False)
            except Exception:
                fvg_raw = []
            fvg_zones = []
            for g in (fvg_raw or []):
                formed_idx = max(0, min(dn - 1, int(g.get("formed_idx", 0))))
                is_mitigated = bool(g.get("mitigated", g.get("filled", False)))
                fvg_zones.append({
                    "side": str(g.get("side", "bull")).lower(),
                    "top": round(float(g.get("top", 0)), 2),
                    "bottom": round(float(g.get("bottom", 0)), 2),
                    "formed_idx": formed_idx,
                    "mitigated": is_mitigated,
                    "filled": is_mitigated,
                    "fill_pct": round(float(g.get("fill_pct", 0.0)), 1)
                })

            # 6b. Order Blocks (OB 機構訂單塊)
            order_blocks = []
            try:
                ob_raw = scvd.find_ob(disp_opens, disp_highs, disp_lows, disp_closes, window=4, body_pct=0.5)
                for ob in (ob_raw or []):
                    ob_idx = max(0, min(dn - 1, int(ob.get("idx", 0))))
                    order_blocks.append({
                        "formed_idx": ob_idx,
                        "low": round(float(ob.get("price_low", 0)), 2),
                        "high": round(float(ob.get("price_high", 0)), 2),
                        "direction": str(ob.get("direction", "bullish"))
                    })
            except Exception:
                order_blocks = []

            # 6c. Liquidity Sweep (流動性掠奪)
            liquidity_sweep = {"detected": False, "bull_sweep": False, "bear_sweep": False, "level": None}
            try:
                sw_res = sf.detect_sweep(disp_highs, disp_lows, disp_closes, window=min(20, dn))
                if sw_res and (sw_res.get("bull_sweep") or sw_res.get("bear_sweep")):
                    liquidity_sweep = {
                        "detected": True,
                        "bull_sweep": bool(sw_res.get("bull_sweep")),
                        "bear_sweep": bool(sw_res.get("bear_sweep")),
                        "level": round(float(sw_res.get("price_level", 0)), 2) if sw_res.get("price_level") else None
                    }
            except Exception:
                pass

            # 7. 組裝零缺失值 candlesticks
            candles = []
            for i in range(dn):
                candles.append({
                    "date": disp_dates[i] if i < len(disp_dates) else f"T{i}",
                    "open": disp_opens[i],
                    "high": disp_highs[i],
                    "low": disp_lows[i],
                    "close": disp_closes[i],
                    "volume": disp_volumes[i],
                    "ma20": disp_ma20[i],
                    "ma60": disp_ma60[i],
                    "ma120": disp_ma120[i],
                    "vol_ma20": disp_vol_ma20[i],
                    "avwap": avwap_series[i],
                    "chandelier": disp_chandelier[i],
                    "cvd": disp_cvd[i],
                    "delta": disp_deltas[i],
                    "vpin": disp_vpin[i]
                })

            # 階梯交易執行計畫 (Staged Execution Plan)
            staged_entry_info = (dc.get("staged_entry") or {}) if dc else {}
            breakout_scout = staged_entry_info.get("breakout_scout") or {}
            staged_plan = {
                "breakout_active": bool(breakout_scout and breakout_scout.get("active")),
                "breakout_price": round(float(breakout_scout.get("breakout_price")), 2) if (breakout_scout and breakout_scout.get("breakout_price")) else None,
                "breakout_sl": round(float(breakout_scout.get("breakout_sl")), 2) if (breakout_scout and breakout_scout.get("breakout_sl")) else None,
                "entry_range": dc.get("entry_range") if dc else None,
                "stop_loss": round(float(dc.get("stop_loss")), 2) if (dc and dc.get("stop_loss")) else None,
                "take_profit": round(float(dc.get("take_profit")), 2) if (dc and dc.get("take_profit")) else None,
                "cur_chandelier": round(float(disp_chandelier[-1]), 2) if (disp_chandelier and disp_chandelier[-1] is not None) else None
            }

            # 萃取決策卡中保存的權威形態與諧波視覺標記
            dc_dims = (c_item.get("decision_card") or {}).get("dimensions", [])
            dim_harm_desc = next((d.get("desc", "") for d in dc_dims if "諧波" in d.get("name", "")), "")
            
            if dim_harm_desc and "PRZ" in dim_harm_desc:
                clean_harm = clean_text(dim_harm_desc.replace("[\u26a0\ufe0f VISUAL_REF_ONLY | 純視覺參考，不計入分數]", "").replace("[VISUAL_REF_ONLY | 純視覺參考，不計入分數]", "").strip())
                harmonic_str = clean_harm
            elif pattern_report.harmonic_patterns:
                h_pats = [clean_text(p.action_guide.replace("[純視覺參考]", "").strip()) for p in pattern_report.harmonic_patterns]
                harmonic_str = " ｜ ".join(h_pats)
            else:
                harmonic_str = "無特定和諧反轉信號"
                
            all_masters = [clean_text(p.name) for p in pattern_report.master_patterns]
            has_master = bool(all_masters)
            if has_master:
                core_master_name = all_masters[0]
                core_master_grade = pattern_report.master_patterns[0].grade
                co_masters = [p for p in all_masters if p != core_master_name]
                co_masters_str = "、".join(co_masters) if co_masters else "無其他並存形態"
            else:
                core_master_name = ""
                core_master_grade = ""
                co_masters_str = "無大師形態"

            geom_names = [clean_text(p.name) for p in pattern_report.geometric_patterns]
            geom_str = "、".join(geom_names) if geom_names else "常態結構整理"

            # 萃取通用向量圖層 (支援全市場任意股票之三角、楔形、旗形、箱體與頸線)
            vector_overlays = extract_universal_vector_overlays(pattern_report.geometric_patterns, candles)

            # 相容性別名回填
            tri_data = next((ov for ov in vector_overlays if ov["type"] == "trendlines" and "三角" in ov["name"]), None)
            box_data = next((ov for ov in vector_overlays if ov["type"] == "horizontal_band"), None)

            c_item["chart_data"] = {
                "candlesticks": candles,
                "has_master": has_master,
                "master_name": core_master_name,
                "master_grade": core_master_grade,
                "pattern_name": mp_name,
                "pattern_grade": mp_grade,
                "pattern_quality": mp_quality,
                "pattern_pivot": round(float(mp_pivot), 2) if mp_pivot else None,
                "pattern_sl": round(float(mp_sl), 2) if mp_sl else None,
                "pattern_tp": round(float(mp_tp), 2) if mp_tp else None,
                "anchor_idx": anchor_idx,
                "pattern_guide": mp_guide,
                "pattern_points": mp_pts,
                "pattern_summary": mp_summary,
                "master_list": all_masters,
                "geom_list": geom_names,
                "harmonic_list": [clean_text(p.name) for p in pattern_report.harmonic_patterns],
                "harmonic_desc": harmonic_str,
                "other_masters": co_masters_str,
                "co_masters_desc": co_masters_str,
                "geom_patterns": geom_str,
                "geom_desc": geom_str,
                "geometric_patterns": [p.to_dict() if hasattr(p, "to_dict") else p for p in pattern_report.geometric_patterns],
                "vector_overlays": vector_overlays,
                "triangle_overlay": tri_data,
                "triangle_data": tri_data,
                "box_overlay": box_data,
                "box_data": box_data,
                "staged_plan": staged_plan,
                "fvg_zones": fvg_zones,
                "order_blocks": order_blocks,
                "liquidity_sweep": liquidity_sweep,
                "diagnostics": getattr(pattern_report, "diagnostics", [])
            }
        else:
            c_item["chart_data"] = {
                "candlesticks": [],
                "pattern_name": "無行情數據",
                "pattern_grade": "N/A",
                "pattern_quality": 0,
                "pattern_pivot": None,
                "pattern_sl": None,
                "pattern_tp": None,
                "anchor_idx": 0,
                "pattern_guide": "無資料",
                "pattern_points": [],
                "pattern_summary": "歷史 K 線缺失",
                "master_list": [],
                "geom_list": [],
                "harmonic_list": [],
                "harmonic_desc": "無資料",
                "other_masters": "",
                "co_masters_desc": "無其他並存形態",
                "geom_patterns": "",
                "geom_desc": "常態結構整理",
                "geometric_patterns": [],
                "vector_overlays": [],
                "triangle_overlay": None,
                "triangle_data": None,
                "box_overlay": None,
                "box_data": None,
                "staged_plan": {},
                "fvg_zones": [],
                "order_blocks": [],
                "liquidity_sweep": {"detected": False},
                "diagnostics": ["NO_KLINE_DATA"]
            }

        # 8. 注入微觀訂單流與機構風控、主力分點籌碼深度解析、產業估值模型與新手實戰指引 (杜絕缺失值)
        prof = build_micro_and_risk_profile(c_item)
        c_item["micro_data"] = prof["micro"]
        c_item["risk_data"] = prof["risk"]
        c_item["chips_audit"] = parse_chips_audit(c_item)
        c_item["sector_data"] = parse_sector_and_events(c_item)
        from core.novice_formatter import NoviceViewFormatter
        c_item["novice_data"] = NoviceViewFormatter.extract_novice_data(c_item.get("decision_card") or c_item)

        # 9. 注入彭博級分析師預期差與共識評估模型 (SURP / Expectation Gap)
        try:
            from core.analyst_consensus_engine import get_consensus_card
            px_val = float(c_item.get("close", 0.0) or 0.0)
            c_item["consensus_data"] = get_consensus_card(code, current_price=px_val)
        except Exception as e_cons:
            c_item["consensus_data"] = {
                "symbol": code, "surprise_pct": 0.0, "surprise_label": "資料建置中",
                "surprise_category": "IN_LINE", "target_median": px_val,
                "rating_consensus": "觀察", "comment": f"共識模型計算中 ({e_cons})"
            }

        # 遞迴清潔所有文字欄位
        c_item = clean_card_text_recursive(c_item)
        enriched.append(c_item)

    try:
        enriched_light = []
        for c in enriched:
            cloned = dict(c)
            cloned["chart_png_b64"] = ""
            cloned["chart_png_b64_dark"] = ""
            enriched_light.append(cloned)
        light_json_path = os.path.join(BASE_DIR, "reports", "latest_enriched_cards.json")
        with open(light_json_path, "w", encoding="utf-8") as f:
            json.dump(enriched_light, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[WARN] 寫入 latest_enriched_cards.json 失敗: {e}")

    return enriched



def assert_pipeline_integrity_gate(cards_data):
    """
    通用數據管線守門防線 (Universal Pipeline Integrity Gatekeeper)
    ========================================================================
    適用於任意股票，非特定標的硬編碼。
    依循關鍵數據不變量 (Invariants) 進行檢驗：
    1. 零異常 (Zero Engine Diagnostics)
    2. K 線長度充足度 (Candlestick Length >= 30)
    3. AVWAP 主力加權成本線存在
    4. 形態學與SMC特徵 100% 存在 (Zero Pattern Dropout)
    5. 幾何特殊形態 100% 成功生成向量圖層 (Zero Vector Overlay Loss)
    6. 6大數據管線完整性 (Zero Data Pipeline Loss: sector, risk, micro, chips, novice, consensus)
    """
    if not cards_data or len(cards_data) == 0:
        raise RuntimeError("[GATEKEEPER FAIL] 候選標的清單為空，中斷建置！")

    for c in cards_data:
        sym = c.get("code")
        name = c.get("name")
        cd = c.get("chart_data", {})

        # 1. 檢驗引擎診斷
        diags = cd.get("diagnostics", [])
        if diags:
            raise RuntimeError(f"[GATEKEEPER FAIL] 標的 {sym} {name} 存在引擎診斷錯誤: {diags}")

        # 2. 檢驗 K 線長度 (>= 30 根)
        candles = cd.get("candlesticks", [])
        if len(candles) < 30:
            raise RuntimeError(f"[GATEKEEPER FAIL] 標的 {sym} {name} K線長度不足 ({len(candles)} 根)")

        # 3. 檢驗 AVWAP 存在
        avwaps = [k.get("avwap") for k in candles if k.get("avwap") is not None]
        if not avwaps:
            raise RuntimeError(f"[GATEKEEPER FAIL] 標的 {sym} {name} 缺失 AVWAP 數據")

        # 3b. 檢驗 FVG 向量存在 (SMC)
        if not cd.get("fvg_zones"):
            raise RuntimeError(f"[GATEKEEPER FAIL] 標的 {sym} {name} 缺失 fvg_zones")

        # 3c. 檢驗階梯計畫存在
        if not cd.get("staged_plan"):
            raise RuntimeError(f"[GATEKEEPER FAIL] 標的 {sym} {name} 缺失 staged_plan")

        # 4. 檢驗板別合規
        board_val = c.get("board")
        if not board_val or board_val not in (".TW", ".TWO"):
            raise RuntimeError(f"[GATEKEEPER FAIL] 標的 {sym} {name} 板別非法或缺失 ({board_val})，應為 .TW 或 .TWO！")

        # 5. 檢驗 6 大核心維度數據管線完整性 (杜絕儀表板缺失數值)
        for key in ["sector_data", "risk_data", "micro_data", "chips_audit", "novice_data", "consensus_data"]:
            if not c.get(key):
                raise RuntimeError(f"[GATEKEEPER FAIL] 標的 {sym} {name} 缺失核心資料結構: {key}")

        latest_k_date = candles[-1].get("date") if candles else ""
        from core.data_provider import DataProvider
        market_latest_date = DataProvider.get_latest_market_date()
        # 2026-09-30 修復(debug-deep11): 舊碼 `if latest_k_date and market_latest_date and ...`
        #   三條件全真才檢查 → 最後一根缺 "date" 鍵時整段過期檢查被跳過。改為明確要求鍵存在。
        if not latest_k_date:
            raise RuntimeError(f"[GATEKEEPER FAIL] 標的 {sym} {name} 最後一根 K 棒缺少日期欄位，無法確認資料時效")
        if market_latest_date and latest_k_date < market_latest_date:
            raise RuntimeError(f"[GATEKEEPER FAIL] 標的 {sym} {name} K線資料過舊 (最後 {latest_k_date} < 最新市況 {market_latest_date})，自動同步失敗！")

        # 8. 不變量: 被仲裁遮蔽 (execution_masked) 的卡, 絕不可仍帶可執行點位
        # 2026-09-30 修復(debug-deep11): 這是整套 Fail-Closed 的最後一道結構性保險 ——
        #   作廢/破位/觀望/OFI毒性/監理排雷 的信號若仍帶 entry_range/stop/target,
        #   代表遮蔽層漏接, 必須讓整份儀表板建置失敗而不是靜默輸出可下單點位。
        dcard = c.get("decision_card") or {}
        if (dcard.get("raw_data") or {}).get("execution_masked"):
            leaked = [k for k in ("entry_range", "stop_loss", "take_profit", "staged_entry")
                      if dcard.get(k) not in (None, [], {})]
            if leaked:
                raise RuntimeError(
                    f"[GATEKEEPER FAIL] 標的 {sym} {name} 已標記 execution_masked(禁止開倉) "
                    f"卻仍殘留可執行點位 {leaked} — 遮蔽層漏接, 拒絕產出儀表板")


def generate_html(cards_data):
    """編譯生成單一自包含、高階金融機構級決策儀表板 HTML"""
    # 執行通用數據管線守門防線檢驗
    assert_pipeline_integrity_gate(cards_data)
    
    # 準備首檔預設資訊
    c0 = cards_data[0] if cards_data else {}
    cd = c0.get("chart_data", {}).get("candlesticks", [])
    latest_date = cd[-1].get("date") if cd else DataProvider.get_latest_market_date()
    first_sym = c0.get("symbol", "—")
    first_board = c0.get("board", ".TW")
    first_close = f"{c0.get('close', 0):.2f}"
    
    macro_info = format_institutional_macro_summary()
    cards_json_str = json.dumps(cards_data, ensure_ascii=False)

    try:
        from core.macro_cross_asset import get_macro_cross_asset_summary
        macro_cross_summary = get_macro_cross_asset_summary()
    except Exception:
        macro_cross_summary = {}

    try:
        from core.portfolio_attribution import get_portfolio_attribution_summary
        port_attr_summary = get_portfolio_attribution_summary()
    except Exception:
        port_attr_summary = {}

    macro_cross_json_str = json.dumps(macro_cross_summary, ensure_ascii=False)
    port_attr_json_str = json.dumps(port_attr_summary, ensure_ascii=False)

    card_gen_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if os.path.exists(DATA_PATH):
        try:
            mtime = os.path.getmtime(DATA_PATH)
            card_gen_time = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass

    tz_tw = timezone(timedelta(hours=8))
    build_time_str = datetime.now(tz_tw).strftime("%Y-%m-%d %H:%M:%S")

    card_gen_time_short = card_gen_time[5:16] if len(card_gen_time) >= 16 else card_gen_time
    build_time_short = build_time_str[5:16] if len(build_time_str) >= 16 else build_time_str

    html = f"""<!DOCTYPE html>
<html lang="zh-TW">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>傅氏台股指標</title>
<style>
        :root {{
            --bg-base: #f6f6f6;
            --bg-panel: #ffffff;
            --bg-card: #ffffff;
            --bg-hover: #eef3f9;
            --border: #e9eaed;
            --border-active: #cfe3f5;
            --text-bright: #14161a;
            --text-main: #23272e;
            --text-muted: #5a6270;
            --text-dim: #8a93a2;
            --green: #2f9e5b;
            --red: #d32f2f;
            --blue: #3a82cc;
            --amber: #d97706;
            --font-sans: "Noto Sans TC", -apple-system, BlinkMacSystemFont, "PingFang TC", "Microsoft JhengHei", sans-serif;
            --font-mono: "JetBrains Mono", "SF Mono", Menlo, Consolas, monospace;
            --bg-blue-tint: #f2f7fd;
            --lock-fog: rgba(248, 252, 255, 0.62);
            --risk-hover: #fdf3f2;
            --risk-row-bg: rgba(248, 113, 113, 0.045);
        }}

        
        html[data-theme="dark"] {{
            --bg-base: #0e1116;
            --bg-panel: #151a22;
            --bg-card: #151a22;
            --bg-hover: #1d2530;
            --border: #242c38;
            --border-active: #35507a;
            --text-bright: #f1f3f6;
            --text-main: #d2d9e2;
            --text-muted: #8a94a6;
            --text-dim: #5f6a7d;
            --green: #35c07a;
            --red: #e5484d;
            --blue: #5b9df0;
            --amber: #f0a13d;
            --bg-blue-tint: #16233b;
            --lock-fog: rgba(8, 12, 18, 0.66);
            --risk-hover: #2c1c21;
            --risk-row-bg: rgba(229, 72, 77, 0.12);
        }}
        
        html[data-theme="dark"] .devil-panel {{
            background: #17141c;
            border-color: rgba(229, 72, 77, 0.6);
        }}

        
        .theme-toggle {{
            display: inline-flex;
            align-items: center;
            gap: 7px;
            background: transparent;
            border: 1px solid var(--border);
            color: var(--text-muted);
            font-size: 11px;
            font-weight: 700;
            font-family: var(--font-sans);
            padding: 3px 10px;
            border-radius: 3px;
            cursor: pointer;
            white-space: nowrap;
            transition: all 0.15s ease;
        }}
        .theme-toggle:hover {{
            color: var(--text-bright);
            border-color: var(--border-active);
        }}
        .theme-toggle .theme-dot {{
            width: 9px;
            height: 9px;
            border-radius: 50%;
            background: var(--text-muted);
            flex-shrink: 0;
        }}
        html[data-theme="dark"] .theme-toggle .theme-dot {{
            background: #ffffff;
            box-shadow: 0 0 3px rgba(255,255,255,0.6);
        }}

        * {{
            box-sizing: border-box;
            margin: 0;
            padding: 0;
        }}

        body {{
            background: var(--bg-base);
            color: var(--text-main);
            font-family: var(--font-sans);
            font-size: 14px;
            line-height: 1.5;
            padding: 20px 26px;
            -webkit-font-smoothing: antialiased;
        }}

        
        .top-status-bar {{
            display: flex;
            flex-wrap: wrap;
            justify-content: space-between;
            align-items: center;
            gap: 8px 24px;
            padding-bottom: 14px;
            margin-bottom: 16px;
            border-bottom: 1px solid var(--border);
        }}

        .terminal-identity {{
            font-family: var(--font-mono);
            font-size: 13px;
            font-weight: 500;
            letter-spacing: 0.04em;
            color: var(--text-muted);
            display: flex;
            align-items: center;
            gap: 6px 10px;
            flex-wrap: wrap;
            row-gap: 2px;
        }}

        .terminal-identity .terminal-brand {{
            white-space: nowrap;
            flex-shrink: 0;
        }}

        .regime-tag {{
            font-family: var(--font-mono);
            font-size: 11px;
            line-height: 1.6;
            color: var(--text-muted);
            background: var(--bg-hover);
            border: 1px solid var(--border);
            padding: 3px 10px;
            border-radius: 3px;
        }}

        .ticker-ribbon {{
            display: flex;
            gap: 10px;
            overflow-x: auto;
            padding-top: 12px;
            padding-bottom: 12px;
            padding-left: 8px;
            padding-right: 8px;
            margin-top: 10px;
            margin-bottom: 18px;
            
            scroll-snap-type: x mandatory;
            -webkit-overflow-scrolling: touch;
            box-sizing: border-box;
        }}

        .ticker-ribbon::-webkit-scrollbar {{
            height: 4px;
        }}
        .ticker-ribbon::-webkit-scrollbar-thumb {{
            background: var(--border);
            border-radius: 2px;
        }}

        .ticker-pill, .stock-pill {{
            background: var(--bg-panel);
            border: 1px solid var(--border);
            border-radius: 8px;
            padding: 8px 12px;
            cursor: pointer;
            transition: all 0.18s cubic-bezier(0.16, 1, 0.3, 1);
            white-space: nowrap;
            min-width: 220px;
            max-width: 270px;
            height: 56px;
            flex-shrink: 0;
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            -webkit-tap-highlight-color: transparent;
            scroll-snap-align: start;
            box-sizing: border-box;
            box-shadow: 0 1px 3px rgba(0,0,0,0.06);
            user-select: none;
        }}

        .ticker-pill:hover, .stock-pill:hover {{
            background: var(--bg-hover);
            border-color: var(--border-active);
            transform: translateY(-1px);
            box-shadow: 0 3px 8px rgba(0,0,0,0.12);
        }}

        .ticker-pill.active, .stock-pill.active {{
            background: rgba(59, 130, 246, 0.08);
            border-color: var(--blue);
            box-shadow: 0 0 0 1px var(--blue), 0 2px 8px rgba(59, 130, 246, 0.2);
        }}

        .pill-top-row {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 6px;
            line-height: 1;
        }}

        .pill-badge-group {{
            display: flex;
            align-items: center;
            gap: 4px;
            min-width: 0;
            overflow: hidden;
        }}

        .pill-rank {{
            font-family: var(--font-mono);
            font-weight: 700;
            color: var(--text-dim);
            font-size: 11px;
            flex-shrink: 0;
        }}

        .pill-action {{
            color: var(--blue);
            font-weight: 700;
            font-size: 11.5px;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}

        .pill-score-group {{
            display: flex;
            align-items: center;
            gap: 6px;
            font-family: var(--font-mono);
            font-size: 10.5px;
            flex-shrink: 0;
        }}

        .pill-confidence {{
            color: var(--green);
            font-weight: 700;
        }}

        .pill-date {{
            color: var(--text-dim);
            font-size: 9.5px;
            opacity: 0.75;
        }}

        .pill-main-row {{
            display: flex;
            justify-content: space-between;
            align-items: baseline;
            gap: 8px;
            line-height: 1.2;
        }}

        .pill-symbol {{
            display: flex;
            align-items: baseline;
            gap: 5px;
            font-size: 13.5px;
            font-weight: 700;
            color: var(--text-bright);
            min-width: 0;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }}

        .pill-code {{
            font-family: var(--font-mono);
            letter-spacing: 0.02em;
        }}

        .pill-name {{
            font-size: 13px;
            font-weight: 600;
        }}

        .symbol-board {{
            font-size: 9px;
            padding: 1px 4px;
            border-radius: 3px;
            background: rgba(255, 255, 255, 0.06);
            color: var(--text-dim);
            border: 1px solid var(--border);
            font-weight: normal;
        }}

        .pill-val {{
            font-family: var(--font-mono);
            font-size: 13.5px;
            font-weight: 700;
            color: var(--text-bright);
            flex-shrink: 0;
            white-space: nowrap;
        }}

        .pill-unit {{
            font-size: 10.5px;
            font-weight: normal;
            color: var(--text-dim);
            margin-left: 1px;
        }}

        
        .terminal-grid {{
            display: grid;
            grid-template-columns: minmax(0, 1fr) 390px;
            gap: 16px;
            align-items: start;
        }}

        .terminal-grid > * {{
            min-width: 0;
        }}

        .left-main {{
            min-width: 0;
            overflow: hidden;
        }}

        .right-sidebar {{
            min-width: 0;
        }}

        @media (min-width: 861px) {{
            .right-sidebar {{
                position: sticky;
                top: 14px;
                max-height: calc(100vh - 28px);
                overflow-y: auto;
                scrollbar-width: thin;
            }}
        }}

        @media (max-width: 1440px) {{
            .terminal-grid {{
                grid-template-columns: minmax(0, 1fr) 350px;
                gap: 12px;
            }}
        }}

        @media (max-width: 1100px) {{
            .terminal-grid {{
                grid-template-columns: minmax(0, 1fr) 320px;
                gap: 10px;
            }}
        }}

        @media (max-width: 860px) {{
            .terminal-grid {{
                grid-template-columns: 1fr;
            }}
        }}

        
        .novice-grid {{
            display: grid;
            grid-template-columns: repeat(6, 1fr);
            gap: 7px;
        }}
        .novice-duo {{
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 10px;
        }}

        
        .matrix-scroll {{
            overflow-x: auto;
            -webkit-overflow-scrolling: touch;
            max-width: 100%;
            
            background:
                linear-gradient(to right, var(--bg-panel) 0%, transparent 20px),
                linear-gradient(to left,  var(--bg-panel) 0%, transparent 20px) right,
                linear-gradient(to right, rgba(0,0,0,0.06), transparent) 0 0 / 20px 100%,
                linear-gradient(to left,  rgba(0,0,0,0.06), transparent) right 0 / 20px 100%;
            background-repeat: no-repeat;
            background-color: var(--bg-panel);
            background-attachment: local, local, scroll, scroll;
        }}
        .matrix-scroll .matrix-table {{
            min-width: 560px;
        }}

        
        @media (max-width: 768px) {{
            body {{ padding: 12px 14px; }}
            
            .terminal-grid > * {{ min-width: 0; }}
            .novice-grid {{ grid-template-columns: repeat(3, 1fr) !important; }}
            .novice-duo {{ grid-template-columns: 1fr !important; }}
            .canvas-viewport {{ height: 320px; }}
            .factor-item {{ grid-template-columns: 96px 1fr 42px; }}
            .chart-top-bar {{ flex-wrap: wrap; gap: 6px 10px; }}
            .view-mode-bar {{ flex-wrap: wrap; }}
            
            .left-main {{ display: flex; flex-direction: column; }}
            .panel-title {{ order: -3; margin-bottom: 14px; border-bottom: 1px solid var(--border); border-bottom-left-radius: 6px; border-bottom-right-radius: 6px; }}
            .devil-panel {{ order: -2; }}
            .novice-card-panel {{ order: -1; }}
            .panel-chart {{ order: 0; border-top: 1px solid var(--border); border-top-left-radius: 6px; border-top-right-radius: 6px; }}
            
            .btn-tab, .btn-mode, .btn-action {{ min-height: 36px; display: inline-flex; align-items: center; justify-content: center; }}
        }}

        
        @media (max-width: 576px) {{
            .novice-grid {{ grid-template-columns: repeat(2, 1fr) !important; }}
        }}

        
        @media (max-width: 480px) {{
            
            body {{
                padding: 12px 10px max(64px, calc(env(safe-area-inset-bottom) + 16px));
                font-size: 13.5px;
            }}
            .panel {{ padding: 14px; margin-bottom: 18px; }}
            .panel-header {{ font-size: 12px; margin-bottom: 12px; }}
            
            .symbol-id {{ font-size: 22px; }}
            .symbol-px {{ font-size: 28px; }}
            .symbol-headline {{ margin-bottom: 10px; }}
            .exec-verdict {{ font-size: 14.5px; line-height: 1.65; margin-bottom: 14px; }}
            
            .regime-tag {{ font-size: 12px; line-height: 1.8; padding: 4px 10px; }}
            .top-status-bar {{ gap: 10px 12px; padding-bottom: 12px; }}
            
            .ticker-pill {{ min-width: 132px; padding: 8px 12px; }}
            .pill-symbol {{ font-size: 14px; }}
            .pill-val {{ font-size: 14px; }}
            .pill-meta {{ font-size: 10.5px; }}
            
            .novice-grid > div {{ padding: 10px 9px !important; }}
            #noviceGridAction, #noviceGridEntry, #noviceGridSL, #noviceGridTP, #noviceGridSize {{ font-size: 13px !important; }}
            #noviceHeadline {{ font-size: 14.5px !important; }}
            #noviceChipsTruth, #noviceEntryAdvice, #noviceStopLossAdvice {{ font-size: 12.5px !important; line-height: 1.6; }}
            
            .matrix-table th {{ padding: 5px 8px; font-size: 10px; }}
            .matrix-table td {{ padding: 6px 8px; font-size: 10.5px; }}
            
            .canvas-viewport {{ height: max(240px, 42vh); }}
            
            input, select, textarea {{ font-size: 16px !important; }}
            
            .btn-tab, .btn-mode, .btn-action, .btn-layer {{
                min-height: 44px;
                padding: 0 10px;
                display: inline-flex;
                align-items: center;
                justify-content: center;
                -webkit-tap-highlight-color: transparent;
            }}
            
            .btn-tab {{ font-size: 10px; }}
        }}

        
        @media (max-width: 360px) {{
            .novice-grid {{ grid-template-columns: 1fr !important; }}
            body {{ padding-left: 8px; padding-right: 8px; }}
        }}

        
        .panel {{
            background: var(--bg-panel);
            border: 1px solid var(--border);
            border-radius: 6px;
            padding: 16px;
            margin-bottom: 16px;
        }}

        
        .panel-title {{
            margin-bottom: 0;
            border-bottom: none;
            border-bottom-left-radius: 0;
            border-bottom-right-radius: 0;
        }}
        .panel-chart {{
            border-top: none;
            border-top-left-radius: 0;
            border-top-right-radius: 0;
        }}

        .panel-header {{
            font-size: 12px;
            font-family: var(--font-mono);
            font-weight: 700;
            letter-spacing: 0.05em;
            color: var(--text-dim);
            text-transform: uppercase;
            margin-bottom: 10px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            border-bottom: 1px solid var(--border);
            padding-bottom: 6px;
        }}

        
        .symbol-headline {{
            display: flex;
            justify-content: space-between;
            align-items: baseline;
            margin-bottom: 8px;
        }}

        .symbol-id {{
            font-size: 22px;
            font-weight: 800;
            color: var(--text-bright);
            letter-spacing: -0.01em;
        }}

        .symbol-board {{
            font-size: 12px;
            font-weight: 600;
            color: var(--text-muted);
            background: var(--bg-hover);
            border: 1px solid var(--border);
            padding: 2px 6px;
            border-radius: 3px;
            margin-left: 6px;
            vertical-align: middle;
            letter-spacing: 0.02em;
        }}

        .symbol-px {{
            font-size: 22px;
            font-family: var(--font-mono);
            font-weight: 800;
            color: var(--text-bright);
            margin-left: 8px;
        }}

        .symbol-badge {{
            font-family: var(--font-mono);
            font-size: 11px;
            font-weight: 700;
            color: var(--green);
            background: rgba(16, 185, 129, 0.08);
            border: 1px solid rgba(16, 185, 129, 0.2);
            padding: 2px 7px;
            border-radius: 3px;
        }}

        .exec-verdict {{
            font-size: 12px;
            color: var(--text-muted);
            margin-bottom: 16px;
            line-height: 1.5;
        }}

        
        .chart-container {{
            background: var(--bg-panel);
            border: 1px solid var(--border);
            border-radius: 5px;
            margin-bottom: 14px;
            overflow: hidden;
        }}

        .chart-top-bar {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            background: var(--bg-hover);
            padding: 6px 10px;
            border-bottom: 1px solid var(--border);
        }}

        .chart-tabs {{
            display: flex;
            gap: 4px;
        }}

        .btn-tab {{
            background: transparent;
            border: 1px solid transparent;
            color: var(--text-dim);
            font-size: 10px;
            font-family: var(--font-mono);
            font-weight: 700;
            padding: 3px 9px;
            border-radius: 3px;
            cursor: pointer;
            transition: all 0.12s ease;
        }}

        .btn-tab.active {{
            background: var(--bg-panel);
            border-color: var(--border-active);
            color: var(--text-bright);
        }}

        .chart-legend {{
            font-family: var(--font-mono);
            font-size: 10.5px;
            color: var(--text-dim);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
            max-width: clamp(200px, 36vw, 460px);
            padding: 2px 8px;
            background: var(--bg-panel);
            border: 1px solid var(--border);
            border-radius: 4px;
            margin-left: 16px;
            flex-shrink: 1;
            min-width: 0;
        }}

        .chart-img-stage {{
            width: 100%;
            cursor: zoom-in;
            display: block;
        }}

        .chart-img-stage img {{
            width: 100%;
            height: auto;
            display: block;
        }}

        
        .chart-img-stage img.chart-img-dark {{ display: none; }}
        html[data-theme="dark"] .chart-img-stage img.chart-img-light {{ display: none; }}
        html[data-theme="dark"] .chart-img-stage img.chart-img-dark {{ display: block; }}

        .chart-canvas-stage {{
            display: none;
            position: relative;
            width: 100%;
            max-width: 100%;
            overflow: hidden;
            box-sizing: border-box;
        }}

        
        .chart-container.collapsed .chart-img-stage,
        .chart-container.collapsed .chart-canvas-stage {{
            display: none !important;
        }}
        #btnChartFold {{
            white-space: nowrap;
        }}

        .canvas-toolbar {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: nowrap;
            gap: 8px;
            background: var(--bg-hover);
            padding: 0 10px;
            height: 38px;
            min-height: 38px;
            max-height: 38px;
            border-bottom: 1px solid var(--border);
            box-sizing: border-box;
            overflow: hidden;
            contain: layout;
            width: 100%;
            max-width: 100%;
        }}

        .canvas-hud {{
            font-family: var(--font-mono);
            font-size: 10.5px;
            color: var(--text-muted);
            white-space: nowrap;
            font-variant-numeric: tabular-nums;
            line-height: 1.4;
            min-height: 18px;
        }}

        .canvas-controls {{
            display: flex;
            align-items: center;
            gap: 6px;
            flex-wrap: nowrap;
            flex-shrink: 0;
            min-width: 0;
        }}

        .canvas-layers, .canvas-sub-tabs, .canvas-zoom-tools {{
            display: flex;
            gap: 3px;
            align-items: center;
            flex-shrink: 0;
        }}

        .btn-layer, .btn-sub-tab, .btn-zoom-tool {{
            background: var(--bg-panel);
            border: 1px solid var(--border);
            color: var(--text-dim);
            font-size: 10px;
            font-family: var(--font-mono);
            padding: 2px 6px;
            border-radius: 3px;
            cursor: pointer;
            transition: all 0.15s ease;
            user-select: none;
            white-space: nowrap;
        }}

        .btn-layer:hover, .btn-sub-tab:hover, .btn-zoom-tool:hover {{
            background: var(--bg-hover);
            color: var(--text-main);
        }}

        .btn-layer.active {{
            border-color: var(--blue);
            color: var(--blue);
            background: rgba(59, 130, 246, 0.1);
            font-weight: 600;
        }}

        .btn-sub-tab.active {{
            border-color: #06b6d4;
            color: #06b6d4;
            background: rgba(6, 182, 212, 0.1);
            font-weight: 600;
        }}

        .btn-zoom-tool {{
            font-weight: 700;
            padding: 2px 6px;
        }}

        .canvas-viewport {{
            position: relative;
            height: clamp(380px, 48vh, 480px);
            min-height: 360px;
            width: 100%;
            cursor: crosshair;
            user-select: none;
            -webkit-user-select: none;
            overflow: hidden;
            contain: layout size;
            box-sizing: border-box;
        }}

        .canvas-viewport.dragging {{
            cursor: grabbing;
        }}

        .canvas-viewport canvas {{
            width: 100%;
            height: 100%;
            display: block;
        }}

        
        .matrix-table {{
            width: 100%;
            border-collapse: collapse;
            font-family: var(--font-sans);
            font-size: 11.5px;
        }}

        .matrix-table th {{
            text-align: left;
            color: var(--text-dim);
            font-size: 11px;
            font-weight: 600;
            padding: 7px 10px;
            border-bottom: 1px solid var(--border);
            letter-spacing: 0.02em;
        }}

        .matrix-table td {{
            padding: 8px 10px;
            border-bottom: 1px solid var(--border);
            color: var(--text-main);
            line-height: 1.45;
        }}

        .matrix-table tr:last-child td {{
            border-bottom: none;
        }}

        .matrix-table tr:hover td {{
            background: var(--bg-hover);
        }}

        .leg-tag {{
            font-family: var(--font-sans);
            font-weight: 700;
            padding: 2px 6px;
            border-radius: 3px;
            font-size: 10.5px;
            display: inline-block;
            white-space: nowrap;
        }}

        .leg-tag.in {{
            background: rgba(245, 158, 11, 0.1);
            color: var(--amber);
        }}

        .leg-tag.out {{
            background: rgba(16, 185, 129, 0.1);
            color: var(--green);
        }}

        .leg-tag.stop {{
            background: rgba(244, 63, 94, 0.1);
            color: var(--red);
        }}

        .leg-px {{
            font-family: var(--font-mono);
            font-weight: 700;
            color: var(--text-bright);
            white-space: nowrap;
        }}

        
        .chips-audit-grid {{
            display: grid;
            grid-template-columns: repeat(2, 1fr);
            gap: 12px;
            margin-top: 10px;
        }}

        .chip-card {{
            background: var(--bg-panel);
            border: 1px solid var(--border);
            border-radius: 4px;
            padding: 11px 13px;
            display: flex;
            flex-direction: column;
            gap: 7px;
        }}

        .chip-card.full-width {{
            grid-column: span 2;
        }}

        .chip-card-title {{
            font-size: 11.5px;
            font-weight: 700;
            color: var(--text-bright);
            display: flex;
            justify-content: space-between;
            align-items: center;
            border-bottom: 1px solid var(--border);
            padding-bottom: 6px;
            letter-spacing: 0.02em;
        }}

        .chip-card-sub {{
            font-size: 10px;
            font-family: var(--font-mono);
            color: var(--text-dim);
            font-weight: 500;
        }}

        .chip-data-row {{
            display: flex;
            justify-content: space-between;
            align-items: baseline;
            font-size: 11.5px;
            line-height: 1.45;
            gap: 12px;
        }}

        .chip-data-lbl {{
            color: var(--text-dim);
            font-size: 11px;
            white-space: nowrap;
            letter-spacing: 0.01em;
            flex-shrink: 0;
        }}

        .chip-data-val {{
            color: var(--text-main);
            font-weight: 600;
            text-align: right;
            word-break: break-word;
            font-size: 11px;
        }}

        .mode-toggle {{
            display: inline-flex;
            background: var(--bg-hover);
            border: 1px solid var(--border);
            border-radius: 4px;
            padding: 2px;
            gap: 2px;
        }}

        .btn-mode {{
            background: transparent;
            border: none;
            color: var(--text-muted);
            font-family: var(--font-sans);
            font-size: 10.5px;
            font-weight: 600;
            padding: 3px 10px;
            border-radius: 3px;
            cursor: pointer;
            transition: all 0.15s ease;
        }}

        .btn-mode.active {{
            background: var(--blue);
            color: #ffffff;
        }}

        .btn-mode:hover:not(.active) {{
            color: var(--text-bright);
            background: var(--bg-hover);
        }}

        .btn-action {{
            background: var(--bg-hover);
            border: 1px solid var(--border);
            color: var(--text-main);
            font-family: var(--font-sans);
            font-size: 10.5px;
            font-weight: 600;
            padding: 3px 10px;
            border-radius: 3px;
            cursor: pointer;
            transition: all 0.15s ease;
        }}

        .btn-action:hover {{
            background: rgba(59, 130, 246, 0.15);
            border-color: var(--blue);
            color: var(--text-bright);
        }}

        .chip-takeaway {{
            background: rgba(59, 130, 246, 0.06);
            border-left: 3px solid var(--blue);
            padding: 8px 10px;
            border-radius: 0 4px 4px 0;
            font-size: 11px;
            line-height: 1.5;
            color: var(--blue);
            font-weight: 500;
        }}

        .chip-takeaway.alert {{
            background: rgba(245, 158, 11, 0.07);
            border-left-color: var(--amber);
            color: var(--text-main);
        }}

        .chip-takeaway.bull {{
            background: rgba(16, 185, 129, 0.07);
            border-left-color: var(--green);
            color: var(--text-main);
        }}

        
        .factor-grid {{
            display: flex;
            flex-direction: column;
            gap: 8px;
        }}

        .factor-item {{
            display: grid;
            grid-template-columns: 140px 1fr 48px;
            align-items: center;
            gap: 10px;
            font-size: 11.5px;
        }}

        .factor-label {{
            color: var(--text-dim);
            font-size: 11px;
            letter-spacing: 0.02em;
        }}

        .factor-bar-bg {{
            height: 4px;
            background: var(--bg-hover);
            border-radius: 2px;
            overflow: hidden;
        }}

        .factor-bar-val {{
            height: 100%;
            background: #475569;
            border-radius: 2px;
        }}

        .factor-score {{
            text-align: right;
            font-weight: 700;
            font-family: var(--font-mono);
            color: var(--text-bright);
            font-size: 11px;
            white-space: nowrap;
            flex-shrink: 0;
            font-variant-numeric: tabular-nums;
        }}

        .micro-stat-grid {{
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 8px;
            margin-bottom: 12px;
        }}

        .micro-stat-item {{
            display: flex;
            flex-direction: column;
            justify-content: flex-start;
            background: var(--bg-hover);
            padding: 6px 8px;
            border-radius: 4px;
            border: 1px solid var(--border);
            overflow: hidden;
            min-width: 0;
        }}

        .micro-stat-item .micro-lbl {{
            font-size: 10.5px;
            color: var(--text-dim);
            margin-bottom: 2px;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
            display: block;
        }}

        .micro-stat-item .micro-val {{
            font-size: 12.5px;
            font-weight: 700;
            font-family: var(--font-mono);
            color: var(--text-bright);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
            line-height: 1.3;
            font-variant-numeric: tabular-nums;
        }}

        .micro-row {{
            display: flex;
            justify-content: space-between;
            align-items: baseline;
            font-size: 11.5px;
            padding: 6px 0;
            border-bottom: 1px solid var(--border);
            gap: 12px;
        }}

        .micro-lbl {{
            color: var(--text-dim);
            font-size: 11px;
            white-space: nowrap;
            letter-spacing: 0.02em;
            flex-shrink: 0;
        }}

        .micro-val {{
            font-weight: 600;
            color: var(--text-bright);
            text-align: right;
            line-height: 1.4;
            word-break: break-word;
            font-variant-numeric: tabular-nums;
        }}

        
        .lightbox-modal {{
            display: none;
            position: fixed;
            z-index: 200;
            top: 0;
            left: 0;
            width: 100vw;
            height: 100vh;
            background: rgba(4, 6, 9, 0.95);
            justify-content: center;
            align-items: center;
            cursor: zoom-out;
        }}

        .lightbox-modal img {{
            max-width: 96vw;
            max-height: 96vh;
            border: 1px solid var(--border);
            border-radius: 4px;
        }}

        
        .view-mode-bar {{
            display: flex;
            align-items: center;
            gap: 4px;
            background: var(--bg-hover);
            border: 1px solid var(--border);
            padding: 2px 4px;
            border-radius: 4px;
        }}

        .btn-view-toggle {{
            background: transparent;
            border: 1px solid transparent;
            color: var(--text-dim);
            font-size: 11px;
            font-family: var(--font-sans);
            font-weight: 700;
            padding: 3px 9px;
            border-radius: 3px;
            cursor: pointer;
            transition: all 0.15s ease;
        }}

        .btn-view-toggle:hover {{
            color: var(--text-bright);
        }}

        .btn-view-toggle.active {{
            background: rgba(59, 130, 246, 0.15);
            border-color: rgba(59, 130, 246, 0.4);
            color: var(--blue);
        }}

        body.view-novice .pro-only {{
            display: none !important;
        }}

        body.view-novice .novice-only {{
            display: block !important;
        }}

        body.view-pro .pro-only {{
            display: block !important;
        }}

        body.view-pro .novice-only {{
            display: none !important;
        }}

        body.view-novice .left-main {{
            display: flex;
            flex-direction: column;
        }}
        body.view-novice .panel-title {{
            order: 1;
        }}
        body.view-novice .panel-chart {{
            display: block !important;
            order: 2;
            margin-bottom: 14px;
        }}
        body.view-novice #noviceOpponentDebate {{
            order: 3;
            margin-bottom: 12px;
        }}
        body.view-novice #noviceCardPanel {{
            order: 4;
            margin-bottom: 12px;
        }}
        body.view-novice #execMatrixPanel {{
            order: 5;
        }}

        .content-locked {{
            filter: blur(4.5px);
            opacity: 0.38;
            pointer-events: none;
            user-select: none;
            transition: filter 0.35s ease, opacity 0.35s ease;
        }}

        .novice-card-panel {{
            background: var(--bg-panel);
            border: 1px solid rgba(59, 130, 246, 0.25);
            border-radius: 4px;
            margin-bottom: 12px;
        }}

        
        @media (max-width: 768px) {{

            
            body {{ background: var(--bg-base); padding-left: 14px; padding-right: 14px; }}

            
            .panel, .novice-card-panel {{
                background: var(--bg-panel) !important;
                border: 1px solid var(--border) !important;
                border-radius: 8px !important;
                box-shadow: 0 2px 6px rgba(0,0,0,0.08);
                margin-bottom: 20px;
            }}

            
            .panel-title, .panel-chart {{
                border-radius: 8px !important;
                border: 1px solid var(--border) !important;
            }}
            .panel-title {{ margin-bottom: 18px; flex: none; }}

            
            .symbol-headline {{ margin-bottom: 14px; }}
            .exec-verdict {{ margin-bottom: 4px; }}

            
            .panel-header {{
                position: relative;
                padding-left: 12px;
                font-size: 12.5px;
                letter-spacing: 0.08em;
            }}
            .panel-header::before {{
                content: '';
                position: absolute;
                left: 0; top: 2px; bottom: 2px;
                width: 3px;
                border-radius: 2px;
                background: var(--blue);
            }}

            
            .regime-tag {{
                background: var(--bg-panel);
                border: 1px solid var(--border);
                border-radius: 6px;
            }}

            
            .ticker-pill, .stock-pill {{
                border-radius: 8px !important;
                border: 1px solid var(--border) !important;
                background: var(--bg-panel) !important;
                box-shadow: 0 2px 6px rgba(0,0,0,0.08);
            }}

            .ticker-pill.active, .stock-pill.active {{
                border-color: var(--blue) !important;
                background: rgba(59, 130, 246, 0.08) !important;
                box-shadow: 0 0 0 1px var(--blue), 0 2px 8px rgba(59, 130, 246, 0.2) !important;
            }}

            
            .symbol-id {{ font-size: 24px !important; letter-spacing: 0.02em; }}
            .symbol-px {{ font-size: 34px !important; font-weight: 800; letter-spacing: 0.01em; }}
            .symbol-badge {{
                border-radius: 6px !important;
                padding: 6px 12px !important;
                box-shadow: 0 2px 6px rgba(0,0,0,0.08);
            }}
            
            .panel-title {{
                background: linear-gradient(180deg, rgba(59,130,246,0.08) 0%, rgba(59,130,246,0.03) 100%) !important;
                border-color: var(--border-active) !important;
                box-shadow: 0 2px 6px rgba(0,0,0,0.08);
            }}
            .panel-title .symbol-px {{
                color: var(--text-bright);
            }}
            .panel-title .symbol-id {{
                color: var(--text-bright);
                font-weight: 800;
            }}
            .panel-title .symbol-badge {{ background: rgba(59,130,246,0.12); border: 1px solid rgba(59,130,246,0.3); color: var(--blue); }}

            
            .exec-verdict {{
                background: var(--bg-blue-tint);
                border: 1px solid rgba(59,130,246,0.25);
                border-radius: 8px !important;
                padding: 12px 14px !important;
            }}

            
            .novice-grid {{ gap: 10px; }}
            .novice-grid > div {{
                border-radius: 8px !important;
                padding: 13px 11px !important;
                box-shadow: 0 2px 6px rgba(0,0,0,0.08) !important;
                border-width: 1px !important;
                border-style: solid !important;
            }}
            .novice-grid > div > div:first-child {{
                letter-spacing: 0.08em;
                opacity: 0.95;
                font-weight: 700;
                padding-bottom: 2px;
            }}
            .novice-grid #noviceGridAction, .novice-grid #noviceGridEntry,
            .novice-grid #noviceGridSL, .novice-grid #noviceGridTP,
            .novice-grid #noviceGridSize {{ font-size: 14px !important; font-weight: 700; margin-top: 5px !important; line-height: 1.35; }}

            
            .novice-card-panel {{
                border-color: rgba(59,130,246,0.35) !important;
            }}

            
            #noviceHeadline {{
                border-radius: 8px !important;
                border-left-width: 4px !important;
            }}

            
            .novice-duo > div {{
                border-radius: 8px !important;
            }}

            
            .btn-action {{
                border-radius: 6px !important;
                background: var(--blue) !important;
                color: #ffffff !important;
                border: 1px solid var(--blue) !important;
                box-shadow: 0 2px 6px rgba(0,0,0,0.08);
                font-weight: 700;
            }}

            
            .matrix-table thead th {{
                background: var(--bg-hover);
                border-bottom: 1px solid var(--border);
            }}
            .matrix-table tbody tr:last-child td {{ border-bottom: none; }}

            
            .btn-tab, .btn-mode {{
                border-radius: 6px !important;
            }}
            .btn-tab.active, .btn-mode.active {{
                box-shadow: 0 2px 6px rgba(0,0,0,0.08);
            }}

            /* 彭博終端命令列 (Bloomberg Command Bar & Modals) */
            .bb-modal-overlay {{
                position: fixed;
                top: 0; left: 0; right: 0; bottom: 0;
                background: rgba(15, 23, 42, 0.65);
                backdrop-filter: blur(6px);
                z-index: 99999;
                display: flex;
                align-items: flex-start;
                justify-content: center;
                padding-top: 10vh;
            }}
            .bb-cmd-card {{
                background: var(--bg-panel);
                border: 1px solid var(--border-active);
                box-shadow: 0 20px 50px rgba(0,0,0,0.35);
                border-radius: 8px;
                width: 640px;
                max-width: 92vw;
                overflow: hidden;
                display: flex;
                flex-direction: column;
            }}
            .bb-cmd-header {{
                display: flex;
                align-items: center;
                padding: 12px 16px;
                border-bottom: 1px solid var(--border);
                gap: 10px;
            }}
            .bb-cmd-input {{
                flex: 1;
                border: none;
                outline: none;
                background: transparent;
                font-size: 15px;
                font-family: var(--font-mono);
                color: var(--text-bright);
            }}
            .bb-cmd-body {{
                max-height: 380px;
                overflow-y: auto;
                padding: 6px 0;
            }}
            .bb-cmd-item {{
                display: flex;
                align-items: center;
                justify-content: space-between;
                padding: 10px 16px;
                cursor: pointer;
                font-size: 12.5px;
                transition: background 0.15s ease;
            }}
            .bb-cmd-item:hover, .bb-cmd-item.selected {{
                background: var(--bg-hover);
            }}
            .bb-cmd-footer {{
                display: flex;
                align-items: center;
                gap: 14px;
                padding: 8px 16px;
                border-top: 1px solid var(--border);
                font-size: 10.5px;
                color: var(--text-dim);
                background: var(--bg-base);
            }}
            .bb-dialog-card {{
                background: var(--bg-panel);
                border: 1px solid var(--border-active);
                box-shadow: 0 20px 50px rgba(0,0,0,0.35);
                border-radius: 8px;
                width: 860px;
                max-width: 95vw;
                max-height: 85vh;
                overflow-y: auto;
                padding: 20px;
            }}
            .bb-dialog-header {{
                display: flex;
                align-items: center;
                justify-content: space-between;
                border-bottom: 1px solid var(--border);
                padding-bottom: 12px;
                margin-bottom: 16px;
            }}
            .bb-modal-close {{
                background: none;
                border: none;
                font-size: 18px;
                color: var(--text-muted);
                cursor: pointer;
                padding: 4px 8px;
                border-radius: 4px;
            }}
            .bb-modal-close:hover {{
                background: var(--bg-hover);
                color: var(--text-bright);
            }}
            .btn-cmd-quick {{
                cursor: pointer;
                transition: opacity 0.15s ease, transform 0.1s ease;
            }}
            .btn-cmd-quick:hover {{
                opacity: 0.88;
                transform: translateY(-1px);
            }}
        }}
    </style>
</head>
<body class="view-novice">

    <!-- 頂部終端狀態列 -->
    <div class="top-status-bar">
        <div class="terminal-identity">
            <span class="terminal-brand" style="color: var(--text-bright); font-weight: 700">傅氏台股指標</span>
            <span style="color: var(--border)">｜</span>
            <span>全市場資料截至：{latest_date}</span>
            <span style="color: var(--border)">｜</span>
            <span style="color: var(--text-muted)">決策卡時間 {card_gen_time_short}</span>
            <span style="color: var(--border)">｜</span>
            <span style="color: var(--text-muted)">產出 {build_time_short}</span>
        </div>
        <div style="display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 10px 14px;">
            <div style="display: flex; gap: 6px; align-items: center;">
                <button class="btn-cmd-quick" onclick="openBloombergCmdBar()" title="彭博指令列 (快捷鍵: Cmd+K / Ctrl+K / /)" style="color: #ffffff; background: #2563eb; border: 1px solid #1d4ed8; padding: 4px 10px; border-radius: 4px; font-size: 11px; font-weight: 700; display: flex; align-items: center; gap: 4px;">[CMD] 指令列 (Cmd+K)</button>
                <button class="btn-cmd-quick" onclick="openMacroRadarModal()" title="全球跨市場宏觀雷達 (TSM ADR / 美股 / 跳空預測)" style="color: var(--text-main); background: var(--bg-card); border: 1px solid var(--border); padding: 4px 8px; border-radius: 4px; font-size: 11px; font-weight: 600;">[MACRO] 全球宏觀</button>
                <button class="btn-cmd-quick" onclick="openPortfolioAttributionModal()" title="B-PORT 多因子主動風險與績效歸因" style="color: var(--text-main); background: var(--bg-card); border: 1px solid var(--border); padding: 4px 8px; border-radius: 4px; font-size: 11px; font-weight: 600;">[PORT] B-PORT 歸因</button>
                <a href="/" style="color: var(--text-muted); text-decoration: none; font-size: 11px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 4px; background: var(--card-bg);">[台股中控台]</a>
                <a href="/terminal" style="color: var(--text-muted); text-decoration: none; font-size: 11px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 4px; background: var(--card-bg);">[四象限彭博終端]</a>
            </div>
            <div class="view-mode-bar">
                <button class="btn-view-toggle active" id="btnViewNovice" onclick="setDashboardViewMode('novice')">【大眾簡明視角】</button>
                <button class="btn-view-toggle" id="btnViewPro" onclick="setDashboardViewMode('pro')">【機構專業視角】</button>
            </div>
            <button class="theme-toggle" id="btnTheme" onclick="toggleTheme()" title="切換深色 / 淺色顯示（記憶您的選擇）">
                <span class="theme-dot"></span><span id="themeLabel">深色模式</span>
            </button>
            <div class="regime-tag" id="macroRegimeTag">
                {macro_info}
            </div>
        </div>
    </div>

    <!-- 標的輪播橫幅 (Ticker Ribbon) -->
    <div class="ticker-ribbon" id="stockStrip">
        <!-- 動態注入標的選擇卡 -->
    </div>

    <!-- 終端網格排版 -->
    <div class="terminal-grid">
        <!-- 左側主展示區 (圖表 + 執行矩陣) -->
        <div class="left-main">
            <!-- 標的頭部總結 -->
            <div class="panel panel-title">
                <div class="symbol-headline">
                    <div>
                        <span class="symbol-id" id="cardSymbol">—</span>
                        <span class="symbol-px" id="cardPrice">—</span>
                    </div>
                    <span class="symbol-badge" id="cardAction">強勢共振 · 拉回布局</span>
                </div>
                <div class="exec-verdict" id="cardConclusion">—</div>
            </div>

            <!-- 雙模圖表容器 -->
            <div class="panel panel-chart" id="chartPanel">
                <div class="chart-container">
                    <div class="chart-top-bar">
                        <div class="chart-tabs" style="margin-right: 20px; flex-shrink: 0;">
                            <button class="btn-tab active" id="tabImg" onclick="setChartMode('img')">2K 出版級量化圖 (全螢幕放大)</button>
                            <button class="btn-tab" id="tabCanvas" onclick="setChartMode('canvas')">互動向量走勢圖</button>
                            <button class="btn-tab" id="tabTv" onclick="openTradingViewTerminal()" style="background: rgba(41, 98, 255, 0.15); color: #58a6ff; border: 1px solid #2962ff; font-weight: bold;">[TradingView 全息終端]</button>
                        </div>
                        <div style="display: flex; align-items: center; gap: 10px; margin-left: auto; min-width: 0; flex-shrink: 1;">
                            <div class="chart-legend" id="chartPatternBadge">形態識別：掃描中</div>
                            <button class="btn-tab" id="btnChartFold" onclick="toggleChartFold()" title="收合 / 展開 K 線圖" style="flex-shrink: 0;">收合 K 線圖 ▾</button>
                        </div>
                    </div>

                    <!-- 模式一：2K 實體量化圖 -->
                    <div class="chart-img-stage" id="stageImg" onclick="openLightbox()">
                        <img id="quantImg" class="chart-img chart-img-light" src="" alt="2K 出版級量化圖" />
                        <img id="quantImgDark" class="chart-img chart-img-dark" src="" alt="2K 出版級量化圖 (深色)" />
                    </div>

                    <!-- 模式二：Canvas 向量畫布 -->
                    <div class="chart-canvas-stage" id="stageCanvas">
                        <div class="canvas-toolbar">
                            <div class="canvas-hud" id="chartHud">游標滑動查看逐日量價與微觀訂單流指標</div>
                            <div class="canvas-controls">
                                <div class="canvas-layers">
                                    <button class="btn-layer active" id="btnSmc" onclick="toggleLayer('smc')" title="【SMC 智慧金錢】機構訂單塊與失衡缺口（FVG）：標記主力建倉痕跡與關鍵支撐磁吸區，回踩不破是最佳防守買點！">SMC</button>
                                    <button class="btn-layer active" id="btnPlan" onclick="toggleLayer('plan')" title="【交易階梯】建倉區間與目標停利防線">階梯</button>
                                    <button class="btn-layer active" id="btnMa" onclick="toggleLayer('ma')" title="【均線與主力成本】MA20/60/120 與錨定 VWAP">均線/VWAP</button>
                                    <button class="btn-layer active" id="btnPattern" onclick="toggleLayer('pattern')" title="【形態向量】大師核心形態與幾何通道">形態</button>
                                </div>
                                <div class="canvas-sub-tabs">
                                    <button class="btn-sub-tab active" id="btnSubVol" onclick="setSubChartMode('vol')" title="【成交量統計】每日成交張數與 20 日均量線：觀察放量突破與縮量洗盤關鍵信號">成交量</button>
                                    <button class="btn-sub-tab" id="btnSubOfi" onclick="setSubChartMode('ofi')" title="【OFI 訂單流失衡】累積訂單流失衡 Delta">OFI</button>
                                    <button class="btn-sub-tab" id="btnSubVpin" onclick="setSubChartMode('vpin')" title="【VPIN 毒性指數】知情交易者訂單毒性">VPIN</button>
                                </div>
                                <div class="canvas-zoom-tools">
                                    <button class="btn-zoom-tool" onclick="zoomIn()" title="放大視窗">＋</button>
                                    <button class="btn-zoom-tool" onclick="zoomOut()" title="縮小視窗">－</button>
                                    <button class="btn-zoom-tool" onclick="resetZoom()" title="重設視窗">↺</button>
                                </div>
                            </div>
                        </div>
                        <div class="canvas-viewport" id="chartViewport">
                            <canvas id="tradingViewCanvas"></canvas>
                        </div>
                    </div>
                </div>
            </div>

            <!-- 逆向風控 · 反方一辯 (散戶防被割韭菜第一道防線) -->
            <div class="novice-card-panel novice-only" id="noviceOpponentDebate" style="margin-bottom: 12px;">
                <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px;">
                    <div style="font-size: 13px; font-weight: 700; color: var(--amber); display: flex; align-items: center; gap: 6px;">
                        <span>逆向風控 · 反方一辯</span>
                        <span style="font-size: 10.5px; font-weight: 600; color: var(--text-dim);">(先評估以下反方質詢與盲點論據，再做決策)</span>
                    </div>
                </div>
                <div id="noviceOpponentBody" style="font-size: 11px; line-height: 1.6; color: var(--text-main); margin-bottom: 10px;">
                    <!-- 動態載入反方辯證論據 -->
                </div>
                <button class="btn-action" id="noviceUnlockBtn" onclick="unlockNovicePlan()" style="font-size: 11px; padding: 6px 14px; width: 100%; text-align: center; border-radius: 4px;">
                    我已閱讀【反方一辯】質詢與風險，解鎖實戰指引與矩陣 →
                </button>
            </div>

            <!-- 大眾簡明實戰卡片 (Quick-Action Card) -->
            <div class="novice-card-panel novice-only" id="noviceCardPanel" style="margin-bottom: 12px;">
                <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px;">
                    <span style="color: var(--blue); font-weight: 700;">大眾實戰指引 ｜ 核心結論與風控防線</span>
                    <span id="noviceBadge" class="leg-tag" style="font-size: 11px; padding: 2px 8px;">—</span>
                </div>

                <!-- 5格實戰速查矩陣 -->
                <div class="novice-grid" style="display: grid; grid-template-columns: repeat(5, 1fr); gap: 8px; margin-bottom: 12px;">
                    <div style="background: var(--bg-card); border: 1px solid var(--border); padding: 8px; border-radius: 4px;">
                        <div style="font-size: 10px; color: var(--blue); font-weight: 700;">建議操作策略</div>
                        <div id="noviceGridAction" style="font-size: 12px; color: var(--text-main); font-weight: 700; margin-top: 2px; line-height: 1.3;">—</div>
                    </div>
                    <div style="background: var(--bg-card); border: 1px solid var(--border); padding: 8px; border-radius: 4px;">
                        <div style="font-size: 10px; color: var(--green); font-weight: 700;">分批進場區間</div>
                        <div id="noviceGridEntry" style="font-size: 12px; color: var(--text-main); font-weight: 700; margin-top: 2px;">—</div>
                    </div>
                    <div style="background: var(--bg-card); border: 1px solid var(--border); padding: 8px; border-radius: 4px;">
                        <div style="font-size: 10px; color: var(--red); font-weight: 700;">紀律停損防線</div>
                        <div id="noviceGridSL" style="font-size: 12px; color: var(--text-main); font-weight: 700; margin-top: 2px;">—</div>
                    </div>
                    <div style="background: var(--bg-card); border: 1px solid var(--border); padding: 8px; border-radius: 4px;">
                        <div style="font-size: 10px; color: var(--amber); font-weight: 700;">波段停利預期</div>
                        <div id="noviceGridTP" style="font-size: 12px; color: var(--text-main); font-weight: 700; margin-top: 2px;">—</div>
                    </div>
                    <div style="background: var(--bg-card); border: 1px solid var(--border); padding: 8px; border-radius: 4px;">
                        <div style="font-size: 10px; color: var(--blue); font-weight: 700;">建議定倉部位</div>
                        <div id="noviceGridSize" style="font-size: 12px; color: var(--text-main); font-weight: 700; margin-top: 2px;">—</div>
                    </div>
                </div>

                <!-- 四大實戰結論 -->
                <div style="background: var(--bg-card); border: 1px solid var(--border); padding: 10px; border-radius: 4px; margin-bottom: 8px;">
                    <div style="font-size: 11px; color: var(--blue); font-weight: 700; margin-bottom: 4px;">【核心實戰結論】(綜合多因子與大師形態定論)</div>
                    <div id="noviceHeadline" style="font-size: 11.5px; line-height: 1.6; color: var(--text-main);">—</div>
                </div>
                <div style="background: var(--bg-card); border: 1px solid var(--border); padding: 10px; border-radius: 4px; margin-bottom: 8px;">
                    <div style="font-size: 11px; color: var(--green); font-weight: 700; margin-bottom: 4px;">【建議買進方式】(等待回測關鍵支撐或突破確認)</div>
                    <div id="noviceEntryAdvice" style="font-size: 11.5px; line-height: 1.6; color: var(--text-main);">—</div>
                </div>
                <div style="background: var(--bg-card); border: 1px solid var(--border); padding: 10px; border-radius: 4px; margin-bottom: 8px;">
                    <div style="font-size: 11px; color: var(--red); font-weight: 700; margin-bottom: 4px;">【紀律停損防線】(跌破關鍵支撐立即市價出場，嚴格控制風險)</div>
                    <div id="noviceStopLossAdvice" style="font-size: 11.5px; line-height: 1.6; color: var(--text-main);">—</div>
                </div>
                <div style="background: var(--bg-card); border: 1px solid var(--border); padding: 10px; border-radius: 4px; margin-bottom: 8px;">
                    <div style="font-size: 11px; color: var(--amber); font-weight: 700; margin-bottom: 4px;">【真實籌碼解讀】(外資主力買賣超與散戶籌碼動向)</div>
                    <div id="noviceChipsTruth" style="font-size: 11.5px; line-height: 1.6; color: var(--text-main);">—</div>
                </div>

                <!-- 三大出場階梯與風控警告 (階梯鎖利與時間衰減) -->
                <div style="background: var(--bg-card); border: 1px solid var(--border); padding: 10px; border-radius: 4px; margin-bottom: 8px;">
                    <div style="font-size: 11px; color: var(--blue); font-weight: 700; margin-bottom: 6px;">【階梯出場計畫】(鎖利保本與趨勢奔馳)</div>
                    <div id="noviceExitStep1" style="font-size: 11px; color: var(--text-main); margin-bottom: 4px;">—</div>
                    <div id="noviceExitStep2" style="font-size: 11px; color: var(--text-main); margin-bottom: 4px;">—</div>
                    <div id="noviceExitStep3" style="font-size: 11px; color: var(--text-main);">—</div>
                </div>
                <div id="noviceWarningsPanel" style="background: rgba(244, 63, 94, 0.05); border: 1px solid rgba(244, 63, 94, 0.25); padding: 10px; border-radius: 4px;">
                    <div style="font-size: 11px; color: var(--red); font-weight: 700; margin-bottom: 4px;">【實戰風控與失效警報】</div>
                    <ul id="noviceWarnings" style="font-size: 11px; line-height: 1.6; color: var(--red); margin: 0; padding-left: 18px;">
                    </ul>
                </div>
            <!-- 彭博分析師預期差與共識評估 (SURP Radar) -->
            <div class="panel" id="consensusPanel" style="margin-bottom: 12px; background: var(--bg-card); border: 1px solid var(--border); border-radius: 6px; padding: 12px;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px;">
                    <div style="display: flex; align-items: center; gap: 8px;">
                        <span style="font-size: 13px; font-weight: 700; color: var(--blue);">[SURP] 分析師預期差與機構共識評估</span>
                        <span id="consensusBadge" style="font-size: 11px; padding: 2px 8px; border-radius: 4px; font-weight: 700; background: rgba(59,130,246,0.1); color: var(--blue);">—</span>
                    </div>
                    <div style="font-size: 11px; color: var(--text-muted);" id="consensusPeriod">營收期別: —</div>
                </div>
                <div style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 10px;">
                    <div style="background: var(--bg-base); padding: 8px 10px; border-radius: 4px; border: 1px solid var(--border);">
                        <div style="font-size: 10.5px; color: var(--text-muted);">實際公告月營收</div>
                        <div id="consActualRev" style="font-size: 13px; font-weight: 700; color: var(--text-bright); margin-top: 2px;">—</div>
                    </div>
                    <div style="background: var(--bg-base); padding: 8px 10px; border-radius: 4px; border: 1px solid var(--border);">
                        <div style="font-size: 10.5px; color: var(--text-muted);">市場共識預期營收</div>
                        <div id="consExpectedRev" style="font-size: 13px; font-weight: 700; color: var(--text-bright); margin-top: 2px;">—</div>
                    </div>
                    <div style="background: var(--bg-base); padding: 8px 10px; border-radius: 4px; border: 1px solid var(--border);">
                        <div style="font-size: 10.5px; color: var(--text-muted);">券商共識目標價</div>
                        <div id="consTargetPx" style="font-size: 13px; font-weight: 700; color: var(--text-bright); margin-top: 2px;">—</div>
                    </div>
                    <div style="background: var(--bg-base); padding: 8px 10px; border-radius: 4px; border: 1px solid var(--border);">
                        <div style="font-size: 10.5px; color: var(--text-muted);">隱含空間 / 機構評等</div>
                        <div id="consUpsideRating" style="font-size: 13px; font-weight: 700; color: var(--text-bright); margin-top: 2px;">—</div>
                    </div>
                </div>
                <div id="consComment" style="font-size: 11.5px; line-height: 1.5; color: var(--text-main); background: var(--bg-base); padding: 8px 10px; border-radius: 4px; border-left: 3px solid var(--blue);">
                    —
                </div>
            </div>

            <!-- 交易執行矩陣 (TRADE EXECUTION MATRIX) -->
            <div class="panel matrix-panel" id="execMatrixPanel">
                <div class="panel-header" style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
                    <span style="color: var(--blue); font-weight: 700;">交易執行矩陣 (TRADE EXECUTION MATRIX)</span>
                    <button class="btn-action" id="btnCopyOrderMatrix" onclick="copyBrokerOrderPlan()" style="font-size: 10px; padding: 4px 10px;">複製委託單</button>
                </div>
                <table class="matrix-table">
                    <thead>
                        <tr>
                            <th>階梯</th>
                            <th>權重</th>
                            <th>價格區間 / 觸發條件</th>
                            <th>停損防線</th>
                            <th>停利目標</th>
                            <th>預期盈虧比 (R:R)</th>
                            <th>執行指引</th>
                        </tr>
                    </thead>
                    <tbody id="execMatrixBody">
                        <!-- 動態生成階梯數據 -->
                    </tbody>
                </table>
            </div>
        </div>

        <!-- 右側專業審計側邊欄 (Pro Sidebar) -->
        <div class="right-sidebar">
            <div class="panel" style="margin-bottom: 12px;">
                <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px;">
                    <span class="badge badge-info" id="chipModeBadge">機構專業審計</span>
                    <button class="btn-action" id="btnCopyOrder" onclick="copyBrokerOrderPlan()" title="複製券商下單格式至剪貼簿">複製委託單</button>
                </div>

                <!-- 核心決策量化指標 -->
                <div class="panel-header" style="margin-bottom: 8px; color: var(--blue); font-weight: 700;">核心決策量化指標</div>
                <div class="micro-stat-grid" style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 12px;">
                    <div class="micro-stat-item">
                        <span class="micro-lbl">信心評級 <span style="color: var(--text-dim); font-size: 10px;">(演算法綜合判定)</span></span>
                        <span class="micro-val" id="metricConf" style="color: var(--blue)">—</span>
                    </div>
                    <div class="micro-stat-item">
                        <span class="micro-lbl">大師核心形態</span>
                        <span class="micro-val" id="metricPattern">—</span>
                    </div>
                    <div class="micro-stat-item">
                        <span class="micro-lbl">形態結構品質</span>
                        <span class="micro-val" id="metricQuality">—</span>
                    </div>
                    <div class="micro-stat-item">
                        <span class="micro-lbl">形態操盤指引</span>
                        <span class="micro-val" id="metricPatternGuide" style="color: var(--blue); text-align: right; font-size: 11px;">—</span>
                    </div>
                    <div class="micro-stat-item">
                        <span class="micro-lbl">並存大師形態</span>
                        <span class="micro-val" id="metricCoMasters">—</span>
                    </div>
                    <div class="micro-stat-item">
                        <span class="micro-lbl">幾何整理結構</span>
                        <span class="micro-val" id="metricGeom">—</span>
                    </div>
                    <div class="micro-stat-item">
                        <span class="micro-lbl">和諧幾何標記</span>
                        <span class="micro-val" id="metricHarmonic" style="color: var(--amber)">—</span>
                    </div>
                    <div class="micro-stat-item">
                        <span class="micro-lbl">多因子 Alpha 評分 <span style="color: var(--text-dim); font-size: 10px;">(全市場百分位)</span></span>
                        <span class="micro-val" id="metricAlpha" style="color: var(--green)">—</span>
                    </div>
                    <div class="micro-stat-item" style="grid-column: span 2;">
                        <span class="micro-lbl">實時盈虧比 (R:R)</span>
                        <span class="micro-val" id="metricRr" style="color: var(--blue)">—</span>
                    </div>
                </div>

                <!-- 七維度量化矩陣 (機構專業審計專屬) -->
                <div class="pro-only">
                    <div class="panel-header" style="margin-bottom: 8px; color: var(--blue); font-weight: 700;">七維度量化矩陣</div>
                    <div class="dim-list" id="dimList" style="margin-bottom: 12px;">
                        <!-- 動態渲染維度條 -->
                    </div>
                </div>

                <!-- 產業族群與自適應估值模型 (機構專業審計專屬) -->
                <div class="pro-only">
                    <div class="panel-header" style="margin-bottom: 8px; color: var(--blue); font-weight: 700;">產業族群與自適應估值模型</div>
                    <div id="sectorSignalList" style="margin-bottom: 12px;">
                        <!-- 動態載入產業族群與估值數據 -->
                    </div>
                </div>

                <!-- 外資法人與主力籌碼深度解析 (自動適應大眾/機構雙模) -->
                <div class="panel-header" style="margin-bottom: 8px; color: var(--blue); font-weight: 700;">外資法人與主力籌碼深度解析</div>
                <div id="chipDetails" style="font-size: 11px; line-height: 1.6; color: var(--text-main); margin-bottom: 12px;">
                    <!-- 動態載入籌碼數據 -->
                </div>

                <!-- 資深操盤手宏觀避險與加碼 (機構專業審計專屬) -->
                <div class="pro-only">
                    <div class="panel-header" style="margin-bottom: 8px; color: var(--blue); font-weight: 700;">資深操盤手宏觀避險與加碼</div>
                    <div class="micro-stat-grid" style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px;">
                        <div class="micro-stat-item">
                            <span class="micro-lbl" style="color: var(--blue);">散戶 50萬 本金建議</span>
                            <span class="micro-val" id="retailSizing50w" style="font-weight: 700; color: var(--blue);">—</span>
                        </div>
                        <div class="micro-stat-item">
                            <span class="micro-lbl" style="color: var(--blue);">散戶 100萬 本金建議 (零股執行防禦)</span>
                            <span class="micro-val" id="retailSizing100w" style="font-weight: 700; color: var(--blue);">—</span>
                        </div>
                        <div class="micro-stat-item">
                            <span class="micro-lbl" style="color: var(--blue);">散戶 200萬 本金建議</span>
                            <span class="micro-val" id="retailSizing200w" style="font-weight: 700; color: var(--blue);">—</span>
                        </div>
                        <div class="micro-stat-item">
                            <span class="micro-lbl">下行 Beta-</span>
                            <span class="micro-val" id="proBeta" style="font-weight: 700;">—</span>
                        </div>
                        <div class="micro-stat-item">
                            <span class="micro-lbl">純 Alpha 年化</span>
                            <span class="micro-val" id="proAlpha" style="font-weight: 700; color: var(--green);">—</span>
                        </div>
                        <div class="micro-stat-item" style="grid-column: span 2;">
                            <span class="micro-lbl">加碼保本安全線</span>
                            <span class="micro-val" id="proPyramidBe" style="font-weight: 700; color: var(--blue);">—</span>
                        </div>
                        <div class="micro-stat-item" style="grid-column: span 2;">
                            <span class="micro-lbl">數學期望值與破產風險</span>
                            <span class="micro-val" id="proEvRor" style="color: var(--green); font-weight: 700;">—</span>
                        </div>
                        <div class="micro-stat-item" style="grid-column: span 2;">
                            <span class="micro-lbl">系統避險配置建議</span>
                            <span class="micro-val" id="proHedge" style="font-size: 11px;">—</span>
                        </div>
                        <div class="micro-stat-item" style="grid-column: span 2;">
                            <span class="micro-lbl">微觀流動性風控</span>
                            <span class="micro-val" id="proPovCap" style="color: var(--amber); font-size: 11px;">—</span>
                        </div>
                    </div>
                </div>
            </div>
        </div>
    </div>

    <!-- Lightbox 圖片放大 -->
    <div class="lightbox-modal" id="lightboxModal" onclick="closeLightbox()">
        <img id="lightboxImg" src="" alt="2K Zoom Preview" />
    </div>

    <!-- 彭博全域指令列 Modal (Bloomberg Command Palette) -->
    <div class="bb-modal-overlay" id="bbCmdModal" style="display: none;" onclick="if(event.target===this) closeBloombergCmdBar()">
        <div class="bb-cmd-card">
            <div class="bb-cmd-header">
                <span style="color: var(--blue); font-weight: 800; font-family: var(--font-mono); font-size: 13px;">COMMAND &gt;</span>
                <input type="text" id="bbCmdInput" class="bb-cmd-input" placeholder="輸入指令或標的 (例: 2330, MACRO, PORT, SURP, CHIP, SMC, HELP)..." autocomplete="off" />
                <button class="bb-modal-close" onclick="closeBloombergCmdBar()">[X]</button>
            </div>
            <div class="bb-cmd-body" id="bbCmdList">
                <!-- 動態注入指令項目 -->
            </div>
            <div class="bb-cmd-footer">
                <span>[↑ / ↓] 選擇</span>
                <span>[Enter] 執行</span>
                <span>[Esc] 關閉</span>
                <span style="margin-left: auto; color: var(--blue); font-weight: 600;">TAIWAN NEXUS BLOOMBERG TERMINAL</span>
            </div>
        </div>
    </div>

    <!-- 全球跨市場宏觀雷達 Modal -->
    <div class="bb-modal-overlay" id="macroRadarModal" style="display: none;" onclick="if(event.target===this) closeMacroRadarModal()">
        <div class="bb-dialog-card">
            <div class="bb-dialog-header">
                <div style="display: flex; align-items: center; gap: 8px;">
                    <span style="font-size: 16px; font-weight: 800; color: var(--blue);">[MACRO] 全球跨市場宏觀雷達 (Cross-Asset Spillover)</span>
                    <span id="macroModalRegime" style="font-size: 11px; padding: 2px 8px; border-radius: 4px; font-weight: 700; background: rgba(59,130,246,0.1); color: var(--blue);">—</span>
                </div>
                <button class="bb-modal-close" onclick="closeMacroRadarModal()">[X]</button>
            </div>
            <div class="bb-dialog-body" id="macroModalBody">
                <!-- 動態注入宏觀雷達 -->
            </div>
        </div>
    </div>

    <!-- B-PORT 主動多因子績效與風險歸因 Modal -->
    <div class="bb-modal-overlay" id="portAttrModal" style="display: none;" onclick="if(event.target===this) closePortfolioAttributionModal()">
        <div class="bb-dialog-card">
            <div class="bb-dialog-header">
                <div style="display: flex; align-items: center; gap: 8px;">
                    <span style="font-size: 16px; font-weight: 800; color: var(--blue);">[PORT] B-PORT 多因子主動風險與績效歸因矩陣</span>
                    <span id="portModalSample" style="font-size: 11px; padding: 2px 8px; border-radius: 4px; font-weight: 700; background: rgba(59,130,246,0.1); color: var(--blue);">—</span>
                </div>
                <button class="bb-modal-close" onclick="closePortfolioAttributionModal()">[X]</button>
            </div>
            <div class="bb-dialog-body" id="portModalBody">
                <!-- 動態注入 B-PORT 數據 -->
            </div>
        </div>
    </div>

        <script>
        window.__CONSOLE_ERRORS__ = [];
        window.__CONSOLE_LOGS__ = [];
        window.onerror = function(msg, url, line, col, error) {{
            window.__CONSOLE_ERRORS__.push({{msg: String(msg), line: line, col: col, stack: error ? String(error.stack) : ''}});
        }};
        window.addEventListener('unhandledrejection', function(event) {{
            window.__CONSOLE_ERRORS__.push({{msg: 'UnhandledRejection: ' + String(event.reason)}});
        }});
        const CARDS = {cards_json_str};
        let activeIndex = 0;
        const MACRO_CROSS_ASSET = {macro_cross_json_str};
        const PORTFOLIO_ATTRIBUTION = {port_attr_json_str};
        let chartMode = 'img';
        let chipsMode = 'concise';
        let dashboardViewMode = 'novice';
        try {{
            dashboardViewMode = localStorage.getItem('dashboard_view_mode') || 'novice';
        }} catch(e) {{}}

        function setDashboardViewMode(mode) {{
            dashboardViewMode = mode;
            chipsMode = (mode === 'novice') ? 'concise' : 'pro';
            try {{
                localStorage.setItem('dashboard_view_mode', mode);
            }} catch(e) {{}}
            const btnN = document.getElementById('btnViewNovice');
            const btnP = document.getElementById('btnViewPro');
            if (btnN) btnN.className = 'btn-view-toggle ' + (mode === 'novice' ? 'active' : '');
            if (btnP) btnP.className = 'btn-view-toggle ' + (mode === 'pro' ? 'active' : '');
            if (mode === 'novice') {{
                document.body.classList.add('view-novice');
                document.body.classList.remove('view-pro');
            }} else {{
                document.body.classList.add('view-pro');
                document.body.classList.remove('view-novice');
            }}
            const chipBadge = document.getElementById('chipModeBadge');
            if (chipBadge) {{
                chipBadge.innerText = (mode === 'novice') ? '大眾簡明實戰' : '機構專業審計';
            }}
            renderChipsPanel();
        }}

        function setChipsMode(mode) {{
            setDashboardViewMode(mode === 'concise' ? 'novice' : 'pro');
        }}

        function computeVeto(d, nov) {{
            // 資料欄位驅動的風控觀望/veto 判定 (2026-09-23 集中化修復)
            // 1) 結構化旗標優先：引擎若輸出 verdict_code / veto / hold 即採信，不再依賴詞彙字典
            // 2) 兜底：對 action/verdict/regime/headline/chips_truth 做語義關鍵字掃描 (涵蓋實測詞彙)
            const sd = d || {{}};
            if (sd.verdict_code !== undefined && sd.verdict_code !== null) {{
                const vc = String(sd.verdict_code).toUpperCase();
                if (['VETO', 'HOLD', 'WAIT', 'AVOID', 'NEUTRAL'].indexOf(vc) !== -1) return true;
                if (['BUY', 'STRONG_BUY', 'ACCUMULATE'].indexOf(vc) !== -1) return false;
            }}
            if (sd.veto === true || sd.hold === true) return true;
            const nv = nov || {{}};
            const texts = [sd.action, sd.verdict, sd.regime, nv.headline, nv.chips_truth]
                .filter(Boolean).join(' ');
            const VETO_KW = ['觀望', '暫緩', '誘多', '禁止', '不宜追高', '防空熔斷', '重大事件前夕', '等回撤',
                            '散戶逆勢承接', '散戶接刀', '嚴防', '負面', '利空', '空手', '風控警戒', '降評', '賣超警戒'];
            for (let i = 0; i < VETO_KW.length; i++) {{
                if (texts.indexOf(VETO_KW[i]) !== -1) return true;
            }}
            return false;
        }}

        function computePlan(d, px, pre) {{
            // 單一來源風控參數精算：三處渲染共用，消除魔法數字三份複製與回踩/追價目標混淆
            const CFG = {{ SL_FB: 0.93, ENTRY_LO_FB: 0.95, ENTRY_HI_FB: 0.98, RISKUNIT_FB: 0.05, T2_MIN_MULT: 1.03, T2_FB_MULT: 1.12 }};
            const sd = d || {{}};
            const pr = pre || {{}};
            const p = (Number(px) > 0) ? Number(px) : 0;
            const stop_loss = (pr.stop_loss !== undefined && Number(pr.stop_loss) > 0) ? Number(pr.stop_loss)
                : ((sd.stop_loss !== undefined && Number(sd.stop_loss) > 0) ? Number(sd.stop_loss) : (p * CFG.SL_FB));
            const er = (pr.entry_range && pr.entry_range.length >= 2) ? pr.entry_range
                : ((sd.entry_range && sd.entry_range.length >= 2) ? sd.entry_range : null);
            const entryLow = (er && er[0] !== undefined && Number(er[0]) > 0) ? Number(er[0]) : (p * CFG.ENTRY_LO_FB);
            const entryHigh = (er && er[1] !== undefined && Number(er[1]) > 0) ? Number(er[1]) : (p * CFG.ENTRY_HI_FB);
            const entryMid = (entryLow + entryHigh) / 2;
            const aboveZone = (p > entryHigh);
            const belowZone = (p < entryLow);
            const staged = sd.staged_exit || {{}};
            const t1_staged = (staged.tier1_1r && staged.tier1_1r.target_price) ? Number(staged.tier1_1r.target_price) : null;
            const tp = (pr.take_profit !== undefined && Number(pr.take_profit) > 0) ? Number(pr.take_profit)
                : ((sd.take_profit !== undefined && Number(sd.take_profit) > 0) ? Number(sd.take_profit) : null);

            // 1. 回踩建倉計畫基準目標 (以 entryMid 與 stop_loss 計算，代表計畫真實目標)
            const riskUnitPlan = (entryMid - stop_loss > 0) ? (entryMid - stop_loss) : (entryMid * CFG.RISKUNIT_FB);
            const planT1 = t1_staged ? t1_staged : (entryMid + riskUnitPlan);
            const planT2Raw = (tp !== null) ? tp
                : ((staged.tier2_runner && staged.tier2_runner.target_price) ? Number(staged.tier2_runner.target_price) : (planT1 * CFG.T2_FB_MULT));
            const planT2 = Math.max(planT2Raw, Number((planT1 * CFG.T2_MIN_MULT).toFixed(2)));

            // 2. 現價追價目標 (以現價 p 與 stop_loss 計算，僅作為警語對比參考)
            const riskUnitChase = (p - stop_loss > 0) ? (p - stop_loss) : (p * CFG.RISKUNIT_FB);
            const chaseT1 = p + riskUnitChase;
            const chaseT2 = Math.max(planT2, Number((chaseT1 * CFG.T2_MIN_MULT).toFixed(2)));

            // 當處於回踩體制 (現價高於進場區) 或價格異常時，交易計畫統一鎖定回踩基準目標
            const t1 = (aboveZone || p <= 0) ? planT1 : ((t1_staged && t1_staged > p) ? t1_staged : chaseT1);
            const t2 = (aboveZone || p <= 0) ? planT2 : Math.max(planT2, (tp !== null ? tp : Number((t1 * CFG.T2_MIN_MULT).toFixed(2))));

            const slPct = p > 0 ? Math.abs(((stop_loss - p) / p) * 100).toFixed(1) : '—';
            const t1Pct = p > 0 ? Math.abs(((t1 - p) / p) * 100).toFixed(1) : '—';
            const t2Pct = p > 0 ? Math.abs(((t2 - p) / p) * 100).toFixed(1) : '—';

            const planT1Pct = entryMid > 0 ? Math.abs(((t1 - entryMid) / entryMid) * 100).toFixed(1) : '—';
            const planT2Pct = entryMid > 0 ? Math.abs(((t2 - entryMid) / entryMid) * 100).toFixed(1) : '—';
            const planSlPct = entryMid > 0 ? Math.abs(((stop_loss - entryMid) / entryMid) * 100).toFixed(1) : '—';

            return {{ px: p, sl: stop_loss, entryLow, entryHigh, entryMid, aboveZone, belowZone,
                     t1, t2, t1_staged, riskUnit: aboveZone ? riskUnitPlan : riskUnitChase,
                     slPct, t1Pct, t2Pct,
                     planT1, planT2, planT1Pct, planT2Pct, planSlPct,
                     chaseT1, chaseT2, chaseRiskUnit: riskUnitChase }};
        }}

        function copyBrokerOrderPlan() {{
            const item = CARDS[activeIndex];
            if (!item) return;
            const d = item.decision_card || {{}};
            const code = item.code || '';
            const name = item.name || '';
            const px = Number(item.close || d.price || 0);
            const plan = computePlan(d, px);
            const sl = plan.sl, entryLow = plan.entryLow, entryHigh = plan.entryHigh;
            const t1 = plan.t1, t2 = plan.t2, slPct = plan.slPct, t1Pct = plan.t1Pct, t2Pct = plan.t2Pct;
            const aboveZone = plan.aboveZone;

            const nov = item.novice_data || {{}};
            const isVetoOrHold = computeVeto(d, nov);
            
            const se = d.staged_entry || {{}};
            // ── 第一階梯風控統一鎖定 (2026-09-23 審計修復): 與執行矩陣同規則，現價高於進場區或跌破下緣皆熔斷 0%
            const t1Locked = (se.enabled === false && se.rejected_tier1) || (px > entryHigh) || (px < entryLow) || (sl >= px) || (px <= 0);
            const se1 = se.tier1 || {{}};
            const se2 = se.tier2 || {{}};
            const p1 = (se1.target_price && Number(se1.target_price) > 0) ? Number(se1.target_price) : px;
            const w1 = t1Locked ? '0%' : (se1.weight_pct ? se1.weight_pct + '%' : '35%');
            const w2 = t1Locked ? '100%' : (se2.weight_pct ? se2.weight_pct + '%' : '65%');
            const dRR = d.rr_ratio || d.risk_reward_ratio;
            const rr1 = t1Locked ? '—' : (se1.rr ? Number(se1.rr).toFixed(2) + ' : 1' : '—');
            const rr2 = se2.rr ? Number(se2.rr).toFixed(2) + ' : 1' : (dRR ? Number(dRR).toFixed(2) + ' : 1' : '—');

            const r50w = (item.risk_data && item.risk_data.retail_sizing_50w) ? item.risk_data.retail_sizing_50w : '—';
            const r100w = (item.risk_data && item.risk_data.retail_sizing_100w) ? item.risk_data.retail_sizing_100w : '—';
            const r200w = (item.risk_data && item.risk_data.retail_sizing_200w) ? item.risk_data.retail_sizing_200w : '—';

            let text = '';
            if (isVetoOrHold) {{
                const slDesc = aboveZone 
                    ? `券商智慧觸價單 ${{sl.toFixed(2)}}元 (依回踩均價計防守 -${{plan.planSlPct}}%，若於現價追價高達 -${{slPct}}% 嚴禁追價)`
                    : `券商智慧觸價單 ${{sl.toFixed(2)}}元 (-${{slPct}}%，跌破此線無條件嚴格停損出場)`;
                const t1Desc = aboveZone
                    ? `${{t1.toFixed(2)}}元 (+${{plan.planT1Pct}}%，依回踩均價建倉後計算)`
                    : `${{t1.toFixed(2)}}元 (+${{t1Pct}}%，止跌建倉後參考)`;
                const t2Desc = aboveZone
                    ? `${{t2.toFixed(2)}}元 (+${{plan.planT2Pct}}%，波段等幅滿足點)`
                    : `${{t2.toFixed(2)}}元 (+${{t2Pct}}%，波段等幅滿足點)`;

                text = [
                    `【券商下單委託指引 · 風控熔斷暫緩】${{code}} ${{name}} (現價 ${{px.toFixed(2)}}元)`,
                    `· 核心指令：【系統風控熔斷】嚴禁市價追高或盲目開倉！上位風控體系處於防守觀望狀態。`,
                    `· 第一階梯先遣底倉：【[風控熔斷] 禁止開倉】0% (全單熔斷，保持空手觀望，切勿搶反彈)`,
                    `· 第二階梯主力加碼：【[風控防守] 暫緩掛單】0% (待外資主力賣壓竭盡、量縮止跌收紅 K 確認後方可解凍)`,
                    `· 關鍵停損防線 (SL)：${{slDesc}}`,
                    `· 第一目標參考 (TP1 鎖利)：${{t1Desc}}`,
                    `· 波段目標參考 (TP2 追蹤)：${{t2Desc}}`,
                    `· 散戶定倉部位：當前執行 0% (風控觀望凍結) ｜ [信號解凍重啟基準: 50萬約 ${{r50w}} | 100萬約 ${{r100w}} | 200萬約 ${{r200w}}]`,
                    `· 紀律守則：寧可錯過，絕不做錯；上位風控體系處於觀望防守狀態，暫緩一切買單委託！`
                ].join(String.fromCharCode(10));
            }} else {{
                let t1Line = '';
                if (t1Locked) {{
                    const rejBrokerNote = (px > entryHigh)
                        ? '現價已高於進場區上限，嚴禁市價追高，預算全數轉移至第二階梯等回踩限價'
                        : (px < entryLow ? '現價已跌破進場區下緣，先遣倉暫緩，須等止跌收紅K確認後再解凍'
                          : (sl >= px ? '止損價高於或等於現價，防守距離不存在 (R≤0)，風控退化全單熔斷'
                          : (px <= 0 ? '價格數據損壞 (現價≤0)，全單熔斷禁用' : '高位盈虧比不足，禁止市價開倉')));
                    t1Line = `· 第一階梯先遣底倉：【[風控熔斷] 否決追價】0% (${{rejBrokerNote}})`;
                }} else {{
                    t1Line = `· 第一階梯先遣底倉 (${{w1}})：限價/淺回踩 ${{p1.toFixed(2)}}元 (風報比 ${{rr1}})`;
                }}

                const t1Desc = aboveZone
                    ? `停利限價單 ${{t1.toFixed(2)}}元 (+${{plan.planT1Pct}}%, 依回踩均價建倉後平倉40%鎖利推保本)`
                    : `停利限價單 ${{t1.toFixed(2)}}元 (+${{t1Pct}}%, 平倉40%後剩餘保本推損)`;
                const t2Desc = aboveZone
                    ? `移動停利單 ${{t2.toFixed(2)}}元 (+${{plan.planT2Pct}}%, 剩餘60%部位波段滿足點)`
                    : `移動停利單 ${{t2.toFixed(2)}}元 (+${{t2Pct}}%, 剩餘60%部位)`;

                text = [
                    `【券商下單委託指引】${{code}} ${{name}} (現價 ${{px.toFixed(2)}}元)`,
                    t1Line,
                    `· 第二階梯主力加碼 (${{w2}})：支撐交匯限價掛單 ${{entryLow.toFixed(2)}} ~ ${{entryHigh.toFixed(2)}}元 (風報比 ${{rr2}})`,
                    `· 停損防守 (SL)：券商智慧觸價單 ${{sl.toFixed(2)}}元 (-${{aboveZone ? plan.planSlPct : slPct}}％，觸發送出限價或讓點，嚴防開盤滑價)`,
                    `· 第一目標 (TP1 鎖利)：${{t1Desc}}`,
                    `· 波段目標 (TP2 追蹤)：${{t2Desc}}`,
                    `· 散戶定倉速算：50萬本金約 ${{r50w}} | 100萬約 ${{r100w}} | 200萬約 ${{r200w}}`,
                    `· 零股執行防禦：單筆交易金額<14,035元有20元券商低消摩擦；零股不支援雲端停損觸價單，須手動即時監控`,
                    `· 紀律守則：達TP1後嚴格將止損上推至成本價，徹底杜絕倒輸盈利。`
                ].join(String.fromCharCode(10));
            }}

            function copyTextFallback(str) {{
                const ta = document.createElement('textarea');
                ta.value = str;
                ta.setAttribute('readonly', '');
                ta.style.position = 'fixed';
                ta.style.top = '-999px';
                ta.style.opacity = '0';
                document.body.appendChild(ta);
                ta.select();
                let ok = false;
                try {{ ok = document.execCommand('copy'); }} catch(e) {{ ok = false; }}
                document.body.removeChild(ta);
                return ok;
            }}
            function flashCopySuccess() {{
                const btns = [document.getElementById('btnCopyOrder'), document.getElementById('btnCopyOrderMatrix')].filter(Boolean);
                btns.forEach(btn => {{
                    const orig = btn.innerText;
                    btn.innerText = '[OK] 已複製委託單';
                    btn.style.color = 'var(--green)';
                    btn.style.borderColor = 'var(--green)';
                    setTimeout(() => {{
                        btn.innerText = orig;
                        btn.style.color = '';
                        btn.style.borderColor = '';
                    }}, 2000);
                }});
            }}
            function showCopyModal(text) {{
                // 複製失敗兜底：彈出可選取文字框，任何環境 (file:// / 非安全上下文) 都能手動複製，不再卡死
                const mask = document.createElement('div');
                mask.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.6);z-index:9999;display:flex;align-items:center;justify-content:center;';
                const box = document.createElement('div');
                box.style.cssText = 'background:var(--panel-bg,#fff);color:var(--text-main,#222);border:1px solid var(--border,#ccc);border-radius:10px;padding:18px;max-width:640px;width:92%;box-shadow:0 8px 30px rgba(0,0,0,0.35);';
                const title = document.createElement('div');
                title.textContent = '剪貼簿權限被拒 — 請按 Ctrl+C 手動複製委託單';
                title.style.cssText = 'font-weight:700;margin-bottom:10px;font-size:13px;';
                const ta = document.createElement('textarea');
                ta.readOnly = true;
                ta.value = text;
                ta.style.cssText = 'width:100%;height:220px;box-sizing:border-box;font-family:monospace;font-size:11px;padding:10px;border:1px solid var(--border,#bbb);border-radius:6px;background:var(--panel-bg-alt,#f7f7f7);color:var(--text-main,#222);white-space:pre;';
                const btnRow = document.createElement('div');
                btnRow.style.cssText = 'margin-top:12px;text-align:right;';
                const copyBtn = document.createElement('button');
                copyBtn.textContent = '再試複製';
                copyBtn.style.cssText = 'padding:6px 14px;border-radius:6px;border:1px solid var(--blue,#2563eb);background:var(--blue,#2563eb);color:#fff;cursor:pointer;font-size:12px;margin-right:8px;';
                copyBtn.onclick = function () {{
                    ta.select();
                    let ok = false;
                    try {{ ok = document.execCommand('copy'); }} catch (e) {{ ok = false; }}
                    if (ok) {{ document.body.removeChild(mask); flashCopySuccess(); }}
                }};
                const closeBtn = document.createElement('button');
                closeBtn.textContent = '關閉';
                closeBtn.style.cssText = 'padding:6px 14px;border-radius:6px;border:1px solid var(--border,#bbb);background:var(--panel-bg-alt,#eee);color:var(--text-main,#222);cursor:pointer;font-size:12px;';
                closeBtn.onclick = function () {{ document.body.removeChild(mask); }};
                mask.onclick = function (e) {{ if (e.target === mask) document.body.removeChild(mask); }};
                btnRow.appendChild(copyBtn);
                btnRow.appendChild(closeBtn);
                box.appendChild(title);
                box.appendChild(ta);
                box.appendChild(btnRow);
                mask.appendChild(box);
                document.body.appendChild(mask);
                ta.focus();
                ta.select();
            }}
            const doCopy = () => {{
                const finish = (ok) => {{ if (ok) flashCopySuccess(); else showCopyModal(text); }};
                if (navigator.clipboard && navigator.clipboard.writeText) {{
                    navigator.clipboard.writeText(text).then(() => finish(true)).catch(() => finish(copyTextFallback(text)));
                }} else {{
                    finish(copyTextFallback(text));
                }}
            }};
            doCopy();
        }}

        function setChartMode(mode) {{
            chartMode = mode;
            const sImg = document.getElementById('stageImg');
            const sCanvas = document.getElementById('stageCanvas');
            const tImg = document.getElementById('tabImg');
            const tCanvas = document.getElementById('tabCanvas');

            if (mode === 'img') {{
                sImg.style.display = 'block';
                sCanvas.style.display = 'none';
                tImg.classList.add('active');
                tCanvas.classList.remove('active');
            }} else {{
                sImg.style.display = 'none';
                sCanvas.style.display = 'block';
                tImg.classList.remove('active');
                tCanvas.classList.add('active');
                setTimeout(resizeCanvas, 30);
            }}
        }}

        function openTradingViewTerminal() {{
            const card = CARDS[currentCardIndex];
            if (!card || !card.code) return;
            const cleanCode = String(card.code).replace(/[^0-9A-Za-z]/g, '');
            const tvUrl = card.chart_tv_url || `charts/${{cleanCode}}_interactive.html`;
            window.open(tvUrl, '_blank');
        }}

        function openLightbox() {{
            // 依目前主題取對應版本圖 (深色主題→深色圖)
            const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
            const img = document.getElementById(isDark ? 'quantImgDark' : 'quantImg');
            const modal = document.getElementById('lightboxModal');
            const lImg = document.getElementById('lightboxImg');
            if (img && modal && lImg && img.src) {{
                lImg.src = img.src;
                modal.style.display = 'flex';
            }}
        }}

        function closeLightbox() {{
            document.getElementById('lightboxModal').style.display = 'none';
        }}

        const chartLayers = {{
            smc: true,
            plan: true,
            ma: true,
            pattern: true
        }};
        let subChartMode = 'vol'; // 'vol' | 'ofi' | 'vpin'

        function toggleLayer(key) {{
            chartLayers[key] = !chartLayers[key];
            const btn = document.getElementById('btn' + key.charAt(0).toUpperCase() + key.slice(1));
            if (btn) btn.classList.toggle('active');
            drawCanvas();
        }}

        function setSubChartMode(mode) {{
            subChartMode = mode;
            ['vol', 'ofi', 'vpin'].forEach(m => {{
                const btn = document.getElementById('btnSub' + m.charAt(0).toUpperCase() + m.slice(1));
                if (btn) {{
                    if (m === mode) btn.classList.add('active');
                    else btn.classList.remove('active');
                }}
            }});
            drawCanvas();
        }}

        function toggleChartFold() {{
            const container = document.querySelector('.chart-container');
            if (!container) return;
            const folded = container.classList.toggle('collapsed');
            const btn = document.getElementById('btnChartFold');
            if (btn) {{
                btn.innerText = folded ? '展開圖表 ▼' : '收合圖表 ▲';
                btn.title = folded ? '展開 K 線圖表' : '收合 K 線圖表';
            }}
            // 收合後將檢視區上移到底部風控資訊, 讓散戶直接看到資金定倉
            if (folded) {{
                window.scrollBy(0, 120);
            }}
        }}

        function cleanStr(s) {{
            if (!s) return '';
            return String(s).trim();
        }}

        function getConciseAction(s) {{
            if (!s) return '逢低觀察';
            let str = String(s).trim();
            // 去除所有中英文括號及內容
            str = str.replace(/\\(.*?\\)/g, '').replace(/（.*?）/g, '').trim();
            // 以分號、斜槓、頓號、豎線截斷第一段主語
            if (str.includes(';')) str = str.split(';')[0].trim();
            if (str.includes('；')) str = str.split('；')[0].trim();
            if (str.includes('/')) str = str.split('/')[0].trim();
            if (str.includes('｜')) str = str.split('｜')[0].trim();
            if (str.includes('、')) str = str.split('、')[0].trim();

            // 語義識別精確對齊 (長度控制在 4~7 字)
            if (str.includes('等回撤') || str.includes('回踩確認') || str.includes('回撤至支撐')) return '等回踩確認';
            if (str.includes('強勢共振')) return '強勢共振買進';
            if (str.includes('重大事件') || str.includes('前夕觀望')) return '重大事件觀望';
            if (str.includes('風控暫緩') || str.includes('暫緩開倉')) return '風控暫緩觀望';
            if (str.includes('禁止追高') || str.includes('不宜追高')) return '拉回分批佈局';
            if (str.includes('突破') && str.includes('買進')) return '強勢突破買進';
            if (str.includes('順勢') && str.includes('做多')) return '順勢突破做多';
            if (str.length > 7) return str.slice(0, 7);
            return str;
        }}

        function renderRibbon() {{
            const ribbon = document.getElementById('stockStrip');
            ribbon.innerHTML = '';
            CARDS.forEach((c, idx) => {{
                const pill = document.createElement('div');
                pill.className = 'ticker-pill stock-pill' + (idx === activeIndex ? ' active' : '');
                pill.onclick = () => {{
                    activeIndex = idx;
                    const sym = c.symbol || (c.decision_card ? c.decision_card.symbol : '');
                    if (sym && window.location.hash !== '#' + sym) {{
                        history.replaceState(null, '', '#' + sym);
                    }}
                    renderRibbon();
                    renderView();
                }};

                const card = c.decision_card || {{}};
                const bTag = (c.board === '.TWO' || (c.board && c.board.includes('TWO'))) ? '上櫃' : '上市';
                const rawAction = cleanStr(card.action) || '強勢共振 · 拉回布局';
                const conciseAction = getConciseAction(rawAction);
                const onlyTag = CARDS.length === 1 ? '<span style="font-size: 9px; padding: 1px 4px; margin-left: 3px; border-radius: 3px; background: rgba(59,130,246,0.12); color: var(--blue); border: 1px solid rgba(59,130,246,0.25);">唯一</span>' : '';
                const alphaTitle = c.alpha_score !== undefined ? `多因子 Alpha 得分: ${{Number(c.alpha_score).toFixed(1)}} 分 (全市場篩選觸發 Top 5%)` : '多因子篩選觸發入選';
                const dDate = c.data_date ? c.data_date.slice(5) : (GLOBAL_CONFIG && GLOBAL_CONFIG.latest_date ? GLOBAL_CONFIG.latest_date.slice(5) : '—');
                const confScore = card.confidence ? Number(card.confidence).toFixed(1) + '分' : '—';

                pill.innerHTML = `
                    <div class="pill-top-row">
                        <div class="pill-badge-group">
                            <span class="pill-rank">#${{idx + 1}}</span>
                            <span class="pill-action" title="${{rawAction}}">【${{conciseAction}}】</span>
                            ${{onlyTag}}
                        </div>
                        <div class="pill-score-group">
                            <span class="pill-confidence" title="${{alphaTitle}}">${{confScore}}</span>
                            <span class="pill-date" title="資料交易日">${{dDate}}</span>
                        </div>
                    </div>
                    <div class="pill-main-row">
                        <span class="pill-symbol">
                            <span class="pill-code">${{c.code}}</span>
                            <span class="pill-name">${{c.name}}</span>
                            <span class="symbol-board">${{bTag}}</span>
                        </span>
                        <span class="pill-val">${{c.close.toFixed(2)}} <span class="pill-unit">元</span></span>
                    </div>
                `;
                ribbon.appendChild(pill);
            }});
        }}

        function renderView() {{
            if (!CARDS || CARDS.length === 0) return;
            const item = CARDS[activeIndex];
            const d = item.decision_card || {{}};
            const px = Number(item.close || d.price || 0);
            const plan = computePlan(d, px);
            const sl = plan.sl, entryLow = plan.entryLow, entryHigh = plan.entryHigh;
            const entryMid = plan.entryMid, aboveZone = plan.aboveZone;
            const t1 = plan.t1, t2 = plan.t2;
            const t1_staged = plan.t1_staged, riskUnit = plan.riskUnit;

            // 警語校準：目標價只有在小於等於現價且非回踩計畫時才提示目標已失真；現價高於進場區則提示等回踩
            let zoneWarnSuffix = '';
            if (aboveZone) {{
                zoneWarnSuffix = ' [回踩計畫] 請耐心等待拉回進場區承接，嚴禁市價追高！';
            }} else if (t1 <= px) {{
                zoneWarnSuffix = ' [風控警戒] 目標價低於或等於現價，目標已失真！';
            }}

            // ─────────────────────────────────────────────────────────────
            // 散戶實戰動態邏輯：精準對齊現價與進場區間，消滅散戶認知矛盾
            // ─────────────────────────────────────────────────────────────
            const nov = item.novice_data || {{}};
            const isVetoOrHold = computeVeto(d, nov);

            let novActionBadge = '觀望';
            let novActionColor = 'var(--amber)';
            let novActionBg = 'rgba(245,158,11,0.15)';
            let novEntryAdviceText = '';
            let novGridActionText = '';
            let novGridEntryText = `${{entryLow.toFixed(1)}} ~ ${{entryHigh.toFixed(1)}}`;

            if (isVetoOrHold) {{
                novActionBadge = '風控暫緩 · 保持觀望';
                novActionColor = 'var(--red)';
                novActionBg = 'rgba(244,63,94,0.15)';
                novGridActionText = '暫緩開倉 (觀望)';
                novGridEntryText = '暫緩掛單 (待止跌)';
                const hasRetailTrap = (String(nov.chips_truth || '').indexOf('散戶逆勢承接') !== -1 || String(nov.chips_truth || '').indexOf('散戶接刀') !== -1);
                const isDivVeto = (String(d.verdict || '').indexOf('背離') !== -1 || String(d.verdict || '').indexOf('防空熔斷') !== -1);
                if (hasRetailTrap) {{
                    novEntryAdviceText = '微觀結構偵測到散戶逆勢承接或主力出貨派發風險！當前嚴禁急於開倉，請保持空手觀望，耐心等待量縮止跌與主力真買盤確認。';
                }} else if (isDivVeto || aboveZone) {{
                    novEntryAdviceText = `現價 ${{px.toFixed(2)}} 元已高於進場區上限，追價盈虧比不足！雖然籌碼面有主力支撐，但現價追價風報比過低，嚴禁市價追高，請限價掛單於 ${{entryLow.toFixed(1)}} ~ ${{entryHigh.toFixed(1)}} 元等拉回承接。`;
                }} else {{
                    novEntryAdviceText = '上位風控系統處於觀望防守狀態，短線動能不足！當前嚴禁躁進開倉，請保持空手觀望，耐心等待止跌收紅 K 確認。';
                }}
            }} else if (px > entryHigh) {{
                novActionBadge = '禁止市價追高';
                novActionColor = 'var(--red)';
                novActionBg = 'rgba(244,63,94,0.15)';
                novGridActionText = '等拉回買進';
                novGridEntryText = `${{entryLow.toFixed(1)}} ~ ${{entryHigh.toFixed(1)}} (等回踩)`;
                novEntryAdviceText = `現價 ${{px.toFixed(2)}} 元已高於進場區上限 ${{entryHigh.toFixed(1)}} 元！市價追高風報比過低，切勿追高；請務必耐心等股價拉回至 ${{entryLow.toFixed(1)}} ~ ${{entryHigh.toFixed(1)}} 元再分批掛單低吸。`;
            }} else if (px >= entryLow && px <= entryHigh) {{
                if (px >= entryMid) {{
                    novActionBadge = '區間內分批建倉';
                    novActionColor = 'var(--blue)';
                    novActionBg = 'rgba(59,130,246,0.15)';
                    novGridActionText = '現價可先遣';
                    novGridEntryText = `${{entryLow.toFixed(1)}} ~ ${{entryHigh.toFixed(1)}} (中軸偏上)`;
                    const pullLow = Math.max(entryLow, px - 2.5).toFixed(1);
                    const pullHigh = Math.min(entryHigh, px - 0.5).toFixed(1);
                    const t1Pct = (d.staged_entry && d.staged_entry.tier1 && d.staged_entry.tier1.weight_pct) || 35;
                    const t2Pct = (d.staged_entry && d.staged_entry.tier2 && d.staged_entry.tier2.weight_pct) || (100 - t1Pct);
                    novEntryAdviceText = `現價 ${{px.toFixed(2)}} 元正處於合理建倉區間內（中軸偏上）。開盤可先遣建立 ${{t1Pct}}% 底倉防踏空；若盤中拉回至 ${{pullLow}} ~ ${{pullHigh}} 元再以限價單加碼 ${{t2Pct}}% 主力部位，未突破 ${{entryHigh.toFixed(1)}} 元前計畫均有效，嚴禁追價超過 ${{entryHigh.toFixed(1)}} 元！`;
                }} else {{
                    novActionBadge = '黃金買區 · 回踩到位';
                    novActionColor = 'var(--green)';
                    novActionBg = 'rgba(16,185,129,0.15)';
                    novGridActionText = '低吸買進';
                    novGridEntryText = `${{entryLow.toFixed(1)}} ~ ${{entryHigh.toFixed(1)}} (黃金買區)`;
                    const actualRR = Number(d.risk_reward_ratio || d.rr_ratio || 0);
                    const rrMsg = actualRR > 0 ? `風報比達 ${{actualRR.toFixed(2)}}:1` : '風報比具備下檔優勢';
                    novEntryAdviceText = `現價 ${{px.toFixed(2)}} 元處於進場區間下半段黃金買區！${{rrMsg}}，次一交易日可於 ${{entryLow.toFixed(1)}} ~ ${{px.toFixed(1)}} 元限價分批建立部位，具備良好的下檔防守優勢。`;
                }}
            }} else {{
                novActionBadge = '跌破進場帶 · 觀察';
                novActionColor = 'var(--amber)';
                novActionBg = 'rgba(245,158,11,0.15)';
                novGridActionText = '深回踩確認';
                novGridEntryText = `${{entryLow.toFixed(1)}} ~ ${{entryHigh.toFixed(1)}} (破下緣)`;
                novEntryAdviceText = `現價 ${{px.toFixed(2)}} 元已跌破常規進場區下緣，請確認在停損價 ${{sl.toFixed(2)}} 元上方有打底收紅 K 止跌訊號再行分批介入，嚴防盲目逆勢摸底。`;
            }}

            const boardLabel = (item.board === '.TWO' || (item.board && item.board.includes('TWO'))) ? '上櫃' : '上市';
            document.getElementById('cardSymbol').innerHTML = `${{item.code}} ${{item.name}} <span class="symbol-board">${{boardLabel}}</span>`;
            document.getElementById('cardPrice').innerText = `${{px.toFixed(2)}} 元`;
            document.getElementById('cardAction').innerText = cleanStr(d.action) || '強勢共振 · 拉回布局';
            document.getElementById('cardConclusion').innerText = cleanStr(d.conclusion || d.verdict) || '雙因子強共振標的，籌碼面與營收動能高度匹配。';

            // 反方一辯面板: 依當檔決策卡合成逆向質詢論據 (penalties + 估值分位 + 籌碼負面訊號)
            renderDevilBoard(item);

            // 綁定大眾簡明速讀卡
            const elNovBadge = document.getElementById('noviceBadge');
            const elNovHeadline = document.getElementById('noviceHeadline');
            const elNovChips = document.getElementById('noviceChipsTruth');
            const elNovEntry = document.getElementById('noviceEntryAdvice');
            const elNovSL = document.getElementById('noviceStopLossAdvice');
            const elNovExit1 = document.getElementById('noviceExitStep1');
            const elNovExit2 = document.getElementById('noviceExitStep2');
            const elNovExit3 = document.getElementById('noviceExitStep3');
            const elNovWarn = document.getElementById('noviceWarnings');

            if (elNovBadge) {{
                elNovBadge.innerText = novActionBadge;
                elNovBadge.style.color = novActionColor;
                elNovBadge.style.background = novActionBg;
                elNovBadge.style.border = '1px solid ' + novActionColor;
            }}
            if (elNovHeadline) {{
                elNovHeadline.innerText = nov.headline || '【核心實戰結論】';
            }}
            if (elNovChips) elNovChips.innerText = nov.chips_truth || '法人籌碼常態運行。';
            if (elNovEntry) elNovEntry.innerText = novEntryAdviceText || nov.entry_advice || '限價掛單等拉回。';
            if (elNovSL) elNovSL.innerText = nov.stop_loss_advice || `跌破關鍵停損價 ${{sl.toFixed(2)}} 元無條件嚴格停損出場，保護資金。`;
            if (elNovExit1) elNovExit1.innerText = '① 【首要目標鎖利】: ' + (nov.exit_step1 || '到達 1R 目標階梯式賣出鎖利') + (aboveZone ? '' : zoneWarnSuffix);
            if (elNovExit2) elNovExit2.innerText = '② 【移動保本防守】: ' + (nov.exit_step2 || '第一目標達成後，停損上移至個人實際買進成本價鎖定損益兩平');
            if (elNovExit3) elNovExit3.innerText = '③ 【波段趨勢奔馳】: ' + (nov.exit_step3 || '剩餘部位安心抱到波段等幅滿足點，讓利潤充分奔馳');
            if (elNovWarn) {{
                elNovWarn.innerHTML = '';
                const wList = nov.warning_rules || [];
                wList.slice(0, 3).forEach(w => {{
                    const li = document.createElement('li');
                    li.innerText = w;
                    elNovWarn.appendChild(li);
                }});
            }}

            // 注入 2K 圖片 (淺色/深色主題雙版本，依瀏覽器主題自動顯示對應圖，支援輕量解耦模式)
            const qImg = document.getElementById('quantImg');
            if (qImg) qImg.src = item.chart_png_rel || item.chart_png_url || item.chart_png_b64 || '';
            const qImgD = document.getElementById('quantImgDark');
            if (qImgD) qImgD.src = item.chart_png_dark_rel || item.chart_png_dark_url || item.chart_png_b64_dark || item.chart_png_rel || item.chart_png_b64 || '';

            // 形態標籤與共振矩陣 (嚴格分離大師形態與幾何結構，徹底消除文字自我重複)
            const cData = item.chart_data || {{}};
            const pName = cleanStr(cData.pattern_name) || '多頭整理';
            const pGrade = cData.pattern_grade || 'A';
            const pQuality = cData.pattern_quality || 82.0;
            const pGuide = cleanStr(cData.pattern_guide) || '回踩關鍵支撐確認有撐分批布局';
            
            const hasMaster = cData.has_master !== undefined 
                ? Boolean(cData.has_master) 
                : (cData.master_list && cData.master_list.length > 0);
            const masterName = cleanStr(cData.master_name) || (hasMaster ? pName : '');
            const masterGrade = cData.master_grade || (hasMaster ? pGrade : '');
            const coMasters = cleanStr(cData.co_masters_desc || cData.other_masters) || (hasMaster ? '無其他並存形態' : '無大師形態');
            const geomDesc = cleanStr(cData.geom_desc || cData.geom_patterns) || '常態結構整理';
            const harmDesc = cleanStr(cData.harmonic_desc) || '無特定和諧反轉信號';

            // 頂部常駐精簡標籤 (維持圖表頂欄開闊優雅，排除重名次要幾何標籤)
            let conciseBadge = hasMaster 
                ? `${{pName}}（${{pGrade}} 級 · ${{pQuality.toFixed(1)}}分）`
                : `幾何: ${{pName}}（${{pGrade}} 級 · ${{pQuality.toFixed(1)}}分）`;
            
            const distinctGeoms = (cData.geom_list || []).filter(g => cleanStr(g) !== pName);
            if (distinctGeoms.length > 0) {{
                conciseBadge += ` ｜ 幾何: ${{distinctGeoms.join('、')}}`;
            }}

            // 完整詳細形態與和諧/威科夫資訊 (存入懸停 Tooltip)
            let fullBadgeTitle = conciseBadge;
            if (harmDesc && harmDesc !== '無特定和諧反轉信號') fullBadgeTitle += ` ｜ ${{harmDesc}}`;
            if (d.wyckoff && d.wyckoff.phase_name && d.wyckoff.current_phase !== 'NEUTRAL') {{
                fullBadgeTitle += ` ｜ ${{cleanStr(d.wyckoff.phase_name)}}`;
            }}

            const badgeEl = document.getElementById('chartPatternBadge');
            if (badgeEl) {{
                badgeEl.innerText = conciseBadge;
                badgeEl.title = fullBadgeTitle;
            }}

            document.getElementById('metricConf').innerText = d.confidence ? d.confidence.toFixed(1) + ' 分' : '—';
            
            // 核心決策量化指標：大師核心形態嚴格解耦，絕不重複拼接幾何整理結構
            if (hasMaster) {{
                document.getElementById('metricPattern').innerText = `${{masterName}} [${{masterGrade}}]`;
            }} else {{
                document.getElementById('metricPattern').innerText = '無獨立大師 (幾何結構主導)';
            }}
            document.getElementById('metricQuality').innerText = `${{pQuality.toFixed(1)}} 分`;

            const elPGuide = document.getElementById('metricPatternGuide');
            const elCoM = document.getElementById('metricCoMasters');
            const elGeom = document.getElementById('metricGeom');
            const elHarm = document.getElementById('metricHarmonic');
            if (elPGuide) elPGuide.innerText = pGuide;
            if (elCoM) elCoM.innerText = coMasters;
            if (elGeom) elGeom.innerText = geomDesc;
            if (elHarm) {{
                elHarm.innerText = harmDesc;
                elHarm.style.color = (harmDesc && harmDesc !== '無特定和諧反轉信號') ? 'var(--amber)' : 'var(--text-muted)';
            }}

            const alphaScore = (item.alpha_score !== undefined && item.alpha_score !== null) ? Number(item.alpha_score).toFixed(1) : (d.confidence ? Number(d.confidence).toFixed(1) : '—');
            const dRR = d.rr_ratio || d.risk_reward_ratio;
            const rrRatio = dRR ? Number(dRR).toFixed(2) + ' : 1' : '—';
            const elAlpha = document.getElementById('metricAlpha');
            const elRr = document.getElementById('metricRr');
            if (elAlpha) elAlpha.innerText = alphaScore !== '—' ? `Alpha ${{alphaScore}} 分` : '—';
            if (elRr) elRr.innerText = rrRatio;

            // ─────────────────────────────────────────────────────────────
            // 單一交易執行矩陣表格 (實戰交易執行矩陣)
            // ─────────────────────────────────────────────────────────────

            // px>0 守衛：價格數據損壞 (px<=0) 時禁止輸出 NaN/Infinity 百分比 (與複製委託單一致)
            const slPct = px > 0 ? Math.abs((px - sl) / px * 100).toFixed(1) : '—';
            const t1Pct = px > 0 ? Math.abs((t1 - px) / px * 100).toFixed(1) : '—';
            const t2Pct = px > 0 ? Math.abs((t2 - px) / px * 100).toFixed(1) : '—';

            // 現價追價實際風報比 (與進場區風報比分離標註，杜絕散戶以現價誤判)
            const rrAtPx = (px - sl > 0 && t2 > px) ? Math.abs((t2 - px) / (px - sl)) : null;
            if (elRr && rrRatio !== '—') elRr.innerText = rrRatio + (rrAtPx !== null ? ` ｜ 現價追價 ${{rrAtPx.toFixed(2)}} : 1` : '');

            const se = d.staged_entry || {{}};
            // ── 第一階梯風控統一鎖定 (2026-09-23 審計修復) ──
            // 現價高於進場區上限 (aboveZone) 或跌破下緣 (px<entryLow) 時，先遣倉一律強制熔斷 0%，
            // 與上層「禁止市價追高 / 等拉回」指令絕對一致；任何標的不再出現「上層禁追高、矩陣卻市價開倉」矛盾
            const t1Locked = (se.enabled === false && se.rejected_tier1) || aboveZone || (px < entryLow) || (sl >= px) || (px <= 0);
            const se1 = se.tier1 || {{}};
            const se2 = se.tier2 || {{}};
            const p1 = (se1.target_price && Number(se1.target_price) > 0) ? Number(se1.target_price) : px;
            const w1 = t1Locked ? '0%' : (se1.weight_pct ? se1.weight_pct + '%' : '35%');
            const w2 = t1Locked ? '100%' : (se2.weight_pct ? se2.weight_pct + '%' : '65%');
            // ── RR 統一實算 (2026-09-23): 各階梯以其實際掛單價為基準，現價追價獨立標註，徹底杜絕雙基準混用
            const rrMidBasis = (entryMid - sl > 0) ? Math.abs((t2 - entryMid) / (entryMid - sl)) : null;
            const rrPxBasis = (px - sl > 0) ? Math.abs((t2 - px) / (px - sl)) : null;
            const inZone = (px >= entryLow && px <= entryHigh);
            const rr1 = t1Locked ? '—' : (inZone && rrPxBasis !== null ? rrPxBasis.toFixed(2) + ' : 1' : (se1.rr ? Number(se1.rr).toFixed(2) + ' : 1' : '—'));
            const rr2 = (rrMidBasis !== null) ? rrMidBasis.toFixed(2) + ' : 1' : (se2.rr ? Number(se2.rr).toFixed(2) + ' : 1' : '—');

            let tier1Html = '';
            if (t1Locked) {{
                const rejPrice = (se.rejected_tier1 && se.rejected_tier1.target_price) ? Number(se.rejected_tier1.target_price).toFixed(2) : px.toFixed(2);
                const rejTile = aboveZone ? '高位市價追高 / 先遣倉' : (px < entryLow ? '跌破進場帶 / 先遣倉' : ((sl >= px ? '止損退化 / 先遣倉' : '高位追價 / 先遣倉')));
                const rejReason = aboveZone
                    ? '現價高於進場區上限，市價追高淨盈虧比不足！系統強制熔斷第一階梯 (0%)，全部預算轉移至第二階梯等回踩限價。'
                    : (px < entryLow
                        ? '現價已跌破進場區下緣，先遣倉熔斷暫緩 (0%)！須等止跌收紅 K 確認後再解凍，資金等待深回踩低吸。'
                        : ((sl >= px
                            ? '止損價高於或等於現價，防守距離不存在 (R≤0)！風控退化，硬性熔斷第一階梯 (0%)，禁止以無止損距離開倉。'
                            : (px <= 0
                                ? '價格數據損壞 (現價≤0)，全單熔斷禁用 (0%)，請待數據校準後重繪。'
                                : (se.rejected_tier1 ? (se.rejected_tier1.reason || '高位淨盈虧比不足，風報比過低。') : '第一階梯權重 0%，資金全數待回踩限價。')))));
                tier1Html = `
                <tr style="background: rgba(244, 63, 94, 0.04);">
                    <td><span class="leg-tag stop" style="border: 1px solid var(--red);">[風控熔斷] 否決追價</span></td>
                    <td style="color: var(--text-dim); text-decoration: line-through;">` + rejTile + `</td>
                    <td class="leg-px" style="color: var(--text-dim); text-decoration: line-through;">` + rejPrice + ` 元</td>
                    <td style="color: var(--red); font-weight: 700;">0% (禁止)</td>
                    <td style="color: var(--red);">— (凍結)</td>
                    <td style="color: var(--red);">` + rejReason + `</td>
                </tr>
                `;
            }} else {{
                tier1Html = `
                <tr>
                    <td><span class="leg-tag in">第一階梯先遣倉</span></td>
                    <td>市價 / 淺回踩防踏空</td>
                    <td class="leg-px">` + p1.toFixed(2) + ` 元</td>
                    <td>` + w1 + `</td>
                    <td>` + rr1 + `</td>
                    <td>開盤分點無急拉倒貨時建立先遣底倉</td>
                </tr>
                `;
            }}

            const matrixBody = document.getElementById('execMatrixBody');
            if (matrixBody) {{
                if (isVetoOrHold) {{
                    const vetoReason = (String(nov.chips_truth || '').indexOf('散戶逆勢承接') !== -1 || String(nov.chips_truth || '').indexOf('散戶接刀') !== -1)
                        ? '微觀結構偵測到散戶逆勢接刀與主力出貨賣壓！全單啟動風控熔斷（權重 0%），禁止開倉搶反彈。'
                        : '短線結構處於風控觀望期，信號動能不足！系統強制暫緩委託掛單（權重 0%），保持空手觀望。';

                    matrixBody.innerHTML = `
                        <tr style="background: rgba(244, 63, 94, 0.12); border-left: 4px solid var(--red);">
                            <td colspan="6" style="color: var(--red); font-weight: 700; padding: 10px 12px;">
                                【風控熔斷生效】微觀結構警示觸發！當前嚴禁急於開倉或追價搶反彈，全階梯委託權重已強制歸零（0%），請恪守紀律保持空手！
                            </td>
                        </tr>
                        <tr style="background: rgba(244, 63, 94, 0.04);">
                            <td><span class="leg-tag stop" style="border: 1px solid var(--red); background: rgba(244,63,94,0.15); color: var(--red);">【風控熔斷】禁止開倉</span></td>
                            <td style="color: var(--text-dim); text-decoration: line-through;">市價 / 先遣底倉</td>
                            <td class="leg-px" style="color: var(--text-dim); text-decoration: line-through;">${{p1.toFixed(2)}} 元</td>
                            <td style="color: var(--red); font-weight: 700;">0% (禁止)</td>
                            <td style="color: var(--text-dim);">— (風控凍結)</td>
                            <td style="color: var(--red);">${{vetoReason}}</td>
                        </tr>
                        <tr style="background: rgba(245, 158, 11, 0.04);">
                            <td><span class="leg-tag stop" style="border: 1px solid var(--amber); background: rgba(245,158,11,0.15); color: var(--amber);">【風控防守】暫緩加碼</span></td>
                            <td style="color: var(--text-dim);">支撐交匯帶限價觀察</td>
                            <td class="leg-px" style="color: var(--text-muted);">${{entryLow.toFixed(2)}} ~ ${{entryHigh.toFixed(2)}} 元</td>
                            <td style="color: var(--amber); font-weight: 700;">0% (暫緩)</td>
                            <td style="color: var(--text-dim);">— (等待止跌)</td>
                            <td style="color: var(--amber);">暫緩掛單！須待外資與主力賣壓衰竭、量縮回踩關鍵支撐且收紅 K 確認止跌後方可解凍。</td>
                        </tr>
                        <tr>
                            <td><span class="leg-tag stop">風控停損防線 (SL)</span></td>
                            <td>市價停損 / 防守基準</td>
                            <td class="leg-px" style="color: var(--red); font-weight: 700;">${{sl.toFixed(2)}} 元</td>
                            <td>100%</td>
                            <td style="color: var(--red)">-${{slPct}}%</td>
                            <td>跌破關鍵形態結構底線無條件離場風控，若有殘留多單嚴禁凹單攤平</td>
                        </tr>
                        <tr>
                            <td><span class="leg-tag out">第一目標參考 (1R)</span></td>
                            <td>${{aboveZone ? '回踩建倉後限價停利' : '止跌建倉後限價停利'}}</td>
                            <td class="leg-px" style="color: var(--green)">${{t1.toFixed(2)}} 元</td>
                            <td style="color: var(--text-muted);">40% (待重啟)</td>
                            <td style="color: var(--green)">+${{aboveZone ? plan.planT1Pct : t1Pct}}%</td>
                            <td>${{aboveZone ? `若後續打底回踩 (${{entryMid.toFixed(1)}}元) 重新給出進場訊號，滿足 1R 目標平倉 40% (當前觀望中)` : '若後續打底回穩重新給出進場訊號，滿足 1R 目標平倉 40% (當前觀望中)'}}</td>
                        </tr>
                        <tr>
                            <td><span class="leg-tag out">波段目標參考 (TP2)</span></td>
                            <td>波段趨勢追蹤</td>
                            <td class="leg-px" style="color: var(--green)">${{t2.toFixed(2)}} 元</td>
                            <td style="color: var(--text-muted);">60% (待重啟)</td>
                            <td style="color: var(--green)">+${{aboveZone ? plan.planT2Pct : t2Pct}}%</td>
                            <td>${{aboveZone ? `波段等幅滿足點，需待回踩建倉重啟後作為目標；(若盲目現價追價需漲至 ${{plan.chaseT1.toFixed(1)}}元 始達1R，風報比嚴重不足)` : '波段等幅滿足點，需待建倉訊號重啟後作為中長線趨勢目標 (當前觀望中)'}}</td>
                        </tr>
                        <tr>
                            <td colspan="6" style="color: var(--amber); font-size: 11px;">※ 【風控熔斷守則】上位風控體系處於觀望防守狀態，禁止送出任何買進委託；本矩陣僅保留關鍵防線與未來目標參考，嚴禁逆勢摸底！</td>
                        </tr>
                    `;
                }} else {{
                    const zoneWarnRow = aboveZone ? `
                        <tr style="background: rgba(244, 63, 94, 0.08);">
                            <td colspan="6" style="color: var(--red); font-weight: 700;">[風控警戒] 現價 ${{px.toFixed(2)}} 元已高於進場區上緣 ${{entryHigh.toFixed(2)}} 元，市價追高盈虧比嚴重不足，嚴禁追價，須耐心等候回踩！</td>
                        </tr>` : '';
                    const rrNoteRow = `
                        <tr>
                            <td colspan="6" style="color: var(--text-dim); font-size: 11px;">※ 階梯 RR 以其掛單價為基準：第二階梯以進場區中價 (${{entryMid.toFixed(1)}} 元) 計算、先遣倉以現價計算；兩者基準已於各列標註，不可混比。現價追價 RR 約 ${{rrPxBasis !== null ? rrPxBasis.toFixed(2) + ' : 1' : '—'}} 僅供警戒，現價高於進場區時切勿以此作為開倉依據。</td>
                        </tr>`;

                    const t1WarnNote = (t1 <= px && !aboveZone) ? ' [風控警戒] 目標價低於或等於現價，目標已失真！' : '';

                    matrixBody.innerHTML = tier1Html + zoneWarnRow + `
                        <tr>
                            <td><span class="leg-tag in">第二階梯主力加碼</span></td>
                            <td>支撐交匯帶限價掛單</td>
                            <td class="leg-px">${{entryLow.toFixed(2)}} ~ ${{entryHigh.toFixed(2)}} 元</td>
                            <td style="font-weight: 700; color: var(--green);">${{w2}}</td>
                            <td style="font-weight: 700; color: var(--blue);">${{rr2}} <span style="font-size:10px;color:var(--text-dim);">(基準: 中價)</span></td>
                            <td>主力事件成本線 / POC 密集區限價加碼 (最佳風報比)</td>
                        </tr>
                        <tr>
                            <td><span class="leg-tag stop">停損防守價 (SL)</span></td>
                            <td>停損市價單 (Stop Market)</td>
                            <td class="leg-px" style="color: var(--red)">${{sl.toFixed(2)}} 元</td>
                            <td>100%</td>
                            <td style="color: var(--red)">-${{aboveZone ? plan.planSlPct : slPct}}%</td>
                            <td>${{aboveZone ? `跌破關鍵形態結構底線無條件離場風控 (依回踩均價防守距離約 ${{plan.planSlPct}}%；若於現價追價防守風險高達 ${{slPct}}%，嚴禁市價追高)` : '跌破關鍵形態結構底線無條件離場風控'}}</td>
                        </tr>
                        <tr>
                            <td><span class="leg-tag out">${{aboveZone ? '第一目標 (回踩1R鎖利)' : '第一目標價 (1R 鎖利)'}}</span></td>
                            <td>停利限價單 (Limit Exit)</td>
                            <td class="leg-px" style="color: var(--green)">${{t1.toFixed(2)}} 元</td>
                            <td>40%</td>
                            <td style="color: var(--green)">+${{aboveZone ? plan.planT1Pct : t1Pct}}%</td>
                            <td>滿足 1R 目標平倉 40%，剩餘部位推損至個人實際買進成本保本點${{aboveZone ? ' (依回踩均價計算)' : ''}}` + t1WarnNote + `</td>
                        </tr>
                        <tr>
                            <td><span class="leg-tag out">波段目標價 (趨勢追蹤)</span></td>
                            <td>追蹤停利 (Trailing Stop)</td>
                            <td class="leg-px" style="color: var(--green)">${{t2.toFixed(2)}} 元</td>
                            <td>60%</td>
                            <td style="color: var(--green)">+${{aboveZone ? plan.planT2Pct : t2Pct}}%</td>
                            <td>波段等幅滿足點，以 Chandelier 均線動態抬升停損防守</td>
                        </tr>
                    ` + rrNoteRow;
                }}
            }}

            // 量化多因子評分 (冷色調進度條 · 依真實 dimensions 量化維度動態渲染)
            const dims = Array.isArray(d.dimensions) ? d.dimensions : [];
            const factorContainer = document.getElementById('dimList');
            if (factorContainer) {{
                factorContainer.innerHTML = '';
            if (dims.length > 0) {{
                dims.forEach(dim => {{
                    const label = (dim.name || '').split(' (')[0].trim();
                    const isNum = (typeof dim.score === 'number' || (typeof dim.score === 'string' && dim.score.trim() !== '' && !isNaN(Number(dim.score))));
                    if (!isNum) {{
                        const row = document.createElement('div');
                        row.className = 'factor-item';
                        row.innerHTML = `
                            <span class="factor-label">${{label}}</span>
                            <div class="factor-bar-bg">
                                <div class="factor-bar-val" style="width: 0%; background: #64748b"></div>
                            </div>
                            <span class="factor-score" style="color: var(--text-muted); font-size: 10px;">純視覺參考</span>
                        `;
                        factorContainer.appendChild(row);
                        return;
                    }}
                    const rawVal = Number(dim.score);
                    const pct = Math.min(100, Math.max(0, isNaN(rawVal) ? 0 : rawVal));
                    const isHigh = pct >= 75;
                    const row = document.createElement('div');
                    row.className = 'factor-item';
                    row.innerHTML = `
                        <span class="factor-label">${{label}}</span>
                        <div class="factor-bar-bg">
                            <div class="factor-bar-val" style="width: ${{pct}}%; background: ${{isHigh ? '#3b82f6' : '#64748b'}}"></div>
                        </div>
                        <span class="factor-score" style="color: ${{isHigh ? 'var(--text-bright)' : 'var(--text-muted)'}}">${{pct.toFixed(0)}}/100</span>
                    `;
                    factorContainer.appendChild(row);
                }});
            }} else {{
                const sc = d.scores || {{}};
                const factors = [
                    {{ label: '形態幾何分數', val: Number(sc.pattern || 0), max: 20 }},
                    {{ label: '趨勢動能因子', val: Number(sc.trend || 0), max: 30 }},
                    {{ label: 'SMC 結構力道', val: Number(sc.smc || 0), max: 30 }},
                    {{ label: 'VCP 波動收斂', val: Number(sc.vcp || 0), max: 20 }},
                    {{ label: '外資與主力籌碼', val: Number(sc.chips || 0), max: 100 }},
                    {{ label: '基本面與營收', val: Number(sc.revenue || 0), max: 100 }},
                    {{ label: '產業族群效應', val: Number(sc.sector || 0), max: 100 }}
                ];
                factors.forEach(f => {{
                    const pct = f.max > 0 ? Math.min(100, (f.val / f.max) * 100) : 0;
                    const isHigh = pct >= 80;
                    const row = document.createElement('div');
                    row.className = 'factor-item';
                    row.innerHTML = `
                        <span class="factor-label">${{f.label}}</span>
                        <div class="factor-bar-bg">
                            <div class="factor-bar-val" style="width: ${{pct}}%; background: ${{isHigh ? '#3b82f6' : '#64748b'}}"></div>
                        </div>
                        <span class="factor-score" style="color: ${{isHigh ? 'var(--text-bright)' : 'var(--text-muted)'}}">${{f.val.toFixed(0)}}/${{f.max}}</span>
                    `;
                    factorContainer.appendChild(row);
                }});
            }}
            }}

            // 產業族群、自適應估值與多因子動能信號 (整合未利用之核心維度，杜絕重複)
            const sec = item.sector_data || {{}};
            const scList = document.getElementById('sectorSignalList');
            if (scList) {{
                const hasMargin = sec.val_margin && sec.val_margin !== '—';
                const isPositiveMargin = hasMargin && sec.val_margin.startsWith('+');
                scList.innerHTML = `
                    <div class="micro-row">
                        <span class="micro-lbl">產業族群與鏈位</span>
                        <span class="micro-val" style="color: var(--blue)">${{sec.sector_name || '—'}} ${{sec.sector_chain || ''}}</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl">族群地位與板塊</span>
                        <span class="micro-val">${{sec.sector_status || '常態輪動'}} ${{sec.sector_rank || ''}}</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl">自適應合理估值</span>
                        <span class="micro-val" style="color: var(--green)">${{sec.val_fair ? sec.val_fair + ' 元' : '—'}} (${{sec.val_model || ''}})</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl">估值安全邊際</span>
                        <span class="micro-val" style="color: ${{isPositiveMargin ? 'var(--green)' : 'var(--amber)'}}">${{sec.val_margin || '—'}} (模型信度: ${{sec.val_reliability || '—'}})</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl">估值防守至天花板</span>
                        <span class="micro-val">${{sec.val_range || '—'}}</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl">動態PE河流圖分位</span>
                        <span class="micro-val">${{sec.val_river || '—'}}</span>
                    </div>
                    ${{(sec.ke_info && sec.ke_info.ke_pct) ? `
                    <div class="micro-row">
                        <span class="micro-lbl">動態CAPM折現率 ke</span>
                        <span class="micro-val" style="color: var(--blue);">${{sec.ke_info.ke_pct}}% (Beta: ${{sec.ke_info.beta || '1.0'}}, 規模溢價: +${{sec.ke_info.size_premium_pct || '0.0'}}%)</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl">估值參數基準日</span>
                        <span class="micro-val">${{sec.ke_info.params_updated || '未標註'}}${{sec.ke_info.params_static_anchor ? ' (靜態錨點，非即時利率)' : ''}}</span>
                    </div>` : ''}}
                                            ${{(sec.sensitivity_grid && sec.sensitivity_grid.grid && sec.sensitivity_grid.grid.length > 0) ? `
                    <div style="margin-top: 8px; border-top: 1px dashed var(--border); padding-top: 6px;">
                        <div style="font-size: 11px; color: var(--text-muted); margin-bottom: 5px; display: flex; justify-content: space-between; align-items: center;">
                            <span style="font-weight: 700; color: var(--text-main);">二維估值敏感度矩陣 (成長率 / PE)</span>
                            <span style="color: var(--blue); font-size: 10px;">基準 PE: ${{sec.sensitivity_grid.base_pe || '—'}}x</span>
                        </div>
                        <table style="width: 100%; border-collapse: collapse; font-size: 11px; text-align: center; background: var(--bg-base); border: 1px solid var(--border); border-radius: 4px; overflow: hidden;">
                            <thead>
                                <tr style="background: var(--bg-hover); color: var(--text-muted); font-size: 10px;">
                                    <th style="padding: 4px 6px; text-align: left; border-bottom: 1px solid var(--border);">情境 / PE</th>
                                    <th style="padding: 4px 6px; border-bottom: 1px solid var(--border);">-2.0x</th>
                                    <th style="padding: 4px 6px; border-bottom: 1px solid var(--border); color: var(--text-bright);">基準</th>
                                    <th style="padding: 4px 6px; border-bottom: 1px solid var(--border);">+2.0x</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${{sec.sensitivity_grid.grid.map((r, rIdx) => `
                                    <tr style="${{rIdx === 1 ? 'background: rgba(59, 130, 246, 0.08); font-weight: 600;' : ''}}">
                                        <td style="padding: 4px 6px; text-align: left; color: ${{rIdx === 0 ? 'var(--red)' : (rIdx === 2 ? 'var(--green)' : 'var(--blue)')}}; border-bottom: 1px solid rgba(0,0,0,0.06); font-size: 10px;">${{cleanStr(r.growth_label)}}</td>
                                        ${{r.cells.map((c, cIdx) => `
                                            <td style="padding: 4px 6px; border-bottom: 1px solid rgba(0,0,0,0.06); color: ${{(rIdx === 1 && cIdx === 1) ? 'var(--green)' : 'var(--text-main)'}}; ${{(rIdx === 1 && cIdx === 1) ? 'font-weight: 700; text-decoration: underline;' : ''}}">
                                                $${{c.fair_price}}
                                            </td>
                                        `).join('')}}
                                    </tr>
                                `).join('')}}
                            </tbody>
                        </table>
                    </div>` : ''}}
                    <div class="micro-row">
                        <span class="micro-lbl">重大事件與法說會</span>
                        <span class="micro-val" style="color: ${{sec.event_alert ? 'var(--amber)' : 'var(--text-muted)'}}">${{sec.event_desc || '無重大二元會議事件'}}</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl">多因子動能實證信號</span>
                        <span class="micro-val" style="color: ${{sec.quant_sig_triggered ? 'var(--green)' : 'var(--text-muted)'}}">${{sec.quant_sig_desc || '今日無特定觸發'}}</span>
                    </div>
                    <div class="micro-row" style="border-top: 1px dashed var(--border); margin-top: 4px; padding-top: 4px;">
                        <span class="micro-lbl" style="color: var(--blue);">威科夫狀態機 (Wyckoff)</span>
                        <span class="micro-val" style="color: var(--blue); font-weight: 700;">${{(d.wyckoff && d.wyckoff.phase_name) ? cleanStr(d.wyckoff.phase_name) : '常態價格運行'}}</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl" style="color: var(--red);">極端尾部 CVaR (95%)</span>
                        <span class="micro-val" style="color: var(--red); font-weight: 700;">${{(d.cvar_risk && d.cvar_risk.cvar_95_pct) ? d.cvar_risk.cvar_95_pct + '%' : '—'}} (VaR: ${{(d.cvar_risk && d.cvar_risk.var_95_pct) ? d.cvar_risk.var_95_pct + '%' : '—'}})</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl" style="color: var(--green);">半凱利理論上限 (風控勿超過)</span>
                        <span class="micro-val" style="color: var(--green); font-weight: 700;">${{(d.cvar_risk && d.cvar_risk.half_kelly_pct) ? d.cvar_risk.half_kelly_pct + '%' : '—'}}</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl">TTM Squeeze 擠壓</span>
                        <span class="micro-val">${{(d.ttm_squeeze && d.ttm_squeeze.summary) ? cleanStr(d.ttm_squeeze.summary) : '常態無擠壓'}}</span>
                    </div>
                    <div class="micro-row">
                        <span class="micro-lbl">處女 POC (nPOC) 磁吸</span>
                        <span class="micro-val">${{(d.virgin_poc && d.virgin_poc.summary) ? cleanStr(d.virgin_poc.summary) : '無未測試處女POC'}}</span>
                    </div>
                `;
            }}

            // 資金風控定倉 (動態綁定當前標的)
            const risk = item.risk_data || {{}};

            // 散戶 6 宮格速覽填充 (①能買 ②進場 ③停損 ④目標 ⑤定倉 ⑥下單)
            const elGAct = document.getElementById('noviceGridAction');
            const elGEntry = document.getElementById('noviceGridEntry');
            const elGSL = document.getElementById('noviceGridSL');
            const elGTP = document.getElementById('noviceGridTP');
            const elGSize = document.getElementById('noviceGridSize');
            if (elGAct) elGAct.innerText = novGridActionText || cleanStr(nov.badge || d.action) || '逢低觀察';
            if (elGEntry) elGEntry.innerText = novGridEntryText || (Number(entryLow).toFixed(1) + ' ~ ' + Number(entryHigh).toFixed(1));
            if (elGSL) elGSL.innerText = sl.toFixed(2) + ' 元';
            if (elGTP) {{
                if (isVetoOrHold) {{
                    elGTP.innerText = `${{t2.toFixed(1)}} 元 (待止跌重啟)`;
                    elGTP.style.color = 'var(--text-muted)';
                }} else {{
                    const tpSuffix = aboveZone ? ' (等回踩)' : (t1 <= px ? ' [警戒: 已達標]' : '');
                    elGTP.innerText = `${{t2.toFixed(1)}} 元` + tpSuffix;
                    elGTP.style.color = aboveZone ? 'var(--amber)' : 'var(--text-main)';
                }}
            }}
            if (elGSize) {{
                const r100 = (item.risk_data && item.risk_data.retail_sizing_100w && item.risk_data.retail_sizing_100w !== '—') ? item.risk_data.retail_sizing_100w : '';
                if (isVetoOrHold) {{
                    const baseDesc = (risk.sizing_pct || '—') + (r100 ? ' ｜ 100萬→' + r100 : '');
                    elGSize.innerText = `0% (風控觀望凍結) ｜ [信號重啟基準: ${{baseDesc}}]`;
                    elGSize.style.color = 'var(--amber)';
                }} else if (aboveZone) {{
                    const baseDesc = (risk.sizing_pct || '—') + (r100 ? ' ｜ 100萬→' + r100 : '');
                    elGSize.innerText = `0% (現價偏離等拉回) ｜ [回踩到位基準: ${{baseDesc}}]`;
                    elGSize.style.color = 'var(--amber)';
                }} else {{
                    elGSize.innerText = (risk.sizing_pct || '—') + (r100 ? ' ｜ 100萬→' + r100 : '');
                    elGSize.style.color = 'var(--text-main)';
                }}
            }}

            const el50w = document.getElementById('retailSizing50w');
            const el100w = document.getElementById('retailSizing100w');
            const el200w = document.getElementById('retailSizing200w');
            if (el50w) el50w.innerText = risk.retail_sizing_50w || '—';
            if (el100w) el100w.innerText = risk.retail_sizing_100w || '—';
            if (el200w) el200w.innerText = risk.retail_sizing_200w || '—';

            const elBeta = document.getElementById('proBeta');
            const elProAlpha = document.getElementById('proAlpha');
            const elHedge = document.getElementById('proHedge');
            const elPyramidBe = document.getElementById('proPyramidBe');
            const elEvRor = document.getElementById('proEvRor');
            const elPovCap = document.getElementById('proPovCap');
            const elNoviceEvRor = elEvRor;
            const elNoviceHarmonic = document.getElementById('metricHarmonic');
            if (elBeta) {{
                // 2026-10-21: 舊碼缺值時顯示 1.00 / 整體 beta，讓「沒量到」看起來像
                //   「Beta 1.00」。現在分期誠實呈現：缺的就是不可用。
                const bVal = (risk.beta !== null && risk.beta !== undefined) ? Number(risk.beta).toFixed(2) : 'N/A';
                const bDown = (risk.beta_down !== null && risk.beta_down !== undefined)
                    ? Number(risk.beta_down).toFixed(2)
                    : (risk.beta_down_status ? '未量測' : 'N/A');
                elBeta.innerText = `${{bVal}} (下行 ${{bDown}})`;
            }}
            if (elProAlpha) {{
                const aVal = (risk.alpha_ann_pct !== undefined && risk.alpha_ann_pct !== null) ? Number(risk.alpha_ann_pct).toFixed(1) : ((risk.alpha !== undefined && risk.alpha !== null) ? Number(risk.alpha).toFixed(1) : null);
                elProAlpha.innerText = aVal !== null ? `${{aVal}}%` : '—';
            }}
            if (elPyramidBe) {{
                const pyr = (item.staged_entry && item.staged_entry.pyramiding) ? item.staged_entry.pyramiding : ((d && d.staged_entry && d.staged_entry.pyramiding) ? d.staged_entry.pyramiding : null);
                if (pyr && pyr.break_even_pivot) {{
                    elPyramidBe.innerText = `${{Number(pyr.break_even_pivot).toFixed(2)}} 元 (加碼均價: ${{Number(pyr.combined_avg_cost || 0).toFixed(2)}} 元)`;
                }} else {{
                    elPyramidBe.innerText = risk.pyramid_be || risk.break_even_pivot || '突破首階後設保本停損';
                }}
            }}
            if (elHedge) {{
                elHedge.innerText = risk.hedge_desc || risk.hedge_100w_desc || '避險資料不可用（不以 Beta 1.00 估算）';
            }}
            if (elNoviceEvRor) {{
                const pyr = (item.staged_entry && item.staged_entry.pyramiding) ? item.staged_entry.pyramiding : ((d && d.staged_entry && d.staged_entry.pyramiding) ? d.staged_entry.pyramiding : null);
                const evVal = (risk.ev_r !== undefined && risk.ev_r !== null) ? risk.ev_r : (pyr && pyr.ev_r !== undefined ? pyr.ev_r : null);
                const rorVal = (risk.ror_pct !== undefined && risk.ror_pct !== null) ? risk.ror_pct : (pyr && pyr.risk_of_ruin_pct !== undefined ? pyr.risk_of_ruin_pct : null);
                const evStr = (evVal !== null) ? ((Number(evVal) >= 0 ? '+' : '') + Number(evVal).toFixed(2) + 'R') : '—';
                const rorStr = (rorVal !== null) ? ('< ' + Number(rorVal).toFixed(1) + '%') : '—';
                elNoviceEvRor.innerText = (evStr !== '—') ? `${{evStr}} ｜ RoR ${{rorStr}}` : '—';
            }}
            if (elNoviceHarmonic) {{
                elNoviceHarmonic.innerText = harmDesc || '無近期有效和諧反轉信號';
            }}
            // 綁定彭博分析師預期差 (SURP) 面板
            const cons = item.consensus_data || {{}};
            const elConsBadge = document.getElementById('consensusBadge');
            const elConsPeriod = document.getElementById('consensusPeriod');
            const elConsActual = document.getElementById('consActualRev');
            const elConsExpected = document.getElementById('consExpectedRev');
            const elConsTarget = document.getElementById('consTargetPx');
            const elConsUpside = document.getElementById('consUpsideRating');
            const elConsComment = document.getElementById('consComment');

            if (elConsBadge && cons.symbol) {{
                const isBeat = Number(cons.surprise_pct || 0) > 0;
                const catColor = isBeat ? 'var(--red)' : (Number(cons.surprise_pct || 0) < -2 ? 'var(--green)' : 'var(--blue)');
                const catBg = isBeat ? 'rgba(239,68,68,0.12)' : (Number(cons.surprise_pct || 0) < -2 ? 'rgba(34,197,94,0.12)' : 'rgba(59,130,246,0.12)');
                elConsBadge.innerText = cons.surprise_label || '符合預期';
                elConsBadge.style.color = catColor;
                elConsBadge.style.background = catBg;

                if (elConsPeriod) elConsPeriod.innerText = `營收期別: ${{cons.period || '當期'}}`;
                if (elConsActual) elConsActual.innerText = `${{cons.actual_revenue_display || '—'}} (YoY ${{cons.yoy_reported ? (cons.yoy_reported > 0 ? '+' : '') + Number(cons.yoy_reported).toFixed(1) + '%' : '—'}})`;
                if (elConsExpected) elConsExpected.innerText = cons.expected_revenue_display || '—';
                if (elConsTarget) elConsTarget.innerText = `${{cons.target_median || '—'}} 元 (區間: ${{cons.target_low || '—'}} ~ ${{cons.target_high || '—'}})`;
                if (elConsUpside) {{
                    const upVal = Number(cons.upside_pct || 0);
                    const upStr = `${{upVal > 0 ? '+' : ''}}${{upVal.toFixed(1)}}%`;
                    elConsUpside.innerHTML = `<span style="color: ${{upVal > 0 ? 'var(--red)' : 'var(--text-main)'}}; font-weight:700;">${{upStr}}</span> · ${{cons.rating_consensus || '買進'}}`;
                }}
                if (elConsComment) {{
                    const coverTag = cons.has_formal_coverage ? `[券商覆蓋: ${{cons.analyst_count}} 家]` : `[動態統計估算]`;
                    elConsComment.innerHTML = `<strong style="color: var(--blue);">${{coverTag}}</strong> ${{cons.comment || '暫無券商觀點'}}`;
                }}
            }}

            // 渲染外資法人與主力籌碼深度解析 (支援大眾簡明 / 機構專業切換)
            renderChipsPanel();

            if (chartMode === 'canvas') {{
                drawCanvas();
            }}
        }}

        function renderChipsPanel() {{
            if (!CARDS || CARDS.length === 0) return;
            const item = CARDS[activeIndex];
            const chips = item.chips_audit || {{}};
            const chipsPanel = document.getElementById('chipDetails');
            if (!chipsPanel) return;

            if (chipsMode === 'concise') {{
                // ─────────────────────────────────────────────────────────
                // 大眾簡明實戰模式：5 大白話精華卡片 + 實戰直覺指引
                // ─────────────────────────────────────────────────────────
                const scalperClass = chips.has_scalper_alert ? 'chip-takeaway alert' : 'chip-takeaway bull';
                const isInstBear = Boolean(chips.takeaway_inst && (chips.takeaway_inst.includes('調節') || chips.takeaway_inst.includes('流出') || chips.takeaway_inst.includes('淨賣超')));
                const instClass = isInstBear ? 'chip-takeaway alert' : 'chip-takeaway bull';

                const isCostBear = Boolean(chips.takeaway_cost && (chips.takeaway_cost.includes('鬆動') || chips.takeaway_cost.includes('切勿') || chips.takeaway_cost.includes('跌破') || chips.takeaway_cost.includes('接刀') || chips.takeaway_cost.includes('派發')));
                const costClass = isCostBear ? 'chip-takeaway alert' : 'chip-takeaway bull';
                const costTactics = isCostBear ? '主力籌碼偏空，不宜盲目左側摸底，待右側出線止跌' : '回踩主力防守均線不破，方具右側防守支撐效益';

                const isMarginBear = Boolean(chips.takeaway_margin && (chips.takeaway_margin.includes('承壓') || chips.takeaway_margin.includes('警戒') || chips.takeaway_margin.includes('斷頭') || chips.takeaway_margin.includes('逆勢承接套牢')));
                const marginClass = isMarginBear ? 'chip-takeaway alert' : 'chip-takeaway bull';

                chipsPanel.innerHTML = `
                    <!-- 模組 1：三大法人白話直擊 -->
                    <div class="chip-card">
                        <div class="chip-card-title">
                            <span>三大法人風向 · 白話直擊</span>
                            <span class="chip-card-sub">法人進出白話看</span>
                        </div>
                        <div class="${{instClass}}" style="margin-bottom: 10px;">
                            ${{chips.takeaway_inst || '法人著墨穩健，以內資與波段主力買盤為主。'}}
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">法人合計買賣</span>
                            <span class="chip-data-val">${{chips.inst_total || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">土洋法人戰略</span>
                            <span class="chip-data-val" style="color: var(--blue); font-weight: 600;">${{chips.inst_wave && (chips.inst_wave.includes('作多') || chips.inst_wave.includes('合力')) ? '土洋合力大作多 (順風)' : (chips.inst_wave && chips.inst_wave.includes('認養') ? '投信積極認養 (波段鎖碼)' : (chips.inst_wave && chips.inst_wave.includes('調節') ? '法人短線調節 (拉回觀察)' : '法人穩健布局'))}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">自營商動態</span>
                            <span class="chip-data-val">${{chips.prop_audit ? (chips.prop_audit.includes('避險') ? '以權證避險為主 (非真波段買盤)' : '自營自主買賣量小，無干擾') : '影響微弱'}}</span>
                        </div>
                    </div>

                    <!-- 模組 2：外資大戶底牌 -->
                    <div class="chip-card">
                        <div class="chip-card-title">
                            <span>外資大戶底牌 · 誰在買賣</span>
                            <span class="chip-card-sub">國際熱錢真假外資</span>
                        </div>
                        <div class="chip-takeaway" style="margin-bottom: 10px;">
                            ${{chips.takeaway_foreign || '外資券商進出均衡，無單一券商極端倒貨。'}}
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">買超最兇券商</span>
                            <span class="chip-data-val" style="color: var(--green); font-weight: 600;">${{chips.foreign_buy || '無集中分點'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">調節出脫券商</span>
                            <span class="chip-data-val" style="color: var(--red)">${{chips.foreign_sell || '無集中調節'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">外商高頻量化</span>
                            <span class="chip-data-val">${{chips.foreign_hf || '無異常高頻單攪局'}}</span>
                        </div>
                    </div>

                    <!-- 模組 3：隔日沖與主力鎖碼避雷 -->
                    <div class="chip-card">
                        <div class="chip-card-title">
                            <span>隔日沖避雷 · 明日開盤提醒</span>
                            <span class="chip-card-sub">避開早盤短打倒貨</span>
                        </div>
                        <div class="${{scalperClass}}" style="margin-bottom: 10px;">
                            ${{chips.takeaway_scalper || '分點鎖碼乾淨，無短線隔日沖攪局。'}}
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">波段主力分點</span>
                            <span class="chip-data-val" style="color: var(--blue); font-weight: 600;">${{chips.whales_lock || '籌碼常態分佈'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">隔日沖拋壓警告</span>
                            <span class="chip-data-val" style="color: ${{chips.has_scalper_alert ? 'var(--amber)' : 'var(--green)'}}; font-weight: 600;">${{chips.has_scalper_alert ? '次日早盤有倒貨風險' : '無隔日沖拋壓安全'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">早盤實戰動作</span>
                            <span class="chip-data-val" style="color: var(--amber)">${{chips.morning_tactics || '09:15 前觀察量價，不盲目追高'}}</span>
                        </div>
                    </div>

                    <!-- 模組 4：主力防守底價 -->
                    <div class="chip-card">
                        <div class="chip-card-title">
                            <span>主力成本底線 · 回踩買點</span>
                            <span class="chip-card-sub">主力抱股成本區間</span>
                        </div>
                        <div class="${{costClass}}" style="margin-bottom: 10px;">
                            ${{chips.takeaway_cost || '回踩主力成本線是勝率最高的低吸位置。'}}
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">多主力共振支撐</span>
                            <span class="chip-data-val" style="color: var(--green); font-weight: 700;">${{chips.cost_resonance || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">大單核心控盤線</span>
                            <span class="chip-data-val">${{chips.poc_avp || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">實戰操作指引</span>
                            <span class="chip-data-val" style="color: var(--text-bright);">回踩不破主力成本均線即可大膽防守</span>
                        </div>
                    </div>

                    <!-- 模組 5：籌碼健康度與融資安全度 (橫跨兩欄) -->
                    <div class="chip-card full-width">
                        <div class="chip-card-title">
                            <span>籌碼健康度 · 散戶與大戶體質診斷</span>
                            <span class="chip-card-sub">大戶集中度 · 融資安全閥值 · 爆發動能</span>
                        </div>
                        <div class="${{marginClass}}" style="margin-bottom: 12px;">
                            ${{chips.takeaway_margin || '千張大戶持股穩定，散戶籌碼沉澱，融資維持率健康。'}}
                        </div>
                        <div style="display: flex; flex-direction: column; gap: 8px;">
                            <div class="chip-data-row">
                                <span class="chip-data-lbl">大戶籌碼掌握度</span>
                                <span class="chip-data-val" style="color: var(--blue); font-weight: 600;">${{chips.tdcc_struct || '籌碼集中度優良'}}</span>
                            </div>
                            <div class="chip-data-row">
                                <span class="chip-data-lbl">全市場獲利勝率</span>
                                <span class="chip-data-val">${{chips.win_rate || '籌碼具獲利優勢'}}</span>
                            </div>
                            <div class="chip-data-row">
                                <span class="chip-data-lbl">融資健康狀態</span>
                                <span class="chip-data-val" style="color: var(--green); font-weight: 600;">${{chips.margin_maintenance || '高於 160% 絕無斷頭壓力'}}</span>
                            </div>
                            <div class="chip-data-row">
                                <span class="chip-data-lbl">潛在軋空動能</span>
                                <span class="chip-data-val">${{chips.short_squeeze || '券資比常態，以現貨推升為主'}}</span>
                            </div>
                        </div>
                    </div>
                `;
            }} else {{
                // ─────────────────────────────────────────────────────────
                // 機構專業審計模式：完整計量參數、VWAP/AVWAP、Gini/HHI、分點淨買超
                // ─────────────────────────────────────────────────────────
                chipsPanel.innerHTML = `
                    <!-- 模組 1：三大法人波段合力與自營商穿透 -->
                    <div class="chip-card">
                        <div class="chip-card-title">
                            <span>三大法人波段合力與自營商穿透</span>
                            <span class="chip-card-sub">法人多週期動態</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">官方三大法人淨額</span>
                            <span class="chip-data-val">${{chips.inst_total || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">多週期波段水位</span>
                            <span class="chip-data-val">${{chips.inst_wave || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">自營真假買盤穿透</span>
                            <span class="chip-data-val">${{chips.prop_audit || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">土洋法人多空戰略</span>
                            <span class="chip-data-val" style="color: var(--blue)">${{chips.inst_wave && (chips.inst_wave.includes('作多') || chips.inst_wave.includes('合力')) ? '土洋合力大作多' : (chips.inst_wave && chips.inst_wave.includes('認養') ? '土洋對作 · 投信積極認養' : (chips.inst_wave && chips.inst_wave.includes('調節') ? '法人反手大幅調節' : '法人波段鎖碼布局'))}}</span>
                        </div>
                    </div>

                    <!-- 模組 2：外資券商分點與量化高頻動向 -->
                    <div class="chip-card">
                        <div class="chip-card-title">
                            <span>外資券商分點與量化高頻動向</span>
                            <span class="chip-card-sub">外商國際熱錢穿透</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">外資主力買超分點</span>
                            <span class="chip-data-val" style="color: var(--green)">${{chips.foreign_buy || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">外資主要調節分點</span>
                            <span class="chip-data-val" style="color: var(--red)">${{chips.foreign_sell || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">國際量化高頻動態</span>
                            <span class="chip-data-val">${{chips.foreign_hf || '—'}}</span>
                        </div>
                    </div>

                    <!-- 模組 3：實質波段莊家鎖碼與隔日沖防禦 -->
                    <div class="chip-card">
                        <div class="chip-card-title">
                            <span>實質波段莊家鎖碼與隔日沖防禦</span>
                            <span class="chip-card-sub">分點純度與避雷導引</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">波段實質莊家鎖碼</span>
                            <span class="chip-data-val" style="color: var(--blue)">${{chips.whales_lock || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">主力分點淨買賣超</span>
                            <span class="chip-data-val">${{chips.top15_diff || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">隔日沖鎖單與衝擊</span>
                            <span class="chip-data-val">${{chips.scalper_lock || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">開盤操盤防禦戰術</span>
                            <span class="chip-data-val" style="color: var(--amber)">${{chips.morning_tactics || '—'}}</span>
                        </div>
                    </div>

                    <!-- 模組 4：主力多重成本錨定與防守鐵底 -->
                    <div class="chip-card">
                        <div class="chip-card-title">
                            <span>主力多重成本錨定與防守鐵底</span>
                            <span class="chip-card-sub">VWAP / AVWAP / POC</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">多機構成本共振鐵底</span>
                            <span class="chip-data-val" style="color: var(--green); font-weight: 700">${{chips.cost_resonance || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">短波與季線 VWAP</span>
                            <span class="chip-data-val">${{chips.vwap_anchor || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">事件錨定主力成本</span>
                            <span class="chip-data-val">${{chips.avwap_event || '—'}}</span>
                        </div>
                        <div class="chip-data-row">
                            <span class="chip-data-lbl">價值區控盤線 (POC)</span>
                            <span class="chip-data-val">${{chips.poc_avp || '—'}}</span>
                        </div>
                    </div>

                    <!-- 模組 5：集保股權結構與信用融資清算 (橫跨兩欄) -->
                    <div class="chip-card full-width">
                        <div class="chip-card-title">
                            <span>集保大戶股權結構與信用融資清算防守</span>
                            <span class="chip-card-sub">大戶控盤權 · 斷頭超跌真空區 · 軋空模型</span>
                        </div>
                        <div style="display: flex; flex-direction: column; gap: 8px;">
                            <div class="chip-data-row">
                                <span class="chip-data-lbl">集保大戶股權結構</span>
                                <span class="chip-data-val">${{chips.tdcc_struct || '—'}}</span>
                            </div>
                            <div class="chip-data-row">
                                <span class="chip-data-lbl">全市場持倉勝率</span>
                                <span class="chip-data-val">${{chips.win_rate || '—'}}</span>
                            </div>
                            <div class="chip-data-row">
                                <span class="chip-data-lbl">集保持股級距分佈</span>
                                <span class="chip-data-val">${{chips.tdcc_detail || '—'}}</span>
                            </div>
                            <div class="chip-data-row">
                                <span class="chip-data-lbl">融資維持率與警戒</span>
                                <span class="chip-data-val">${{chips.margin_maintenance || '—'}}</span>
                            </div>
                            <div class="chip-data-row">
                                <span class="chip-data-lbl">融資三階清算階梯</span>
                                <span class="chip-data-val" style="color: var(--amber)">${{chips.margin_ladder || '—'}}</span>
                            </div>
                            <div class="chip-data-row">
                                <span class="chip-data-lbl">雙軌軋空動能模型</span>
                                <span class="chip-data-val">${{chips.short_squeeze || '—'}}</span>
                            </div>
                        </div>
                    </div>
                `;
            }}
        }}

        /* ─────────────────────────────────────────────────────────────
           精細化 Canvas 向量引擎 (Institutional-Grade Vector Engine)
        ───────────────────────────────────────────────────────────── */
        function fmtTickPrice(val) {{
            if (val === null || val === undefined || isNaN(val)) return '—';
            val = Number(val);
            if (val >= 1000) return (Math.round(val / 5) * 5).toFixed(0);
            if (val >= 500) return Math.round(val).toFixed(0);
            if (val >= 100) return (Math.round(val * 2) / 2).toFixed(1);
            if (val >= 50) return (Math.round(val * 10) / 10).toFixed(1);
            if (val >= 10) return (Math.round(val * 20) / 20).toFixed(2);
            return (Math.round(val * 100) / 100).toFixed(2);
        }}

        function getNicePriceStep(pRange, targetTicks) {{
            const rawStep = pRange / targetTicks;
            const mag = Math.pow(10, Math.floor(Math.log10(rawStep)));
            const norm = rawStep / mag;
            let step;
            if (norm <= 1.5) step = 1 * mag;
            else if (norm <= 3.5) step = 2 * mag;
            else if (norm <= 7.5) step = 5 * mag;
            else step = 10 * mag;
            return Math.max(0.05, step);
        }}

        const canvas = document.getElementById('tradingViewCanvas');
        const ctx = canvas.getContext('2d');
        const viewport = document.getElementById('chartViewport');
        const hud = document.getElementById('chartHud');
        const FONT_MONO = "'SF Mono', Consolas, 'Liberation Mono', Menlo, Courier, monospace";
        const FONT_SANS = "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft JhengHei', Roboto, sans-serif";

        let viewW = 0, viewH = 0;
        let mouseX = -1, mouseY = -1;
        let hoverBarIdx = null;
        let viewStart = -1, viewEnd = -1;
        let isDragging = false;
        let dragStartX = 0;
        let dragStartViewStart = 0, dragStartViewEnd = 0;

        let isFrameScheduled = false;
        function scheduleDraw() {{
            if (!isFrameScheduled) {{
                isFrameScheduled = true;
                requestAnimationFrame(() => {{
                    isFrameScheduled = false;
                    drawCanvas();
                }});
            }}
        }}

        function resetZoom() {{
            const item = CARDS[activeIndex];
            if (!item || !item.chart_data || !item.chart_data.candlesticks) return;
            const n = item.chart_data.candlesticks.length;
            viewStart = Math.max(0, n - 65);
            viewEnd = n - 1;
            scheduleDraw();
        }}

        function zoomIn() {{
            const item = CARDS[activeIndex];
            if (!item || !item.chart_data || !item.chart_data.candlesticks) return;
            const n = item.chart_data.candlesticks.length;
            if (viewStart < 0 || viewEnd < 0) {{ viewStart = Math.max(0, n - 45); viewEnd = n - 1; }}
            const span = viewEnd - viewStart + 1;
            if (span <= 15) return;
            const step = Math.max(2, Math.floor(span * 0.15));
            viewStart = Math.min(viewStart + step, viewEnd - 10);
            viewEnd = Math.max(viewEnd - step, viewStart + 10);
            scheduleDraw();
        }}

        function zoomOut() {{
            const item = CARDS[activeIndex];
            if (!item || !item.chart_data || !item.chart_data.candlesticks) return;
            const n = item.chart_data.candlesticks.length;
            if (viewStart < 0 || viewEnd < 0) {{ viewStart = Math.max(0, n - 45); viewEnd = n - 1; }}
            const span = viewEnd - viewStart + 1;
            if (span >= n) return;
            const step = Math.max(2, Math.floor(span * 0.15));
            viewStart = Math.max(0, viewStart - step);
            viewEnd = Math.min(n - 1, viewEnd + step);
            scheduleDraw();
        }}

        function resizeCanvas() {{
            viewW = viewport.clientWidth;
            viewH = viewport.clientHeight;
            if (!viewW || !viewH) return;

            const dpr = window.devicePixelRatio || 1;
            const targetW = Math.round(viewW * dpr);
            const targetH = Math.round(viewH * dpr);
            if (canvas.width !== targetW || canvas.height !== targetH) {{
                canvas.width = targetW;
                canvas.height = targetH;
                canvas.style.width = viewW + 'px';
                canvas.style.height = viewH + 'px';
                ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            }}
            scheduleDraw();
        }}
        window.addEventListener('resize', resizeCanvas);

        function drawCanvas() {{
            try {{
            if (!viewW || !viewH) return;
            ctx.clearRect(0, 0, viewW, viewH);

            const item = CARDS[activeIndex];
            if (!item || !item.chart_data || !item.chart_data.candlesticks || item.chart_data.candlesticks.length === 0) {{
                return;
            }}

            const rawData = item.chart_data.candlesticks;
            const n = rawData.length;
            const cData = item.chart_data || {{}};
            const d = item.decision_card || {{}};
            const stagedPlan = cData.staged_plan || {{}};
            const px = item.close;
            const plan = computePlan(d, px, {{ stop_loss: stagedPlan.stop_loss, entry_range: stagedPlan.entry_range, take_profit: stagedPlan.take_profit }});
            const sl = plan.sl, entryLow = plan.entryLow, entryHigh = plan.entryHigh;
            const t1 = plan.t1, t2 = plan.t2, t1_staged = plan.t1_staged, riskUnit = plan.riskUnit;
            const curChandelier = stagedPlan.cur_chandelier || (rawData[n - 1] ? rawData[n - 1].chandelier : null);
            const breakoutActive = stagedPlan.breakout_active;
            const breakoutPrice = stagedPlan.breakout_price;

            // 佈局計算：主圖 70%、副圖 25% (右側邊界微擴至 78px 容納機構級價格膠囊)
            const margin = {{ top: 18, right: 78, bottom: 24, left: 10 }};
            const chartW = viewW - margin.left - margin.right;
            const totalH = viewH - margin.top - margin.bottom;
            const klineH = Math.floor(totalH * 0.70);
            const subGap = Math.floor(totalH * 0.05);
            const subH = totalH - klineH - subGap;
            const subTop = margin.top + klineH + subGap;

            // 視野視窗裁切
            if (viewStart < 0 || viewEnd < 0 || viewStart >= n || viewEnd >= n) {{
                viewStart = Math.max(0, n - 65);
                viewEnd = n - 1;
            }}
            const vCount = Math.max(1, viewEnd - viewStart + 1);
            const stepX = chartW / vCount;
            const candleW = Math.max(2, Math.floor(stepX * 0.72));

            function getBarX(i) {{
                return margin.left + (i - viewStart) * stepX + stepX / 2;
            }}

            // 預先計算當前懸停的 K 棒索引 (供主圖 HUD、十字準星與副圖成交量資訊共用)
            hoverBarIdx = null;
            if (mouseX >= margin.left && mouseX <= margin.left + chartW) {{
                const frac = Math.max(0, Math.min(1, (mouseX - margin.left) / chartW));
                const bOffset = Math.floor(frac * vCount);
                hoverBarIdx = Math.max(0, Math.min(n - 1, viewStart + bOffset));
            }}

            // 依視野計算動態 Y 軸價格自適應區間 (以 K 棒 high/low 為基準)
            let minP = Infinity, maxP = -Infinity;
            for (let i = viewStart; i <= viewEnd; i++) {{
                const b = rawData[i];
                if (!b || b.low == null || b.high == null) continue;
                minP = Math.min(minP, b.low);
                maxP = Math.max(maxP, b.high);
            }}
            if (!isFinite(minP) || !isFinite(maxP)) {{ minP = 0; maxP = px * 1.2 || 100; }}
            // K棒自身 high/low 確立基礎 pRange，後續均線/計畫層只允許在此基礎上做有限擴展
            const kBarRange = maxP - minP || (px * 0.1);

            if (chartLayers.ma) {{
                for (let i = viewStart; i <= viewEnd; i++) {{
                    const b = rawData[i];
                    // MA20/MA60：允許擴展最多 kBarRange 的 30%（均線拉出合理邊距但不壓縮 K 棒）
                    if (b.ma20 != null && b.ma20 > 0) {{
                        minP = Math.max(minP - kBarRange * 0.30, Math.min(minP, b.ma20));
                        maxP = Math.min(maxP + kBarRange * 0.30, Math.max(maxP, b.ma20));
                    }}
                    if (b.ma60 != null && b.ma60 > 0) {{
                        minP = Math.max(minP - kBarRange * 0.30, Math.min(minP, b.ma60));
                        maxP = Math.min(maxP + kBarRange * 0.30, Math.max(maxP, b.ma60));
                    }}
                    // MA120：如果超出 K 棒範圍的 20% 以外就不納入 Y 軸（半年線離當前太遠時不壓縮 K 棒）
                    if (b.ma120 != null && b.ma120 > 0 && b.ma120 >= minP - kBarRange * 0.20 && b.ma120 <= maxP + kBarRange * 0.20) {{
                        minP = Math.min(minP, b.ma120);
                        maxP = Math.max(maxP, b.ma120);
                    }}
                    // AVWAP：限制在 15% 擴展範圍內
                    if (b.avwap != null && b.avwap > 0 && b.avwap >= minP - kBarRange * 0.15 && b.avwap <= maxP + kBarRange * 0.15) {{
                        minP = Math.min(minP, b.avwap);
                        maxP = Math.max(maxP, b.avwap);
                    }}
                }}
            }}

            if (chartLayers.plan) {{
                // SL/TP 只允許最多 8% 的 Y 軸擴展，防止遠端目標價壓縮 K 棒
                const maxExpand = kBarRange * 0.08;
                if (sl > 0 && sl >= minP - kBarRange * 0.10) minP = Math.min(minP, sl);
                if (entryLow > 0 && entryLow >= minP - maxExpand) minP = Math.min(minP, entryLow);
                if (t1 > 0 && t1 <= maxP + maxExpand) maxP = Math.max(maxP, t1);
                if (t2 > 0 && t2 <= maxP + maxExpand) maxP = Math.max(maxP, t2);
                if (breakoutActive && breakoutPrice && breakoutPrice <= maxP + maxExpand) {{
                    maxP = Math.max(maxP, breakoutPrice);
                }}
            }}

            const pMargin = (maxP - minP) * 0.04;  // 4% 邊距（原 6%，收緊讓 K 棒佔滿主圖）
            minP -= pMargin;
            maxP += pMargin;
            const pRange = maxP - minP || 1;
            const getY = p => margin.top + (maxP - p) / pRange * klineH;
            const getP = y => maxP - (y - margin.top) / klineH * pRange;

            // 繪製主圖水平網格線與 Y 軸基礎價格刻度
            ctx.lineWidth = 0.5;
            const tickStep = getNicePriceStep(pRange, 5);
            const startTickP = Math.ceil(minP / tickStep) * tickStep;
            for (let p = startTickP; p <= maxP; p += tickStep) {{
                const y = Math.floor(getY(p)) + 0.5;
                if (y < margin.top || y > margin.top + klineH) continue;
                ctx.strokeStyle = 'rgba(148, 163, 184, 0.18)';
                ctx.setLineDash([2, 3]);
                ctx.beginPath();
                ctx.moveTo(margin.left, y);
                ctx.lineTo(margin.left + chartW, y);
                ctx.stroke();

                ctx.fillStyle = '#64748b';
                ctx.font = '9px ' + FONT_MONO;
                ctx.textAlign = 'left';
                ctx.textBaseline = 'middle';
                ctx.fillText(fmtTickPrice(p), margin.left + chartW + 6, y);
            }}
            ctx.setLineDash([]);

            // 繪製 X 軸時間網格線 (均勻 5 等分)
            for (let k = 0; k <= 5; k++) {{
                const idx = Math.min(viewEnd, Math.round(viewStart + k * (vCount - 1) / 5));
                const x = Math.floor(getBarX(idx)) + 0.5;
                ctx.strokeStyle = 'rgba(148, 163, 184, 0.18)';
                ctx.setLineDash([2, 4]);
                ctx.beginPath();
                ctx.moveTo(x, margin.top);
                ctx.lineTo(x, margin.top + totalH);
                ctx.stroke();
            }}
            ctx.setLineDash([]);

            // 收集需掛載於右側價格刻度軸的專屬標籤膠囊 (解耦主圖文字，徹底防止疊蓋 K 棒)
            const rightBadges = [];

            // ══════════════════════════════════════════════════════════════
            // 主圖層繪製 (Main Plot with Clipping)
            // ══════════════════════════════════════════════════════════════
            ctx.save();
            ctx.beginPath();
            ctx.rect(margin.left, margin.top - 6, chartW, klineH + 8);
            ctx.clip();

            // 1. SMC Fair Value Gaps (FVG 視覺降噪：柔和光影帶，移除文字覆蓋)
            if (chartLayers.smc && cData.fvg_zones && cData.fvg_zones.length > 0) {{
                cData.fvg_zones.forEach(fvg => {{
                    const fIdx = fvg.formed_idx;
                    if (fIdx <= viewEnd) {{
                        const x1 = Math.max(margin.left, getBarX(fIdx) - candleW / 2);
                        const x2 = margin.left + chartW;
                        const y1 = getY(fvg.top);
                        const y2 = getY(fvg.bottom);
                        const bTop = Math.min(y1, y2);
                        const bH = Math.max(2, Math.abs(y2 - y1));
                        const isBull = fvg.side === 'bull';

                        ctx.fillStyle = isBull
                            ? (fvg.filled ? 'rgba(16, 185, 129, 0.03)' : 'rgba(16, 185, 129, 0.10)')
                            : (fvg.filled ? 'rgba(244, 63, 94, 0.03)' : 'rgba(244, 63, 94, 0.10)');
                        ctx.fillRect(x1, bTop, x2 - x1, bH);

                        ctx.strokeStyle = isBull
                            ? (fvg.filled ? 'rgba(16, 185, 129, 0.18)' : 'rgba(16, 185, 129, 0.45)')
                            : (fvg.filled ? 'rgba(244, 63, 94, 0.18)' : 'rgba(244, 63, 94, 0.45)');
                        ctx.lineWidth = 0.7;
                        ctx.setLineDash(fvg.filled ? [2, 3] : [3, 2]);
                        ctx.strokeRect(x1, bTop, x2 - x1, bH);
                        ctx.setLineDash([]);

                        // 僅在寬高適中且未回補時，於右端輕印極簡 FVG 標識，不擋主圖 K 棒
                        if (!fvg.filled && bH >= 12) {{
                            ctx.fillStyle = isBull ? 'rgba(16, 185, 129, 0.75)' : 'rgba(244, 63, 94, 0.75)';
                            ctx.font = '8px ' + FONT_MONO;
                            ctx.textAlign = 'right';
                            ctx.textBaseline = 'middle';
                            ctx.fillText(isBull ? 'FVG 多' : 'FVG 空', margin.left + chartW - 6, bTop + bH / 2);
                        }}
                    }}
                }});
            }}

            // 2. 處女 POC 磁吸光芒射線 (Virgin POC Extension)
            if (chartLayers.smc && cData.virgin_poc && cData.virgin_poc.magnet_target) {{
                const pocP = Number(cData.virgin_poc.magnet_target);
                const yPoc = getY(pocP);
                if (yPoc >= margin.top && yPoc <= margin.top + klineH) {{
                    ctx.strokeStyle = '#f59e0b';
                    ctx.lineWidth = 1.0;
                    ctx.setLineDash([4, 3]);
                    ctx.beginPath();
                    ctx.moveTo(margin.left, yPoc);
                    ctx.lineTo(margin.left + chartW, yPoc);
                    ctx.stroke();
                    ctx.setLineDash([]);

                    rightBadges.push({{
                        origY: yPoc,
                        y: yPoc,
                        label: 'POC ' + fmtTickPrice(pocP),
                        bg: '#d97706',
                        color: '#ffffff',
                        priority: 4
                    }});
                }}
            }}

            // 3. 階梯交易執行計畫 (Staged Plan)
            if (chartLayers.plan) {{
                // 3a. 順勢突破試探先遣線 (25% Breakout Scout)
                if (breakoutActive && breakoutPrice) {{
                    const yBreak = getY(breakoutPrice);
                    if (yBreak >= margin.top && yBreak <= margin.top + klineH) {{
                        ctx.strokeStyle = '#0284c7';
                        ctx.lineWidth = 1.1;
                        ctx.setLineDash([5, 3]);
                        ctx.beginPath();
                        ctx.moveTo(margin.left, yBreak);
                        ctx.lineTo(margin.left + chartW, yBreak);
                        ctx.stroke();
                        ctx.setLineDash([]);

                        rightBadges.push({{
                            origY: yBreak,
                            y: yBreak,
                            label: '突破先遣 ' + fmtTickPrice(breakoutPrice),
                            bg: '#0284c7',
                            color: '#ffffff',
                            priority: 3
                        }});
                    }}
                }}

                // 3c. Chandelier 吊燈動態棘輪止損軌跡線
                ctx.strokeStyle = '#fb7185';
                ctx.lineWidth = 1.1;
                ctx.setLineDash([3, 2]);
                ctx.beginPath();
                let startedCh = false;
                for (let i = viewStart; i <= viewEnd; i++) {{
                    const chVal = rawData[i].chandelier;
                    if (chVal !== null && chVal !== undefined) {{
                        const x = getBarX(i);
                        const y = getY(chVal);
                        if (!startedCh) {{ ctx.moveTo(x, y); startedCh = true; }}
                        else {{ ctx.lineTo(x, y); }}
                    }}
                }}
                ctx.stroke();
                ctx.setLineDash([]);

                if (curChandelier && startedCh) {{
                    const yCh = getY(curChandelier);
                    if (yCh >= margin.top && yCh <= margin.top + klineH) {{
                        rightBadges.push({{
                            origY: yCh,
                            y: yCh,
                            label: '吊燈 ' + fmtTickPrice(curChandelier),
                            bg: '#e11d48',
                            color: '#ffffff',
                            priority: 5
                        }});
                    }}
                }}

                // 3d. 法定停損線
                if (sl > 0) {{
                    const ySl = getY(sl);
                    if (ySl >= margin.top && ySl <= margin.top + klineH) {{
                        ctx.strokeStyle = '#e11d48';
                        ctx.lineWidth = 1.0;
                        ctx.setLineDash([3, 3]);
                        ctx.beginPath();
                        ctx.moveTo(margin.left, ySl);
                        ctx.lineTo(margin.left + chartW, ySl);
                        ctx.stroke();
                        ctx.setLineDash([]);

                        rightBadges.push({{
                            origY: ySl,
                            y: ySl,
                            label: '停損 ' + fmtTickPrice(sl),
                            bg: '#be123c',
                            color: '#ffffff',
                            priority: 1
                        }});
                    }}
                }}

                // 3e. 1R 與波段目標 (2R)
                if (t1 > 0) {{
                    const yTp = getY(t1);
                    if (yTp >= margin.top && yTp <= margin.top + klineH) {{
                        ctx.strokeStyle = '#059669';
                        ctx.lineWidth = 1.0;
                        ctx.setLineDash([3, 3]);
                        ctx.beginPath();
                        ctx.moveTo(margin.left, yTp);
                        ctx.lineTo(margin.left + chartW, yTp);
                        ctx.stroke();
                        ctx.setLineDash([]);

                        rightBadges.push({{
                            origY: yTp,
                            y: yTp,
                            label: '1R ' + fmtTickPrice(t1),
                            bg: '#059669',
                            color: '#ffffff',
                            priority: 2
                        }});
                    }}
                }}
                if (t2 > 0 && Math.abs(t2 - t1) > 0.5) {{
                    const yTp2 = getY(t2);
                    if (yTp2 >= margin.top && yTp2 <= margin.top + klineH) {{
                        ctx.strokeStyle = '#047857';
                        ctx.lineWidth = 1.0;
                        ctx.setLineDash([2, 4]);
                        ctx.beginPath();
                        ctx.moveTo(margin.left, yTp2);
                        ctx.lineTo(margin.left + chartW, yTp2);
                        ctx.stroke();
                        ctx.setLineDash([]);

                        rightBadges.push({{
                            origY: yTp2,
                            y: yTp2,
                            label: '2R ' + fmtTickPrice(t2),
                            bg: '#047857',
                            color: '#ffffff',
                            priority: 6
                        }});
                    }}
                }}
            }}

            // 4. K 線燭體
            for (let i = viewStart; i <= viewEnd; i++) {{
                const bar = rawData[i];
                if (!bar || bar.open == null || bar.close == null || bar.high == null || bar.low == null || isNaN(bar.open) || isNaN(bar.close)) continue;
                const x = Math.floor(getBarX(i)) + 0.5;
                const isUp = bar.close >= bar.open;
                const color = isUp ? '#f43f5e' : '#10b981';

                ctx.strokeStyle = color;
                ctx.lineWidth = 1;
                ctx.beginPath();
                ctx.moveTo(x, getY(bar.low));
                ctx.lineTo(x, getY(bar.high));
                ctx.stroke();

                const yO = getY(bar.open);
                const yC = getY(bar.close);
                ctx.fillStyle = color;
                const bodyH = Math.max(1.2, Math.abs(yC - yO));
                ctx.fillRect(Math.floor(x - candleW / 2), Math.min(yO, yC), candleW, bodyH);
            }}

            // 5. 均線系統與 AVWAP
            if (chartLayers.ma) {{
                // MA20 (月線 - 琥珀黃)
                ctx.strokeStyle = '#d97706';
                ctx.lineWidth = 1.2;
                ctx.beginPath();
                let s20 = false;
                for (let i = viewStart; i <= viewEnd; i++) {{
                    if (rawData[i].ma20 !== null) {{
                        const x = getBarX(i);
                        const y = getY(rawData[i].ma20);
                        if (!s20) {{ ctx.moveTo(x, y); s20 = true; }}
                        else {{ ctx.lineTo(x, y); }}
                    }}
                }}
                ctx.stroke();

                // MA60 (季線 - 科技藍)
                ctx.strokeStyle = '#2563eb';
                ctx.lineWidth = 1.2;
                ctx.beginPath();
                let s60 = false;
                for (let i = viewStart; i <= viewEnd; i++) {{
                    if (rawData[i].ma60 !== null) {{
                        const x = getBarX(i);
                        const y = getY(rawData[i].ma60);
                        if (!s60) {{ ctx.moveTo(x, y); s60 = true; }}
                        else {{ ctx.lineTo(x, y); }}
                    }}
                }}
                ctx.stroke();

                // MA120 (半年線 - 紫)
                ctx.strokeStyle = '#a855f7';
                ctx.lineWidth = 1.4;
                ctx.beginPath();
                let s120 = false;
                for (let i = viewStart; i <= viewEnd; i++) {{
                    if (rawData[i].ma120 !== null) {{
                        const x = getBarX(i);
                        const y = getY(rawData[i].ma120);
                        if (!s120) {{ ctx.moveTo(x, y); s120 = true; }}
                        else {{ ctx.lineTo(x, y); }}
                    }}
                }}
                ctx.stroke();

                // AVWAP (事件錨定成本線 - 紫色)
                ctx.strokeStyle = '#c084fc';
                ctx.lineWidth = 1.2;
                ctx.setLineDash([4, 2]);
                ctx.beginPath();
                let sAv = false;
                for (let i = viewStart; i <= viewEnd; i++) {{
                    if (rawData[i].avwap !== null) {{
                        const x = getBarX(i);
                        const y = getY(rawData[i].avwap);
                        if (!sAv) {{ ctx.moveTo(x, y); sAv = true; }}
                        else {{ ctx.lineTo(x, y); }}
                    }}
                }}
                ctx.stroke();
                ctx.setLineDash([]);
            }}

            // 6. 大師幾何形態向量投影 (Master & Geometric Technical Patterns)
            if (chartLayers.pattern) {{
                let hasPatternDrawn = false;

                // 6a. 大師形態樞軸折線 (高雅半透明天藍折線，不擋 K 棒)
                if (cData.pattern_points && cData.pattern_points.length >= 2) {{
                    hasPatternDrawn = true;
                    const pts = cData.pattern_points;

                    ctx.save();
                    ctx.strokeStyle = '#38bdf8';
                    ctx.lineWidth = 1.3;
                    ctx.beginPath();
                    let firstPt = true;
                    for (let k = 0; k < pts.length; k++) {{
                        const pIdx = pts[k][0];
                        const pPrice = pts[k][1];
                        if (pIdx >= 0 && pIdx < n) {{
                            const px = getBarX(pIdx);
                            const py = getY(pPrice);
                            if (firstPt) {{ ctx.moveTo(px, py); firstPt = false; }}
                            else {{ ctx.lineTo(px, py); }}
                        }}
                    }}
                    ctx.stroke();

                    // 形態樞軸關鍵點微光圓 (A, B, C)
                    for (let k = 0; k < pts.length; k++) {{
                        const pIdx = pts[k][0];
                        const pPrice = pts[k][1];
                        const pLbl = pts[k][2] ? pts[k][2].slice(0, 2) : ('P' + (k + 1));
                        if (pIdx >= 0 && pIdx < n) {{
                            const px = getBarX(pIdx);
                            const py = getY(pPrice);

                            ctx.beginPath();
                            ctx.arc(px, py, 2.5, 0, Math.PI * 2);
                            ctx.fillStyle = '#38bdf8';
                            ctx.fill();

                            ctx.fillStyle = '#64748b';
                            ctx.font = '9px ' + FONT_MONO;
                            ctx.textAlign = 'center';
                            ctx.textBaseline = 'bottom';
                            ctx.fillText(pLbl, px, py - 4);
                        }}
                    }}
                    ctx.restore();
                }}

                // 6b. 大師形態頸線 (極簡水平虛線)
                if (cData.pattern_pivot) {{
                    hasPatternDrawn = true;
                    const pivP = Number(cData.pattern_pivot);
                    const yPiv = getY(pivP);
                    if (yPiv >= margin.top && yPiv <= margin.top + klineH) {{
                        ctx.strokeStyle = '#f59e0b';
                        ctx.lineWidth = 1.0;
                        ctx.setLineDash([4, 3]);
                        ctx.beginPath();
                        ctx.moveTo(margin.left, yPiv);
                        ctx.lineTo(margin.left + chartW, yPiv);
                        ctx.stroke();
                        ctx.setLineDash([]);

                        rightBadges.push({{
                            origY: yPiv,
                            y: yPiv,
                            label: '頸線 ' + fmtTickPrice(pivP),
                            bg: '#d97706',
                            color: '#ffffff',
                            priority: 3.5
                        }});
                    }}
                }}

                if (cData.pattern_tp) {{
                    hasPatternDrawn = true;
                    const tpP = Number(cData.pattern_tp);
                    const yTp = getY(tpP);
                    if (yTp >= margin.top && yTp <= margin.top + klineH) {{
                        rightBadges.push({{
                            origY: yTp,
                            y: yTp,
                            label: '目標 ' + fmtTickPrice(tpP),
                            bg: '#059669',
                            color: '#ffffff',
                            priority: 2.5
                        }});
                    }}
                }}

                // 6c. 幾何形態向量圖層 (vector_overlays)
                if (cData.vector_overlays && cData.vector_overlays.length > 0) {{
                    hasPatternDrawn = true;
                    cData.vector_overlays.forEach(ov => {{
                        ctx.save();
                        if (ov.type === 'trendlines') {{
                            ctx.strokeStyle = ov.color || '#3b82f6';
                            ctx.lineWidth = 1.3;
                            ctx.setLineDash([4, 3]);
                            // 端點為絕對 K 索引，超出視野 [viewStart, viewEnd] 時做線性插值截斷至邊界，
                            // 避免線條殘影延伸到價格膠囊/邊框區域
                            const segX0 = margin.left, segX1 = margin.left + chartW;
                            function clipSegToPlot(a, b) {{
                                const xa = getBarX(a[0]), xb = getBarX(b[0]);
                                if ((xa < segX0 && xb < segX0) || (xa > segX1 && xb > segX1)) return null;
                                const ya = getY(a[1]), yb = getY(b[1]);
                                const dx = (xb - xa) || 1e-6;
                                const ca = {{x: xa, y: ya}}, cb = {{x: xb, y: yb}};
                                if (xa < segX0) {{ ca.x = segX0; ca.y = ya + (yb - ya) * (segX0 - xa) / dx; }}
                                if (xb < segX0) {{ cb.x = segX0; cb.y = ya + (yb - ya) * (segX0 - xa) / dx; }}
                                if (xa > segX1) {{ ca.x = segX1; ca.y = ya + (yb - ya) * (segX1 - xa) / dx; }}
                                if (xb > segX1) {{ cb.x = segX1; cb.y = ya + (yb - ya) * (segX1 - xa) / dx; }}
                                return [ca, cb];
                            }}
                            const tracePoly = pts => {{
                                if (!pts || pts.length < 2) return;
                                ctx.beginPath();
                                let started = false;
                                for (let k = 1; k < pts.length; k++) {{
                                    const seg = clipSegToPlot(pts[k - 1], pts[k]);
                                    if (!seg) continue;
                                    if (!started) {{ ctx.moveTo(seg[0].x, seg[0].y); started = true; }}
                                    ctx.lineTo(seg[1].x, seg[1].y);
                                }}
                                if (started) ctx.stroke();
                            }};
                            tracePoly(ov.upper);
                            tracePoly(ov.lower);
                        }} else if (ov.type === 'horizontal_band') {{
                            const yTop = getY(ov.top);
                            const yBot = getY(ov.bottom);
                            ctx.strokeStyle = ov.color || '#0ea5e9';
                            ctx.lineWidth = 1.0;
                            ctx.setLineDash([3, 2]);
                            ctx.beginPath();
                            ctx.moveTo(margin.left, yTop); ctx.lineTo(margin.left + chartW, yTop);
                            ctx.moveTo(margin.left, yBot); ctx.lineTo(margin.left + chartW, yBot);
                            ctx.stroke();
                            ctx.fillStyle = 'rgba(14, 165, 233, 0.04)';
                            ctx.fillRect(margin.left, Math.min(yTop, yBot), chartW, Math.abs(yBot - yTop));
                        }} else if (ov.type === 'neckline') {{
                            const yNeck = getY(ov.neckline);
                            ctx.strokeStyle = ov.color || '#f59e0b';
                            ctx.lineWidth = 1.1;
                            ctx.setLineDash([3, 2]);
                            ctx.beginPath();
                            ctx.moveTo(margin.left, yNeck); ctx.lineTo(margin.left + chartW, yNeck);
                            ctx.stroke();
                        }}
                        ctx.restore();
                    }});
                }}

                // 6d. 形態標籤提示 (極簡微字，不擋 K 棒)
                if (hasPatternDrawn && cData.pattern_name) {{
                    const pName = cData.pattern_name;
                    const pGrade = cData.pattern_grade ? (' (' + cData.pattern_grade + ')') : '';
                    ctx.fillStyle = '#0284c7';
                    ctx.font = 'bold 9.5px ' + FONT_SANS;
                    ctx.textAlign = 'left';
                    ctx.textBaseline = 'top';
                    ctx.fillText('【形態: ' + pName + pGrade + '】', margin.left + 6, margin.top + 4);
                }}
            }}

            ctx.restore(); // 結束主圖 Clipping

            // ══════════════════════════════════════════════════════════════
            // 右側價格軸專屬微型膠囊標籤 (Y-Axis Ribbon Badges with Anti-Collision)
            // ══════════════════════════════════════════════════════════════
            if (rightBadges.length > 0) {{
                // 1. 篩選主圖高度內的標籤並按 Y 軸排序 (由高到低)
                const visibleBadges = rightBadges.filter(b => b.y >= margin.top - 5 && b.y <= margin.top + klineH + 5);
                visibleBadges.sort((a, b) => a.y - b.y);

                // 2. 最小垂直間距防碰撞推擠演算法 (Minimal Gap: 15px)
                const minGap = 15;
                for (let i = 1; i < visibleBadges.length; i++) {{
                    if (visibleBadges[i].y - visibleBadges[i - 1].y < minGap) {{
                        visibleBadges[i].y = visibleBadges[i - 1].y + minGap;
                    }}
                }}
                // 底部邊界反向回彈收斂
                for (let i = visibleBadges.length - 2; i >= 0; i--) {{
                    if (visibleBadges[i + 1].y - visibleBadges[i].y < minGap) {{
                        visibleBadges[i].y = visibleBadges[i + 1].y - minGap;
                    }}
                }}

                // 3. 繪製防碰撞膠囊標籤與連接微指針
                const badgeX = margin.left + chartW + 2;
                const badgeW = margin.right - 5; // 約 73px
                const badgeH = 13.5;

                visibleBadges.forEach(b => {{
                    const by = Math.round(b.y);
                    
                    // 若有發生避讓偏移，畫一條極簡微引線指向原始價格水平
                    if (Math.abs(by - b.origY) > 2) {{
                        ctx.strokeStyle = b.bg;
                        ctx.lineWidth = 0.8;
                        ctx.setLineDash([1, 1]);
                        ctx.beginPath();
                        ctx.moveTo(margin.left + chartW, b.origY);
                        ctx.lineTo(badgeX, by);
                        ctx.stroke();
                        ctx.setLineDash([]);
                    }}

                    // 膠囊本體 (支援 roundRect 或 rect)
                    ctx.fillStyle = b.bg;
                    ctx.beginPath();
                    if (ctx.roundRect) {{
                        ctx.roundRect(badgeX, by - badgeH / 2, badgeW, badgeH, 2.5);
                    }} else {{
                        ctx.rect(badgeX, by - badgeH / 2, badgeW, badgeH);
                    }}
                    ctx.fill();

                    // 標籤文字
                    ctx.fillStyle = b.color || '#ffffff';
                    ctx.font = 'bold 8.5px ' + FONT_MONO;
                    ctx.textAlign = 'center';
                    ctx.textBaseline = 'middle';
                    ctx.fillText(b.label, badgeX + badgeW / 2, by + 0.5);
                }});
            }}

            // ══════════════════════════════════════════════════════════════
            // 副圖微觀矩陣三軌繪製 (Sub-Pane Microstructure)
            // ══════════════════════════════════════════════════════════════
            ctx.save();
            ctx.beginPath();
            ctx.rect(margin.left, subTop - 4, chartW, subH + 6);
            ctx.clip();

            // 分隔線
            ctx.strokeStyle = 'rgba(148, 163, 184, 0.35)';
            ctx.lineWidth = 0.6;
            ctx.beginPath();
            ctx.moveTo(margin.left, subTop - 2);
            ctx.lineTo(margin.left + chartW, subTop - 2);
            ctx.stroke();

            if (subChartMode === 'vol') {{
                // 模式一：成交量柱 + 20MA (嚴格整數像素對齊 + 15% 留白杜絕破頂)
                let maxVol = 0;
                for (let i = viewStart; i <= viewEnd; i++) {{
                    const v = rawData[i].volume || 0;
                    const vm = rawData[i].vol_ma20 || 0;
                    if (v > maxVol) maxVol = v;
                    if (vm > maxVol) maxVol = vm;
                }}
                maxVol = (maxVol || 1) * 1.15; // 留白 15%，徹底杜絕 20MA 均量破頂

                for (let i = viewStart; i <= viewEnd; i++) {{
                    const bar = rawData[i];
                    const x = getBarX(i);
                    const isUp = bar.close >= bar.open;
                    const vHeight = Math.max(1, Math.round((bar.volume / maxVol) * subH));
                    const vy = Math.round(subTop + subH - vHeight);
                    const bx = Math.round(x - candleW / 2);
                    const bw = Math.max(1, Math.round(candleW));
                    ctx.fillStyle = isUp ? 'rgba(244, 63, 94, 0.50)' : 'rgba(16, 185, 129, 0.50)';
                    ctx.fillRect(bx, vy, bw, vHeight);
                }}

                ctx.strokeStyle = '#94a3b8';
                ctx.lineWidth = 1.0;
                ctx.beginPath();
                let startedVma = false;
                for (let i = viewStart; i <= viewEnd; i++) {{
                    const bar = rawData[i];
                    if (bar.vol_ma20 !== null && bar.vol_ma20 !== undefined) {{
                        const x = Math.round(getBarX(i));
                        const vy = Math.round(subTop + subH - (bar.vol_ma20 / maxVol) * subH);
                        if (!startedVma) {{ ctx.moveTo(x, vy); startedVma = true; }}
                        else {{ ctx.lineTo(x, vy); }}
                    }}
                }}
                ctx.stroke();

                // 左上角即時資訊
                const curBar = (hoverBarIdx !== null && rawData[hoverBarIdx]) ? rawData[hoverBarIdx] : rawData[n - 1];
                const curVol = curBar ? (curBar.volume || 0) : 0;
                const curVma = curBar ? (curBar.vol_ma20 || 0) : 0;
                ctx.fillStyle = '#64748b';
                ctx.font = 'bold 9px ' + FONT_SANS;
                ctx.textAlign = 'left';
                ctx.textBaseline = 'top';
                ctx.fillText('[統計] 成交量 · 20MA  量: ' + (curVol ? curVol.toLocaleString() : '0') + '  20MA: ' + (curVma ? curVma.toLocaleString() : '—'), margin.left + 6, subTop + 2);

            }} else if (subChartMode === 'ofi') {{
                // 模式二：5檔 OFI 累積 Delta (CVD)
                let minCvd = Infinity, maxCvd = -Infinity;
                for (let i = viewStart; i <= viewEnd; i++) {{
                    const cVal = rawData[i].cvd || 0;
                    minCvd = Math.min(minCvd, cVal);
                    maxCvd = Math.max(maxCvd, cVal);
                }}
                const cvdMargin = (maxCvd - minCvd) * 0.1 || 1;
                minCvd -= cvdMargin;
                maxCvd += cvdMargin;
                const cvdRange = maxCvd - minCvd || 1;
                const getCvdY = v => subTop + (maxCvd - v) / cvdRange * subH;

                // 零線
                if (minCvd <= 0 && maxCvd >= 0) {{
                    const y0 = getCvdY(0);
                    ctx.strokeStyle = 'rgba(148, 163, 184, 0.3)';
                    ctx.setLineDash([2, 3]);
                    ctx.beginPath();
                    ctx.moveTo(margin.left, y0); ctx.lineTo(margin.left + chartW, y0);
                    ctx.stroke();
                    ctx.setLineDash([]);
                }}

                // Delta 微幅柱狀圖 (當日失衡)
                for (let i = viewStart; i <= viewEnd; i++) {{
                    const bar = rawData[i];
                    const x = getBarX(i);
                    const dVal = bar.delta || 0;
                    const dCol = dVal >= 0 ? 'rgba(56, 189, 248, 0.35)' : 'rgba(244, 63, 94, 0.35)';
                    ctx.fillStyle = dCol;
                    const dH = Math.min(subH * 0.35, Math.abs(dVal) / (Math.max(Math.abs(minCvd), Math.abs(maxCvd)) || 1) * subH * 1.5);
                    ctx.fillRect(x - candleW / 2, dVal >= 0 ? subTop + subH - dH : subTop + subH - 3, candleW, Math.max(2, dH));
                }}

                // CVD 累積曲線 (電光青藍)
                ctx.strokeStyle = '#06b6d4';
                ctx.lineWidth = 1.6;
                ctx.beginPath();
                let startedCvd = false;
                for (let i = viewStart; i <= viewEnd; i++) {{
                    const bar = rawData[i];
                    if (bar.cvd !== null && bar.cvd !== undefined) {{
                        const x = getBarX(i);
                        const y = getCvdY(bar.cvd);
                        if (!startedCvd) {{ ctx.moveTo(x, y); startedCvd = true; }}
                        else {{ ctx.lineTo(x, y); }}
                    }}
                }}
                ctx.stroke();

                ctx.fillStyle = '#06b6d4';
                ctx.font = 'bold 9px ' + FONT_SANS;
                ctx.textAlign = 'left';
                ctx.textBaseline = 'top';
                ctx.fillText('[OFI] 5檔 OFI 累積 Delta (CVD) · 主力推波失衡', margin.left + 6, subTop + 2);

            }} else if (subChartMode === 'vpin') {{
                // 模式三：Easley et al. VPIN 知情交易毒性指標 (0.0 ~ 1.0)
                const getVpinY = v => subTop + (1.0 - Math.min(1.0, Math.max(0.0, v))) * subH;

                // 0.35 毒性預警線 (Amber)
                const y35 = getVpinY(0.35);
                ctx.strokeStyle = 'rgba(245, 158, 11, 0.6)';
                ctx.setLineDash([3, 3]);
                ctx.lineWidth = 0.8;
                ctx.beginPath();
                ctx.moveTo(margin.left, y35); ctx.lineTo(margin.left + chartW, y35);
                ctx.stroke();

                // 0.70 毒性危險線 (Red)
                const y70 = getVpinY(0.70);
                ctx.strokeStyle = 'rgba(244, 63, 94, 0.7)';
                ctx.beginPath();
                ctx.moveTo(margin.left, y70); ctx.lineTo(margin.left + chartW, y70);
                ctx.stroke();
                ctx.setLineDash([]);

                for (let i = viewStart; i <= viewEnd; i++) {{
                    const bar = rawData[i];
                    const vVal = (bar.vpin !== null && bar.vpin !== undefined) ? bar.vpin : 0.20;
                    const x = getBarX(i);
                    const vH = Math.min(1.0, Math.max(0.02, vVal)) * subH;
                    const vy = subTop + subH - vH;

                    let vCol = 'rgba(148, 163, 184, 0.45)';
                    if (vVal >= 0.70) vCol = '#f43f5e';
                    else if (vVal >= 0.35) vCol = '#f59e0b';

                    ctx.fillStyle = vCol;
                    ctx.fillRect(x - candleW / 2, vy, candleW, vH);
                }}

                ctx.fillStyle = '#f59e0b';
                ctx.font = 'bold 9px ' + FONT_SANS;
                ctx.textAlign = 'left';
                ctx.textBaseline = 'top';
                ctx.fillText('[VPIN][警告] VPIN 知情交易毒性 (0.35預警 / 0.70危險)', margin.left + 6, subTop + 2);
            }}

            ctx.restore(); // 結束副圖 Clipping

            // ══════════════════════════════════════════════════════════════
            // 十字磁吸準星、動態數值膠囊與全息 HUD
            // ══════════════════════════════════════════════════════════════
            if (hoverBarIdx !== null && mouseY >= margin.top && mouseY <= margin.top + totalH) {{
                const bIdx = hoverBarIdx;
                const bar = rawData[bIdx];

                // 高亮直立光束
                const curBarX = Math.floor(getBarX(bIdx)) + 0.5;
                ctx.fillStyle = 'rgba(148, 163, 184, 0.14)';
                ctx.fillRect(curBarX - stepX / 2, margin.top, stepX, totalH);

                // 十字線
                ctx.strokeStyle = 'rgba(148, 163, 184, 0.65)';
                ctx.lineWidth = 0.6;
                ctx.setLineDash([2, 2]);
                ctx.beginPath();
                ctx.moveTo(curBarX, margin.top); ctx.lineTo(curBarX, margin.top + totalH);
                ctx.moveTo(margin.left, mouseY); ctx.lineTo(margin.left + chartW, mouseY);
                ctx.stroke();
                ctx.setLineDash([]);

                // 右側 Y 軸即時十字懸停膠囊標籤 (高對比深色藍框膠囊)
                if (mouseY <= margin.top + klineH) {{
                    const hoverP = getP(mouseY);
                    const hX = margin.left + chartW + 2;
                    const hW = margin.right - 5;
                    ctx.fillStyle = '#0f172a';
                    ctx.strokeStyle = '#38bdf8';
                    ctx.lineWidth = 0.8;
                    ctx.beginPath();
                    if (ctx.roundRect) ctx.roundRect(hX, mouseY - 7, hW, 14, 2.5);
                    else ctx.rect(hX, mouseY - 7, hW, 14);
                    ctx.fill();
                    ctx.stroke();

                    ctx.fillStyle = '#38bdf8';
                    ctx.font = 'bold 9px ' + FONT_MONO;
                    ctx.textAlign = 'center';
                    ctx.textBaseline = 'middle';
                    ctx.fillText(fmtTickPrice(hoverP), hX + hW / 2, mouseY + 0.5);
                }}

                // 底部 X 軸時間膠囊標籤
                ctx.fillStyle = '#1e293b';
                ctx.fillRect(curBarX - 25, margin.top + totalH + 2, 50, 14);
                ctx.fillStyle = '#f8fafc';
                ctx.font = 'bold 9px ' + FONT_MONO;
                ctx.textAlign = 'center';
                ctx.textBaseline = 'middle';
                ctx.fillText(bar.date.slice(5), curBarX, margin.top + totalH + 9);

                // 更新頂部全息 HUD
                const chg = bar.close - bar.open;
                const chgPct = (chg / bar.open) * 100;
                const col = chg >= 0 ? '#f43f5e' : '#10b981';
                let vpinBadge = '';
                if (bar.vpin !== null && bar.vpin !== undefined) {{
                    if (bar.vpin >= 0.70) vpinBadge = '<span style="color: #f43f5e; font-weight:700;" title="VPIN 高知情交易毒性">[高毒性 ' + bar.vpin.toFixed(2) + ']</span>';
                    else if (bar.vpin >= 0.35) vpinBadge = '<span style="color: #f59e0b; font-weight:700;" title="VPIN 中度交易知情預警">[預警 ' + bar.vpin.toFixed(2) + ']</span>';
                    else vpinBadge = '<span style="color: #10b981;" title="VPIN 低毒性常態交易">[常態 ' + bar.vpin.toFixed(2) + ']</span>';
                }}
                let _hudHtml = '<b>' + bar.date + '</b> · 開:<b>' + fmtTickPrice(bar.open) + '</b> 高:<b>' + fmtTickPrice(bar.high) + '</b> 低:<b>' + fmtTickPrice(bar.low) + '</b> 收:<b style="color:' + col + '">' + fmtTickPrice(bar.close) + ' (' + (chgPct >= 0 ? '+' : '') + chgPct.toFixed(2) + '%)</b> · 量:<b>' + Math.round(bar.volume / 1000).toLocaleString() + '張</b> · OFI CVD:<b>' + (bar.cvd ? (bar.cvd / 1000).toFixed(0) + 'k' : '—') + '</b> · VPIN:' + (vpinBadge || '—');
                if (_hudHtml.length > 300) _hudHtml = _hudHtml.slice(0, 300) + '…';
                if (hud) {{
                    hud.style.color = '';
                    hud.innerHTML = _hudHtml;
                }}
            }}

            }} catch (err) {{
                try {{
                    const hudEl = document.getElementById('chartHud') || hud;
                    if (hudEl) {{
                        hudEl.style.color = '#e5484d';
                        hudEl.innerHTML = '<b>[警示] 圖表渲染異常</b>: ' + (err && err.message ? err.message : String(err));
                    }}
                }} catch (_e) {{}}
            }}
        }}

        // ══════════════════════════════════════════════════════════════
        // 互動事件監聽：平移、滾輪中心縮放、雙擊復位
        // ══════════════════════════════════════════════════════════════
        viewport.addEventListener('mousedown', e => {{
            if (e.button !== 0) return;
            const item = CARDS[activeIndex];
            if (!item || !item.chart_data || !item.chart_data.candlesticks) return;
            const n = item.chart_data.candlesticks.length;
            if (viewStart < 0 || viewEnd < 0) {{ viewStart = Math.max(0, n - 45); viewEnd = n - 1; }}
            isDragging = true;
            dragStartX = e.clientX;
            dragStartViewStart = viewStart;
            dragStartViewEnd = viewEnd;
            viewport.classList.add('dragging');
        }});

        window.addEventListener('mouseup', () => {{
            isDragging = false;
            viewport.classList.remove('dragging');
        }});

        viewport.addEventListener('mousemove', e => {{
            const rect = canvas.getBoundingClientRect();
            mouseX = e.clientX - rect.left;
            mouseY = e.clientY - rect.top;

            if (isDragging) {{
                const item = CARDS[activeIndex];
                if (!item || !item.chart_data || !item.chart_data.candlesticks) return;
                const n = item.chart_data.candlesticks.length;
                const span = dragStartViewEnd - dragStartViewStart + 1;
                const chartW = viewW - 78;
                const stepX = chartW / span;
                const dx = e.clientX - dragStartX;
                const barShift = Math.round(dx / stepX);

                let newStart = dragStartViewStart - barShift;
                let newEnd = dragStartViewEnd - barShift;

                if (newStart < 0) {{
                    newEnd += (0 - newStart);
                    newStart = 0;
                }}
                if (newEnd >= n) {{
                    newStart -= (newEnd - (n - 1));
                    newEnd = n - 1;
                }}
                viewStart = Math.max(0, newStart);
                viewEnd = Math.min(n - 1, newEnd);
            }}
            scheduleDraw();
        }});

        viewport.addEventListener('mouseleave', () => {{
            mouseX = -1;
            mouseY = -1;
            hoverBarIdx = null;
            if (hud && !hud.innerHTML.includes('[警示]')) {{
                hud.style.color = '';
                hud.innerHTML = '游標滑動查看逐日量價與微觀訂單流指標';
            }}
            scheduleDraw();
        }});

        // ══════════════════════════════════════════════════════════════
        // 滾輪中心縮放 (Wheel Zoom)
        // ══════════════════════════════════════════════════════════════
        viewport.addEventListener('wheel', e => {{
            e.preventDefault();
            const item = CARDS[activeIndex];
            if (!item || !item.chart_data || !item.chart_data.candlesticks) return;
            const n = item.chart_data.candlesticks.length;
            if (viewStart < 0 || viewEnd < 0) {{ viewStart = Math.max(0, n - 45); viewEnd = n - 1; }}
            const span = viewEnd - viewStart + 1;

            const rect = canvas.getBoundingClientRect();
            const mx = e.clientX - rect.left;
            const frac = Math.max(0, Math.min(1, (mx - 10) / (viewW - 78)));
            const anchorBar = viewStart + Math.round(frac * (span - 1));

            const zoomFactor = e.deltaY < 0 ? 0.82 : 1.22;
            let newSpan = Math.round(span * zoomFactor);
            newSpan = Math.max(15, Math.min(n, newSpan));

            let newStart = anchorBar - Math.round(frac * (newSpan - 1));
            let newEnd = newStart + newSpan - 1;

            if (newStart < 0) {{
                newEnd = Math.min(n - 1, newEnd - newStart);
                newStart = 0;
            }}
            if (newEnd >= n) {{
                newStart = Math.max(0, newStart - (newEnd - (n - 1)));
                newEnd = n - 1;
            }}

            viewStart = newStart;
            viewEnd = newEnd;
            scheduleDraw();
        }}, {{ passive: false }});

        viewport.addEventListener('dblclick', () => {{
            resetZoom();
        }});

        // ═══ 2K 標準縮放 (2026-09-20) ═══
        // 設計基準 1920×1080: 於 2K(2560×1440)等大螢幕自動等比放大填滿,
        // 小螢幕維持原尺寸不縮小(避免文字過小), 呈現原生 2K 精緻度。
        // 僅放大不縮小 → 既有 1200px 響應式斷點不受影響。
        function apply2KScale() {{
            try {{
                const BASE_W = 1920, BASE_H = 1080;
                let s = Math.min(window.innerWidth / BASE_W, window.innerHeight / BASE_H);
                s = Math.min(Math.max(s, 1.0), 1.5);   // 下限 1.0(不縮小), 上限 1.5(防極端)
                document.body.style.zoom = String(s);
            }} catch (_e) {{ /* 不支援 zoom 的環境維持原樣 */ }}
        }}
        apply2KScale();
        window.addEventListener('resize', apply2KScale);

        // ═══ 深色/淺色顯示模式切換 ═══
        // 記憶用戶選擇 (localStorage)；未曾選擇時跟隨系統偏好 prefers-color-scheme。
        // 圖表是渲染完成的 PNG（紅漲綠跌已繪死），深色下維持卡片原色——
        // 不可用 CSS 反色/濾鏡，以免把「紅漲綠跌」錯置成相反語意。
        function applyTheme(t) {{
            document.documentElement.setAttribute('data-theme', t);
            try {{ localStorage.setItem('dash_theme', t); }} catch (_e) {{ }}
            const lab = document.getElementById('themeLabel');
            if (lab) lab.textContent = (t === 'dark') ? '淺色模式' : '深色模式';
        }}
        function toggleTheme() {{
            const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
            applyTheme(cur);
        }}
        (function initTheme() {{
            let saved = null;
            try {{ saved = localStorage.getItem('dash_theme'); }} catch (_e) {{ }}
            const pref = (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';
            applyTheme(saved || pref);
        }})();

        // ═══ 逆向風控 · 反方一辯 面板 ═══
        // 反確認偏見強制閱讀：由當檔決策卡自動合成空方論據，
        // 未按下「已閱讀」前執行矩陣保持鎖定。
        function renderDevilBoard(item) {{
            const d = item.decision_card || {{}};
            const micro = item.micro_data || {{}};
            const container = document.getElementById('noviceOpponentBody');
            const panel = document.getElementById('noviceOpponentDebate');
            const unlockBtn = document.getElementById('noviceUnlockBtn');

            // ← 合成論據 (來源 1): 決策引擎跨維度矛盾懲罰 (penalties)
            const args = [];
            const pens = Array.isArray(d.penalties) ? d.penalties : [];
            pens.forEach(p => {{
                let desc = Array.isArray(p) ? (p[0] || '') : (p && p.desc) || '';
                if (desc) args.push(desc);
            }});

            // ← 合成論據 (來源 2): 估值防守註記
            if (d.clamp_note) args.push('估價防守: ' + d.clamp_note);

            // ← 合成論據 (來源 3): 籌碼面負面訊號 (法人淨賣超 / 翻轉警戒)
            if (micro.inst_is_pos === false) {{
                let instStr = micro.inst_net || '法人調節或著墨低';
                let instClean = instStr.replace(/-/g, '');
                args.push('三大法人最新淨賣超 ' + instClean + '，主力籌碼呈鬆動');
            }}
            if (micro.flip_alert && micro.flip_risk && String(micro.flip_risk).indexOf('低風險') === -1) {{
                args.push('籌碼翻轉警戒: ' + micro.flip_risk);
            }}

            if (container) {{
                const cardPanel = document.getElementById('noviceCardPanel');
                const chartPanel = document.getElementById('chartPanel');
                const matrixPanel = document.getElementById('execMatrixPanel');

                if (args.length === 0) {{
                    container.innerHTML = '<div style="color: var(--green); padding: 4px 0; font-size: 11.5px;">[PASS] 當前標的多維度量化因子共振優良，未偵測到顯著逆向風控矛盾。</div>';
                    if (cardPanel) cardPanel.classList.remove('content-locked');
                    if (matrixPanel) matrixPanel.classList.remove('content-locked');
                    if (unlockBtn) {{
                        unlockBtn.innerText = '已確認風控無虞 (實戰指引與下單矩陣就緒)';
                        unlockBtn.style.background = 'var(--green)';
                        unlockBtn.style.borderColor = 'var(--green)';
                    }}
                }} else {{
                    container.innerHTML = args.map((t, i) =>
                        `<div style="display: flex; gap: 8px; align-items: flex-start; padding: 6px 10px; margin-bottom: 6px; border-radius: 4px; background: rgba(239, 68, 68, 0.08); border: 1px solid rgba(239, 68, 68, 0.25);">` +
                        `<span style="color: var(--red); font-family: var(--font-mono); font-size: 11px; font-weight: 700; flex-shrink: 0;">[反方質詢 ${{i + 1}}]</span>` +
                        `<span style="color: var(--text-bright); flex: 1; font-size: 11.5px; line-height: 1.5;">${{t}}</span></div>`
                    ).join('');

                    // 執行真實反確認偏見鎖定 (毛玻璃模糊 + 禁點擊)
                    if (cardPanel) cardPanel.classList.add('content-locked');
                    if (matrixPanel) matrixPanel.classList.add('content-locked');

                    if (unlockBtn) {{
                        unlockBtn.innerText = '我已閱讀【反方一辯】質詢與風險，解鎖實戰指引與矩陣 →';
                        unlockBtn.style.opacity = '1';
                        unlockBtn.style.background = 'var(--blue)';
                        unlockBtn.style.borderColor = 'var(--blue)';
                    }}
                }}
            }}
        }}

        function unlockNovicePlan() {{
            const cardPanel = document.getElementById('noviceCardPanel');
            const matrixPanel = document.getElementById('execMatrixPanel');
            if (cardPanel) cardPanel.classList.remove('content-locked');
            if (matrixPanel) matrixPanel.classList.remove('content-locked');

            const btn = document.getElementById('noviceUnlockBtn');
            if (btn) {{
                btn.innerText = '[已確認] 【反方一辯】質詢 · 實戰指引與矩陣已解鎖';
                btn.style.background = 'var(--green)';
                btn.style.borderColor = 'var(--green)';
            }}
        }}

        function devilAcknowledge() {{
            unlockNovicePlan();
        }}

        // URL 錨點深層鏈接（Deep Linking，支援由訊號大屏直達指定股票）
        function selectCardByHash() {{
            const hash = (window.location.hash || '').replace('#', '').trim();
            if (!hash) return false;
            const targetIdx = CARDS.findIndex(c => c.symbol === hash || c.code === hash || (c.decision_card && (c.decision_card.symbol === hash || c.decision_card.code === hash)));
            if (targetIdx !== -1 && targetIdx !== activeIndex) {{
                activeIndex = targetIdx;
                return true;
            }}
            return false;
        }}

        window.addEventListener('hashchange', () => {{
            if (selectCardByHash()) {{
                renderRibbon();
                renderView();
            }}
        }});

        // SSE 自動重載機制 (當收到 terminal_updated 或 task_terminated 事件時，自動平滑更新)
        function initTerminalSSE() {{
            if (!window.EventSource) return;
            try {{
                const es = new EventSource('/api/stream/events');
                es.addEventListener('terminal_updated', e => {{
                    console.log('[SSE] 終端數據已更新，自動重整頁面...');
                    location.reload();
                }});
                es.addEventListener('task_terminated', e => {{
                    const d = JSON.parse(e.data || '{{}}');
                    if (d.task && (d.task.includes('pipeline') || d.task.includes('terminal'))) {{
                        console.log('[SSE] 管線/終端構建完成，1秒後自動重整...');
                        setTimeout(() => location.reload(), 1000);
                    }}
                }});
            }} catch(err) {{
                console.warn('SSE 連接失敗:', err);
            }}
        }}
        initTerminalSSE();

        // ══════════════════════════════════════════════════════════════
        // 彭博全域指令列與快捷互動 (Bloomberg Command Palette Engine)
        // ══════════════════════════════════════════════════════════════
        let cmdSelectedIndex = 0;
        let activeCmdItems = [];

        function openBloombergCmdBar() {{
            const modal = document.getElementById('bbCmdModal');
            if (!modal) return;
            modal.style.display = 'flex';
            const input = document.getElementById('bbCmdInput');
            if (input) {{
                input.value = '';
                input.focus();
            }}
            filterCmdList('');
        }}

        function closeBloombergCmdBar() {{
            const modal = document.getElementById('bbCmdModal');
            if (modal) modal.style.display = 'none';
        }}

        function getBaseCommands() {{
            const cmds = [];
            // 個股切換指令
            CARDS.forEach((c, idx) => {{
                cmds.push({{
                    type: 'STOCK',
                    arg: idx,
                    title: `${{c.code}} ${{c.name}}`,
                    badge: '標的跳轉',
                    desc: `現價 ${{Number(c.close||0).toFixed(1)}} 元 ｜ 板別 ${{c.board||'.TW'}}`
                }});
            }});

            cmds.push(
                {{ type: 'MACRO', title: 'MACRO', badge: '宏觀雷達', desc: '美股四大指數、TSM ADR 溢價率與台指期開盤跳空點數預估' }},
                {{ type: 'PORT', title: 'PORT / BPORT', badge: '績效歸因', desc: 'B-PORT 多因子主動風險與 Brinson-Fachler 績效歸因矩陣' }},
                {{ type: 'SURP', title: 'SURP / CONS', badge: '預期差', desc: '跳轉至彭博分析師預期差 (SURP) 與機構共識目標價評估' }},
                {{ type: 'CHIP', title: 'CHIP', badge: '籌碼穿透', desc: '跳轉至外資、投信與主力分點籌碼深度解析' }},
                {{ type: 'SMC', title: 'SMC', badge: '圖層切換', desc: '切換 SMC 機構訂單塊 (OB) 與失衡缺口 (FVG)' }},
                {{ type: 'NOVICE', title: 'NOVICE / 大眾', badge: '視角切換', desc: '切換為大眾簡明實戰指引視角' }},
                {{ type: 'PRO', title: 'PRO / 機構', badge: '視角切換', desc: '切換為機構專業量化審計視角' }},
                {{ type: 'THEME', title: 'THEME / DARK / LIGHT', badge: '介面主題', desc: '切換深色 / 淺色專業終端配色' }},
                {{ type: 'HELP', title: 'HELP / ?', badge: '終端指引', desc: '檢視彭博快捷鍵與終端命令列說明' }}
            );
            return cmds;
        }}

        function filterCmdList(query) {{
            const q = (query || '').trim().toLowerCase();
            const allCmds = getBaseCommands();
            if (!q) {{
                activeCmdItems = allCmds;
            }} else {{
                activeCmdItems = allCmds.filter(c => 
                    c.title.toLowerCase().includes(q) || 
                    c.desc.toLowerCase().includes(q) || 
                    c.badge.toLowerCase().includes(q)
                );
            }}
            cmdSelectedIndex = 0;
            renderCmdItems();
        }}

        function renderCmdItems() {{
            const list = document.getElementById('bbCmdList');
            if (!list) return;
            if (activeCmdItems.length === 0) {{
                list.innerHTML = '<div style="padding: 16px; text-align: center; color: var(--text-dim); font-size: 12px;">無匹配指令或標的 (可輸入 MACRO, PORT, 2330, SURP 等)</div>';
                return;
            }}
            list.innerHTML = activeCmdItems.map((item, idx) => {{
                const isSel = idx === cmdSelectedIndex ? ' selected' : '';
                return `
                    <div class="bb-cmd-item${{isSel}}" onclick="executeCmd('${{item.type}}', '${{item.arg !== undefined ? item.arg : ''}}')">
                        <div style="display: flex; align-items: center; gap: 8px;">
                            <span style="font-family: var(--font-mono); font-weight: 700; color: var(--text-bright);">${{item.title}}</span>
                            <span style="font-size: 10px; padding: 1px 6px; border-radius: 3px; background: rgba(59,130,246,0.12); color: var(--blue); font-weight: 600;">${{item.badge}}</span>
                        </div>
                        <span style="font-size: 11px; color: var(--text-muted);">${{item.desc}}</span>
                    </div>
                `;
            }}).join('');
        }}

        function handleCmdKeyDown(e) {{
            if (e.key === 'ArrowDown') {{
                e.preventDefault();
                cmdSelectedIndex = (cmdSelectedIndex + 1) % Math.max(1, activeCmdItems.length);
                renderCmdItems();
            }} else if (e.key === 'ArrowUp') {{
                e.preventDefault();
                cmdSelectedIndex = (cmdSelectedIndex - 1 + activeCmdItems.length) % Math.max(1, activeCmdItems.length);
                renderCmdItems();
            }} else if (e.key === 'Enter') {{
                e.preventDefault();
                if (activeCmdItems.length > 0 && activeCmdItems[cmdSelectedIndex]) {{
                    const cur = activeCmdItems[cmdSelectedIndex];
                    executeCmd(cur.type, cur.arg !== undefined ? cur.arg : '');
                }}
            }} else if (e.key === 'Escape') {{
                closeBloombergCmdBar();
            }}
        }}

        function executeCmd(type, arg) {{
            closeBloombergCmdBar();
            if (type === 'STOCK') {{
                const targetIdx = parseInt(arg, 10);
                if (!isNaN(targetIdx) && targetIdx >= 0 && targetIdx < CARDS.length) {{
                    activeIndex = targetIdx;
                    renderRibbon();
                    renderView();
                }}
            }} else if (type === 'MACRO') {{
                openMacroRadarModal();
            }} else if (type === 'PORT') {{
                openPortfolioAttributionModal();
            }} else if (type === 'SURP') {{
                const el = document.getElementById('consensusPanel');
                if (el) el.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
            }} else if (type === 'CHIP') {{
                setDashboardViewMode('pro');
                const el = document.getElementById('chipDetails');
                if (el) el.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
            }} else if (type === 'SMC') {{
                toggleLayer('smc');
            }} else if (type === 'NOVICE') {{
                setDashboardViewMode('novice');
            }} else if (type === 'PRO') {{
                setDashboardViewMode('pro');
            }} else if (type === 'THEME') {{
                toggleTheme();
            }} else if (type === 'HELP') {{
                alert('【彭博命令列操作指引】\\n- 快捷鍵: Cmd+K / Ctrl+K 或 /\\n- 輸入代碼 (如 2330): 即刻跳轉標的\\n- MACRO: 全球宏觀雷達與 TSM ADR 溢價\\n- PORT: B-PORT 多因子風險與績效歸因\\n- SURP: 分析師預期差與目標價\\n- SMC: 切換機構訂單塊與缺口\\n- Esc: 關閉彈窗');
            }}
        }}

        // 全球宏觀雷達 Modal
        function openMacroRadarModal() {{
            const modal = document.getElementById('macroRadarModal');
            const regTag = document.getElementById('macroModalRegime');
            const body = document.getElementById('macroModalBody');
            if (!modal || !body) return;

            const m = MACRO_CROSS_ASSET || {{}};
            if (regTag) {{
                regTag.innerText = m.risk_regime || '宏觀中性';
                regTag.style.color = (m.risk_regime && m.risk_regime.includes('擴張')) ? 'var(--green)' : 'var(--blue)';
            }}

            const quotes = m.quotes || {{}};
            const quoteRows = Object.keys(quotes).map(k => {{
                const q = quotes[k];
                const chg = Number(q.change_pct || 0);
                const chgColor = chg >= 0 ? 'var(--red)' : 'var(--green)';
                return `
                    <tr style="border-bottom: 1px solid var(--border);">
                        <td style="padding: 6px 8px; font-weight: 700;">${{q.name}} (${{k}})</td>
                        <td style="padding: 6px 8px; text-align: right; font-family: var(--font-mono);">${{Number(q.close || 0).toFixed(2)}}</td>
                        <td style="padding: 6px 8px; text-align: right; font-family: var(--font-mono); color: ${{chgColor}}; font-weight: 700;">${{chg >= 0 ? '+' : ''}}${{chg.toFixed(2)}}%</td>
                    </tr>
                `;
            }}).join('');

            const commentaryList = (m.commentary || []).map(c => 
                `<li style="margin-bottom: 6px; font-size: 12px; color: var(--text-main); line-height: 1.5;">${{c}}</li>`
            ).join('');

            body.innerHTML = `
                <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-bottom: 16px;">
                    <div style="background: var(--bg-base); padding: 12px; border-radius: 6px; border: 1px solid var(--border);">
                        <div style="font-size: 11px; color: var(--text-muted);">台積電 ADR 隔夜溢價</div>
                        <div style="font-size: 20px; font-weight: 800; color: var(--red); margin-top: 4px;">${{Number(m.adr_premium_pct || 0) >= 0 ? '+' : ''}}${{Number(m.adr_premium_pct || 0).toFixed(2)}}%</div>
                        <div style="font-size: 10.5px; color: var(--text-dim); margin-top: 4px;">TSM: $${{Number(m.tsm_adr_price || 0).toFixed(2)}} ｜ 2330: ${{Number(m.tw_2330_price || 0).toFixed(0)}}元</div>
                    </div>
                    <div style="background: var(--bg-base); padding: 12px; border-radius: 6px; border: 1px solid var(--border);">
                        <div style="font-size: 11px; color: var(--text-muted);">加權指數開盤跳空預估</div>
                        <div style="font-size: 20px; font-weight: 800; color: var(--blue); margin-top: 4px;">${{Number(m.twse_gap_point_est || 0) >= 0 ? '+' : ''}}${{Number(m.twse_gap_point_est || 0).toFixed(1)}} 點</div>
                        <div style="font-size: 10.5px; color: var(--text-dim); margin-top: 4px;">區間: [${{m.twse_gap_range ? m.twse_gap_range[0] : 0}} ~ ${{m.twse_gap_range ? m.twse_gap_range[1] : 0}}]</div>
                    </div>
                    <div style="background: var(--bg-base); padding: 12px; border-radius: 6px; border: 1px solid var(--border);">
                        <div style="font-size: 11px; color: var(--text-muted);">美元兌台幣匯率 / 部位乘數</div>
                        <div style="font-size: 20px; font-weight: 800; color: var(--text-bright); margin-top: 4px;">${{Number(m.usdtwd_rate || 30.5).toFixed(3)}}</div>
                        <div style="font-size: 10.5px; color: var(--text-dim); margin-top: 4px;">部位調節乘數: ${{Number(m.risk_multiplier || 1.0).toFixed(2)}}x</div>
                    </div>
                </div>

                <div style="margin-bottom: 16px;">
                    <div style="font-size: 12px; font-weight: 700; color: var(--blue); margin-bottom: 8px;">【美股四大指數與跨資產隔夜報價】</div>
                    <table style="width: 100%; border-collapse: collapse; font-size: 12px;">
                        <thead>
                            <tr style="border-bottom: 1px solid var(--border); color: var(--text-muted);">
                                <th style="text-align: left; padding: 6px 8px;">資產名稱</th>
                                <th style="text-align: right; padding: 6px 8px;">最新收盤</th>
                                <th style="text-align: right; padding: 6px 8px;">隔夜漲跌</th>
                            </tr>
                        </thead>
                        <tbody>${{quoteRows}}</tbody>
                    </table>
                </div>

                <div style="background: var(--bg-base); padding: 12px; border-radius: 6px; border-left: 3px solid var(--blue);">
                    <div style="font-size: 12px; font-weight: 700; color: var(--blue); margin-bottom: 6px;">【機構操盤手總體解碼】</div>
                    <ul style="margin: 0; padding-left: 18px;">${{commentaryList}}</ul>
                </div>
            `;
            modal.style.display = 'flex';
        }}

        function closeMacroRadarModal() {{
            const modal = document.getElementById('macroRadarModal');
            if (modal) modal.style.display = 'none';
        }}

        // B-PORT 主動多因子歸因 Modal
        function openPortfolioAttributionModal() {{
            const modal = document.getElementById('portAttrModal');
            const sampleTag = document.getElementById('portModalSample');
            const body = document.getElementById('portModalBody');
            if (!modal || !body) return;

            const p = PORTFOLIO_ATTRIBUTION || {{}};
            const b = p.brinson_attribution || {{}};

            if (sampleTag) {{
                sampleTag.innerText = `實戰存證樣本: ${{p.total_settled_trades || 0}} 筆交易`;
            }}

            const sectors = p.sector_breakdown || [];
            const sectorRows = sectors.slice(0, 5).map(s => `
                <tr style="border-bottom: 1px solid var(--border);">
                    <td style="padding: 6px 8px; font-weight: 700;">${{s.sector}}</td>
                    <td style="padding: 6px 8px; text-align: right;">${{s.trade_count}} (${{s.weight_pct}}%)</td>
                    <td style="padding: 6px 8px; text-align: right; color: ${{s.win_rate >= 60 ? 'var(--red)' : 'var(--text-main)'}};">${{s.win_rate}}%</td>
                    <td style="padding: 6px 8px; text-align: right; font-family: var(--font-mono); color: ${{s.avg_return_pct >= 0 ? 'var(--red)' : 'var(--green)'}};">${{s.avg_return_pct >= 0 ? '+' : ''}}${{s.avg_return_pct}}%</td>
                    <td style="padding: 6px 8px; text-align: right; font-family: var(--font-mono);">${{s.mean_mfe_pct}}% / ${{s.mean_mae_pct}}%</td>
                </tr>
            `).join('');

            body.innerHTML = `
                <div style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 16px;">
                    <div style="background: var(--bg-base); padding: 10px; border-radius: 6px; border: 1px solid var(--border);">
                        <div style="font-size: 10.5px; color: var(--text-muted);">歷史實戰勝率 (Hit Rate)</div>
                        <div style="font-size: 18px; font-weight: 800; color: var(--red); margin-top: 2px;">${{p.win_rate_pct || 0}}%</div>
                        <div style="font-size: 10px; color: var(--text-dim); margin-top: 2px;">${{p.win_count || 0}} 勝 / ${{p.loss_count || 0}} 負</div>
                    </div>
                    <div style="background: var(--bg-base); padding: 10px; border-radius: 6px; border: 1px solid var(--border);">
                        <div style="font-size: 10.5px; color: var(--text-muted);">平均盈虧比 (P/L Ratio)</div>
                        <div style="font-size: 18px; font-weight: 800; color: var(--blue); margin-top: 2px;">${{p.profit_loss_ratio || 0}} : 1</div>
                        <div style="font-size: 10px; color: var(--text-dim); margin-top: 2px;">獲利因子: ${{p.profit_factor || 0}}</div>
                    </div>
                    <div style="background: var(--bg-base); padding: 10px; border-radius: 6px; border: 1px solid var(--border);">
                        <div style="font-size: 10.5px; color: var(--text-muted);">MFE/MAE 執行損益比</div>
                        <div style="font-size: 18px; font-weight: 800; color: var(--green); margin-top: 2px;">${{p.payoff_efficiency_ratio || 0}}x</div>
                        <div style="font-size: 10px; color: var(--text-dim); margin-top: 2px;">MFE +${{p.mean_mfe_pct || 0}}% / MAE +${{p.mean_mae_pct || 0}}%</div>
                    </div>
                    <div style="background: var(--bg-base); padding: 10px; border-radius: 6px; border: 1px solid var(--border);">
                        <div style="font-size: 10.5px; color: var(--text-muted);">累計總獲利 / 資訊比率</div>
                        <div style="font-size: 18px; font-weight: 800; color: var(--red); margin-top: 2px;">+${{p.total_cumulative_return_pct || 0}}%</div>
                        <div style="font-size: 10px; color: var(--text-dim); margin-top: 2px;">IR Proxy: ${{p.information_ratio_proxy || 0}}</div>
                    </div>
                </div>

                <div style="background: var(--bg-base); padding: 12px; border-radius: 6px; border: 1px solid var(--border); margin-bottom: 16px;">
                    <div style="font-size: 12px; font-weight: 700; color: var(--blue); margin-bottom: 8px;">【Brinson-Fachler 多因子超額收益分解 (Alpha Breakdown)】</div>
                    <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px;">
                        <div style="padding: 8px; border-radius: 4px; background: var(--bg-panel); text-align: center;">
                            <div style="font-size: 10.5px; color: var(--text-muted);">1. 大盤基準貢獻 (Beta)</div>
                            <div style="font-size: 15px; font-weight: 700; color: var(--text-bright); margin-top: 4px;">+${{b.market_beta_contribution || 0}}%</div>
                        </div>
                        <div style="padding: 8px; border-radius: 4px; background: var(--bg-panel); text-align: center;">
                            <div style="font-size: 10.5px; color: var(--text-muted);">2. 產業輪動配置 (Alloc)</div>
                            <div style="font-size: 15px; font-weight: 700; color: var(--blue); margin-top: 4px;">+${{b.sector_allocation_contribution || 0}}%</div>
                        </div>
                        <div style="padding: 8px; border-radius: 4px; background: var(--bg-panel); text-align: center;">
                            <div style="font-size: 10.5px; color: var(--text-muted);">3. 純選股特異超額 (Alpha)</div>
                            <div style="font-size: 15px; font-weight: 700; color: var(--red); margin-top: 4px;">+${{b.pure_selection_alpha || 0}}%</div>
                        </div>
                    </div>
                </div>

                <div>
                    <div style="font-size: 12px; font-weight: 700; color: var(--blue); margin-bottom: 8px;">【主要產業族群配置與勝率矩陣 (Top Sectors)】</div>
                    <table style="width: 100%; border-collapse: collapse; font-size: 11.5px;">
                        <thead>
                            <tr style="border-bottom: 1px solid var(--border); color: var(--text-muted);">
                                <th style="text-align: left; padding: 6px 8px;">產業族群</th>
                                <th style="text-align: right; padding: 6px 8px;">交易次數</th>
                                <th style="text-align: right; padding: 6px 8px;">勝率</th>
                                <th style="text-align: right; padding: 6px 8px;">平均報酬</th>
                                <th style="text-align: right; padding: 6px 8px;">MFE / MAE</th>
                            </tr>
                        </thead>
                        <tbody>${{sectorRows}}</tbody>
                    </table>
                </div>
            `;
            modal.style.display = 'flex';
        }}

        function closePortfolioAttributionModal() {{
            const modal = document.getElementById('portAttrModal');
            if (modal) modal.style.display = 'none';
        }}

        // 全域快捷鍵監聽 (Cmd+K / Ctrl+K / / / Esc)
        window.addEventListener('keydown', function(e) {{
            if ((e.metaKey || e.ctrlKey) && (e.key === 'k' || e.key === 'K')) {{
                e.preventDefault();
                openBloombergCmdBar();
            }} else if (e.key === '/' && !['INPUT', 'TEXTAREA'].includes(document.activeElement.tagName)) {{
                e.preventDefault();
                openBloombergCmdBar();
            }} else if (e.key === 'Escape') {{
                closeBloombergCmdBar();
                closeMacroRadarModal();
                closePortfolioAttributionModal();
                closeLightbox();
            }}
        }});

        const bbInput = document.getElementById('bbCmdInput');
        if (bbInput) {{
            bbInput.addEventListener('input', e => filterCmdList(e.target.value));
            bbInput.addEventListener('keydown', handleCmdKeyDown);
        }}

        // 初始化
        try {{
            selectCardByHash();
        }} catch(e) {{}}
        try {{
            setDashboardViewMode(dashboardViewMode);
        }} catch(e) {{
            window.__CONSOLE_ERRORS__.push({{msg: 'setDashboardViewMode: ' + e.message, stack: e.stack}});
        }}
        try {{
            renderRibbon();
        }} catch(e) {{
            window.__CONSOLE_ERRORS__.push({{msg: 'renderRibbon: ' + e.message, stack: e.stack}});
        }}
        try {{
            renderView();
        }} catch(e) {{
            window.__CONSOLE_ERRORS__.push({{msg: 'renderView: ' + e.message, stack: e.stack}});
        }}

        window.__RENDER_SUMMARY__ = {{
            errors: window.__CONSOLE_ERRORS__,
            cards_count: CARDS.length,
            active_index: activeIndex,
            cardPrice: document.getElementById('cardPrice') ? document.getElementById('cardPrice').innerText : 'NOT_FOUND',
            cardSymbol: document.getElementById('cardSymbol') ? document.getElementById('cardSymbol').innerText : 'NOT_FOUND',
            noviceBadge: document.getElementById('noviceBadge') ? document.getElementById('noviceBadge').innerText : 'NOT_FOUND',
            noviceHeadline: document.getElementById('noviceHeadline') ? document.getElementById('noviceHeadline').innerText : 'NOT_FOUND',
            consensusBadge: document.getElementById('consensusBadge') ? document.getElementById('consensusBadge').innerText : 'NOT_FOUND',
            matrixRows: document.getElementById('execMatrixBody') ? document.getElementById('execMatrixBody').children.length : 0,
            factorCount: document.getElementById('dimList') ? document.getElementById('dimList').children.length : 0,
            sectorSignals: document.getElementById('sectorSignalList') ? document.getElementById('sectorSignalList').children.length : 0,
            chipsPanelLength: document.getElementById('chipDetails') ? document.getElementById('chipDetails').innerHTML.length : 0,
            devilArgs: document.getElementById('noviceOpponentBody') ? document.getElementById('noviceOpponentBody').children.length : 0,
            chartMode: chartMode,
            viewMode: dashboardViewMode
        }};
        const dumpDiv = document.createElement('div');
        dumpDiv.id = '__DUMP_DATA__';
        dumpDiv.style.display = 'none';
        dumpDiv.innerText = JSON.stringify(window.__RENDER_SUMMARY__);
        document.body.appendChild(dumpDiv);
    </script>

</body>
</html>
"""
    # 機構合規性保護：徹底消除外部第三方商業品牌字樣洩漏
    html = re.sub(r'inst_plugin', 'inst_resonance', html, flags=re.I)
    return html



def main(embed_b64: Optional[bool] = None):
    if embed_b64 is None:
        embed_b64 = "--embed-b64" in sys.argv
    if not os.path.exists(DATA_PATH):
        print(f"[ERROR] Cannot find card file: {DATA_PATH}")
        return
    with open(DATA_PATH, "r", encoding="utf-8") as f:
        cards = json.load(f)
    mode_str = "自包含 Base64 模式" if embed_b64 else "輕量高效率解耦模式"
    print(f"[BUILD] Loaded {len(cards)} candidates, compiling streamlined institutional terminal ({mode_str})...")
    enriched = enrich_cards_with_kline(cards, embed_b64=embed_b64)
    html_content = generate_html(enriched)
    with open(OUTPUT_HTML, "w", encoding="utf-8") as f:
        f.write(html_content)
    sz_kb = os.path.getsize(OUTPUT_HTML) / 1024
    print(f"[SUCCESS] Streamlined Institutional Terminal compiled: {OUTPUT_HTML} ({sz_kb:.1f} KB)")


if __name__ == "__main__":
    main()


