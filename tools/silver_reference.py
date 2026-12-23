"""A "silver" reference transcript from a Gemini audio model, to score ASR on
your own meetings without transcribing anything by hand.

Each DIR holds `others.wav`, one `hyp.<system>.json` per system (run_whisperx.py
payloads) and, for AMI, the human `ref.json`. The audio is cut into ~5 min
pieces at moments when no system (and no reference) has a word, each piece is
transcribed by every --model, and every system is scored against every
reference on the same pieces. Answers are cached in DIR/silver.<model>.json.

Validate on AMI first (the DIRs from eval_bench.py prepare): a silver
reference is only worth using if its own WER against the human one is well
below the systems'.

  silver_reference.py DIR [DIR ...] --model gemini-3.5-transcribe [--model ...]
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_ami import normalize_tokens  # noqa: E402
from eval_bench import align  # noqa: E402

URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
PROMPT = ("Transcribe this meeting audio verbatim in {lang}. Write every word as spoken, "
          "including repetitions and false starts. No speaker labels, no timestamps, no notes "
          "and no descriptions of sounds. If nobody speaks, answer with nothing.")


def words_of(payload: dict) -> list[tuple[str, float]]:
    """(token, midpoint) for every word of a runner payload."""
    out = []
    for s in payload["segments"]:
        for w in s.get("words") or [{"word": s["text"], "start": s["start"], "end": s["end"]}]:
            a = w.get("start", s["start"]) if w.get("start") is not None else s["start"]
            b = w.get("end", s["end"]) if w.get("end") is not None else s["end"]
            out += [(tok, (a + b) / 2) for tok in normalize_tokens(w["word"])]
    return out


def cut_points(spans: list[tuple[float, float]], duration: float,
               every: float = 300.0, window: float = 90.0) -> list[float]:
    """Piece boundaries near every `every` s, each in the longest silence nearby."""
    merged: list[list[float]] = []
    for s, e in sorted(spans):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    gaps = [(merged[i][1], merged[i + 1][0]) for i in range(len(merged) - 1)]
    cuts, t = [0.0], every
    while t < duration - window:
        near = [g for g in gaps if abs((g[0] + g[1]) / 2 - t) <= window]
        c = (lambda g: (g[0] + g[1]) / 2)(max(near, key=lambda g: g[1] - g[0])) if near else t
        cuts.append(c)
        t = c + every
    return cuts + [duration]


def bucket(words: list[tuple[str, float]], cuts: list[float]) -> list[list[str]]:
    import bisect

    out: list[list[str]] = [[] for _ in cuts[:-1]]
    for tok, mid in sorted(words, key=lambda w: w[1]):
        out[min(max(bisect.bisect_right(cuts, mid) - 1, 0), len(out) - 1)].append(tok)
    return out


def transcribe(audio: Path, a: float, b: float, model: str, lang: str) -> str:
    mp3 = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", f"{a:.2f}", "-to", f"{b:.2f}",
                          "-i", str(audio), "-ac", "1", "-b:a", "64k", "-f", "mp3", "pipe:1"],
                         capture_output=True, check=True).stdout
    body = {"model": model, "messages": [{"role": "user", "content": [
        {"type": "text", "text": PROMPT.format(lang=lang)},
        {"type": "input_audio", "input_audio": {"data": base64.b64encode(mp3).decode(),
                                                "format": "mp3"}}]}]}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers={
        "Authorization": "Bearer " + os.environ["GEMINI_API_KEY"],
        "Content-Type": "application/json"})
    for attempt in range(10):
        try:
            r = json.load(urllib.request.urlopen(req, timeout=600))
            return r["choices"][0]["message"]["content"] or ""
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 9:
                raise
            wait = e.headers.get("Retry-After")  # the API's own pace beats a guess
            time.sleep(float(wait) if wait and wait.isdigit() else min(90, 5 * 2 ** attempt))
    return ""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("dirs", nargs="+", type=Path)
    ap.add_argument("--model", action="append", required=True)
    ap.add_argument("--lang", default="English")
    a = ap.parse_args()

    # errors[(system, reference)] and their reference word counts, summed over DIRs
    errors: dict[tuple[str, str], list[int]] = {}
    for d in a.dirs:
        hyps = {p.name[4:-5]: words_of(json.loads(p.read_text()))
                for p in sorted(d.glob("hyp.*.json"))}
        ref = []
        if (d / "ref.json").exists():
            ref = [(tok, (r["start"] + r["end"]) / 2) for r in json.loads((d / "ref.json").read_text())
                   for tok in normalize_tokens(r["text"])]
        spans = [(m - 0.15, m + 0.15) for ws in hyps.values() for _, m in ws]
        if (d / "ref.json").exists():
            spans += [(r["start"], r["end"]) for r in json.loads((d / "ref.json").read_text())]
        audio = d / "others.wav"
        duration = (audio.stat().st_size - 44) / 32000  # 16 kHz mono PCM16
        cuts = cut_points(spans, duration)
        pieces = list(zip(cuts[:-1], cuts[1:], strict=True))

        refs: dict[str, list[list[str]]] = {}
        if ref:
            refs["AMI human"] = bucket(ref, cuts)
        for model in a.model:
            cache = d / f"silver.{model}.json"
            got = json.loads(cache.read_text()) if cache.exists() else {}
            if got.get("cuts") != cuts:
                with ThreadPoolExecutor(8) as pool:
                    texts = list(pool.map(lambda p, audio=audio, model=model: transcribe(audio, p[0], p[1], model, a.lang),
                                          pieces))
                got = {"cuts": cuts, "texts": texts}
                cache.write_text(json.dumps(got, ensure_ascii=False))
            refs[f"silver {model}"] = [normalize_tokens(t) for t in got["texts"]]

        systems = {n: bucket(ws, cuts) for n, ws in hyps.items()}
        systems.update({k: v for k, v in refs.items() if k != "AMI human"})
        for rname, rpieces in refs.items():
            for sname, spieces in systems.items():
                if sname == rname:
                    continue
                e = sum(align(r, h)[0] for r, h in zip(rpieces, spieces, strict=True))
                n = sum(len(r) for r in rpieces)
                tot = errors.setdefault((sname, rname), [0, 0])
                tot[0] += e
                tot[1] += n
        print(f"{d.name}: {len(pieces)} pieces", flush=True)

    rnames = sorted({r for _, r in errors}, key=lambda r: (r != "AMI human", r))
    snames = sorted({s for s, _ in errors})
    print("\nWER of each row against each column (same pieces):")
    print(f"{'':34s}" + "".join(f"{r[:30]:>32s}" for r in rnames))
    for s in snames:
        cells = [f"{100 * errors[(s, r)][0] / max(1, errors[(s, r)][1]):.1f}%" if (s, r) in errors
                 else "-" for r in rnames]
        print(f"{s[:34]:34s}" + "".join(f"{c:>32s}" for c in cells))


if __name__ == "__main__":
    main()
