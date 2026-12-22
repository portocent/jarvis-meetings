"""Leave-one-session-out evaluation of the voice fingerprint store.

For each labeled session we rebuild the centroids from every OTHER session
and check whether the held-out session's speakers are recognized. This
measures GENERALIZATION (recognizing a voice in a session that did not
contribute to its centroid), which is exactly what auto-matching does live.

What to look at:
  - Top-1 accuracy: is the closest enrolled person the right one?
  - Auto-write band (cos >= threshold): how often the high-confidence path
    fires, and its precision — this is what gets auto-written to
    `<id>.speakers.toml`, so you want precision ~100%.

Hugging Face / network: this reuses `jarvis.voiceid.VoiceEmbedder`, which
honors the SAME monthly online-check policy as the diarization models
(`[diarize.voiceid].update_check_days`, default 30). Within that window the
embedding model loads from the local cache with HF_HUB_OFFLINE=1 (no
outbound HTTP) — so this tool does NOT phone home on every run.

Run:  ./.venv/bin/python tools/eval_voiceid_loo.py
"""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from jarvis.config import Config
from jarvis.configfile import apply_config_data, load_config_file
from jarvis.people import load_people, resolve_canonical
from jarvis.storage import _SESSION_ID_RE, _load_speakers_mapping, resolve_session_dir
from jarvis.voiceid import VoiceEmbedder, cosine, embed_session, normalize


def main() -> None:
    cfg = Config()
    data, _ = load_config_file(None)
    apply_config_data(cfg, data)
    vcfg = cfg.diarize.voiceid
    people = load_people(cfg.paths.resolve_people_file())
    root = cfg.paths.sessions_dir

    embedder = VoiceEmbedder(vcfg)

    # Phase 1: embed every labeled session ONCE → list of (session, canonical, vec)
    samples: list[tuple[str, str, np.ndarray]] = []
    sessions = sorted(
        c.name for c in root.iterdir() if c.is_dir() and _SESSION_ID_RE.match(c.name)
    )
    print("Embedding labeled sessions (one pass)...")
    for sid in sessions:
        try:
            sdir = resolve_session_dir(root, sid, must_exist=True)
        except FileNotFoundError:
            continue
        mapping = _load_speakers_mapping(sdir / f"{sid}.speakers.toml")
        if not mapping:
            continue
        embs = embed_session(sdir, sid, vcfg, embedder=embedder)
        for spk, name in mapping.items():
            if spk not in embs:
                continue
            canonical, person = resolve_canonical(name, people)
            if person is None:
                continue
            samples.append((sid, person.slug, normalize(embs[spk])))
        print(f"  · {sid}: {sum(1 for s in mapping if s in embs)} voice(s)")

    print(f"\nTotal voice samples: {len(samples)} "
          f"across {len(set(s for s, _, _ in samples))} sessions, "
          f"{len(set(c for _, c, _ in samples))} people\n")

    # Phase 2: leave-one-session-out
    top1 = 0
    total = 0
    correct_at_080 = 0
    fired_at_080 = 0
    wrong_examples: list[str] = []
    # (best_score, margin over the second-best PERSON, correct?) per sample,
    # to see whether anarlog's "unique best by a margin" rule would help.
    scored: list[tuple[float, float, bool]] = []
    for held in sorted(set(s for s, _, _ in samples)):
        # Build centroids from all OTHER sessions (running mean of unit vecs).
        acc: dict[str, np.ndarray] = defaultdict(lambda: None)
        cnt: dict[str, int] = defaultdict(int)
        for sid, slug, vec in samples:
            if sid == held:
                continue
            if acc[slug] is None:
                acc[slug] = vec.copy()
            else:
                acc[slug] = normalize(acc[slug] * cnt[slug] + vec)
            cnt[slug] += 1
        centroids = {slug: v for slug, v in acc.items() if v is not None}

        for sid, slug, vec in samples:
            if sid != held:
                continue
            if slug not in centroids:
                # This person ONLY appears in the held-out session → can't be
                # recognized by definition; skip from the accuracy denominator.
                continue
            ranked = sorted(((cosine(vec, c), cand) for cand, c in centroids.items()),
                            reverse=True)
            best_score, best_slug = ranked[0]
            second = ranked[1][0] if len(ranked) > 1 else -1.0
            total += 1
            ok = best_slug == slug
            scored.append((best_score, best_score - second, ok))
            top1 += int(ok)
            if best_score >= vcfg.threshold:
                fired_at_080 += 1
                correct_at_080 += int(ok)
            if not ok and len(wrong_examples) < 12:
                pn = people[slug].canonical if slug in people else slug
                gn = people[best_slug].canonical if best_slug in people else best_slug
                wrong_examples.append(
                    f"    {held}: real={pn:<18} predicho={gn:<18} (cos {best_score:.2f})"
                )

    if total == 0:
        print("No comparable samples (need people appearing in >1 session).")
        return

    print("=== Leave-one-session-out results ===")
    print(f"Top-1 accuracy (best match is correct): "
          f"{top1}/{total} = {100*top1/total:.1f}%")
    print(f"Auto-write band (cos >= {vcfg.threshold}): fired on "
          f"{fired_at_080}/{total} samples, of which "
          f"{correct_at_080}/{fired_at_080 or 1} correct "
          f"({100*correct_at_080/(fired_at_080 or 1):.1f}% precision)")
    print(f"\nMargin over the second-best person, inside the auto-write band "
          f"(cos >= {vcfg.threshold}):")
    print("  margin   fired   correct   wrong   precision")
    for m in (0.0, 0.02, 0.04, 0.06, 0.08, 0.10, 0.15):
        fired = [ok for b, mg, ok in scored if b >= vcfg.threshold and mg >= m]
        good = sum(fired)
        print(f"  {m:5.2f}   {len(fired):5d}   {good:7d}   {len(fired) - good:5d}   "
              f"{100 * good / (len(fired) or 1):6.1f}%")
    if wrong_examples:
        print("\nMisses (top-1 wrong):")
        print("\n".join(wrong_examples))


if __name__ == "__main__":
    main()
