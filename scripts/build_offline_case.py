"""Build the public walkthrough as one offline HTML file from a checkout.

Only the published files below are included. No browser, package install,
network request, local portfolio or report directory is needed.
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs" / "site"
TABLES = ("case-decisions.csv", "case-exits.csv", "case-daily.csv", "case-universe.csv", "holdout_daily.csv",
          "holdout_fills.csv", "holdout_opening.csv", "holdout_inputs.csv", "holdout_exclusions.csv",
          "split/holdout_daily.csv", "split/holdout_fills.csv",
          "auction/orders.csv", "auction/controls.csv", "auction/daily.csv", "auction/fills.csv",
          "auction/depth-samples.csv", "auction/action_terms.csv", "auction/events.csv", "auction/claims.csv",
          "auction/constraints.csv", "auction/inventory.csv", "auction/participation.csv")
CHARTS = tuple(f"{code}.{lang}.png" for code in ("2330", "2603") for lang in ("en", "zh"))
REPORTS = ("2330_interactive.html", "2330.en.html", "2603.zh.html", "2603.en.html", "portfolio.html")
SCREENS = tuple(f"replay_{view}_{lang}.png"
                for view in ("overview", "decisions", "ticket") for lang in ("en", "zh"))
WORKSPACES = tuple(f"{view}-{lang}.png"
                   for view in ("terminal", "terminal-soft", "market", "command", "phone", "studio", "research", "data")
                   for lang in ("en", "zh"))
SCRIPTS = ("case.js", "holdout.js", "split/holdout.js", "auction/auction.js", "auction/depth.js", "research.js", "site.js")
MARKER = "<!-- QuantOS standalone research case -->"


def encode(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Missing local asset {path.name}")
    return base64.b64encode(path.read_bytes()).decode("ascii")


def styles():
    css = (SITE / "site.css").read_text(encoding="utf-8")
    font = re.compile(r"url\(fonts/([A-Za-z0-9_-]+\.woff2)\)")
    css = font.sub(lambda m: "url(data:font/woff2;base64," + encode(SITE / "fonts" / m[1]) + ")", css)
    if re.search(r"url\((?!data:)", css) or "</style" in css.lower():
        raise ValueError("Unexpected external style dependency")
    license_text = (SITE / "fonts" / "OFL-IBM-PLEX-LICENSE.txt").read_text(encoding="utf-8")
    return css + "\n/* " + license_text.replace("*/", "* /") + " */\n"


def build():
    html = (SITE / "index.html").read_text(encoding="utf-8")
    if set(re.findall(r'href="([^"]+\.csv)" download', html)) != set(TABLES):
        raise ValueError("Update the list of downloadable tables")
    if tuple(re.findall(r'<script defer src="([^"]+)"></script>', html)) != SCRIPTS:
        raise ValueError("Check the script load order")
    html = re.sub(r'<script defer src="[^"]+"></script>', "", html)
    html = html.replace('<link rel="stylesheet" href="site.css">', "<style>" + styles() + "</style>")
    html = html.replace("mark.svg", "data:image/svg+xml;base64," + encode(SITE / "mark.svg"))
    files = {name: encode(SITE / name) for name in TABLES + REPORTS + CHARTS}
    files.update({name: encode(ROOT / "docs" / "assets" / name) for name in SCREENS})
    files.update({name: encode(ROOT / "docs" / "showcase" / name) for name in WORKSPACES})
    setup = """(() => {
  const files = Object.create(null);
  for (const [name, source] of Object.entries(""" + json.dumps(files, separators=(",", ":")) + """)) {
    const type = name.endsWith(".png") ? "image/png"
      : name.endsWith(".csv") ? "text/csv;charset=utf-8" : "text/html;charset=utf-8";
    const bytes = Uint8Array.from(atob(source), c => c.charCodeAt(0));
    files[name] = URL.createObjectURL(new Blob([bytes], {type}));
  }
  window.QUANTOS_CASE_FILES = files;
  document.querySelectorAll("a[download]").forEach(link => {
    const name = link.getAttribute("href");
    if (files[name]) {
      link.download = name.replace("/", "-");
      link.href = files[name];
    }
  });
})();"""
    scripts = [setup, *((SITE / name).read_text(encoding="utf-8") for name in SCRIPTS)]
    if any("</script" in script.lower() for script in scripts):
        raise ValueError("Unexpected script terminator")
    html = html.replace("</body>", "\n".join("<script>" + s + "</script>" for s in scripts) + "\n</body>")
    if re.search(r'<(?:script|img|link)\b[^>]*\s(?:src|href)="(?!data:)', html):
        raise ValueError("Unbundled asset")
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8").replace("--", "–")
    return html.replace("<!doctype html>", "<!doctype html>\n" + MARKER) + "\n<!--\n" + license_text + "-->\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("reports/QuantOS-demo.html"))
    args = parser.parse_args()
    out = args.out
    if not (SITE / "index.html").is_file():
        parser.error("Run this script from a source checkout containing docs/site")
    sys.path.insert(0, str(ROOT))
    from tools.offline_report import publish
    try:
        publish(out, ("<!doctype html>\n" + MARKER + "\n").encode(), build())
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"{out} · {len(TABLES)} CSV · {len(REPORTS)} reports · {len(CHARTS)} PNG charts · {len(SCREENS) + len(WORKSPACES)} screenshots")


if __name__ == "__main__":
    main()
