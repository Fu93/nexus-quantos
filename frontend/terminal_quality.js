// The API recomputes the score from archived MOPS statements. A partial or
// mismatched response must never leave a score attached to the wrong quote.
(() => {
  "use strict";
  const fields = [
    "positive_roa", "positive_ocf", "roa_improving", "accruals_quality", "lower_leverage",
    "higher_liquidity", "no_dilution", "higher_gross_margin", "higher_asset_turnover",
  ];
  const number = Number.isFinite;
  function verified(d) {
    const q = d.quarterly_quality, f = q?.details;
    if (!q || !q.issuer || q.issuer !== d.code || !q.as_of || q.as_of !== d.price_date ||
        !/^\d{4}Q[1-4]$/.test(q.period) || !number(q.roe) || q.roe !== d.roe_pct ||
        !number(q.previous_roe) || !Number.isInteger(q.checks) || f?.source !== "MOPS" ||
        f.unit !== "TWD_THOUSANDS" || !["parent", "total"].includes(f.basis) ||
        ![f.profit, f.beginning, f.ending].every(number) || f.beginning <= 0 || f.ending <= 0 ||
        !f.checks || Object.keys(f.checks).length !== fields.length) return false;
    const roe = (f.profit / ((f.beginning + f.ending) / 2)) * 400;
    if (!number(roe) || Math.abs(roe - q.roe) > 0.000500001) return false;
    let score = 0;
    for (const key of fields) {
      const row = f.checks[key];
      if (!Array.isArray(row) || row.length !== 3 || !number(row[0]) || !number(row[1])) return false;
      const [a, b, pass] = row;
      const ok = key === "lower_leverage" ? a < b : key === "no_dilution" ? a <= b : a > b;
      if (ok !== pass) return false;
      if (ok) score++;
    }
    return score === q.checks;
  }
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function render(root, d, t) {
    root.hidden = true;
    root.replaceChildren();
    if (!verified(d)) return false;
    const q = d.quarterly_quality, f = q.details;
    const details = el("details");
    const summary = el("summary");
    summary.append(el("strong", q.period + " · " + t("財務檢查", "Financial checks") + " " + q.checks + "/9"),
                   el("span", t("試算明細", "Calculation")));
    details.append(summary);
    const body = el("div");
    const amount = v => v.toLocaleString("en-US", {maximumFractionDigits: 3});
    const basis = f.basis === "parent" ? t("歸屬母公司業主", "Parent shareholders") : t("合併總額", "Consolidated totals");
    body.append(
      el("strong", t("單季年化 ROE", "Annualized ROE") + " " + q.roe.toFixed(3) + "% · " +
          t("上季", "Prior quarter") + " " + q.previous_roe.toFixed(3) + "%"),
      el("p", "MOPS · " + basis + " · " + t("金額單位為新台幣千元", "Amounts in NT$ thousands")),
      el("p", t("單季淨利 × 4 ÷ 期初與期末權益平均", "Quarterly profit × 4 ÷ mean opening and closing equity")),
      el("p", amount(f.profit) + " × 4 ÷ ((" + amount(f.beginning) + " + " + amount(f.ending) + ") ÷ 2)", "des-formula"),
      el("p", t("左側為當季，右側為上季、零或當季淨利。達標項目數不代表勝率。",
                "Current quarter on the left. The reference is last quarter, zero or current net income. This count is not a win rate."))
    );
    const labels = [
      t("資產報酬率為正", "Positive return on assets"),
      t("營業現金流為正", "Positive operating cash flow"),
      t("資產報酬率上升", "Higher return on assets"),
      t("營業現金流高於淨利", "Operating cash flow above net income"),
      t("長期借款減少", "Lower long-term borrowings"),
      t("流動比率上升", "Higher current ratio"),
      t("普通股股本未增加", "No increase in common share capital"),
      t("毛利率上升", "Higher gross margin"),
      t("資產周轉率上升", "Higher asset turnover"),
    ];
    const list = el("ul");
    fields.forEach((key, i) => {
      const [a, b, pass] = f.checks[key];
      const pct = key.includes("roa") || key === "higher_gross_margin";
      const ratio = key === "higher_liquidity" || key === "higher_asset_turnover";
      const format = v => pct ? (v * 100).toFixed(3) + "%" : ratio ? v.toFixed(4) + "×" : amount(v);
      const exact = a !== b && format(a) === format(b);
      const show = v => exact ? String(v) : format(v);
      const item = el("li");
      item.append(el("span", labels[i]),
                  el("b", pass ? t("通過", "Pass") : t("未過", "Fail"), pass ? "des-pass" : "des-fail"),
                  el("span", show(a) + (a === b ? " = " : a < b ? " < " : " > ") + show(b), "des-pair"));
      list.append(item);
    });
    body.append(list);
    details.append(body);
    root.append(details);
    root.hidden = false;
    return true;
  }
  window.QuantosQuality = Object.freeze({render});
})();
