"""MLX backend: runs Whisper on Apple Silicon GPU via ``mlx-whisper``.

Why this exists: faster-whisper / CTranslate2 has no MPS or MLX support, so
on a Mac Jarvis falls back to CPU kernels. ``mlx-whisper`` is Apple's
canonical port; on M-series it uses unified memory and is several × faster
than the CPU path for ``medium`` / ``large-v3`` models.

Trade-offs vs faster-whisper:

- Different model format: ``mlx-whisper`` consumes MLX repos
  (``mlx-community/whisper-large-v3-mlx``, …). We map Jarvis short names
  (``"large-v3"``, ``"medium"``) to these repos via :data:`_MODEL_ALIASES`.
- ``compute_type`` and ``cpu_threads`` do not apply: MLX picks the kernel
  and the precision is baked into the chosen repo (``-mlx`` is fp16,
  ``-mlx-q4`` is 4-bit, etc.). The banner reflects this as
  ``mlx (mps, ...)``.
- No integrated VAD on the inference side. Capture-side VAD already runs
  upstream so per-chunk audio is mostly speech anyway; ``vad_min_silence_ms``
  is ignored here.
- Language auto-detect lives inside ``transcribe()``: there is no cheap
  standalone detector. When ``cfg.language == "auto"`` we default to
  ``"es"`` (Jarvis' historical fallback) so the rolling-prompt builder
  has a language to key on; downstream chunks will refine via the
  language Whisper reports back.

The package is macOS-only. Importing this module on Linux/Windows would
fail at the ``import mlx_whisper`` line; ``make_backend`` guards against
that path via :func:`jarvis.whisper_backends.base._autodetect_backend`.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .base import BackendSegment, WhisperBackend

if TYPE_CHECKING:
    from ..config import WhisperConfig


_MODEL_ALIASES: dict[str, str] = {
    "tiny": "mlx-community/whisper-tiny-mlx",
    "base": "mlx-community/whisper-base-mlx",
    "small": "mlx-community/whisper-small-mlx",
    "medium": "mlx-community/whisper-medium-mlx",
    "large": "mlx-community/whisper-large-v3-mlx",
    "large-v2": "mlx-community/whisper-large-v2-mlx",
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "turbo": "mlx-community/whisper-large-v3-turbo",
}


def _resolve_repo(model_size: str) -> str:
    """Map a Jarvis-style model name to an MLX-community HF repo.

    Pass-through if the user already wrote a full ``user/repo`` string.
    """
    key = (model_size or "").strip()
    if "/" in key:
        return key
    return _MODEL_ALIASES.get(key, _MODEL_ALIASES["large-v3"])


class MlxWhisperBackend(WhisperBackend):
    """``mlx_whisper.transcribe`` adapter (Apple Silicon GPU)."""

    name = "mlx-whisper"

    def __init__(self, cfg: WhisperConfig) -> None:
        self.cfg = cfg
        self._repo = _resolve_repo(cfg.model_size)
        # Reported in the banner; MLX runs on the Apple Silicon GPU via
        # unified memory. We surface "mps" so users coming from the
        # pyannote/torch world recognize the device label.
        self.device = "mps"
        # Precision is encoded in the repo name; expose it for the banner.
        self.compute_type = self._infer_compute_type(self._repo)
        self._cached_lang: str | None = None

    # ----- Lifecycle -----

    def load(self) -> None:
        # mlx-whisper has no explicit `load()`: the first `transcribe()`
        # call lazy-loads and caches the model. We still import here to
        # surface a clean error early. Two failure modes worth distinguishing:
        #
        # - ``ImportError`` → the package is not installed.
        # - ``RuntimeError: No Metal device available`` → mlx-whisper is
        #   installed but the process can't reach the GPU (headless ssh,
        #   sandboxed runner, virtualized macOS, …). In that case the user
        #   should fall back to the `faster` backend.
        try:
            import mlx_whisper  # noqa: F401
        except ImportError as e:
            raise RuntimeError(
                "`mlx-whisper` is not installed. On macOS:\n"
                "    uv pip install --python .venv/bin/python mlx-whisper\n"
                "On non-macOS platforms use `--whisper-backend faster` instead."
            ) from e
        except RuntimeError as e:
            raise RuntimeError(
                f"`mlx-whisper` cannot initialize Metal in this process: {e}\n"
                "This typically happens in headless / sandboxed / virtualized "
                "macOS sessions. Fall back to faster-whisper with "
                "`--whisper-backend faster` (works on CPU)."
            ) from e

    def unload(self) -> dict:
        """Best-effort release. MLX has no public ``empty_cache`` API.

        ``mlx-whisper`` caches the loaded model on a module-level singleton.
        We clear that reference and call ``gc.collect()`` so unified memory
        can be reclaimed before pyannote loads.
        """
        import gc

        stats = {"freed_mb": 0.0, "device": self.device}
        try:
            import mlx_whisper.transcribe as _t  # type: ignore

            # mlx-whisper >=0.4.x stores ``model`` and ``model_path`` here.
            for attr in ("model", "model_path"):
                if hasattr(_t, attr):
                    try:
                        setattr(_t, attr, None)
                    except Exception:
                        pass
        except Exception:
            pass
        gc.collect()
        return stats

    # ----- Inference -----

    def detect_language(self, audio_path: Path) -> str:
        """No cheap standalone detector in mlx-whisper.

        Resolution order:
        - explicit ``cfg.language`` (``"es"`` / ``"en"``) → return it.
        - already-cached value from a previous chunk → return it.
        - otherwise → ``"es"`` (Jarvis' historical fallback). After the
          first transcribe call we update :attr:`_cached_lang` from the
          ``language`` field MLX returns.
        """
        choice = self.cfg.language
        if choice in ("es", "en"):
            return choice
        if self._cached_lang:
            return self._cached_lang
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
        import mlx_whisper

        kwargs: dict[str, Any] = {
            "path_or_hf_repo": self._repo,
            "language": language or None,
            "temperature": tuple(temperatures) if temperatures else (0.0,),
            "compression_ratio_threshold": compression_ratio_threshold,
            "logprob_threshold": log_prob_threshold,
            "no_speech_threshold": no_speech_threshold,
            "condition_on_previous_text": False,
            "verbose": None,
        }
        if initial_prompt:
            kwargs["initial_prompt"] = initial_prompt

        result = mlx_whisper.transcribe(str(audio_path), **kwargs)

        detected = (result or {}).get("language")
        if detected and detected in ("es", "en"):
            self._cached_lang = detected

        for seg in (result or {}).get("segments", []) or []:
            text = (seg.get("text") or "").strip()
            if not text:
                continue
            yield BackendSegment(
                start=float(seg.get("start", 0.0)),
                end=float(seg.get("end", 0.0)),
                text=text,
                no_speech_prob=float(seg.get("no_speech_prob", 0.0)),
                avg_logprob=float(seg.get("avg_logprob", 0.0)),
                temperature=float(seg.get("temperature", 0.0)),
            )

    # ----- Banner helpers -----

    def banner_extra(self) -> str:
        # MLX uses GPU; threading hints do not apply. Show the repo for
        # transparency (the user picked it via `cfg.model_size`).
        return f", repo={self._repo}"

    # ----- Internals -----

    @staticmethod
    def _infer_compute_type(repo: str) -> str:
        """Best-effort label for the banner derived from the repo suffix."""
        low = repo.lower()
        if low.endswith("-q4") or "-q4-" in low:
            return "int4"
        if low.endswith("-q8") or "-q8-" in low:
            return "int8"
        return "float16"
