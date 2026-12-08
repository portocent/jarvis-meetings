"""The single worker: takes one job at a time and runs it as a subprocess.

One worker means GPU work never overlaps and the shared files (people.toml,
the voice store, the vault) have a single writer.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ..config import Config
from .pipeline import on_job_finished
from .store import J_CANCELLED, J_DONE, J_FAILED, Job, Store
from .tasks import RESULT_PREFIX

KILL_GRACE_S = 10


def _result_from_log(log: Path) -> dict:
    try:
        with open(log, "rb") as f:
            f.seek(max(0, log.stat().st_size - 8192))
            tail = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return {}
    for line in reversed(tail):
        if line.startswith(RESULT_PREFIX):
            try:
                return json.loads(line[len(RESULT_PREFIX):])
            except json.JSONDecodeError:
                return {}
    return {}


def _last_error(log: Path) -> str:
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        if line.strip():
            return line.strip()[:500]
    return ""


class Worker(threading.Thread):
    def __init__(
        self,
        store: Store,
        cfg_loader: Callable[[], Config],
        logs_dir: Path,
        *,
        auto_retries: int = 1,
        poll_s: float = 1.0,
        command: Callable[[Job], list[str]] | None = None,
        on_change: Callable[[Job], None] | None = None,
    ) -> None:
        super().__init__(name="jarvis-worker", daemon=True)
        self.store = store
        self.cfg_loader = cfg_loader
        self.logs_dir = logs_dir
        self.auto_retries = auto_retries
        self.poll_s = poll_s
        self.command = command or self.default_command
        self.on_change = on_change
        self._stop = threading.Event()
        logs_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def default_command(job: Job) -> list[str]:
        return [sys.executable, "-m", "jarvis.remote.tasks", job.action, job.session_id,
                "--args", json.dumps(job.args, ensure_ascii=False)]

    def log_path(self, job_id: int) -> Path:
        return self.logs_dir / f"{job_id}.log"

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        while not self._stop.is_set():
            job = self.store.claim_next()
            if job is None:
                self._stop.wait(self.poll_s)
                continue
            try:
                self._run_job(job)
            except Exception as e:  # the worker must survive anything
                self.store.finish_job(job.id, J_FAILED, error=f"worker: {e}")

    def _run_job(self, job: Job) -> None:
        log = self.log_path(job.id)
        with open(log, "ab") as out:
            out.write(f"▶ job {job.id}: {job.action} {job.session_id} (attempt {job.attempt})\n".encode())
            out.flush()
            proc = subprocess.Popen(
                self.command(job), stdout=out, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True,  # own process group
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
        self.store.set_job_pid(job.id, proc.pid)
        cancelled = False
        while proc.poll() is None:
            if not cancelled and self.store.cancel_requested(job.id):
                cancelled = True
                self._kill_group(proc)
            time.sleep(self.poll_s)
        code = proc.returncode
        if cancelled:
            self.store.finish_job(job.id, J_CANCELLED, error="cancelled")
            final = self.store.get_job(job.id)
        else:
            ok = code == 0
            result = _result_from_log(log) if ok else {}
            err = "" if ok else (_last_error(log) or f"exit code {code}")
            self.store.finish_job(job.id, J_DONE if ok else J_FAILED, error=err, result=result)
            final = self.store.get_job(job.id)
            try:
                on_job_finished(self.store, self.cfg_loader(), final, ok, result, self.auto_retries)
            except Exception as e:
                with open(log, "a", encoding="utf-8") as f:
                    f.write(f"⚠️  could not chain next step: {e}\n")
        if self.on_change and final:
            try:
                self.on_change(final)
            except Exception:
                pass

    @staticmethod
    def _kill_group(proc: subprocess.Popen) -> None:
        """Stop the job and every child (WhisperX runs its own subprocess)."""
        try:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + KILL_GRACE_S
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.2)
        if proc.poll() is None:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
