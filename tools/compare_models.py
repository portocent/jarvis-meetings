"""Compares the transcription of the SAME audio across different Whisper sizes.

Useful for deciding which model to use for the LIVE pass when you plan
to do a re-pass with WhisperX at close (where quality is recovered
with `large-v3`). The key question is: how much worse is `medium` or
`small` so that it's still acceptable as a provisional pass the user sees
on screen?

Usage (run inside Jarvis's main venv, which already has faster-whisper):

    .venv/bin/python tools/compare_models.py \\
        --audio ~/Jarvis_Logs/sessions/session_<id>.others.wav \\
        --lang en \\
        --models large-v3 medium small \\
        --device cuda

Output:
    - Load time + transcription time per model (real-time factor).
    - Number of segments.
    - Word-count diff and Jaccard between transcriptions (similarity proxy).
    - First 5 lines of each transcription for manual inspection.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

# CRITICAL: configure LD_LIBRARY_PATH for CUDA BEFORE importing faster-whisper.
# Without this, CTranslate2 fails with "Library libcublas.so.12 is not found" in venvs
# where nvidia-cublas-cu12 / nvidia-cudnn-cu12 are installed via pip.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jarvis.config import setup_cuda_libs  # noqa: E402

_cuda_paths = setup_cuda_libs()
if _cuda_paths:
    print(f"🔧 CUDA libs added to LD_LIBRARY_PATH ({len(_cuda_paths)} paths).", flush=True)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--audio", type=Path, required=True)
    p.add_argument("--lang", default="en")
    p.add_argument(
        "--models", nargs="+", default=["large-v3", "medium", "small"],
        help="List of models to compare (default: large-v3 medium small).",
    )
    p.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    p.add_argument(
        "--compute-type", default="auto",
        help="Default: float16 on cuda, int8 on cpu.",
    )
    p.add_argument(
        "--head", type=int, default=8,
        help="How many leading lines to show per transcription (default 8).",
    )
    return p.parse_args()


def transcribe(audio: Path, model_size: str, lang: str, device: str, compute_type: str):
    from faster_whisper import WhisperModel

    t_load = time.monotonic()
    model = WhisperModel(model_size, device=device, compute_type=compute_type)
    load_s = time.monotonic() - t_load

    t_trans = time.monotonic()
    segments_iter, info = model.transcribe(
        str(audio), language=lang, beam_size=1, vad_filter=False,
    )
    segments = list(segments_iter)
    trans_s = time.monotonic() - t_trans

    # Free resources before the next model.
    del model
    try:
        import gc

        import torch  # type: ignore

        gc.collect()
        if device == "cuda" and torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass

    return {
        "load_s": load_s,
        "trans_s": trans_s,
        "duration_s": info.duration,
        "segments": [{"start": s.start, "end": s.end, "text": s.text.strip()} for s in segments],
    }


def words_set(text: str) -> set[str]:
    import re
    return set(re.findall(r"\w+", text.lower()))


def main() -> None:
    args = parse_args()
    if not args.audio.exists():
        raise SystemExit(f"❌ Audio does not exist: {args.audio}")

    compute_type = args.compute_type
    if compute_type == "auto":
        compute_type = "float16" if args.device == "cuda" else "int8"

    print(f"Audio:   {args.audio.name}")
    print(f"Device:  {args.device} ({compute_type})")
    print(f"Models:  {' vs '.join(args.models)}")
    print("=" * 70)

    results: dict[str, dict] = {}
    for m in args.models:
        print(f"\n[{m}] transcribing...", flush=True)
        r = transcribe(args.audio, m, args.lang, args.device, compute_type)
        results[m] = r
        rtf = r["duration_s"] / r["trans_s"] if r["trans_s"] > 0 else 0
        print(f"   load:      {r['load_s']:.1f} s")
        print(f"   transcribe:{r['trans_s']:.1f} s  ({rtf:.1f}× realtime)")
        print(f"   segments:  {len(r['segments'])}")
        full = " ".join(s["text"] for s in r["segments"])
        print(f"   words:     {len(full.split())}")

    print("\n" + "=" * 70)
    print("QUALITY CONTRAST vs baseline (first model in --models)")
    print("=" * 70)
    baseline = args.models[0]
    base_words = words_set(" ".join(s["text"] for s in results[baseline]["segments"]))
    for m in args.models[1:]:
        m_words = words_set(" ".join(s["text"] for s in results[m]["segments"]))
        common = base_words & m_words
        union = base_words | m_words
        jaccard = (len(common) / len(union)) if union else 0.0
        word_delta = len(m_words) - len(base_words)
        speedup = results[baseline]["trans_s"] / results[m]["trans_s"] if results[m]["trans_s"] > 0 else 0
        print(f"\n[{m} vs {baseline}]")
        print(f"   speedup:        {speedup:.2f}×")
        print(f"   word vocab Δ:   {word_delta:+d}  ({len(m_words)} vs {len(base_words)} unique words)")
        print(f"   Jaccard vocab:  {jaccard:.3f}   (1.0 = identical vocab, 0 = no common words)")

    print("\n" + "=" * 70)
    print(f"FIRST {args.head} LINES PER MODEL (manual quality inspection)")
    print("=" * 70)
    for m, r in results.items():
        print(f"\n--- [{m}] ---")
        for s in r["segments"][: args.head]:
            print(f"  [{s['start']:6.1f}-{s['end']:6.1f}] {s['text']}")


if __name__ == "__main__":
    main()
