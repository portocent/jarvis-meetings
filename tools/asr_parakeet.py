"""Transcribe a WAV with Parakeet TDT 0.6B v3 into WhisperX-style segments.

Optional ASR (`[diarize.whisperx] asr = "parakeet"`; the default is Whisper).
Only the text comes from here: `run_whisperx.py` then aligns it with wav2vec2
and diarizes with pyannote, so every word keeps its own speaker. On AMI:
WER 20.3% vs 23.2% for Whisper large-v3-turbo, all of it small words Whisper
leaves out; on content words they tie (docs/adr/PLAN-mejoras-anarlog.md).

Runs in its own venv, because onnxruntime-gpu clashes with the CPU
onnxruntime that faster-whisper needs. Not in the server image (it is not the
default); to use it, create ~/.local/share/jarvis/parakeet-venv:
  uv venv --python 3.13 DIR && uv pip install --python DIR/bin/python \\
      "onnx-asr[gpu,hub]==0.13.0" "onnxruntime-gpu==1.23.2"

Usage: python tools/asr_parakeet.py IN.wav OUT.json [--device cuda|cpu]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO = "istupakov/parakeet-tdt-0.6b-v3-onnx"
MODEL_DIR = Path.home() / ".cache/jarvis/models/parakeet-tdt-0.6b-v3-onnx"
FILES = ["config.json", "vocab.txt", "nemo128.onnx", "encoder-model.onnx",  # fp32, as benched
         "encoder-model.onnx.data", "decoder_joint-model.onnx"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("wav")
    ap.add_argument("out")
    ap.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    a = ap.parse_args()

    import onnx_asr

    providers = (["CUDAExecutionProvider"] if a.device == "cuda" else []) + ["CPUExecutionProvider"]
    # A plain folder, not the HF cache: onnxruntime >= 1.32 refuses external
    # weights that resolve outside the model folder (the cache's blob symlinks).
    # Downloaded once; later runs never touch the network.
    if not all((MODEL_DIR / f).exists() for f in FILES):  # also resumes a cut download
        from huggingface_hub import snapshot_download

        snapshot_download(REPO, local_dir=MODEL_DIR, allow_patterns=FILES)
    model = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", path=MODEL_DIR, providers=providers)
    vad = onnx_asr.load_vad("silero", providers=providers)
    t0 = time.monotonic()
    # 20 s pieces cut at pauses: enough context, bounded memory.
    segs = [
        {"start": round(float(r.start), 3), "end": round(float(r.end), 3), "text": r.text.strip()}
        for r in model.with_vad(vad, max_speech_duration_s=20).recognize(a.wav)
        if r.text.strip()
    ]
    Path(a.out).write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    # The provider that really ran: onnxruntime drops to CPU quietly when a CUDA lib is missing.
    try:
        used = {s.get_providers()[0] for s in vars(model.asr).values() if hasattr(s, "get_providers")}
    except Exception:  # noqa: BLE001  (onnx-asr internals)
        used = {"unknown"}
    print(f"parakeet: {len(segs)} segments in {time.monotonic() - t0:.1f}s ({', '.join(sorted(used))})",
          file=sys.stderr)


if __name__ == "__main__":
    main()
