"""Session management command handlers: list, migrate, set-title, re-finalize."""

from __future__ import annotations

import json
import re
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

    from ..config import Config


def handle_migrate_sessions(cfg: Config, dry_run: bool = False) -> None:
    from ..storage import migrate_session_to_nested

    sessions_root = cfg.paths.sessions_dir
    if not sessions_root.exists():
        print(f"❌ {sessions_root} does not exist; nothing to migrate.")
        sys.exit(1)

    id_re = re.compile(r"^session_\d{8}_\d{6}$")
    legacy_ids: list[str] = []
    for p in sorted(sessions_root.glob("session_*.json")):
        if not p.is_file():
            continue
        if id_re.match(p.stem):
            legacy_ids.append(p.stem)

    if not legacy_ids:
        print(f"✓ No legacy sessions in {sessions_root}.")
        print("  New sessions are already saved in sub-folders.")
        sys.exit(0)

    label = "DRY-RUN: " if dry_run else ""
    print(f"{label}Migrating {len(legacy_ids)} legacy session(s) → nested:")
    total_moved = 0
    for sid in legacy_ids:
        try:
            nested, moved = migrate_session_to_nested(
                sessions_root, sid, dry_run=dry_run
            )
        except Exception as e:  # noqa: BLE001
            print(f"   ⚠️  {sid}: {e}")
            continue
        total_moved += len(moved)
        print(f"   • {sid} → {nested.name}/ ({len(moved)} files moved)")

    print()
    if dry_run:
        print(
            f"Would move {total_moved} file(s) across {len(legacy_ids)} session(s)."
        )
        print("Re-run without `--dry-run` to actually move them.")
    else:
        print(f"✓ Done. {total_moved} file(s) moved.")
    sys.exit(0)


def print_sessions_table(
    entries: list,
    *,
    total: int,
    limit: int,
    indexed_known: bool,
) -> None:
    """Render `list_sessions()` rows as a compact ANSI-friendly table."""
    from ..storage import format_hms

    if not entries:
        print("(no sessions match the current filters)")
        return

    def _fmt_participants(names: list[str], max_show: int = 2) -> str:
        if not names:
            return "—"
        head = ", ".join(names[:max_show])
        extra = len(names) - max_show
        if extra > 0:
            return f"{head} +{extra}"
        return head

    id_w = max(len("ID"), max(len(e.session_id) for e in entries))
    title_w = max(
        len("Title"),
        max(
            len(e.meeting_title) if e.meeting_title else len("(untitled)")
            for e in entries
        ),
    )
    title_w = min(title_w, 40)

    participants_strs = [_fmt_participants(e.participants) for e in entries]
    people_w = max(len("People"), max(len(s) for s in participants_strs))
    people_w = min(people_w, 30)

    header = (
        f"{'ID':<{id_w}}  {'Started':<16}  {'Dur':>8}  "
        f"{'Spk':>3}  L S I  {'Title':<{title_w}}  {'People':<{people_w}}"
    )
    print(header)
    print("-" * len(header))

    def _check(b: bool | None) -> str:
        if b is True:
            return "✓"
        if b is False:
            return "✗"
        return "?"

    for e, ppl in zip(entries, participants_strs, strict=False):
        started = (
            e.started_at[:16].replace("T", " ")
            if e.started_at
            else (e.date or "")
        )
        dur = format_hms(e.duration_s) if e.duration_s else "—"
        title = e.meeting_title or "(untitled)"
        if len(title) > title_w:
            title = title[: title_w - 1] + "…"
        if len(ppl) > people_w:
            ppl = ppl[: people_w - 1] + "…"
        line = (
            f"{e.session_id:<{id_w}}  {started:<16}  {dur:>8}  "
            f"{e.n_speakers:>3}  {_check(e.labeled)} {_check(e.summarized)} "
            f"{_check(e.indexed)}  {title:<{title_w}}  {ppl:<{people_w}}"
        )
        print(line)

    shown = len(entries)
    untitled = sum(1 for e in entries if not e.meeting_title)
    unlabeled = sum(1 for e in entries if not e.labeled)
    unsummarized = sum(1 for e in entries if not e.summarized)
    unindexed = sum(1 for e in entries if not e.indexed)

    print()
    truncated = (
        f" of {total} total (use --all to see all)"
        if limit and total > shown
        else ""
    )
    print(f"{shown} session(s){truncated}.")
    pending_bits: list[str] = []
    if untitled:
        pending_bits.append(f"{untitled} untitled")
    if unlabeled:
        pending_bits.append(f"{unlabeled} unlabeled")
    if unsummarized:
        pending_bits.append(f"{unsummarized} unsummarized")
    if unindexed:
        pending_bits.append(f"{unindexed} unindexed")
    if pending_bits:
        print(f"Pending: {', '.join(pending_bits)}.")
    print(
        "Legend: L=labeled  S=summarized  I=indexed in RAG  "
        + ("(? = no RAG index yet)" if not indexed_known else "")
    )
    print()
    print("Tips:")
    print('  • Rename an untitled session:  ./jarvis-cli --set-title <id> --title "..."')
    print("  • Label speakers:              ./jarvis-cli --label-speakers <id>")
    print("  • Summarize (after labeling):  ./jarvis-cli --summarize <id>")
    print("  • Add unindexed to RAG:        ./jarvis-cli --reindex")


def handle_list_sessions(cfg: Config, args: argparse.Namespace) -> None:
    from ..storage import list_sessions

    indexed_ids: set[str] | None
    try:
        from ..rag import indexed_session_ids

        indexed_ids = indexed_session_ids(cfg)
    except ImportError:
        indexed_ids = None
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  Could not read RAG index ({e}); skipping I status.")
        indexed_ids = None

    people_path = cfg.paths.resolve_people_file()
    entries = list_sessions(
        cfg.paths.sessions_dir,
        indexed_ids=indexed_ids,
        since=(args.since or ""),
        until=(args.until or ""),
        people_path=people_path,
    )

    if args.unlabeled:
        entries = [e for e in entries if not e.labeled]
    if args.untitled:
        entries = [e for e in entries if not e.meeting_title]
    if args.unsummarized:
        entries = [e for e in entries if not e.summarized]
    if args.unindexed:
        entries = [e for e in entries if not e.indexed]

    if args.with_name:
        from ..people import load_people, resolve_canonical

        people_cat = load_people(people_path)
        target_canonical, _ = resolve_canonical(args.with_name.strip(), people_cat)
        target_lower = target_canonical.lower()
        entries = [
            e
            for e in entries
            if any(p.lower() == target_lower for p in e.participants)
        ]

    total = len(entries)
    limit = 0 if args.all else max(0, int(args.limit or 0))
    if limit and total > limit:
        entries = entries[:limit]

    if args.json:
        payload = [
            {
                "session_id": e.session_id,
                "session_dir": str(e.session_dir),
                "started_at": e.started_at,
                "date": e.date,
                "duration_s": round(e.duration_s, 2),
                "meeting_title": e.meeting_title,
                "language": e.language,
                "diarize_backend": e.diarize_backend,
                "source_app": e.source_app,
                "n_segments": e.n_segments,
                "n_speakers": e.n_speakers,
                "labeled": e.labeled,
                "summarized": e.summarized,
                "indexed": e.indexed,
                "has_wavs": e.has_wavs,
                "participants": e.participants,
            }
            for e in entries
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        sys.exit(0)

    print_sessions_table(
        entries, total=total, limit=limit, indexed_known=indexed_ids is not None
    )
    sys.exit(0)


def handle_re_finalize(cfg: Config, session_id: str) -> None:
    from ..storage import re_finalize_session

    try:
        outputs = re_finalize_session(
            cfg.paths.sessions_dir,
            session_id,
            people_path=cfg.paths.resolve_people_file(),
            me_name=cfg.speakers.me,
        )
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)
    print(f"📦 Session {session_id} regenerated:")
    for kind, path in outputs.items():
        print(f"   • {kind}: {path}")
    sys.exit(0)


def handle_set_title(cfg: Config, args: argparse.Namespace) -> None:
    from ..storage import re_finalize_session, resolve_session_dir

    session_id = args.set_title
    try:
        session_dir = resolve_session_dir(
            cfg.paths.sessions_dir, session_id, must_exist=True
        )
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)

    if args.title is not None:
        new_title = args.title.strip()
    else:
        if not sys.stdin.isatty():
            print(
                '❌ --set-title needs a title. Pass `--title "..."` '
                '(--title "" to clear), or run from a terminal so Jarvis can prompt you.'
            )
            sys.exit(2)
        print(f"📝 Setting title for {session_id}")
        print("   (Enter to clear an existing title, Ctrl+C to cancel)")
        try:
            new_title = input("   Title: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n(cancelled)")
            sys.exit(0)

    json_path = session_dir / f"{session_id}.json"
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"❌ Could not read {json_path}: {e}")
        sys.exit(1)

    md = data.setdefault("metadata", {})
    if not isinstance(md, dict):
        md = {}
        data["metadata"] = md
    old_title = str(md.get("meeting_title", ""))
    md["meeting_title"] = new_title

    try:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError as e:
        print(f"❌ Could not write {json_path}: {e}")
        sys.exit(1)

    try:
        outputs = re_finalize_session(
            cfg.paths.sessions_dir,
            session_id,
            people_path=cfg.paths.resolve_people_file(),
            me_name=cfg.speakers.me,
        )
    except FileNotFoundError as e:
        print(f"❌ Re-finalize: {e}")
        sys.exit(1)

    action = "cleared" if not new_title else f'set to "{new_title}"'
    print(f"✓ {session_id}: title {action}.")
    if old_title and old_title != new_title:
        print(f'  (was: "{old_title}")')
    print("  Regenerated:")
    for kind, path in outputs.items():
        print(f"   • {kind}: {path}")
    print(
        "  Hint: run `./jarvis-cli --reindex` to propagate the new title into the RAG index."
    )
    sys.exit(0)
