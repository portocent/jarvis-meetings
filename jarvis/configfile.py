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

import json
import os
import re
from pathlib import Path
from typing import Any

from .config import (
    AudioConfig,
    Config,
    DiarizeConfig,
    LLMConfig,
    OpenAICompatibleConfig,
    PathsConfig,
    PyannoteConfig,
    RagConfig,
    SpeakersConfig,
    SummarizeConfig,
    UIConfig,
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
    "backend": str,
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
    # Saved devices by NAME (macOS). Empty = not configured. The interactive
    # picker writes these keys back after a successful choice.
    "mic_device_name": str,
    "monitor_device_name": str,
    # macOS: auto switch/restore system output via the Multi-Output Device.
    "auto_switch_output": bool,
}

_PATHS_KEYS: dict[str, Any] = {
    "log_dir": "path",
    "sessions_dir": "path",
    "temp_dir": "path",
    # Optional explicit override for the cross-session people catalog.
    # Leave unset to use the XDG-default (`~/.config/jarvis/people.toml`).
    "people_file": "path",
    "audio_archive_dir": "path",
    "audio_archive_after_days": int,
    "audio_archive_keep_months": int,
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
    "update_check_days": int,
}

_VOICEID_KEYS: dict[str, Any] = {
    "enabled": bool,
    "model": str,
    "device": str,
    "threshold": float,
    "suggest_threshold": float,
    "hf_token_env": str,
    "update_check_days": int,
    "store_dir": "path",
    "min_speaker_seconds": float,
}

_LLM_KEYS: dict[str, Any] = {
    "provider": str,
    "max_input_tokens": int,
    "max_output_tokens": int,
}

_OPENAI_COMPAT_KEYS: dict[str, Any] = {
    "base_url": str,
    "api_key_env": str,
    "model": str,
    "extra_headers": "dict[str,str]",
    "audit_log": str,
    "timeout_s": float,
}

_SUMMARIZE_KEYS: dict[str, Any] = {
    "auto": bool,
    "idempotent": bool,
    "max_retries": int,
    "max_input_tokens": int,
    "max_output_tokens": int,
    "language": str,
    "system_prompt": str,
}

_SUMMARIZE_ARCHITECTURE_KEYS: dict[str, Any] = {
    "enabled": bool,
    "max_output_tokens": int,
    "system_prompt": str,
}

_UI_KEYS: dict[str, Any] = {
    "prompt_title_at_close": bool,
}

_SPEAKERS_KEYS: dict[str, Any] = {
    "me": str,
}

_EXPORT_OBSIDIAN_KEYS: dict[str, Any] = {
    "enabled": bool,
    "vault_path": str,
    "subfolder": str,
    "meetings_subdir": str,
    "people_subdir": str,
    "daily_subdir": str,
    "topics_subdir": str,
    "architecture_subdir": str,
    "transcript_mode": str,
    "auto_on_summarize": bool,
}

_RAG_KEYS: dict[str, Any] = {
    "enabled": bool,
    "index_name": str,
    "embedding_model": str,
    "graph_degree": int,
    "complexity": int,
    "max_chunk_chars": int,
    "chunk_overlap_chars": int,
    "top_k": int,
    "context_format": str,
    "ask_system_prompt": str,
    "auto_plan": bool,
    "planner_system_prompt": str,
    "plan_fallback_unfiltered": bool,
    "wide_fallback": bool,
    "wide_max_sessions": int,
    "wide_max_chars": int,
    "wide_max_chars_per_session": int,
}

# Required fields for `[llm.presets.<name>]`; `description` and
# `extra_headers` are optional.
_PRESET_REQUIRED = ("base_url", "api_key_env", "model")
_PRESET_OPTIONAL = ("description", "extra_headers")


def _apply_llm_presets(
    cfg: "Config", presets_section: Any, warnings: list[str]
) -> None:
    """Parse `[llm.presets.*]` sub-tables into `cfg.llm.custom_presets`.

    Each `[llm.presets.<name>]` becomes an `LLMPreset` entry. Required
    fields: `base_url`, `api_key_env`, `model`. Optional: `description`,
    `extra_headers` (a TOML inline table of string → string).
    """
    from .llm.presets import LLMPreset  # local import to avoid cycle

    if not isinstance(presets_section, dict):
        warnings.append("`[llm.presets]` must be a table; ignoring")
        return
    for preset_name, preset_data in presets_section.items():
        if not isinstance(preset_data, dict):
            warnings.append(
                f"`[llm.presets.{preset_name}]` must be a table; ignoring"
            )
            continue
        missing = [k for k in _PRESET_REQUIRED if k not in preset_data]
        if missing:
            warnings.append(
                f"`[llm.presets.{preset_name}]` missing required fields: "
                f"{', '.join(missing)}; ignoring"
            )
            continue
        unknown = [
            k for k in preset_data
            if k not in (_PRESET_REQUIRED + _PRESET_OPTIONAL)
        ]
        for u in unknown:
            warnings.append(
                f"`[llm.presets.{preset_name}].{u}` unknown; ignored"
            )
        try:
            headers_raw = preset_data.get("extra_headers", {}) or {}
            if not isinstance(headers_raw, dict):
                raise ValueError("extra_headers must be a table of strings")
            headers: dict[str, str] = {}
            for k, v in headers_raw.items():
                if not isinstance(k, str) or not isinstance(v, str):
                    raise ValueError(
                        "extra_headers keys/values must be strings"
                    )
                headers[k] = v
            preset = LLMPreset(
                name=str(preset_name),
                description=str(preset_data.get("description", "(custom)")),
                base_url=str(preset_data["base_url"]),
                api_key_env=str(preset_data["api_key_env"]),
                model=str(preset_data["model"]),
                extra_headers=headers,
            )
        except (ValueError, TypeError) as e:
            warnings.append(
                f"`[llm.presets.{preset_name}]` invalid: {e}; ignoring"
            )
            continue
        cfg.llm.custom_presets[preset.name] = preset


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
                if k not in ("pyannote", "whisperx", "voiceid")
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
            voiceid_section = diarize_section.get("voiceid")
            if voiceid_section is not None:
                _apply_section(
                    cfg.diarize.voiceid,
                    voiceid_section,
                    _VOICEID_KEYS,
                    "diarize.voiceid",
                    warnings,
                    overrides=ov,
                )

    llm_section = data.get("llm")
    if llm_section is not None:
        if not isinstance(llm_section, dict):
            warnings.append("`[llm]` must be a table; ignoring")
        else:
            # Sub-tables go to dedicated handlers; everything else is
            # forwarded to LLMConfig as scalars.
            _SUB_TABLES = {"openai_compat", "presets"}
            scalar_only = {
                k: v for k, v in llm_section.items() if k not in _SUB_TABLES
            }
            _apply_section(
                cfg.llm, scalar_only, _LLM_KEYS, "llm", warnings, overrides=ov
            )
            openai_compat_section = llm_section.get("openai_compat")
            if openai_compat_section is not None:
                _apply_section(
                    cfg.llm.openai_compat,
                    openai_compat_section,
                    _OPENAI_COMPAT_KEYS,
                    "llm.openai_compat",
                    warnings,
                    overrides=ov,
                )
            presets_section = llm_section.get("presets")
            if presets_section is not None:
                _apply_llm_presets(cfg, presets_section, warnings)

    summarize_section = data.get("summarize")
    if summarize_section is not None:
        if not isinstance(summarize_section, dict):
            warnings.append("`[summarize]` must be a table; ignoring")
        else:
            scalar_only = {
                k: v for k, v in summarize_section.items()
                if k != "architecture"
            }
            _apply_section(
                cfg.summarize,
                scalar_only,
                _SUMMARIZE_KEYS,
                "summarize",
                warnings,
                overrides=ov,
            )
            architecture_section = summarize_section.get("architecture")
            if architecture_section is not None:
                _apply_section(
                    cfg.summarize.architecture,
                    architecture_section,
                    _SUMMARIZE_ARCHITECTURE_KEYS,
                    "summarize.architecture",
                    warnings,
                    overrides=ov,
                )

    rag_section = data.get("rag")
    if rag_section is not None:
        _apply_section(
            cfg.rag,
            rag_section,
            _RAG_KEYS,
            "rag",
            warnings,
            overrides=ov,
        )

    ui_section = data.get("ui")
    if ui_section is not None:
        _apply_section(
            cfg.ui,
            ui_section,
            _UI_KEYS,
            "ui",
            warnings,
            overrides=ov,
        )

    speakers_section = data.get("speakers")
    if speakers_section is not None:
        _apply_section(
            cfg.speakers,
            speakers_section,
            _SPEAKERS_KEYS,
            "speakers",
            warnings,
            overrides=ov,
        )

    export_section = data.get("export")
    if export_section is not None:
        if not isinstance(export_section, dict):
            warnings.append("`[export]` must be a table; ignoring")
        else:
            obsidian_section = export_section.get("obsidian")
            if obsidian_section is not None:
                _apply_section(
                    cfg.export.obsidian,
                    obsidian_section,
                    _EXPORT_OBSIDIAN_KEYS,
                    "export.obsidian",
                    warnings,
                    overrides=ov,
                )
            for key in export_section:
                if key != "obsidian":
                    warnings.append(
                        f"unknown sub-section '[export.{key}]' ignored"
                    )

    known_sections = {
        "whisper", "audio", "paths", "diarize", "llm", "summarize", "rag",
        "ui", "export", "speakers",
    }
    for key in data.keys():
        if key not in known_sections:
            warnings.append(f"unknown section '[{key}]' ignored")

    return warnings


def _apply_section(
    target: Any,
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
    if caster == "dict[str,str]":
        if not isinstance(value, dict):
            raise ValueError("must be a table (string → string)")
        out: dict[str, str] = {}
        for k, v in value.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise ValueError("all keys and values must be strings")
            out[k] = v
        return out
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

# Cross-session people catalog (PR 2a: voice identity).
# Default: <XDG_CONFIG_HOME or ~/.config>/jarvis/people.toml
# Used by --label-speakers, --list-sessions and --list-people.
# people_file = "~/.config/jarvis/people.toml"

# Move session audio older than N days to another disk as Opus 32 kbps
# (<dir>/YYYY-MM/<session>/), and delete month folders older than M months.
# Transcripts and summaries stay. Unset = off. Bring one back with
# --restore-audio SESSION_ID. Manual run: --archive-audio [--dry-run].
# audio_archive_dir = "/mnt/backup/Jarvis_Audio"
# audio_archive_after_days = 30
# audio_archive_keep_months = 12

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
# update_check_days = 30        # how many days between online "is there a new version?" checks
                                # against Hugging Face for pyannote models. Within the window the
                                # runner sets HF_HUB_OFFLINE=1 and uses ~/.cache/huggingface/ only
                                # (zero outbound HTTP). 0 = always check (legacy). Big number = never.

[diarize.voiceid]
# Automatic voice fingerprinting (§3.9 Block B). Recognizes known people by
# their voice in NEW sessions and pre-fills <id>.speakers.toml, removing the
# manual SPEAKER_XX → name step. Runs AFTER diarization (independent of the
# pyannote/whisperx backend and the device): it embeds each speaker from
# <id>.others.wav and matches against ~/.config/jarvis/voices/.
#
# Auto-recognition activates by itself once you have enrolled at least one
# person. Seed the store with `./jarvis-cli --learn-voices` (from sessions
# you already labeled) or just label new sessions normally.

# enabled = true                # master switch (matching also needs a non-empty store)
# model = "pyannote/embedding"  # accept its terms on HF; changing it needs --learn-voices --rebuild
# device = "auto"               # "auto" = CPU (cheap, avoids VRAM contention; MPS flaky on Mac)
# threshold = 0.80              # cosine >= this ⇒ auto-write the name (annotated, you verify)
# suggest_threshold = 0.70      # cosine in [suggest_threshold, threshold) ⇒ suggestion only
# hf_token_env = "HF_TOKEN"     # same token as diarization
# update_check_days = 30        # check HF for model updates at most once a month;
                                # within the window the loader sets HF_HUB_OFFLINE=1
                                # and uses only the local cache (same policy + same
                                # ~/.cache/jarvis/hf_last_check.json as whisperx). 0 = always.
# min_speaker_seconds = 3.0     # skip speakers with less audio (unreliable fingerprint)
# store_dir = "~/.config/jarvis/voices"   # override the store location

[llm]
# AI layer (§5.17), PROVIDER-AGNOSTIC. The post-session pipeline (§5.18)
# and any future agent talk through the same `LLMClient` interface. The
# MVP ships one backend, "openai_compat", which speaks the OpenAI Chat
# Completions HTTP protocol. That single backend talks to OpenAI directly,
# OpenRouter (a gateway to Claude/GPT/Gemini/Llama/etc.), Ollama,
# vLLM, LM Studio and any other compatible server.
# provider = "openai_compat"
# max_input_tokens = 180000          # margin under typical model windows
# max_output_tokens = 8192

[llm.openai_compat]
# Pick a provider by overriding base_url + api_key_env + model. Examples:
#
#   OpenRouter (default; one API key → 100+ models):
#     base_url    = "https://openrouter.ai/api/v1"
#     api_key_env = "OPENROUTER_API_KEY"
#     model       = "anthropic/claude-sonnet-4.5"   # or "openai/gpt-4o", etc.
#
#   OpenAI direct:
#     base_url    = "https://api.openai.com/v1"
#     api_key_env = "OPENAI_API_KEY"
#     model       = "gpt-4o"
#
#   Ollama (local, no cost):
#     base_url    = "http://localhost:11434/v1"
#     api_key_env = "OLLAMA_API_KEY"   # any value; not validated
#     model       = "llama3.1:8b"

# base_url    = "https://openrouter.ai/api/v1"
# api_key_env = "OPENROUTER_API_KEY"
# model       = "anthropic/claude-sonnet-4.5"

# Optional extra HTTP headers. OpenRouter accepts "HTTP-Referer" and
# "X-Title" for attribution (not required, just nicer in their dashboard).
# extra_headers = { "HTTP-Referer" = "https://github.com/you/your-fork", "X-Title" = "Jarvis" }

# Append-only JSONL audit log (timestamps + token counts + cost + latency).
# Empty string disables. Inspect with:
#   tail -f ~/Jarvis_Logs/llm_calls.jsonl | jq '.'
# audit_log = "~/Jarvis_Logs/llm_calls.jsonl"

# Per-request timeout in seconds (total, including streaming).
# timeout_s = 120.0

# Custom LLM presets. Each [llm.presets.<name>] becomes selectable via
# `--llm-preset <name>`. Required: base_url, api_key_env, model.
# Optional: description, extra_headers. Shadows built-ins with the same
# name. List all with `./jarvis-cli --list-llm-presets`.
#
# [llm.presets.my-jarvis]
# description = "OpenRouter Sonnet with my fork attribution"
# base_url    = "https://openrouter.ai/api/v1"
# api_key_env = "OPENROUTER_API_KEY"
# model       = "anthropic/claude-sonnet-4.5"
# extra_headers = { "HTTP-Referer" = "https://github.com/me/fork", "X-Title" = "Jarvis (my fork)" }

[summarize]
# Post-session pipeline (§5.18): turns the transcript into a summary
# + decisions + action items using the LLM configured above.
# By default OFF. The recommended flow is to label speakers first
# (interactive TUI), re-finalize the transcript with the real names,
# and THEN summarize manually — so the LLM sees `Alice`/`Bob` instead
# of `SPEAKER_01`/`SPEAKER_02`. Set this to true to skip the manual
# step and summarize automatically right after the session ends.
# auto = false

# Skip re-running when the transcript hash hasn't changed. Use
# `--re-summarize <id>` to force regardless.
# idempotent = true

# Output language. "auto" = match the transcript's metadata.language
# (default; recommended). Otherwise an ISO code: "en", "es", "fr", ...
# language = "auto"

# Max times the pipeline retries when the model returns a malformed
# JSON payload (next attempt includes the error message for correction).
# max_retries = 2

# Architecture-focused second pass. It runs after the normal summary
# and writes `<session>.architecture.md` plus `<session>.architecture.json`.
# The brief highlights architecture topics, risks, decisions, pending
# questions, and specific architecture tasks, including useful inferred
# work clearly marked as inferred.
#
# [summarize.architecture]
# enabled = true
# max_output_tokens = 0
# system_prompt = ""


[rag]
# Cross-session semantic search (§5.19). Uses LEANN — a graph-based
# vector index that stays small on disk and runs entirely locally
# (embeddings via sentence-transformers, no API calls). Enables:
#   ./jarvis-cli --ask "what did we decide about the rollout"
#   ./jarvis-cli --search "rollout" --k 10
#   ./jarvis-cli --reindex          # rebuild from scratch
#
# At the end of every `--summarize` call, the new session is added to
# the index incrementally (~2-5 s overhead). No daemon stays running.
#
# Default index location: <paths.log_dir>/rag/<index_name>.leann*
# (typically ~/Jarvis_Logs/rag/meetings.leann*)

# Master kill switch. Set false to keep summarize untouched and have
# --ask / --search / --reindex print a clear "RAG disabled" error.
# enabled = true

# Logical name of the index. Multiple indexes (one per topic) are
# supported via separate config files + --config, but the MVP uses one.
# index_name = "meetings"

# Embedding model. Local sentence-transformers download on first run.
# Alternatives, smaller → larger / faster → better recall:
#   "intfloat/multilingual-e5-base"    → 768 dims, ~1 GB, English+Spanish OK
#   "intfloat/multilingual-e5-large"   → 1024 dims, ~2 GB, recommended (default)
#   "BAAI/bge-m3"                      → 1024 dims, multilingual + sparse
# embedding_model = "intfloat/multilingual-e5-large"

# Default top-K for --ask and --search. Higher = more context to the
# LLM but more tokens (and cost). The summarize pipeline doesn't use
# this — only retrieval-time consumers do.
# top_k = 8

# How to format retrieved chunks in the --ask prompt:
#   "metadata" → include session_id + date + speakers (LLM can cite)
#   "plain"    → just the text (cheaper, no citations)
# context_format = "metadata"

# LLM query planner: before retrieval, do one cheap LLM call to
# rewrite the question and propose filters (type / since / until /
# session_id) inferred from natural language. Makes `--ask "qué
# decidimos hoy?"` work without forcing the user to remember
# `--type decision --since $(date +%%F)`.
#
# Explicit CLI filters always win over the planner. Pass --no-plan
# on a single call to skip the planner (deterministic, ~150 ms
# faster, no extra LLM call). Use --show-plan to see what was
# decided and why.
# auto_plan = true

# Override the planner's system prompt. Empty = built-in default
# from jarvis/pipelines/query_planner.py. Customize when you want
# domain-specific heuristics (e.g. Atlassian project codenames).
# planner_system_prompt = ""

# When the planner's filters narrow retrieval to 0 chunks, retry
# once WITHOUT filters so you get *some* answer instead of an
# empty "no matches". Set false to surface the empty result
# directly (useful when debugging the planner).
# plan_fallback_unfiltered = true

# "Wide" mode — feeds the LLM the FULL transcript(s) of the most
# relevant session(s) instead of chunk-grade snippets. Two paths:
#   - Auto-fallback: when both filtered AND unfiltered chunked
#     retrieval returned 0 chunks, load full transcripts so the LLM
#     can read everything and reason from there. Useful when the
#     embedding model missed the relevant turn or when the query
#     uses unusual phrasing.
#   - Forced via `--wide` on the CLI: skip chunked retrieval
#     entirely. Best for generic questions ("resumime todo lo de
#     hoy", "qué se habló esta semana") where snippet-grade context
#     is too narrow.
# Cost: ~5-20k tokens per loaded session transcript. Capped below.
# wide_fallback = true

# Max number of session transcripts to load in one wide call.
# 5 covers a working week. Recent sessions are preferred.
# wide_max_sessions = 5

# Hard ceiling on total characters across all loaded transcripts.
# ~4 chars per token, so 200_000 ≈ 50k tokens. Adjust to match
# your model's context window (Gemini 1.5+ / Claude / GPT-4o all
# accept this comfortably).
# wide_max_chars = 200000

# Per-session ceiling. Prevents one 6-hour standup from
# monopolizing the budget. 80_000 ≈ 20k tokens.
# wide_max_chars_per_session = 80000


[ui]
# Interactive UX knobs that don't affect inference / quality.

# If true, when a recording session finishes Jarvis prompts on stdin for
# a meeting title. Useful if your meetings start fast and you don't want
# to type `--title "..."` at the beginning: you set the title at the END,
# when you naturally know what it was about. The value is written to
# `metadata.meeting_title` BEFORE the MD/JSON are finalized, so the title
# flows through the whole pipeline (transcript header, summarize, RAG
# planner) without needing a follow-up --re-finalize.
#
# Skipped silently when:
#   - `--title "..."` was already passed on the command line (CLI wins).
#   - stdin is not a TTY (cron / piped runs / launched from keybindings
#     without a terminal).
#   - the user hits Enter without typing anything (treated as "skip").
#
# To rename an already-recorded session, use:
#   ./jarvis-cli --set-title <session_id> --title "Sprint Retro Q3"
# Default: false (current behavior).
# prompt_title_at_close = false


[export.obsidian]
# Mirror your sessions into an Obsidian vault as a knowledge graph
# (§5.20): one meeting note per session, one person note per canonical
# name in `people.toml`, one daily note per date, and one topic note per
# LLM-extracted topic. Cross-references are bidirectional via [[wikilinks]].
#
# Everything inside `<!-- jarvis:managed:start:X -->` markers is owned
# by Jarvis (overwritten on every export); everything outside is owned
# by you (preserved across runs).
#
# CLI:
#   ./jarvis-cli --export-obsidian <id>
#   ./jarvis-cli --export-obsidian-all                 (idempotent batch)
#   ./jarvis-cli --export-obsidian-all --since 2026-05-01

# Master switch. Off by default so users who don't use Obsidian aren't
# surprised by a new folder appearing under `~/obsidian_vault/Jarvis/`.
# enabled = true

# Absolute or ~-prefixed path to your Obsidian vault. REQUIRED when
# `enabled = true`. The exporter never creates the vault root itself —
# create the Obsidian vault first, then point this at it.
# vault_path = "~/obsidian_vault"

# Sub-path under the vault root that owns all Jarvis-generated notes.
# Keeps Jarvis output cleanly separated from hand-written notes. Set to
# "" to write at the vault root (NOT recommended — `Daily/` etc. would
# collide with Obsidian's own daily-notes plugin).
# Default: "Jarvis"
# subfolder = "Jarvis"

# Subdirectory names under `<vault>/<subfolder>/`. Configurable for
# users with their own organizational scheme (e.g. "01-meetings/").
# meetings_subdir = "Meetings"
# people_subdir   = "People"
# daily_subdir    = "Daily"

# One markdown file per topic (`Topics/AWS migration.md`). Each file
# has a managed block listing every meeting tagged with that topic
# across the whole backlog. Set to "" to disable topic notes — topics
# still appear in meeting frontmatter and inline links.
# Default: "Topics"
# topics_subdir = "Topics"

# Standalone architecture notes, written ONLY by --export-architecture /
# --export-architecture-all. Each `Architecture/<date title> (Architecture).md`
# links back to its meeting note via a wikilink and is never touched by the
# regular meeting export, so it is safe alongside an already-organized vault
# (no duplication / reorganization). Set to "" to disable.
# Default: "Architecture"
# architecture_subdir = "Architecture"

# How to embed the transcript in each meeting note.
#   "collapsed"     → folded `> [!example]-` callout (RECOMMENDED).
#   "full"          → transcript inline, expanded. Heavy notes.
#   "summary_only"  → transcript NOT included. The original `<id>.md`
#                     in `~/Jarvis_Logs` is still the source of truth.
#   "none"          → alias of "summary_only".
# transcript_mode = "collapsed"

# When true, every successful `--summarize` / `--re-summarize`
# automatically writes the just-summarized session into the vault.
# Failures here NEVER fail the summarize — they're logged as warnings
# with the exact recovery command.
# Default: false
# auto_on_summarize = true
"""


def _set_toml_scalar(lines: list[str], section: str, key: str, value: str) -> list[str]:
    """Set `key = value` inside `[section]` of a TOML file held as lines.

    Preserves comments and the rest of the file. If the section or the key
    is missing they are appended (section at the end of the file).
    """
    header = f"[{section}]"
    start = None
    for i, ln in enumerate(lines):
        if ln.strip() == header:
            start = i
            break
    if start is None:
        return lines + ["", header, f"{key} = {json.dumps(value)}"]
    end = len(lines)
    for i in range(start + 1, len(lines)):
        stripped = lines[i].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            end = i
            break
    pat = re.compile(rf"^{re.escape(key)}\s*=")
    for i in range(start + 1, end):
        if pat.match(lines[i].strip()):
            lines[i] = f"{key} = {json.dumps(value)}"
            return lines
    lines.insert(end, f"{key} = {json.dumps(value)}")
    return lines


def save_audio_device_names(
    mic: str | None = None,
    monitor: str | None = None,
    path: Path | None = None,
) -> Path:
    """Persist `[audio] mic_device_name` / `monitor_device_name` in config.toml.

    Values are device NAMES (not avfoundation indexes) so the choice survives
    reboots. Pass None for a side to leave it untouched. Creates a minimal
    config file when it doesn't exist yet. Returns the written path.
    """
    target = path or default_config_path()
    updates = {"mic_device_name": mic, "monitor_device_name": monitor}
    if target.exists():
        lines = target.read_text(encoding="utf-8").splitlines()
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        lines = ["# Jarvis configuration.", "", "[audio]"]
    for key, value in updates.items():
        if value is None or value == "":
            continue
        lines = _set_toml_scalar(lines, "audio", key, value)
    target.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    return target


def write_template(path: Path, overwrite: bool = False) -> Path:
    """Create a commented template at `path`. Returns the final path."""
    if path.exists() and not overwrite:
        raise FileExistsError(
            f"{path} already exists; use --init-config --force to overwrite."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_TEMPLATE, encoding="utf-8")
    return path
