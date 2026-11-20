#!/usr/bin/env python3
"""List and assign meeting workstreams (`metadata.workstream` in the session JSON).

    ./tools/workstreams.py list                  # counts + sessions without one
    ./tools/workstreams.py set SESSION_ID "Ops Follow-up" [SESSION_ID ...]
    ./tools/workstreams.py reexport              # refresh every existing note

Recurring meetings inherit the workstream of the latest earlier session with
the same title, so `list` only shows what needs a decision. After `set`, run
`./jarvis-cli --export-obsidian SESSION_ID` to refresh the notes and the hub,
or `reexport` after many changes: it re-exports only sessions that already
have a note (unlike --export-obsidian-all, deleted notes stay deleted),
oldest first so each topic keeps its newest synthesis.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

try:
    import openai  # noqa: F401
except ModuleNotFoundError:
    _venv_py = Path(__file__).resolve().parent.parent / ".venv" / "bin" / "python"
    if _venv_py.exists() and sys.executable != str(_venv_py):
        os.execv(str(_venv_py), [str(_venv_py), str(Path(__file__).resolve()), *sys.argv[1:]])
    raise

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import collections  # noqa: E402
import json  # noqa: E402

from jarvis.config import Config  # noqa: E402
from jarvis.configfile import apply_config_data, load_config_file  # noqa: E402
from jarvis.export_obsidian import export_sessions_to_obsidian, resolve_paths  # noqa: E402
from jarvis.obsidian.index import _load_meeting_index, _note_stems_by_session  # noqa: E402
from jarvis.people import default_people_path  # noqa: E402
from jarvis.storage import resolve_session_dir  # noqa: E402


def set_workstream(session_json: Path, workstream: str) -> None:
    data = json.loads(session_json.read_text(encoding="utf-8"))
    data.setdefault("metadata", {})["workstream"] = workstream
    tmp = session_json.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(session_json)


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in {"list", "set", "reexport"} or (sys.argv[1] == "set" and len(sys.argv) < 4):
        print(__doc__)
        return 2
    cfg = Config()
    apply_config_data(cfg, load_config_file()[0])

    if sys.argv[1] == "reexport":
        ids = sorted(_note_stems_by_session(resolve_paths(cfg).meetings_dir))
        errors = []
        export_sessions_to_obsidian(
            cfg, ids, people_path=cfg.paths.resolve_people_file(),
            on_session=lambda i, n, s, r, e: errors.append((s, e)) if e else None,
        )
        print(f"✓ {len(ids) - len(errors)}/{len(ids)} re-exported")
        for s, e in errors:
            print(f"  ✗ {s}: {e}")
        return 1 if errors else 0

    if sys.argv[1] == "set":
        workstream = sys.argv[3]
        for sid in [sys.argv[2], *sys.argv[4:]]:
            f = resolve_session_dir(cfg.paths.sessions_dir, sid) / f"{sid}.json"
            set_workstream(f, workstream)
            print(f"✓ {sid} → {workstream}")
        return 0

    refs = _load_meeting_index(cfg.paths.sessions_dir, default_people_path(),
                               resolve_paths(cfg).meetings_dir)
    for ws, n in collections.Counter(r.workstream for r in refs if r.workstream).most_common():
        print(f"{n:4}  {ws}")
    missing = [r for r in refs if not r.workstream]
    print(f"\n{len(missing)} meeting(s) without workstream:")
    for r in sorted(missing, key=lambda r: r.session_id):
        print(f"  {r.session_id}  {r.wikilink_target}  [{', '.join(r.participants)}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
