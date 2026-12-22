"""Transcription worker driven by a pluggable :class:`WhisperBackend`.

Consumes :class:`CaptureChunk` items from a queue, asks the active backend
(faster-whisper on Linux/Windows/CUDA, mlx-whisper on macOS Apple Silicon,
or whatever ``[whisper] backend`` selects) to transcribe each one and emits
:class:`TranscribedSegment` to the callback (typically ``SessionWriter.add_segment``).

Maintains a rolling context per language and per speaker to improve coherence
without cross-stream contamination (``condition_on_previous_text=False`` at the
Whisper level). All hallucination filtering, decoder-signal accounting and
prompt engineering live here — the backend only owns model loading and the
raw transcribe call, returning normalized :class:`BackendSegment` items.
"""

from __future__ import annotations

import queue
import re
import wave
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from typing import Any

import numpy as np

from .capture import CaptureChunk
from .config import WhisperConfig
from .whisper_backends import WhisperBackend, make_backend

# Replace non-alphanumeric characters (except ♪, which we preserve to detect
# typical musical segments) with spaces before comparing.
_NORMALIZE_RX = re.compile(r"[^\w\s♪]", re.UNICODE)
_COLLAPSE_RX = re.compile(r"\s+")


def make_master_chunk(path: Path, speaker: str, timestamp: str) -> CaptureChunk:
    """Chunk wrapper for transcribing a WHOLE master WAV (single mode,
    session recovery). Offset 0: timestamps are relative to the master."""
    return CaptureChunk(path=path, speaker=speaker, offset_s=0.0, timestamp=timestamp)


def stream_is_silent(
    wav_path: Path,
    silence_rms: int = 250,
    block_ms: int = 500,
    peak_block_ratio: float = 0.02,
) -> bool:
    """True when a master WAV carries (almost) no signal at all.

    Used as a hallucination guard before transcribing a WHOLE master in
    single mode / recovery: feeding seconds of near-silence to Whisper makes
    small models emit confident nonsense in bursts. The stream is considered
    silent when fewer than `peak_block_ratio` of 500 ms blocks reach
    `silence_rms` (the same threshold the live VAD uses, 16-bit scale).

    Errors reading the file return False (fail open — better to transcribe
    garbage than to silently drop real audio).
    """
    try:
        with wave.open(str(wav_path), "rb") as w:
            rate = w.getframerate()
            width = w.getsampwidth()
            n_frames = w.getnframes()
            if n_frames == 0:
                return True
            block = max(1, int(rate * block_ms / 1000))
            n_blocks = 0
            voiced_blocks = 0
            while True:
                raw = w.readframes(block)
                if not raw:
                    break
                n_blocks += 1
                if width == 2:
                    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float64)
                    rms = float(np.sqrt(np.mean(samples**2))) if samples.size else 0.0
                    if rms >= silence_rms:
                        voiced_blocks += 1
                else:
                    # Unexpected sample width: treat as voiced (fail open).
                    voiced_blocks += 1
        if n_blocks == 0:
            return True
        return (voiced_blocks / n_blocks) < peak_block_ratio
    except (wave.Error, EOFError, OSError):
        return False


def _normalize_text(text: str) -> str:
    """Lowercase + no punctuation + collapsed whitespace.

    Designed for comparing Whisper-generated text against a stable blacklist.
    Use ONLY for matching, never for storage.
    """
    cleaned = _NORMALIZE_RX.sub(" ", text.lower())
    return _COLLAPSE_RX.sub(" ", cleaned).strip()


@dataclass
class TranscribedSegment:
    speaker: str            # role relative to the user: "you" | "others"
    start: float
    end: float
    text: str
    lang: str
    timestamp: str
    # Decoder signals. `None` means "this pipeline did not report it", which is
    # NOT the same as 0.0 (= measured, fully confident). The WhisperX re-pass
    # reports avg_logprob but never no_speech_prob, and the live backends
    # report both — collapsing the two states made every metrics histogram
    # read as 100% confidence on the WhisperX path.
    no_speech_prob: float | None
    avg_logprob: float | None
    # Anonymous or named ID produced by diarization (e.g. "SPEAKER_00" or "Carlos").
    # None until diarization has run on the session.
    speaker_id: str | None = None
    # Per-word `{"word", "start", "end"}` from the WhisperX alignment, all
    # spoken by `speaker_id`. None on paths without alignment (live backends).
    words: list[dict] | None = None


class Transcriber:
    def __init__(
        self,
        cfg: WhisperConfig,
        on_segment: Callable[[TranscribedSegment], None],
        printer: Callable[[str], None] | None = None,
        backend: WhisperBackend | None = None,
    ) -> None:
        self.cfg = cfg
        self.on_segment = on_segment
        self.queue: queue.Queue = queue.Queue()
        # Pluggable engine. `make_backend` resolves "auto" → mlx on macOS
        # (when mlx-whisper is installed) or faster-whisper everywhere else.
        # Tests may inject a stub directly via the `backend` argument.
        self.backend: WhisperBackend = backend or make_backend(cfg)
        self.device: str = "?"
        self.compute_type: str = "?"
        # Rolling context per (lang, speaker) so we don't mix conversation threads.
        self.rolling: dict[tuple[str, str], str] = {}
        self.worker = Thread(target=self._run, daemon=True, name="transcriber")
        self._print = printer if printer is not None else print
        # Blacklist: map `normalized → original` so we can report which
        # pattern triggered each drop in the metrics.
        self._hallucination_map: dict[str, str] = {
            _normalize_text(p): p
            for p in cfg.hallucination_blacklist
            if p and p.strip()
        }
        # Counters for `session_*.metrics.json` (read post-shutdown).
        self.hallucinations_dropped: int = 0
        self.hallucinations_by_pattern: Counter[str] = Counter()
        # How many times Whisper fell back to temperature > 0.0 (a signal of
        # difficult audio / rare vocab). `temperature_fallback_by_step` breaks
        # this down by the exact value it landed on.
        self.temperature_fallback_count: int = 0
        self.temperature_fallback_by_step: Counter[float] = Counter()

    @property
    def model(self) -> Any:
        """Back-compat alias used by a couple of call sites that only checked truthiness."""
        return self.backend

    # ----- Public API -----

    def start(self) -> None:
        self.worker.start()

    def submit(self, chunk: CaptureChunk) -> None:
        self.queue.put(chunk)

    def wait_drain(self) -> None:
        self.queue.join()

    def shutdown(self, timeout: float = 60.0) -> None:
        self.queue.put(None)
        self.worker.join(timeout=timeout)

    def unload(self) -> dict:
        """Release the model and the associated VRAM/RAM via the active backend.

        Call this after :meth:`shutdown` and before diarization (especially if
        diarization uses CUDA, like WhisperX) to prevent two models from
        fighting over the same VRAM. Backends that cannot measure freed bytes
        (CPU paths, MLX) return ``freed_mb=0.0``; the unload still happens.

        Returns:
            Dictionary with stats: ``{"freed_mb": float, "device": str}``.
        """
        return self.backend.unload()

    # ----- Internal -----

    def _load_model(self) -> None:
        self.backend.load()
        self.device = self.backend.device
        self.compute_type = self.backend.compute_type
        if self.device == "cpu" and self.cfg.model_size in ("large-v3", "large-v3-turbo", "large-v2", "large"):
            # On modern CPUs with many cores (Ryzen/i7/i9 12+ threads,
            # Apple M3/M4) large-v3 INT8 hits realtime fine. On older CPUs
            # or those with few cores the queue can grow. Treat this as a
            # suggestion, not a hard warning.
            self._print(
                f"ℹ️  Model '{self.cfg.model_size}' on CPU: on modern hardware "
                f"(12+ cores, M3/M4) it runs realtime; on CPUs with 4-8 cores "
                f"consider --model medium if you see the queue grow."
            )

        extra = ""
        banner_fn = getattr(self.backend, "banner_extra", None)
        if callable(banner_fn):
            try:
                extra = banner_fn() or ""
            except Exception:
                extra = ""

        self._print(
            f"🧠 [JARVIS] Loading {self.cfg.model_size} "
            f"[{self.backend.name}] ({self.device}, {self.compute_type}{extra})..."
        )
        self._print("🚀 [JARVIS] Transcription engine ready.")

    def _pick_language(self, file_path: Path) -> str:
        return self.backend.detect_language(file_path)

    def _run(self) -> None:
        self._load_model()
        while True:
            item = self.queue.get()
            try:
                if item is None:
                    return
                self._transcribe(item)
            except Exception as e:
                self._print(f"❌ Transcription error: {e}")
            finally:
                self.queue.task_done()

    def _transcribe(self, chunk: CaptureChunk) -> None:
        if not chunk.path.exists() or chunk.path.stat().st_size <= 44:
            return

        lang = self._pick_language(chunk.path)
        rolling = self.rolling.get((lang, chunk.speaker), "")
        prompt = self._build_initial_prompt(lang, rolling)

        segments_iter = self.backend.transcribe(
            chunk.path,
            language=lang,
            initial_prompt=prompt,
            beam_size=self.cfg.beam_size,
            temperatures=self.cfg.temperatures,
            log_prob_threshold=self.cfg.log_prob_threshold,
            compression_ratio_threshold=self.cfg.compression_ratio_threshold,
            no_speech_threshold=self.cfg.no_speech_threshold,
            vad_min_silence_ms=self.cfg.vad_min_silence_ms,
        )

        new_texts: list[str] = []
        for seg in segments_iter:
            text = seg.text.strip()
            if not text:
                continue
            if seg.no_speech_prob > self.cfg.no_speech_threshold:
                continue
            if seg.avg_logprob < self.cfg.log_prob_threshold:
                continue
            matched_pattern = self._match_hallucination(text)
            if matched_pattern is not None:
                self.hallucinations_dropped += 1
                self.hallucinations_by_pattern[matched_pattern] += 1
                self._print(
                    f"🧹 [{lang}/{chunk.speaker}] hallucination discarded: {text!r}"
                )
                continue
            # Track when Whisper used temperature > 0 (decoding fallback).
            if seg.temperature > 0.0:
                self.temperature_fallback_count += 1
                # Round to 1 decimal so bins group cleanly (0.2/0.4/0.6).
                self.temperature_fallback_by_step[round(seg.temperature, 1)] += 1
            ts_seg = TranscribedSegment(
                speaker=chunk.speaker,
                start=chunk.offset_s + seg.start,
                end=chunk.offset_s + seg.end,
                text=text,
                lang=lang,
                timestamp=chunk.timestamp,
                no_speech_prob=seg.no_speech_prob,
                avg_logprob=seg.avg_logprob,
            )
            self.on_segment(ts_seg)
            new_texts.append(text)

        if new_texts:
            self.rolling[(lang, chunk.speaker)] = " ".join(new_texts[-3:])

        # Only delete temporary chunks, never the session's master WAV.
        if chunk.path.name.startswith("chunk_"):
            try:
                chunk.path.unlink()
            except OSError:
                pass

    # ----- Known Whisper hallucination filter -----

    # Pseudo-pattern used to report drops for text that became empty after
    # normalization (it didn't match the blacklist, but we still drop it).
    _EMPTY_NORMALIZED_PATTERN = "<empty_after_normalize>"

    def _match_hallucination(self, text: str) -> str | None:
        """Return the original blacklist pattern that matched, or None.

        Whisper invents signature phrases from its subtitle dataset
        (YouTube) when fed silence / mild noise that slipped past the VAD.
        This filter removes them by comparing against a fixed list
        (override-able via TOML).

        If the text became empty after normalization, we return the special
        `_EMPTY_NORMALIZED_PATTERN` pattern to distinguish it in the metrics
        from matches against real patterns.
        """
        if not self._hallucination_map:
            return None
        norm = _normalize_text(text)
        if not norm:
            return self._EMPTY_NORMALIZED_PATTERN
        return self._hallucination_map.get(norm)

    # ----- Metrics for session_*.metrics.json -----

    def metrics(self) -> dict[str, Any]:
        """Snapshot of the counters aggregated during the session.

        Call ONLY after `shutdown()` (the worker is no longer writing).
        """
        return {
            "hallucinations_dropped": self.hallucinations_dropped,
            "hallucinations_by_pattern": dict(self.hallucinations_by_pattern),
            "temperature_fallback_count": self.temperature_fallback_count,
            "temperature_fallback_by_step": {
                # JSON does not support floats as keys; convert to string.
                f"{k:.1f}": v
                for k, v in sorted(self.temperature_fallback_by_step.items())
            },
        }

    # ----- Prompt construction -----

    def _build_initial_prompt(self, lang: str, rolling: str) -> str | None:
        """
        Build Whisper's `initial_prompt`.

        Prefix with proper nouns / domain terms (if any) followed by the
        recent rolling context. Whisper treats the prompt as "text preceding
        the transcription", so seeing it in natural language biases the
        model toward using those tokens when it hears them, without
        contaminating the whole output.
        """
        nouns = [n.strip() for n in self.cfg.proper_nouns if n and n.strip()]
        parts: list[str] = []
        if nouns:
            joined = ", ".join(nouns)
            if lang == "es":
                parts.append(f"Nombres y términos mencionados: {joined}.")
            else:
                parts.append(f"Names and terms mentioned: {joined}.")
        if rolling:
            parts.append(rolling)
        if not parts:
            return None
        prompt = " ".join(parts)
        # Whisper accepts ~224 tokens; we truncate by character length to
        # preserve the previous behavior and always leave the rolling
        # context at the end (most relevant for immediate coherence).
        return prompt[-900:]

    # ----- Single-pass helpers -----

    def transcribe_master(
        self, wav_path: Path, speaker: str, timestamp: str
    ) -> None:
        """Transcribe a complete WAV (single-pass mode)."""
        from .capture import CaptureChunk as _Chunk
        self._transcribe(_Chunk(path=wav_path, speaker=speaker, offset_s=0.0, timestamp=timestamp))
