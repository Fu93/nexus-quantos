# -*- coding: utf-8 -*-
"""
tests/test_terminal_panel_load_behavior.py
================================================================================
Behavioral pin for the shared panel load contract in frontend/terminal.html.

The static contract test proves every loader *calls* loadSymbolPanel. This one
executes the primitive itself under Node with a tiny fake DOM, so the guarantees
are tested rather than inferred:

1. a failed load clears the panel's registered fields and shows the reason;
2. a successful payload that omits a field does not inherit the old value;
3. a response that resolves after the user switched symbol never paints.

Node is part of the frontend toolchain but not of the Python test environment, so
the test skips (never passes silently) when node is unavailable.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

WORKSPACE = Path(__file__).resolve().parents[1]
TERMINAL_HTML = WORKSPACE / "frontend" / "terminal.html"

JS_HARNESS = r"""
// ---- minimal DOM -----------------------------------------------------------
class FakeEl {
  constructor(id) {
    this.id = id; this.textContent = ""; this.innerHTML = ""; this.style = {};
    this.children = []; this.attrs = {}; this.className = ""; this.parent = null;
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  replaceChildren(...children) { this.children = children; }
  appendChild(child) { this.children.push(child); child.parent = this; return child; }
  remove() {
    if (this.parent) this.parent.children = this.parent.children.filter(c => c !== this);
  }
  querySelectorAll(sel) {
    if (!String(sel).includes(".panel-unavailable")) return [];
    const key = String(sel).match(/data-panel-key="([^"]+)"/);
    return this.children.filter(c =>
      c.className === "panel-unavailable" && (!key || c.attrs["data-panel-key"] === key[1]));
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
const store = new Map();
function elem(id) {
  if (!store.has(id)) store.set(id, new FakeEl(id));
  return store.get(id);
}
global.document = { getElementById: (id) => elem(id), createElement: () => new FakeEl() };
let currentSymbol = "2330";
let currentInstrumentKind = "";
const warnings = [];
console.warn = (...args) => warnings.push(args.join(" "));

function assert(cond, msg) {
  if (!cond) { console.error("FAIL: " + msg); process.exitCode = 1; }
  else { console.log("ok: " + msg); }
}

// ---- tests -----------------------------------------------------------------
(async () => {
  global.fetch = async () => ({
    ok: false, status: 500,
    json: async () => ({ reason: "MARGIN_DATA_UNAVAILABLE", detail: "no verifiable OHLCV" })
  });

  for (const [key, table, message] of [
    ["rev", "revTableBody", "尚無月營收紀錄"],
    ["chip", "chipTableBody", "尚無分點買賣明細"]
  ]) {
    elem(table).innerHTML = "<tr><td>STALE</td></tr>";
    resetPanelFields(key);
    const rendered = elem(table).innerHTML;
    assert(rendered.includes(message) && !rendered.includes("STALE"),
      key + " replaces the previous symbol's rows with its own empty state");
  }

  elem("marginMmrBadge").textContent = "MMR: 196.7%";
  elem("marginCurrentPrice").textContent = "$2405.00";
  elem("marginAvgCost").textContent = "$2037.28";
  elem("marginPrincipal").textContent = "$999.9";
  let painted = false;
  await loadSymbolPanel("margin", "2330", () => panelJson("/x"), () => { painted = true; });

  assert(!painted, "failed load never calls paint");
  assert(elem("marginMmrBadge").textContent === "--", "failed load clears MMR");
  assert(elem("marginCurrentPrice").textContent === "--", "failed load clears price");
  assert(elem("marginAvgCost").textContent === "--", "failed load clears cost");
  assert(elem("marginPrincipal").textContent === "--", "failed load clears principal");
  const view = elem("panelMarginView");
  const overlay = view.children.find(c => c.className === "panel-unavailable");
  assert(!!overlay, "failed load marks the pane unavailable");
  assert(overlay && overlay.innerHTML.includes("MARGIN_DATA_UNAVAILABLE"),
    "overlay carries the machine reason");
  assert(overlay && overlay.innerHTML.includes("2330"),
    "overlay names the symbol it belongs to");

  // A successful payload that omits a field must not inherit the old value.
  global.fetch = async () => ({
    ok: true, status: 200, json: async () => ({ status: "success", ladder: {}, profile: {} })
  });
  elem("marginPrincipal").textContent = "$999.9";
  await loadSymbolPanel("margin", "2330", () => panelJson("/x"), () => {
    elem("marginMmrBadge").textContent = "MMR: 123.4%";
  });
  assert(elem("marginPrincipal").textContent === "--",
    "omitted field is reset, not inherited from the previous payload");
  assert(elem("marginMmrBadge").textContent === "MMR: 123.4%", "painted field survives");
  assert(view.children.every(c => c.className !== "panel-unavailable"),
    "success clears the unavailable overlay");

  // A response arriving after a symbol switch must not paint.
  const pending = loadSymbolPanel("margin", "2330", () => panelJson("/x"), () => {
    elem("marginMmrBadge").textContent = "STALE";
  });
  currentSymbol = "00631L";
  await pending;
  assert(elem("marginMmrBadge").textContent !== "STALE",
    "late response for the previous symbol is discarded");
  assert(warnings.length === 0, "expected refusals do not warn on the console");
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required for the JS harness")
def test_failed_load_clears_previous_symbol_values(tmp_path):
    primitive = TERMINAL_HTML.with_name("terminal_panels.js").read_text(encoding="utf-8")
    assert "loadSymbolPanel" in primitive and "panelJson" in primitive

    harness = tmp_path / "panel_contract.js"
    locale = TERMINAL_HTML.with_name("terminal_locale.js").read_text(encoding="utf-8")
    harness.write_text(
        locale + "\nconst deskText = QuantosLocale.translator('zh-TW');\n" + primitive + "\n" + JS_HARNESS,
        encoding="utf-8",
    )

    result = subprocess.run(
        ["node", str(harness)],
        cwd=str(WORKSPACE),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"harness failed:\n{result.stdout}\n{result.stderr}"
    assert "FAIL:" not in result.stdout, result.stdout
    assert result.stdout.count("ok: ") >= 11, result.stdout
