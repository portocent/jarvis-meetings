"""Transcribe a WAV with Qwen3-ASR 1.7B in ONNX (fp32) into WhisperX-style segments.

Bench only (plan 3c): it is not in the runner's EXTERNAL_ASR. Its segments go
to `run_whisperx.py --asr-segments`, which aligns and diarizes them. The ONNX
export takes no context, so names cannot be passed as with tools/asr_qwen3.py.
The int8 export is not used: its model page warns that it fails on long speech.

The fp32 weights (9.4 GB) do not fit a 12 GB GPU with a desktop on it (2.7 GB
in use here), so only the decoder (6.9 GB) runs on the GPU. The audio encoder
(1.3 GB, once per piece) and the token-embedding table (1.2 GB, one lookup per
token) run on the CPU.

Runs in its own venv: the `speech-llm` model type is only in onnx-asr's
unmerged PR #3 (onnx-asr 0.13.0 lacks it), at commit b822e4b:
  uv venv --python 3.13 ~/.local/share/jarvis/qwen3-onnx-venv
  uv pip install --python ~/.local/share/jarvis/qwen3-onnx-venv/bin/python \\
      "onnx-asr[gpu,hub] @ git+https://github.com/TigreGotico/onnx-asr@b822e4bf867a098fadfcfa038f11685490c4748f" \\
      "onnxruntime-gpu==1.23.2"
onnxruntime-gpu needs CUDA 12 libraries: put the main venv's
site-packages/nvidia/*/lib on LD_LIBRARY_PATH.

Usage: python tools/asr_qwen3_onnx.py IN.wav OUT.json [--device cuda|cpu] [--lang en]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO = "OpenVoiceOS-Model-Exports/qwen3-asr-1.7b-onnx"
REVISION = "895b989354254bda979d2ba2fc413007ac89361c"
MODEL_DIR = Path.home() / ".cache/jarvis/models/qwen3-asr-1.7b-onnx"
FILES = ["config.json", "vocab.json", "encoder.onnx", "embed_tokens.onnx",
         "decoder.onnx", "decoder.onnx_data"]
LANGS = {"en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian",
         "pt": "Portuguese"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("wav")
    ap.add_argument("out")
    ap.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    ap.add_argument("--lang", default="en")
    a = ap.parse_args()

    import onnx_asr
    import onnx_asr.models.speech_llm as speech_llm
    import onnxruntime as rt

    cpu = ["CPUExecutionProvider"]
    # The CUDA memory pool grows by powers of two: a 6.9 GB decoder would ask for 8 GB more.
    cuda = [("CUDAExecutionProvider", {"arena_extend_strategy": "kSameAsRequested"})]
    providers = (cuda if a.device == "cuda" else []) + cpu
    plain = speech_llm.create_onnx_session

    def session(model, options, **kw):
        if Path(str(model)).name in ("embed_tokens.onnx", "encoder.onnx"):
            return plain(model, {**options, "providers": cpu, "provider_options": None}, **kw)
        so = rt.SessionOptions()
        so.add_session_config_entry("session.use_device_allocator_for_initializers", "1")
        return plain(model, {**options, "sess_options": so}, **kw)

    speech_llm.create_onnx_session = session
    # A plain folder, not the HF cache: onnxruntime refuses external weights
    # (decoder.onnx_data) that resolve outside the model folder.
    if not all((MODEL_DIR / f).exists() for f in FILES):
        from huggingface_hub import snapshot_download

        snapshot_download(REPO, revision=REVISION, local_dir=MODEL_DIR, allow_patterns=FILES)
    model = onnx_asr.load_model("speech-llm", path=MODEL_DIR, providers=providers)
    vad = onnx_asr.load_vad("silero", providers=cpu)
    t0 = time.monotonic()
    segs = [
        {"start": round(float(r.start), 3), "end": round(float(r.end), 3), "text": r.text.strip()}
        for r in model.with_vad(vad, max_speech_duration_s=20).recognize(
            a.wav, language=LANGS.get(a.lang, a.lang))
        if r.text.strip()
    ]
    Path(a.out).write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    # The providers that really ran: onnxruntime drops to CPU quietly when a CUDA lib is missing.
    used = sorted({s.get_providers()[0] for s in vars(model.asr).values() if hasattr(s, "get_providers")})
    print(f"qwen3-onnx: {len(segs)} segments in {time.monotonic() - t0:.1f}s ({', '.join(used)})",
          file=sys.stderr)


if __name__ == "__main__":
    main()
