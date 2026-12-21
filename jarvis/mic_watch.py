"""Ask "record this meeting?" when another program opens the microphone (Linux).

anarlog's idea (`crates/detect/src/mic/linux.rs`): a meeting starts when a
program opens the mic. This watcher polls PipeWire/Pulse capture streams;
when one stays open a few seconds while Jarvis is not recording, it shows a
notification with a "Grabar" button that runs the recording launcher
(`jarvis-record`, the Super+R script). It never records by itself.

Run:  python -m jarvis.mic_watch            (Hyprland: exec-once = ...)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from .recording_state import _read

# Level meters and audio tools open capture streams too; they are not meetings.
IGNORED_BINARIES = {"pavucontrol", "pwvucontrol", "wiremix", "easyeffects", "helvum", "qpwgraph"}


def mic_apps(outputs: list[dict]) -> set[str]:
    """Names of the programs with a capture stream open, tools excluded."""
    apps = set()
    for o in outputs:
        p = o.get("properties") or {}
        binary = str(p.get("application.process.binary") or "")
        if binary in IGNORED_BINARIES or p.get("media.name") == "Peak detect":
            continue
        apps.add(str(p.get("application.name") or binary or "Un programa"))
    return apps


def jarvis_is_recording() -> bool:
    st = _read()
    if st.get("state") != "recording":
        return False
    try:
        os.kill(int(st.get("pid", 0)), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False  # stale flag from a crash


class Watcher:
    """Debounce: one question per meeting, only for a mic held `settle_s`.

    Browsers open the mic for a moment to list devices; a real call keeps it.
    Re-arms once every program has closed the mic.
    """

    def __init__(self, settle_s: float = 3.0):
        self.settle_s = settle_s
        self.since: float | None = None
        self.armed = True

    def update(self, apps: set[str], now: float, recording: bool) -> set[str]:
        """The apps to ask about now, or an empty set."""
        if not apps:
            self.since, self.armed = None, True
            return set()
        if not self.armed:
            return set()
        if self.since is None:
            self.since = now
        if now - self.since < self.settle_s:
            return set()
        self.armed = False  # asked, or already recording: not again during this call
        return set() if recording else apps


def _list_outputs() -> list[dict]:
    try:
        return json.loads(subprocess.check_output(
            ["pactl", "-f", "json", "list", "source-outputs"], text=True,
            stderr=subprocess.DEVNULL, timeout=5))
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def _default_record_cmd() -> str:
    local = Path.home() / ".local/bin/jarvis-record"
    return shutil.which("jarvis-record") or (str(local) if local.exists() else "")


def _ask(apps: set[str], record_cmd: str) -> None:
    """Notification with a "Grabar" button; runs `record_cmd` if pressed."""
    who = ", ".join(sorted(apps))
    args = ["notify-send", "-a", "Jarvis", "-u", "critical", "-i", "audio-input-microphone"]
    if record_cmd:
        args += ["-A", "record=Grabar"]
    body = f"{who} está usando el micrófono." + ("" if record_cmd else " Pulsa Super+R para grabar.")
    try:
        r = subprocess.run(args + ["¿Grabar esta reunión?", body], capture_output=True,
                           text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return
    if r.stdout.strip() == "record":
        subprocess.Popen([record_cmd], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--record-cmd", default=_default_record_cmd(),
                    help="what the Grabar button runs (default: jarvis-record)")
    ap.add_argument("--interval", type=float, default=2.0)
    a = ap.parse_args(argv)
    if not shutil.which("pactl") or not shutil.which("notify-send"):
        print("mic_watch needs pactl and notify-send", file=sys.stderr)
        return 1
    w = Watcher()
    while True:
        ask = w.update(mic_apps(_list_outputs()), time.monotonic(), jarvis_is_recording())
        if ask:
            threading.Thread(target=_ask, args=(ask, a.record_cmd), daemon=True).start()
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
