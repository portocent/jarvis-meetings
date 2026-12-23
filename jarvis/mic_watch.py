"""Ask "record this meeting?" when another program opens the microphone.

anarlog's idea (`crates/detect/src/mic/`): a meeting starts when a program
opens the mic. The client agent runs this watcher (`[client] ask_to_record`,
on by default). When the mic stays open a few seconds while Jarvis is not
recording, it asks, with a "Grabar" button that runs the recording launcher
(`jarvis-record`). It never records by itself.

- Linux: polls the PipeWire/Pulse capture streams (`pactl`), which name the
  program. Dictation and recording tools do not count. On Hyprland, a browser
  counts only while a meeting window is open (Meet, Teams, Zoom, ... or
  `[client] meeting_windows`), and that window's title becomes the
  recording's provisional title. The question is a notification (`notify-send`).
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
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from .recording_state import _read

IS_MAC = sys.platform == "darwin"

# Level meters, audio tools, the sound server's own streams, and dictation and recording
# tools capture too; they are not meetings.
IGNORED_BINARIES = {"pavucontrol", "pwvucontrol", "wiremix", "easyeffects", "helvum", "qpwgraph",
                    "pipewire", "pipewire-pulse", "wireplumber", "ffmpeg", "obs", "audacity",
                    "gnome-sound-recorder", "kooha", "wf-recorder", "gpu-screen-recorder"}
IGNORED_PREFIXES = ("voxtype",)  # voxtype-avx2, voxtype-vulkan, ...: dictation

BROWSERS = {"chrome", "chromium", "chromium-browser", "google-chrome", "brave", "brave-browser",
            "firefox", "firefox-bin", "librewolf", "zen", "zen-bin", "vivaldi", "vivaldi-bin",
            "msedge", "microsoft-edge", "opera", "epiphany", "falkon"}
# Matched, without case, against each window's title and class (an installed web app's class
# holds its host, e.g. chrome-meet.example.com__-Default).
MEETING_WINDOWS = ("google meet", "meet.google.com", "meet - ", "meet \u2013 ", "microsoft teams",
                   "teams.microsoft.com", "teams.live.com", "zoom meeting", "zoom workplace",
                   "zoom.us", "webex", "jitsi", "meet.jit.si", "whereby", "huddle")

TITLE = "¿Grabar esta reunión?"


def mic_apps(outputs: list[dict]) -> dict[str, str]:
    """`{program name: binary}` for the programs with a capture stream open, tools excluded."""
    apps = {}
    for o in outputs:
        p = o.get("properties") or {}
        binary = str(p.get("application.process.binary") or "")
        if binary in IGNORED_BINARIES or binary.startswith(IGNORED_PREFIXES):
            continue
        if p.get("media.name") == "Peak detect" or p.get("pulse.module.id"):
            continue  # a level meter, or a module's stream (remap, loopback, echo cancel)
        apps[str(p.get("application.name") or binary or "Un programa")] = binary
    return apps


def _windows() -> list[dict] | None:
    """Hyprland's windows (`class`, `title`, ...), or None where window titles are unknown."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or not shutil.which("hyprctl"):
        return None
    try:
        return json.loads(subprocess.check_output(["hyprctl", "clients", "-j"], text=True,
                                                  stderr=subprocess.DEVNULL, timeout=5))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def meeting_window(windows: list[dict], extra: tuple[str, ...] = ()) -> str | None:
    """Title of the most recently focused meeting window, or None."""
    pats = [x.lower() for x in (*MEETING_WINDOWS, *extra) if x]
    hits = [w for w in windows
            if any(x in f"{w.get('title', '')}\n{w.get('class', '')}".lower() for x in pats)]
    hits.sort(key=lambda w: w.get("focusHistoryID", 99))
    return str(hits[0].get("title") or "") if hits else None


_BROWSER_SUFFIX = re.compile(r"\s+[-\u2013\u2014]\s+(Google Chrome|Chromium|Mozilla Firefox|Firefox|Brave"
                             r"|Vivaldi|Microsoft\u200b? Edge|Opera|Zen Browser|LibreWolf)$")
_NOT_A_TITLE = {"", "google meet", "meet", "microsoft teams", "teams", "zoom", "zoom meeting",
                "zoom workplace", "webex", "jitsi meet", "whereby", "huddle",
                "activity", "calendar", "calls", "chat", "files", "apps", "people"}  # Teams' own pages


def clean_title(title: str) -> str:
    """A meeting window's title without the browser and the platform; '' if nothing is left."""
    t = re.sub(r"^\(\d+\)\s*", "", title.strip())  # "(2) " unread counter
    t = _BROWSER_SUFFIX.sub("", t)
    t = re.sub(r"\s*[|\-\u2013]\s*Microsoft Teams$", "", t)
    t = re.sub(r"^(Google )?Meet\s*[-\u2013\u2014]\s*", "", t).strip()
    if t.lower() in _NOT_A_TITLE or re.fullmatch(r"[a-z]{3}-[a-z]{4}-[a-z]{3}", t):  # a Meet code
        return ""
    return t[:120]


def classify(apps: dict[str, str], windows: list[dict] | None,
             extra: tuple[str, ...] = ()) -> tuple[set[str], str]:
    """The programs worth asking about, and a provisional title.

    A browser opens the mic for voice search, dictation and voice notes too, so it
    counts only while a meeting window is open. Without window titles (not
    Hyprland, or macOS) every program counts, as before.
    """
    win = meeting_window(windows, extra) if windows is not None else None
    calls = {a for a, b in apps.items()
             if windows is None or win is not None or b not in BROWSERS}
    return calls, clean_title(win) if win else ""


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


def current_apps() -> dict[str, str]:
    if IS_MAC:
        return {"Un programa": ""} if mac_mic_in_use() else {}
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


def _ask(apps: set[str], record_cmd: str, title: str = "") -> None:
    """Ask; run `record_cmd` if "Grabar" is pressed and Jarvis is still not recording."""
    who = ", ".join(sorted(apps))
    print(f"🎙️  {who}: mic in use, asking whether to record"
          + (" (title from the meeting window)" if title else ""), flush=True)
    body = (f"{who} está usando el micrófono." + (f" Reunión: «{title}»." if title else "")
            + ("" if record_cmd else " Empieza a grabar con tu atajo."))
    try:
        pressed = (_ask_mac if IS_MAC else _ask_linux)(body, bool(record_cmd))
    except (OSError, subprocess.SubprocessError):
        return
    # The question can stay open for minutes: the launchers do not check for a running recording.
    if pressed and record_cmd and not jarvis_is_recording():
        env = {**os.environ, "JARVIS_TITLE": title} if title else None
        subprocess.Popen([record_cmd], start_new_session=True, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def watch(record_cmd: str, interval: float = 2.0, extra: tuple[str, ...] = ()) -> None:
    """Poll forever; each question runs in its own thread, so polling goes on."""
    w, last_error = Watcher(), ""
    while True:
        try:
            apps = current_apps()
            ask = w.update(set(apps), time.monotonic(), jarvis_is_recording())
            if ask:
                calls, title = classify({a: apps[a] for a in ask}, _windows(), extra)
                if calls:
                    threading.Thread(target=_ask, args=(calls, record_cmd, title), daemon=True).start()
                else:  # logged, so a missed call shows up in the agent's log
                    print(f"🔇 {', '.join(sorted(ask))}: mic in use, no meeting window, not asking",
                          flush=True)
        except Exception as e:  # keep watching; log each new error once
            if str(e) != last_error:
                print(f"⚠️  mic watch: {e}", flush=True)
                last_error = str(e)
        time.sleep(interval)


def start(meeting_windows: tuple[str, ...] = ()) -> bool:
    """Run the watcher in a background thread (the client agent). False if it cannot run here."""
    why = missing()
    if why:
        print(f"ℹ️  no meeting question: {why}", flush=True)
        return False
    cmd = _default_record_cmd()
    threading.Thread(target=watch, args=(cmd, 2.0, tuple(meeting_windows)), daemon=True,
                     name="mic-watch").start()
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
