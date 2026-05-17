"""Configuración global del pipeline de transcripción.

Todas las constantes viven aquí para que el resto de módulos sea fácil de leer
y para preparar la migración futura a un TOML en ~/.config/jarvis/config.toml.
"""

from __future__ import annotations

import os
import platform
import site
from dataclasses import dataclass, field
from pathlib import Path

HOME = Path.home()
SYSTEM = platform.system()  # "Linux", "Darwin", "Windows"


@dataclass
class AudioConfig:
    sample_rate: int = 16000
    bytes_per_sample: int = 2
    mic_gain: float = 1.5
    system_gain: float = 1.0

    frame_ms: int = 100
    silence_rms: int = 250
    min_silence_ms: int = 700
    pre_roll_ms: int = 300
    max_chunk_ms: int = 30_000

    highpass_hz: int = 80
    afftdn_nf_mic: int = -25
    afftdn_nf_system: int = -20
    dynaudnorm_f_mic: int = 150
    dynaudnorm_g_mic: int = 10
    dynaudnorm_f_system: int = 200
    dynaudnorm_g_system: int = 15


@dataclass
class WhisperConfig:
    model_size: str = "large-v3"
    device: str = "auto"           # "auto" | "cuda" | "cpu"
    compute_type: str = "auto"     # "auto" | "float16" | "int8_float16" | "int8" | "float32"
    beam_size: int = 10
    language: str = "es"           # "es" | "en" | "auto"
    # Threading para CPU (sin GPU). 0 = autodetectar todos los cores físicos
    # (default de CTranslate2). Solo se aplica cuando device se resuelve a "cpu".
    # Se propaga también a torch (pyannote/diarización) al cargar la pipeline.
    cpu_threads: int = 0
    # Workers paralelos de Whisper. Útil para procesar varios chunks a la vez.
    # Por defecto 1 (un solo worker secuencial) porque nuestro pipeline ya
    # serializa chunks via cola. Subirlo > 1 multiplica RAM por worker.
    num_workers: int = 1
    log_prob_threshold: float = -1.5
    compression_ratio_threshold: float = 2.6
    no_speech_threshold: float = 0.6
    vad_min_silence_ms: int = 500
    temperatures: list[float] = field(default_factory=lambda: [0.0, 0.2, 0.4, 0.6])
    # Nombres propios o términos específicos del dominio (ej. nombres de
    # participantes en otro idioma, productos, jerga). Se inyectan en el
    # initial_prompt para sesgar a Whisper sólo hacia esos tokens, sin
    # arrastrar todo el output hacia un dominio.
    proper_nouns: list[str] = field(default_factory=list)

    # Frases típicas que Whisper "aluciona" cuando recibe silencio o ruido
    # leve (firmas del dataset de subtítulos con el que fue entrenado). La
    # comparación es contra el texto normalizado (lowercase, sin puntuación,
    # espacios colapsados). Cada entrada se interpreta como match completo
    # tras normalizar. El TOML puede sobrescribir o extender esta lista.
    hallucination_blacklist: list[str] = field(default_factory=lambda: [
        "subtitles by subtitle workshop",
        "subtitles by the amara org community",
        "subtitles by amara org community",
        "subtitles by amara org",
        "subtitled by",
        "subtitles",
        "thanks for watching",
        "thank you for watching",
        "thanks for watching everyone",
        "please subscribe",
        "subscribe to my channel",
        "subscribe to the channel",
        "like and subscribe",
        "like comment and subscribe",
        "translated by",
        "gracias por ver",
        "gracias por ver el video",
        "suscríbete",
        "suscribete",
        "música",
        "music",
        "♪",
        "♪ ♪",
        "♪ ♪ ♪",
    ])


@dataclass
class PathsConfig:
    log_dir: Path = field(default_factory=lambda: HOME / "Jarvis_Logs")
    sessions_dir: Path = field(default_factory=lambda: HOME / "Jarvis_Logs" / "sessions")
    temp_dir: Path = field(default_factory=lambda: HOME / "Jarvis_Logs" / "temp_chunks")

    def ensure(self) -> None:
        for p in (self.log_dir, self.sessions_dir, self.temp_dir):
            p.mkdir(parents=True, exist_ok=True)


@dataclass
class PyannoteConfig:
    pipeline: str = "pyannote/speaker-diarization-3.1"
    hf_token_env: str = "HF_TOKEN"
    device: str = "auto"
    num_speakers: int | None = None
    min_speakers: int | None = None
    max_speakers: int | None = None
    # Threads de torch al diarizar en CPU. 0 = autodetectar (os.cpu_count()).
    # Solo se aplica si el device efectivo es "cpu". En GPU torch maneja sus
    # propios streams.
    cpu_threads: int = 0


@dataclass
class DiarizeConfig:
    backend: str = "noop"
    pyannote: PyannoteConfig = field(default_factory=PyannoteConfig)


@dataclass
class Config:
    audio: AudioConfig = field(default_factory=AudioConfig)
    whisper: WhisperConfig = field(default_factory=WhisperConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    diarize: DiarizeConfig = field(default_factory=DiarizeConfig)
    system: str = SYSTEM


def setup_cuda_libs() -> list[str]:
    """En Linux, añade las libs CUDA instaladas por pip a LD_LIBRARY_PATH.

    Esto debe llamarse ANTES de importar faster_whisper / ctranslate2.
    Devuelve la lista de paths añadidos (puede estar vacía si no hay GPU/libs).
    En macOS/Windows no hace nada.
    """
    if SYSTEM != "Linux":
        return []

    candidates: list[Path] = []
    seen: set[str] = set()
    search_roots = []
    try:
        search_roots.extend(site.getsitepackages())
    except Exception:
        pass
    try:
        search_roots.append(site.getusersitepackages())
    except Exception:
        pass

    for root in search_roots:
        if not root or root in seen:
            continue
        seen.add(root)
        nvidia_root = Path(root) / "nvidia"
        if not nvidia_root.exists():
            continue
        for sub in ("cublas/lib", "cudnn/lib"):
            p = nvidia_root / sub
            if p.exists():
                candidates.append(p)

    if not candidates:
        return []

    new_paths = [str(p) for p in candidates]
    current = os.environ.get("LD_LIBRARY_PATH", "")
    parts = new_paths + ([current] if current else [])
    os.environ["LD_LIBRARY_PATH"] = ":".join(parts)
    return new_paths


def resolve_device(cfg: WhisperConfig) -> tuple[str, str]:
    """Resuelve `auto` a un (device, compute_type) válido para faster-whisper.

    - cuda + float16 si hay GPU NVIDIA.
    - cpu + int8 si no (buena performance/calidad en x86 con AVX2/AVX512 y
      en Apple Silicon — CTranslate2 dispatcha al kernel apropiado).
    Llamar SOLO después de setup_cuda_libs().
    """
    device = cfg.device
    if device == "auto":
        device = "cpu"
        try:
            import ctranslate2  # type: ignore

            if ctranslate2.get_cuda_device_count() > 0:
                device = "cuda"
        except Exception:
            device = "cpu"

    compute_type = cfg.compute_type
    if compute_type == "auto":
        compute_type = "float16" if device == "cuda" else "int8"

    return device, compute_type


def resolve_cpu_threads(cfg: WhisperConfig) -> int:
    """Devuelve el número de threads a usar en CPU (0 ⇒ os.cpu_count()).

    Útil para imprimir al usuario qué valor efectivo se está usando y para
    propagar a torch (pyannote) cuando no hay GPU. CTranslate2 acepta 0 como
    "todos los cores físicos disponibles".
    """
    if cfg.cpu_threads and cfg.cpu_threads > 0:
        return cfg.cpu_threads
    return os.cpu_count() or 1
