"""People catalog command handlers: list and recompute."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

    from ..config import Config


def handle_list_people(cfg: Config, args: argparse.Namespace) -> None:
    from ..people import load_people

    people_path = cfg.paths.resolve_people_file()
    people = load_people(people_path)

    if args.json:
        payload = [
            {
                "slug": p.slug,
                "canonical": p.canonical,
                "aliases": p.aliases,
                "voice_id": p.voice_id,
                "sample_count": p.sample_count,
                "first_seen": p.first_seen,
                "sessions": p.sessions,
                "role": p.role,
            }
            for p in sorted(
                people.values(),
                key=lambda x: (-int(x.sample_count or 0), x.canonical.lower()),
            )
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        sys.exit(0)

    if not people:
        print(f"(no entries in {people_path})")
        print(
            "Tip: run `./jarvis-cli --label-speakers <id>` and accept the "
            "prompt to add people to the catalog."
        )
        sys.exit(0)

    ordered = sorted(
        people.values(),
        key=lambda p: (-int(p.sample_count or 0), p.canonical.lower()),
    )
    slug_w = max(len("Slug"), max(len(p.slug) for p in ordered))
    canon_w = max(len("Canonical"), max(len(p.canonical) for p in ordered))
    canon_w = min(canon_w, 30)
    alias_w = max(
        len("Aliases"),
        max(len(", ".join(p.aliases)) for p in ordered),
    )
    alias_w = min(alias_w, 40)

    header = (
        f"{'Slug':<{slug_w}}  {'Canonical':<{canon_w}}  "
        f"{'Sessions':>8}  {'First seen':<10}  {'Voice':<5}  "
        f"{'Aliases':<{alias_w}}"
    )
    print(f"Catalog: {people_path}")
    print(header)
    print("-" * len(header))
    for p in ordered:
        canon = (
            p.canonical
            if len(p.canonical) <= canon_w
            else p.canonical[: canon_w - 1] + "…"
        )
        aliases = ", ".join(p.aliases) if p.aliases else "—"
        if len(aliases) > alias_w:
            aliases = aliases[: alias_w - 1] + "…"
        voice = "yes" if p.voice_id else "—"
        print(
            f"{p.slug:<{slug_w}}  {canon:<{canon_w}}  "
            f"{int(p.sample_count or 0):>8}  "
            f"{p.first_seen or '—':<10}  {voice:<5}  "
            f"{aliases:<{alias_w}}"
        )
    print()
    print(f"{len(ordered)} person(s) registered.")
    sys.exit(0)


def handle_recompute_people(cfg: Config) -> None:
    from ..people import (
        load_people,
        recompute_counts_from_sessions,
        save_people,
    )

    people_path = cfg.paths.resolve_people_file()
    people = load_people(people_path)
    if not people:
        print(f"(no entries in {people_path}; nothing to recompute)")
        print(
            "Tip: run `./jarvis-cli --label-speakers <id>` first to seed "
            "the catalog with at least one person."
        )
        sys.exit(0)

    before = {
        p.slug: (p.sample_count, p.first_seen, p.last_seen)
        for p in people.values()
    }
    recompute_counts_from_sessions(people, cfg.paths.sessions_dir)
    save_people(people, people_path)

    changed = 0
    for p in sorted(people.values(), key=lambda x: -int(x.sample_count or 0)):
        old_sc, old_fs, old_ls = before.get(p.slug, (0, "", ""))
        new_sc = int(p.sample_count or 0)
        if (new_sc, p.first_seen, p.last_seen) != (old_sc, old_fs, old_ls):
            changed += 1
            delta = new_sc - old_sc
            delta_str = f"{delta:+d}" if delta != 0 else " · "
            print(
                f"  {p.slug:<20} {p.canonical:<25} samples={new_sc:>4} "
                f"({delta_str})  last_seen={p.last_seen or '—'}"
            )
    print()
    print(
        f"Recomputed {len(people)} entries from "
        f"{cfg.paths.sessions_dir} — {changed} changed, "
        f"{len(people) - changed} unchanged."
    )
    print(f"Saved to {people_path}.")
    sys.exit(0)
