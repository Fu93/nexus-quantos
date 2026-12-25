# -*- coding: utf-8 -*-
"""
Wave 5 Flagship Polish & Architecture Contract Suite.

Verifies BrowserRouter /charts unblocking, Hamilton integer share conservation
in Almgren-Chriss execution trajectories, ECharts core tree-shaking, bilingual
README/Colab/benchmark artifacts, and OSS hygiene files.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_charts_spa_route_returns_200_html_not_static_redirect():
    """GET /charts must serve the React SPA HTML shell (BrowserRouter), never 307/404 from StaticFiles."""
    from fastapi.testclient import TestClient
    import app as app_mod

    client = TestClient(app_mod.app)
    resp = client.get("/charts", follow_redirects=False)
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")


@pytest.mark.parametrize("total_shares", [172_000, 343_000, 858_000, 1_716_000, 3_433_000])
def test_almgren_chriss_trajectory_exact_hamilton_share_conservation(total_shares):
    """Sum of slice trade_shares must equal total_shares exactly for every integer order size."""
    from core.optimal_execution_trajectory import OptimalExecutionTrajectoryEngine

    res = OptimalExecutionTrajectoryEngine.solve_trajectory(
        symbol="2330",
        total_shares=total_shares,
        side="SELL",
        price_override=2195.0,
        adv_override=34_000_000.0,
        vol_override=0.026,
    )
    assert sum(int(round(s.trade_shares)) for s in res.slices) == total_shares
    assert res.slices[-1].remaining_shares == 0.0


def test_frontend_uses_browser_router_and_tree_shaken_echarts_core():
    """Verify SPA migrated to BrowserRouter and EChart.tsx uses echarts/core tree-shaking."""
    main_tsx = (REPO_ROOT / "frontend" / "app" / "src" / "main.tsx").read_text(encoding="utf-8")
    assert "BrowserRouter" in main_tsx
    assert "HashRouter" not in main_tsx

    echart_tsx = (REPO_ROOT / "frontend" / "app" / "src" / "components" / "EChart.tsx").read_text(encoding="utf-8")
    assert "echarts/core" in echart_tsx
    assert "import * as echarts from 'echarts';" not in echart_tsx


def test_flagship_artifacts_colab_notebook_and_oss_templates_are_valid():
    """Verify benchmark report, bilingual README, Colab notebook JSON, and GitHub OSS templates."""
    bench = REPO_ROOT / "docs" / "BENCHMARK_REPORT.md"
    assert bench.is_file()
    bench_txt = bench.read_text(encoding="utf-8")
    assert "Hamilton Sum Conserved" in bench_txt
    assert "| FAIL |" not in bench_txt

    assert (REPO_ROOT / "README.zh-TW.md").is_file()
    assert (REPO_ROOT / ".github" / "dependabot.yml").is_file()
    assert (REPO_ROOT / ".github" / "CODEOWNERS").is_file()
    assert (REPO_ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md").is_file()
    assert (REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml").is_file()

    nb = json.loads((REPO_ROOT / "examples" / "nexus_quantos_tour.ipynb").read_text(encoding="utf-8"))
    assert nb.get("nbformat") == 4
    assert len(nb.get("cells", [])) >= 4
