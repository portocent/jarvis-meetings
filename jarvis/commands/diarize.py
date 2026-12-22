"""Speaker diarization and labeling command handlers."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

    from ..config import Config


def handle_label_speakers(cfg: Config, args: argparse.Namespace) -> None:
    from ..label_speakers import label_speakers_cli

    label_speakers_cli(
        cfg.paths.sessions_dir,
        args.label_speakers,
        people_path=cfg.paths.resolve_people_file(),
        cfg=cfg,
    )
    sys.exit(0)


def handle_reprocess_pyannote(cfg: Config, args: argparse.Namespace) -> None:
    from ..config import setup_cuda_libs
    from ..reprocess import reprocess_session_with_pyannote

    cuda_paths = setup_cuda_libs()
    if cuda_paths:
        print(f"🔧 CUDA libs added to LD_LIBRARY_PATH ({len(cuda_paths)} paths).")

    try:
        reprocess_session_with_pyannote(
            cfg=cfg,
            session_id=args.reprocess_pyannote,
            printer=print,
        )
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)
    except RuntimeError as e:
        print(f"❌ {e}")
        sys.exit(1)
    sys.exit(0)


def handle_reprocess_whisperx(cfg: Config, args: argparse.Namespace) -> None:
    from ..config import setup_cuda_libs
    from ..reprocess import reprocess_session_with_whisperx

    cuda_paths = setup_cuda_libs()
    if cuda_paths:
        print(f"🔧 CUDA libs added to LD_LIBRARY_PATH ({len(cuda_paths)} paths).")

    try:
        outputs = reprocess_session_with_whisperx(
            cfg=cfg,
            session_id=args.reprocess_whisperx,
            lang_override=args.lang,
            printer=print,
        )
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)
    sys.exit(0 if outputs else 1)
