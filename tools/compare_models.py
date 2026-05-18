"""Compara la transcripción del MISMO audio con distintos tamaños de Whisper.

Útil para decidir qué modelo usar para la pasada LIVE cuando se planea
hacer un re-pass con WhisperX al cierre (donde la calidad se recupera
con `large-v3`). La pregunta clave es: ¿cuán inferior es `medium` o
`small` para que sea aceptable como pasada provisoria que el usuario ve
en pantalla?

Uso (correr en el venv principal de Jarvis, que ya tiene faster-whisper):

    .venv/bin/python tools/compare_models.py \\
        --audio ~/Jarvis_Logs/sessions/session_<id>.others.wav \\
        --lang en \\
        --models large-v3 medium small \\
        --device cuda

Salida:
    - Tiempo de carga + transcripción por cada modelo (real-time factor).
    - Cantidad de segmentos.
    - Diff word-count y Jaccard entre transcripciones (proxy de similitud).
    - Las primeras 5 líneas de cada transcripción para inspección manual.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

# CRÍTICO: configurar LD_LIBRARY_PATH para CUDA ANTES de importar faster-whisper.
# Sin esto, CTranslate2 falla con "Library libcublas.so.12 is not found" en venvs
# donde nvidia-cublas-cu12 / nvidia-cudnn-cu12 están instalados via pip.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jarvis.config import setup_cuda_libs  # noqa: E402

_cuda_paths = setup_cuda_libs()
if _cuda_paths:
    print(f"🔧 CUDA libs añadidas a LD_LIBRARY_PATH ({len(_cuda_paths)} paths).", flush=True)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--audio", type=Path, required=True)
    p.add_argument("--lang", default="en")
    p.add_argument(
        "--models", nargs="+", default=["large-v3", "medium", "small"],
        help="Lista de modelos a comparar (default: large-v3 medium small).",
    )
    p.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    p.add_argument(
        "--compute-type", default="auto",
        help="Default: float16 en cuda, int8 en cpu.",
    )
    p.add_argument(
        "--head", type=int, default=8,
        help="Cuántas líneas iniciales mostrar por transcripción (default 8).",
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

    # Liberar antes del próximo modelo.
    del model
    try:
        import gc; gc.collect()
        import torch  # type: ignore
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
        raise SystemExit(f"❌ No existe el audio: {args.audio}")

    compute_type = args.compute_type
    if compute_type == "auto":
        compute_type = "float16" if args.device == "cuda" else "int8"

    print(f"Audio:   {args.audio.name}")
    print(f"Device:  {args.device} ({compute_type})")
    print(f"Models:  {' vs '.join(args.models)}")
    print("=" * 70)

    results: dict[str, dict] = {}
    for m in args.models:
        print(f"\n[{m}] transcribiendo...", flush=True)
        r = transcribe(args.audio, m, args.lang, args.device, compute_type)
        results[m] = r
        rtf = r["duration_s"] / r["trans_s"] if r["trans_s"] > 0 else 0
        print(f"   load:      {r['load_s']:.1f} s")
        print(f"   transcribe:{r['trans_s']:.1f} s  ({rtf:.1f}× realtime)")
        print(f"   segments:  {len(r['segments'])}")
        full = " ".join(s["text"] for s in r["segments"])
        print(f"   words:     {len(full.split())}")

    print("\n" + "=" * 70)
    print("CONTRASTE DE CALIDAD vs baseline (primer modelo de --models)")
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
        print(f"   Jaccard vocab:  {jaccard:.3f}   (1.0 = vocab idéntico, 0 = ninguna palabra común)")

    print("\n" + "=" * 70)
    print(f"PRIMERAS {args.head} LÍNEAS POR MODELO (inspección manual de calidad)")
    print("=" * 70)
    for m, r in results.items():
        print(f"\n--- [{m}] ---")
        for s in r["segments"][: args.head]:
            print(f"  [{s['start']:6.1f}-{s['end']:6.1f}] {s['text']}")


if __name__ == "__main__":
    main()
