"""Entry point for `python -m jarvis`.

The real implementation lives in `jarvis.cli`. This module exists so the
bash wrapper at the repo root can do `exec python -m jarvis "$@"` without
needing a separate top-level script file.
"""

from __future__ import annotations

from jarvis.runtime_env import apply_darwin_dyld_for_torchcodec

apply_darwin_dyld_for_torchcodec()

from jarvis.cli import main

if __name__ == "__main__":
    main()
