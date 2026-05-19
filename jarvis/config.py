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

    def session_dir(self, session_id: str) -> Path:
        """Devuelve el directorio dedicado a una sesión: `sessions_dir/<id>/`.

        Cambio 2026-05-19: cada sesión vive en su propia carpeta para
        agrupar todos sus archivos (.json/.md/.txt/.srt/.metrics.json/.wav/
        .speakers.toml/.bak) y facilitar share/cleanup/listado. Las sesiones
        anteriores quedaron en layout plano y se resuelven dinámicamente
        vía `jarvis.storage.resolve_session_dir`.
        """
        return self.sessions_dir / session_id

    def ensure_session(self, session_id: str) -> Path:
        """Crea (si no existe) y devuelve el directorio de la sesión."""
        d = self.session_dir(session_id)
        d.mkdir(parents=True, exist_ok=True)
        return d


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
class WhisperXConfig:
    """Configuración del backend `whisperx` (subprocess al mismo venv).

    WhisperX (faster-whisper + wav2vec2 alignment + pyannote) vive en el
    mismo venv principal de Jarvis desde el 2026-05-17 (antes había
    `.venv-whisperx/` aparte por incompatibilidad de torch).

    Sigue ejecutándose como subprocess para aislar el modelo pesado durante
    el re-pass: Jarvis libera VRAM con `transcriber.unload()` ANTES de
    invocarlo. Esto evita OOM en GPUs medianas.
    """
    # Path al python a usar para el subprocess. Vacío (default) = mismo
    # intérprete que corre Jarvis (sys.executable). Override útil si tenés
    # un venv aislado opcional (legado). Override por env: JARVIS_WHISPERX_PYTHON.
    python_bin: str = ""
    # Path al script runner (relativo al repo o absoluto).
    runner_script: str = "tools/run_whisperx.py"
    # Modelo de Whisper a usar dentro de WhisperX. Si "auto" (default),
    # toma `cfg.whisper.model_size`. Override permite usar uno más liviano
    # solo para el re-pass de WhisperX sin tocar la transcripción live.
    model: str = "auto"
    # Device para la pasada WhisperX. "auto" toma `cfg.diarize.pyannote.device`
    # (o cuda si está disponible). En CPU el rerun añade ~1-2× duración del
    # audio al cierre de la sesión.
    device: str = "auto"
    # compute_type CTranslate2 para WhisperX. "auto" → int8 en CPU, float16 en GPU.
    compute_type: str = "auto"
    # Batch size del batched inference de WhisperX. 16 es el default oficial
    # de WhisperX y funciona bien para `large-v3` en GPUs de 10+ GB libres
    # (típico: RTX 3060/4070/4080 con browser/IDE abiertos, gracias a que
    # Jarvis llama `transcriber.unload()` antes del subprocess para liberar
    # el modelo live). Si tu GPU es chica (<6 GB libres) bajalo a 4-8. Si
    # ocurre CUDA OOM, el runner reintenta automáticamente con batch_size//2
    # hasta 2 antes de abortar.
    batch_size: int = 16
    # Override del pipeline de diarización (None = default de WhisperX,
    # actualmente `pyannote/speaker-diarization-community-1`). Setear a
    # `pyannote/speaker-diarization-3.1` para alinear con el de pyannote backend.
    diar_model: str | None = None
    # Variable de entorno con el token de HF (idem pyannote).
    hf_token_env: str = "HF_TOKEN"
    # Timeout (segundos) para el subprocess. Audios >2h podrían necesitar más.
    timeout_s: int = 1800


@dataclass
class DiarizeConfig:
    backend: str = "noop"
    pyannote: PyannoteConfig = field(default_factory=PyannoteConfig)
    whisperx: WhisperXConfig = field(default_factory=WhisperXConfig)


@dataclass
class Config:
    audio: AudioConfig = field(default_factory=AudioConfig)
    whisper: WhisperConfig = field(default_factory=WhisperConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    diarize: DiarizeConfig = field(default_factory=DiarizeConfig)
    system: str = SYSTEM
    # Tracking de campos seteados EXPLÍCITAMENTE por el usuario (config.toml o
    # CLI), usando paths con punto: "whisper.model_size", "audio.min_silence_ms".
    # No se serializa (init=False, no aparece en repr). Usado por presets
    # auto-tuning (ej. WhisperX live snappy) para respetar overrides del usuario.
    user_overrides: set[str] = field(default_factory=set, repr=False)


def setup_cuda_libs() -> list[str]:
    """En Linux, añade las libs CUDA instaladas por pip a LD_LIBRARY_PATH.

    Esto debe llamarse ANTES de importar faster_whisper / ctranslate2.
    Devuelve la lista de paths añadidos (puede estar vacía si no hay GPU/libs).
    En macOS/Windows no hace nada.

    Soporta dos estructuras de directorios:
    - **Vieja** (torch ≤2.11, nvidia-*-cu12 standalone):
      `nvidia/cublas/lib/libcublas.so.12`, `nvidia/cudnn/lib/libcudnn.so.9`
    - **Nueva** (torch ≥2.12, agrupado por major):
      `nvidia/cu13/lib/libcublas.so.13`, etc.

    Ambas estructuras pueden coexistir (ej: torch 2.12 instaló cu13 + el
    usuario instaló cu12 standalone para faster-whisper). En ese caso se
    agregan ambos paths y el linker resuelve por nombre exacto (`.so.12`
    vs `.so.13`).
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
        # Estructura vieja (cu12 standalone).
        for sub in ("cublas/lib", "cudnn/lib"):
            p = nvidia_root / sub
            if p.exists():
                candidates.append(p)
        # Estructura nueva (torch ≥2.12 agrupa por major version: cu13, cu14, ...).
        # Iteramos para no hardcodear "cu13": si en el futuro torch usa cu14, lo agarra.
        for sub in nvidia_root.iterdir():
            if sub.is_dir() and sub.name.startswith("cu") and sub.name[2:].isdigit():
                lib = sub / "lib"
                if lib.exists():
                    candidates.append(lib)

    if not candidates:
        return []

    # Dedupe preservando orden (cu12 standalone primero si existe, así gana
    # para CT2 que busca .so.12 explícito; cu13 se agrega también para torch).
    seen_paths: set[str] = set()
    deduped: list[Path] = []
    for c in candidates:
        s = str(c)
        if s not in seen_paths:
            seen_paths.add(s)
            deduped.append(c)

    new_paths = [str(p) for p in deduped]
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


def detect_gpu_info() -> tuple[str | None, int | None]:
    """Devuelve `(gpu_name, vram_mb)` para la primera GPU NVIDIA, o (None, None).

    Usa `pynvml` (vía nvidia-ml-py instalado en base.lock) si está disponible.
    Cae a `nvidia-smi` por subprocess si no. Nunca lanza excepción: si nada
    detecta una GPU, devuelve (None, None).

    Llamar SOLO después de `setup_cuda_libs()` (las libs CUDA deben estar
    en LD_LIBRARY_PATH para que pynvml funcione).
    """
    try:
        import pynvml  # type: ignore

        pynvml.nvmlInit()
        if pynvml.nvmlDeviceGetCount() > 0:
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            name_raw = pynvml.nvmlDeviceGetName(handle)
            name = name_raw.decode() if isinstance(name_raw, bytes) else name_raw
            mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            vram_mb = int(mem.total / (1024 * 1024))
            pynvml.nvmlShutdown()
            return name, vram_mb
        pynvml.nvmlShutdown()
    except Exception:
        pass

    try:
        import subprocess

        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        if r.returncode == 0 and r.stdout.strip():
            first = r.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first.split(",")]
            if len(parts) >= 2:
                try:
                    return parts[0], int(parts[1])
                except ValueError:
                    return parts[0], None
    except Exception:
        pass

    return None, None
