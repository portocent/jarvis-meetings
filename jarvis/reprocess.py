"""Reproceso completo con WhisperX: helper compartido entre live y offline.

Conceptualmente, el flujo "live con `--diarize whisperx`" y el flujo offline
"`--reprocess-whisperx`" producen el MISMO output final. El streaming live
es solo feedback visual durante la grabación; al cierre, WhisperX siempre
re-transcribe ambos WAVs (mic + others) desde cero para tener:

  1) Word-level timestamps en todo (mic y others) vía wav2vec2.
  2) Diarización integrada sobre `others.wav`.
  3) Atribución por PALABRA (no por segmento) — evita el "winner takes all"
     del backend pyannote estándar en overlaps.

La única diferencia entre los dos flujos:
  - **Live**: captura audio en tiempo real, muestra streaming feedback en
    pantalla con el pipeline live (faster-whisper), y al cerrar dispara
    el re-pass de WhisperX sobre los WAVs maestros.
  - **Offline (`--reprocess-whisperx`)**: usa WAVs ya guardados (sesión
    previa), hace backup defensivo del JSON original, y dispara el mismo
    re-pass.

Esta unificación garantiza que `--diarize whisperx` y
`--reprocess-whisperx` produzcan outputs equivalentes sobre el mismo
audio (módulo backups y métricas de capture/VAD que solo existen en live).
"""

from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path
from typing import Callable

from .config import Config, resolve_device
from .diarize import SpeakerProfile, write_speakers_template
from .diarize_whisperx import WhisperXDiarizer
from .storage import SessionWriter, resolve_session_dir, write_metrics
from .transcribe import TranscribedSegment


def _resolve_effective_whisperx_runtime(cfg: Config) -> tuple[str, str, str]:
    """Devuelve (model, device, compute_type) que realmente usa WhisperX.

    Resuelve los valores `auto` a sus equivalentes concretos para que el
    metadata del output refleje la realidad (no "auto/auto"). Replica la
    misma lógica de resolución que `WhisperXDiarizer._run_subprocess`,
    para mantener consistencia entre lo que se ejecuta y lo que se reporta.
    """
    model = cfg.diarize.whisperx.model
    if model in ("auto", ""):
        model = cfg.whisper.model_size

    device = cfg.diarize.whisperx.device
    if device == "auto":
        # resolve_device() devuelve (device, compute_type) del config whisper;
        # solo nos interesa el device aquí, el compute_type lo decidimos
        # nosotros en función del device final (whisperx prefiere float16
        # en cuda, int8 en cpu).
        device, _ = resolve_device(cfg.whisper)
    if device not in ("cpu", "cuda"):
        # WhisperX (faster-whisper) NO soporta mps; degrada a cpu.
        device = "cpu"

    compute_type = cfg.diarize.whisperx.compute_type
    if compute_type == "auto":
        compute_type = "float16" if device == "cuda" else "int8"

    return model, device, compute_type


def run_whisperx_on_session_wavs(
    diarizer: WhisperXDiarizer,
    mic_wav: Path | None,
    others_wav: Path | None,
    lang: str,
    printer: Callable[[str], None] = print,
) -> tuple[list[TranscribedSegment], list[SpeakerProfile]] | None:
    """Re-transcribe los WAVs de una sesión con WhisperX y mergea por timestamp.

    Helper compartido entre el flujo live (`jarvis/cli.py` cuando
    `backend=whisperx`) y el reproceso offline (`reprocess_session_with_whisperx`).

    Args:
        diarizer: instancia ya configurada de WhisperXDiarizer (con sus
            cfg de modelo/device/hints de speakers).
        mic_wav: WAV del usuario (rol "you"). Si None o vacío, se skipea
            (caso `--no-mic`).
        others_wav: WAV de los demás (rol "others"). Si None o vacío, se
            skipea (caso `--no-system`).
        lang: idioma forzado para WhisperX (en/es/...). Requerido porque
            el flujo batched de WhisperX no soporta auto-detect estable.
        printer: callback para logs visibles al usuario.

    Returns:
        `(segments, profiles)` con todos los segmentos mergeados por start
        time, o None si NO se pudo procesar ningún WAV (fallback responsable
        del caller: en live, preservar segmentos del pipeline live; en
        offline, abortar).
    """
    have_mic = mic_wav is not None and mic_wav.exists() and mic_wav.stat().st_size > 44
    have_others = (
        others_wav is not None and others_wav.exists() and others_wav.stat().st_size > 44
    )
    if not have_mic and not have_others:
        printer("⚠️  WhisperX reproceso: no hay WAVs procesables (mic ni others).")
        return None

    all_segments: list[TranscribedSegment] = []
    others_profiles: list[SpeakerProfile] = []
    any_success = False

    if have_mic:
        printer(f"📥 WhisperX procesando {mic_wav.name} (you, num_speakers=1)...")
        result = diarizer.run_on_wav(
            audio_path=mic_wav,
            speaker_role="you",
            lang=lang,
            num_speakers_override=1,
        )
        if result is None:
            printer("⚠️  WhisperX: mic falló; sigo con others.")
        else:
            mic_segments, _ = result
            # SPEAKER_00 del mic no aporta nada: el rol "you" ya identifica al
            # usuario. Lo limpiamos para que MD/TXT/SRT muestre `you` y no
            # `SPEAKER_00`.
            for s in mic_segments:
                s.speaker_id = None
            all_segments.extend(mic_segments)
            any_success = True
            printer(f"   ✓ Mic: {len(mic_segments)} segmentos.")

    if have_others:
        printer(f"📥 WhisperX procesando {others_wav.name} (others, diarización completa)...")
        result = diarizer.run_on_wav(
            audio_path=others_wav,
            speaker_role="others",
            lang=lang,
            num_speakers_override=None,  # respeta hints min/max del config
        )
        if result is None:
            printer("⚠️  WhisperX: others falló.")
        else:
            others_segments, others_profiles = result
            all_segments.extend(others_segments)
            any_success = True
            printer(
                f"   ✓ Others: {len(others_segments)} segmentos, "
                f"{len(others_profiles)} hablante(s) detectado(s)."
            )

    if not any_success:
        return None

    all_segments.sort(key=lambda s: s.start)
    return all_segments, others_profiles


def reprocess_session_with_whisperx(
    cfg: Config,
    session_id: str,
    lang_override: str | None = None,
    printer: Callable[[str], None] = print,
) -> dict[str, Path]:
    """Re-transcribe `mic.wav` + `others.wav` y regenera todos los outputs.

    Para detalles del comportamiento, ver el docstring del módulo.

    Args:
        cfg: Config aplicado (sessions_dir, diarize.whisperx, etc.).
        session_id: ID de la sesión (ej. `session_20260519_093222`).
        lang_override: idioma forzado para WhisperX. Si es None, intenta
            inferir del `.json` original (metadata.language), y cae a `en`.
        printer: función para output al usuario (default: print).

    Returns:
        Dict con las rutas de los outputs regenerados (mismas keys que
        `SessionWriter.finalize()`: json/txt/srt/md, opcionalmente metrics
        y speakers_toml).

    Raises:
        FileNotFoundError: si no hay ningún WAV de la sesión (mic ni others).
    """
    # Resolver el directorio de la sesión (soporta layout nested y legacy plano).
    sessions_root = cfg.paths.sessions_dir
    try:
        session_dir = resolve_session_dir(sessions_root, session_id, must_exist=False)
    except FileNotFoundError:
        session_dir = sessions_root / session_id  # fallback: asumimos nested
    mic_wav = session_dir / f"{session_id}.mic.wav"
    others_wav = session_dir / f"{session_id}.others.wav"
    json_path = session_dir / f"{session_id}.json"

    have_mic = mic_wav.exists() and mic_wav.stat().st_size > 44
    have_others = others_wav.exists() and others_wav.stat().st_size > 44
    if not have_mic and not have_others:
        raise FileNotFoundError(
            f"No hay WAVs para la sesión {session_id} en {session_dir}. "
            f"Esperaba `{mic_wav.name}` y/o `{others_wav.name}`."
        )

    # Cargar metadata original (si existe) para preservar contexto.
    # Y hacer backup defensivo del JSON: es la source of truth de los segments
    # live, y el `writer.finalize()` va a sobrescribirlo con los nuevos. El
    # backup permite revertir o auditar el delta sin volver a correr WhisperX.
    original_metadata: dict = {}
    original_bookmarks: list = []
    if json_path.exists():
        try:
            with open(json_path, encoding="utf-8") as f:
                original = json.load(f)
            original_metadata = original.get("metadata", {}) or {}
            original_bookmarks = original.get("bookmarks", []) or []
            backup_ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_path = json_path.with_suffix(f".json.bak.{backup_ts}")
            try:
                backup_path.write_bytes(json_path.read_bytes())
                printer(f"💾 Backup del JSON original: {backup_path.name}")
            except OSError as e:
                printer(f"⚠️  No se pudo hacer backup de {json_path.name}: {e}")
        except (OSError, json.JSONDecodeError) as e:
            printer(f"⚠️  No se pudo leer {json_path.name}: {e}. Sigo sin metadata previa.")

    # Resolver idioma: CLI override > metadata previa > 'en'.
    lang = (
        lang_override
        or original_metadata.get("language")
        or cfg.whisper.language
        or "en"
    )
    if lang == "auto":
        # WhisperX necesita un idioma concreto (no soporta detección automática
        # en el pipeline batched). Caemos a 'en' como conservador global, salvo
        # que el usuario lo override.
        printer("⚠️  Idioma 'auto' no soportado por el runner de WhisperX; usando 'en'.")
        lang = "en"

    printer(f"🔁 Reproceso WhisperX de {session_id}")
    printer(f"   • session_dir: {session_dir}")
    printer(f"   • mic.wav:    {'sí' if have_mic else 'no'}")
    printer(f"   • others.wav: {'sí' if have_others else 'no'}")
    printer(f"   • lang:       {lang}")

    diarizer = WhisperXDiarizer(
        cfg=cfg.diarize.whisperx,
        whisper_cfg=cfg.whisper,
        pyannote_cfg=cfg.diarize.pyannote,
    )

    result = run_whisperx_on_session_wavs(
        diarizer=diarizer,
        mic_wav=mic_wav if have_mic else None,
        others_wav=others_wav if have_others else None,
        lang=lang,
        printer=printer,
    )
    if result is None:
        printer("❌ Ningún WAV produjo segmentos; aborto sin regenerar outputs.")
        return {}
    all_segments, others_profiles = result

    # ----- Construir writer y regenerar -----
    writer = SessionWriter(
        session_dir=session_dir,
        session_id=session_id,
        log_dir=cfg.paths.log_dir or session_dir,
    )
    writer.segments = all_segments
    writer.bookmarks = original_bookmarks
    writer.speakers = others_profiles

    # Preservamos la metadata original y marcamos el reproceso para trazabilidad.
    # OJO: los campos model/device/compute_type SÍ se sobrescriben (no
    # `setdefault`) porque queremos reflejar el motor que realmente
    # produjo el output regenerado, no el del live original.
    duration_s = max((s.end for s in all_segments), default=0.0)
    effective_model, effective_device, effective_compute = _resolve_effective_whisperx_runtime(cfg)
    writer.metadata = {
        **original_metadata,
        "duration_s": round(duration_s, 2),
        "language": lang,
        "diarize_backend": "whisperx",
        "reprocessed_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "reprocessed_with": "whisperx",
        "model": effective_model,
        "device": effective_device,
        "compute_type": effective_compute,
    }

    outputs = writer.finalize()
    printer(f"📦 Sesión {session_id} regenerada:")
    for kind, path in outputs.items():
        printer(f"   • {kind}: {path}")

    # ----- Speakers.toml: escribir solo si no existe (no pisar nombres ya editados) -----
    speakers_toml_path = write_speakers_template(
        session_dir, session_id, others_profiles, overwrite=False
    )
    if speakers_toml_path:
        outputs["speakers_toml"] = speakers_toml_path
        printer(f"   • speakers_toml: {speakers_toml_path}")
        printer(
            f"     ✏️  Editá los nombres y corré:\n"
            f"        ./jarvis_dual --re-finalize {session_id}\n"
            f"     para aplicar el mapping a los outputs derivados."
        )
    elif others_profiles:
        printer(
            f"   ℹ️  `{session_id}.speakers.toml` ya existe; no se sobrescribió. "
            f"Si querés regenerarlo, borralo y corré el reproceso de nuevo."
        )

    # ----- Métricas reducidas (sin capture/transcriber live) -----
    # No tenemos VAD ni RMS metrics del live; escribimos un metrics.json mínimo
    # con histogramas de WhisperX y conteo por speaker para que el LLM
    # downstream tenga la sección.
    try:
        metrics_path = write_metrics(
            path=session_dir / f"{session_id}.metrics.json",
            segments=all_segments,
            capture_metrics={},  # no tenemos métricas de capture en reproceso
            transcriber_metrics={},
            session_id=session_id,
            duration_s=duration_s,
        )
        outputs["metrics"] = metrics_path
        printer(f"   • metrics: {metrics_path}")
    except Exception as e:
        printer(f"⚠️  No se pudo escribir metrics.json: {e}", file=sys.stderr)

    return outputs
