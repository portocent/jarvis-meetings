"""Detección de dispositivos de audio y contexto de ventana, cross-platform.

Linux: PipeWire/PulseAudio vía `pactl`. Window via `hyprctl`, `swaymsg`, `xdotool`.
macOS: avfoundation; el sistema requiere un dispositivo virtual (ej. BlackHole)
   indicado por la variable JARVIS_MONITOR (ej. ":1").
Windows: dshow; usa JARVIS_MIC / JARVIS_MONITOR para overrides.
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
    """Detecta los dispositivos de mic + monitor del sistema.

    Si `mic_override` / `monitor_override` están presentes se usan tal cual,
    saltando la auto-detección. Útil para multi-sink/Bluetooth/etc.
    """
    if SYSTEM == "Linux":
        return _linux_sources(mic_override, monitor_override)
    if SYSTEM == "Darwin":
        return _macos_sources(mic_override, monitor_override)
    if SYSTEM == "Windows":
        return _windows_sources(mic_override, monitor_override)
    raise RuntimeError(f"Plataforma no soportada: {SYSTEM}")


def list_pactl_devices() -> tuple[list[str], list[str], str, str]:
    """Devuelve `(mics, sinks, default_mic, default_sink)` para Linux.

    `mics` excluye los `.monitor`. Sirve de base al picker interactivo y al
    sistema de overrides. En otras plataformas lanza NotImplementedError.
    """
    if SYSTEM != "Linux":
        raise NotImplementedError(
            "Listado de dispositivos sólo implementado para Linux. "
            "En macOS/Windows usa `ffmpeg -list_devices` y JARVIS_MIC/JARVIS_MONITOR."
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
    """Versión legible de un nombre pactl para mostrar al usuario."""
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
    """Devuelve un volcado legible de los dispositivos de audio disponibles."""
    if SYSTEM == "Linux":
        return _linux_list_devices()
    if SYSTEM == "Darwin":
        return (
            "macOS: ejecuta\n"
            "    ffmpeg -f avfoundation -list_devices true -i \"\"\n"
            "y exporta JARVIS_MIC / JARVIS_MONITOR o usa --mic-source / --monitor-source."
        )
    if SYSTEM == "Windows":
        return (
            "Windows: ejecuta\n"
            "    ffmpeg -f dshow -list_devices true -i dummy\n"
            "y exporta JARVIS_MIC / JARVIS_MONITOR o usa --mic-source / --monitor-source."
        )
    return f"Plataforma no soportada: {SYSTEM}"


def _linux_list_devices() -> str:
    if not shutil.which("pactl"):
        return "pactl no encontrado. Instala PipeWire o PulseAudio."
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
        return f"pactl falló: {e}"

    out_lines.append("=== Sinks (salidas; el monitor de uno será 'others') ===")
    for line in sinks:
        cols = line.split("\t")
        if len(cols) < 2:
            continue
        name = cols[1]
        mark = "  * " if name == default_sink else "    "
        out_lines.append(f"{mark}{name}")
        out_lines.append(f"      monitor: {name}.monitor")

    out_lines.append("")
    out_lines.append("=== Sources (entradas reales; serían 'mic') ===")
    for line in sources:
        cols = line.split("\t")
        if len(cols) < 2:
            continue
        name = cols[1]
        # Filtrar monitors para que la lista de "mic candidates" no esté llena de ruido
        is_monitor = name.endswith(".monitor")
        mark = "  * " if name == default_source else "    "
        suffix = "  [monitor — NO usar como --mic-source]" if is_monitor else ""
        out_lines.append(f"{mark}{name}{suffix}")

    out_lines.append("")
    out_lines.append("Uso:")
    out_lines.append("  --mic-source NAME       sobreescribe el mic")
    out_lines.append("  --monitor-source NAME   sobreescribe el monitor del sistema")
    out_lines.append("  (sin overrides usa los marcados con *)")
    return "\n".join(out_lines)


def _linux_sources(
    mic_override: str | None = None,
    monitor_override: str | None = None,
) -> AudioSources:
    if not shutil.which("pactl"):
        raise RuntimeError("pactl no encontrado. Instala PipeWire o PulseAudio.")
    try:
        sink = subprocess.check_output(["pactl", "get-default-sink"], text=True).strip()
        source = subprocess.check_output(["pactl", "get-default-source"], text=True).strip()
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"pactl falló: {e}") from e

    if not sink or not source:
        raise RuntimeError("No se pudo determinar el sink/source por defecto en pactl.")

    sinks = _list_pactl("sinks")
    sources = _list_pactl("sources")
    mic_sources = [s for s in sources if not s.endswith(".monitor")]

    if mic_override:
        mic = _resolve_pactl_name(mic_override, mic_sources, kind="mic source")
    else:
        mic = source

    if monitor_override:
        # El override puede ser:
        #   - un monitor ya con `.monitor` (lo usamos tal cual)
        #   - el nombre exacto de un sink (le añadimos `.monitor`)
        #   - un substring case-insensitive que matchee un sink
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
    """Lista nombres cortos de sinks/sources via `pactl list <kind> short`."""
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
    """Devuelve el nombre completo del device según `value`.

    Si `value` ya está en `candidates` (match exacto) lo devuelve tal cual.
    Si no, intenta substring case-insensitive sobre `candidates`.
    Si encuentra exactamente uno, lo devuelve.
    Si encuentra varios o ninguno, lanza RuntimeError con la lista de opciones.
    """
    if value in candidates:
        return value
    needle = value.lower()
    matches = [c for c in candidates if needle in c.lower()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) == 0:
        listed = "\n  ".join(candidates) or "(ninguno)"
        raise RuntimeError(
            f"'{value}' no coincide con ningún {kind}.\n"
            f"Opciones disponibles:\n  {listed}"
        )
    listed = "\n  ".join(matches)
    raise RuntimeError(
        f"'{value}' coincide con varios {kind}s (ambiguo):\n  {listed}\n"
        f"Sé más específico o pasa el nombre exacto."
    )


def _macos_sources(
    mic_override: str | None = None,
    monitor_override: str | None = None,
) -> AudioSources:
    mic = mic_override or os.environ.get("JARVIS_MIC", ":0")
    monitor = monitor_override or os.environ.get("JARVIS_MONITOR")
    if not monitor:
        raise RuntimeError(
            "En macOS necesitas un dispositivo virtual para capturar el audio del sistema "
            "(p.ej. BlackHole 2ch). Exporta JARVIS_MONITOR=:<index> con el índice de avfoundation "
            "o usa --monitor-source. Lista dispositivos con --list-sources."
        )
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
            "En Windows define JARVIS_MIC y JARVIS_MONITOR (env o --mic-source/--monitor-source) "
            "con nombres de dispositivos dshow. Lista con --list-sources."
        )
    return AudioSources(
        mic_input=mic, mic_format="dshow",
        monitor_input=monitor, monitor_format="dshow",
        mic_device_name=mic, monitor_device_name=monitor,
    )


# ---------------------------------------------------------------------------
# Ventana activa / app de origen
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
