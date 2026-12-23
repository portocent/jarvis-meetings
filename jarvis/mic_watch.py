"""Ask "record this meeting?" when another program opens the microphone.

anarlog's idea (`crates/detect/src/mic/`): a meeting starts when a program
opens the mic. The client agent runs this watcher (`[client] ask_to_record`,
on by default). When the mic stays open a few seconds while Jarvis is not
recording, it asks, with a "Grabar" button that runs the recording launcher
(`jarvis-record`). It never records by itself.

- Linux: polls the PipeWire/Pulse capture streams (`pactl`), which name the
  program. The question is a notification (`notify-send`).
- macOS: asks CoreAudio whether the default input device is running for any
  process, which does not name the program. The question is a dialog
  (`osascript`).

Run alone:  python -m jarvis.mic_watch
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from .recording_state import _read

IS_MAC = sys.platform == "darwin"

# Level meters, audio tools and the sound server's own streams capture too; they are not meetings.
IGNORED_BINARIES = {"pavucontrol", "pwvucontrol", "wiremix", "easyeffects", "helvum", "qpwgraph",
                    "pipewire", "pipewire-pulse", "wireplumber"}

TITLE = "¿Grabar esta reunión?"


def mic_apps(outputs: list[dict]) -> set[str]:
    """Names of the programs with a capture stream open, tools excluded."""
    apps = set()
    for o in outputs:
        p = o.get("properties") or {}
        binary = str(p.get("application.process.binary") or "")
        if binary in IGNORED_BINARIES or p.get("media.name") == "Peak detect":
            continue
        if p.get("pulse.module.id"):  # a module's stream (remap, loopback, echo cancel)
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


class _Addr(ctypes.Structure):  # CoreAudio's AudioObjectPropertyAddress
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32),
                ("element", ctypes.c_uint32)]


def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


_get_property = None


def _mac_get_u32(obj: int, selector: str) -> int | None:
    """One UInt32 property of a CoreAudio object (global scope, main element)."""
    global _get_property
    if _get_property is None:
        f = ctypes.CDLL(ctypes.util.find_library("CoreAudio")).AudioObjectGetPropertyData
        f.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Addr), ctypes.c_uint32, ctypes.c_void_p,
                      ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        f.restype = ctypes.c_int32
        _get_property = f
    addr = _Addr(_fourcc(selector), _fourcc("glob"), 0)
    value, size = ctypes.c_uint32(0), ctypes.c_uint32(4)
    err = _get_property(obj, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(value))
    return value.value if err == 0 else None


def mac_mic_in_use(get=_mac_get_u32) -> bool:
    """True while any process records from the default input device."""
    device = get(1, "dIn ")  # kAudioObjectSystemObject, kAudioHardwarePropertyDefaultInputDevice
    return bool(device) and bool(get(device, "gone"))  # kAudioDevicePropertyDeviceIsRunningSomewhere


def current_apps() -> set[str]:
    if IS_MAC:
        return {"Un programa"} if mac_mic_in_use() else set()
    return mic_apps(_list_outputs())


def missing() -> str:
    """Why the watcher cannot run on this machine, or '' when it can."""
    if IS_MAC:
        ok = shutil.which("osascript") and ctypes.util.find_library("CoreAudio")
        return "" if ok else "needs CoreAudio and osascript"
    return "" if shutil.which("pactl") and shutil.which("notify-send") else "needs pactl and notify-send"


def _default_record_cmd() -> str:
    local = Path.home() / ".local/bin/jarvis-record"
    return shutil.which("jarvis-record") or (str(local) if local.exists() else "")


def _ask_linux(body: str, button: bool) -> bool:
    args = ["notify-send", "-a", "Jarvis", "-u", "critical", "-i", "audio-input-microphone"]
    if button:
        args += ["-A", "record=Grabar"]
    r = subprocess.run(args + [TITLE, body], capture_output=True, text=True, timeout=600)
    return r.stdout.strip() == "record"


def _ask_mac(body: str, button: bool) -> bool:
    esc = body.replace("\\", "\\\\").replace('"', '\\"')
    buttons = '{"No", "Grabar"} default button "Grabar"' if button else '{"OK"}'
    script = f'display dialog "{esc}" with title "{TITLE}" buttons {buttons} giving up after 600'
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=620)
    return "button returned:Grabar" in r.stdout


def _ask(apps: set[str], record_cmd: str) -> None:
    """Ask; run `record_cmd` if "Grabar" is pressed and Jarvis is still not recording."""
    who = ", ".join(sorted(apps))
    print(f"🎙️  {who}: mic in use, asking whether to record", flush=True)
    body = f"{who} está usando el micrófono." + ("" if record_cmd else " Empieza a grabar con tu atajo.")
    try:
        pressed = (_ask_mac if IS_MAC else _ask_linux)(body, bool(record_cmd))
    except (OSError, subprocess.SubprocessError):
        return
    # The question can stay open for minutes: the launchers do not check for a running recording.
    if pressed and record_cmd and not jarvis_is_recording():
        subprocess.Popen([record_cmd], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def watch(record_cmd: str, interval: float = 2.0) -> None:
    """Poll forever; each question runs in its own thread, so polling goes on."""
    w, last_error = Watcher(), ""
    while True:
        try:
            ask = w.update(current_apps(), time.monotonic(), jarvis_is_recording())
            if ask:
                threading.Thread(target=_ask, args=(ask, record_cmd), daemon=True).start()
        except Exception as e:  # keep watching; log each new error once
            if str(e) != last_error:
                print(f"⚠️  mic watch: {e}", flush=True)
                last_error = str(e)
        time.sleep(interval)


def start() -> bool:
    """Run the watcher in a background thread (the client agent). False if it cannot run here."""
    why = missing()
    if why:
        print(f"ℹ️  no meeting question: {why}", flush=True)
        return False
    cmd = _default_record_cmd()
    threading.Thread(target=watch, args=(cmd,), daemon=True, name="mic-watch").start()
    print(f"🎙️  asking to record when another program opens the mic ({cmd or 'no jarvis-record'})", flush=True)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--record-cmd", default=_default_record_cmd(),
                    help="what the Grabar button runs (default: jarvis-record)")
    ap.add_argument("--interval", type=float, default=2.0)
    a = ap.parse_args(argv)
    why = missing()
    if why:
        print(f"mic_watch {why}", file=sys.stderr)
        return 1
    watch(a.record_cmd, a.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
