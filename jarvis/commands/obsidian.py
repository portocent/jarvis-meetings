"""Obsidian vault exporter command handlers: single, all, and architecture."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

    from ..config import Config


def handle_export_obsidian(cfg: Config, args: argparse.Namespace) -> None:
    from ..export_obsidian import (
        ObsidianExportError,
        export_session_to_obsidian,
    )

    try:
        result = export_session_to_obsidian(
            cfg,
            args.export_obsidian,
            vault_override=args.vault,
            people_path=cfg.paths.resolve_people_file(),
        )
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)
    except ObsidianExportError as e:
        print(f"❌ Obsidian export: {e}")
        sys.exit(2)

    print(f"✓ Exported {result.session_id} to Obsidian vault:")
    print(f"   {result.vault_root}")
    print(f"   • meeting: {result.meeting_path}")
    if result.people_created:
        print(f"   • People notes created ({len(result.people_created)}):")
        for p in result.people_created:
            print(f"      ✨ {p.name}")
    if result.people_refreshed:
        print(
            f"   • People notes refreshed ({len(result.people_refreshed)}): "
            + ", ".join(p.name for p in result.people_refreshed)
        )
    if result.daily_created:
        for p in result.daily_created:
            print(f"   • Daily note created: ✨ {p.name}")
    if result.daily_refreshed:
        for p in result.daily_refreshed:
            print(f"   • Daily note refreshed: ↻ {p.name}")
    if result.topics_created:
        print(f"   • Topic notes created ({len(result.topics_created)}):")
        for p in result.topics_created:
            print(f"      ✨ {p.name}")
    if result.topics_refreshed:
        print(
            f"   • Topic notes refreshed ({len(result.topics_refreshed)}): "
            + ", ".join(p.name for p in result.topics_refreshed)
        )
    print(
        "   Open the vault in Obsidian to see the meeting note, "
        "participants graph, and (when you enable the plugin) action "
        "items aggregated by the Tasks plugin."
    )
    sys.exit(0)


def handle_export_obsidian_all(cfg: Config, args: argparse.Namespace) -> None:
    from ..export_obsidian import (
        ObsidianExportError,
        export_sessions_to_obsidian,
    )
    from ..storage import list_sessions

    people_path = cfg.paths.resolve_people_file()
    entries = list_sessions(
        cfg.paths.sessions_dir,
        since=args.since or "",
        until=args.until or "",
        people_path=people_path,
    )
    if args.limit and args.limit > 0:
        entries = entries[: args.limit]
    # Oldest first: each topic note keeps the synthesis of the LAST session
    # exported, which must be its newest one (list_sessions is newest first).
    session_ids = [e.session_id for e in reversed(entries)]
    if not session_ids:
        scope = []
        if args.since:
            scope.append(f"--since {args.since}")
        if args.until:
            scope.append(f"--until {args.until}")
        scope_str = (" with " + ", ".join(scope)) if scope else ""
        print(f"⚠️  No sessions to export{scope_str}.")
        sys.exit(0)

    def _progress(idx, total, sid, result, error):
        if error is not None:
            print(f"   [{idx:>3}/{total}] ✗ {sid}  ({error})")
        else:
            print(f"   [{idx:>3}/{total}] ✓ {sid}")

    print(f"📚 Exporting {len(session_ids)} session(s) to Obsidian vault...")
    try:
        batch = export_sessions_to_obsidian(
            cfg,
            session_ids,
            vault_override=args.vault,
            people_path=people_path,
            on_session=_progress,
        )
    except ObsidianExportError as e:
        print(f"❌ Obsidian export: {e}")
        sys.exit(2)

    print()
    print(
        f"✓ Batch export to {batch.vault_root}: "
        f"{batch.sessions_exported}/{batch.sessions_total} session(s) exported"
        + (f", {batch.sessions_failed} failed" if batch.sessions_failed else "")
        + "."
    )
    print(
        f"   • Meeting notes written: {batch.meetings_written}\n"
        f"   • People notes created:  {batch.people_created_total} (refreshed: {batch.people_refreshed_total})\n"
        f"   • Daily notes created:   {batch.daily_created_total} (refreshed: {batch.daily_refreshed_total})\n"
        f"   • Topic notes created:   {batch.topics_created_total} (refreshed: {batch.topics_refreshed_total})"
    )
    if batch.failures:
        print()
        print("   Failures (run individually with `--export-obsidian <id>` to debug):")
        for sid, err in batch.failures:
            print(f"      ✗ {sid}: {err}")
    sys.exit(0 if not batch.failures else 3)


def handle_export_architecture(cfg: Config, args: argparse.Namespace) -> None:
    from ..export_obsidian import (
        ObsidianExportError,
        export_architecture_to_obsidian,
    )
    from ..storage import list_sessions

    def _run_export_architecture(session_id: str) -> str:
        try:
            result = export_architecture_to_obsidian(
                cfg, session_id, vault_override=args.vault
            )
        except FileNotFoundError as e:
            print(f"❌ {session_id}: {e}")
            return "failed"
        except ObsidianExportError as e:
            print(f"❌ {session_id}: Architecture export: {e}")
            return "failed"
        if result.skipped:
            return "skipped"
        print(f"   ✓ {session_id} → {result.path}")
        return "ok"

    if args.export_architecture:
        status = _run_export_architecture(args.export_architecture)
        if status == "skipped":
            print(
                f"↷ {args.export_architecture}: no architecture content "
                f"(generate it with --architecture). Nothing written."
            )
        sys.exit(0 if status in {"ok", "skipped"} else 3)

    people_path = cfg.paths.resolve_people_file()
    entries = list_sessions(
        cfg.paths.sessions_dir,
        since=args.since or "",
        until=args.until or "",
        people_path=people_path,
    )
    if args.limit and args.limit > 0:
        entries = entries[: args.limit]
    if not entries:
        print(f"⚠️  No sessions found under {cfg.paths.sessions_dir}")
        sys.exit(0)

    print(
        f"🏛️  Exporting standalone architecture notes for {len(entries)} session(s)..."
    )
    ok_count = 0
    skipped_count = 0
    fail_count = 0
    for entry in entries:
        status = _run_export_architecture(entry.session_id)
        if status == "ok":
            ok_count += 1
        elif status == "skipped":
            skipped_count += 1
        else:
            fail_count += 1
    print(
        f"✓ Architecture export complete: {ok_count} written, "
        f"{skipped_count} skipped (no arch content), {fail_count} failed."
    )
    sys.exit(0 if fail_count == 0 else 3)
