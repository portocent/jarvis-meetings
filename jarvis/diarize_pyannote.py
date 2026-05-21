"""Real diarization implementation using `pyannote.audio`.

Lazy loading: `pyannote.audio` is imported ONLY when constructing the diarizer
(i.e. when the user explicitly asked for `--diarize pyannote`). This avoids
pulling in the dep for sessions with `--diarize noop`, which is the default.

Flow:
    1. Load the `pyannote/speaker-diarization-3.1` pipeline with the HF token.
    2. Run it on `audio_path` (the master WAV for `others`).
    3. For each `TranscribedSegment` with `speaker == speaker_role`, assign
       the `SPEAKER_XX` whose pyannote interval has the greatest temporal
       overlap with `[seg.start, seg.end]`.
    4. Build a `SpeakerProfile` per unique label with aggregated stats.
    5. (Optional) Apply the `SPEAKER_XX → "Name"` mapping from
       `<session_dir>/<session_id>.speakers.toml` if it exists. If it does
       not exist, leave an initial template for the user to fill in.

The `speakers.toml` is the semi-manual interface for naming voices.
Automatic voice fingerprinting (cross-session matching via embeddings) is
deferred to §3.9 Block B (Phase E).
"""

from __future__ import annotations

import os
import warnings
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .diarize import (
    SPEAKERS_TOML_SUFFIX,
    Diarizer,
    SpeakerProfile,
    write_speakers_template,
)

if TYPE_CHECKING:
    from .config import PyannoteConfig
    from .transcribe import TranscribedSegment


class PyannoteDiarizer(Diarizer):
    """Real backend based on pyannote-audio 3.x."""

    enabled = True

    def __init__(self, cfg: "PyannoteConfig | None" = None) -> None:
        from .config import PyannoteConfig

        self.cfg = cfg or PyannoteConfig()
        self._pipeline: Any = None  # pyannote.audio.Pipeline, loaded lazily
        self._device_used: str = "cpu"  # updated in _load_pipeline

    # ----- Public API -----

    def diarize(
        self,
        audio_path: Path,
        segments: "list[TranscribedSegment]",
        speaker_role: str = "others",
    ) -> list[SpeakerProfile]:
        target_segments = [s for s in segments if s.speaker == speaker_role]
        if not target_segments:
            return []
        if not audio_path.exists() or audio_path.stat().st_size <= 44:
            return []

        pipeline = self._load_pipeline()
        diarization = self._run_pipeline(pipeline, audio_path)
        if diarization is None:
            return []

        intervals = self._extract_intervals(diarization)
        if not intervals:
            return []

        self._assign_speaker_ids(target_segments, intervals)

        session_dir = audio_path.parent
        session_id = self._infer_session_id(audio_path)
        mapping = self._load_mapping(session_dir, session_id)
        if mapping:
            self._apply_mapping(target_segments, mapping)

        profiles = self._build_profiles(target_segments, mapping, speaker_role)

        if not mapping:
            write_speakers_template(session_dir, session_id, profiles)

        return profiles

    # ----- Pipeline loading -----

    def _load_pipeline(self) -> Any:
        if self._pipeline is not None:
            return self._pipeline
        try:
            from pyannote.audio import Pipeline
        except ImportError as e:
            raise RuntimeError(
                "`pyannote.audio` is not installed. Run:\n"
                "    pip install --user 'pyannote.audio>=3.3'"
            ) from e

        token = os.environ.get(self.cfg.hf_token_env)
        if not token:
            raise RuntimeError(
                f"Missing Hugging Face token in environment variable "
                f"`${self.cfg.hf_token_env}`. Generate one at "
                f"https://huggingface.co/settings/tokens and export it, or "
                f"change `diarize.pyannote.hf_token_env` in the config."
            )

        # pyannote.audio 3.x uses `use_auth_token=`, 4.x renamed it to `token=`
        # (aligned with huggingface_hub). We try the modern name first and
        # fall back to the legacy one if it isn't accepted.
        pipeline = None
        last_error: Exception | None = None
        for kwarg_name in ("token", "use_auth_token"):
            try:
                pipeline = Pipeline.from_pretrained(
                    self.cfg.pipeline, **{kwarg_name: token}
                )
                break
            except TypeError as e:
                last_error = e
                continue
            except Exception as e:  # pragma: no cover - depends on network / HF
                raise RuntimeError(
                    f"Could not load `{self.cfg.pipeline}`. "
                    f"Verify that you accepted its terms of use on its "
                    f"Hugging Face page (and those of `pyannote/segmentation-3.0`). "
                    f"Original error: {e}"
                ) from e
        if pipeline is None:
            raise RuntimeError(
                f"Pipeline.from_pretrained() did not accept either `token=` or "
                f"`use_auth_token=`. Incompatible pyannote.audio version? "
                f"Last error: {last_error}"
            )

        device = self._resolve_device()
        try:
            import torch
        except ImportError:
            torch = None  # type: ignore[assignment]

        # MPS (Apple Silicon): enable the automatic CPU fallback for ops the
        # Metal backend does not implement yet. Improves the odds that
        # inference completes on M-series. See the known caveat for
        # M4 + torch 2.11 + pyannote 4.0.4 documented in the README.
        if device == "mps":
            os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

        # On CPU we maximize torch's threads for diarization: by default torch
        # uses 1 intra-op thread (slow). The user can force an exact value via
        # `cpu_threads` in the config; 0 ⇒ os.cpu_count().
        if torch is not None and (device is None or device == "cpu"):
            cores = self.cfg.cpu_threads if self.cfg.cpu_threads > 0 else (os.cpu_count() or 1)
            try:
                torch.set_num_threads(int(cores))
                # set_num_interop_threads can only be called once per process
                # and before any op; try it best-effort.
                try:
                    torch.set_num_interop_threads(max(1, int(cores) // 2))
                except RuntimeError:
                    pass
            except Exception:
                pass

        self._device_used = device or "cpu"
        if device and device != "cpu":
            try:
                assert torch is not None
                pipeline.to(torch.device(device))
            except Exception as e:
                # On Mac MPS or GPUs with quirky drivers this can fail
                # post-load (unsupported op, OOM, etc.). Log it and continue
                # on CPU instead of killing the session.
                import sys

                print(
                    f"⚠️  Could not move pyannote to `{device}` "
                    f"({type(e).__name__}: {e}); using CPU.",
                    file=sys.stderr,
                )
                self._device_used = "cpu"

        self._pipeline = pipeline
        return pipeline

    def _resolve_device(self) -> str | None:
        """Resolve `cfg.device` to a concrete torch identifier.

        - `auto` on Linux/Windows with NVIDIA → `cuda`.
        - `auto` on Mac (Apple Silicon) → `cpu` as a conservative choice:
          MPS is available but pyannote-audio has a history of unsupported
          ops on MPS. If the user wants to try it, they must explicitly set
          `device = "mps"` in the config.
        - `auto` in any other case → `cpu`.
        - Explicit value (`cuda`/`cpu`/`mps`) → respected as-is.
        """
        device = self.cfg.device
        if device != "auto":
            return device
        try:
            import torch
        except ImportError:
            return None
        if torch.cuda.is_available():
            return "cuda"
        return "cpu"

    # ----- Execution -----

    def _run_pipeline(self, pipeline: Any, audio_path: Path) -> Any:
        kwargs: dict[str, Any] = {}
        if self.cfg.num_speakers is not None:
            kwargs["num_speakers"] = self.cfg.num_speakers
        else:
            if self.cfg.min_speakers is not None:
                kwargs["min_speakers"] = self.cfg.min_speakers
            if self.cfg.max_speakers is not None:
                kwargs["max_speakers"] = self.cfg.max_speakers

        def _run_once() -> Any:
            # Pyannote 4.x + PyTorch: pooling can emit a harmless UserWarning when
            # a reduction has too few elements for std()'s dof correction.
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message=r".*degrees of freedom.*",
                    category=UserWarning,
                )
                return pipeline(str(audio_path), **kwargs)

        try:
            return _run_once()
        except Exception as e:
            # Retry-on-CPU if the failure smells like a GPU backend (MPS /
            # CUDA): known bug on M4 + torch 2.11 (pytorch/pytorch#181650)
            # and cases of unsupported MPS op / OOM. The user prefers that
            # the session complete (even slower) over losing the data.
            if self._device_used not in ("cuda", "mps"):
                raise
            msg = str(e).lower()
            mps_signals = ("mps", "metal", "shader", "read-only bytes")
            if not any(s in msg for s in mps_signals) and "cuda" not in msg:
                raise
            import sys

            print(
                f"⚠️  pyannote failed on `{self._device_used}` during inference "
                f"({type(e).__name__}: {e}). Retrying on CPU...",
                file=sys.stderr,
            )
            try:
                import torch

                pipeline.to(torch.device("cpu"))
            except Exception:
                pass
            self._device_used = "cpu"
            return _run_once()

    @staticmethod
    def _extract_intervals(
        diarization: Any,
    ) -> list[tuple[float, float, str]]:
        """Return [(start, end, label), ...] from the pipeline output.

        Supports two formats:
          - pyannote 3.x: a direct `pyannote.core.Annotation` with `.itertracks()`.
          - pyannote 4.x: `DiarizeOutput(speaker_diarization,
            exclusive_speaker_diarization, speaker_embeddings)`. We prefer
            `exclusive_speaker_diarization` to assign `speaker_id` by
            overlap without ambiguity (one timepoint = one single speaker).
        """
        annotation = diarization
        # pyannote 4.x: extract the Annotation that has .itertracks().
        if not hasattr(annotation, "itertracks"):
            for attr in ("exclusive_speaker_diarization", "speaker_diarization"):
                candidate = getattr(annotation, attr, None)
                if candidate is not None and hasattr(candidate, "itertracks"):
                    annotation = candidate
                    break
            else:
                raise RuntimeError(
                    f"Pipeline output exposes neither `.itertracks()` nor "
                    f"`speaker_diarization`/`exclusive_speaker_diarization`. "
                    f"Received type: {type(diarization).__name__}"
                )

        intervals: list[tuple[float, float, str]] = []
        for turn, _, label in annotation.itertracks(yield_label=True):
            intervals.append((float(turn.start), float(turn.end), str(label)))
        intervals.sort(key=lambda x: x[0])
        return intervals

    @staticmethod
    def _assign_speaker_ids(
        segments: "list[TranscribedSegment]",
        intervals: list[tuple[float, float, str]],
    ) -> None:
        """Assign `speaker_id` by maximum temporal overlap."""
        for seg in segments:
            best_label: str | None = None
            best_overlap = 0.0
            for start, end, label in intervals:
                if end < seg.start:
                    continue
                if start > seg.end:
                    break
                overlap = min(seg.end, end) - max(seg.start, start)
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_label = label
            if best_label is not None:
                seg.speaker_id = best_label

    # ----- speakers.toml (semi-manual mapping) -----

    @staticmethod
    def _infer_session_id(audio_path: Path) -> str:
        """Recover the `session_id` from the WAV filename.

        The WAV is called `<session_id>.others.wav`, so the id is the
        prefix before the first `.`.
        """
        name = audio_path.name
        if ".others.wav" in name:
            return name.split(".others.wav", 1)[0]
        return audio_path.stem

    def _load_mapping(self, session_dir: Path, session_id: str) -> dict[str, str]:
        path = session_dir / f"{session_id}{SPEAKERS_TOML_SUFFIX}"
        if not path.exists():
            return {}
        try:
            try:
                import tomllib  # type: ignore[import-not-found]
            except ImportError:  # pragma: no cover
                import tomli as tomllib  # type: ignore[no-redef]
            with open(path, "rb") as f:
                data = tomllib.load(f)
        except Exception:
            return {}

        speakers = data.get("speakers", data)
        if not isinstance(speakers, dict):
            return {}
        mapping: dict[str, str] = {}
        for key, value in speakers.items():
            if not isinstance(key, str):
                continue
            if value is None:
                continue
            name = str(value).strip()
            if name:
                mapping[key] = name
        return mapping

    @staticmethod
    def _apply_mapping(
        segments: "list[TranscribedSegment]", mapping: dict[str, str]
    ) -> None:
        for seg in segments:
            if seg.speaker_id and seg.speaker_id in mapping:
                seg.speaker_id = mapping[seg.speaker_id]

    # ----- Aggregated profiles -----

    @staticmethod
    def _build_profiles(
        segments: "list[TranscribedSegment]",
        mapping: dict[str, str],
        speaker_role: str,
    ) -> list[SpeakerProfile]:
        by_id: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"segs": 0, "words": 0, "talk_s": 0.0, "raw_id": None}
        )
        for seg in segments:
            if not seg.speaker_id:
                continue
            entry = by_id[seg.speaker_id]
            entry["segs"] += 1
            entry["words"] += len(seg.text.split())
            entry["talk_s"] += max(0.0, seg.end - seg.start)

        # Resolve the raw_id ("SPEAKER_00") for each mapped display_id.
        reverse: dict[str, str] = Counter()  # type: ignore[assignment]
        reverse = {v: k for k, v in mapping.items()}

        profiles: list[SpeakerProfile] = []
        for display_id, stats in by_id.items():
            raw_id = reverse.get(display_id, display_id)
            name = display_id if display_id != raw_id else None
            profiles.append(
                SpeakerProfile(
                    id=display_id,
                    role=speaker_role,
                    name=name,
                    n_segments=stats["segs"],
                    talk_time_s=stats["talk_s"],
                    word_count=stats["words"],
                )
            )
        profiles.sort(key=lambda p: -p.talk_time_s)
        return profiles
