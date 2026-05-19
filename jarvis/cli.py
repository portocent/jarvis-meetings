"""Punto de entrada CLI de Jarvis.

Flujo:
  1. Parsear args (todos opcionales).
  2. (Si interactivo) preguntar idioma con default `es`.
  3. Configurar libs CUDA (no-op en macOS/Windows o sin GPU).
  4. Detectar dispositivos de audio + ventana activa + app de origen.
  5. Arrancar Transcriber (carga el modelo) + DualCapture (dos ffmpeg).
  6. Esperar Ctrl+C, cerrar limpio, drenar cola, escribir salidas.
"""

from __future__ import annotations

import argparse
import datetime
import platform
import signal
import sys
import time
from collections import Counter
from pathlib import Path
from threading import Thread

from .config import (
    Config,
    detect_gpu_info,
    resolve_cpu_threads,
    resolve_device,
    setup_cuda_libs,
)
from .configfile import (
    apply_config_data,
    default_config_path,
    load_config_file,
    write_template,
)
from .detect import (
    AudioSources,
    detect_audio_sources,
    detect_source_app,
    get_active_window_title,
    list_audio_devices,
    list_pactl_devices,
    shorten_pactl_name,
)
from .bookmarks import BookmarkListener
from .capture import DualCapture
from .diarize import make_diarizer
from .display import StatusDisplay
from .transcribe import Transcriber
from .storage import SessionWriter, write_metrics


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="jarvis",
        description=(
            "Transcripción local de reuniones con Whisper. "
            "Captura mic + audio del sistema en paralelo y etiqueta cada turno."
        ),
    )
    p.add_argument(
        "--lang", choices=["es", "en", "auto"],
        help="Idioma forzado o auto-detect restringido a es/en. Default: pregunta (es).",
    )
    p.add_argument(
        "--mode", choices=["batch", "single"], default="batch",
        help="batch: chunks por silencio en vivo (default). single: transcribir al final.",
    )
    p.add_argument("--title", help="Título de la reunión (metadata).")
    p.add_argument(
        "--mic-source",
        help="Override del source de mic (Linux: nombre pactl. macOS: ':0'. Windows: 'audio=...').",
    )
    p.add_argument(
        "--monitor-source",
        help=(
            "Override del monitor del sistema. Linux: nombre de sink (le añadimos '.monitor') "
            "o ya un '<sink>.monitor'. macOS/Windows: nombre de device virtual de loopback."
        ),
    )
    p.add_argument(
        "--list-sources", action="store_true",
        help="Lista los dispositivos de audio disponibles y sale.",
    )
    p.add_argument(
        "--no-mic", action="store_true",
        help="No capturar micrófono ('you'). Útil para tests donde solo "
        "querés grabar el audio del sistema (ej. probar diarización sobre "
        "un podcast en YouTube sin que tu voz contamine el lado 'others'). "
        "Mutuamente excluyente con --no-system.",
    )
    p.add_argument(
        "--no-system", action="store_true",
        help="No capturar audio del sistema ('others'). Útil para dictado "
        "puro / monólogo grabado. Mutuamente excluyente con --no-mic.",
    )
    p.add_argument(
        "--device", choices=["auto", "cuda", "cpu"],
        help="Override del compute device. Default: auto (cuda si hay GPU, si no cpu).",
    )
    p.add_argument(
        "--cpu", action="store_true",
        help="Atajo de --device cpu. Útil para MacBooks y PCs sin GPU. "
        "Si no se pasa --cpu-threads, usa todos los cores disponibles.",
    )
    p.add_argument(
        "--cpu-threads", type=int,
        help="Número de threads para inferencia CPU (Whisper + pyannote). "
        "0 o ausente = autodetectar (os.cpu_count()). Solo se aplica si el "
        "device efectivo es CPU.",
    )
    p.add_argument(
        "--compute-type",
        help="Override compute_type de faster-whisper (float16, int8_float16, int8, float32...).",
    )
    p.add_argument("--model", help="Override del modelo (large-v3, medium, small, base, tiny).")
    p.add_argument(
        "--names",
        help=(
            "Nombres propios o términos clave separados por coma (ej. 'Jacobo, María, BIZSYS'). "
            "Se inyectan en el initial_prompt de Whisper para mejorar reconocimiento "
            "de nombres en otro idioma sin contaminar el dominio."
        ),
    )
    p.add_argument(
        "--names-file",
        help="Archivo con un nombre/término por línea. Se acumula con --names.",
    )
    p.add_argument(
        "--diarize", choices=["noop", "pyannote", "whisperx"],
        help="Backend de diarización al cerrar sesión. Default: el del config "
        "TOML (diarize.backend) o 'noop' si no está definido. "
        "'pyannote' requiere `pip install pyannote.audio` + HF token. "
        "'whisperx' es un re-pass al cierre con word-level alignment + "
        "diarización integrada (mejor para overlap, ~1.5-2× duración audio "
        "en CPU; se instala con el mismo `./scripts/setup.sh`).",
    )
    p.add_argument(
        "--num-speakers", type=int, default=None,
        help="Pista para pyannote: número EXACTO de hablantes del lado "
        "'others'. Usalo SOLO si lo sabés con certeza (1:1 → 2, standup "
        "recurrente con asistencia conocida). Default: auto-detectar — "
        "lo normal para reuniones donde no sabés cuántos hasta el final.",
    )
    p.add_argument(
        "--min-speakers", type=int, default=None,
        help="Pista para pyannote: cota INFERIOR del número de hablantes "
        "(útil si sabés que serán al menos N). Default: sin cota.",
    )
    p.add_argument(
        "--max-speakers", type=int, default=None,
        help="Pista para pyannote: cota SUPERIOR del número de hablantes "
        "(útil para acotar el tamaño máximo del equipo, ej. 8). Default: "
        "sin cota. Mejora accuracy sin necesitar el número exacto.",
    )
    p.add_argument(
        "--diarize-device", choices=["auto", "cuda", "cpu", "mps"],
        help="Dispositivo para pyannote (solo si --diarize=pyannote). "
        "Default: auto (cuda si hay GPU NVIDIA; cpu en Mac por elección "
        "conservadora). En Apple Silicon podés probar 'mps' (experimental; "
        "ver caveat del bug torch+M4 en README). Si falla en runtime, "
        "Jarvis hace fallback automático a CPU sin abortar la sesión.",
    )
    p.add_argument(
        "--re-finalize", metavar="SESSION_ID",
        help=(
            "Modo standalone: regenerá MD/TXT/SRT de una sesión existente "
            "aplicando el mapping de `<session>.speakers.toml` (si lo "
            "editaste). No re-transcribe ni re-diariza."
        ),
    )
    p.add_argument(
        "--reprocess-whisperx", metavar="SESSION_ID",
        help=(
            "Modo standalone: re-transcribe `<session>.mic.wav` + "
            "`<session>.others.wav` con WhisperX (word-level alignment + "
            "diarización integrada), los mergea por timestamp y regenera "
            "todos los outputs (.md/.txt/.srt/.json/.metrics.json). "
            "Útil si la sesión original corrió sin --diarize whisperx o "
            "si la diarización falló y querés volver a intentarla con "
            "más calidad sin perder los WAVs. "
            "Usa hints --num-speakers/--min-speakers/--max-speakers para "
            "guiar a pyannote sobre el `others.wav`."
        ),
    )
    p.add_argument(
        "--label-speakers", metavar="SESSION_ID",
        help=(
            "Modo interactivo: abre una TUI con `rich` que lista los "
            "SPEAKER_XX detectados, te deja reproducir fragmentos "
            "representativos (vía ffplay) y asignar nombres reales que se "
            "guardan al `<session>.speakers.toml`. Al salir ofrece correr "
            "--re-finalize automáticamente para regenerar MD/TXT/SRT con "
            "los nombres."
        ),
    )
    p.add_argument(
        "--migrate-sessions", action="store_true",
        help=(
            "Modo standalone: migra sesiones del layout legacy plano "
            "(sessions_dir/<id>.*) al layout nested actual "
            "(sessions_dir/<id>/<id>.*). Idempotente; las sesiones ya "
            "migradas se ignoran. Default desde 2026-05-19 las nuevas "
            "sesiones se guardan nested."
        ),
    )
    p.add_argument(
        "--dry-run", action="store_true",
        help="Combinado con --migrate-sessions: muestra qué se movería sin tocar el disco.",
    )
    p.add_argument(
        "--config",
        help=(
            "Ruta a un TOML de configuración. Default: ~/.config/jarvis/config.toml "
            "si existe (no obligatorio)."
        ),
    )
    p.add_argument(
        "--init-config", action="store_true",
        help="Crea un template comentado en la ruta del config y sale.",
    )
    p.add_argument(
        "--force", action="store_true",
        help="Permite a --init-config sobrescribir un config existente.",
    )
    p.add_argument(
        "--no-confirm", action="store_true",
        help="No preguntar interactivamente (usa defaults o flags).",
    )
    return p.parse_args()


def _ask_language(default: str) -> str:
    try:
        raw = input(f"Idioma (es/en/auto) [{default}]: ").strip().lower()
    except EOFError:
        return default
    return raw if raw in ("es", "en", "auto") else default


def _ask_proper_nouns(cfg: Config) -> None:
    """Pregunta opcionalmente por nombres propios / términos para mejorar ASR."""
    try:
        raw = input(
            "Nombres / términos propios (separados por coma, opcional): "
        ).strip()
    except EOFError:
        return
    if not raw:
        return
    names = _split_names(raw)
    if names:
        cfg.whisper.proper_nouns = names


# Defaults oficiales que el auto-tune está dispuesto a sobrescribir CUANDO el
# usuario NO los override-ó. Si en el futuro cambiamos los defaults del
# dataclass, actualizar también esta lista para que el preset siga teniendo
# sentido.
_WHISPERX_AUTOTUNE_TRIGGERS = {
    "whisper.model_size": "large-v3",
    "audio.min_silence_ms": 700,
    "audio.max_chunk_ms": 30000,
}


def _apply_whisperx_autotune(cfg: Config, printer) -> None:
    """Aplica preset `live snappy` cuando backend=whisperx Y el usuario no override-ó.

    Justificación: con WhisperX el `.md` final se regenera al cierre usando
    `large-v3` sobre el WAV completo, así que el pipeline LIVE solo necesita
    ser "good enough" para feedback en pantalla. Bajamos a `medium` + VAD
    agresivo para 3× responsiveness, sin afectar la calidad del output final.

    Respeta cualquier override del usuario (config.toml o flags CLI):
    si pasaste `--model large-v3` con `--diarize whisperx`, no te lo toca.
    """
    if cfg.diarize.backend != "whisperx":
        return

    ov = cfg.user_overrides
    applied: list[str] = []

    if ("whisper.model_size" not in ov
            and cfg.whisper.model_size == _WHISPERX_AUTOTUNE_TRIGGERS["whisper.model_size"]):
        cfg.whisper.model_size = "medium"
        applied.append("whisper.model_size: large-v3 → medium")

    if ("audio.min_silence_ms" not in ov
            and cfg.audio.min_silence_ms == _WHISPERX_AUTOTUNE_TRIGGERS["audio.min_silence_ms"]):
        cfg.audio.min_silence_ms = 400
        applied.append("audio.min_silence_ms: 700 → 400")

    if ("audio.max_chunk_ms" not in ov
            and cfg.audio.max_chunk_ms == _WHISPERX_AUTOTUNE_TRIGGERS["audio.max_chunk_ms"]):
        cfg.audio.max_chunk_ms = 10000
        applied.append("audio.max_chunk_ms: 30000 → 10000")

    # Asegurar que el re-pass use large-v3 aunque el live haya bajado a medium.
    # Si `whisperx.model = "auto"` (default), hereda `whisper.model_size`, que
    # acabamos de bajar a medium → forzar large-v3 explícito para preservar
    # calidad del re-pass que es justamente el justificativo del preset.
    if ("diarize.whisperx.model" not in ov
            and cfg.diarize.whisperx.model in ("auto", "")):
        cfg.diarize.whisperx.model = "large-v3"
        applied.append("diarize.whisperx.model: auto → large-v3 (re-pass full calidad)")

    if applied:
        printer("⚡ WhisperX auto-tune: preset 'live snappy' (re-pass al cierre restaura calidad).")
        for a in applied:
            printer(f"   • {a}")
        printer(
            "   Para desactivarlo, set explícito en ~/.config/jarvis/config.toml "
            "o por flag CLI."
        )


def _apply_args(cfg: Config, args: argparse.Namespace) -> None:
    ov = cfg.user_overrides
    if args.lang:
        cfg.whisper.language = args.lang
        ov.add("whisper.language")
    if args.device:
        cfg.whisper.device = args.device
        ov.add("whisper.device")
    # `--cpu` es atajo: solo prevalece si el usuario no pasó --device explícito.
    # Lo propagamos también a pyannote para emular la experiencia "sin GPU"
    # de un Mac/laptop sin NVIDIA (a menos que el usuario fije --diarize-device
    # explícito a algo distinto, en cuyo caso ese gana).
    if args.cpu and not args.device:
        cfg.whisper.device = "cpu"
        ov.add("whisper.device")
        if not args.diarize_device:
            cfg.diarize.pyannote.device = "cpu"
            ov.add("diarize.pyannote.device")
        # WhisperX (faster-whisper + wav2vec2 + pyannote) usa MUCHA VRAM con
        # large-v3 + batch_size=8 (~6-8 GB). Si el usuario explícitamente
        # pidió CPU para todo, respetar y no caer a CUDA por descuido.
        if cfg.diarize.whisperx.device == "auto":
            cfg.diarize.whisperx.device = "cpu"
            ov.add("diarize.whisperx.device")
    if args.compute_type:
        cfg.whisper.compute_type = args.compute_type
        ov.add("whisper.compute_type")
    if args.cpu_threads is not None:
        if args.cpu_threads < 0:
            print("❌ --cpu-threads debe ser >= 0.")
            sys.exit(2)
        cfg.whisper.cpu_threads = args.cpu_threads
        ov.add("whisper.cpu_threads")
        # Propagamos también a pyannote para consistencia: si el usuario pide
        # N threads para CPU, lo querrá tanto para Whisper como para diarización.
        cfg.diarize.pyannote.cpu_threads = args.cpu_threads
        ov.add("diarize.pyannote.cpu_threads")
    if args.model:
        cfg.whisper.model_size = args.model
        ov.add("whisper.model_size")
    if args.diarize:
        cfg.diarize.backend = args.diarize
        ov.add("diarize.backend")
    if args.num_speakers is not None and args.num_speakers > 0:
        cfg.diarize.pyannote.num_speakers = args.num_speakers
        ov.add("diarize.pyannote.num_speakers")
    if args.min_speakers is not None and args.min_speakers > 0:
        cfg.diarize.pyannote.min_speakers = args.min_speakers
        ov.add("diarize.pyannote.min_speakers")
    if args.max_speakers is not None and args.max_speakers > 0:
        cfg.diarize.pyannote.max_speakers = args.max_speakers
        ov.add("diarize.pyannote.max_speakers")
    if args.diarize_device:
        cfg.diarize.pyannote.device = args.diarize_device
        ov.add("diarize.pyannote.device")

    names: list[str] = list(cfg.whisper.proper_nouns)
    if args.names:
        names.extend(_split_names(args.names))
    if args.names_file:
        try:
            with open(args.names_file, encoding="utf-8") as f:
                for line in f:
                    cleaned = line.strip()
                    if cleaned and not cleaned.startswith("#"):
                        names.append(cleaned)
        except OSError as e:
            print(f"⚠️  No se pudo leer {args.names_file}: {e}")
    # Deduplicar preservando orden.
    seen: set[str] = set()
    deduped: list[str] = []
    for n in names:
        if n not in seen:
            seen.add(n)
            deduped.append(n)
    cfg.whisper.proper_nouns = deduped


def _split_names(raw: str) -> list[str]:
    """Acepta separadores ',' o ';' y limpia espacios."""
    parts: list[str] = []
    for chunk in raw.replace(";", ",").split(","):
        cleaned = chunk.strip()
        if cleaned:
            parts.append(cleaned)
    return parts


def _print_sources(
    sources: AudioSources, enable_mic: bool = True, enable_system: bool = True
) -> None:
    if enable_mic:
        print(f"🎤 Mic:     {sources.mic_device_name}  [{sources.mic_format}]")
    else:
        print("🎤 Mic:     (deshabilitado: --no-mic)")
    if enable_system:
        print(f"🔊 System:  {sources.monitor_device_name}  [{sources.monitor_format}]")
    else:
        print("🔊 System:  (deshabilitado: --no-system)")


def _print_device_banner(cfg: Config) -> None:
    """Imprime una línea informativa con el device efectivo y por qué se eligió.

    Llamar DESPUÉS de `setup_cuda_libs()` para que la detección de GPU pueda
    encontrar las libs CUDA. La razón ayuda al usuario a entender cuando
    "auto" cayó a CPU (sin GPU) vs cuando él forzó algo.
    """
    device, ctype = resolve_device(cfg.whisper)
    requested = cfg.whisper.device  # "auto" | "cuda" | "cpu"

    if device == "cuda":
        gpu_name, vram_mb = detect_gpu_info()
        gpu_desc = gpu_name or "GPU NVIDIA"
        vram_desc = f", {vram_mb // 1024} GB" if vram_mb else ""
        reason = "auto-detectada" if requested == "auto" else "forzada por --device cuda"
        print(f"⚙️  Device:  cuda · {gpu_desc}{vram_desc} · compute={ctype} ({reason})")
    else:
        threads = resolve_cpu_threads(cfg.whisper)
        if requested == "auto":
            reason = "sin GPU NVIDIA disponible"
        elif requested == "cpu":
            reason = "forzado por --cpu / --device cpu"
        else:
            reason = f"resolución de '{requested}'"
        print(f"⚙️  Device:  cpu · {threads} threads · compute={ctype} ({reason})")


def _pick_from(label: str, options: list[str], default: str) -> str | None:
    """Picker numerado para un dispositivo. Retorna el nombre seleccionado o None
    si el usuario eligió el default."""
    if not options:
        print(f"⚠️  No hay {label}s disponibles.")
        return None
    print(f"\n{label}:")
    for i, opt in enumerate(options, 1):
        mark = "  ← default" if opt == default else ""
        print(f"  [{i}] {shorten_pactl_name(opt)}{mark}")
    while True:
        try:
            raw = input(
                f"{label} [Enter=default, número, o substring]: "
            ).strip()
        except EOFError:
            return None
        if not raw:
            return None
        if raw.isdigit():
            idx = int(raw) - 1
            if 0 <= idx < len(options):
                return options[idx]
            print(f"  número fuera de rango (1..{len(options)}).")
            continue
        # substring
        needle = raw.lower()
        matches = [o for o in options if needle in o.lower()]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            print("  sin matches, intenta otra cosa.")
            continue
        print("  ambiguo, varios matches:")
        for m in matches:
            print(f"    {shorten_pactl_name(m)}")
        print("  sé más específico o usa el número.")


def _interactive_pick_devices(args: argparse.Namespace) -> None:
    """Si la plataforma lo permite y faltan flags, muestra defaults y pregunta
    si cambiarlos. Modifica args.mic_source / args.monitor_source si el usuario
    elige algo distinto al default. Saltea el lado deshabilitado por flags."""
    if platform.system() != "Linux":
        return
    try:
        mics, sinks, default_mic, default_sink = list_pactl_devices()
    except Exception:
        return

    ask_mic = not args.mic_source and not args.no_mic
    ask_mon = not args.monitor_source and not args.no_system
    if not ask_mic and not ask_mon:
        return

    print()
    if ask_mic:
        print(f"🎤 Mic default:   {shorten_pactl_name(default_mic) or '(ninguno)'}")
    if ask_mon:
        print(f"🔊 Sink default:  {shorten_pactl_name(default_sink) or '(ninguno)'}")

    try:
        raw = input("¿Cambiar dispositivos? [s/N]: ").strip().lower()
    except EOFError:
        return
    if raw not in ("s", "si", "sí", "y", "yes"):
        return

    if ask_mic:
        choice = _pick_from("Mic", mics, default_mic)
        if choice and choice != default_mic:
            args.mic_source = choice
    if ask_mon:
        choice = _pick_from("Sink (para monitor)", sinks, default_sink)
        if choice and choice != default_sink:
            args.monitor_source = choice


def main() -> None:
    args = parse_args()

    if args.no_mic and args.no_system:
        print("❌ --no-mic y --no-system son mutuamente excluyentes.")
        sys.exit(2)

    # --list-sources se sirve antes de cualquier inicialización.
    if args.list_sources:
        print(list_audio_devices())
        sys.exit(0)

    # --init-config también termina sin tocar audio ni modelo.
    if args.init_config:
        target = Path(args.config).expanduser() if args.config else default_config_path()
        try:
            written = write_template(target, overwrite=args.force)
        except FileExistsError as e:
            print(f"❌ {e}")
            sys.exit(1)
        print(f"✅ Config template creado en {written}")
        sys.exit(0)

    cfg = Config()

    # --migrate-sessions: mueve sesiones legacy planas a sus subcarpetas.
    # Solo necesita el config para resolver sessions_dir.
    if args.migrate_sessions:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        from .storage import migrate_session_to_nested

        sessions_root = cfg.paths.sessions_dir
        if not sessions_root.exists():
            print(f"❌ No existe {sessions_root}; nada que migrar.")
            sys.exit(1)

        # Detectar sesiones legacy: archivos `<id>.json` (NO `.metrics.json`
        # ni otros sub-tipos) directos en root, donde `<id>` matchea
        # `session_YYYYMMDD_HHMMSS`.
        import re
        ID_RE = re.compile(r"^session_\d{8}_\d{6}$")
        legacy_ids: list[str] = []
        for p in sorted(sessions_root.glob("session_*.json")):
            if not p.is_file():
                continue
            if ID_RE.match(p.stem):
                legacy_ids.append(p.stem)

        if not legacy_ids:
            print(f"✓ Sin sesiones legacy en {sessions_root}.")
            print("  Las nuevas sesiones ya se guardan en sub-carpetas.")
            sys.exit(0)

        label = "DRY-RUN: " if args.dry_run else ""
        print(f"{label}Migrando {len(legacy_ids)} sesión(es) legacy → nested:")
        total_moved = 0
        for sid in legacy_ids:
            try:
                nested, moved = migrate_session_to_nested(
                    sessions_root, sid, dry_run=args.dry_run,
                )
            except Exception as e:
                print(f"   ⚠️  {sid}: {e}")
                continue
            verb = "movería" if args.dry_run else "movidos"
            print(f"   • {sid}/  → {len(moved)} archivo(s) {verb}")
            total_moved += len(moved)
        suffix = " (dry-run; nada cambió)" if args.dry_run else ""
        print(f"\n✅ Listo: {total_moved} archivo(s) migrados{suffix}.")
        sys.exit(0)

    # --re-finalize corre antes de cargar audio/modelo: solo necesita el config
    # para resolver sessions_dir.
    if args.re_finalize:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        from .storage import re_finalize_session

        try:
            outputs = re_finalize_session(cfg.paths.sessions_dir, args.re_finalize)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        print(f"📦 Sesión {args.re_finalize} regenerada:")
        for kind, path in outputs.items():
            print(f"   • {kind}: {path}")
        sys.exit(0)

    # --label-speakers: TUI interactivo para asignar nombres a SPEAKER_XX
    # escuchando fragmentos. Solo necesita el config para resolver sessions_dir.
    if args.label_speakers:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        from .label_speakers import label_speakers_cli

        label_speakers_cli(cfg.paths.sessions_dir, args.label_speakers)
        sys.exit(0)

    # --reprocess-whisperx: re-transcribe ambos WAVs desde cero y regenera
    # todos los outputs. Aplica los mismos flags de hints de speakers que
    # el flujo live (--max-speakers, --num-speakers, --min-speakers).
    if args.reprocess_whisperx:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        # Aplicar args CLI ANTES de reprocess: --max-speakers / --cpu / etc.
        # son relevantes para el reproceso.
        _apply_args(cfg, args)
        cuda_paths = setup_cuda_libs()
        if cuda_paths:
            print(f"🔧 CUDA libs añadidos a LD_LIBRARY_PATH ({len(cuda_paths)} paths).")

        from .reprocess import reprocess_session_with_whisperx

        try:
            reprocess_session_with_whisperx(
                cfg=cfg,
                session_id=args.reprocess_whisperx,
                lang_override=args.lang,  # None si no se pasó --lang
                printer=print,
            )
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        sys.exit(0)

    # Prioridad: defaults < archivo TOML < flags CLI.
    config_path = Path(args.config).expanduser() if args.config else None
    try:
        config_data, resolved = load_config_file(config_path)
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)
    file_warnings = apply_config_data(cfg, config_data)
    if resolved is not None:
        print(f"📄 Config: {resolved}")
    for w in file_warnings:
        print(f"⚠️  Config: {w}")

    _apply_args(cfg, args)

    # Auto-tune para WhisperX: si backend=whisperx Y el usuario no override-ó
    # parámetros live → baja a modelo medium + VAD agresivo para responsiveness,
    # respaldado por re-pass large-v3 al cierre. Se ejecuta DESPUÉS de
    # apply_config_data + _apply_args para conocer todos los overrides.
    _apply_whisperx_autotune(cfg, print)

    if not args.no_confirm and not args.lang:
        cfg.whisper.language = _ask_language(cfg.whisper.language)

    # Sólo preguntar nombres si NADA los definió: ni archivo, ni CLI, ni args.
    if (
        not args.no_confirm
        and not args.names
        and not args.names_file
        and not cfg.whisper.proper_nouns
    ):
        _ask_proper_nouns(cfg)

    if not args.no_confirm:
        _interactive_pick_devices(args)

    cuda_paths = setup_cuda_libs()
    if cuda_paths:
        print(f"🔧 CUDA libs añadidos a LD_LIBRARY_PATH ({len(cuda_paths)} paths).")

    try:
        sources = detect_audio_sources(
            mic_override=args.mic_source,
            monitor_override=args.monitor_source,
        )
    except RuntimeError as e:
        print(f"❌ {e}")
        sys.exit(1)
    _print_sources(
        sources,
        enable_mic=not args.no_mic,
        enable_system=not args.no_system,
    )
    _print_device_banner(cfg)

    cfg.paths.ensure()
    session_id = datetime.datetime.now().strftime("session_%Y%m%d_%H%M%S")

    # StatusDisplay se inicializa con un getter que mira writer/transcriber
    # vivos a través de un closure.
    state_stats = {
        "started_monotonic": time.monotonic(),
        "writer": None,
        "transcriber": None,
        "capture": None,
        "mode": args.mode,
    }

    def _status_line() -> str:
        elapsed = time.monotonic() - state_stats["started_monotonic"]
        writer = state_stats["writer"]
        transcriber = state_stats["transcriber"]
        cap = state_stats["capture"]
        s = writer.stats() if writer else {"total": 0, "you": 0, "others": 0, "low_conf": 0}
        q = transcriber.queue.qsize() if transcriber else 0
        h = int(elapsed // 3600)
        m = int((elapsed % 3600) // 60)
        sec = int(elapsed % 60)
        levels = ""
        if cap is not None:
            try:
                health = cap.audio_health()
                parts = []
                if getattr(cap, "enable_mic", True):
                    parts.append(f"mic={int(health['mic']['recent_rms']):>4d}")
                if getattr(cap, "enable_system", True):
                    parts.append(f"mon={int(health['monitor']['recent_rms']):>4d}")
                if parts:
                    levels = " │ lvl " + " ".join(parts)
            except Exception:
                pass
        return (
            f"\033[2m🔴 {h:02d}:{m:02d}:{sec:02d}\033[0m │ "
            f"q={q} │ segs={s['total']} (you={s['you']}, others={s['others']}) │ "
            f"low-conf={s['low_conf']}{levels}"
        )

    display = StatusDisplay(get_status=_status_line, interval_s=1.0)
    printer = display.println

    # Cada sesión vive en su propia carpeta: sessions_dir/<id>/. La creamos
    # antes de instanciar writer/capture para que ambos escriban dentro.
    session_dir = cfg.paths.ensure_session(session_id)

    writer = SessionWriter(
        session_dir, session_id, cfg.paths.log_dir, printer=printer
    )
    transcriber = Transcriber(cfg.whisper, writer.add_segment, printer=printer)
    state_stats["writer"] = writer
    state_stats["transcriber"] = transcriber

    window_title = get_active_window_title()
    device_preview, ctype_preview = resolve_device(cfg.whisper)
    writer.set_metadata(
        started_at=datetime.datetime.now().isoformat(timespec="seconds"),
        language=cfg.whisper.language,
        model=cfg.whisper.model_size,
        platform=f"{platform.system()} {platform.release()}",
        source_app=detect_source_app(window_title),
        window_title=window_title,
        meeting_title=args.title or "",
        mic_device=sources.mic_device_name,
        monitor_device=sources.monitor_device_name,
        device=device_preview,
        compute_type=ctype_preview,
        mode=args.mode,
        proper_nouns=list(cfg.whisper.proper_nouns),
    )

    enable_mic = not args.no_mic
    enable_system = not args.no_system
    capture = DualCapture(
        sources=sources,
        audio_cfg=cfg.audio,
        session_dir=session_dir,
        session_id=session_id,
        temp_dir=cfg.paths.temp_dir,
        on_chunk=transcriber.submit,
        chunking=(args.mode == "batch"),
        enable_mic=enable_mic,
        enable_system=enable_system,
    )

    state = {"running": True}

    def handler(signum, frame):
        if not state["running"]:
            print("\n⚠️  Salida forzada.")
            sys.exit(1)
        print("\n⏹️  Deteniendo grabación...")
        state["running"] = False

    signal.signal(signal.SIGINT, handler)

    transcriber.start()
    state_stats["started_monotonic"] = time.monotonic()
    try:
        capture.start()
    except FileNotFoundError:
        print("❌ ffmpeg no encontrado en PATH. Instálalo y reintenta.")
        transcriber.shutdown(timeout=5)
        sys.exit(1)
    except RuntimeError as e:
        print(f"❌ {e}")
        transcriber.shutdown(timeout=5)
        sys.exit(1)

    state_stats["capture"] = capture
    print(f"🎚️  Modo:   {args.mode.upper()}")
    print(f"🌐 Idioma: {cfg.whisper.language}")
    streams = []
    if enable_mic:
        streams.append("mic (you)")
    if enable_system:
        streams.append("system (others)")
    print(f"🎛️  Streams: {' + '.join(streams)}")
    if cfg.whisper.proper_nouns:
        preview = ", ".join(cfg.whisper.proper_nouns[:8])
        more = "" if len(cfg.whisper.proper_nouns) <= 8 else f" (+{len(cfg.whisper.proper_nouns) - 8})"
        print(f"🏷️  Nombres: {preview}{more}")
    print("🔴 Grabando... (Ctrl+C para detener)")
    display.start()

    def _on_bookmark(label: str) -> None:
        offset = time.monotonic() - state_stats["started_monotonic"]
        writer.add_bookmark(label=label, offset_s=offset)

    bookmarks_listener = BookmarkListener(
        on_bookmark=_on_bookmark, printer=printer
    )
    bookmarks_listener.start()

    # Health-check de streams: a los 3 s sólo INFO (los streams pueden estar
    # legítimamente en silencio si la llamada no empezó). A los 60 s, lazy
    # check: si mic ha capturado señal real pero el monitor sigue silente,
    # eso sí es señal de "sink equivocado". La heurística de discrepancia
    # solo aplica si AMBOS streams están activos.
    def _audio_health_threads() -> None:
        time.sleep(3.0)
        if not state["running"]:
            return
        h = capture.audio_health()
        parts = []
        if enable_mic:
            parts.append(f"mic peak={int(h['mic']['peak_rms'])}")
        if enable_system:
            parts.append(f"monitor peak={int(h['monitor']['peak_rms'])}")
        printer(
            f"🎚️  Streams conectados a los 3s: {' '.join(parts)} "
            f"(los niveles cambian; mira la status bar para el valor en vivo)."
        )

        if not (enable_mic and enable_system):
            return  # Sin discrepancia posible si uno está desactivado.

        # Lazy warning: esperamos 60 s totales y verificamos discrepancia real.
        warned = False
        deadline = time.monotonic() + 57.0  # 3 + 57 = 60 desde inicio
        while time.monotonic() < deadline and state["running"]:
            time.sleep(2.0)
            h = capture.audio_health()
            mic_active = h["mic"]["active_s"]
            mon_active = h["monitor"]["active_s"]
            # Sólo avisamos si mic muestra señal real (≥ 5 s acumulados) y
            # monitor sigue casi muerto (< 0.5 s acumulados).
            if not warned and mic_active >= 5.0 and mon_active < 0.5:
                warned = True
                printer(
                    f"⚠️  Mic con actividad ({mic_active:.1f}s) pero monitor sigue "
                    f"silente ({mon_active:.1f}s). Si esperabas oír al otro lado "
                    f"de la llamada por este PC, probablemente el monitor apunta "
                    f"al sink equivocado. Usa --list-sources / --monitor-source."
                )
                # No retornamos: seguimos vigilando por si arranca después.

    Thread(target=_audio_health_threads, daemon=True, name="audio-health").start()

    try:
        while state["running"] and capture.is_alive():
            time.sleep(0.5)
    finally:
        bookmarks_listener.stop()
        display.stop()
        capture.stop()
        duration = time.monotonic() - state_stats["started_monotonic"]

        # Modo single: transcribimos los masters ahora.
        if args.mode == "single":
            ts = datetime.datetime.now().strftime("%H:%M:%S")
            for speaker, path in capture.masters.items():
                if path.exists() and path.stat().st_size > 44:
                    printer(f"💾 Transcribiendo master ({speaker}): {path.name}")
                    transcriber.submit(_make_master_chunk(path, speaker, ts))

        if not transcriber.queue.empty():
            printer(f"⏳ Procesando {transcriber.queue.qsize()} fragmento(s) restante(s)...")
        transcriber.wait_drain()
        transcriber.shutdown()

        writer.set_metadata(
            ended_at=datetime.datetime.now().isoformat(timespec="seconds"),
            duration_s=duration,
            device=transcriber.device,
            compute_type=transcriber.compute_type,
            diarize_backend=cfg.diarize.backend,
        )

        # Hook de diarización: muta `writer.segments` añadiendo speaker_id y
        # rellena writer.speakers. Hoy NoopDiarizer no hace nada.
        #
        # Para backend=whisperx: re-transcribe AMBOS WAVs (mic + others) con
        # WhisperX y reemplaza completamente writer.segments. El streaming
        # live fue solo feedback visual durante la grabación; el output final
        # siempre lo produce WhisperX. Esto unifica el comportamiento con
        # `--reprocess-whisperx` (genera output equivalente).
        #
        # Para backend=pyannote: mantiene los segments del pipeline live y
        # solo reemplaza los `others` con la diarización pyannote (comportamiento
        # legacy: pyannote no re-transcribe, solo asigna speaker_id).
        try:
            diarizer = make_diarizer(
                cfg.diarize.backend,
                pyannote_cfg=cfg.diarize.pyannote,
                whisperx_cfg=cfg.diarize.whisperx,
                whisper_cfg=cfg.whisper,
            )
            others_path = capture.masters.get("others")
            mic_path = capture.masters.get("you")
            has_audio = (others_path is not None and others_path.exists()) or (
                mic_path is not None and mic_path.exists()
            )
            if diarizer.enabled and has_audio:
                # Liberar VRAM del modelo live ANTES de que el diarizer cargue lo
                # suyo. Crítico para WhisperX en CUDA: large-v3 live (~3 GB) +
                # large-v3 WhisperX (~6 GB) + pyannote (~1 GB) no caben en una
                # 4070 (12 GB) si no descargamos primero.
                if cfg.diarize.backend in ("whisperx", "pyannote"):
                    freed = transcriber.unload()
                    if freed.get("freed_mb", 0) > 50:
                        printer(
                            f"🧹 Modelo Whisper live descargado "
                            f"({freed['freed_mb']:.0f} MB de VRAM liberados)."
                        )

                if cfg.diarize.backend == "whisperx":
                    # Determinar idioma: mayoría del corpus live, fallback al config.
                    lang_counts = Counter(s.lang for s in writer.segments if s.lang)
                    if lang_counts:
                        lang, _ = lang_counts.most_common(1)[0]
                    else:
                        lang = cfg.whisper.language or "en"
                    if lang == "auto":
                        lang = "en"
                    printer(
                        f"🗣️  WhisperX: re-procesando sesión completa "
                        f"(mic + others) con lang='{lang}'..."
                    )
                    from .reprocess import run_whisperx_on_session_wavs

                    result = run_whisperx_on_session_wavs(
                        diarizer=diarizer,  # type: ignore[arg-type]
                        mic_wav=mic_path,
                        others_wav=others_path,
                        lang=lang,
                        printer=printer,
                    )
                    if result is not None:
                        new_segments, new_profiles = result
                        # Reemplazar TODO: el live era solo feedback visual; el
                        # output final lo produce WhisperX sobre los WAVs.
                        writer.segments = new_segments
                        writer.set_speakers(new_profiles)
                        # Escribir speakers.toml template (no pisa si existe).
                        from .diarize import write_speakers_template
                        write_speakers_template(
                            session_dir, session_id, new_profiles,
                        )
                        named = sum(1 for s in new_profiles if s.name)
                        if named:
                            printer(
                                f"✓ WhisperX completo: {len(new_profiles)} hablante(s), "
                                f"{named} con nombre desde speakers.toml."
                            )
                        else:
                            printer(
                                f"✓ WhisperX completo: {len(new_profiles)} hablante(s) "
                                f"detectado(s). Template `<session>.speakers.toml` "
                                f"creado para que asignes nombres."
                            )
                    else:
                        printer(
                            "⚠️  WhisperX falló sobre ambos WAVs; preservo segmentos "
                            "del pipeline live como fallback."
                        )
                else:
                    # Backend pyannote (o cualquier otro legacy): solo diariza
                    # `others`, mantiene segments del live como source de texto.
                    printer(f"🗣️  Diarizando con backend '{cfg.diarize.backend}'...")
                    speakers = diarizer.diarize(
                        audio_path=others_path,
                        segments=writer.segments,
                        speaker_role="others",
                    )
                    writer.set_speakers(speakers)
                    named = sum(1 for s in speakers if s.name)
                    if named:
                        printer(
                            f"✓ Diarización completa: {len(speakers)} hablante(s) "
                            f"detectado(s), {named} con nombre desde speakers.toml."
                        )
                    else:
                        printer(
                            f"✓ Diarización completa: {len(speakers)} hablante(s) "
                            f"detectado(s). Template `<session>.speakers.toml` "
                            f"creado para que asignes nombres."
                        )
        except Exception as e:
            printer(f"⚠️  Diarización falló (continuando sin ella): {e}")

        outputs = writer.finalize()

        # Métricas de calidad (independientes de finalize() para no romper
        # el flujo si el writer falla; éstas necesitan capture+transcriber
        # ya detenidos, por eso van acá y no en SessionWriter).
        try:
            metrics_path = write_metrics(
                path=session_dir / f"{session_id}.metrics.json",
                segments=writer.segments,
                capture_metrics=capture.metrics(),
                transcriber_metrics=transcriber.metrics(),
                session_id=session_id,
                duration_s=duration,
            )
            outputs["metrics"] = metrics_path
        except Exception as e:
            printer(f"⚠️  No se pudo escribir metrics.json: {e}")

        if outputs:
            print("📦 Sesión guardada:")
            for kind, path in outputs.items():
                print(f"   • {kind}: {path}")
        # Masters
        for speaker, path in capture.masters.items():
            if path.exists():
                print(f"   • wav.{speaker}: {path}")

        _maybe_notify(outputs.get("md"))
        print("✅ Jarvis offline.")


def _make_master_chunk(path, speaker: str, timestamp: str):
    from .capture import CaptureChunk
    return CaptureChunk(path=path, speaker=speaker, offset_s=0.0, timestamp=timestamp)


def _maybe_notify(md_path) -> None:
    """Envía una notificación de escritorio si está disponible una herramienta."""
    import shutil
    import subprocess

    if not md_path:
        return
    msg = f"Transcripción lista: {md_path}"
    title = "Jarvis"
    if shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", "-a", "Jarvis", title, msg], check=False, timeout=2
            )
            return
        except Exception:
            pass
    if shutil.which("terminal-notifier"):  # macOS típico
        try:
            subprocess.run(
                ["terminal-notifier", "-title", title, "-message", msg],
                check=False, timeout=2,
            )
            return
        except Exception:
            pass
    if platform.system() == "Darwin":
        try:
            subprocess.run(
                ["osascript", "-e", f'display notification "{msg}" with title "{title}"'],
                check=False, timeout=2,
            )
        except Exception:
            pass


if __name__ == "__main__":
    main()
