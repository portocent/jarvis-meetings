"""Tiny on-disk flag so external tools (e.g. a Waybar module) can tell
whether Jarvis is currently recording or post-processing a session.

The state lives in a single JSON file. We prefer ``$XDG_RUNTIME_DIR`` (a
tmpfs that is wiped on logout, so a stale flag never survives a reboot)
and fall back to ``$XDG_CACHE_HOME`` / ``~/.cache``.

Lifecycle:
  - ``mark_recording_start``  → state ``"recording"`` (the mic is live).
  - ``mark_processing``        → state ``"processing"`` (capture stopped,
                                 transcription/diarization running).
  - ``mark_recording_stop``    → file removed.

The file also stores the writer PID so a consumer can detect and ignore a
stale flag left behind by a crash (``kill -0 pid``). The PID also implements
ownership: with overlapping sessions (back-to-back meetings), only the
owner may transition or clear the flag, so a finishing session can never
clobber a newer one's state.

After each transition we best-effort poke Waybar (``pkill -RTMIN+N waybar``)
so its custom module refreshes instantly instead of waiting for its poll.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

# Waybar custom module "signal": N listens on SIGRTMIN+N. Keep this in sync
# with the `"signal"` field of the `custom/jarvis` module in the Waybar
# config. 11 is currently free (5,7,8,9,10 are taken by other modules).
WAYBAR_SIGNAL = 11


def state_file() -> Path:
    """Return the path of the recording-state file (does not create it)."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        base = Path(runtime)
    else:
        cache = os.environ.get("XDG_CACHE_HOME")
        base = Path(cache) if cache else Path.home() / ".cache"
    return base / "jarvis" / "recording.json"


def _write(payload: dict) -> None:
    path = state_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _read() -> dict:
    try:
        return json.loads(state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _notify_waybar() -> None:
    """Poke Waybar so the indicator refreshes immediately. Best-effort."""
    try:
        subprocess.run(
            ["pkill", f"-RTMIN+{WAYBAR_SIGNAL}", "waybar"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def mark_recording_start(session_id: str, mode: str = "") -> None:
    """Write the recording flag. Never raises (best-effort)."""
    _write({
        "state": "recording",
        "session_id": session_id,
        "mode": mode,
        "pid": os.getpid(),
        "started_at": time.time(),
    })
    _notify_waybar()


def mark_processing() -> None:
    """Flip the existing flag to the ``processing`` state.

    Preserves ``session_id`` / ``mode`` / ``pid`` from the recording phase
    so the tooltip stays informative while transcription runs.

    Guarded by pid ownership: if a newer (back-to-back) session already
    took over the flag, a finishing older session must not touch it.
    """
    payload = _read()
    if payload.get("pid") != os.getpid():
        return
    payload["state"] = "processing"
    payload.setdefault("pid", os.getpid())
    _write(payload)
    _notify_waybar()


def mark_recording_stop() -> None:
    """Remove the recording flag. Never raises (best-effort).

    Guarded by pid ownership: if the flag now belongs to a newer session
    (back-to-back overlap), leave it alone. A flag without a pid (legacy
    or hand-edited) is cleaned up by whoever stops next.
    """
    payload = _read()
    if payload.get("pid") not in (None, os.getpid()):
        return
    try:
        state_file().unlink(missing_ok=True)
    except OSError:
        pass
    _notify_waybar()
