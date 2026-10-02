"""How does reference depth affect speaker matching on labeled session audio?

Motivation: `session_20261001_100652` matched Cody Hale at 0.5737 (suggest
threshold 0.70) while the same person scores ~0.88 in five other sessions.
The suspected cause is centroid noise, not policy: his store entry carries
`n_samples=3`, and 59% of the 46 identities have <=2.

Three measurements, with explicit cohort limits:

  A. STABILITY, no competition. Cosine between held-out audio and a centroid
      built from k other labeled samples. Every k uses the same held-out cohort,
      restricted to cases with at least kmax references.

  B. CLOSED-SET recognition on the labeled archive. Competitor centroids use
      all available labeled samples outside the held-out session; this is not
      the production voice store and can give competitors deeper references.
      Every k uses the same held-out cohort, and the held-out session is
      excluded from every identity.

  C. MAXIMUM-BUDGET probe. Whole crop embeddings cannot be shortened after
      inference, so each cell reports the actual seconds used under a per-session
      ceiling. Different splits may use different amounts; this is exploratory,
      not a budget-matched comparison.

Centroid math replicates `VoiceStore.enroll` exactly, including its per-step
`normalize(c*n + v)` re-normalization (`jarvis/voiceid.py:313`), which is NOT a
flat mean and IS order-dependent. Crop lists are trimmed to what
`embed_speakers` would actually use (MAX_INTERVALS and MAX_TOTAL_S), so a
number here describes the system that ships.

Sampling: full enumeration when C(n-1, k) is small, else a seeded sample
(capped). Every draw is sorted by session id before the order-dependent
centroid accumulation. The seed is printed.

Hugging Face / network: reuses `jarvis.voiceid.VoiceEmbedder`, honoring
`[diarize.voiceid].update_check_days` (default 30); within that window the
model loads from local cache with HF_HUB_OFFLINE=1.

Run:  ./.venv/bin/python tools/eval_voiceid_enrollment.py
       ./.venv/bin/python tools/eval_voiceid_enrollment.py --focus cody_hale
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import math
import random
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
from jarvis.voiceid import VoiceEmbedder, _others_wav, speaker_intervals_from_segments

BUDGETS_S = (15.0, 30.0, 60.0)
SPLITS = (1, 2, 3, 5, 8)
MAX_DRAWS = 20
# Panel C needs material to spread; identities below this contribute only
# where a split is possible.
PANEL_C_MIN_SESSIONS = 11


# ---------------------------------------------------------------------------
# Centroid math — must match VoiceStore.enroll
# ---------------------------------------------------------------------------


def running_centroid(vecs: list[np.ndarray]) -> np.ndarray | None:
    """Reproduce `VoiceStore.enroll` over `vecs`, in order.

    `enroll` does `merged = normalize(c * n + v)` on EVERY call
    (`jarvis/voiceid.py:313`). Re-normalizing each step is not the same as
    normalizing a flat sum at the end, so this must loop exactly as production
    does or every number here is fiction. Consequence: the result is
    order-dependent, which is why callers sort by session id.
    """
    c: np.ndarray | None = None
    n = 0
    for v in vecs:
        c = v.copy() if c is None else c * float(n) + v
        n += 1
        norm = float(np.linalg.norm(c))
        if norm <= 0:
            return None
        c = c / norm
    return c


def weighted_session_vector(
    crops: list[tuple[np.ndarray, float]]
) -> np.ndarray | None:
    """Duration-weighted mean of unit crop vectors, as `embed_speakers` does."""
    if not crops:
        return None
    acc = np.zeros_like(crops[0][0])
    for v, w in crops:
        acc = acc + v * float(w)
    norm = float(np.linalg.norm(acc))
    return acc / norm if norm > 0 else None


def take_budget(
    crops: list[tuple[np.ndarray, float]], budget: float
) -> tuple[np.ndarray | None, float]:
    """Duration-weighted mean of whole crops within a seconds ceiling.

    Crops are indivisible because each vector was embedded from the whole crop.
    Skip any crop that would exceed the remaining budget and return the actual
    duration used, which can be less than the requested ceiling.
    """
    if not crops or budget <= 0:
        return None, 0.0
    acc = np.zeros_like(crops[0][0])
    used = 0.0
    for v, d in crops:
        if d <= 0 or used + d > budget:
            continue
        acc = acc + v * d
        used += d
    norm = float(np.linalg.norm(acc))
    return (acc / norm, used) if norm > 0 else (None, used)


def production_crops(
    embedder: VoiceEmbedder, crops: list[tuple[np.ndarray, float]]
) -> list[tuple[np.ndarray, float]]:
    """Trim an embedded crop list to what `embed_speakers` would have used.

    Production stops at BOTH `MAX_INTERVALS` and `MAX_TOTAL_S`. Skipping this
    would fingerprint 12 crops always — a different vector from the one
    production builds, so every number would describe a system that does not
    exist.
    """
    out: list[tuple[np.ndarray, float]] = []
    total = 0.0
    for v, d in crops:
        if d < embedder.MIN_INTERVAL_S:
            continue
        out.append((v, d))
        total += d
        if len(out) >= embedder.MAX_INTERVALS or total >= embedder.MAX_TOTAL_S:
            break
    return out


_crop_cache: dict[tuple[str, float, float], np.ndarray] = {}


def embed_crops(
    wav: str, inference, intervals: list[tuple[float, float]]
) -> list[tuple[np.ndarray, float]]:
    """Unit crop vectors for `intervals`, duration-tagged, cached by interval.

    The cache is process-wide and keyed on (wav, start, end), so overlapping
    requests across identities and panels never re-embed the same audio.
    """
    from pyannote.core import Segment

    out: list[tuple[np.ndarray, float]] = []
    for start, end in intervals:
        key = (wav, start, end)
        v = _crop_cache.get(key)
        if v is None:
            try:
                arr = np.asarray(
                    inference.crop(wav, Segment(start, end)), dtype=np.float32
                )
            except Exception:
                continue
            if arr.size == 0 or not bool(np.all(np.isfinite(arr))):
                continue
            v = arr.reshape(-1)
            norm = float(np.linalg.norm(v))
            if norm <= 0:
                continue
            v = v / norm
            _crop_cache[key] = v
        out.append((v, end - start))
    return out


def subsets(pool: list, k: int, seed: int, cap: int = MAX_DRAWS) -> list[tuple]:
    """Size-k subsets of `pool`, sorted for a stable (reproducible) order.

    When C(n, k) exceeds the cap, combinations are sampled with REJECTION and
    yielded lazily. An earlier version built the full `itertools.combinations`
    list before sampling, which for a 91-session identity at k=45 tried to
    materialize ~10**26 tuples and hung the process — the count is only used to
    choose the cheap path, never to build the list.
    """
    pool = sorted(pool, key=lambda s: s.sid)
    n = len(pool)
    if n < k:
        return []
    if math.comb(n, k) <= cap:
        return list(itertools.combinations(pool, k))
    rng = random.Random(seed)
    out: list[tuple] = []
    seen: set[tuple[str, ...]] = set()
    # Rejection sampling: C(n, k) is astronomically larger than cap whenever we
    # take this branch, so duplicates are vanishingly rare and dedup is cheap.
    # Sort each draw because running_centroid is order-dependent.
    while len(out) < cap:
        combo = tuple(sorted(rng.sample(pool, k), key=lambda s: s.sid))
        key = tuple(s.sid for s in combo)
        if key not in seen:
            seen.add(key)
            out.append(combo)
    return out


# ---------------------------------------------------------------------------
# Load
# ---------------------------------------------------------------------------


class Sample:
    """One person's voice in one session, with its per-crop vectors."""

    __slots__ = ("sid", "slug", "canonical", "crops", "total_s", "vec")

    def __init__(self, sid: str, slug: str, canonical: str,
                 crops: list[tuple[np.ndarray, float]]) -> None:
        self.sid = sid
        self.slug = slug
        self.canonical = canonical
        self.crops = crops
        self.total_s = sum(d for _v, d in crops)
        self.vec = weighted_session_vector(crops)


def load_samples(cfg: Config, vcfg, people, embedder: VoiceEmbedder,
                 cache: Path | None = None) -> dict[str, list[Sample]]:
    """Embed every labeled session once, grouped per identity.

    Embedding is ~5 min of CPU, so results are cached to `cache` keyed by a
    fingerprint of the inputs (model, interval caps, and which sessions exist).
    Re-running a panel is then instant, which is what makes iterating on the
    panels practical.
    """
    import json
    import pickle

    root = cfg.paths.sessions_dir
    sessions = sorted(
        c.name for c in root.iterdir() if c.is_dir() and _SESSION_ID_RE.match(c.name)
    )
    key = {
        "model": vcfg.model,
        "max_intervals": embedder.MAX_INTERVALS,
        "max_total_s": embedder.MAX_TOTAL_S,
        "min_interval_s": embedder.MIN_INTERVAL_S,
        "min_speaker_seconds": vcfg.min_speaker_seconds,
        "sessions": sessions,
    }
    digest = hashlib.sha256(
        json.dumps(key, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    if cache is not None:
        blob = cache.parent / f"{cache.name}.{digest}.pkl"
        if blob.exists():
            try:
                with blob.open("rb") as fh:
                    print(f"Using cached embeddings: {blob.name}")
                    return pickle.load(fh)
            except Exception as e:  # a bad cache must not be fatal
                print(f"  cache unreadable ({e}); re-embedding", flush=True)

    inference = embedder._load()  # noqa: SLF001 - harness reuse
    by_person: dict[str, list[Sample]] = defaultdict(list)

    print(f"Embedding labeled sessions ({len(sessions)} total)...", flush=True)
    for n, sid in enumerate(sessions, 1):
        try:
            sdir = resolve_session_dir(root, sid, must_exist=True)
        except FileNotFoundError:
            continue
        mapping = _load_speakers_mapping(sdir / f"{sid}.speakers.toml")
        if not mapping:
            continue
        jp = sdir / f"{sid}.json"
        if not jp.exists():
            continue
        try:
            segs = json.loads(jp.read_text(encoding="utf-8")).get("segments", [])
        except (OSError, ValueError):
            continue
        ivs = speaker_intervals_from_segments(
            segs, role="others", min_seconds=vcfg.min_speaker_seconds
        )
        wav = _others_wav(sdir, sid)
        if not ivs or not wav.exists() or wav.stat().st_size <= 44:
            continue
        for spk, pool in ivs.items():
            if spk not in mapping:
                continue
            _cn, person = resolve_canonical(mapping[spk], people)
            if person is None:
                continue
            # Embed beyond the production cap so panel C can spend a larger
            # budget from one session, then trim back to production.
            raw = embed_crops(
                str(wav), inference, pool[: embedder.MAX_INTERVALS * 2]
            )
            crops = production_crops(embedder, raw)
            if crops and weighted_session_vector(crops) is not None:
                by_person[person.slug].append(
                    Sample(sid, person.slug, person.canonical, crops)
                )
        if n % 25 == 0:
            print(f"  · {n}/{len(sessions)}", flush=True)
    for v in by_person.values():
        v.sort(key=lambda s: s.sid)
    out = dict(by_person)
    if cache is not None:
        blob = cache.parent / f"{cache.name}.{digest}.pkl"
        try:
            tmp = blob.with_suffix(".tmp")
            with tmp.open("wb") as fh:
                pickle.dump(out, fh)
            tmp.replace(blob)
            print(f"Cached embeddings: {blob.name}")
        except OSError as e:
            print(f"  could not write cache: {e}", flush=True)
    return out


# ---------------------------------------------------------------------------
# Panel A — stability, no competition
# ---------------------------------------------------------------------------


def panel_a(by_person: dict[str, list[Sample]], kmax: int, seed: int) -> None:
    print("\n=== PANEL A: reference stability vs k (no competitors) ===")
    cohort = eligible_held_samples(by_person, kmax)
    print("cos between held-out audio and a centroid from k other samples")
    print(f"paired cohort: {len(cohort)} held-out samples with at least "
          f"{kmax} references available")
    print(f"   {'k':>3}{'n':>7}{'mean cos':>11}{'p10':>9}{'min':>9}{'max':>9}")
    print(f"   {'-'*3}{'-'*7}{'-'*11}{'-'*9}{'-'*9}{'-'*9}")
    for k in range(1, kmax + 1):
        cos_l: list[float] = []
        for slug, held in cohort:
            pool = [s for s in by_person[slug] if s.sid != held.sid]
            scores = []
            for combo in subsets(pool, k, seed):
                c = running_centroid(
                    [v for v in (x.vec for x in combo) if v is not None]
                )
                if c is not None and held.vec is not None:
                    scores.append(float(held.vec @ c))
            if scores:
                cos_l.append(statistics.mean(scores))
        if not cos_l:
            break
        cos_l.sort()
        print(f"   {k:>3}{len(cos_l):>7}{statistics.mean(cos_l):>11.3f}"
              f"{cos_l[len(cos_l) // 10]:>9.3f}{min(cos_l):>9.3f}{max(cos_l):>9.3f}")

    # Per-identity: how much does the reference improve from its first usable
    # size to its best? This is the number that matters for the thin
    # identities that cannot reach a large k.
    print("\n   per-identity: k=1 vs best available k (thin identities first)")
    print(f"   {'identity':<24}{'sess':>5}{'k=1':>8}{'best k':>8}{'best':>8}{'gain':>8}")
    rows = []
    for samples in by_person.values():
        if len(samples) < 2:
            continue
        firsts: list[float] = []
        bests: list[tuple[int, float]] = []
        for held in samples:
            if held.vec is None:
                continue
            pool = [s for s in samples if s.sid != held.sid]
            for combo in subsets(pool, 1, seed, cap=1):
                c = running_centroid(
                    [v for v in (x.vec for x in combo) if v is not None]
                )
                if c is not None:
                    firsts.append(float(held.vec @ c))
            # Cap the k scan: past a handful of sessions the curve has
            # flattened, and scanning all k for a 91-session identity is
            # quadratic work for no extra information.
            for k in range(1, min(len(pool), 6) + 1):
                best_here: float | None = None
                for combo in subsets(pool, k, seed, cap=6):
                    c = running_centroid(
                        [v for v in (x.vec for x in combo) if v is not None]
                    )
                    if c is None:
                        continue
                    cos = float(held.vec @ c)
                    if best_here is None or cos > best_here:
                        best_here = cos
                if best_here is not None:
                    bests.append((k, best_here))
        if not firsts or not bests:
            continue
        bk, bv = max(bests, key=lambda t: t[1])
        rows.append((samples[0].canonical, len(samples), statistics.mean(firsts),
                     bk, bv, bv - statistics.mean(firsts)))
    for name, ns, f1, bk, bv, gain in sorted(rows, key=lambda r: (r[1], -r[5]))[:20]:
        print(f"   {name:<24}{ns:>5}{f1:>8.3f}{bk:>8}{bv:>8.3f}{gain:>+8.3f}")


# ---------------------------------------------------------------------------
# Panel B — closed-set recognition in the labeled archive
# ---------------------------------------------------------------------------


def centroids_excluding_session(
    by_person: dict[str, list[Sample]], held_sid: str
) -> dict[str, np.ndarray]:
    """Build candidate centroids without any sample from `held_sid`."""
    centroids: dict[str, np.ndarray] = {}
    for slug, samples in by_person.items():
        vectors = [
            sample.vec
            for sample in sorted(samples, key=lambda item: item.sid)
            if sample.sid != held_sid and sample.vec is not None
        ]
        centroid = running_centroid(vectors)
        if centroid is not None:
            centroids[slug] = centroid
    return centroids


def eligible_held_samples(
    by_person: dict[str, list[Sample]],
    min_references: int,
    *,
    require_competitors: bool = False,
) -> list[tuple[str, Sample]]:
    """Return a fixed leave-one-session-out cohort with enough references."""
    competitor_counts = {}
    if require_competitors:
        held_sids = {sample.sid for samples in by_person.values() for sample in samples}
        competitor_counts = {
            sid: len(centroids_excluding_session(by_person, sid))
            for sid in held_sids
        }

    cohort = []
    for slug, samples in by_person.items():
        for held in samples:
            if held.vec is None:
                continue
            pool = [sample for sample in samples
                    if sample.sid != held.sid and sample.vec is not None]
            if len(pool) < min_references:
                continue
            if require_competitors and competitor_counts[held.sid] < 2:
                continue
            cohort.append((slug, held))
    return sorted(cohort, key=lambda item: (item[0], item[1].sid))


def panel_b(by_person: dict[str, list[Sample]], kmax: int, seed: int,
            auto_at: float, suggest_at: float) -> None:
    print("\n=== PANEL B: recognition in the labeled archive, subject's k varies ===")
    print(f"candidate pool: up to {len(by_person)} archive identities; "
          "those without a non-held-out reference are omitted")
    cohort = eligible_held_samples(by_person, kmax, require_competitors=True)
    print(f"n_samples; paired cohort: {len(cohort)} held-out samples with "
          f"at least {kmax} references available")
    print("the held-out session is excluded from every identity centroid; "
          "each query contributes equal weight.\n")
    print(f"   {'k':>3}{'n':>7}{'cos truth':>11}{'margin':>9}{'top1':>8}"
          f"{'suggest':>9}{'auto':>9}{'auto P':>9}{'P n':>6}")
    print(f"   {'-'*3}{'-'*7}{'-'*11}{'-'*9}{'-'*8}{'-'*9}{'-'*9}"
          f"{'-'*9}{'-'*6}")
    if not cohort:
        print("not enough held-out samples for this reference depth")
        return

    base_by_sid = {
        sid: centroids_excluding_session(by_person, sid)
        for sid in sorted({sample.sid for _slug, sample in cohort})
    }
    for k in range(1, kmax + 1):
        cos_l, mar_l, t1_l, sg_l, au_l, auto_precision_l = [], [], [], [], [], []
        for slug, held in cohort:
            base_centroids = base_by_sid[held.sid]
            pool = [sample for sample in by_person[slug]
                    if sample.sid != held.sid]
            scores = []
            for combo in subsets(pool, k, seed):
                centroid = running_centroid(
                    [sample.vec for sample in combo if sample.vec is not None]
                )
                if centroid is None or held.vec is None:
                    continue
                candidates = dict(base_centroids)
                candidates[slug] = centroid
                names = sorted(candidates)
                similarities = np.stack([candidates[name] for name in names]) @ held.vec
                order = np.argsort(-similarities)
                top = names[int(order[0])]
                best_score = float(similarities[int(order[0])])
                true_score = float(similarities[names.index(slug)])
                rival = float(similarities[int(order[0])]) if top != slug else (
                    float(similarities[int(order[1])])
                    if len(similarities) > 1 else 0.0
                )
                auto_fired = best_score >= auto_at
                suggested = suggest_at <= best_score < auto_at
                scores.append((true_score, true_score - rival, top == slug,
                               suggested, auto_fired))
            if scores:
                cos_l.append(statistics.mean(score[0] for score in scores))
                mar_l.append(statistics.mean(score[1] for score in scores))
                t1_l.append(statistics.mean(score[2] for score in scores))
                sg_l.append(statistics.mean(score[3] for score in scores))
                au_l.append(statistics.mean(score[4] for score in scores))
                auto_scores = [score for score in scores if score[4]]
                if auto_scores:
                    auto_precision_l.append(
                        statistics.mean(score[2] for score in auto_scores)
                    )
        if not cos_l:
            break
        print(f"   {k:>3}{len(cos_l):>7}{statistics.mean(cos_l):>11.3f}"
              f"{statistics.mean(mar_l):>9.3f}"
              f"{100 * statistics.mean(t1_l):>7.1f}%"
              f"{100 * statistics.mean(sg_l):>8.1f}%"
              f"{100 * statistics.mean(au_l):>8.1f}%"
              f"{100 * statistics.mean(auto_precision_l):>8.1f}%"
              f"{len(auto_precision_l):>6}")


# ---------------------------------------------------------------------------
# Panel C — maximum audio budget
# ---------------------------------------------------------------------------


def panel_c(by_person: dict[str, list[Sample]], seed: int) -> None:
    rich = sorted(slug for slug, samples in by_person.items()
                  if len(samples) >= PANEL_C_MIN_SESSIONS)
    if len(rich) < 2:
        print("\n=== PANEL C: skipped (need >=2 identities with "
              f"{PANEL_C_MIN_SESSIONS}+ sessions) ===")
        return
    print("\n=== PANEL C: maximum audio budget, spread across sessions ===")
    print(f"{len(rich)} identities with >={PANEL_C_MIN_SESSIONS} sessions; "
          "the budget is an upper bound; whole crops may use less")
    print("cells: mean cosine / mean reference seconds used / sample count\n")
    cells_hdr = "".join(f"{f'{n} sess':>22}" for n in SPLITS)
    print(f"   {'budget':>8}{cells_hdr}{'best':>10}")
    print(f"   {'-'*8}{'-' * (22 * len(SPLITS))}{'-'*10}")

    held_sids = sorted({sample.sid for slug in rich for sample in by_person[slug]})
    for budget in BUDGETS_S:
        row: dict[int, list[float]] = defaultdict(list)
        used_s: dict[int, list[float]] = defaultdict(list)
        for held_sid in held_sids:
            queries = [(slug, sample.vec) for slug in rich
                       for sample in by_person[slug]
                       if sample.sid == held_sid and sample.vec is not None]
            if not queries:
                continue
            for n_split in SPLITS:
                per_session_budget = budget / n_split
                base: dict[str, np.ndarray] = {}
                for slug in rich:
                    pool = [sample for sample in by_person[slug]
                            if sample.sid != held_sid]
                    reference_centroids = []
                    for combo in subsets(pool, n_split, seed, cap=4):
                        vectors = [take_budget(sample.crops, per_session_budget)[0]
                                   for sample in combo]
                        centroid = running_centroid(
                            [vector for vector in vectors if vector is not None]
                        )
                        if centroid is not None:
                            reference_centroids.append(centroid)
                    centroid = running_centroid(reference_centroids)
                    if centroid is not None:
                        base[slug] = centroid
                if len(base) < 2:
                    continue
                for truth, query in queries:
                    pool = [sample for sample in by_person[truth]
                            if sample.sid != held_sid]
                    for combo in subsets(pool, n_split, seed, cap=4):
                        budgeted = [take_budget(sample.crops, per_session_budget)
                                    for sample in combo]
                        vectors = [vector for vector, _seconds in budgeted
                                   if vector is not None]
                        centroid = running_centroid(vectors)
                        if centroid is None:
                            continue
                        row[n_split].append(float(query @ centroid))
                        used_s[n_split].append(
                            sum(seconds for vector, seconds in budgeted
                                if vector is not None)
                        )
        if not row:
            continue
        cells = "".join(
            (f"{statistics.mean(row[n]):.3f}/"
             f"{statistics.mean(used_s[n]):.0f}s n={len(row[n])}").rjust(22)
            if row.get(n) else f"{'-':>22}"
            for n in SPLITS
        )
        best = max(SPLITS, key=lambda n: statistics.mean(row[n])
                   if row.get(n) else -1)
        best_cell = f"{f'{best} sess':>10}" if row.get(best) else f"{'-':>10}"
        print(f"   {budget:>7.0f}s{cells}{best_cell}")


# ---------------------------------------------------------------------------
# Focus identity
# ---------------------------------------------------------------------------


def focus(by_person: dict[str, list[Sample]], slug: str, auto_at: float,
          suggest_at: float) -> None:
    samples = by_person.get(slug, [])
    if not samples:
        print(f"\n(no samples for {slug!r})")
        return
    print(f"\n=== {samples[0].canonical} ({slug}) — {len(samples)} samples ===")
    print(f"   {'session':<18}{'crops':>6}{'audio s':>9}{'verdict vs self':>17}")
    for sample in samples:
        pool = [item for item in samples if item.sid != sample.sid]
        centroid = running_centroid(
            [item.vec for item in pool if item.vec is not None]
        )
        score = (
            float(sample.vec @ centroid)
            if centroid is not None and sample.vec is not None else 0.0
        )
        verdict = "auto" if score >= auto_at else (
            "suggest" if score >= suggest_at else "MISS"
        )
        print(f"   {sample.sid:<18}{len(sample.crops):>6}{sample.total_s:>9.1f}"
              f"{f'{score:.3f} {verdict}':>17}")
    print(f"   (verdict = cosine to the centroid of all other samples; no competitors)")
    if len(samples) < 2:
        return
    print("\n   stability vs k (leave-one-session-out, no competitors):")
    print(f"   {'k':>3}{'mean cos':>12}{'min':>9}{'n':>6}")
    for k in range(1, len(samples)):
        scores = []
        for held in samples:
            if held.vec is None:
                continue
            pool = [sample for sample in samples if sample.sid != held.sid]
            for combo in subsets(pool, k, 0, cap=12):
                centroid = running_centroid(
                    [sample.vec for sample in combo if sample.vec is not None]
                )
                if centroid is not None:
                    scores.append(float(held.vec @ centroid))
        if scores:
            print(f"   {k:>3}{statistics.mean(scores):>12.3f}"
                  f"{min(scores):>9.3f}{len(scores):>6}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--kmax", type=int, default=6)
    parser.add_argument("--focus", default="", help="slug for a per-identity readout")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--panels", nargs="+", default=["a", "b", "c"])
    parser.add_argument("--cache", default="", help="path prefix for the embedding cache")
    args = parser.parse_args()
    print(f"seed={args.seed} (sampling is seeded; reruns reproduce these numbers)")

    cfg = Config()
    data, _ = load_config_file(None)
    apply_config_data(cfg, data)
    vcfg = cfg.diarize.voiceid
    people = load_people(cfg.paths.resolve_people_file())
    embedder = VoiceEmbedder(vcfg)
    by_person = load_samples(
        cfg, vcfg, people, embedder,
        cache=Path(args.cache) if args.cache else None,
    )
    by_person = {slug: samples for slug, samples in by_person.items() if samples}
    counts = [len(samples) for samples in by_person.values()]
    print(f"\n{sum(counts)} voice samples, {len(counts)} identities, "
          f"{len({sample.sid for samples in by_person.values() for sample in samples})} sessions")
    if counts:
        print(f"samples per identity: max {max(counts)}, "
              f"median {statistics.median(counts):.1f}, "
              f"{sum(count <= 2 for count in counts)} of {len(counts)} have <=2")

    if args.focus:
        focus(by_person, args.focus, vcfg.threshold, vcfg.suggest_threshold)
        return
    panels = set(args.panels)
    if "a" in panels:
        panel_a(by_person, args.kmax, args.seed)
    if "b" in panels:
        panel_b(by_person, args.kmax, args.seed, vcfg.threshold,
                vcfg.suggest_threshold)
    if "c" in panels:
        panel_c(by_person, args.seed)


if __name__ == "__main__":
    raise SystemExit(main())
