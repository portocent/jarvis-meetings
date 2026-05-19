"""Transcription worker based on faster-whisper.

Consumes `CaptureChunk`s from a queue, transcribes each one with Whisper and
emits `TranscribedSegment`s to the callback (typically `SessionWriter.add_segment`).

Maintains a rolling context per language and per speaker to improve coherence
without cross-stream contamination (`condition_on_previous_text=False` at the
Whisper level).
"""

from __future__ import annotations

import queue
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from typing import Any, Callable

from .capture import CaptureChunk
from .config import WhisperConfig, resolve_cpu_threads, resolve_device


# Replace non-alphanumeric characters (except ♪, which we preserve to detect
# typical musical segments) with spaces before comparing.
_NORMALIZE_RX = re.compile(r"[^\w\s♪]", re.UNICODE)
_COLLAPSE_RX = re.compile(r"\s+")


def _normalize_text(text: str) -> str:
    """Lowercase + no punctuation + collapsed whitespace.

    Designed for comparing Whisper-generated text against a stable blacklist.
    Use ONLY for matching, never for storage.
    """
    cleaned = _NORMALIZE_RX.sub(" ", text.lower())
    return _COLLAPSE_RX.sub(" ", cleaned).strip()


def _proc_vram_mb() -> float:
    """Return VRAM used by THIS process in MB (sum across all GPUs).

    Uses pynvml (via nvidia-ml-py3) if available, otherwise falls back to
    `nvidia-smi`. If neither is available returns 0.0 without raising.

    Needed because faster-whisper uses CTranslate2 and NOT torch, so
    `torch.cuda.memory_allocated()` reports 0 even when the model takes
    several GB. `nvidia-smi --query-compute-apps` does see the process's
    actual VRAM.
    """
    import os

    pid = os.getpid()
    try:
        import pynvml  # type: ignore

        pynvml.nvmlInit()
        total_bytes = 0
        for i in range(pynvml.nvmlDeviceGetCount()):
            handle = pynvml.nvmlDeviceGetHandleByIndex(i)
            for proc in pynvml.nvmlDeviceGetComputeRunningProcesses(handle):
                if proc.pid == pid:
                    total_bytes += proc.usedGpuMemory or 0
        pynvml.nvmlShutdown()
        return total_bytes / (1024 * 1024)
    except Exception:
        pass

    # Fallback: nvidia-smi.
    try:
        import subprocess

        out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        total_mb = 0.0
        for line in out.stdout.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit() and int(parts[0]) == pid:
                try:
                    total_mb += float(parts[1])
                except ValueError:
                    pass
        return total_mb
    except Exception:
        return 0.0


@dataclass
class TranscribedSegment:
    speaker: str            # role relative to the user: "you" | "others"
    start: float
    end: float
    text: str
    lang: str
    timestamp: str
    no_speech_prob: float
    avg_logprob: float
    # Anonymous or named ID produced by diarization (e.g. "SPEAKER_00" or "Carlos").
    # None until diarization has run on the session.
    speaker_id: str | None = None


class Transcriber:
    def __init__(
        self,
        cfg: WhisperConfig,
        on_segment: Callable[[TranscribedSegment], None],
        printer: Callable[[str], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.on_segment = on_segment
        self.queue: queue.Queue = queue.Queue()
        self.model = None  # loaded inside the worker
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
        """Release the model and the associated VRAM/RAM.

        Call this after `shutdown()` and before diarization (especially if
        diarization uses CUDA, like WhisperX) to prevent two models from
        fighting over the same VRAM.

        faster-whisper uses CTranslate2 (not torch directly), so to measure
        the process's real VRAM we use `pynvml` or `nvidia-smi`. If neither
        is available, `freed_mb=0.0` is returned but the unload still happens.

        Returns:
            Dictionary with stats: `{"freed_mb": float, "device": str}`.
        """
        import gc

        stats = {"freed_mb": 0.0, "device": self.device or "unknown"}
        before_mb = _proc_vram_mb() if self.device == "cuda" else 0.0

        self.model = None
        gc.collect()

        if self.device == "cuda":
            try:
                import torch  # type: ignore

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                    torch.cuda.synchronize()
            except Exception:
                pass
            after_mb = _proc_vram_mb()
            if before_mb > 0 and after_mb >= 0:
                stats["freed_mb"] = max(0.0, before_mb - after_mb)
        return stats

    # ----- Internal -----

    def _load_model(self) -> None:
        from faster_whisper import WhisperModel  # lazy import

        self.device, self.compute_type = resolve_device(self.cfg)
        if self.device == "cpu" and self.cfg.model_size in ("large-v3", "large-v2", "large"):
            # On modern CPUs with many cores (Ryzen/i7/i9 12+ threads,
            # Apple M3/M4) large-v3 INT8 hits realtime fine. On older CPUs
            # or those with few cores the queue can grow. Treat this as a
            # suggestion, not a hard warning.
            self._print(
                f"ℹ️  Model '{self.cfg.model_size}' on CPU: on modern hardware "
                f"(12+ cores, M3/M4) it runs realtime; on CPUs with 4-8 cores "
                f"consider --model medium if you see the queue grow."
            )

        # On CPU we decide how many threads to use (0 = all physical cores
        # per CTranslate2; we display os.cpu_count() so the user knows what
        # ceiling they are requesting). On GPU we pass cpu_threads=0 so we
        # don't accidentally throttle the preprocessing queue.
        cpu_threads_kw = 0
        threads_msg = ""
        if self.device == "cpu":
            cpu_threads_kw = self.cfg.cpu_threads or 0
            effective = resolve_cpu_threads(self.cfg)
            threads_msg = (
                f", threads={cpu_threads_kw or 'auto'} (~{effective} cores), "
                f"workers={self.cfg.num_workers}"
            )

        self._print(
            f"🧠 [JARVIS] Loading {self.cfg.model_size} "
            f"({self.device}, {self.compute_type}{threads_msg})..."
        )
        self.model = WhisperModel(
            self.cfg.model_size,
            device=self.device,
            compute_type=self.compute_type,
            cpu_threads=cpu_threads_kw,
            num_workers=max(1, int(self.cfg.num_workers)),
        )
        self._print("🚀 [JARVIS] Transcription engine ready.")

    def _pick_language(self, file_path: Path) -> str:
        choice = self.cfg.language
        if choice in ("es", "en"):
            return choice
        try:
            _, _, all_probs = self.model.detect_language(str(file_path))  # type: ignore[union-attr]
            probs = dict(all_probs)
            return "en" if probs.get("en", 0.0) > probs.get("es", 0.0) else "es"
        except Exception:
            return "es"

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
        assert self.model is not None

        lang = self._pick_language(chunk.path)
        rolling = self.rolling.get((lang, chunk.speaker), "")
        prompt = self._build_initial_prompt(lang, rolling)

        segments_iter, _info = self.model.transcribe(
            str(chunk.path),
            beam_size=self.cfg.beam_size,
            language=lang,
            initial_prompt=prompt,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=self.cfg.vad_min_silence_ms),
            temperature=self.cfg.temperatures,
            condition_on_previous_text=False,
            log_prob_threshold=self.cfg.log_prob_threshold,
            compression_ratio_threshold=self.cfg.compression_ratio_threshold,
            no_speech_threshold=self.cfg.no_speech_threshold,
        )

        new_texts: list[str] = []
        for seg in segments_iter:
            text = seg.text.strip()
            if not text:
                continue
            if float(getattr(seg, "no_speech_prob", 0.0)) > self.cfg.no_speech_threshold:
                continue
            if float(getattr(seg, "avg_logprob", 0.0)) < self.cfg.log_prob_threshold:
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
            seg_temp = float(getattr(seg, "temperature", 0.0))
            if seg_temp > 0.0:
                self.temperature_fallback_count += 1
                # Round to 1 decimal so bins group cleanly (0.2/0.4/0.6).
                self.temperature_fallback_by_step[round(seg_temp, 1)] += 1
            ts_seg = TranscribedSegment(
                speaker=chunk.speaker,
                start=chunk.offset_s + float(seg.start),
                end=chunk.offset_s + float(seg.end),
                text=text,
                lang=lang,
                timestamp=chunk.timestamp,
                no_speech_prob=float(getattr(seg, "no_speech_prob", 0.0)),
                avg_logprob=float(getattr(seg, "avg_logprob", 0.0)),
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
