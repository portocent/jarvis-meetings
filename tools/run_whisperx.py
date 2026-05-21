"""WhisperX subprocess runner, invoked by Jarvis when `--diarize whisperx`.

Since 2026-05-17 it lives in the same venv as Jarvis (previously it had its own).
We still run it as a subprocess to isolate VRAM: Jarvis frees the live model
with `transcriber.unload()` before calling it, avoiding CUDA OOM on mid-range
GPUs (8-12 GB).

Invocation contract (Jarvis → this script):

    .venv/bin/python tools/run_whisperx.py \\
        --audio <path.wav> \\
        --output-json <path.json> \\
        --model large-v3 \\
        --lang en \\
        --device cpu --compute-type int8 \\
        --max-speakers 3 \\
        --hf-token-env HF_TOKEN

The output is a JSON with a stable structure that Jarvis knows how to read. Any
fatal error goes to stderr with the prefix `[whisperx-runner]` and the script
exits with a non-zero exit code.

JSON schema:
{
    "audio_duration_s": float,
    "timings": {"whisper": float, "align": float, "diarize": float, "total": float},
    "language": str,
    "speakers": [str, ...],          # unique IDs detected (SPEAKER_XX)
    "n_words": int,
    "segments": [
        {
            "start": float, "end": float, "text": str,
            "speaker": str | null,   # majority speaker of the segment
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

# WhisperX and heavy deps are imported after parsing so that `--help`
# is instant and argv errors are reported before loading torch.


def log(msg: str) -> None:
    print(f"[whisperx-runner] {msg}", file=sys.stderr, flush=True)


def die(msg: str, code: int = 1) -> "NoReturn":  # type: ignore[name-defined]
    print(f"[whisperx-runner] ❌ {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--audio", type=Path, required=True, help="Input WAV.")
    p.add_argument("--output-json", type=Path, required=True,
                   help="Path to write the JSON with segments + words + speakers.")
    p.add_argument("--model", default="large-v3", help="Whisper model.")
    p.add_argument("--lang", default="en", help="Forced language (en/es/...).")
    p.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    p.add_argument("--compute-type", default="int8")
    p.add_argument("--batch-size", type=int, default=16,
                   help="Inference batch size (default 16, the official "
                        "WhisperX value; OK on GPUs with ≥10 GB free). The runner "
                        "automatically retries with batch//2 on CUDA OOM, "
                        "down to 2 before aborting.")
    p.add_argument("--cpu-threads", type=int, default=0,
                   help="CPU threads (only applies when device=cpu). 0 = "
                        "autodetect (os.cpu_count()).")
    p.add_argument("--num-speakers", type=int, default=None)
    p.add_argument("--min-speakers", type=int, default=None)
    p.add_argument("--max-speakers", type=int, default=None)
    p.add_argument("--hf-token-env", default="HF_TOKEN")
    p.add_argument(
        "--diar-model", default=None,
        help="Override for the diarization pipeline (default: whatever WhisperX picks).",
    )
    return p.parse_args()


def _setup_cpu_threading(n_threads: int) -> int:
    """Configures threading so the CPU saturates all available cores.

    Sets BLAS env vars (OMP/MKL/OpenBLAS) that affect torch alignment and
    pyannote. For CTranslate2 (Whisper) use `threads=` in `load_model`
    separately. Call BEFORE importing torch/whisperx so it takes effect.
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
        die(f"Audio does not exist: {args.audio}")
    hf_token = os.environ.get(args.hf_token_env)
    if not hf_token:
        die(f"Missing the Hugging Face token in ${args.hf_token_env}")
    args.output_json.parent.mkdir(parents=True, exist_ok=True)

    # Set up threading BEFORE heavy imports (BLAS/OpenMP read env vars at init).
    if args.device == "cpu":
        effective_threads = _setup_cpu_threading(args.cpu_threads)
    else:
        effective_threads = 0

    # torchcodec (pyannote, transitive) must find Homebrew FFmpeg *.dylib on macOS.
    _repo = Path(__file__).resolve().parent.parent
    if str(_repo) not in sys.path:
        sys.path.insert(0, str(_repo))
    from jarvis.runtime_env import apply_darwin_dyld_for_torchcodec  # noqa: E402

    apply_darwin_dyld_for_torchcodec()

    # Heavy imports after validating argv and setting env.
    import whisperx
    from whisperx.diarize import DiarizationPipeline, assign_word_speakers

    if args.device == "cpu":
        # torch (wav2vec2 alignment + pyannote diarization) uses its own pools.
        try:
            import torch
            torch.set_num_threads(effective_threads)
            torch.set_num_interop_threads(max(1, effective_threads // 2))
        except Exception:
            pass

    t0 = time.monotonic()
    log(f"audio={args.audio.name}  model={args.model}  device={args.device}"
        + (f"  cpu_threads={effective_threads}" if args.device == "cpu" else ""))

    # --- Load audio (resample to 16k mono) ---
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
        # CT2 default is threads=4. On 16-32 core CPUs, bumping this
        # gives a 2-3× speedup with no tradeoffs.
        load_kwargs["threads"] = effective_threads
    asr = whisperx.load_model(args.model, **load_kwargs)
    # Retry-on-OOM: on CUDA OOM, halve batch_size down to 2. This avoids
    # aborting the session due to VRAM held by other processes (browser, IDE, etc.).
    batch = args.batch_size
    transcribe_result = None
    while batch >= 2:
        try:
            transcribe_result = asr.transcribe(audio, batch_size=batch, language=args.lang)
            if batch != args.batch_size:
                log(f"⚠️  batch_size dropped from {args.batch_size} to {batch} due to CUDA OOM "
                    f"(consider lowering the default in [diarize.whisperx].batch_size).")
            break
        except RuntimeError as e:
            msg = str(e).lower()
            if "out of memory" not in msg and "cuda failed" not in msg:
                raise
            log(f"⚠️  CUDA OOM with batch_size={batch}, retrying with {batch // 2}...")
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass
            batch //= 2
    if transcribe_result is None:
        die(
            "Persistent CUDA OOM even with batch_size=2. Fixes:\n"
            "  1) Force CPU: `./jarvis-cli --diarize whisperx --cpu`\n"
            "  2) Use a lighter model in [diarize.whisperx].model = \"medium\"\n"
            "  3) Free VRAM (close browser/IDE/other models)\n"
            "  4) Change compute_type: in config [diarize.whisperx].compute_type = \"int8_float16\""
        )
    t_whisper = time.monotonic() - t_w
    log(f"transcribed in {t_whisper:.1f}s  ({len(transcribe_result['segments'])} raw segs, batch={batch})")
    del asr
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:
        pass

    # --- Word-level alignment with wav2vec2 ---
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

    # --- Diarization ---
    t_d = time.monotonic()
    # API compat: WhisperX < 3.x used `use_auth_token`, 3.x+ uses `token`.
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
        die(f"DiarizationPipeline accepted neither `token=` nor `use_auth_token=`: {last_err}")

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

    # --- Build JSON payload ---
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
