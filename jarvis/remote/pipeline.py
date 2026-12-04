"""Pipeline rules: what each action is, what comes next, and the status of
every step — derived from the session files plus the job table, never stored.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

from ..config import Config
from .store import ACTIVE, J_DONE, J_FAILED, J_QUEUED, J_RUNNING, Job, Store

STEPS = ("receive", "transcribe", "label", "summarize", "export")

# action -> step it advances (None = maintenance action)
ACTION_STEP = {
    "transcribe": "transcribe",
    "apply_labels": "label",
    "summarize": "summarize",
    "export": "export",
    "set_title": None,
    "learn_voices": None,
    "set_workstream": None,
    "organize": None,
}
HIGH = 10  # priority for steps the user is waiting on (after labeling)

# Step status values shown in the UI.
PENDING, QUEUED, RUNNING, WAITING, DONE, SKIPPED, FAILED, STALE = (
    "pending", "queued", "running", "waiting", "done", "skipped", "failed", "stale",
)


def on_job_finished(store: Store, cfg: Config, job: Job, ok: bool, result: dict[str, Any],
                    auto_retries: int) -> None:
    """Chain the next step, or retry a failed one."""
    sid = job.session_id
    if not ok:
        if job.attempt <= auto_retries and not job.cancel_requested:
            store.enqueue(sid, job.action, priority=job.priority, requested_by="retry",
                          attempt=job.attempt + 1, args=job.args)
        return
    if job.action == "transcribe" and result.get("all_recognized"):
        store.enqueue(sid, "summarize")
    elif job.action == "apply_labels" and job.args.get("then_summarize", True):
        store.enqueue(sid, "summarize", priority=HIGH)
    elif job.action == "summarize":
        store.enqueue(sid, "export", priority=job.priority)
    elif job.action in ("set_title", "set_workstream"):
        sdir = _sdir(cfg, sid)
        if sdir and (sdir / f"{sid}.summary.md").exists():
            store.enqueue(sid, "export", priority=HIGH)


# ------------------------------------------------------------------ status


def _sdir(cfg: Config, sid: str) -> Path | None:
    from ..storage import resolve_session_dir

    try:
        return resolve_session_dir(cfg.paths.sessions_dir, sid, must_exist=True)
    except FileNotFoundError:
        return None


_cache: dict[tuple, dict[str, Any]] = {}
_cache_lock = threading.Lock()


def _mtimes(sdir: Path, sid: str) -> tuple:
    out = []
    for suffix in (".json", ".speakers.toml", ".md", ".summary.md", ".summary.hash"):
        p = sdir / f"{sid}{suffix}"
        out.append(p.stat().st_mtime_ns if p.exists() else 0)
    return tuple(out)


def file_facts(cfg: Config, sid: str) -> dict[str, Any]:
    """What the session files say (cached by file mtimes)."""
    sdir = _sdir(cfg, sid)
    if sdir is None:
        return {"exists": False}
    key = (sid, _mtimes(sdir, sid))
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    from .tasks import label_status

    facts: dict[str, Any] = {"exists": True, "dir": str(sdir)}
    meta: dict[str, Any] = {}
    jpath = sdir / f"{sid}.json"
    if jpath.exists():
        try:
            data = json.loads(jpath.read_text(encoding="utf-8"))
            meta = data.get("metadata", {}) or {}
            facts["n_segments"] = len(data.get("segments") or [])
            facts["n_bookmarks"] = len(data.get("bookmarks") or [])
        except (OSError, json.JSONDecodeError):
            facts["json_error"] = True
    facts["title"] = meta.get("meeting_title") or ""
    facts["started_at"] = meta.get("started_at") or ""
    facts["duration_s"] = meta.get("duration_s") or 0
    facts["language"] = meta.get("language") or ""
    facts["has_audio"] = any(
        (sdir / f"{sid}.{s}.{ext}").exists() for s in ("mic", "others") for ext in ("wav", "flac")
    )
    try:
        facts["label"] = label_status(cfg, sdir, sid)
    except Exception as e:  # unreadable JSON etc. — show, don't crash the panel
        facts["label"] = {"speakers": 0, "unresolved": [], "transcribed": False, "error": str(e)}
    md = sdir / f"{sid}.md"
    summary = sdir / f"{sid}.summary.md"
    hash_p = sdir / f"{sid}.summary.hash"
    facts["has_summary"] = summary.exists()
    facts["summary_mtime"] = summary.stat().st_mtime if summary.exists() else 0
    facts["summary_current"] = bool(
        summary.exists() and md.exists() and hash_p.exists()
        and hash_p.read_text(encoding="utf-8").strip()
        == hashlib.sha256(md.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
    )
    with _cache_lock:
        if len(_cache) > 2000:
            _cache.clear()
        _cache[key] = facts
    return facts


def _job_state(active: list[Job], action: str) -> str | None:
    for j in active:
        if j.action == action:
            return RUNNING if j.state == J_RUNNING else QUEUED
    return None


def session_status(cfg: Config, store: Store, sid: str,
                   active: list[Job] | None = None) -> dict[str, Any]:
    facts = file_facts(cfg, sid)
    if active is None:
        active = store.jobs(states=ACTIVE, session_id=sid)
    origin = store.session_origin(sid) or {}
    steps: dict[str, str] = {}

    steps["receive"] = DONE if facts.get("exists") else PENDING
    lab = facts.get("label") or {}
    transcribed = bool(lab.get("transcribed"))

    def last_failed(action: str, newer_than: float = 0) -> bool:
        j = store.last_job(sid, action)
        return bool(j and j.state == J_FAILED)

    steps["transcribe"] = _job_state(active, "transcribe") or (
        DONE if transcribed else FAILED if last_failed("transcribe") else PENDING
    )
    if _job_state(active, "apply_labels"):
        steps["label"] = _job_state(active, "apply_labels")
    elif not transcribed or steps["transcribe"] in (RUNNING, QUEUED):
        steps["label"] = PENDING
    elif lab.get("speakers", 0) == 0:
        steps["label"] = SKIPPED
    elif lab.get("unresolved"):
        # "Resumir sin etiquetar": a current summary means the user moved on.
        steps["label"] = SKIPPED if facts.get("summary_current") else WAITING
    else:
        steps["label"] = DONE

    if _job_state(active, "summarize"):
        steps["summarize"] = _job_state(active, "summarize")
    elif facts.get("has_summary"):
        steps["summarize"] = DONE if facts.get("summary_current") else STALE
    else:
        steps["summarize"] = FAILED if last_failed("summarize") else PENDING

    if _job_state(active, "export"):
        steps["export"] = _job_state(active, "export")
    else:
        ej = store.last_job(sid, "export")
        if ej and ej.state == J_FAILED:
            steps["export"] = FAILED
        elif ej and ej.state == J_DONE:
            # Exported before the summary changed → out of date.
            from datetime import datetime

            fin = datetime.fromisoformat(ej.finished_at).timestamp() if ej.finished_at else 0
            steps["export"] = DONE if fin >= facts.get("summary_mtime", 0) - 1 else STALE
        elif facts.get("has_summary") and cfg.export.obsidian.auto_on_summarize:
            steps["export"] = DONE  # historic session: exported by the old summarize flow
        else:
            steps["export"] = PENDING
    return {
        "id": sid,
        "title": facts.get("title", ""),
        "started_at": facts.get("started_at", ""),
        "duration_s": facts.get("duration_s", 0),
        "language": facts.get("language", ""),
        "origin": origin.get("origin", "") or "local",
        "received_at": origin.get("received_at", ""),
        "steps": steps,
        "unresolved": lab.get("unresolved", []),
        "n_speakers": lab.get("speakers", 0),
        "has_audio": facts.get("has_audio", False),
        "active": [j.as_dict() for j in active],
    }


def list_session_ids(cfg: Config, limit: int = 300) -> list[str]:
    """Session ids on disk, newest first (nested + legacy flat layouts)."""
    root = cfg.paths.sessions_dir
    ids: set[str] = set()
    if root.exists():
        for p in root.iterdir():
            name = p.name
            if p.is_dir() and name.startswith("session_"):
                ids.add(name)
            elif p.suffix == ".json" and name.startswith("session_") and name.count(".") == 1:
                ids.add(p.stem)
    return sorted(ids, reverse=True)[:limit]


TRASH_DIR = ".trash"


class SessionBusy(RuntimeError):
    """A job is running on the session; it cannot be deleted right now."""


def delete_session(cfg: Config, store: Store, sid: str) -> list[Path]:
    """Delete a session from the server; returns where its files went.

    Nothing is erased on the spot: the session folder moves to
    `<sessions_dir>/.trash/` and its archived audio to
    `<audio_archive_dir>/.trash/` (same filesystem each → atomic rename,
    recoverable by hand). The Obsidian note, if it was exported, is left
    alone. Queued jobs are dropped; a running one blocks the delete.
    """
    import datetime as _dt
    import os
    import shutil

    if store.jobs(states=(J_RUNNING,), session_id=sid, limit=1):
        raise SessionBusy(sid)
    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    moved: list[Path] = []

    def to_trash(src: Path, root: Path) -> None:
        dest = root / TRASH_DIR / f"{sid}.deleted_{stamp}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(src, dest)
        moved.append(dest)

    sdir = cfg.paths.sessions_dir / sid
    if sdir.is_dir():
        to_trash(sdir, cfg.paths.sessions_dir)
    else:
        # Legacy flat layout (pre-2026-05-19): files sit in sessions_dir.
        flat = [p for p in cfg.paths.sessions_dir.glob(f"{sid}.*") if p.is_file()]
        if flat:
            dest = cfg.paths.sessions_dir / TRASH_DIR / f"{sid}.deleted_{stamp}"
            dest.mkdir(parents=True, exist_ok=True)
            for p in flat:
                os.replace(p, dest / p.name)
            moved.append(dest)
    archive = cfg.paths.audio_archive_dir
    if archive is not None:
        month = f"{sid[8:12]}-{sid[12:14]}"
        adir = Path(archive) / month / sid
        if adir.is_dir():
            to_trash(adir, Path(archive))
    shutil.rmtree(cfg.paths.sessions_dir / ".incoming" / sid, ignore_errors=True)
    store.forget_session(sid)
    return moved


__all__ = [
    "ACTION_STEP", "HIGH", "STEPS", "SessionBusy", "delete_session", "list_session_ids",
    "on_job_finished", "session_status", "J_QUEUED",
]
