"""Transcribe a WAV with Qwen3-ASR into WhisperX-style segments.

Optional ASR, like tools/asr_parakeet.py: only the text comes from here;
run_whisperx.py then aligns it with wav2vec2 and diarizes with pyannote, so
every word keeps its own speaker. Qwen3-ASR takes a free-text `context`
(names, terms), which Whisper's 300-character hotwords cannot match.

Silero VAD cuts the audio at pauses into pieces of at most 20 s (the
aligner needs timed segments; Qwen3-ASR alone returns one text per input).

Own venv (it pins transformers 4.57.6):
  uv venv --python 3.13 ~/.local/share/jarvis/qwen3-venv
  uv pip install --python ~/.local/share/jarvis/qwen3-venv/bin/python \\
      "qwen-asr==0.0.6" silero-vad onnxruntime   # ONNX VAD: torch>=2.16 has no jit.load

Usage: python tools/asr_qwen3.py IN.wav OUT.json [--device cuda] [--lang en]
       [--model Qwen/Qwen3-ASR-1.7B] [--context-file names.txt]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

LANGS = {"en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian",
         "pt": "Portuguese", "nl": "Dutch", "ru": "Russian", "zh": "Chinese", "ja": "Japanese",
         "ko": "Korean"}
SR = 16000


def pieces(spans: list[tuple[int, int]], max_len: int, max_gap: int) -> list[tuple[int, int]]:
    """Join VAD spans that are close into pieces no longer than max_len samples."""
    out: list[list[int]] = []
    for s, e in spans:
        if out and s - out[-1][1] <= max_gap and e - out[-1][0] <= max_len:
            out[-1][1] = e
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("wav")
    ap.add_argument("out")
    ap.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    ap.add_argument("--lang", default="en")
    ap.add_argument("--model", default="Qwen/Qwen3-ASR-1.7B")
    ap.add_argument("--context-file", default="")
    a = ap.parse_args()

    import soundfile as sf
    import torch
    from qwen_asr import Qwen3ASRModel
    from silero_vad import get_speech_timestamps, load_silero_vad

    audio, sr = sf.read(a.wav, dtype="float32")
    if sr != SR or audio.ndim != 1:
        sys.exit(f"expected 16 kHz mono, got {sr} Hz, {audio.ndim} channels")
    spans = [(t["start"], t["end"]) for t in get_speech_timestamps(
        torch.from_numpy(audio), load_silero_vad(onnx=True), sampling_rate=SR, max_speech_duration_s=20)]
    cuts = pieces(spans, max_len=20 * SR, max_gap=SR)  # pauses under 1 s stay inside a piece
    context = Path(a.context_file).read_text(encoding="utf-8").strip() if a.context_file else ""

    model = Qwen3ASRModel.from_pretrained(
        a.model, dtype=torch.bfloat16 if a.device == "cuda" else torch.float32,
        device_map="cuda:0" if a.device == "cuda" else "cpu",
        max_inference_batch_size=-1, max_new_tokens=256)  # batching is done below
    t0 = time.monotonic()
    # Batches of pieces; on CUDA OOM (a long context costs memory, and the GPU
    # may be shared) halve the batch and retry, down to one piece at a time.
    results, i, batch = [], 0, 16
    while i < len(cuts):
        group = cuts[i:i + batch]
        try:
            results += model.transcribe(audio=[(audio[s:e], SR) for s, e in group],
                                        context=context, language=LANGS.get(a.lang))
            i += len(group)
        except torch.OutOfMemoryError:
            if batch == 1:
                raise
            torch.cuda.empty_cache()
            batch //= 2
            print(f"qwen3: CUDA out of memory, batch -> {batch}", file=sys.stderr)
    segs = [{"start": round(s / SR, 3), "end": round(e / SR, 3), "text": r.text.strip()}
            for (s, e), r in zip(cuts, results) if r.text.strip()]
    Path(a.out).write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    print(f"qwen3: {len(segs)} segments in {time.monotonic() - t0:.1f}s ({a.model}, {a.device})",
          file=sys.stderr)


if __name__ == "__main__":
    main()
