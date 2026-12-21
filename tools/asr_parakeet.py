"""Transcribe a WAV with Parakeet TDT 0.6B v3 into WhisperX-style segments.

Phase 2.1 of docs/adr/PLAN-mejoras-anarlog.md: only the ASR step changes.
`run_whisperx.py --asr-segments OUT.json` then aligns the text with wav2vec2
and diarizes with pyannote, so every word keeps its own speaker.

Runs in its own environment (onnx-asr pins onnxruntime, not torch):
  uv run --no-project --python 3.13 --with 'onnx-asr[gpu,hub]' \\
      python -I tools/asr_parakeet.py IN.wav OUT.json
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import onnx_asr
import onnxruntime as ort


def main() -> None:
    wav, out = sys.argv[1], sys.argv[2]
    try:
        ort.preload_dlls()  # CUDA/cuDNN from pip wheels when present
    except Exception:
        pass
    providers = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    # A plain folder, not the HF cache: onnxruntime >= 1.32 refuses external
    # weights that resolve outside the model folder (the cache's blob symlinks).
    from huggingface_hub import snapshot_download

    local = Path.home() / ".cache/jarvis-bench/models/parakeet-tdt-0.6b-v3-onnx"
    snapshot_download("istupakov/parakeet-tdt-0.6b-v3-onnx", local_dir=local)
    model = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", path=local, providers=providers)
    vad = onnx_asr.load_vad("silero", providers=providers)
    t0 = time.monotonic()
    # 20 s chunks, like Whisper's 30 s windows: long enough for context, short for memory.
    segs = [
        {"start": round(float(r.start), 3), "end": round(float(r.end), 3), "text": r.text.strip()}
        for r in model.with_vad(vad, max_speech_duration_s=20).recognize(wav)
        if r.text.strip()
    ]
    with open(out, "w", encoding="utf-8") as f:
        json.dump(segs, f, ensure_ascii=False)
    print(f"parakeet: {len(segs)} segments in {time.monotonic() - t0:.1f}s "
          f"({ort.get_device()})", file=sys.stderr)


if __name__ == "__main__":
    main()
