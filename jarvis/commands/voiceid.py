"""Voice ID fingerprint command handlers: learn, list, and forget."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

    from ..config import Config


def handle_learn_voices(cfg: Config, args: argparse.Namespace) -> None:
    from ..people import load_people, save_people
    from ..voiceid import VoiceStoreModelMismatch, learn_from_sessions

    people_path = cfg.paths.resolve_people_file()
    people = load_people(people_path)
    if not people:
        print(f"(no entries in {people_path}; nothing to learn from)")
        print(
            "Tip: label at least one session first with "
            "`./jarvis-cli --label-speakers <id>` so there are names to attach voices to."
        )
        sys.exit(0)

    print(
        f"🎙️  Learning voice fingerprints from sessions under {cfg.paths.sessions_dir}"
        + (" (rebuild)" if args.rebuild else "")
        + " ..."
    )
    try:
        store, stats = learn_from_sessions(cfg, rebuild=args.rebuild, people=people)
    except VoiceStoreModelMismatch as e:
        print(f"❌ {e}")
        sys.exit(2)
    store.save()
    save_people(people, people_path)
    print()
    print(
        f"Scanned {stats.sessions_scanned} session(s); used {stats.sessions_used}. "
        f"Enrolled {stats.people_enrolled} person(s) from {stats.embeddings_added} voice sample(s)."
    )
    skipped = (
        stats.skipped_no_mapping + stats.skipped_no_wav + stats.skipped_no_match
    )
    if skipped:
        print(
            f"Skipped: {stats.skipped_no_mapping} without a speakers.toml, "
            f"{stats.skipped_no_wav} without usable audio, "
            f"{stats.skipped_no_match} name(s) not in the catalog."
        )
    print(f"Voice store: {store.dir}")
    sys.exit(0)


def handle_list_voices(cfg: Config, args: argparse.Namespace) -> None:
    from ..people import load_people
    from ..voiceid import VoiceStore, _store_dir

    store = VoiceStore(_store_dir(cfg)).load()
    people = load_people(cfg.paths.resolve_people_file())

    if args.json:
        payload = {
            "store_dir": str(store.dir),
            "model": store.model,
            "dim": store.dim,
            "people": [
                {
                    "slug": slug,
                    "canonical": (
                        people[slug].canonical if slug in people else slug
                    ),
                    "n_samples": e.n_samples,
                    "first_enrolled": e.first_enrolled,
                    "updated": e.updated,
                }
                for slug, e in store.entries.items()
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        sys.exit(0)

    if store.is_empty():
        print(f"(no voice fingerprints in {store.dir})")
        print(
            "Tip: run `./jarvis-cli --learn-voices` to enroll from labeled sessions, "
            "or label new sessions with `--label-speakers`."
        )
        sys.exit(0)

    print(f"Voice store: {store.dir}")
    print(f"Embedding model: {store.model or '?'} (dim {store.dim or '?'})")
    ordered = sorted(store.entries.values(), key=lambda e: -e.n_samples)
    name_w = max(
        len("Person"),
        max(
            len(people[e.slug].canonical if e.slug in people else e.slug)
            for e in ordered
        ),
    )
    header = (
        f"{'Person':<{name_w}}  {'Samples':>7}  {'First':<10}  {'Updated':<10}"
    )
    print(header)
    print("-" * len(header))
    for e in ordered:
        name = people[e.slug].canonical if e.slug in people else e.slug
        print(
            f"{name:<{name_w}}  {e.n_samples:>7}  "
            f"{e.first_enrolled or '—':<10}  {e.updated or '—':<10}"
        )
    print()
    print(f"{len(ordered)} voice(s) enrolled.")
    sys.exit(0)


def handle_forget_voice(cfg: Config, target_name: str) -> None:
    from ..people import load_people, resolve_canonical, save_people
    from ..voiceid import VoiceStore, _store_dir

    store = VoiceStore(_store_dir(cfg)).load()
    people_path = cfg.paths.resolve_people_file()
    people = load_people(people_path)

    _, person = resolve_canonical(target_name, people)
    target_slug = None
    if person is not None and person.slug in store.entries:
        target_slug = person.slug
    elif target_name in store.entries:
        target_slug = target_name
    if target_slug is None:
        print(
            f"❌ No voice enrollment found for '{target_name}'. See `./jarvis-cli --list-voices`."
        )
        sys.exit(1)

    store.forget(target_slug)
    store.save()
    if target_slug in people and people[target_slug].voice_id:
        people[target_slug].voice_id = ""
        save_people(people, people_path)
    print(f"✓ Removed voice enrollment for '{target_slug}'.")
    sys.exit(0)
