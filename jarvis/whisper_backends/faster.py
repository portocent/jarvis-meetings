"""Default backend: ``faster-whisper`` (CTranslate2).

Direct port of the original ``Transcriber._load_model`` / ``_transcribe`` /
``unload`` triad. Behavior is intentionally identical so existing sessions
on Linux+CUDA and Windows+CUDA remain byte-equivalent. The only structural
change is that this code now lives behind the :class:`WhisperBackend` ABC
so a Mac user can flip to the MLX backend without touching this file.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import resolve_cpu_threads, resolve_device
from .base import BackendSegment, WhisperBackend

if TYPE_CHECKING:
    from ..config import WhisperConfig


def _proc_vram_mb() -> float:
    """VRAM held by THIS process in MB (sum across all NVIDIA GPUs).

    faster-whisper uses CTranslate2 (not torch), so
    ``torch.cuda.memory_allocated()`` reports 0 even when the model takes
    several GB. ``nvidia-smi --query-compute-apps`` does see the process's
    real VRAM; ``pynvml`` is the in-process equivalent we prefer when
    available. Returns 0.0 silently on hosts without an NVIDIA GPU.
    """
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

    try:
        out = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,used_memory",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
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


class FasterWhisperBackend(WhisperBackend):
    """Wraps ``faster_whisper.WhisperModel`` behind the backend ABC."""

    name = "faster-whisper"

    def __init__(self, cfg: WhisperConfig) -> None:
        self.cfg = cfg
        self._model: Any = None
        self.device = "?"
        self.compute_type = "?"

    # ----- Lifecycle -----

    def load(self) -> None:
        from faster_whisper import WhisperModel  # lazy import

        self.device, self.compute_type = resolve_device(self.cfg)
        cpu_threads_kw = self.cfg.cpu_threads or 0 if self.device == "cpu" else 0
        self._model = WhisperModel(
            self.cfg.model_size,
            device=self.device,
            compute_type=self.compute_type,
            cpu_threads=cpu_threads_kw,
            num_workers=max(1, int(self.cfg.num_workers)),
        )

    def unload(self) -> dict:
        import gc

        stats = {"freed_mb": 0.0, "device": self.device or "unknown"}
        before_mb = _proc_vram_mb() if self.device == "cuda" else 0.0

        self._model = None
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

    # ----- Inference -----

    def detect_language(self, audio_path: Path) -> str:
        choice = self.cfg.language
        if choice in ("es", "en"):
            return choice
        try:
            assert self._model is not None
            _, _, all_probs = self._model.detect_language(str(audio_path))
            probs = dict(all_probs)
            return "en" if probs.get("en", 0.0) > probs.get("es", 0.0) else "es"
        except Exception:
            return "es"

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
        assert self._model is not None
        segments_iter, _info = self._model.transcribe(
            str(audio_path),
            beam_size=beam_size,
            language=language,
            initial_prompt=initial_prompt,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=vad_min_silence_ms),
            temperature=temperatures,
            condition_on_previous_text=False,
            log_prob_threshold=log_prob_threshold,
            compression_ratio_threshold=compression_ratio_threshold,
            no_speech_threshold=no_speech_threshold,
        )
        for seg in segments_iter:
            yield BackendSegment(
                start=float(seg.start),
                end=float(seg.end),
                text=seg.text or "",
                no_speech_prob=float(getattr(seg, "no_speech_prob", 0.0)),
                avg_logprob=float(getattr(seg, "avg_logprob", 0.0)),
                temperature=float(getattr(seg, "temperature", 0.0)),
            )

    # ----- Helpers exposed to Transcriber's banner -----

    def banner_extra(self) -> str:
        """Threading info shown on the CPU device banner."""
        if self.device != "cpu":
            return ""
        cpu_threads_kw = self.cfg.cpu_threads or 0
        effective = resolve_cpu_threads(self.cfg)
        return (
            f", threads={cpu_threads_kw or 'auto'} (~{effective} cores), "
            f"workers={self.cfg.num_workers}"
        )
