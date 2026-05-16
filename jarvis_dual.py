#!/usr/bin/env python3
"""Entry point ligero. La lógica vive en el paquete `jarvis/` al lado."""

from __future__ import annotations

import sys
from pathlib import Path

# Asegura que el paquete sea importable corriendo este script desde cualquier cwd.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from jarvis.cli import main

if __name__ == "__main__":
    main()
