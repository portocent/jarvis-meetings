"""Speaker diarization (separating voices within the `others` side).

Today this is a **stub**: it defines the contract and a `NoopDiarizer` that does
nothing. Tomorrow a real implementation can be plugged in (recommended:
`pyannote.audio`) without touching `capture.py`, `transcribe.py` or `storage.py`.

Design:
    - The user's audio (`speaker == "you"`) is NOT diarized: we already know who it is.
    - Only the master WAV for `others` (the other participants) is diarized.
    - Each transcribed segment receives `speaker_id` (e.g. "SPEAKER_00" or "Carlos")
      after diarization. `speaker` is kept as the role ("you"/"others").
    - A list of `SpeakerProfile` is returned with metrics and optionally
      embeddings to allow assigning names across sessions.

Contract for future implementations:
    class PyannoteDiarizer(Diarizer):
        def diarize(self, audio_path, segments, speaker_role="others"):
            # 1. Load the pyannote/speaker-diarization-community-1 pipeline
            # 2. Run it on audio_path → list of (start, end, label)
            # 3. For each segment with speaker == speaker_role:
            #      - find the label with the greatest overlap in [start, end]
            #      - assign it to seg.speaker_id (in-place mutation)
            # 4. Build a SpeakerProfile per unique label, with counts and
            #    a centroid embedding.
            # 5. (Optional) call voice_profile_store to substitute
            #    SPEAKER_XX with a known name.
            # 6. Return the list of SpeakerProfile.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .transcribe import TranscribedSegment


# Suffix of the file where the user edits `SPEAKER_XX → "Name"` for a
# specific session. It lives here (not in `diarize_pyannote.py`) so the
# rest of the code (storage, cli) can reference it without importing the
# backend.
SPEAKERS_TOML_SUFFIX = ".speakers.toml"

# Stable speaker_id assigned to words/segments where the diarizer (pyannote
# or WhisperX) could not attribute a speaker — typically very short overlaps
# or borderline-VAD audio. Defined here so every consumer (label TUI,
# storage re-finalize, exporters) can recognize it without importing a
# specific backend. The TUI and the re-finalize path treat this id as
# semantically equivalent to the `Unknown` sentinel from `people.py`: both
# mean "we don't know who this is", they only differ in who decided so —
# the diarizer for `SPEAKER_UNKNOWN`, the user for explicit `Unknown`.
DIARIZER_UNKNOWN_ID = "SPEAKER_UNKNOWN"


def is_diarizer_unknown_id(speaker_id: str | None) -> bool:
    """True when `speaker_id` is the diarizer's "couldn't attribute" cluster."""
    return speaker_id == DIARIZER_UNKNOWN_ID


def as_float_or_none(value: object) -> float | None:
    """Coerce a decoder signal to float, keeping "not reported" as None.

    WhisperX hands back numpy scalars that `json.dump` refuses, and a
    pipeline can omit a signal entirely. Both cases must collapse to None
    rather than 0.0: 0.0 is a real measurement (fully confident), and
    writing it for an absent measurement is what made every metrics
    histogram on the WhisperX path read as 100% confidence.
    """
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def write_speakers_template(
    session_dir: Path,
    session_id: str,
    profiles: list[SpeakerProfile],
    overwrite: bool = False,
) -> Path | None:
    """Write `<session_id>.speakers.toml` with the list of speakers to name.

    This is the "semi-manual interface" for the user to associate SPEAKER_XX →
    real name. Skips profiles with `role == "you"` (the user is always `you`,
    no ID needed).

    If `overwrite=False` and the file already exists, this does nothing
    (returns None) so we don't clobber mappings that were already edited.
    """
    if not profiles:
        return None
    path = session_dir / f"{session_id}{SPEAKERS_TOML_SUFFIX}"
    if path.exists() and not overwrite:
        return None
    # Filter `you` before checking for an empty list (case: only YOU was detected).
    others = [p for p in profiles if p.role != "you"]
    if not others:
        return None
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(
                "# Mapping of SPEAKER_XX → real name for this session.\n"
                "# Two ways to fill it in:\n"
                f"#   A) interactive (recommended; plays audio fragments):\n"
                f"#        jarvis --label-speakers {session_id}\n"
                f"#   B) edit the values below by hand, then regenerate outputs:\n"
                f"#        jarvis --re-finalize {session_id}\n"
                "# The JSON keeps the raw IDs as the source of truth;\n"
                "# this mapping is applied to MD/TXT/SRT on regeneration.\n"
                "\n"
                "[speakers]\n"
            )
            for sp in sorted(others, key=lambda p: -p.talk_time_s):
                talk_min = sp.talk_time_s / 60.0
                f.write(
                    f'{sp.id} = ""  # {sp.n_segments} segments, '
                    f"{talk_min:.1f} min spoken\n"
                )
    except OSError:
        return None
    return path


@dataclass
class SpeakerProfile:
    """Profile of a speaker detected in a session.

    `id` is the canonical label that appears in `TranscribedSegment.speaker_id`.
    If diarization knows the human name it is reflected in `name`.
    """
    id: str                          # "SPEAKER_00" or assigned name
    role: str = "others"             # "you" | "others"
    name: str | None = None          # human name if identified
    n_segments: int = 0
    talk_time_s: float = 0.0
    word_count: int = 0
    # Centroid embedding for cross-session matching (future).
    # Not persisted in the JSON by default; voice stores handle it separately.
    embedding: list[float] | None = field(default=None, repr=False)


class Diarizer:
    """Base interface. Real implementations live in optional submodules."""

    enabled: bool = False

    def diarize(
        self,
        audio_path: Path,
        segments: list[TranscribedSegment],
        speaker_role: str = "others",
    ) -> list[SpeakerProfile]:
        """Annotate `segments` (in-place) with `speaker_id` and return profiles.

        Args:
            audio_path: master WAV of the role to diarize (mono 16 kHz).
            segments: all session segments. Only those with
                `speaker == speaker_role` are mutated.
            speaker_role: role to diarize (typically "others").
        """
        raise NotImplementedError


class NoopDiarizer(Diarizer):
    """Does nothing. Default while the real implementation is not ready."""

    enabled = False

    def diarize(
        self,
        audio_path: Path,
        segments: list[TranscribedSegment],
        speaker_role: str = "others",
    ) -> list[SpeakerProfile]:
        return []


def make_diarizer(
    backend: str = "noop",
    pyannote_cfg: PyannoteConfig | None = None,
    whisperx_cfg: WhisperXConfig | None = None,
    whisper_cfg: WhisperConfig | None = None,
    voiceid_cfg: VoiceIdConfig | None = None,
) -> Diarizer:
    """Factory that selects the backend.

    Supported backends:
      - "noop": no-op (default), loads no model.
      - "pyannote": requires `pyannote.audio` installed + HF token.
      - "whisperx": extra pass at session close using WhisperX (word-level
        alignment + integrated diarization). Lives in the same venv as Jarvis
        (unified on 2026-05-17) and is invoked via subprocess to isolate VRAM.
        Improves speaker attribution on overlap and produces more coherent
        transcripts (fewer Whisper repetitions). Takes ~1.5-2x the audio
        duration on CPU at session close.
    """
    if backend in ("noop", "off", "none", "false"):
        return NoopDiarizer()
    if backend == "pyannote":
        try:
            from .diarize_pyannote import PyannoteDiarizer  # type: ignore
        except ImportError as e:
            raise RuntimeError(
                "Backend 'pyannote' not available. Install `pip install "
                "pyannote.audio>=3.3` and try again."
            ) from e
        return PyannoteDiarizer(cfg=pyannote_cfg)
    if backend == "whisperx":
        from .diarize_whisperx import WhisperXDiarizer  # type: ignore
        return WhisperXDiarizer(
            cfg=whisperx_cfg, whisper_cfg=whisper_cfg, pyannote_cfg=pyannote_cfg,
            voiceid_cfg=voiceid_cfg,
        )
    raise ValueError(f"Unknown diarization backend: {backend}")


# Forward reference for type hints without a circular import at runtime.
if TYPE_CHECKING:
    from .config import PyannoteConfig, VoiceIdConfig, WhisperConfig, WhisperXConfig  # noqa: F401
