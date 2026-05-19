"""Runner subprocess de WhisperX, llamado por Jarvis cuando `--diarize whisperx`.

Desde 2026-05-17 vive en el mismo venv que Jarvis (antes había uno aislado).
Lo seguimos ejecutando como subprocess para aislar VRAM: Jarvis libera el
modelo live con `transcriber.unload()` antes de invocarlo, evitando CUDA OOM
en GPUs medianas (8-12 GB).

Contract de invocación (Jarvis → este script):

    .venv/bin/python tools/run_whisperx.py \\
        --audio <path.wav> \\
        --output-json <path.json> \\
        --model large-v3 \\
        --lang en \\
        --device cpu --compute-type int8 \\
        --max-speakers 3 \\
        --hf-token-env HF_TOKEN

El output es un JSON con structure estable que Jarvis sabe leer. Cualquier
error fatal va a stderr con prefijo `[whisperx-runner]` y el script sale
con exit code != 0.

JSON schema:
{
    "audio_duration_s": float,
    "timings": {"whisper": float, "align": float, "diarize": float, "total": float},
    "language": str,
    "speakers": [str, ...],          # IDs únicos detectados (SPEAKER_XX)
    "n_words": int,
    "segments": [
        {
            "start": float, "end": float, "text": str,
            "speaker": str | null,   # mayoritario del segmento
            "words": [
                {"word": str, "start": float, "end": float, "speaker": str | null},
                ...
            ]
        },
        ...
    ]
}
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

# WhisperX y deps grandes se importan después del parsing para que `--help`
# sea instantáneo y los errores de argv se reporten antes de cargar torch.


def log(msg: str) -> None:
    print(f"[whisperx-runner] {msg}", file=sys.stderr, flush=True)


def die(msg: str, code: int = 1) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[whisperx-runner] ❌ {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--audio", type=Path, required=True, help="WAV de entrada.")
    p.add_argument("--output-json", type=Path, required=True,
                   help="Ruta donde escribir el JSON con segments + words + speakers.")
    p.add_argument("--model", default="large-v3", help="Modelo Whisper.")
    p.add_argument("--lang", default="en", help="Idioma forzado (en/es/...).")
    p.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    p.add_argument("--compute-type", default="int8")
    p.add_argument("--batch-size", type=int, default=16,
                   help="Batch size de inferencia (default 16, oficial de "
                        "WhisperX; OK en GPUs con ≥10 GB libres). El runner "
                        "hace retry automático bajando a batch//2 ante CUDA OOM "
                        "hasta 2 antes de abortar.")
    p.add_argument("--cpu-threads", type=int, default=0,
                   help="Threads de CPU (solo aplica si device=cpu). 0 = "
                        "autodetect (os.cpu_count()).")
    p.add_argument("--num-speakers", type=int, default=None)
    p.add_argument("--min-speakers", type=int, default=None)
    p.add_argument("--max-speakers", type=int, default=None)
    p.add_argument("--hf-token-env", default="HF_TOKEN")
    p.add_argument(
        "--diar-model", default=None,
        help="Override del pipeline de diarización (default: el que WhisperX elija).",
    )
    return p.parse_args()


def _setup_cpu_threading(n_threads: int) -> int:
    """Configura threading para que CPU sature todos los cores disponibles.

    Setea BLAS env vars (OMP/MKL/OpenBLAS) que afectan torch alignment y
    pyannote. Para CTranslate2 (Whisper) usar `threads=` en `load_model`
    aparte. Llamar ANTES de importar torch/whisperx para que tenga efecto.
    """
    if n_threads <= 0:
        n_threads = os.cpu_count() or 1
    n_str = str(n_threads)
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS",
                "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(var, n_str)
    return n_threads


def main() -> None:
    args = parse_args()

    if not args.audio.exists():
        die(f"No existe el audio: {args.audio}")
    hf_token = os.environ.get(args.hf_token_env)
    if not hf_token:
        die(f"Falta el token de Hugging Face en ${args.hf_token_env}")
    args.output_json.parent.mkdir(parents=True, exist_ok=True)

    # Setup threading ANTES de imports pesados (BLAS/OpenMP leen env vars al init).
    if args.device == "cpu":
        effective_threads = _setup_cpu_threading(args.cpu_threads)
    else:
        effective_threads = 0

    # Imports pesados después de validar argv y setear env.
    import whisperx
    from whisperx.diarize import DiarizationPipeline, assign_word_speakers

    if args.device == "cpu":
        # torch (alignment wav2vec2 + pyannote diarization) usa sus propios pools.
        try:
            import torch
            torch.set_num_threads(effective_threads)
            torch.set_num_interop_threads(max(1, effective_threads // 2))
        except Exception:
            pass

    t0 = time.monotonic()
    log(f"audio={args.audio.name}  model={args.model}  device={args.device}"
        + (f"  cpu_threads={effective_threads}" if args.device == "cpu" else ""))

    # --- Cargar audio (resample 16k mono) ---
    audio = whisperx.load_audio(str(args.audio))
    audio_duration_s = len(audio) / 16000
    log(f"audio_duration={audio_duration_s:.1f}s")

    # --- Whisper transcribe (batched VAD) ---
    t_w = time.monotonic()
    load_kwargs: dict = {
        "device": args.device,
        "compute_type": args.compute_type,
        "language": args.lang,
    }
    if args.device == "cpu":
        # CT2 default es threads=4. Para CPUs de 16-32 cores subir esto
        # da 2-3× speedup sin tradeoffs.
        load_kwargs["threads"] = effective_threads
    asr = whisperx.load_model(args.model, **load_kwargs)
    # Retry-on-OOM: si CUDA OOM, bajar batch_size a la mitad hasta 2. Esto evita
    # abortar la sesión por VRAM ocupada por otros procesos (browser, IDE, etc.).
    batch = args.batch_size
    transcribe_result = None
    while batch >= 2:
        try:
            transcribe_result = asr.transcribe(audio, batch_size=batch, language=args.lang)
            if batch != args.batch_size:
                log(f"⚠️  batch_size bajó de {args.batch_size} a {batch} por CUDA OOM "
                    f"(considerá reducir el default en [diarize.whisperx].batch_size).")
            break
        except RuntimeError as e:
            msg = str(e).lower()
            if "out of memory" not in msg and "cuda failed" not in msg:
                raise
            log(f"⚠️  CUDA OOM con batch_size={batch}, reintentando con {batch // 2}...")
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass
            batch //= 2
    if transcribe_result is None:
        die(
            "CUDA OOM persistente incluso con batch_size=2. Soluciones:\n"
            "  1) Forzar CPU: `--diarize whisperx` junto con `--cpu` en jarvis_dual.py\n"
            "  2) Usar modelo más liviano en [diarize.whisperx].model = \"medium\"\n"
            "  3) Liberar VRAM (cerrar browser/IDE/otros modelos)\n"
            "  4) Cambiar compute_type: en config [diarize.whisperx].compute_type = \"int8_float16\""
        )
    t_whisper = time.monotonic() - t_w
    log(f"transcribed in {t_whisper:.1f}s  ({len(transcribe_result['segments'])} raw segs, batch={batch})")
    del asr
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:
        pass

    # --- Alignment word-level con wav2vec2 ---
    t_a = time.monotonic()
    align_model, align_meta = whisperx.load_align_model(
        language_code=args.lang, device=args.device,
    )
    aligned = whisperx.align(
        transcribe_result["segments"], align_model, align_meta, audio, args.device,
        return_char_alignments=False,
    )
    t_align = time.monotonic() - t_a
    n_words = sum(len(s.get("words", [])) for s in aligned["segments"])
    log(f"aligned in {t_align:.1f}s  ({n_words} words)")
    del align_model

    # --- Diarización ---
    t_d = time.monotonic()
    # API compat: WhisperX < 3.x usaba `use_auth_token`, 3.x+ usa `token`.
    diar = None
    last_err: Exception | None = None
    kwargs_extra: dict = {"device": args.device}
    if args.diar_model:
        kwargs_extra["model_name"] = args.diar_model
    for kw in ("token", "use_auth_token"):
        try:
            diar = DiarizationPipeline(**{kw: hf_token}, **kwargs_extra)
            break
        except TypeError as e:
            last_err = e
    if diar is None:
        die(f"DiarizationPipeline no aceptó ni `token=` ni `use_auth_token=`: {last_err}")

    diar_call_kwargs: dict = {}
    if args.num_speakers:
        diar_call_kwargs["num_speakers"] = args.num_speakers
    if args.min_speakers:
        diar_call_kwargs["min_speakers"] = args.min_speakers
    if args.max_speakers:
        diar_call_kwargs["max_speakers"] = args.max_speakers

    diar_segments = diar(audio, **diar_call_kwargs)
    t_diar = time.monotonic() - t_d
    log(f"diarized in {t_diar:.1f}s")

    # --- Word → speaker assignment ---
    final = assign_word_speakers(diar_segments, aligned)
    final_segments = final["segments"]

    # --- Construir payload JSON ---
    out_segments: list[dict] = []
    speakers_seen: set[str] = set()
    for s in final_segments:
        words_out: list[dict] = []
        for w in s.get("words", []):
            sp = w.get("speaker")
            if sp:
                speakers_seen.add(sp)
            words_out.append({
                "word": (w.get("word") or "").strip(),
                "start": float(w.get("start", 0.0) or 0.0),
                "end": float(w.get("end", 0.0) or 0.0),
                "speaker": sp,
            })
        seg_speaker = s.get("speaker")
        if seg_speaker:
            speakers_seen.add(seg_speaker)
        out_segments.append({
            "start": float(s.get("start", 0.0)),
            "end": float(s.get("end", 0.0)),
            "text": (s.get("text") or "").strip(),
            "speaker": seg_speaker,
            "words": words_out,
        })

    payload = {
        "audio_duration_s": round(audio_duration_s, 2),
        "timings": {
            "whisper": round(t_whisper, 2),
            "align": round(t_align, 2),
            "diarize": round(t_diar, 2),
            "total": round(time.monotonic() - t0, 2),
        },
        "language": args.lang,
        "speakers": sorted(speakers_seen),
        "n_words": n_words,
        "segments": out_segments,
    }

    args.output_json.write_text(
        json.dumps(payload, ensure_ascii=False, indent=None), encoding="utf-8",
    )
    log(f"wrote {args.output_json}")
    log(f"speakers={len(speakers_seen)}  segments={len(out_segments)}  words={n_words}")
    log(f"DONE total={payload['timings']['total']:.1f}s")


if __name__ == "__main__":
    main()
