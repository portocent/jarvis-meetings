"""Compare voice-fingerprint CROP SELECTION strategies, leave-one-session-out.

The hypothesis under test: production picks fingerprint audio by *longest
segment first*, so a long 1-on-1 contributes a few atypical monologues (in
`session_20261001_100652`: 3 crops out of 300 segments, 5.5% of the speaker's
audio, 35 minutes apart) instead of a representative sample. That should be
worst exactly where the measured accuracy is worst — single remote speaker
(mean best cos 0.734, top-1 87%, auto-write 47%).

Strategies compared (all fed through the REAL `embed_speakers`, so
MIN_INTERVAL_S / MAX_INTERVALS / MAX_TOTAL_S still apply; only the ORDER of
`intervals` differs):

  longest         production: sort by -duration
  median          sort by |duration - median|
  spread          12 time buckets, longest in each
  median_spread   12 time buckets, closest-to-median in each

Leave-one-session-out, same protocol as `tools/eval_voiceid_loo.py`, bucketed
by number of remote speakers.

DECISION RULE (do not ship a strategy change unless the data says so):
the single-speaker bucket must improve on all three of mean best score, top-1
and auto-write rate, by a margin clear of the seed noise. Otherwise
`jarvis/voiceid.py` selection is left alone and the finding is documented.

Hugging Face / network: reuses `jarvis.voiceid.VoiceEmbedder`, honoring the
same monthly online-check policy as the diarization models
(`[diarize.voiceid].update_check_days`, default 30). Within that window the
model loads from local cache with HF_HUB_OFFLINE=1 — no outbound HTTP.

Run:  ./.venv/bin/python tools/eval_voiceid_selection.py
       ./.venv/bin/python tools/eval_voiceid_selection.py --strategies longest median_spread
"""
from __future__ import annotations

import argparse
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from jarvis.config import Config
from jarvis.configfile import apply_config_data, load_config_file
from jarvis.people import load_people, resolve_canonical
from jarvis.storage import _SESSION_ID_RE, _load_speakers_mapping, resolve_session_dir
from jarvis.voiceid import (
    VoiceEmbedder,
    _others_wav,
    _seg_fields,
    cosine,
    normalize,
    speaker_intervals_from_segments,
)

N_BUCKETS = 12


# ----- strategies: (speaker_id, intervals) -> ORDERED intervals -----


def sel_longest(ivs: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Production behavior: longest first (see speaker_intervals_from_segments)."""
    return sorted(ivs, key=lambda iv: -(iv[1] - iv[0]))


def sel_median(ivs: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Prefer typical-length speech: sort by distance from the median duration."""
    med = statistics.median(e - s for s, e in ivs)
    return sorted(ivs, key=lambda iv: (abs((iv[1] - iv[0]) - med), iv[0]))


def _buckets(ivs: list[tuple[float, float]]) -> list[list[tuple[float, float]]]:
    lo = min(s for s, _ in ivs)
    hi = max(e for _, e in ivs)
    span = max(hi - lo, 1e-9)
    out: list[list[tuple[float, float]]] = [[] for _ in range(N_BUCKETS)]
    for iv in ivs:
        out[min(int((iv[0] - lo) / span * N_BUCKETS), N_BUCKETS - 1)].append(iv)
    return out


def sel_spread(ivs: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """One representative per time bucket, longest within the bucket."""
    picked = [sel_longest(b)[0] for b in _buckets(ivs) if b]
    return sorted(picked, key=lambda iv: iv[0])


def sel_median_spread(ivs: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """One representative per time bucket, most typical within the bucket."""
    picked = [sel_median(b)[0] for b in _buckets(ivs) if b]
    return sorted(picked, key=lambda iv: iv[0])


STRATEGIES = {
    "longest": sel_longest,
    "median": sel_median,
    "spread": sel_spread,
    "median_spread": sel_median_spread,
}


# ----- crop embedding with a process-wide cache -----
# Strategies overlap heavily (they draw from the same segment pool), so caching
# by (wav, start, end) is what makes comparing 4 strategies affordable.

_cache: dict[tuple[str, float, float], np.ndarray] = {}


def _crop_vecs(wav: str, inference, intervals) -> list[tuple[np.ndarray, float]]:
    from pyannote.core import Segment

    out = []
    for start, end in intervals:
        key = (wav, start, end)
        v = _cache.get(key)
        if v is None:
            try:
                v = normalize(
                    np.asarray(inference.crop(wav, Segment(start, end)), dtype=np.float32)
                )
            except Exception:
                continue
            _cache[key] = v
        out.append((v, end - start))
    return out


def _centroid(embedder: VoiceEmbedder, wav: str, inference, intervals):
    """Duration-weighted mean of unit vectors — mirrors embed_speakers()."""
    if not intervals:
        return None, 0, 0.0
    total, used = 0.0, 0
    vecs: list[tuple[np.ndarray, float]] = []
    for iv in intervals:
        if iv[1] - iv[0] < embedder.MIN_INTERVAL_S:
            continue
        vecs.extend(_crop_vecs(wav, inference, [iv]))
        total += iv[1] - iv[0]
        used += 1
        if used >= embedder.MAX_INTERVALS or total >= embedder.MAX_TOTAL_S:
            break
    if not vecs:
        return None, 0, 0.0
    acc = np.zeros_like(vecs[0][0])
    for v, w in vecs:
        acc = acc + v * float(w)
    return normalize(acc), used, total


def _remote_speaker_count(segments) -> int:
    """Distinct speaker_ids among ``role == "others"`` segments."""
    ids: set[str] = set()
    for seg in segments:
        role, _start, _end, sid = _seg_fields(seg)
        if role == "others" and sid:
            ids.add(sid)
    return len(ids)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategies", nargs="+", default=list(STRATEGIES))
    ap.add_argument("--max-sessions", type=int, default=0, help="0 = all")
    args = ap.parse_args()
    names = args.strategies
    for n in names:
        if n not in STRATEGIES:
            ap.error(f"unknown strategy {n!r}; choose from {list(STRATEGIES)}")

    cfg = Config()
    data, _ = load_config_file(None)
    apply_config_data(cfg, data)
    vcfg = cfg.diarize.voiceid
    people = load_people(cfg.paths.resolve_people_file())
    root = cfg.paths.sessions_dir

    embedder = VoiceEmbedder(vcfg)

    # sessions[sid] = (wav, intervals_by_speaker, n_remote)
    sessions: dict[str, tuple[str, dict[str, list[tuple[float, float]]], int]] = {}
    truth: dict[tuple[str, str], str] = {}   # (sid, spk) -> slug
    sessions_sorted = sorted(
        c.name for c in root.iterdir() if c.is_dir() and _SESSION_ID_RE.match(c.name)
    )
    if args.max_sessions:
        sessions_sorted = sessions_sorted[-args.max_sessions:]

    print("Loading labeled sessions...")
    for sid in sessions_sorted:
        try:
            sdir = resolve_session_dir(root, sid, must_exist=True)
        except FileNotFoundError:
            continue
        mapping = _load_speakers_mapping(sdir / f"{sid}.speakers.toml")
        if not mapping:
            continue
        import json
        jp = sdir / f"{sid}.json"
        if not jp.exists():
            continue
        try:
            segs = json.loads(jp.read_text(encoding="utf-8")).get("segments", [])
        except (OSError, ValueError):
            continue
        ivs = speaker_intervals_from_segments(segs, role="others",
                                              min_seconds=vcfg.min_speaker_seconds)
        wav = _others_wav(sdir, sid)
        if not ivs or not wav.exists() or wav.stat().st_size <= 44:
            continue
        n_remote = _remote_speaker_count(segs)
        keep = {s: v for s, v in ivs.items() if s in mapping}
        if not keep:
            continue
        for spk, name in mapping.items():
            if spk not in keep:
                continue
            canonical, person = resolve_canonical(name, people)
            if person is not None:
                truth[(sid, spk)] = person.slug
        if not any((sid, s) in truth for s in keep):
            continue
        sessions[sid] = (str(wav), keep, n_remote)

    print(f"  {len(sessions)} sessions, {len(truth)} labeled remote speakers")
    if not sessions:
        print("No comparable samples (need people appearing in >1 session).")
        return

    # Phase 1: embed every sample under every strategy (crops are cached).
    # samples[strategy][(sid, spk)] = (vec, n_crops, total_s)
    samples: dict[str, dict[tuple[str, str], tuple[np.ndarray, int, float]]] = {
        n: {} for n in names
    }
    for sid in sessions_sorted:
        if sid not in sessions:
            continue
        wav, ivs, _ = sessions[sid]
        inference = embedder._load()          # noqa: SLF001 - harness reuse
        for spk, pool in ivs.items():
            for name in names:
                vec, used, total = _centroid(embedder, wav, inference, STRATEGIES[name](pool))
                if vec is not None:
                    samples[name][(sid, spk)] = (vec, used, total)
        print(f"  · {sid}", flush=True)

    print()
    for n in names:
        got = samples[n]
        crops = [c for _, c, _ in got.values()]
        if crops:
            print(f"{n:14} n={len(got):4}  crops/voice: median "
                  f"{statistics.median(crops):.0f} min {min(crops)} max {max(crops)}")
        else:
            print(f"{n:14} n=   0  (no embeddings)")

    # Phase 2: leave-one-session-out, bucketed by what the selection actually
    # depends on. Pool size is the mechanistically relevant variable: taking
    # the 12 longest of 300 segments is a 4% tail cut, of 12 is everything.
    # "solo" is the true 1-on-1 case (this voice is the only labeled remote
    # speaker in its session).
    def bucket(sid: str, spk: str) -> str:
        pool = len(sessions[sid][1][spk])
        if pool < 20:
            return "pool<20"
        return "pool20-99" if pool < 100 else "pool100+"

    def is_solo(sid: str, spk: str) -> bool:
        return len(sessions[sid][1]) == 1

    print(f"\n=== Leave-one-session-out (thresholds "
          f"suggest={vcfg.suggest_threshold} auto={vcfg.threshold}) ===")
    for n in names:
        got = samples[n]
        agg: dict[str, list[tuple[str, str, float, bool]]] = defaultdict(list)
        solo: list[tuple[str, str, float, bool]] = []
        for held in sorted({sid for sid, _ in got}):
            acc: dict[str, np.ndarray] = {}
            cnt: dict[str, int] = defaultdict(int)
            for (sid, spk), (vec, _, _) in got.items():
                if sid == held:
                    continue
                slug = truth.get((sid, spk))
                if slug is None:
                    continue
                if slug in acc:
                    acc[slug] = normalize(acc[slug] * cnt[slug] + vec)
                else:
                    acc[slug] = vec.copy()
                cnt[slug] += 1
            for (sid, spk), (vec, _, _) in got.items():
                if sid != held:
                    continue
                slug = truth.get((sid, spk))
                if slug is None or slug not in acc:
                    continue
                best_s, best_slug = -1.0, None
                for cand, c in acc.items():
                    sc = cosine(vec, c)
                    if sc > best_s:
                        best_s, best_slug = sc, cand
                row = (slug, best_slug or "", best_s, best_s >= vcfg.threshold)
                agg[bucket(sid, spk)].append(row)
                if is_solo(sid, spk):
                    solo.append(row)

        hdr = (f"   {'bucket':<11}{'n':>5}{'mean best':>11}{'top1':>9}"
               f"{'auto':>8}{'auto prec':>11}")
        print(f"\n-- {n}\n{hdr}")
        rows_out: list[tuple[str, list]] = [
            (b, agg[b]) for b in ("pool<20", "pool20-99", "pool100+") if agg.get(b)
        ]
        rows_out.append(("solo 1on1", solo))
        rows_out.append(("ALL", [r for b in agg for r in agg[b]]))
        for b, rows in rows_out:
            if not rows:
                continue
            t1 = 100 * sum(r[0] == r[1] for r in rows) / len(rows)
            fired = [r for r in rows if r[3]]
            prec = 100 * sum(r[0] == r[1] for r in fired) / len(fired) if fired else 0.0
            print(f"   {b:<11}{len(rows):>5}"
                  f"{statistics.mean(r[2] for r in rows):>11.3f}"
                  f"{t1:>8.1f}%{100*len(fired)/len(rows):>7.1f}%{prec:>10.1f}%")


if __name__ == "__main__":
    main()
