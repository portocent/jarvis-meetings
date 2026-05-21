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
import shutil
import subprocess
from dataclasses import dataclass

SYSTEM = platform.system()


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
        return (
            "macOS: run\n"
            "    ffmpeg -f avfoundation -list_devices true -i \"\"\n"
            "Use the index from **AVFoundation audio devices** (not the video/camera list).\n"
            "Set e.g.  export JARVIS_MONITOR=\":2\"   (leading colon = audio only; bare \"2\" "
            "selects a camera and breaks ffmpeg).\n"
            "Same for the mic:  export JARVIS_MIC=\":0\"  or --mic-source \":0\"."
        )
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


def _macos_sources(
    mic_override: str | None = None,
    monitor_override: str | None = None,
) -> AudioSources:
    mic = mic_override or os.environ.get("JARVIS_MIC", ":0")
    monitor = monitor_override or os.environ.get("JARVIS_MONITOR")
    if not monitor:
        raise RuntimeError(
            "On macOS you need a virtual device to capture system audio "
            "(e.g. BlackHole 2ch). Export JARVIS_MONITOR=:<index> with the avfoundation index "
            "or use --monitor-source. List devices with --list-sources."
        )
    mic = _macos_avfoundation_audio_spec(mic)
    monitor = _macos_avfoundation_audio_spec(monitor)
    return AudioSources(
        mic_input=mic, mic_format="avfoundation",
        monitor_input=monitor, monitor_format="avfoundation",
        mic_device_name=mic, monitor_device_name=monitor,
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
        from ctypes import wintypes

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
