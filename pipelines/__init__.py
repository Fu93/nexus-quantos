# -*- coding: utf-8 -*-
"""
pipelines/ — Domain technical analysis, scanner, validation & operational pipeline modules.
Ensures both repository root and pipelines/ package directory are available on sys.path
for seamless intra-pipeline and cross-package imports.
"""
import os
import sys

_PIPELINES_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_PIPELINES_DIR)
for _p in (_PIPELINES_DIR, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)
