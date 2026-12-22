"""SQLite state for jarvis-server: the job queue and where each session came from.

Step status (transcribed? labeled? summarized?) is NOT stored here: it is
derived from the session files on every read (see `pipeline.session_status`),
so it can never drift from what is on disk.

One `Store` per server process; one connection guarded by a lock (HTTP
threads + the worker thread share it). Job subprocesses never open the DB.
"""

from __future__ import annotations

import datetime as _dt
import json
import sqlite3
import threading
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

J_QUEUED, J_RUNNING, J_DONE, J_FAILED, J_CANCELLED = (
    "queued", "running", "done", "failed", "cancelled",
)
ACTIVE = (J_QUEUED, J_RUNNING)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id           TEXT PRIMARY KEY,
    origin       TEXT NOT NULL DEFAULT '',
    received_at  TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS jobs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id       TEXT NOT NULL,
    action           TEXT NOT NULL,
    priority         INTEGER NOT NULL DEFAULT 0,
    state            TEXT NOT NULL,
    requested_by     TEXT NOT NULL DEFAULT 'auto',
    attempt          INTEGER NOT NULL DEFAULT 1,
    args_json        TEXT NOT NULL DEFAULT '{}',
    created_at       TEXT NOT NULL,
    started_at       TEXT NOT NULL DEFAULT '',
    finished_at      TEXT NOT NULL DEFAULT '',
    pid              INTEGER,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    error            TEXT NOT NULL DEFAULT '',
    result_json      TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS jobs_pick ON jobs(state, priority DESC, id);
CREATE INDEX IF NOT EXISTS jobs_session ON jobs(session_id, id);
-- At most one active job per (session, action): a double click is a no-op.
CREATE UNIQUE INDEX IF NOT EXISTS jobs_one_active
    ON jobs(session_id, action) WHERE state IN ('queued', 'running');
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- Tombstones: sessions the user deleted. Uploads of these ids are refused
-- (a client retry must not bring them back) and each client learns from
-- /api/sessions that it can drop its own copy.
CREATE TABLE IF NOT EXISTS deleted (
    id          TEXT PRIMARY KEY,
    origin      TEXT NOT NULL DEFAULT '',
    deleted_at  TEXT NOT NULL
);
"""


def now() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


@dataclass
class Job:
    id: int
    session_id: str
    action: str
    priority: int
    state: str
    requested_by: str
    attempt: int
    args: dict[str, Any]
    created_at: str
    started_at: str
    finished_at: str
    pid: int | None
    cancel_requested: bool
    error: str
    result: dict[str, Any]

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> Job:
        return cls(
            id=r["id"], session_id=r["session_id"], action=r["action"],
            priority=r["priority"], state=r["state"], requested_by=r["requested_by"],
            attempt=r["attempt"], args=json.loads(r["args_json"] or "{}"),
            created_at=r["created_at"], started_at=r["started_at"],
            finished_at=r["finished_at"], pid=r["pid"],
            cancel_requested=bool(r["cancel_requested"]), error=r["error"],
            result=json.loads(r["result_json"] or "{}"),
        )

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._db = sqlite3.connect(
            str(path), check_same_thread=False, isolation_level=None, timeout=30
        )
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)
        self._db.execute("INSERT OR IGNORE INTO kv(key, value) VALUES ('version', '0')")
        self._db.execute("INSERT OR IGNORE INTO kv(key, value) VALUES ('paused', '0')")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Serialized write transaction; bumps `version` so the UI refreshes."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.execute(
                    "UPDATE kv SET value = CAST(value AS INTEGER) + 1 WHERE key='version'"
                )
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def version(self) -> int:
        return int(self._q("SELECT value FROM kv WHERE key='version'")[0][0])

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---- sessions registry (origin only; everything else is on disk) ------

    def register_session(self, session_id: str, origin: str) -> None:
        with self.tx() as db:
            db.execute(
                """INSERT INTO sessions(id, origin, received_at) VALUES (?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET origin=excluded.origin,
                                                 received_at=excluded.received_at""",
                (session_id, origin, now()),
            )

    def session_origins(self) -> dict[str, dict[str, str]]:
        return {
            r["id"]: {"origin": r["origin"], "received_at": r["received_at"]}
            for r in self._q("SELECT * FROM sessions")
        }

    def session_origin(self, session_id: str) -> dict[str, str] | None:
        rows = self._q("SELECT * FROM sessions WHERE id=?", (session_id,))
        return {"origin": rows[0]["origin"], "received_at": rows[0]["received_at"]} if rows else None

    def forget_session(self, session_id: str) -> None:
        """Drop a deleted session: tombstone it, remove its registry row and
        every finished/queued job. Callers make sure nothing is running."""
        with self.tx() as db:
            row = db.execute("SELECT origin FROM sessions WHERE id=?", (session_id,)).fetchone()
            db.execute(
                "INSERT OR REPLACE INTO deleted(id, origin, deleted_at) VALUES (?, ?, ?)",
                (session_id, row[0] if row else "", now()),
            )
            db.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            db.execute("DELETE FROM jobs WHERE session_id=? AND state<>?", (session_id, J_RUNNING))

    def is_deleted(self, session_id: str) -> bool:
        return bool(self._q("SELECT 1 FROM deleted WHERE id=?", (session_id,)))

    def deleted_sessions(self, origin: str | None = None) -> list[str]:
        if origin:
            rows = self._q("SELECT id FROM deleted WHERE origin=? ORDER BY id", (origin,))
        else:
            rows = self._q("SELECT id FROM deleted ORDER BY id")
        return [r[0] for r in rows]

    # ---- jobs ---------------------------------------------------------------

    def enqueue(
        self,
        session_id: str,
        action: str,
        *,
        priority: int = 0,
        requested_by: str = "auto",
        attempt: int = 1,
        args: dict[str, Any] | None = None,
    ) -> tuple[int, bool]:
        """Queue a job. Returns (job_id, created); an identical active job is reused."""
        with self.tx() as db:
            row = db.execute(
                "SELECT id FROM jobs WHERE session_id=? AND action=? AND state IN (?, ?)",
                (session_id, action, *ACTIVE),
            ).fetchone()
            if row:
                return int(row[0]), False
            cur = db.execute(
                """INSERT INTO jobs(session_id, action, priority, state, requested_by,
                                    attempt, args_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (session_id, action, priority, J_QUEUED, requested_by, attempt,
                 json.dumps(args or {}, ensure_ascii=False), now()),
            )
            return int(cur.lastrowid), True

    def claim_next(self, skip: Collection[str] = ()) -> Job | None:
        """Take the next queued job (highest priority, then oldest).

        None when paused, empty, or a job is already running: there is a
        single worker, so GPU work and writes to shared files never overlap.
        Jobs whose action is in `skip` stay queued (the worker skips GPU
        jobs while another program holds the VRAM).
        """
        with self.tx() as db:
            if db.execute("SELECT value FROM kv WHERE key='paused'").fetchone()[0] == "1":
                return None
            if db.execute("SELECT 1 FROM jobs WHERE state=?", (J_RUNNING,)).fetchone():
                return None
            skip = sorted(skip)
            row = db.execute(
                "SELECT id FROM jobs WHERE state=? AND action NOT IN "
                f"({','.join('?' * len(skip))}) ORDER BY priority DESC, id LIMIT 1",
                (J_QUEUED, *skip),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE jobs SET state=?, started_at=? WHERE id=?", (J_RUNNING, now(), row[0])
            )
        return self.get_job(int(row[0]))

    def set_job_pid(self, job_id: int, pid: int | None) -> None:
        with self.tx() as db:
            db.execute("UPDATE jobs SET pid=? WHERE id=?", (pid, job_id))

    def finish_job(
        self, job_id: int, state: str, *, error: str = "", result: dict[str, Any] | None = None
    ) -> None:
        with self.tx() as db:
            db.execute(
                "UPDATE jobs SET state=?, finished_at=?, error=?, result_json=?, pid=NULL WHERE id=?",
                (state, now(), error[:2000], json.dumps(result or {}, ensure_ascii=False), job_id),
            )

    def get_job(self, job_id: int) -> Job | None:
        rows = self._q("SELECT * FROM jobs WHERE id=?", (job_id,))
        return Job.from_row(rows[0]) if rows else None

    def jobs(
        self,
        *,
        states: tuple[str, ...] | None = None,
        session_id: str | None = None,
        limit: int = 100,
    ) -> list[Job]:
        where, args = [], []
        if states:
            where.append(f"state IN ({','.join('?' * len(states))})")
            args.extend(states)
        if session_id:
            where.append("session_id=?")
            args.append(session_id)
        sql = "SELECT * FROM jobs" + (" WHERE " + " AND ".join(where) if where else "")
        if states and set(states) <= {J_QUEUED}:
            sql += " ORDER BY priority DESC, id"
        else:
            sql += " ORDER BY id DESC"
        sql += " LIMIT ?"
        args.append(limit)
        return [Job.from_row(r) for r in self._q(sql, tuple(args))]

    def active_jobs_by_session(self) -> dict[str, list[Job]]:
        out: dict[str, list[Job]] = {}
        for j in self.jobs(states=ACTIVE, limit=1000):
            out.setdefault(j.session_id, []).append(j)
        return out

    def last_job(self, session_id: str, action: str) -> Job | None:
        rows = self._q(
            "SELECT * FROM jobs WHERE session_id=? AND action=? ORDER BY id DESC LIMIT 1",
            (session_id, action),
        )
        return Job.from_row(rows[0]) if rows else None

    def request_cancel(self, job_id: int) -> Job | None:
        """Cancel a queued job now; flag a running one so the worker stops it."""
        with self.tx() as db:
            row = db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                return None
            if row[0] == J_QUEUED:
                db.execute(
                    "UPDATE jobs SET state=?, finished_at=?, error='cancelled' WHERE id=?",
                    (J_CANCELLED, now(), job_id),
                )
            elif row[0] == J_RUNNING:
                db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (job_id,))
        return self.get_job(job_id)

    def cancel_requested(self, job_id: int) -> bool:
        rows = self._q("SELECT cancel_requested FROM jobs WHERE id=?", (job_id,))
        return bool(rows and rows[0][0])

    def move_job(self, job_id: int, delta: int) -> None:
        with self.tx() as db:
            db.execute(
                "UPDATE jobs SET priority = priority + ? WHERE id=? AND state=?",
                (delta, job_id, J_QUEUED),
            )

    def set_paused(self, paused: bool) -> None:
        with self.tx() as db:
            db.execute("UPDATE kv SET value=? WHERE key='paused'", ("1" if paused else "0",))

    def is_paused(self) -> bool:
        return self._q("SELECT value FROM kv WHERE key='paused'")[0][0] == "1"

    def recover_running(self) -> list[int]:
        """On startup: jobs left `running` by a crash/reboot go back to the queue."""
        with self.tx() as db:
            ids = [int(r[0]) for r in db.execute(
                "SELECT id FROM jobs WHERE state=?", (J_RUNNING,)
            ).fetchall()]
            db.execute(
                "UPDATE jobs SET state=?, pid=NULL, cancel_requested=0, started_at='' WHERE state=?",
                (J_QUEUED, J_RUNNING),
            )
        return ids
