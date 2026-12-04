"""Cross-platform detection of audio devices and active-window context.

Linux: PipeWire/PulseAudio via `pactl`. Window via `hyprctl`, `swaymsg`, `xdotool`.
macOS: avfoundation; the system audio requires a virtual device (e.g. BlackHole)
   pointed at by the JARVIS_MONITOR variable (e.g. ":1").
Windows: dshow; use JARVIS_MIC / JARVIS_MONITOR for overrides.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass

SYSTEM = platform.system()

# Names that indicate a virtual loopback device able to carry SYSTEM audio
# on macOS (the "others" stream). A normal mic is anything else.
VIRTUAL_MONITOR_MARKERS = (
    "blackhole", "loopback", "soundflower", "vb-cable",
    "aggregate", "virtual",
)


@dataclass(frozen=True)
class AVDevice:
    """One entry of the avfoundation device list (audio or video)."""

    index: int
    name: str
    kind: str  # "audio" | "video"


def is_virtual_monitor(name: str) -> bool:
    """True if the device name looks like a virtual loopback (BlackHole…)."""
    low = name.lower()
    return any(m in low for m in VIRTUAL_MONITOR_MARKERS)


_AVFOUNDATION_CACHE: list[AVDevice] | None = None

_SECTION_RE = re.compile(r"AVFoundation\s+(audio|video)\s+devices", re.IGNORECASE)
_INDEV_PREFIX_RE = re.compile(r"^\[[^\]]*\]\s*")
_DEVICE_RE = re.compile(r"^\[(\d+)\]\s+(.*\S)\s*$")


def _parse_avfoundation_listing(text: str) -> list[AVDevice]:
    """Parse the stderr of `ffmpeg -f avfoundation -list_devices true -i ""`.

    Compatible with the ffmpeg 6 and ffmpeg 7 layouts:

        [AVFoundation indev @ 0x…] AVFoundation video devices:
        [AVFoundation indev @ 0x…] [0] FaceTime HD Camera
        [AVFoundation indev @ 0x…] AVFoundation audio devices:
        [AVFoundation indev @ 0x…] [0] MacBook Pro Microphone

    (ffmpeg 7 adds a "(current may be 0)" suffix on the video header; the
    regexes tolerate it. Lines that are not devices — e.g. unique IDs —
    are ignored.)
    """
    devices: list[AVDevice] = []
    kind: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("["):
            line = _INDEV_PREFIX_RE.sub("", line)
        if not line:
            continue
        m = _SECTION_RE.search(line)
        if m:
            kind = m.group(1).lower()
            continue
        m = _DEVICE_RE.match(line)
        if m and kind in ("audio", "video"):
            devices.append(AVDevice(int(m.group(1)), m.group(2), kind))
    return devices


def list_avfoundation_devices(force: bool = False) -> list[AVDevice]:
    """List avfoundation devices (macOS). Cached per process.

    Returns [] when ffmpeg is missing or the listing fails; callers that
    need to distinguish should check ffmpeg presence themselves.
    """
    global _AVFOUNDATION_CACHE
    if _AVFOUNDATION_CACHE is not None and not force:
        return _AVFOUNDATION_CACHE
    if not shutil.which("ffmpeg"):
        return []
    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-f", "avfoundation",
             "-list_devices", "true", "-i", ""],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    devices = _parse_avfoundation_listing(proc.stderr)
    _AVFOUNDATION_CACHE = devices
    return devices


def _resolve_macos_audio(
    value: str, role: str, devices: list[AVDevice] | None = None
) -> tuple[str, str]:
    """Resolve a macOS audio device reference to an avfoundation spec.

    Accepts `":N"` / `"N"` (avfoundation index, audio-only) or a device
    NAME (case-insensitive, exact match preferred over substring; the name
    survives reboots while indexes shift). Returns `(spec, display_name)`.
    Raises RuntimeError with the available devices when unresolvable.
    """
    s = value.strip()
    spec = _macos_avfoundation_audio_spec(s)
    if spec.startswith(":") and spec[1:].isdigit():
        idx = int(spec[1:])
        for d in devices or []:
            if d.kind == "audio" and d.index == idx:
                return spec, d.name
        if devices is None:
            # No listing provided: fetch it (cached) to resolve a friendly name.
            return _resolve_macos_audio(value, role, list_avfoundation_devices())
        return spec, spec
    audio = [d for d in (devices if devices is not None else list_avfoundation_devices())
             if d.kind == "audio"]
    needle = s.lower()
    matches = [d for d in audio if d.name.lower() == needle]
    if not matches:
        matches = [d for d in audio if needle in d.name.lower()]
    if len(matches) == 1:
        return f":{matches[0].index}", matches[0].name
    listed = "\n  ".join(f":{d.index}  {d.name}" for d in audio) or "(none)"
    if len(matches) > 1:
        amb = "\n  ".join(f":{d.index}  {d.name}" for d in matches)
        raise RuntimeError(
            f"'{value}' matches several audio devices (ambiguous):\n  {amb}"
            f"\nBe more specific or pass the exact name."
        )
    raise RuntimeError(
        f"Could not resolve {role} '{value}': does not match any audio device.\n"
        f"Available audio devices:\n  {listed}"
    )


def probe_avfoundation_device(spec: str, seconds: float = 3.0) -> float:
    """Capture `seconds` of audio from an avfoundation device (e.g. ':0').

    Returns the RMS of the samples (float32 in [-1, 1]) or -1.0 when ffmpeg
    could not open the device (missing permission, wrong index…). Use it to
    verify a device actually carries signal before a real session.
    """
    import numpy as np

    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "avfoundation", "-i", spec,
             "-t", str(seconds), "-ac", "1", "-ar", "16000",
             "-f", "f32le", "-"],
            capture_output=True, timeout=seconds + 15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return -1.0
    if proc.returncode != 0:
        return -1.0
    samples = np.frombuffer(proc.stdout, dtype=np.float32)
    if samples.size == 0:
        return -1.0
    return float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))


@dataclass
class AudioSources:
    mic_input: str
    mic_format: str          # "pulse", "avfoundation", "dshow"
    monitor_input: str
    monitor_format: str
    mic_device_name: str     # human-readable
    monitor_device_name: str


def detect_audio_sources(
    mic_override: str | None = None,
    monitor_override: str | None = None,
) -> AudioSources:
    """Detect the system's mic + monitor devices.

    If `mic_override` / `monitor_override` are present they are used as-is,
    skipping auto-detection. Useful for multi-sink/Bluetooth/etc.
    """
    if SYSTEM == "Linux":
        return _linux_sources(mic_override, monitor_override)
    if SYSTEM == "Darwin":
        return _macos_sources(mic_override, monitor_override)
    if SYSTEM == "Windows":
        return _windows_sources(mic_override, monitor_override)
    raise RuntimeError(f"Unsupported platform: {SYSTEM}")


def list_pactl_devices() -> tuple[list[str], list[str], str, str]:
    """Return `(mics, sinks, default_mic, default_sink)` for Linux.

    `mics` excludes `.monitor` entries. Used by the interactive picker and
    the override system. On other platforms it raises NotImplementedError.
    """
    if SYSTEM != "Linux":
        raise NotImplementedError(
            "Device listing is only implemented for Linux. "
            "On macOS/Windows use `ffmpeg -list_devices` and JARVIS_MIC/JARVIS_MONITOR."
        )
    sources = _list_pactl("sources")
    sinks = _list_pactl("sinks")
    mics = [s for s in sources if not s.endswith(".monitor")]
    default_mic = ""
    default_sink = ""
    try:
        default_mic = subprocess.check_output(
            ["pactl", "get-default-source"], text=True
        ).strip()
        default_sink = subprocess.check_output(
            ["pactl", "get-default-sink"], text=True
        ).strip()
    except subprocess.CalledProcessError:
        pass
    return mics, sinks, default_mic, default_sink


def shorten_pactl_name(name: str) -> str:
    """Readable version of a pactl name for display to the user."""
    if not name:
        return ""
    short = name
    is_monitor = short.endswith(".monitor")
    if is_monitor:
        short = short[: -len(".monitor")]
    for prefix in ("alsa_input.", "alsa_output."):
        if short.startswith(prefix):
            short = short[len(prefix):]
            break
    if len(short) > 72:
        short = short[:69] + "..."
    return short + (" (monitor)" if is_monitor else "")


def list_audio_devices() -> str:
    """Return a readable dump of the available audio devices."""
    if SYSTEM == "Linux":
        return _linux_list_devices()
    if SYSTEM == "Darwin":
        devices = list_avfoundation_devices()
        audio = [d for d in devices if d.kind == "audio"]
        if not audio:
            return (
                "macOS: could not list avfoundation devices. Run manually:\n"
                "    ffmpeg -f avfoundation -list_devices true -i \"\"\n"
                "Use the index from the **AVFoundation audio devices** section "
                "(not the video/camera list).\n"
                "Set e.g.  export JARVIS_MONITOR=\":2\"   (leading colon = audio only; "
                "bare \"2\" selects a camera and breaks ffmpeg).\n"
                "Same for the mic:  export JARVIS_MIC=\":0\"  or --mic-source \":0\"."
            )
        lines = ["=== macOS audio devices (avfoundation) ==="]
        for d in audio:
            tag = (
                "  [virtual loopback → use as --monitor-source / 'others']"
                if is_virtual_monitor(d.name) else ""
            )
            lines.append(f"  :{d.index}  {d.name}{tag}")
        lines += [
            "",
            "Usage:",
            "  --mic-source ':0'      or --mic-source 'MacBook Pro Microphone'",
            "  --monitor-source ':1'  or --monitor-source 'BlackHole 2ch'",
            "  (devices may also be saved by name in config.toml:",
            "   [audio] mic_device_name / monitor_device_name — survives reboots)",
        ]
        if not any(is_virtual_monitor(d.name) for d in audio):
            lines += [
                "",
                "⚠ No virtual loopback device detected (BlackHole/Loopback):",
                "  brew install blackhole-2ch",
                "  + create a Multi-Output Device in Audio MIDI Setup to hear it.",
            ]
        return "\n".join(lines)
    if SYSTEM == "Windows":
        return (
            "Windows: run\n"
            "    ffmpeg -f dshow -list_devices true -i dummy\n"
            "and export JARVIS_MIC / JARVIS_MONITOR or use --mic-source / --monitor-source."
        )
    return f"Unsupported platform: {SYSTEM}"


def _linux_list_devices() -> str:
    if not shutil.which("pactl"):
        return "pactl not found. Install PipeWire or PulseAudio."
    out_lines: list[str] = []
    try:
        default_sink = subprocess.check_output(
            ["pactl", "get-default-sink"], text=True
        ).strip()
        default_source = subprocess.check_output(
            ["pactl", "get-default-source"], text=True
        ).strip()
    except subprocess.CalledProcessError:
        default_sink = default_source = ""

    try:
        sinks = subprocess.check_output(
            ["pactl", "list", "sinks", "short"], text=True
        ).splitlines()
        sources = subprocess.check_output(
            ["pactl", "list", "sources", "short"], text=True
        ).splitlines()
    except subprocess.CalledProcessError as e:
        return f"pactl failed: {e}"

    out_lines.append("=== Sinks (outputs; one of their monitors becomes 'others') ===")
    for line in sinks:
        cols = line.split("\t")
        if len(cols) < 2:
            continue
        name = cols[1]
        mark = "  * " if name == default_sink else "    "
        out_lines.append(f"{mark}{name}")
        out_lines.append(f"      monitor: {name}.monitor")

    out_lines.append("")
    out_lines.append("=== Sources (real inputs; would be 'mic') ===")
    for line in sources:
        cols = line.split("\t")
        if len(cols) < 2:
            continue
        name = cols[1]
        # Filter out monitors so the "mic candidates" list isn't full of noise
        is_monitor = name.endswith(".monitor")
        mark = "  * " if name == default_source else "    "
        suffix = "  [monitor — DO NOT use as --mic-source]" if is_monitor else ""
        out_lines.append(f"{mark}{name}{suffix}")

    out_lines.append("")
    out_lines.append("Usage:")
    out_lines.append("  --mic-source NAME       overrides the mic")
    out_lines.append("  --monitor-source NAME   overrides the system monitor")
    out_lines.append("  (without overrides the ones marked with * are used)")
    return "\n".join(out_lines)


def _linux_sources(
    mic_override: str | None = None,
    monitor_override: str | None = None,
) -> AudioSources:
    if not shutil.which("pactl"):
        raise RuntimeError("pactl not found. Install PipeWire or PulseAudio.")
    try:
        sink = subprocess.check_output(["pactl", "get-default-sink"], text=True).strip()
        source = subprocess.check_output(["pactl", "get-default-source"], text=True).strip()
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"pactl failed: {e}") from e

    if not sink or not source:
        raise RuntimeError("Could not determine the default sink/source from pactl.")

    sinks = _list_pactl("sinks")
    sources = _list_pactl("sources")
    mic_sources = [s for s in sources if not s.endswith(".monitor")]

    if mic_override:
        mic = _resolve_pactl_name(mic_override, mic_sources, kind="mic source")
    else:
        mic = source

    if monitor_override:
        # The override may be:
        #   - a monitor already ending in `.monitor` (use it as-is)
        #   - the exact name of a sink (we append `.monitor`)
        #   - a case-insensitive substring matching a sink
        if monitor_override.endswith(".monitor"):
            monitor = monitor_override
        else:
            resolved = _resolve_pactl_name(monitor_override, sinks, kind="sink")
            monitor = resolved + ".monitor"
    else:
        monitor = sink + ".monitor"

    return AudioSources(
        mic_input=mic, mic_format="pulse",
        monitor_input=monitor, monitor_format="pulse",
        mic_device_name=mic, monitor_device_name=monitor,
    )


def _list_pactl(kind: str) -> list[str]:
    """List short names of sinks/sources via `pactl list <kind> short`."""
    try:
        out = subprocess.check_output(
            ["pactl", "list", kind, "short"], text=True
        ).splitlines()
    except subprocess.CalledProcessError:
        return []
    names: list[str] = []
    for line in out:
        cols = line.split("\t")
        if len(cols) >= 2:
            names.append(cols[1])
    return names


def _resolve_pactl_name(value: str, candidates: list[str], kind: str) -> str:
    """Return the full device name based on `value`.

    If `value` is already in `candidates` (exact match) it is returned as-is.
    Otherwise tries a case-insensitive substring match over `candidates`.
    If exactly one match is found, it is returned.
    If several or none are found, RuntimeError is raised with the list of options.
    """
    if value in candidates:
        return value
    needle = value.lower()
    matches = [c for c in candidates if needle in c.lower()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) == 0:
        listed = "\n  ".join(candidates) or "(none)"
        raise RuntimeError(
            f"'{value}' does not match any {kind}.\n"
            f"Available options:\n  {listed}"
        )
    listed = "\n  ".join(matches)
    raise RuntimeError(
        f"'{value}' matches several {kind}s (ambiguous):\n  {listed}\n"
        f"Be more specific or pass the exact name."
    )


def _macos_avfoundation_audio_spec(value: str) -> str:
    """Normalize `-f avfoundation -i …` for **audio-only** capture.

    ffmpeg treats a bare integer (e.g. ``3``) as a **video** device index, which
    opens the camera and fails with framerate / I/O errors. Jarvis only needs
    audio; the convention is ``:N`` = no video, audio device *N* (see
    ``ffmpeg -h demuxer=avfoundation``).
    """
    s = value.strip()
    if ":" in s:
        return s
    if s.isdigit():
        return f":{s}"
    return s


def _macos_default_mic(devices: list[AVDevice]) -> str:
    """Default mic spec: first NON-virtual audio device.

    BlackHole/Loopback often land at avfoundation index 0; using ':0'
    blindly would capture the loopback as the 'mic'. Return ':0' only when
    nothing else exists (preserves the legacy fallback).
    """
    physical = [d for d in devices
                if d.kind == "audio" and not is_virtual_monitor(d.name)]
    # Prefer the Mac's own microphone over Continuity (iPhone) or USB mics
    # that happen to be listed first.
    builtin = [d for d in physical
               if any(k in d.name.lower() for k in ("macbook", "built-in", "builtin", "integrad"))]
    pick = (builtin or physical)
    return f":{pick[0].index}" if pick else ":0"


def _macos_sources(
    mic_override: str | None = None,
    monitor_override: str | None = None,
) -> AudioSources:
    devices = list_avfoundation_devices()
    mic_raw = mic_override or os.environ.get("JARVIS_MIC") \
        or _macos_default_mic(devices)
    monitor_raw = monitor_override or os.environ.get("JARVIS_MONITOR")
    if not monitor_raw:
        audio = [d for d in devices if d.kind == "audio"]
        virtual = [d for d in audio if is_virtual_monitor(d.name)]
        msg = (
            "On macOS you need a virtual device to capture system audio "
            "(e.g. BlackHole 2ch). Configure it by NAME in config.toml "
            "([audio] monitor_device_name), with --monitor-source 'BlackHole 2ch', "
            "or by index with JARVIS_MONITOR=':N'. Run --list-sources to see devices."
        )
        if virtual:
            msg += "\nDetected candidates:\n  " + "\n  ".join(
                f":{d.index}  {d.name}" for d in virtual
            )
        else:
            msg += "\nNo virtual loopback device detected. Install one with:\n  brew install blackhole-2ch\nthen create a Multi-Output Device in Audio MIDI Setup to hear it."
        raise RuntimeError(msg)
    try:
        mic, mic_name = _resolve_macos_audio(mic_raw, "mic", devices)
    except RuntimeError as e:
        # A saved mic that is simply unplugged (external/USB mic left at
        # home) must not cost the meeting: record with the built-in mic and
        # say so loudly. Ambiguous names still fail (that is a config error).
        if "does not match any audio device" not in str(e):
            raise
        fallback = _macos_default_mic(devices)
        mic, mic_name = _resolve_macos_audio(fallback, "mic", devices)
        print(f"⚠️  Mic '{mic_raw}' is not connected; recording with '{mic_name}' instead.")
    monitor, mon_name = _resolve_macos_audio(monitor_raw, "system monitor", devices)
    return AudioSources(
        mic_input=mic, mic_format="avfoundation",
        monitor_input=monitor, monitor_format="avfoundation",
        mic_device_name=mic_name, monitor_device_name=mon_name,
    )


def _windows_sources(
    mic_override: str | None = None,
    monitor_override: str | None = None,
) -> AudioSources:
    mic = mic_override or os.environ.get("JARVIS_MIC")
    monitor = monitor_override or os.environ.get("JARVIS_MONITOR")
    if not mic or not monitor:
        raise RuntimeError(
            "On Windows set JARVIS_MIC and JARVIS_MONITOR (env or --mic-source/--monitor-source) "
            "with dshow device names. List them with --list-sources."
        )
    return AudioSources(
        mic_input=mic, mic_format="dshow",
        monitor_input=monitor, monitor_format="dshow",
        mic_device_name=mic, monitor_device_name=monitor,
    )


# ---------------------------------------------------------------------------
# Active window / source app
# ---------------------------------------------------------------------------

def get_active_window_title() -> str:
    if SYSTEM == "Linux":
        return _linux_active_window()
    if SYSTEM == "Darwin":
        return _macos_active_window()
    if SYSTEM == "Windows":
        return _windows_active_window()
    return ""


def _linux_active_window() -> str:
    if shutil.which("hyprctl"):
        try:
            out = subprocess.check_output(
                ["hyprctl", "activewindow", "-j"], text=True, timeout=2
            )
            data = json.loads(out)
            title = data.get("title", "")
            cls = data.get("class", "")
            return f"{cls}: {title}".strip(": ").strip()
        except Exception:
            pass
    if shutil.which("swaymsg"):
        try:
            out = subprocess.check_output(
                ["swaymsg", "-t", "get_tree"], text=True, timeout=2
            )
            data = json.loads(out)

            def find_focused(node):
                if node.get("focused"):
                    return node
                for child in node.get("nodes", []) + node.get("floating_nodes", []):
                    r = find_focused(child)
                    if r:
                        return r
                return None

            focused = find_focused(data)
            if focused:
                return (
                    f"{focused.get('app_id', '')}: {focused.get('name', '')}"
                    .strip(": ").strip()
                )
        except Exception:
            pass
    if shutil.which("xdotool"):
        try:
            return subprocess.check_output(
                ["xdotool", "getactivewindow", "getwindowname"],
                text=True, timeout=2,
            ).strip()
        except Exception:
            pass
    return ""


def _macos_active_window() -> str:
    try:
        script = (
            'tell application "System Events" to get name of '
            '(first process whose frontmost is true)'
        )
        return subprocess.check_output(
            ["osascript", "-e", script], text=True, timeout=2
        ).strip()
    except Exception:
        return ""


def _windows_active_window() -> str:
    try:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd = user32.GetForegroundWindow()
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        return ""


_APP_KEYWORDS = {
    "zoom": ["zoom"],
    "meet": ["meet.google.com", "google meet"],
    "teams": ["microsoft teams", "msteams"],
    "slack": ["slack call", "huddle"],
    "discord": ["discord"],
    "webex": ["webex"],
    "jitsi": ["jitsi"],
}


def detect_source_app(window_title: str) -> str:
    title = (window_title or "").lower()
    for app, keywords in _APP_KEYWORDS.items():
        if any(k in title for k in keywords):
            return app
    return "unknown"
