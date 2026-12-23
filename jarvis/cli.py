"""Jarvis CLI entry point.

Flow:
  1. Parse args (all optional).
  2. (If interactive) ask for language with default `es`.
  3. Configure CUDA libs (no-op on macOS/Windows or without GPU).
  4. Detect audio devices + active window + source app.
  5. Start DualCapture (two ffmpeg). Live Transcriber is skipped when
     `--mode single` + `--diarize whisperx` (GPU stays idle until close).
  6. Wait for Ctrl+C, then WhisperX (or live drain + diarize) writes outputs.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .cli_args import parse_args
from .cli_modes import run_config_mode, run_early_mode
from .config import Config
from .configfile import (
    apply_config_data,
    load_config_file,
)
from .record_session import finish_recording, prepare_recording, run_recording


def resolve_config(args: argparse.Namespace) -> tuple[Config, Path | None, list[str]]:
    cfg = Config()
    config_path = Path(args.config).expanduser() if getattr(args, "config", None) else None
    try:
        config_data, resolved = load_config_file(config_path)
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)
    file_warnings = apply_config_data(cfg, config_data)
    return cfg, resolved, file_warnings


def main() -> None:
    # Some of jarvis' heavy imports (sounddevice/portaudio's audio backend
    # init, torch/cudnn loading CUDA symbols, the global hotkey listener)
    # tend to flip stdin's iflag/lflag and leave the TTY without ICRNL —
    # symptom on exit: `Enter` shows up as `^M` and the prompt looks broken
    # until the user runs `stty sane`/`reset`. We snapshot the TTY state
    # here and restore it via atexit so the user's terminal is always
    # returned to whatever they had before invoking the CLI. Works for
    # normal exits, sys.exit(), and uncaught exceptions; the no-TTY case
    # (pipes, CI, redirects) is a safe no-op inside the helpers.
    import atexit

    from .label_speakers import _ensure_cooked_tty, _restore_tty

    _tty_state = _ensure_cooked_tty()
    if _tty_state is not None:
        atexit.register(_restore_tty, _tty_state)

    args = parse_args()
    run_early_mode(args)
    cfg, resolved, file_warnings = resolve_config(args)
    run_config_mode(args, cfg)
    run = prepare_recording(args, cfg, resolved, file_warnings)
    try:
        run_recording(run)
    finally:
        finish_recording(run)


if __name__ == "__main__":
    main()
