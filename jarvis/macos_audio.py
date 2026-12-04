"""macOS audio routing automation: BlackHole + Multi-Output Device.

Goal: `--setup-macos-audio` does everything the old manual flow did
(Audio MIDI Setup → create Multi-Output Device → set it as the system
output) in one command, and every recording session switches the system
output to the Multi-Output Device at start and restores the original at
close — automatically.

How it works:
- A tiny Swift helper (`tools/jarvis_audio_helper.swift`) compiled on demand
  with `swiftc` (Xcode Command Line Tools, no full Xcode needed) talks to
  the CoreAudio HAL: list devices, get/set the default output, create a
  Multi-Output Device (stacked aggregate) programmatically.
- `SessionOutputSwitcher` wraps a recording session: saves the current
  default output, switches to the Multi-Output Device, and ALWAYS restores
  (stop, Ctrl+C, exception, atexit). A failed switch never aborts a
  recording — it warns and continues.

Everything here is macOS-only; on other platforms callers should treat the
module as absent. See JARVIS_ROADMAP.md for the future Core Audio Taps
alternative (no BlackHole needed on macOS 14.4+).
"""

from __future__ import annotations

import atexit
import hashlib
import os
import platform
import shutil
import signal as _signal
import subprocess
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HELPER_SOURCE = REPO_ROOT / "tools" / "jarvis_audio_helper.swift"
HELPER_NAME = "jarvis-audio-helper"

# Stable UID → create-multioutput is idempotent across runs and reboots.
MOD_UID = "com.jarvis.audio.multioutput"
MOD_NAME = "Jarvis Multi-Output"

# Same marker list as jarvis.detect; duplicated import-free to avoid a
# heavy module import from the doctor (detect imports subprocess anyway,
# but keeping this self-contained makes testing simpler).
_LOOPBACK_MARKERS = ("blackhole", "loopback", "soundflower", "vb-cable",
                     "aggregate", "virtual")


class MacosAudioError(RuntimeError):
    """Raised when the audio helper fails or the environment is unusable."""


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "jarvis" / "bin"


def helper_path() -> Path:
    return cache_dir() / HELPER_NAME


def is_loopback_name(name: str) -> bool:
    low = name.lower()
    return any(m in low for m in _LOOPBACK_MARKERS)


# ---------------------------------------------------------------------------
# Helper compilation
# ---------------------------------------------------------------------------

def ensure_helper(force: bool = False, quiet: bool = False) -> Path:
    """Compile the Swift helper on demand. Returns the binary path.

    Idempotent: recompiles only when the binary is missing or the Swift
    source changed (sha256 stored next to the binary). Raises
    MacosAudioError when swiftc is unavailable (with the exact fix).
    """
    if platform.system() != "Darwin":
        raise MacosAudioError("The audio helper is only used on macOS.")
    if not HELPER_SOURCE.exists():
        raise MacosAudioError(f"Helper source missing: {HELPER_SOURCE}")
    if not shutil.which("swiftc"):
        raise MacosAudioError(
            "swiftc not found. Install the Xcode Command Line Tools (free, "
            "no full Xcode needed):\n  xcode-select --install\nthen re-run."
        )
    binary = helper_path()
    digest = hashlib.sha256(HELPER_SOURCE.read_bytes()).hexdigest()
    stamp = binary.with_suffix(binary.suffix + ".sha256")
    if not force and binary.exists() and stamp.exists() \
            and stamp.read_text().strip() == digest:
        return binary
    binary.parent.mkdir(parents=True, exist_ok=True)
    if not quiet:
        print("🔧 Compiling the macOS audio helper (once)…")
    proc = subprocess.run(
        ["swiftc", "-O", str(HELPER_SOURCE), "-o", str(binary)],
        capture_output=True, text=True, timeout=300,
    )
    if proc.returncode != 0:
        raise MacosAudioError(
            f"Compiling the audio helper failed:\n{proc.stderr.strip()}"
        )
    stamp.write_text(digest + "\n")
    return binary


def _run_helper(*args: str, timeout: float = 15) -> str:
    """Run the compiled helper; return stdout. Raises MacosAudioError."""
    binary = helper_path()
    if not binary.exists():
        raise MacosAudioError(
            "Audio helper not compiled yet. Run ./jarvis-cli --setup-macos-audio."
        )
    proc = subprocess.run(
        [str(binary), *args], capture_output=True, text=True, timeout=timeout,
    )
    if proc.returncode != 0:
        raise MacosAudioError(
            f"jarvis-audio-helper {args[0] if args else ''} failed: "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout.strip()


# ---------------------------------------------------------------------------
# Device operations (thin wrappers over the helper)
# ---------------------------------------------------------------------------

def list_devices() -> list[dict]:
    """All CoreAudio devices: [{kind, uid, name, default, aggregate}]."""
    out: list[dict] = []
    for line in _run_helper("list").splitlines():
        cols = line.split("\t")
        if len(cols) < 4:
            continue
        out.append({
            "kind": cols[0], "uid": cols[1], "name": cols[2],
            "default": cols[3] == "default",
            # True for aggregate/multi-output devices (they must never be a
            # MOD's master subdevice — nested aggregates break routing).
            "aggregate": len(cols) > 4 and cols[4] == "aggregate",
        })
    return out


def get_default_output() -> tuple[str, str]:
    """(uid, name) of the current system output."""
    cols = _run_helper("get-default").split("\t")
    if len(cols) != 2:
        raise MacosAudioError(f"Unexpected get-default output: {cols!r}")
    return cols[0], cols[1]


def set_default_output(uid: str) -> None:
    _run_helper("set-default", uid)


def create_jarvis_multioutput() -> dict:
    """Create (or return the existing) 'Jarvis Multi-Output' device.

    Members: the current physical output (master) + every virtual loopback
    found. If the current output IS a loopback (a classic broken setup —
    system audio becomes inaudible), the first physical output is used
    instead so the user can actually hear things.
    """
    devices = list_devices()
    outputs = [d for d in devices if d["kind"] in ("output", "inout")]
    loopbacks = [d for d in outputs if is_loopback_name(d["name"])]
    default_uid, default_name = get_default_output()

    def is_physical(d: dict) -> bool:
        # Aggregates (incl. hand-made Multi-Output Devices from Audio MIDI
        # Setup) must never be a MOD master subdevice.
        return not d["aggregate"] and not is_loopback_name(d["name"])

    master_uid = default_uid
    if not any(d["uid"] == default_uid and is_physical(d) for d in outputs):
        physical = [d for d in outputs if is_physical(d)]
        if not physical:
            raise MacosAudioError(
                "No physical output device found to build the Multi-Output "
                "Device from (only loopbacks/aggregates present)."
            )
        master_uid = physical[0]["uid"]

    members = [master_uid] + [d["uid"] for d in loopbacks if d["uid"] != master_uid]
    if len(members) == 1:
        raise MacosAudioError(
            "No virtual loopback detected. Install BlackHole first:\n"
            "  brew install blackhole-2ch"
        )
    out = _run_helper(
        "create-multioutput", "--uid", MOD_UID, "--name", MOD_NAME,
        *[x for m in members for x in ("--add", m)],
    )
    uid, name = (out.split("\t") + [MOD_NAME])[:2]
    return {"uid": uid, "name": name, "members": members}


def destroy_jarvis_multioutput() -> None:
    _run_helper("destroy-multioutput", MOD_UID)


def find_loopback() -> dict | None:
    """First virtual loopback device (BlackHole/Loopback…), if any."""
    for d in list_devices():
        if d["kind"] in ("output", "inout") and is_loopback_name(d["name"]):
            return d
    return None


def is_session_running() -> bool:
    """True when a Jarvis recording process looks alive (any python -m jarvis)."""
    try:
        proc = subprocess.run(
            ["pgrep", "-f", r"python.* -m jarvis"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and bool(proc.stdout.strip())


# ---------------------------------------------------------------------------
# Session switcher
# ---------------------------------------------------------------------------

class SessionOutputSwitcher:
    """Make 'Jarvis Multi-Output' the system output for one recording session.

    start():
      1. Resolve the Multi-Output Device (create it on the spot if missing —
         idempotent via its stable UID).
      2. Remember the current default output.
      3. Switch and register atexit BEFORE switching, so Ctrl+C/kill paths
         still restore.
    stop():
      Restore the original output exactly once (idempotent).

    Any failure inside start() is contained: it prints a warning and the
    session continues un-switched (recording still works when the user
    routed audio manually). Nothing here ever aborts a recording.
    """

    def __init__(self, enabled: bool = True,
                 printer: Callable[[str], None] = print) -> None:
        self.enabled = enabled
        self.printer = printer
        self.original_uid: str | None = None
        self.original_name: str | None = None
        self.active = False
        self._stopped = False
        self._handled_signals: list[int] = []

    # -- internals ---------------------------------------------------------

    def _warn(self, msg: str) -> None:
        self.printer(f"⚠️  {msg}")

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> bool:
        if not self.enabled or platform.system() != "Darwin":
            return False
        try:
            self.original_uid, self.original_name = get_default_output()
            if self.original_uid == MOD_UID:
                # A previous session died without restoring (e.g. SIGKILL).
                # Being on the MOD is harmless (speakers are still in it),
                # so just inform and run un-switched.
                self.printer(
                    "🔊 System output already on the Jarvis Multi-Output "
                    "Device (a previous session may not have restored it — "
                    "switch back in System Settings → Sound if you want)."
                )
                return False
            # Rebuild the MOD around the CURRENT output on every session.
            # create-multioutput reuses an existing device untouched, so a
            # MOD built while e.g. headphones were plugged in kept routing
            # to the (now absent) headphones + BlackHole only: recorded,
            # but silent for the user. Safe here: we are not on the MOD, so
            # no other session is playing through it.
            try:
                destroy_jarvis_multioutput()
            except MacosAudioError as e:
                self._warn(f"Could not rebuild '{MOD_NAME}' ({e}); reusing it.")
            mod = create_jarvis_multioutput()
            atexit.register(self.stop)
            set_default_output(mod["uid"])
        except MacosAudioError as e:
            self._warn(
                f"Could not switch the system output automatically "
                f"({e}). Recording continues; if system audio sounds "
                f"silent, route your output to '{MOD_NAME}' by hand."
            )
            return False
        except (OSError, subprocess.SubprocessError) as e:
            self._warn(f"Could not run the audio helper ({e}). Recording continues.")
            return False
        self._install_signal_handlers()
        self.active = True
        self.printer(
            f"🔊 System output → '{MOD_NAME}' (original: {self.original_name})."
        )
        return True

    def _install_signal_handlers(self) -> None:
        """Restore the original output even when the session is killed.

        SIGINT is already handled by the recording loop (its finally calls
        stop()), but SIGTERM/SIGHUP default actions kill the interpreter
        without running atexit. After restoring, the original default
        behavior is re-raised so the exit semantics don't change.
        SIGKILL cannot be caught — in that edge case the user is on the
        MOD, which still plays audio through the speakers, and
        `--setup-macos-audio` / System Settings fix it.
        """

        def _restore_and_die(signum, frame):
            self.stop()
            _signal.signal(signum, _signal.SIG_DFL)
            os.kill(os.getpid(), signum)

        for name in ("SIGTERM", "SIGHUP"):
            sig = getattr(_signal, name, None)
            if sig is None:
                continue
            try:
                if _signal.getsignal(sig) in (_signal.SIG_DFL, None):
                    _signal.signal(sig, _restore_and_die)
                    self._handled_signals.append(sig)
            except (ValueError, OSError):  # not main thread / not supported
                continue

    def stop(self) -> None:
        if self._stopped or not self.active:
            return
        self._stopped = True
        try:
            atexit.unregister(self.stop)
        except Exception:  # pragma: no cover - unregister never fails hard
            pass
        for sig in self._handled_signals:
            try:
                _signal.signal(sig, _signal.SIG_DFL)
            except Exception:
                pass
        self._handled_signals.clear()
        try:
            if self.original_uid:
                set_default_output(self.original_uid)
        except (MacosAudioError, OSError, subprocess.SubprocessError) as e:
            self._warn(
                f"Could not restore the original output '{self.original_name}' "
                f"({e}). Switch it back manually in System Settings → Sound."
            )
            return
        self.active = False
        self.printer(f"🔊 System output restored ({self.original_name}).")

    def __enter__(self) -> SessionOutputSwitcher:
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
