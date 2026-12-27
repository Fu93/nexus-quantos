#!/usr/bin/env python3
"""Display the same dated stock screen in the main and standalone CLIs."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.card_publication import CardSnapshot, check_export, export_json, scan_record
from core.data_router import _offline
from core.decision_policy import last_closed_session, quarter_summary
from core.funnel_screener import InstitutionalFunnelScreener
from core.novice_formatter import NoviceViewFormatter
from core.paths import RUNTIME_ROOT


def _value(number, unit=""):
    return f"{number:,.2f}{unit}" if number is not None else "無資料"


def print_decision_report(rows, view="both"):
    if not rows:
        print("掃描完成，沒有標的符合本次條件。")
        return
    for index, row in enumerate(rows, 1):
        card = row["decision_card"]
        raw = card["raw_data"]
        info, plan = raw["funnel"], raw.get("plan") or {}
        if view in ("novice", "both"):
            print(NoviceViewFormatter.format_cli_novice_card(card))
        if view not in ("pro", "both"):
            continue
        print(f"\n{index}. {row['code']}{row['board']} {row['name']}  •  {row['data_date']}"
              f"  •  收盤 {_value(row['close'])} 元  •  {row['track_type']}")
        coverage = (raw.get("evidence") or {}).get("observed_weight")
        share = f"{coverage:.1%}" if type(coverage) in (int, float) and 0 <= coverage <= 1 else "無資料"
        print(f"研究分數 {card['confidence']:.1f}/100  •  原始權重覆蓋 {share}，未估計勝率")
        print(f"動能 {info['momentum_score']:.1f}/100  •  動能資料覆蓋 "
              f"{info['observed_points']}/{info['possible_points']} 點")
        print(f"MA20 {_value(info['ma20'])}  •  MA60 {_value(info['ma60'])}"
              f"  •  成交量相對前五日均量 {_value(info['volume_to_prior_5d'], ' 倍')}"
              f"  •  五日相對加權指數 {_value(info['rs_vs_taiex_5d_pp'], ' 個百分點')}")
        basis = {"annualized": "年化估計", "ytd": "年初至今"}.get(info["eps_basis"], "")
        print(f"{info['eps_period']} {basis} EPS {_value(info['eps'], ' 元')}"
              f"  •  {info['revenue_month']} 營收年增 {_value(info['revenue_yoy_pct'], '%')}"
              f"  •  近五日法人合計 {_value(info['inst_5d_lots'], ' 張')}")
        quarter = quarter_summary(row["code"], row["data_date"], raw)
        if quarter:
            values = [quarter["period"]]
            if quarter["roe"] is not None:
                values.append(f"單季年化 ROE {quarter['previous']:.3f}% → {quarter['roe']:.3f}%")
            if quarter["fscore"] is not None:
                values.append(f"季度財務檢查 {quarter['fscore']}/9")
            print("  •  ".join(values))
        if row["track_type"] == "ACTIVE" and plan.get("entry_allowed") is True:
            low, high = card["entry_range"]
            print(f"模擬區間 {low:.2f}–{high:.2f}  •  停損 {card['stop_loss']:.2f}"
                  f"  •  目標 {card['take_profit']:.2f}  •  上緣淨報酬風險比 {card['rr_limit']:.2f}")
            print(f"資金上限 {plan['max_allocation_pct']:.2f}%  •  帳戶風險上限 {plan['account_risk_pct']:.3f}%"
                  f"  •  組合模型權重 {_value(row['portfolio_weight_pct'], '%')}")
        else:
            reason = "、".join(plan.get("reasons") or []) or raw.get("masked_notice") or card.get("verdict")
            print(f"僅供觀察 • 新增部位預算 0% • {reason or '無有效進場計畫'}")
            if view == "pro":
                from core.regime_sizing_engine import pause_explanation, verified_pause
                if explanation := pause_explanation(verified_pause(raw)):
                    print(explanation)


def _rows(results, session):
    rows = []
    for item in results["top_picks"]:
        row = scan_record(item.decision_card, session)
        if item.track_type == "LOWBASE" and row["track_type"] != "ACTIVE":
            row["track_type"] = "LOWBASE"
        if item.track_type != row["track_type"]:
            raise ValueError(f"{item.code} 最終狀態已改變，請重新掃描")
        row["name"] = item.name
        if row["track_type"] == "ACTIVE":
            row["portfolio_weight_pct"] = item.portfolio_weight_pct
        rows.append(row)
    return rows


def execute(args, directory, *, standalone=False):
    import ops

    if getattr(args, "watchdog", False) and _offline():
        raise ValueError("離線模式無法啟動盤中行情監控")
    if args.export:
        check_export(directory, args.export, allow_source=not standalone)
    if not (getattr(args, "offline", False) and _offline()):
        ops.check_time(14, 30, getattr(args, "force", False))
    session = last_closed_session()
    screener = InstitutionalFunnelScreener(
        min_price=getattr(args, "min_price", 15.), min_shares=getattr(args, "min_lots", 500.) * 1000.,
    )
    results = screener.run_funnel(
        target_tier3=getattr(args, "tier3", 40), top_k=args.top, codes=getattr(args, "codes", None),
    )
    if session != last_closed_session():
        raise RuntimeError("掃描跨越收盤時間，請重新執行")
    rows = _rows(results, session)
    if not standalone or args.watchdog:
        from core.scan_review import review_for
        snapshot = CardSnapshot.publish(directory, rows, review=review_for(results))
        if args.export and not standalone:
            snapshot.export(args.export)
        full = snapshot.refresh_views()
        print("已更新決策圖表。" if full else "已更新研究清單，可在 /decision 查看摘要。")
    if standalone and args.export:
        # Preserve the standalone envelope and its original top-level fields.
        from core.market_time import market_now
        export_json(args.export, {
            "timestamp": market_now().isoformat(timespec="seconds"), "as_of": results["as_of"],
            "stats": {**{f"tier{i}": results[f"tier{i}_total"] for i in range(1, 5)},
                      "elapsed_s": results["total_elapsed_s"], "active": results["active_total"]},
            "exclusions": results["exclusions"], "warnings": results["warnings"],
            "top_picks": [
                {**row, **{k: row["decision_card"].get(k) for k in (
                    "action", "confidence", "entry_range", "stop_loss", "take_profit", "rr_ratio",
                )}} for row in rows
            ],
        })
    print_decision_report(rows, view=getattr(args, "view", "both"))
    if args.export:
        print(f"已匯出 {len(rows)} 筆至 {args.export}")
    if getattr(args, "watchdog", False) and rows:
        cmd = Path(__file__).with_name("intraday_watchdog.py")
        subprocess.run([sys.executable, str(cmd), "--codes", ",".join(x["code"] for x in rows)], check=True)
    return rows


def main():
    parser = argparse.ArgumentParser(description="台股普通股篩選與模擬情境")
    parser.add_argument("--top", type=int, default=5, help="輸出上限，包含觀察股")
    parser.add_argument("--tier3", type=int, default=35, help="動能篩選名額")
    parser.add_argument("--codes", help="逗號分隔的普通股代號")
    parser.add_argument("--min-price", type=float, default=15., help="最低股價（元）")
    parser.add_argument("--min-lots", type=float, default=500., help="最低成交量（張）")
    parser.add_argument("--view", choices=["novice", "pro", "both"], default="both")
    parser.add_argument("--force", action="store_true", help="略過執行時間檢查，仍須具備已收盤資料")
    parser.add_argument("--export", default="", help="匯出含統計的 JSON 報告")
    parser.add_argument("--watchdog", action="store_true", help="更新決策清單並啟動盤中監控")
    args = parser.parse_args()
    try:
        execute(args, RUNTIME_ROOT / "reports", standalone=True)
    except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"掃描未完成 • {exc}\n")


if __name__ == "__main__":
    main()
