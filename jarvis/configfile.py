"""Configuration loading from TOML at ~/.config/jarvis/config.toml.

Final precedence applied by `cli.py`:
    defaults (dataclasses) < TOML file < CLI flags

Intentionally minimalist design: we only wire the keys that the rest of the
code already consumes today. Adding more is trivial — add entries to
`_WHISPER_KEYS`, `_AUDIO_KEYS`, or `_PATHS_KEYS`.

Default location:
    Linux / macOS:  $XDG_CONFIG_HOME/jarvis/config.toml
                    or ~/.config/jarvis/config.toml
    Windows:        %APPDATA%/jarvis/config.toml
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .config import (
    AudioConfig,
    Config,
    DiarizeConfig,
    PathsConfig,
    PyannoteConfig,
    WhisperConfig,
    WhisperXConfig,
)

CONFIG_FILENAME = "config.toml"


# Expected types per section. Each entry: (dataclass_attribute, caster).
# The caster receives the raw TOML value and returns the correct type, or
# raises ValueError if the format is invalid.
_WHISPER_KEYS: dict[str, Any] = {
    "model_size": str,
    "device": str,
    "compute_type": str,
    "language": str,
    "beam_size": int,
    "log_prob_threshold": float,
    "compression_ratio_threshold": float,
    "no_speech_threshold": float,
    "vad_min_silence_ms": int,
    "temperatures": "list[float]",
    "proper_nouns": "list[str]",
    "hallucination_blacklist": "list[str]",
    "cpu_threads": int,
    "num_workers": int,
}

_AUDIO_KEYS: dict[str, Any] = {
    "sample_rate": int,
    "mic_gain": float,
    "system_gain": float,
    "frame_ms": int,
    "silence_rms": int,
    "min_silence_ms": int,
    "pre_roll_ms": int,
    "max_chunk_ms": int,
    "highpass_hz": int,
    "afftdn_nf_mic": int,
    "afftdn_nf_system": int,
    "dynaudnorm_f_mic": int,
    "dynaudnorm_g_mic": int,
    "dynaudnorm_f_system": int,
    "dynaudnorm_g_system": int,
}

_PATHS_KEYS: dict[str, Any] = {
    "log_dir": "path",
    "sessions_dir": "path",
    "temp_dir": "path",
}

_DIARIZE_KEYS: dict[str, Any] = {
    "backend": str,
}

_PYANNOTE_KEYS: dict[str, Any] = {
    "pipeline": str,
    "hf_token_env": str,
    "device": str,
    "num_speakers": "optional_int",
    "min_speakers": "optional_int",
    "max_speakers": "optional_int",
    "cpu_threads": int,
}

_WHISPERX_KEYS: dict[str, Any] = {
    "python_bin": str,
    "runner_script": str,
    "model": str,
    "device": str,
    "compute_type": str,
    "batch_size": int,
    "diar_model": "optional_str",
    "hf_token_env": str,
    "timeout_s": int,
}


def default_config_path() -> Path:
    """Canonical config path, honoring XDG / APPDATA."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "jarvis" / CONFIG_FILENAME
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "jarvis" / CONFIG_FILENAME


def load_config_file(
    path: Path | None = None,
) -> tuple[dict[str, Any], Path | None]:
    """Load the TOML as a dict and return (data, resolved_path_or_None).

    If `path` is explicitly specified and does not exist, FileNotFoundError is
    raised. If the default is used and does not exist, ({}, None) is returned
    silently.
    """
    explicit = path is not None
    target = path or default_config_path()
    if not target.exists():
        if explicit:
            raise FileNotFoundError(f"Config file does not exist: {target}")
        return {}, None

    try:
        import tomllib  # Python 3.11+
    except ImportError:  # pragma: no cover
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ImportError as e:  # pragma: no cover
            raise RuntimeError(
                "Loading the TOML config requires Python 3.11+ or the `tomli` package."
            ) from e

    with open(target, "rb") as f:
        data = tomllib.load(f)
    return data, target


def apply_config_data(cfg: Config, data: dict[str, Any]) -> list[str]:
    """Apply the TOML dict onto `cfg`. Returns human-readable warnings."""
    warnings: list[str] = []
    if not data:
        return warnings

    ov = cfg.user_overrides
    _apply_section(
        cfg.whisper, data.get("whisper"), _WHISPER_KEYS, "whisper", warnings, overrides=ov
    )
    _apply_section(cfg.audio, data.get("audio"), _AUDIO_KEYS, "audio", warnings, overrides=ov)
    _apply_section(cfg.paths, data.get("paths"), _PATHS_KEYS, "paths", warnings, overrides=ov)

    diarize_section = data.get("diarize")
    if diarize_section is not None:
        if not isinstance(diarize_section, dict):
            warnings.append("`[diarize]` must be a table; ignoring")
        else:
            scalar_only = {
                k: v for k, v in diarize_section.items()
                if k not in ("pyannote", "whisperx")
            }
            _apply_section(
                cfg.diarize, scalar_only, _DIARIZE_KEYS, "diarize", warnings, overrides=ov
            )
            pyannote_section = diarize_section.get("pyannote")
            if pyannote_section is not None:
                _apply_section(
                    cfg.diarize.pyannote,
                    pyannote_section,
                    _PYANNOTE_KEYS,
                    "diarize.pyannote",
                    warnings,
                    overrides=ov,
                )
            whisperx_section = diarize_section.get("whisperx")
            if whisperx_section is not None:
                _apply_section(
                    cfg.diarize.whisperx,
                    whisperx_section,
                    _WHISPERX_KEYS,
                    "diarize.whisperx",
                    warnings,
                    overrides=ov,
                )

    known_sections = {"whisper", "audio", "paths", "diarize"}
    for key in data.keys():
        if key not in known_sections:
            warnings.append(f"unknown section '[{key}]' ignored")

    return warnings


def _apply_section(
    target: AudioConfig | WhisperConfig | PathsConfig | DiarizeConfig | PyannoteConfig | WhisperXConfig,
    section: Any,
    schema: dict[str, Any],
    label: str,
    warnings: list[str],
    overrides: set[str] | None = None,
) -> None:
    """Apply `section` (TOML dict) onto `target`.

    If `overrides` is provided, every applied field is recorded as
    `"<label>.<key>"` in the set. This lets later presets (auto-tuning) know
    which values to adjust and which to leave alone.
    """
    if section is None:
        return
    if not isinstance(section, dict):
        warnings.append(f"`[{label}]` must be a table; ignoring")
        return
    for key, value in section.items():
        caster = schema.get(key)
        if caster is None:
            warnings.append(f"`{label}.{key}` is unknown; ignored")
            continue
        try:
            casted = _cast(value, caster)
        except (TypeError, ValueError) as e:
            warnings.append(f"`{label}.{key}` is invalid ({e}); ignored")
            continue
        setattr(target, key, casted)
        if overrides is not None:
            overrides.add(f"{label}.{key}")


def _cast(value: Any, caster: Any) -> Any:
    if caster == "list[str]":
        if not isinstance(value, list):
            raise ValueError("must be an array")
        out: list[str] = []
        for v in value:
            if v is None:
                continue
            s = str(v).strip()
            if s:
                out.append(s)
        return out
    if caster == "list[float]":
        if not isinstance(value, list):
            raise ValueError("must be an array of floats")
        return [float(v) for v in value]
    if caster == "path":
        if not isinstance(value, str):
            raise ValueError("must be a string")
        return Path(value).expanduser()
    if caster == "optional_int":
        if value is None:
            return None
        # TOML has no native null, so we accept 0 / "" / "auto" as "unset".
        if isinstance(value, str):
            stripped = value.strip().lower()
            if stripped in ("", "auto", "none", "null"):
                return None
        if isinstance(value, int) and value <= 0:
            return None
        return int(value)
    if caster == "optional_str":
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.lower() in ("", "none", "null", "auto"):
                return None
            return stripped
        raise ValueError("must be a string or null")
    return caster(value)  # int / float / str / bool


# TOML template for `--init-config`. Keep it short and commented: what the
# user sees here is what they will copy and modify.
_TEMPLATE = """# ~/.config/jarvis/config.toml
# Jarvis configuration. All fields are optional — anything you don't set
# uses the code default. CLI flags always win over this file.

[whisper]
# Forced language: "es", "en", or "auto".
# language = "es"

# Proper nouns or domain-specific terms. They are injected into the
# initial_prompt so Whisper recognizes words outside the natural vocabulary
# of the active language (foreign-language names, products, internal
# jargon). Keep the list short and specific so the output isn't polluted
# with false positives.
proper_nouns = [
  # "Jacobo",
  # "María",
  # "BIZSYS",
  # "Salesforce",
]

# Phrases Whisper hallucinates when it receives silence or mild noise
# (signatures from the subtitle dataset it was trained on: "Subtitles by ...",
# "Thanks for watching", etc.). The default already covers the most common
# ones — uncomment ONLY to REPLACE the full list (it does not merge with the
# default). To extend, copy the current default and append your own entries.
# hallucination_blacklist = [
#   "subtitles by subtitle workshop",
#   "thanks for watching",
#   "gracias por ver",
# ]

# Model. Default: "large-v3". Common options: large-v3, medium, small, base.
# model_size = "large-v3"

# Compute. Default: auto (cuda+float16 if a GPU is available, otherwise cpu+int8).
# device = "auto"
# compute_type = "auto"

# CPU-only: threads for inference (Whisper) when device resolves to "cpu".
# 0 = autodetect (os.cpu_count()). On Macs with M-series chips and PCs
# without a GPU, raising cpu_threads speeds up transcription linearly up to
# the number of physical cores. If your CPU has SMT/hyperthreading, try
# physical (not logical) cores first; going beyond that usually gives
# diminishing returns due to cache contention.
# cpu_threads = 0
# num_workers = 1  # raise only if you'll transcribe several chunks in parallel

[audio]
# Relative mic/system gains before mixing. >1.0 amplifies.
# If the mic sounds quiet, first raise the SOURCE volume in PulseAudio:
#   pactl set-source-volume @DEFAULT_SOURCE@ 130%
# and leave mic_gain as a gentle residual amplification (1.5–2.0). Going
# past 2.5 usually just amplifies noise.
# mic_gain = 1.5
# system_gain = 1.0

# Silence-based VAD thresholds for chunking in batch mode.
# silence_rms = 250
# min_silence_ms = 700

[paths]
# Output directories. Created if missing. '~' is accepted.
# log_dir = "~/Jarvis_Logs"
# sessions_dir = "~/Jarvis_Logs/sessions"
# temp_dir = "~/Jarvis_Logs/temp_chunks"

[diarize]
# Diarization backend to run on session close. "noop" (default) does nothing.
# "pyannote" requires installing `pyannote.audio` and accepting the HF terms.
# backend = "noop"

[diarize.pyannote]
# Hugging Face pipeline. The default is 3.1; accept its terms first:
#   https://huggingface.co/pyannote/speaker-diarization-3.1
#   https://huggingface.co/pyannote/segmentation-3.0
# pipeline = "pyannote/speaker-diarization-3.1"

# Environment variable Jarvis reads your Hugging Face token from.
# Default: HF_TOKEN. Generate one at https://huggingface.co/settings/tokens
# hf_token_env = "HF_TOKEN"

# Device. "auto" uses cuda if available, otherwise cpu.
# device = "auto"

# Hints for clustering. Leave commented (or 0/"auto") to auto-detect.
# These count OTHER people on the 'others' side (you are auto-counted as 1
# on the mic side). Set num_speakers ONLY if you know it for sure
# (e.g. 1:1 with a client → 1; standup with 4 attendees besides you → 4).
# Same flags apply to both pyannote and whisperx backends.
# num_speakers = 0
# min_speakers = 2
# max_speakers = 6

# Torch threads when diarizing on CPU. 0 = autodetect (os.cpu_count()).
# Shared with [whisper].cpu_threads if you pass --cpu-threads via CLI.
# cpu_threads = 0

[diarize.whisperx]
# Optional `whisperx` backend: re-processes the "others" WAV at close with
# word-level alignment + integrated diarization. Better for overlap.
# Installed with `./scripts/setup.sh` (same venv as Jarvis since 2026-05-17).
# Enable with --diarize whisperx or backend = "whisperx" above.

# python_bin = ""               # empty = sys.executable (same venv)
# model = "auto"               # "auto" inherits whisper.model_size
# device = "auto"              # "auto" → cuda if a GPU is available, otherwise cpu (mps not supported)
# diar_model = "pyannote/speaker-diarization-3.1"   # optional, overrides the model
# timeout_s = 1800
"""


def write_template(path: Path, overwrite: bool = False) -> Path:
    """Create a commented template at `path`. Returns the final path."""
    if path.exists() and not overwrite:
        raise FileExistsError(
            f"{path} already exists; use --init-config --force to overwrite."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_TEMPLATE, encoding="utf-8")
    return path
