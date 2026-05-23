"""Pluggable Whisper backends (§7.4).

Two implementations live here:

- :class:`FasterWhisperBackend` (default everywhere): CTranslate2 + faster-whisper,
  the engine Jarvis has used since day one. CUDA on Linux/Windows, CPU on Mac.
- :class:`MlxWhisperBackend` (macOS only): `mlx-whisper` over Apple's MLX,
  which runs on the M-series GPU via unified memory. Lazy import so the
  package stays optional and the dep doesn't bleed to Linux/Windows.

The :class:`WhisperBackend` ABC is the contract that :class:`jarvis.transcribe.Transcriber`
consumes. Backends translate Whisper output into :class:`BackendSegment`
(timing + text + the three decoder signals Jarvis tracks: ``no_speech_prob``,
``avg_logprob``, ``temperature``).

The active backend is resolved by :func:`make_backend`:

- ``cfg.whisper.backend == "faster"`` → :class:`FasterWhisperBackend`.
- ``cfg.whisper.backend == "mlx"``    → :class:`MlxWhisperBackend`.
- ``cfg.whisper.backend == "auto"``   → ``mlx`` on macOS Apple Silicon when
  ``mlx-whisper`` is importable, otherwise ``faster``.

This file is import-cheap on purpose: nothing here imports torch, ctranslate2
or mlx at module load time.
"""

from __future__ import annotations

from .base import BackendSegment, WhisperBackend, make_backend

__all__ = ["BackendSegment", "WhisperBackend", "make_backend"]
