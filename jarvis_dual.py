#!/usr/bin/env python3
"""Lightweight entry point. The real logic lives in the `jarvis/` package next to it."""

from __future__ import annotations

import sys
from pathlib import Path

# Make the package importable when running this script from any cwd.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from jarvis.cli import main

if __name__ == "__main__":
    main()
