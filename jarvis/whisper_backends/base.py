"""Abstract :class:`WhisperBackend` + factory.

``Transcriber`` never imports faster-whisper or mlx-whisper directly: it goes
through this interface so the backend can be swapped without touching the
streaming pipeline, the hallucination filter, the rolling-prompt builder or
the metrics counters.
"""

from __future__ import annotations

import importlib.util
import sys
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..config import WhisperConfig


@dataclass
class BackendSegment:
    """Single transcription segment as returned by any backend.

    The three decoder signals (``no_speech_prob``, ``avg_logprob``,
    ``temperature``) are surfaced because Jarvis filters and instruments
    on top of them in :class:`jarvis.transcribe.Transcriber`. Backends
    that cannot produce one of these set a sentinel value:

    - ``no_speech_prob``: 0.0  (the filter will then never trigger)
    - ``avg_logprob``:    0.0  (idem)
    - ``temperature``:    0.0  (no fallback tracked)
    """

    start: float
    end: float
    text: str
    no_speech_prob: float = 0.0
    avg_logprob: float = 0.0
    temperature: float = 0.0


class WhisperBackend(ABC):
    """Contract :class:`jarvis.transcribe.Transcriber` consumes.

    Lifecycle:

        backend = make_backend(cfg.whisper)
        backend.load()                      # may block: download + warm-up
        backend.detect_language(wav_path)   # only when cfg.language == "auto"
        for chunk in queue:
            for seg in backend.transcribe(chunk_path, language=..., ...):
                ...
        backend.unload()                    # before diarization re-pass
    """

    # Populated by `load()`; used for the device banner and for deciding
    # whether to apply CPU-only tuning (cpu_threads etc.).
    device: str = "?"
    compute_type: str = "?"
    # Human label for the banner ("faster-whisper", "mlx-whisper", ...).
    name: str = "whisper"

    @abstractmethod
    def load(self) -> None:
        """Load the model into memory and finalize ``device`` / ``compute_type``."""

    @abstractmethod
    def detect_language(self, audio_path: Path) -> str:
        """Return ``"es"`` or ``"en"`` for the given clip.

        Used only when ``cfg.whisper.language == "auto"``. Backends without a
        cheap separate detector may fall back to ``"es"`` (current Jarvis
        default before the first transcribed chunk lands).
        """

    @abstractmethod
    def transcribe(
        self,
        audio_path: Path,
        *,
        language: str,
        initial_prompt: str | None,
        beam_size: int,
        temperatures: list[float],
        log_prob_threshold: float,
        compression_ratio_threshold: float,
        no_speech_threshold: float,
        vad_min_silence_ms: int,
    ) -> Iterable[BackendSegment]:
        """Run Whisper on ``audio_path`` and yield :class:`BackendSegment`.

        Implementations MUST honor ``language`` (no auto-detect inside the
        call; the caller has already resolved it) and SHOULD pass through
        the decoder thresholds. ``vad_min_silence_ms`` only applies if the
        underlying engine has an integrated VAD; capture-side VAD already
        runs upstream so it is fine to ignore this hint.
        """

    @abstractmethod
    def unload(self) -> dict:
        """Free the model and report ``{"freed_mb": float, "device": str}``.

        Called BEFORE diarization so two heavyweight models do not fight
        for VRAM/RAM. Backends that cannot measure freed bytes return
        ``freed_mb=0.0``; the unload itself must still happen.
        """


def _autodetect_backend() -> str:
    """Return ``"mlx"`` only when running on macOS with mlx-whisper available.

    We use :func:`importlib.util.find_spec` rather than ``import`` because the
    ``mlx_whisper`` package executes Metal initialization at import time
    (``@mx.compile`` decorators in ``decoding.py``) and would raise
    ``RuntimeError: No Metal device available`` in headless / sandboxed /
    virtualized macOS sessions — taking the whole CLI down with it even when
    the user wanted ``faster``. A spec-only check is cheap, side-effect free,
    and good enough for "auto": if the actual import later fails when MLX is
    explicitly requested, :class:`MlxWhisperBackend.load` produces a clear
    actionable error.
    """
    if sys.platform != "darwin":
        return "faster"
    if importlib.util.find_spec("mlx_whisper") is None:
        return "faster"
    return "mlx"


def make_backend(cfg: WhisperConfig) -> WhisperBackend:
    """Build the backend dictated by ``cfg.whisper.backend``.

    ``"auto"`` resolves on the fly so cross-platform configs keep working:
    a single ``[whisper] backend = "auto"`` does the right thing on a
    MacBook (mlx if available) and on a Linux box with CUDA (faster).
    """
    choice = (cfg.backend or "auto").strip().lower()
    if choice == "auto":
        choice = _autodetect_backend()

    if choice == "faster":
        from .faster import FasterWhisperBackend

        return FasterWhisperBackend(cfg)
    if choice == "mlx":
        from .mlx import MlxWhisperBackend

        return MlxWhisperBackend(cfg)

    raise ValueError(
        f"Unknown whisper backend {choice!r}. "
        f"Valid values: 'auto', 'faster', 'mlx'."
    )
