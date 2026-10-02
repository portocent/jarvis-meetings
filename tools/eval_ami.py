"""WER on AMI — the one corpus here with real reference transcripts.

Why this exists: every other number Jarvis produces is a proxy. Voice
matching accuracy, name variants, unattributed speech — all indirect. None
of them can say whether a transcript is *good*. This runs the actual engine
over audio whose transcript a human wrote, which is the only way to get an
absolute error rate.

AMI (the Augmented Multiparty Interaction corpus, University of Edinburgh,
CC BY 4.0) is the corpus the Open ASR Leaderboard itself uses for meeting
speech, and it is close to what Jarvis records: headset microphones, real
multi-party meetings, overlap, disfluency. The leaderboard reports Whisper
large-v3 at **13.63% WER** on AMI-IHM, so there is a published figure to
check this script against — if the two disagree wildly, the measurement is
wrong, not the model.

The audio is NOT stored in the repo: `tools/` downloads one test shard on
first run (~240 MB, cached under `~/.cache/huggingface/`) and writes the
extracted clips to a temp dir.

Usage:

    .venv/bin/python tools/eval_ami.py                    # ~1.8 h of audio
    .venv/bin/python tools/eval_ami.py --limit 500        # quick pass
    .venv/bin/python tools/eval_ami.py --model medium      # compare sizes
    .venv/bin/python tools/eval_ami.py --cross-check      # verify our WER

Note on normalization: the leaderboard removes punctuation, casing,
numbers and filler words before scoring; this script scores raw words and
optionally applies `--normalize`. Absolute parity with 13.63% needs their
exact normalizer, so treat the published number as a sanity band, not a
target to match. Relative comparisons between models here are valid either
way, and that is what the tool is for.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis.config import setup_cuda_libs  # noqa: E402

_cuda_paths = setup_cuda_libs()
if _cuda_paths:
    print(f"CUDA libs added to LD_LIBRARY_PATH ({len(_cuda_paths)} paths).", flush=True)

from eval_transcription import word_error_rate  # noqa: E402

DATASET = "edinburghcstr/ami"
SHARD = "ihm/test-00000-of-00004.parquet"

# Filler words the Open ASR Leaderboard strips before scoring. Kept explicit
# so a number here is reproducible rather than dependent on a hidden list.
FILLERS = {
    "uh", "um", "erm", "hmm", "mm", "mhm", "mhmm", "er", "eh", "ah", "oh",
    "mm-hmm", "mmhmm", "hm", "mm hmm",
}
# Hyphens are removed rather than spaced, so `mm-hmm` collapses to `mmhmm`
# and matches a filler. Spacing it would split into two tokens and silently
# defeat every hyphenated entry in FILLERS.
_PUNCT_RX = re.compile(r"[^\w\s']")
_NUM_RX = re.compile(r"\d+")
_HYPHEN_RX = re.compile(r"-")


def normalize_tokens(text: str, strip_fillers: bool = True) -> list[str]:
    """Lowercase, drop punctuation and numerals, optionally drop fillers."""
    t = _HYPHEN_RX.sub("", text.lower())
    t = _PUNCT_RX.sub(" ", t)
    t = _NUM_RX.sub(" ", t)
    toks = [w for w in t.split() if w]
    if strip_fillers:
        toks = [w for w in toks if w not in FILLERS]
    return toks


def _read_fixture(cache: Path, want: int | None) -> list:
    """Load clips from an already-extracted fixture. None if too small."""
    manifest = cache / "manifest.json"
    if not manifest.exists():
        return []
    data = json.loads(manifest.read_text())
    # A cached fixture must be big enough for this run, or `--limit 150` on
    # top of a full extraction would silently shrink it.
    if want is not None and len(data) < want:
        return []
    out = [(r["text"], cache / r["wav"], r) for r in data]
    return [(t, w, m) for t, w, m in out if w.exists()]


def extract(limit: int | None = None, cache: Path | None = None):
    """Pull segments out of the parquet shard. Returns [(ref, wav_path, meta)].

    Parsed through an ephemeral `uv run --with pyarrow` environment rather
    than the project venv: pyarrow is only needed to read the corpus, and
    making it a Jarvis dependency to obtain ground truth would be the wrong
    trade.
    """
    import subprocess

    cache = cache or Path(tempfile.gettempdir()) / "jarvis-ami-fixture"
    cached = _read_fixture(cache, limit)
    if cached:
        print(f"fixture: {len(cached)} clips from {cache}", flush=True)
        return cached
    if limit and _read_fixture(cache, None):
        print(f"fixture: {len(json.loads((cache / 'manifest.json').read_text()))} "
              f"clips cached (more than --limit {limit}); evaluating the first "
              f"{limit}.", flush=True)
        return _read_fixture(cache, None)[:limit]

    cache.mkdir(parents=True, exist_ok=True)
    script = """
import json, wave, sys
from pathlib import Path
import pyarrow.parquet as pq
p = sys.argv[1]; cache = Path(sys.argv[2]); limit = int(sys.argv[3])
t = pq.read_table(p, columns=["meeting_id","audio_id","text","audio","begin_time","end_time","speaker_id","microphone_id"])
d = t.to_pydict()
rows = []
for i in range(min(limit, len(d["text"]))):
    a = d["audio"][i]
    if not a or not a.get("bytes"): continue
    name = d["audio_id"][i].replace("/", "_") + ".wav"
    (cache / name).write_bytes(a["bytes"])
    rows.append({"wav": name, "text": d["text"][i], "meeting_id": d["meeting_id"][i],
                 "speaker_id": d["speaker_id"][i], "microphone_id": d["microphone_id"][i],
                 "begin_time": d["begin_time"][i], "end_time": d["end_time"][i]})
(cache / "manifest.json").write_text(json.dumps(rows))
print(json.dumps({"clips": len(rows)}))
"""
    from huggingface_hub import hf_hub_download

    print("downloading AMI test shard (one-off, ~240 MB)...", flush=True)
    shard = hf_hub_download(DATASET, SHARD, repo_type="dataset")
    proc = subprocess.run(
        [
            "uv", "run", "--quiet", "--no-project", "--with", "pyarrow",
            "python", "-c", script, shard, str(cache), str(limit or 10**9),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(proc.stderr[-2000:], file=sys.stderr)
        raise SystemExit("extraction failed (needs `uv` and network access)")
    print(proc.stdout.strip(), flush=True)
    fresh = _read_fixture(cache, None)
    if not fresh:
        raise SystemExit("extraction produced no clips")
    return fresh[:limit] if limit else fresh


def run_model(clips, model: str, device: str, compute_type: str) -> list[str]:
    from faster_whisper import WhisperModel
    from faster_whisper.audio import decode_audio

    m = WhisperModel(model, device=device, compute_type=compute_type)
    hyps: list[str] = []
    for i, (_ref, wav_path, _meta) in enumerate(clips):
        # AMI ships 32-bit float WAVs, which stdlib `wave` cannot open.
        # faster-whisper's own decoder (PyAV) already handles it and resamples.
        audio = decode_audio(str(wav_path))
        segs, _ = m.transcribe(
            audio, language="en", beam_size=5, vad_filter=False,
            condition_on_previous_text=False, temperature=[0.0, 0.2, 0.4, 0.6],
        )
        hyps.append(" ".join(s.text.strip() for s in segs))
        if (i + 1) % 250 == 0:
            print(f"  transcribed {i + 1}/{len(clips)}", flush=True)
    return hyps


def cross_check(clips, hyps, strip_fillers: bool) -> None:
    """Compare our Levenshtein WER against `jiwer`, an independent impl.

    If these two disagree the measurement is untrustworthy, so run it before
    believing any number this tool prints.
    """
    refs = [normalize_tokens(r, strip_fillers) for r, _, _ in clips]
    hs = [normalize_tokens(h, strip_fillers) for _, h in zip(clips, hyps, strict=True)]
    ours = sum(
        word_error_rate(r, h) * len(r) for r, h in zip(refs, hs, strict=True) if r
    ) / sum(len(r) for r in refs if r)
    print(f"\nour WER      : {100 * ours:.2f}%")
    try:
        import jiwer
    except ImportError:
        print(
            "jiwer not installed; run `uv run --with jiwer` to cross-check.\n"
            "Expected for AMI-IHM / Whisper large-v3: roughly 10-16% WER "
            "(the Open ASR Leaderboard reports 13.63%)."
        )
        return
    pairs = [(r, h) for r, h in zip(refs, hs, strict=True) if r]
    flat_ref = [w for r, _ in pairs for w in r]
    flat_hyp = [w for _, h in pairs for w in h]
    theirs = jiwer.wer(flat_ref, flat_hyp)
    print(f"jiwer WER    : {100 * theirs:.2f}%")
    print(f"delta        : {100 * abs(ours - theirs):.3f} points")
    if abs(ours - theirs) > 0.01:
        print("⚠️  implementations disagree — do not trust this measurement")


def _decode_audio_16k_mono(wav: Path) -> np.ndarray:
    """Decode an audio file to mono float32 at 16 kHz using PyAV directly."""
    import av

    with av.open(str(wav), mode="r") as container:
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            raise ValueError(f"No audio stream in {wav}")
        resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
        frames = []
        for frame in container.decode(stream):
            frames.extend(resampler.resample(frame))
        frames.extend(resampler.resample(None))

    if not frames:
        return np.empty(0, dtype=np.float32)
    return np.concatenate([frame.to_ndarray().reshape(-1) for frame in frames]).astype(
        np.float32, copy=False
    )


def build_longform(clips, min_duration: float = 0.0):
    """Reassemble each meeting into one continuous channel, Jarvis-style.

    The short-clip fixture measures something Jarvis never does: Whisper
    alone on a context-free fragment. A 0.5s clip whose reference is "yeah"
    comes back as "but i found some code", and because those clips hold very
    few reference words they dominate a corpus-level rate — which is why the
    per-clip median (11%) and the aggregate (21%) disagree by 10 points.

    Real use is the opposite shape: a 30-48 minute meeting, mixed into one
    channel, transcribed as long-form audio. AMI-IHM gives exactly that if
    the headset streams are mixed down, which mirrors how a meeting arrives
    on Jarvis's `others` channel: several remote voices on one stream.

    Returns [(meeting_id, np.ndarray 16 kHz mono, reference, turns)] where
    `turns` is [(start, end, speaker_id, text)] in time order, for DER.
    """
    from collections import defaultdict as dd

    by_meeting = dd(list)
    for ref, wav, meta in clips:
        if meta["end_time"] - meta["begin_time"] < min_duration:
            continue
        by_meeting[meta["meeting_id"]].append((ref, wav, meta))

    out = []
    for mid, items in sorted(by_meeting.items()):
        items.sort(key=lambda x: x[2]["begin_time"])
        span = max(m["end_time"] for _, _, m in items)
        n = int(span * 16000) + 16000
        acc = np.zeros(n, dtype=np.float64)
        tracks = dd(list)
        for ref, wav, m in items:
            tracks[m["microphone_id"]].append((ref, wav, m))
        for mic in tracks:
            track = np.zeros(n, dtype=np.float64)
            for _ref, wav, m in tracks[mic]:
                pcm = _decode_audio_16k_mono(wav)
                a = int(m["begin_time"] * 16000)
                b = min(a + len(pcm), n)
                if b > a:
                    track[a:b] += pcm[: b - a]
            # SUM the mic tracks, do not average them. Averaging divides by
            # the mic count in regions where only one person talks, so a lone
            # speaker arrives 4x too quiet and Whisper hears near-silence.
            # Summing is also the physical model of a room. Scale once at the
            # end instead of per-sample.
            acc += track
        peak = float(np.abs(acc).max()) if acc.size else 0.0
        if peak > 0:
            acc *= 0.9 / peak if peak > 0.9 else 1.0
        audio = np.clip(acc, -1.0, 1.0).astype(np.float32)
        turns = [
            (m["begin_time"], m["end_time"], m["speaker_id"], ref)
            for ref, _, m in items
        ]
        reference = " ".join(t[3] for t in turns)
        out.append((mid, audio, reference, turns))
    return out


def longform_wer(meetings, model: str, device: str, compute_type: str,
                 hotwords: str = "") -> list[dict]:
    """Transcribe each meeting as long-form and score against the reference."""
    from faster_whisper import WhisperModel

    m = WhisperModel(model, device=device, compute_type=compute_type)
    rows = []
    for mid, audio, reference, turns in meetings:
        segs, _ = m.transcribe(
            audio, language="en", beam_size=5, vad_filter=True,
            condition_on_previous_text=False, temperature=[0.0, 0.2, 0.4, 0.6],
            initial_prompt=hotwords or None,
        )
        hyp = " ".join(s.text.strip() for s in segs)
        r = normalize_tokens(reference, True)
        h = normalize_tokens(hyp, True)
        wer = word_error_rate(r, h)
        rows.append(
            {
                "meeting": mid,
                "minutes": round(len(audio) / 16000 / 60, 1),
                "speakers": len({t[2] for t in turns}),
                "turns": len(turns),
                "ref_words": len(r),
                "wer": wer,
            }
        )
    return rows


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--model", default="large-v3")
    p.add_argument("--device", default="auto")
    p.add_argument("--compute-type", default="auto")
    p.add_argument("--limit", type=int, default=0, help="max clips (0 = all)")
    p.add_argument("--cache", type=Path, default=None)
    p.add_argument("--json", type=Path)
    p.add_argument(
        "--min-duration",
        type=float,
        default=0.5,
        help="drop clips shorter than this many seconds (default 0.5). AMI "
             "segments a meeting into short fragments: 22%% are under 0.5s and "
             "3%% under 0.2s, often holding a single filler like 'HMM'. Whisper "
             "cannot read those and answers with subtitle boilerplate — "
             "'Thanks for watching!' for a 0.14s 'HMM' — so including them "
             "measures hallucination, not accuracy. Use 0 to disable and see "
             "the raw number.",
    )
    p.add_argument(
        "--normalize",
        action="store_true",
        help="strip punctuation, numerals and filler words (closer to the "
             "leaderboard's protocol, but the absolute number still will not "
             "match it exactly)",
    )
    p.add_argument(
        "--cross-check",
        action="store_true",
        help="also compute WER with jiwer and compare implementations",
    )
    p.add_argument(
        "--longform",
        action="store_true",
        help="mix the headset streams into one channel per meeting and "
             "transcribe as continuous 30-48 min audio, the shape Jarvis "
             "actually runs. This is the number worth trusting; short-clip "
             "WER mostly measures Whisper hallucinating on context-free "
             "fragments.",
    )
    p.add_argument(
        "--hotwords",
        default="",
        help="bias list for --longform (proper nouns, comma-separated)",
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    clips = extract(limit=args.limit or None, cache=args.cache)
    dropped = 0
    if args.min_duration > 0:
        before = len(clips)
        clips = [
            c
            for c in clips
            if (c[2]["end_time"] - c[2]["begin_time"]) >= args.min_duration
        ]
        dropped = before - len(clips)
    if not clips:
        print("✗ no clips left after filtering", file=sys.stderr)
        return 1
    hours = sum(m["end_time"] - m["begin_time"] for _, _, m in clips) / 3600
    by_meeting = defaultdict(int)
    for _, _, m in clips:
        by_meeting[m["meeting_id"]] += 1
    print(
        f"\n{len(clips)} clips, {hours:.2f} h, "
        f"{len(by_meeting)} meetings, "
        f"{sum(len(set(m['speaker_id'] for _, _, m in clips if m['meeting_id'] == k)) for k in by_meeting)} speakers"
        + (f"\n(dropped {dropped} clips under {args.min_duration}s)" if dropped else "")
    )

    if args.device == "auto":
        args.device = "cpu"
        try:
            import ctranslate2

            if ctranslate2.get_cuda_device_count() > 0:
                args.device = "cuda"
        except Exception:
            pass
    if args.compute_type == "auto":
        args.compute_type = "float16" if args.device == "cuda" else "int8"

    print(f"transcribing with {args.model} on {args.device}/{args.compute_type} ...", flush=True)

    if args.longform:
        print(
            "\nmixing headset streams into one channel per meeting "
            "(the shape Jarvis transcribes) ...",
            flush=True,
        )
        meetings = build_longform(clips, min_duration=0.0)
        rows = longform_wer(
            meetings, args.model, args.device, args.compute_type, args.hotwords
        )
        total_ref = sum(r["ref_words"] for r in rows)
        corpus = sum(r["wer"] * r["ref_words"] for r in rows) / total_ref
        print(f"\n{'=' * 66}")
        print(
            f"{'meeting':<12}{'min':>6}{'spk':>5}{'turns':>7}"
            f"{'ref words':>11}{'WER':>9}"
        )
        for r in rows:
            print(
                f"{r['meeting']:<12}{r['minutes']:>6.0f}{r['speakers']:>5}"
                f"{r['turns']:>7}{r['ref_words']:>11}{100 * r['wer']:>8.2f}%"
            )
        print(f"{'=' * 66}")
        print(
            f"model={args.model}  device={args.device}"
            f"{'  hotwords=on' if args.hotwords else ''}\n"
            f"CORPUS WER {100 * corpus:.2f}%   over {total_ref} reference words"
        )
        print(
            "\nFor calibration: the Open ASR Leaderboard reports 13.63% for\n"
            "Whisper large-v3 on AMI-IHM, but scored on isolated short\n"
            "segments, not continuous meetings. Expect a different number\n"
            "here — what matters is the comparison BETWEEN models."
        )
        if args.json:
            args.json.write_text(
                json.dumps(
                    {
                        "mode": "longform",
                        "model": args.model,
                        "device": args.device,
                        "hotwords": args.hotwords or None,
                        "meetings": rows,
                        "corpus_wer": corpus,
                    },
                    indent=2,
                )
            )
            print(f"\nwrote {args.json}")
        return 0

    hyps = run_model(clips, args.model, args.device, args.compute_type)

    refs = [normalize_tokens(r, args.normalize) for r, _, _ in clips]
    hts = [normalize_tokens(h, args.normalize) for _, h in zip(clips, hyps, strict=True)]
    n_ref = sum(len(r) for r in refs)
    if n_ref == 0:
        print("✗ empty references", file=sys.stderr)
        return 1
    wer = (
        sum(word_error_rate(r, h) * len(r) for r, h in zip(refs, hts, strict=True) if r) / n_ref
    )
    empty = sum(1 for h in hts if not h)
    print(
        f"\n{'=' * 60}\nmodel={args.model}  device={args.device}\n"
        f"WER {100 * wer:.2f}%   over {n_ref} reference words"
        f"   ({empty}/{len(hts)} empty hypotheses)\n{'=' * 60}"
    )
    if args.cross_check:
        cross_check(clips, hyps, args.normalize)
    if args.json:
        args.json.write_text(
            json.dumps(
                {
                    "mode": "short-clips",
                    "model": args.model,
                    "device": args.device,
                    "clips": len(clips),
                    "hours": round(hours, 3),
                    "ref_words": n_ref,
                    "wer": wer,
                    "normalized": args.normalize,
                    "empty_hypotheses": empty,
                    "min_duration": args.min_duration,
                },
                indent=2,
            )
        )
        print(f"wrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
