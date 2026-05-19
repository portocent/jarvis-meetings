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
    LLMConfig,
    OpenAICompatibleConfig,
    PathsConfig,
    PyannoteConfig,
    SummarizeConfig,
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
        _apply_section(
            cfg.summarize,
            summarize_section,
            _SUMMARIZE_KEYS,
            "summarize",
            warnings,
            overrides=ov,
        )

    known_sections = {"whisper", "audio", "paths", "diarize", "llm", "summarize"}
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
# name. List all with `./jarvis_dual --list-llm-presets`.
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
