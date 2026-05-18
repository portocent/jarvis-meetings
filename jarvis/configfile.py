"""Carga de configuración desde TOML en ~/.config/jarvis/config.toml.

Prioridad final que aplica `cli.py`:
    defaults (dataclasses) < archivo TOML < flags CLI

Diseño intencionalmente minimalista: sólo wireamos las claves que el resto del
código ya consume hoy. Agregar más es trivial — añadí entradas en
`_WHISPER_KEYS`, `_AUDIO_KEYS` o `_PATHS_KEYS`.

Ubicación por defecto:
    Linux / macOS:  $XDG_CONFIG_HOME/jarvis/config.toml
                    o ~/.config/jarvis/config.toml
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


# Tipos esperados por sección. Cada entrada: (atributo_dataclass, caster).
# El caster recibe el valor crudo del TOML y devuelve el tipo correcto, o
# levanta ValueError si el formato es inválido.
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
    """Ruta canónica del config, respetando XDG / APPDATA."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "jarvis" / CONFIG_FILENAME
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "jarvis" / CONFIG_FILENAME


def load_config_file(
    path: Path | None = None,
) -> tuple[dict[str, Any], Path | None]:
    """Carga el TOML como dict y devuelve (data, ruta_resuelta_o_None).

    Si `path` se especifica explícito y no existe, se levanta FileNotFoundError.
    Si se usa el default y no existe, se devuelve ({}, None) silenciosamente.
    """
    explicit = path is not None
    target = path or default_config_path()
    if not target.exists():
        if explicit:
            raise FileNotFoundError(f"No existe el archivo de config: {target}")
        return {}, None

    try:
        import tomllib  # Python 3.11+
    except ImportError:  # pragma: no cover
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ImportError as e:  # pragma: no cover
            raise RuntimeError(
                "Cargar config TOML requiere Python 3.11+ o el paquete `tomli`."
            ) from e

    with open(target, "rb") as f:
        data = tomllib.load(f)
    return data, target


def apply_config_data(cfg: Config, data: dict[str, Any]) -> list[str]:
    """Aplica el dict del TOML sobre `cfg`. Devuelve advertencias humanas."""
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
            warnings.append("`[diarize]` debe ser tabla; se ignora")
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
            warnings.append(f"sección desconocida '[{key}]' ignorada")

    return warnings


def _apply_section(
    target: AudioConfig | WhisperConfig | PathsConfig | DiarizeConfig | PyannoteConfig | WhisperXConfig,
    section: Any,
    schema: dict[str, Any],
    label: str,
    warnings: list[str],
    overrides: set[str] | None = None,
) -> None:
    """Aplica `section` (dict del TOML) sobre `target`.

    Si `overrides` está provisto, cada campo aplicado se registra como
    `"<label>.<key>"` en el set. Esto permite que presets posteriores
    (auto-tuning) sepan qué tocar y qué respetar.
    """
    if section is None:
        return
    if not isinstance(section, dict):
        warnings.append(f"`[{label}]` debe ser tabla; se ignora")
        return
    for key, value in section.items():
        caster = schema.get(key)
        if caster is None:
            warnings.append(f"`{label}.{key}` desconocida; ignorada")
            continue
        try:
            casted = _cast(value, caster)
        except (TypeError, ValueError) as e:
            warnings.append(f"`{label}.{key}` inválido ({e}); ignorado")
            continue
        setattr(target, key, casted)
        if overrides is not None:
            overrides.add(f"{label}.{key}")


def _cast(value: Any, caster: Any) -> Any:
    if caster == "list[str]":
        if not isinstance(value, list):
            raise ValueError("debe ser array")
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
            raise ValueError("debe ser array de floats")
        return [float(v) for v in value]
    if caster == "path":
        if not isinstance(value, str):
            raise ValueError("debe ser string")
        return Path(value).expanduser()
    if caster == "optional_int":
        if value is None:
            return None
        # TOML no tiene null nativo, así que aceptamos 0 / "" / "auto" como "sin fijar".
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
        raise ValueError("debe ser string o null")
    return caster(value)  # int / float / str / bool


# Template TOML para `--init-config`. Mantenelo corto y comentado: lo que el
# usuario vea acá es lo que va a copiar y modificar.
_TEMPLATE = """# ~/.config/jarvis/config.toml
# Configuración de Jarvis. Todos los campos son opcionales — los que no
# definas usan el default del código. Los flags CLI siempre ganan sobre esto.

[whisper]
# Idioma forzado: "es", "en" o "auto".
# language = "es"

# Nombres propios o términos de dominio. Se inyectan en el initial_prompt
# para que Whisper reconozca palabras fuera de su vocabulario natural del
# idioma activo (nombres en otro idioma, productos, jerga interna). Mantené
# la lista corta y específica para no contaminar el output con falsos
# positivos.
proper_nouns = [
  # "Jacobo",
  # "María",
  # "BIZSYS",
  # "Salesforce",
]

# Frases que Whisper aluciona cuando recibe silencio o ruido leve (firmas del
# dataset de subtítulos con el que fue entrenado: "Subtitles by ...", "Thanks
# for watching", etc.). El default ya cubre las más comunes — descomentá
# SÓLO para REEMPLAZAR la lista completa (no se acumula con el default). Para
# extender, copiá el default actual y agregá las tuyas.
# hallucination_blacklist = [
#   "subtitles by subtitle workshop",
#   "thanks for watching",
#   "gracias por ver",
# ]

# Modelo. Default: "large-v3". Opciones comunes: large-v3, medium, small, base.
# model_size = "large-v3"

# Compute. Default: auto (cuda+float16 si hay GPU, si no cpu+int8).
# device = "auto"
# compute_type = "auto"

# CPU-only: threads para inferencia (Whisper) cuando device se resuelve a "cpu".
# 0 = autodetectar (os.cpu_count()). En Macs con M-series y PCs sin GPU,
# subir cpu_threads acelera la transcripción linealmente hasta el #cores físicos.
# Si tu CPU tiene SMT/hyperthreading, probá primero con #cores físicos (no lógicos);
# pasar de ahí suele dar diminishing returns por contención de caché.
# cpu_threads = 0
# num_workers = 1  # subir solo si vas a transcribir varios chunks en paralelo

[audio]
# Ganancias relativas mic/sistema antes de mezclar. >1.0 amplifica.
# Si el mic suena bajo, primero subí el volumen del SOURCE en PulseAudio:
#   pactl set-source-volume @DEFAULT_SOURCE@ 130%
# y dejá mic_gain como amplificación residual suave (1.5–2.0). Pasar de
# 2.5 generalmente sólo amplifica ruido.
# mic_gain = 1.5
# system_gain = 1.0

# Umbrales VAD por silencio para chunking en modo batch.
# silence_rms = 250
# min_silence_ms = 700

[paths]
# Directorios de salida. Se crean si no existen. Acepta '~'.
# log_dir = "~/Jarvis_Logs"
# sessions_dir = "~/Jarvis_Logs/sessions"
# temp_dir = "~/Jarvis_Logs/temp_chunks"

[diarize]
# Backend de diarización al cerrar sesión. "noop" (default) no hace nada.
# "pyannote" requiere instalar `pyannote.audio` y aceptar términos en HF.
# backend = "noop"

[diarize.pyannote]
# Pipeline en Hugging Face. El default es 3.1; aceptá sus términos antes:
#   https://huggingface.co/pyannote/speaker-diarization-3.1
#   https://huggingface.co/pyannote/segmentation-3.0
# pipeline = "pyannote/speaker-diarization-3.1"

# Variable de entorno donde Jarvis lee tu token de Hugging Face.
# Por defecto: HF_TOKEN. Generá uno en https://huggingface.co/settings/tokens
# hf_token_env = "HF_TOKEN"

# Dispositivo. "auto" usa cuda si está disponible, si no cpu.
# device = "auto"

# Pistas para el clustering. Dejá comentado (o 0/"auto") para auto-detectar.
# Definí num_speakers SOLO si lo sabés con certeza (ej. reunión 1:1 → 2).
# num_speakers = 0
# min_speakers = 2
# max_speakers = 6

# Threads de torch para diarizar en CPU. 0 = autodetectar (os.cpu_count()).
# Compartido con [whisper].cpu_threads si pasás --cpu-threads por CLI.
# cpu_threads = 0

[diarize.whisperx]
# Backend opcional `whisperx`: re-procesa el WAV de others al cierre con
# alignment word-level + diarización integrada. Mejor para overlap.
# REQUIERE venv aislado:
#   uv venv --python 3.13 .venv-whisperx
#   uv pip install --python .venv-whisperx/bin/python -r requirements-whisperx.txt
# Activá con --diarize whisperx o backend = "whisperx" arriba.

# python_bin = ".venv-whisperx/bin/python"
# model = "auto"               # "auto" hereda whisper.model_size
# device = "auto"              # "auto" → cuda si hay GPU, si no cpu (mps no soportado)
# diar_model = "pyannote/speaker-diarization-3.1"   # opcional, override del modelo
# timeout_s = 1800
"""


def write_template(path: Path, overwrite: bool = False) -> Path:
    """Crea un template comentado en `path`. Devuelve la ruta final."""
    if path.exists() and not overwrite:
        raise FileExistsError(
            f"Ya existe {path}; usá --init-config --force para sobrescribir."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_TEMPLATE, encoding="utf-8")
    return path
