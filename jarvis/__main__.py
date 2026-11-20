"""Entry point for `python -m jarvis`.

The real implementation lives in `jarvis.cli`. This module exists so the
bash wrapper at the repo root can do `exec python -m jarvis "$@"` without
needing a separate top-level script file.
"""

from __future__ import annotations

from jarvis.runtime_env import apply_darwin_dyld_for_torchcodec

apply_darwin_dyld_for_torchcodec()

# Enable GNU readline-style line editing in every `input()` of the process
# (arrow keys to move the cursor, Home/End, Ctrl+A/E, Up/Down history within
# the same prompt, etc.). Python's `input()` and `rich.prompt.Prompt.ask`
# both call the built-in `input()` underneath, so a single import covers
# every interactive prompt in the CLI (--label-speakers `name <X>`, the
# end-of-session title prompt, the language picker, etc.). Without this,
# editing requires erasing back to the typo — the symptom the user reported.
# Wrapped in try/except so native Windows (no `readline` in stdlib) still
# works; the editing degrades gracefully there, which is its baseline anyway.
try:
    import readline  # noqa: F401
except ImportError:
    pass

from jarvis.cli import main  # noqa: E402  (after the readline import above)

if __name__ == "__main__":
    main()
