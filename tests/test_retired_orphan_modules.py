# -*- coding: utf-8 -*-
"""
Retired-orphan regression guard (2026-10-18)
============================================

AUDIT B-01 found four modules in the live tree with no importer at all.
Each was either a duplicate of a better canonical implementation or a
second configuration / data path. They now live in
``_archive/retired/taiwan_strategy_legacy_20261018`` and must not quietly
reappear under ``taiwan_strategy/`` where the next maintainer would assume
they are active.

The canonical replacements are asserted here too, so "removed the orphan"
does not turn into "removed the capability".
"""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

RETIRED_PATHS = (
    "taiwan_strategy/analysis/mae_analysis.py",
    "taiwan_strategy/data/dal.py",
    "taiwan_strategy/factory.py",
    "taiwan_strategy/live/oms.py",
)

RETIRED_MODULES = (
    "taiwan_strategy.analysis.mae_analysis",
    "taiwan_strategy.data.dal",
    "taiwan_strategy.factory",
    "taiwan_strategy.live.oms",
)


@pytest.mark.parametrize("rel_path", RETIRED_PATHS)
def test_retired_orphan_files_are_not_in_live_tree(rel_path):
    assert not (ROOT / rel_path).exists(), (
        f"{rel_path} was retired on 2026-10-18 because it had no importer and "
        "duplicated a canonical implementation; do not reintroduce it as a "
        "parallel path. See _archive/retired/taiwan_strategy_legacy_20261018/."
    )


@pytest.mark.parametrize("module_name", RETIRED_MODULES)
def test_retired_orphan_modules_are_not_importable(module_name):
    try:
        spec = importlib.util.find_spec(module_name)
    except ModuleNotFoundError:
        spec = None
    assert spec is None, (
        f"{module_name} is still importable from the live tree"
    )


def test_factory_yaml_was_retired_with_its_only_reader():
    assert not (ROOT / "taiwan_strategy/config/strategy_config.yaml").exists(), (
        "strategy_config.yaml had exactly one reader (taiwan_strategy/factory.py); "
        "keeping the YAML alone would preserve a dead second configuration source"
    )


def test_canonical_replacements_remain_available():
    from core.empirical_tracker import EmpiricalTracker
    from core.oms.risk_gate import PreTradeRiskGate
    from core.oms.router import PaperBrokerClient, UnifiedBrokerRouter
    from core.portfolio_attribution import PortfolioAttributionEngine
    from core.short_picks import persist_short_signals

    assert EmpiricalTracker is not None
    assert PortfolioAttributionEngine is not None
    assert PreTradeRiskGate is not None
    assert PaperBrokerClient is not None
    assert UnifiedBrokerRouter is not None
    assert callable(persist_short_signals)
