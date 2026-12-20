#!/usr/bin/env python3
"""discover_channels.py — CLI wrapper for :mod:`atf_dsp.discovery`.

Kept as a standalone script for `tools/build_model_topology.py` and manual use. The
implementation lives in the installed package so wheels do not depend on the repo's
`tools/` directory.

Usage: discover_channels.py <inflated_at01.h> [--json out.json]
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atf_dsp.discovery import discover, load, main, stage_indices  # noqa: E402,F401

if __name__ == "__main__":
    main()
