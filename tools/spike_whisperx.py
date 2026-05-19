"""Spike: procesar un WAV con WhisperX y emitir un .md comparable al de Jarvis.

Objetivo: validar empíricamente si WhisperX mejora la atribución de speakers en
overlap respecto al pipeline actual (faster-whisper segments + pyannote por
máximo overlap). Desde 2026-05-17 corre en el mismo `.venv` que Jarvis (antes
había un `.venv-whisperx` aparte).

Uso:
    .venv/bin/python tools/spike_whisperx.py \\
        ~/Jarvis_Logs/sessions/session_20260517_181556.others.wav \\
        --model large-v3 --lang en --max-speakers 3

Genera `<wav>.whisperx.md` al lado del WAV y registra timings en stderr.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

# IMPORTANTE: setup_cuda_libs() + env vars de threading deben correr ANTES de
# importar whisperx/torch para que:
#   1. CT2 encuentre libcublas.so.12 (bundled con torch).
#   2. OpenMP/MKL/OpenBLAS respeten OMP_NUM_THREADS al iniciar (si se setea
#      después, los pools ya están creados y no surten efecto).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jarvis.config import setup_cuda_libs  # noqa: E402

setup_cuda_libs()


def _pre_import_threading_env(n_threads: int | None) -> None:
    """Setea env vars de threading ANTES de importar torch/numpy/whisperx.

    Solo aplica si n_threads > 0. CT2 maneja su propio pool aparte (via
    `threads=` en load_model), pero BLAS subyacente (OpenMP/MKL/OpenBLAS)
    debe configurarse acá para que torch alignment + pyannote saturen los
    cores en CPU.
    """
    if not n_threads or n_threads <= 0:
        return
    n = str(n_threads)
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS",
                "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(var, n)


# Parse temprano solo --cpu-threads para setear env antes de imports pesados.
# El parser completo se ejecuta dentro de main() de nuevo.
_early = argparse.ArgumentParser(add_help=False)
_early.add_argument("--cpu-threads", type=int, default=0)
_early_args, _ = _early.parse_known_args()
if _early_args.cpu_threads == 0:
    _early_args.cpu_threads = os.cpu_count() or 1
_pre_import_threading_env(_early_args.cpu_threads)

import whisperx  # noqa: E402
from whisperx.diarize import DiarizationPipeline, assign_word_speakers  # noqa: E402


def log(msg: str) -> None:
    print(f"[spike] {msg}", file=sys.stderr, flush=True)


def resolve_device_auto(device: str, compute_type: str) -> tuple[str, str]:
    """Resuelve 'auto' a (device, compute_type) según GPU disponible.

    Mismo criterio que `jarvis.config.resolve_device` pero standalone para
    no arrastrar el dataclass de WhisperConfig.
    """
    if device == "auto":
        try:
            import ctranslate2  # type: ignore
            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            device = "cpu"
    if compute_type == "auto":
        compute_type = "float16" if device == "cuda" else "int8"
    return device, compute_type


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("wav", type=Path, help="Ruta al WAV a procesar.")
    p.add_argument(
        "--model", default="large-v3",
        help="Modelo de faster-whisper (default: large-v3).",
    )
    p.add_argument(
        "--lang", default="en", help="Idioma forzado (en/es/...). Default: en.",
    )
    p.add_argument(
        "--device", default="auto", choices=["auto", "cpu", "cuda"],
        help="Device: 'auto' (default) detecta GPU NVIDIA; 'cpu' o 'cuda' fuerzan.",
    )
    p.add_argument(
        "--compute-type", default="auto",
        help="compute_type de CTranslate2. 'auto' (default) = float16 en cuda, int8 en cpu.",
    )
    p.add_argument(
        "--cpu-threads", type=int, default=0,
        help="Threads de CPU (solo aplica si device=cpu). 0 = autodetect "
             "(os.cpu_count(), típico 24 en desktops modernos).",
    )
    p.add_argument(
        "--max-speakers", type=int, default=None,
        help="Hint a pyannote (mismo significado que en Jarvis).",
    )
    p.add_argument(
        "--min-speakers", type=int, default=None,
    )
    p.add_argument(
        "--num-speakers", type=int, default=None,
    )
    p.add_argument(
        "--hf-token-env", default="HF_TOKEN",
        help="Variable de entorno con el token de Hugging Face.",
    )
    p.add_argument(
        "--out", type=Path, default=None,
        help="Ruta del .md de salida (default: <wav>.whisperx.md).",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()
    if not args.wav.exists():
        print(f"❌ No existe: {args.wav}", file=sys.stderr)
        sys.exit(1)

    hf_token = os.environ.get(args.hf_token_env)
    if not hf_token:
        print(f"❌ Falta ${args.hf_token_env}", file=sys.stderr)
        sys.exit(1)

    args.device, args.compute_type = resolve_device_auto(args.device, args.compute_type)
    if args.cpu_threads == 0:
        args.cpu_threads = os.cpu_count() or 1
    log(f"Device resuelto: {args.device} · compute_type: {args.compute_type}")
    if args.device == "cpu":
        log(f"CPU threads: {args.cpu_threads} (CTranslate2 + torch + BLAS)")
        # Para torch: alignment (wav2vec2) y pyannote inferencia.
        try:
            import torch  # noqa: PLC0415
            torch.set_num_threads(args.cpu_threads)
            torch.set_num_interop_threads(max(1, args.cpu_threads // 2))
        except Exception:
            pass

    out_path = args.out or args.wav.with_suffix(".whisperx.md")

    # --- Paso 1: cargar el WAV (resample a 16k mono) ---
    t0 = time.monotonic()
    log(f"Cargando audio: {args.wav}")
    audio = whisperx.load_audio(str(args.wav))
    audio_duration_s = len(audio) / 16000
    log(f"  audio: {audio_duration_s:.1f} s")

    # --- Paso 2: transcribir con faster-whisper (vía WhisperX wrapper) ---
    t_transcribe_start = time.monotonic()
    log(f"Cargando modelo Whisper '{args.model}' en {args.device}/{args.compute_type}...")
    load_kwargs = {
        "device": args.device,
        "compute_type": args.compute_type,
        "language": args.lang,
    }
    if args.device == "cpu":
        load_kwargs["threads"] = args.cpu_threads
    model = whisperx.load_model(args.model, **load_kwargs)
    log("Transcribiendo (batched VAD)...")
    transcribe_result = model.transcribe(audio, batch_size=16, language=args.lang)
    n_segs_raw = len(transcribe_result["segments"])
    log(f"  {n_segs_raw} segmentos raw de Whisper")
    t_transcribe = time.monotonic() - t_transcribe_start
    # Liberar memoria del modelo grande antes de cargar el align model.
    del model

    # --- Paso 3: forced alignment con wav2vec2 ---
    t_align_start = time.monotonic()
    log(f"Cargando modelo de alineación para lang={args.lang}...")
    align_model, align_metadata = whisperx.load_align_model(
        language_code=args.lang, device=args.device,
    )
    log("Alineando (forced alignment word-level)...")
    aligned = whisperx.align(
        transcribe_result["segments"], align_model, align_metadata,
        audio, args.device, return_char_alignments=False,
    )
    n_words = sum(len(s.get("words", [])) for s in aligned["segments"])
    log(f"  {n_words} palabras con timestamps")
    t_align = time.monotonic() - t_align_start
    del align_model

    # --- Paso 4: diarización pyannote ---
    t_diar_start = time.monotonic()
    log("Diarizando con pyannote...")
    # WhisperX/pyannote 4.x cambió el kwarg de `use_auth_token` a `token`.
    # Probamos el moderno primero, fallback al legacy si la versión es vieja.
    diar_pipeline = None
    last_err: Exception | None = None
    for kw in ("token", "use_auth_token"):
        try:
            diar_pipeline = DiarizationPipeline(
                **{kw: hf_token}, device=args.device,
            )
            break
        except TypeError as e:
            last_err = e
            continue
    if diar_pipeline is None:
        raise RuntimeError(
            f"DiarizationPipeline no aceptó ni `token=` ni `use_auth_token=`. "
            f"Último error: {last_err}"
        )
    diar_kwargs = {}
    if args.num_speakers:
        diar_kwargs["num_speakers"] = args.num_speakers
    if args.min_speakers:
        diar_kwargs["min_speakers"] = args.min_speakers
    if args.max_speakers:
        diar_kwargs["max_speakers"] = args.max_speakers
    diar_segments = diar_pipeline(audio, **diar_kwargs)
    t_diar = time.monotonic() - t_diar_start

    # --- Paso 5: asignar speaker a cada palabra y consolidar ---
    log("Asignando speakers a palabras...")
    final = assign_word_speakers(diar_segments, aligned)
    final_segments = final["segments"]

    # --- Paso 6: re-segmentar al cambiar de speaker dentro de un mismo segmento ---
    # WhisperX devuelve segments con words; cada word tiene speaker. Acá producimos
    # "turnos" agrupando palabras consecutivas del mismo speaker, igual que un
    # transcript tipo "**SPEAKER_01**: yeah no // **SPEAKER_00**: that's right".
    turns: list[dict] = []
    for seg in final_segments:
        words = seg.get("words", [])
        if not words:
            # Fallback: segmento sin alignment (raro), emite speaker del segmento
            speaker = seg.get("speaker") or "UNKNOWN"
            turns.append({
                "speaker": speaker,
                "start": seg.get("start", 0.0),
                "end": seg.get("end", 0.0),
                "text": seg.get("text", "").strip(),
            })
            continue
        cur_speaker = None
        cur_words: list[str] = []
        cur_start = None
        cur_end = None
        for w in words:
            sp = w.get("speaker") or "UNKNOWN"
            txt = (w.get("word") or "").strip()
            if not txt:
                continue
            ws = w.get("start", cur_end or 0.0)
            we = w.get("end", ws)
            if cur_speaker is None:
                cur_speaker = sp
                cur_start = ws
            if sp != cur_speaker:
                turns.append({
                    "speaker": cur_speaker,
                    "start": cur_start,
                    "end": cur_end,
                    "text": " ".join(cur_words),
                })
                cur_speaker = sp
                cur_words = []
                cur_start = ws
            cur_words.append(txt)
            cur_end = we
        if cur_words:
            turns.append({
                "speaker": cur_speaker or "UNKNOWN",
                "start": cur_start or 0.0,
                "end": cur_end or 0.0,
                "text": " ".join(cur_words),
            })

    # --- Paso 7: emitir .md comparable al de Jarvis ---
    def fmt_ts(s: float) -> str:
        h = int(s // 3600); m = int((s % 3600) // 60); sec = int(s % 60)
        return f"{h:02d}:{m:02d}:{sec:02d}"

    lines: list[str] = []
    lines.append(f"# WhisperX spike — {args.wav.name}")
    lines.append("")
    lines.append(f"- Audio duration: **{audio_duration_s:.1f} s**")
    lines.append(f"- Model: `{args.model}` · device: `{args.device}` · compute: `{args.compute_type}`")
    lines.append(f"- Lang: `{args.lang}` · max_speakers: `{args.max_speakers}`")
    lines.append(f"- Whisper transcribe: **{t_transcribe:.1f} s**  ({audio_duration_s/t_transcribe:.1f}× realtime)")
    lines.append(f"- Forced alignment (wav2vec2): **{t_align:.1f} s**")
    lines.append(f"- Diarization (pyannote): **{t_diar:.1f} s**")
    lines.append(f"- Turnos finales (post re-segmentación por word-level speaker): **{len(turns)}**")
    speakers_unique = sorted({t['speaker'] for t in turns})
    lines.append(f"- Speakers detectados: {', '.join(speakers_unique)}")
    lines.append("")
    lines.append("## Transcripción")
    lines.append("")
    last_speaker = None
    for t in turns:
        ts = fmt_ts(t["start"])
        if t["speaker"] != last_speaker:
            if last_speaker is not None:
                lines.append("")
            lines.append(f"**{t['speaker']}**")
            last_speaker = t["speaker"]
        lines.append(f"- [{ts}] {t['text']}")

    out_path.write_text("\n".join(lines), encoding="utf-8")

    total = time.monotonic() - t0
    log(f"")
    log(f"===== RESUMEN =====")
    log(f"Audio:          {audio_duration_s:.1f} s")
    log(f"Wall-time:      {total:.1f} s  ({audio_duration_s/total:.2f}× realtime)")
    log(f"  whisper:      {t_transcribe:.1f} s")
    log(f"  align:        {t_align:.1f} s")
    log(f"  diarize:      {t_diar:.1f} s")
    log(f"Turnos:         {len(turns)}  (palabras con speaker: {n_words})")
    log(f"Speakers:       {len(speakers_unique)}")
    log(f"Output:         {out_path}")


if __name__ == "__main__":
    main()
