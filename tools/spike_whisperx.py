"""Spike: process a WAV with WhisperX and emit a .md comparable to Jarvis's.

Goal: empirically validate whether WhisperX improves speaker attribution on
overlap compared to the current pipeline (faster-whisper segments + pyannote
by max-overlap). Since 2026-05-17 it runs in the same `.venv` as Jarvis
(previously there was a separate `.venv-whisperx`).

Usage:
    .venv/bin/python tools/spike_whisperx.py \\
        ~/Jarvis_Logs/sessions/session_20260517_181556.others.wav \\
        --model large-v3 --lang en --max-speakers 3

Generates `<wav>.whisperx.md` next to the WAV and logs timings to stderr.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

# IMPORTANT: setup_cuda_libs() + threading env vars must run BEFORE
# importing whisperx/torch so that:
#   1. CT2 finds libcublas.so.12 (bundled with torch).
#   2. OpenMP/MKL/OpenBLAS honor OMP_NUM_THREADS at init (if set
#      later, the pools are already created and have no effect).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jarvis.config import setup_cuda_libs  # noqa: E402
from jarvis.runtime_env import apply_darwin_dyld_for_torchcodec  # noqa: E402

setup_cuda_libs()
apply_darwin_dyld_for_torchcodec()


def _pre_import_threading_env(n_threads: int | None) -> None:
    """Sets threading env vars BEFORE importing torch/numpy/whisperx.

    Only applies if n_threads > 0. CT2 handles its own pool separately (via
    `threads=` in load_model), but the underlying BLAS (OpenMP/MKL/OpenBLAS)
    must be configured here so that torch alignment + pyannote saturate
    the cores on CPU.
    """
    if not n_threads or n_threads <= 0:
        return
    n = str(n_threads)
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS",
                "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(var, n)


# Early parse only --cpu-threads to set env before heavy imports.
# The full parser runs inside main() again.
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
    """Resolves 'auto' to (device, compute_type) based on available GPU.

    Same criterion as `jarvis.config.resolve_device` but standalone so it
    doesn't drag in the WhisperConfig dataclass.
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
    p.add_argument("wav", type=Path, help="Path to the WAV to process.")
    p.add_argument(
        "--model", default="large-v3",
        help="faster-whisper model (default: large-v3).",
    )
    p.add_argument(
        "--lang", default="en", help="Forced language (en/es/...). Default: en.",
    )
    p.add_argument(
        "--device", default="auto", choices=["auto", "cpu", "cuda"],
        help="Device: 'auto' (default) detects NVIDIA GPU; 'cpu' or 'cuda' force it.",
    )
    p.add_argument(
        "--compute-type", default="auto",
        help="CTranslate2 compute_type. 'auto' (default) = float16 on cuda, int8 on cpu.",
    )
    p.add_argument(
        "--cpu-threads", type=int, default=0,
        help="CPU threads (only applies when device=cpu). 0 = autodetect "
             "(os.cpu_count(), typically 24 on modern desktops).",
    )
    p.add_argument(
        "--max-speakers", type=int, default=None,
        help="Hint for pyannote (same meaning as in Jarvis).",
    )
    p.add_argument(
        "--min-speakers", type=int, default=None,
    )
    p.add_argument(
        "--num-speakers", type=int, default=None,
    )
    p.add_argument(
        "--hf-token-env", default="HF_TOKEN",
        help="Environment variable holding the Hugging Face token.",
    )
    p.add_argument(
        "--out", type=Path, default=None,
        help="Output .md path (default: <wav>.whisperx.md).",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()
    if not args.wav.exists():
        print(f"❌ Does not exist: {args.wav}", file=sys.stderr)
        sys.exit(1)

    hf_token = os.environ.get(args.hf_token_env)
    if not hf_token:
        print(f"❌ Missing ${args.hf_token_env}", file=sys.stderr)
        sys.exit(1)

    args.device, args.compute_type = resolve_device_auto(args.device, args.compute_type)
    if args.cpu_threads == 0:
        args.cpu_threads = os.cpu_count() or 1
    log(f"Resolved device: {args.device} · compute_type: {args.compute_type}")
    if args.device == "cpu":
        log(f"CPU threads: {args.cpu_threads} (CTranslate2 + torch + BLAS)")
        # For torch: alignment (wav2vec2) and pyannote inference.
        try:
            import torch  # noqa: PLC0415
            torch.set_num_threads(args.cpu_threads)
            torch.set_num_interop_threads(max(1, args.cpu_threads // 2))
        except Exception:
            pass

    out_path = args.out or args.wav.with_suffix(".whisperx.md")

    # --- Step 1: load the WAV (resample to 16k mono) ---
    t0 = time.monotonic()
    log(f"Loading audio: {args.wav}")
    audio = whisperx.load_audio(str(args.wav))
    audio_duration_s = len(audio) / 16000
    log(f"  audio: {audio_duration_s:.1f} s")

    # --- Step 2: transcribe with faster-whisper (via WhisperX wrapper) ---
    t_transcribe_start = time.monotonic()
    log(f"Loading Whisper model '{args.model}' on {args.device}/{args.compute_type}...")
    load_kwargs = {
        "device": args.device,
        "compute_type": args.compute_type,
        "language": args.lang,
    }
    if args.device == "cpu":
        load_kwargs["threads"] = args.cpu_threads
    model = whisperx.load_model(args.model, **load_kwargs)
    log("Transcribing (batched VAD)...")
    transcribe_result = model.transcribe(audio, batch_size=16, language=args.lang)
    n_segs_raw = len(transcribe_result["segments"])
    log(f"  {n_segs_raw} raw Whisper segments")
    t_transcribe = time.monotonic() - t_transcribe_start
    # Free the large model's memory before loading the align model.
    del model

    # --- Step 3: forced alignment with wav2vec2 ---
    t_align_start = time.monotonic()
    log(f"Loading alignment model for lang={args.lang}...")
    align_model, align_metadata = whisperx.load_align_model(
        language_code=args.lang, device=args.device,
    )
    log("Aligning (word-level forced alignment)...")
    aligned = whisperx.align(
        transcribe_result["segments"], align_model, align_metadata,
        audio, args.device, return_char_alignments=False,
    )
    n_words = sum(len(s.get("words", [])) for s in aligned["segments"])
    log(f"  {n_words} words with timestamps")
    t_align = time.monotonic() - t_align_start
    del align_model

    # --- Step 4: pyannote diarization ---
    t_diar_start = time.monotonic()
    log("Diarizing with pyannote...")
    # WhisperX/pyannote 4.x changed the kwarg from `use_auth_token` to `token`.
    # Try the modern one first, fall back to the legacy one on older versions.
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
            f"DiarizationPipeline accepted neither `token=` nor `use_auth_token=`. "
            f"Last error: {last_err}"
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

    # --- Step 5: assign a speaker to each word and consolidate ---
    log("Assigning speakers to words...")
    final = assign_word_speakers(diar_segments, aligned)
    final_segments = final["segments"]

    # --- Step 6: re-segment on speaker change within a single segment ---
    # WhisperX returns segments with words; each word has a speaker. Here we produce
    # "turns" by grouping consecutive words from the same speaker, just like a
    # transcript such as "**SPEAKER_01**: yeah no // **SPEAKER_00**: that's right".
    turns: list[dict] = []
    for seg in final_segments:
        words = seg.get("words", [])
        if not words:
            # Fallback: segment without alignment (rare), emit segment speaker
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

    # --- Step 7: emit a .md comparable to Jarvis's ---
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
    lines.append(f"- Final turns (after word-level speaker re-segmentation): **{len(turns)}**")
    speakers_unique = sorted({t['speaker'] for t in turns})
    lines.append(f"- Speakers detected: {', '.join(speakers_unique)}")
    lines.append("")
    lines.append("## Transcript")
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
    log(f"===== SUMMARY =====")
    log(f"Audio:          {audio_duration_s:.1f} s")
    log(f"Wall-time:      {total:.1f} s  ({audio_duration_s/total:.2f}× realtime)")
    log(f"  whisper:      {t_transcribe:.1f} s")
    log(f"  align:        {t_align:.1f} s")
    log(f"  diarize:      {t_diar:.1f} s")
    log(f"Turns:          {len(turns)}  (words with speaker: {n_words})")
    log(f"Speakers:       {len(speakers_unique)}")
    log(f"Output:         {out_path}")


if __name__ == "__main__":
    main()
