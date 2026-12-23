"""A recording session: prepare it, wait for Ctrl+C, then close it (transcribe,
diarize, finalize, hand off or summarize)."""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import os
import platform
import signal
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from typing import Any

from .bookmarks import BookmarkListener
from .capture import DualCapture, join_parts, recorded_seconds
from .commands import apply_llm_preset
from .config import (
    Config,
    detect_gpu_info,
    resolve_cpu_threads,
    resolve_device,
    setup_cuda_libs,
)
from .configfile import save_audio_device_names
from .detect import (
    AudioSources,
    detect_audio_sources,
    detect_source_app,
    get_active_window_title,
    is_virtual_monitor,
    list_avfoundation_devices,
    list_pactl_devices,
    probe_avfoundation_device,
    shorten_pactl_name,
)
from .diarize import make_diarizer
from .display import StatusDisplay
from .recording_state import (
    mark_processing,
    mark_recording_start,
    mark_recording_stop,
)
from .storage import SessionWriter, write_metrics
from .transcribe import Transcriber, stream_is_silent


def _apply_llm_preset(cfg: Config, preset_name: str) -> None:
    apply_llm_preset(cfg, preset_name)


def _ask_language(default: str) -> str:
    try:
        raw = input(f"Language (es/en/auto) [{default}]: ").strip().lower()
    except EOFError:
        return default
    return raw if raw in ("es", "en", "auto") else default


def _ask_proper_nouns(cfg: Config) -> None:
    """Optionally ask for proper nouns / terms to improve ASR."""
    try:
        raw = input(
            "Proper nouns / terms (comma-separated, optional): "
        ).strip()
    except EOFError:
        return
    if not raw:
        return
    names = _split_names(raw)
    if names:
        cfg.whisper.proper_nouns = names


# Official defaults that auto-tune is willing to overwrite WHEN the
# user did NOT override them. If we change the dataclass defaults in
# the future, update this list as well so the preset keeps making
# sense.
_WHISPERX_AUTOTUNE_TRIGGERS = {
    "whisper.model_size": "large-v3-turbo",
    "audio.min_silence_ms": 700,
    "audio.max_chunk_ms": 30000,
}


def _skip_live_whisper(args: argparse.Namespace, cfg: Config) -> bool:
    """True when live Whisper would only be throwaway work for WhisperX.

    `--mode single` records master WAVs without VAD chunks. `--diarize whisperx`
    then re-transcribes those WAVs at close and *replaces* every live segment.
    Loading faster-whisper during the session (or for a one-shot pass over the
    masters) only burns VRAM; language for WhisperX comes from `--lang` / config.
    """
    if getattr(args, "record_only", False):
        return True
    return args.mode == "single" and cfg.diarize.backend == "whisperx"


def _apply_whisperx_autotune(
    cfg: Config, printer, *, skip_live: bool = False
) -> None:
    """Apply the `live snappy` preset when backend=whisperx AND the user did not override.

    Rationale: with WhisperX the final `.md` is regenerated at close
    using the full model over the whole WAV, so the LIVE pipeline only needs
    to be "good enough" for on-screen feedback. We drop to `medium` +
    aggressive VAD for 3× responsiveness without affecting the quality
    of the final output.

    When ``skip_live`` is set (``--mode single`` + WhisperX), the live
    model never loads, so we skip the medium/VAD drops and only ensure
    the close re-pass stays on the full model.

    Respects any user override (config.toml or CLI flags):
    if you passed `--model large-v3` with `--diarize whisperx`, it is
    left untouched.
    """
    if cfg.diarize.backend != "whisperx":
        return

    ov = cfg.user_overrides
    applied: list[str] = []

    if not skip_live:
        if ("whisper.model_size" not in ov
                and cfg.whisper.model_size == _WHISPERX_AUTOTUNE_TRIGGERS["whisper.model_size"]):
            cfg.whisper.model_size = "medium"
            applied.append("whisper.model_size: large-v3-turbo → medium")

        if ("audio.min_silence_ms" not in ov
                and cfg.audio.min_silence_ms == _WHISPERX_AUTOTUNE_TRIGGERS["audio.min_silence_ms"]):
            cfg.audio.min_silence_ms = 400
            applied.append("audio.min_silence_ms: 700 → 400")

        if ("audio.max_chunk_ms" not in ov
                and cfg.audio.max_chunk_ms == _WHISPERX_AUTOTUNE_TRIGGERS["audio.max_chunk_ms"]):
            cfg.audio.max_chunk_ms = 10000
            applied.append("audio.max_chunk_ms: 30000 → 10000")

    # Make sure the re-pass uses the full model even if live dropped to medium.
    # If `whisperx.model = "auto"` (default), it inherits
    # `whisper.model_size`, which we just dropped to medium → force the
    # default full model to preserve re-pass quality, which is precisely
    # the preset's rationale.
    if ("diarize.whisperx.model" not in ov
            and cfg.diarize.whisperx.model in ("auto", "")):
        cfg.diarize.whisperx.model = _WHISPERX_AUTOTUNE_TRIGGERS["whisper.model_size"]
        applied.append(f"diarize.whisperx.model: auto → {cfg.diarize.whisperx.model} (full-quality re-pass)")

    if applied:
        if skip_live:
            printer(f"⚡ WhisperX: no live model; close re-pass uses {cfg.diarize.whisperx.model}.")
        else:
            printer("⚡ WhisperX auto-tune: 'live snappy' preset (re-pass at close restores quality).")
        for a in applied:
            printer(f"   • {a}")
        printer(
            "   To disable it, set explicit values in ~/.config/jarvis/config.toml "
            "or via CLI flag."
        )


def _apply_args(cfg: Config, args: argparse.Namespace) -> None:
    ov = cfg.user_overrides
    if args.lang:
        cfg.whisper.language = args.lang
        ov.add("whisper.language")
    if args.me:
        cfg.speakers.me = args.me
        ov.add("speakers.me")
    if args.device:
        cfg.whisper.device = args.device
        ov.add("whisper.device")
    # `--cpu` is a shortcut: it only prevails if the user did not pass an
    # explicit --device. We also propagate it to pyannote to emulate the
    # "no-GPU" experience of a Mac/laptop without NVIDIA (unless the user
    # sets an explicit --diarize-device to something else, in which case
    # that wins).
    if args.cpu and not args.device:
        cfg.whisper.device = "cpu"
        ov.add("whisper.device")
        if not args.diarize_device:
            cfg.diarize.pyannote.device = "cpu"
            ov.add("diarize.pyannote.device")
        # WhisperX (faster-whisper + wav2vec2 + pyannote) uses A LOT of VRAM
        # with large-v3 + batch_size=8 (~6-8 GB). If the user explicitly
        # asked for CPU everywhere, respect it and don't accidentally fall
        # back to CUDA.
        if cfg.diarize.whisperx.device == "auto":
            cfg.diarize.whisperx.device = "cpu"
            ov.add("diarize.whisperx.device")
    if args.compute_type:
        cfg.whisper.compute_type = args.compute_type
        ov.add("whisper.compute_type")
    if args.cpu_threads is not None:
        if args.cpu_threads < 0:
            print("❌ --cpu-threads must be >= 0.")
            sys.exit(2)
        cfg.whisper.cpu_threads = args.cpu_threads
        ov.add("whisper.cpu_threads")
        # Also propagate to pyannote for consistency: if the user asks for
        # N threads on CPU, they'll want it for both Whisper and diarization.
        cfg.diarize.pyannote.cpu_threads = args.cpu_threads
        ov.add("diarize.pyannote.cpu_threads")
    if args.model:
        cfg.whisper.model_size = args.model
        ov.add("whisper.model_size")
    if getattr(args, "whisper_backend", None):
        cfg.whisper.backend = args.whisper_backend
        ov.add("whisper.backend")
    if args.diarize:
        cfg.diarize.backend = args.diarize
        ov.add("diarize.backend")
    if args.num_speakers is not None and args.num_speakers > 0:
        cfg.diarize.pyannote.num_speakers = args.num_speakers
        ov.add("diarize.pyannote.num_speakers")
    if args.min_speakers is not None and args.min_speakers > 0:
        cfg.diarize.pyannote.min_speakers = args.min_speakers
        ov.add("diarize.pyannote.min_speakers")
    if args.max_speakers is not None and args.max_speakers > 0:
        cfg.diarize.pyannote.max_speakers = args.max_speakers
        ov.add("diarize.pyannote.max_speakers")
    if args.diarize_device:
        cfg.diarize.pyannote.device = args.diarize_device
        ov.add("diarize.pyannote.device")

    names: list[str] = list(cfg.whisper.proper_nouns)
    if args.names:
        names.extend(_split_names(args.names))
    if args.names_file:
        try:
            with open(args.names_file, encoding="utf-8") as f:
                for line in f:
                    cleaned = line.strip()
                    if cleaned and not cleaned.startswith("#"):
                        names.append(cleaned)
        except OSError as e:
            print(f"⚠️  Could not read {args.names_file}: {e}")
    # Deduplicate preserving order.
    seen: set[str] = set()
    deduped: list[str] = []
    for n in names:
        if n not in seen:
            seen.add(n)
            deduped.append(n)
    cfg.whisper.proper_nouns = deduped


def _split_names(raw: str) -> list[str]:
    """Accept ',' or ';' as separators and strip whitespace."""
    parts: list[str] = []
    for chunk in raw.replace(";", ",").split(","):
        cleaned = chunk.strip()
        if cleaned:
            parts.append(cleaned)
    return parts


def _print_sources(
    sources: AudioSources, enable_mic: bool = True, enable_system: bool = True
) -> None:
    if enable_mic:
        print(f"🎤 Mic:     {sources.mic_device_name}  [{sources.mic_format}]")
    else:
        print("🎤 Mic:     (disabled: --no-mic)")
    if enable_system:
        print(f"🔊 System:  {sources.monitor_device_name}  [{sources.monitor_format}]")
    else:
        print("🔊 System:  (disabled: --no-system)")


def _print_device_banner(cfg: Config) -> None:
    """Print an info line with the effective device and why it was chosen.

    Call this AFTER `setup_cuda_libs()` so that GPU detection can find
    the CUDA libs. The reason helps the user understand when "auto"
    fell back to CPU (no GPU) vs when they explicitly forced something.

    Whisper-backend aware: when `cfg.whisper.backend` resolves to ``mlx``
    we show the MLX/MPS line up front so users don't get the misleading
    ``cpu · int8`` banner before the ``Loading [mlx-whisper] (mps, ...)``
    line that follows from the Transcriber. We also surface the pyannote
    device so it's obvious whether ALL of the pipeline is on the GPU.
    """
    from .whisper_backends.base import _autodetect_backend

    backend_choice = (cfg.whisper.backend or "auto").strip().lower()
    if backend_choice == "auto":
        backend_choice = _autodetect_backend()

    if backend_choice == "mlx":
        # MLX runs on the Apple Silicon GPU via unified memory. Precision
        # is encoded in the model repo; cpu_threads doesn't apply.
        diar_dev = cfg.diarize.pyannote.device
        if diar_dev == "auto":
            diar_dev = "mps" if cfg.diarize.backend == "pyannote" else "cpu"
        print(
            f"⚙️  Device:  mlx-whisper on mps (Apple Silicon GPU) · "
            f"pyannote on {diar_dev}"
        )
        return

    device, ctype = resolve_device(cfg.whisper)
    requested = cfg.whisper.device  # "auto" | "cuda" | "cpu"

    if device == "cuda":
        gpu_name, vram_mb = detect_gpu_info()
        gpu_desc = gpu_name or "NVIDIA GPU"
        vram_desc = f", {vram_mb // 1024} GB" if vram_mb else ""
        reason = "auto-detected" if requested == "auto" else "forced by --device cuda"
        print(f"⚙️  Device:  cuda · {gpu_desc}{vram_desc} · compute={ctype} ({reason})")
    else:
        threads = resolve_cpu_threads(cfg.whisper)
        if requested == "auto":
            reason = "no NVIDIA GPU available"
        elif requested == "cpu":
            reason = "forced by --cpu / --device cpu"
        else:
            reason = f"resolved from '{requested}'"
        print(f"⚙️  Device:  cpu · {threads} threads · compute={ctype} ({reason})")


def _pick_from(label: str, options: list[str], default: str) -> str | None:
    """Numbered picker for a device. Returns the selected name, or None
    if the user chose the default."""
    if not options:
        print(f"⚠️  No {label}s available.")
        return None
    print(f"\n{label}:")
    for i, opt in enumerate(options, 1):
        mark = "  ← default" if opt == default else ""
        print(f"  [{i}] {shorten_pactl_name(opt)}{mark}")
    while True:
        try:
            raw = input(
                f"{label} [Enter=default, number, or substring]: "
            ).strip()
        except EOFError:
            return None
        if not raw:
            return None
        if raw.isdigit():
            idx = int(raw) - 1
            if 0 <= idx < len(options):
                return options[idx]
            # macOS specs are 0-based device indexes (":N  Name"): when the
            # digit is out of the 1-based menu range, try it as a device index.
            spec = f":{raw}  "
            matches = [o for o in options if o.startswith(spec)]
            if len(matches) == 1:
                return matches[0]
            print(f"  number out of range (1..{len(options)}).")
            continue
        # substring
        needle = raw.lower()
        matches = [o for o in options if needle in o.lower()]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            print("  no matches, try something else.")
            continue
        print("  ambiguous, multiple matches:")
        for m in matches:
            print(f"    {shorten_pactl_name(m)}")
        print("  be more specific or use the number.")


def _interactive_pick_devices(args: argparse.Namespace, cfg=None) -> None:
    """Interactive device selection before a live recording.

    Linux: shows pactl defaults and asks whether to change them.
    macOS: same idea with avfoundation devices, plus a 3s signal test and
    persistence by NAME into config.toml ([audio] mic_device_name /
    monitor_device_name) so the choice survives avfoundation index shifts.

    Skips the side disabled by --no-mic / --no-system. Forced entirely by
    --pick-devices (which also bypasses --no-confirm).
    """
    if args.pick_devices:
        pass  # explicit request: run even with --no-confirm
    elif args.no_confirm:
        return
    if platform.system() == "Linux":
        _interactive_pick_devices_linux(args)
    elif platform.system() == "Darwin":
        _interactive_pick_devices_macos(args, cfg)


def _interactive_pick_devices_linux(args: argparse.Namespace) -> None:
    """If the platform supports it and flags are missing, show defaults and ask
    whether to change them. Modifies args.mic_source / args.monitor_source if
    the user picks something other than the default. Skips the side disabled
    by flags."""
    if platform.system() != "Linux":
        return
    try:
        mics, sinks, default_mic, default_sink = list_pactl_devices()
    except Exception:
        return

    ask_mic = not args.mic_source and not args.no_mic
    ask_mon = not args.monitor_source and not args.no_system
    if not ask_mic and not ask_mon:
        return

    print()
    if ask_mic:
        print(f"🎤 Mic default:   {shorten_pactl_name(default_mic) or '(none)'}")
    if ask_mon:
        print(f"🔊 Sink default:  {shorten_pactl_name(default_sink) or '(none)'}")

    try:
        raw = input("Change devices? [y/N]: ").strip().lower()
    except EOFError:
        return
    if raw not in ("s", "si", "sí", "y", "yes"):
        return

    if ask_mic:
        choice = _pick_from("Mic", mics, default_mic)
        if choice and choice != default_mic:
            args.mic_source = choice
    if ask_mon:
        choice = _pick_from("Sink (for monitor)", sinks, default_sink)
        if choice and choice != default_sink:
            args.monitor_source = choice

    # Persist by NAME (same mechanism as macOS) so the choice survives
    # reboots and new hardware shifting auto-detection.
    if args.mic_source or args.monitor_source:
        try:
            from .configfile import save_audio_device_names as _save

            path = _save(
                mic=args.mic_source or None,
                monitor=args.monitor_source or None,
            )
            saved = []
            if args.mic_source:
                saved.append(f"mic={args.mic_source!r}")
            if args.monitor_source:
                saved.append(f"monitor={args.monitor_source!r}")
            print(f"💾 Saved to {path}: {', '.join(saved)}")
        except OSError as e:
            print(f"⚠️  Could not save the device choice: {e}")


_SILENCE_RMS_F32 = 0.001  # RMS threshold for the 3s device probe


def _make_output_switcher(
    cfg: Config, sources: AudioSources, enable_system: bool
):
    """Build the macOS output switcher for a recording session.

    Only active on macOS, with the system stream enabled, when the monitor
    is a virtual loopback and [audio] auto_switch_output is on. Returns a
    no-op switcher otherwise (start() is then always False).
    """
    from .detect import is_virtual_monitor
    from .macos_audio import SessionOutputSwitcher

    enabled = (
        platform.system() == "Darwin"
        and enable_system
        and cfg.audio.auto_switch_output
        and bool(sources.monitor_device_name)
        and is_virtual_monitor(sources.monitor_device_name)
    )
    return SessionOutputSwitcher(enabled=enabled, printer=print)


def _pick_av_device(
    label: str, devices: list, current_spec: str | None
) -> object | None:
    """Numbered picker over AVDevice audio entries. Returns the chosen
    AVDevice or None (keep default / EOF)."""
    opts = [f":{d.index}  {d.name}" for d in devices]
    default = current_spec if current_spec in opts else opts[0]
    choice = _pick_from(label, opts, default)
    if choice is None:
        return None
    return devices[opts.index(choice)]


def _probe_and_confirm(label: str, dev, allow_silence: bool) -> bool:
    """3s capture test. Returns True when the choice can be accepted."""
    print(f"  🔎 Testing {label} (:{dev.index} {dev.name}) for 3s — speak / play audio now…")
    rms = probe_avfoundation_device(f":{dev.index}", seconds=3.0)
    if rms < 0:
        print(
            "  ❌ ffmpeg could not open the device. Check System Settings → "
            "Privacy & Security → Microphone for your terminal app."
        )
        return False
    if rms < _SILENCE_RMS_F32:
        if allow_silence:
            print(
                f"  ⚠️  Silence (RMS {rms:.4f}) — expected if nothing is playing "
                "through the loopback right now."
            )
            return True
        try:
            raw = input("  ⚠️  No signal. Keep this device anyway? [y/N]: ").strip().lower()
        except EOFError:
            return False
        return raw in ("s", "si", "sí", "y", "yes")
    print(f"  ✅ Signal detected (RMS {rms:.3f}).")
    return True


def _interactive_pick_devices_macos(args: argparse.Namespace, cfg=None) -> None:
    """macOS device picker: list avfoundation audio devices, optionally pick
    mic + loopback, verify with a 3s probe, and persist the choice by NAME."""
    devices = [d for d in list_avfoundation_devices(force=args.pick_devices)
               if d.kind == "audio"]
    if not devices:
        print(
            "⚠️  Could not list avfoundation devices (is ffmpeg installed?). "
            "Continuing with auto-detection."
        )
        return

    mics = [d for d in devices if not is_virtual_monitor(d.name)]
    monitors = [d for d in devices if is_virtual_monitor(d.name)]

    forced = args.pick_devices
    saved_mic = (cfg.audio.mic_device_name if cfg else "") or ""
    saved_mon = (cfg.audio.monitor_device_name if cfg else "") or ""
    ask_mic = bool(mics) and not args.no_mic and (
        forced or (not args.mic_source and not saved_mic)
    )
    ask_mon = bool(monitors) and not args.no_system and (
        forced or (not args.monitor_source and not saved_mon)
    )
    if not ask_mic and not ask_mon:
        return

    print()
    if forced:
        cur_mic = args.mic_source or saved_mic or "(auto :0)"
        cur_mon = args.monitor_source or saved_mon or "(not configured)"
        print(f"🎤 Mic current:     {cur_mic}")
        print(f"🔊 System current:  {cur_mon}")

    if not forced:
        try:
            raw = input("Change devices? [y/N]: ").strip().lower()
        except EOFError:
            return
        if raw not in ("s", "si", "sí", "y", "yes"):
            return

    if not monitors and ask_mon:
        print(
            "⚠️  No virtual loopback detected for system audio. Install: "
            "brew install blackhole-2ch"
        )

    chosen_mic = chosen_mon = None
    if ask_mic:
        while True:
            pick = _pick_av_device("Mic", mics, None)
            if pick is None:
                break
            if _probe_and_confirm("mic", pick, allow_silence=False):
                chosen_mic = pick
                break
    if ask_mon:
        while True:
            pick = _pick_av_device("System audio (loopback)", monitors, None)
            if pick is None:
                break
            if _probe_and_confirm("system audio", pick, allow_silence=True):
                chosen_mon = pick
                break

    if chosen_mic is not None:
        args.mic_source = f":{chosen_mic.index}"
    if chosen_mon is not None:
        args.monitor_source = f":{chosen_mon.index}"

    # Persist by NAME so the choice survives avfoundation index shifts.
    if chosen_mic is not None or chosen_mon is not None:
        try:
            path = save_audio_device_names(
                mic=chosen_mic.name if chosen_mic else None,
                monitor=chosen_mon.name if chosen_mon else None,
            )
            parts = []
            if chosen_mic:
                parts.append(f"mic={chosen_mic.name!r}")
            if chosen_mon:
                parts.append(f"monitor={chosen_mon.name!r}")
            print(f"💾 Saved to {path}: {', '.join(parts)}")
        except OSError as e:
            print(f"⚠️  Could not save the device choice: {e}")


def _apply_record_only(args: argparse.Namespace, cfg: Config) -> None:
    """Client mode: capture only; the server does every model step.

    Sessions go to the client outbox (never to `sessions_dir`, which on the
    PC is where the server puts received sessions), and nothing at close
    may load a model or touch the archive.
    """
    from .remote.settings import load_client_settings

    outbox = load_client_settings(getattr(args, "config", None) and Path(args.config).expanduser()).outbox_dir
    cfg.paths.sessions_dir = outbox
    cfg.paths.audio_archive_dir = None
    cfg.diarize.backend = "noop"
    cfg.diarize.voiceid.enabled = False
    cfg.summarize.auto = False
    args.mode = "single"
    args.auto_summarize = False
    args.no_summarize = True


def _make_master_chunk(path, speaker: str, timestamp: str):
    # Compatibility shim: the real implementation moved to transcribe.py so
    # session recovery can reuse it.
    from .transcribe import make_master_chunk

    return make_master_chunk(path, speaker, timestamp)


def _notify(title: str, msg: str) -> None:
    """Desktop notification, best effort. Never raises."""
    import shutil
    import subprocess

    if shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", "-a", "Jarvis", title, msg],
                check=False, timeout=2,
            )
        except Exception:
            pass


def _maybe_notify(md_path) -> None:
    """Send a desktop notification if a suitable tool is available."""
    import shutil
    import subprocess

    if not md_path:
        return
    msg = f"Transcription ready: {md_path}"
    title = "Jarvis"
    if shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", "-a", "Jarvis", title, msg], check=False, timeout=2
            )
            return
        except Exception:
            pass
    if shutil.which("terminal-notifier"):  # typical on macOS
        try:
            subprocess.run(
                ["terminal-notifier", "-title", title, "-message", msg],
                check=False, timeout=2,
            )
            return
        except Exception:
            pass
    if platform.system() == "Darwin":
        try:
            subprocess.run(
                ["osascript", "-e", f'display notification "{msg}" with title "{title}"'],
                check=False, timeout=2,
            )
        except Exception:
            pass


@dataclass
class RecordingRun:
    """What the close needs from the preparation."""

    args: Any
    cfg: Any
    session_id: Any
    session_dir: Any
    capture: Any
    writer: Any
    transcriber: Any
    printer: Any
    display: Any
    state: Any
    state_stats: Any
    dead_stream: Any
    bookmarks_listener: Any
    output_switcher: Any
    device_preview: Any
    ctype_preview: Any
    make_capture: Any = None  # (part, offset_s) -> a new DualCapture, to resume after a pause
    part: int = 1


def recorded_s(stats: dict) -> float:
    """Seconds of audio recorded so far: pauses are not recorded."""
    if stats["paused_at"] is not None:
        return stats["paused_offset_s"]
    return stats["part_offset_s"] + time.monotonic() - stats["part_started"]


def prepare_recording(args: argparse.Namespace, cfg: Config, resolved: Path | None,
                      file_warnings: list[str]) -> RecordingRun:
    """Config banner, prompts, devices, the session folder, and start the capture."""
    if resolved is not None:
        print(f"📄 Config: {resolved}")
    for w in file_warnings:
        print(f"⚠️  Config: {w}")

    _apply_args(cfg, args)

    if args.record_only:
        _apply_record_only(args, cfg)
    skip_live = _skip_live_whisper(args, cfg)

    # Auto-tune for WhisperX: if backend=whisperx AND the user did not
    # override live params → drop to the medium model + aggressive VAD for
    # responsiveness, backed by a large-v3 re-pass at close. Runs AFTER
    # apply_config_data + _apply_args so we know all overrides. Skipped
    # live drops when skip_live (single + whisperx): no live model loads.
    _apply_whisperx_autotune(cfg, print, skip_live=skip_live)

    if not args.no_confirm and not args.lang:
        cfg.whisper.language = _ask_language(cfg.whisper.language)

    # Only prompt for names if NOTHING defined them: no file, no CLI, no args.
    if (
        not args.no_confirm
        and not args.names
        and not args.names_file
        and not cfg.whisper.proper_nouns
    ):
        _ask_proper_nouns(cfg)

    if not args.no_confirm or args.pick_devices:
        _interactive_pick_devices(args, cfg)

    cuda_paths = setup_cuda_libs()
    if cuda_paths:
        print(f"🔧 CUDA libs added to LD_LIBRARY_PATH ({len(cuda_paths)} paths).")

    # Precedence: CLI flag / picker choice > TOML saved name > env > default.
    mic_override = args.mic_source or cfg.audio.mic_device_name or None
    monitor_override = args.monitor_source or cfg.audio.monitor_device_name or None

    try:
        sources = detect_audio_sources(
            mic_override=mic_override,
            monitor_override=monitor_override,
        )
    except RuntimeError as e:
        print(f"❌ {e}")
        sys.exit(1)
    _print_sources(
        sources,
        enable_mic=not args.no_mic,
        enable_system=not args.no_system,
    )
    _print_device_banner(cfg)

    cfg.paths.ensure()
    session_id = datetime.datetime.now().strftime("session_%Y%m%d_%H%M%S")

    # StatusDisplay is initialized with a getter that watches the live
    # writer/transcriber through a closure.
    state_stats = {
        "started_monotonic": time.monotonic(),
        "writer": None,
        "transcriber": None,
        "capture": None,
        "mode": args.mode,
        "paused_at": None,       # monotonic time of the pause, while paused
        "paused_s": 0.0,
        "part_offset_s": 0.0,    # where the current part starts in the joined audio
        "part_started": time.monotonic(),
        "paused_offset_s": 0.0,  # while paused: where the next part will start
    }

    def _status_line() -> str:
        elapsed = time.monotonic() - state_stats["started_monotonic"]
        writer = state_stats["writer"]
        transcriber = state_stats["transcriber"]
        cap = state_stats["capture"]
        s = writer.stats() if writer else {"total": 0, "you": 0, "others": 0, "low_conf": 0}
        q = transcriber.queue.qsize() if transcriber else 0
        h = int(elapsed // 3600)
        m = int((elapsed % 3600) // 60)
        sec = int(elapsed % 60)
        levels = ""
        if cap is not None:
            try:
                health = cap.audio_health()
                parts = []
                if getattr(cap, "enable_mic", True):
                    parts.append(f"mic={int(health['mic']['recent_rms']):>4d}")
                if getattr(cap, "enable_system", True):
                    parts.append(f"mon={int(health['monitor']['recent_rms']):>4d}")
                if parts:
                    levels = " │ lvl " + " ".join(parts)
            except Exception:
                pass
        if state_stats["paused_at"] is not None:
            p = int(time.monotonic() - state_stats["paused_at"])
            return (f"\033[2m⏸️  PAUSED for {p // 60:02d}:{p % 60:02d} — nothing is recorded"
                    f" (jarvis-record pause to resume)\033[0m")
        return (
            f"\033[2m🔴 {h:02d}:{m:02d}:{sec:02d}\033[0m │ "
            f"q={q} │ segs={s['total']} (you={s['you']}, others={s['others']}) │ "
            f"low-conf={s['low_conf']}{levels}"
        )

    display = StatusDisplay(get_status=_status_line, interval_s=1.0)
    printer = display.println

    # Each session lives in its own folder: sessions_dir/<id>/. We create
    # it before instantiating writer/capture so both write inside.
    session_dir = cfg.paths.ensure_session(session_id)

    # Publish the session id for external callers (launchers pass
    # --session-id-file). Atomic + best-effort: a failure here must never
    # abort a recording. Written immediately (before capture starts) so the
    # id is available even if a later setup step fails.
    if args.session_id_file:
        try:
            _sid_file = Path(args.session_id_file)
            _sid_file.parent.mkdir(parents=True, exist_ok=True)
            _sid_tmp = _sid_file.with_suffix(_sid_file.suffix + ".tmp")
            _sid_tmp.write_text(session_id, encoding="utf-8")
            _sid_tmp.replace(_sid_file)
        except OSError:
            pass

    writer = SessionWriter(
        session_dir, session_id, cfg.paths.log_dir, printer=printer,
        me_name=cfg.speakers.me,
    )
    transcriber = None
    if not skip_live:
        transcriber = Transcriber(cfg.whisper, writer.add_segment, printer=printer)
    state_stats["writer"] = writer
    state_stats["transcriber"] = transcriber

    window_title = get_active_window_title()
    device_preview, ctype_preview = resolve_device(cfg.whisper)
    writer.set_metadata(
        started_at=datetime.datetime.now().isoformat(timespec="seconds"),
        language=cfg.whisper.language,
        model=cfg.whisper.model_size,
        platform=f"{platform.system()} {platform.release()}",
        source_app=detect_source_app(window_title),
        window_title=window_title,
        meeting_title=args.title or "",
        mic_device=sources.mic_device_name,
        monitor_device=sources.monitor_device_name,
        device=device_preview,
        compute_type=ctype_preview,
        mode=args.mode,
        proper_nouns=list(cfg.whisper.proper_nouns),
    )

    enable_mic = not args.no_mic
    enable_system = not args.no_system
    dead_stream: dict = {}

    def _on_dead_stream(label: str, info: dict) -> None:
        """The monitor is writing exact zeros while the mic is loud.

        The whole meeting is still being recorded, so this warns rather than
        aborts — the mic half is salvageable and the cause is often fixable
        mid-call (wrong output device, dead loopback).
        """
        dead_stream.update(info)
        dev = info.get("monitor_device", "")
        msg = (
            f"No system audio for {info.get('monitor_zero_s', 0):.0f}s while "
            f"you were speaking. The meeting is still recording your mic, but "
            f"nobody else will be transcribed."
        )
        printer(f"⚠️  {msg}")
        if dev:
            printer(f"   monitored: {dev}")
        _notify(
            "Jarvis — no system audio",
            msg + (" — is the call routed to this device?" if dev else ""),
        )

    def make_capture(part: int, offset_s: float) -> DualCapture:
        def on_chunk(chunk) -> None:
            if transcriber is not None:  # a later part's times start where the audio so far ends
                transcriber.submit(dataclasses.replace(chunk, offset_s=chunk.offset_s + offset_s))
        return DualCapture(
            sources=sources,
            audio_cfg=cfg.audio,
            session_dir=session_dir,
            session_id=session_id,
            temp_dir=cfg.paths.temp_dir,
            on_chunk=on_chunk,
            chunking=(args.mode == "batch" and not skip_live),
            enable_mic=enable_mic,
            enable_system=enable_system,
            on_dead_stream=_on_dead_stream if enable_system else None,
            part=part,
        )

    capture = make_capture(1, 0.0)

    state: dict[str, Any] = {"running": True, "paused": False, "request": None}

    def handler(signum, frame):
        if not state["running"]:
            print("\n⚠️  Forced exit.")
            sys.exit(1)
        print("\n⏹️  Stopping recording...")
        state["running"] = False

    signal.signal(signal.SIGINT, handler)
    # Closing the terminal (SIGHUP) or `kill` (SIGTERM) must also stop
    # ffmpeg and finalize the session, not leave it recording.
    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGHUP, handler)

    if transcriber is not None:
        transcriber.start()
    state_stats["started_monotonic"] = state_stats["part_started"] = time.monotonic()
    output_switcher = _make_output_switcher(cfg, sources, enable_system)
    try:
        output_switcher.start()
        capture.start()
    except FileNotFoundError:
        output_switcher.stop()
        print("❌ ffmpeg not found in PATH. Install it and retry.")
        if transcriber is not None:
            transcriber.shutdown(timeout=5)
        sys.exit(1)
    except RuntimeError as e:
        output_switcher.stop()
        print(f"❌ {e}")
        if transcriber is not None:
            transcriber.shutdown(timeout=5)
        sys.exit(1)

    state_stats["capture"] = capture
    writer.set_metadata(system_output_switched=output_switcher.active)
    mark_recording_start(session_id, mode=args.mode)
    if skip_live:
        print("🎚️  Mode:   SINGLE (record only; WhisperX transcribes at close)")
    else:
        print(f"🎚️  Mode:   {args.mode.upper()}")
    print(f"🌐 Language: {cfg.whisper.language}")
    # Only when pre-set via --title: it also means the closing title prompt
    # is suppressed, so showing it here is the one chance to catch a wrong one.
    if args.title:
        print(f"📝 Title:    {args.title}")
    streams = []
    if enable_mic:
        streams.append("mic (you)")
    if enable_system:
        streams.append("system (others)")
    print(f"🎛️  Streams: {' + '.join(streams)}")
    if cfg.whisper.proper_nouns:
        preview = ", ".join(cfg.whisper.proper_nouns[:8])
        more = "" if len(cfg.whisper.proper_nouns) <= 8 else f" (+{len(cfg.whisper.proper_nouns) - 8})"
        print(f"🏷️  Names:  {preview}{more}")
    print("🔴 Recording... (Ctrl+C to stop · `jarvis-record pause` pauses and resumes)")
    display.start()

    def _on_bookmark(label: str) -> None:
        writer.add_bookmark(label=label, offset_s=recorded_s(state_stats))

    bookmarks_listener = BookmarkListener(
        on_bookmark=_on_bookmark, printer=printer,
        on_command=lambda cmd: state.__setitem__("request", cmd),  # the main loop acts on it
    )
    bookmarks_listener.start()

    # Stream health-check: at 3 s, only INFO (streams may legitimately be
    # silent if the call hasn't started). At 60 s, lazy check: if the mic
    # has captured a real signal but the monitor is still silent, THAT is
    # a "wrong sink" signal. The discrepancy heuristic only applies if
    # BOTH streams are active.
    def _audio_health_threads() -> None:
        time.sleep(3.0)
        if not state["running"]:
            return
        h = capture.audio_health()
        parts = []
        if enable_mic:
            parts.append(f"mic peak={int(h['mic']['peak_rms'])}")
        if enable_system:
            parts.append(f"monitor peak={int(h['monitor']['peak_rms'])}")
        printer(
            f"🎚️  Streams connected at 3s: {' '.join(parts)} "
            f"(levels change; check the status bar for the live value)."
        )

        if not (enable_mic and enable_system):
            return  # No possible discrepancy if one side is disabled.

        # Lazy warning: wait a total of 60 s and check for real discrepancy.
        warned = False
        deadline = time.monotonic() + 57.0  # 3 + 57 = 60 from start
        while time.monotonic() < deadline and state["running"]:
            time.sleep(2.0)
            h = capture.audio_health()
            mic_active = h["mic"]["active_s"]
            mon_active = h["monitor"]["active_s"]
            # We only warn if the mic shows real signal (≥ 5 s accumulated)
            # and the monitor is still nearly dead (< 0.5 s accumulated).
            if not warned and mic_active >= 5.0 and mon_active < 0.5:
                warned = True
                printer(
                    f"⚠️  Mic has activity ({mic_active:.1f}s) but monitor is still "
                    f"silent ({mon_active:.1f}s). If you expected to hear the other "
                    f"side of the call through this PC, the monitor is probably "
                    f"pointed at the wrong sink. Use --list-sources / --monitor-source."
                )
                # Don't return: keep watching in case it starts later.

    Thread(target=_audio_health_threads, daemon=True, name="audio-health").start()
    return RecordingRun(args=args, cfg=cfg, session_id=session_id, session_dir=session_dir, capture=capture, writer=writer, transcriber=transcriber, printer=printer, display=display, state=state, state_stats=state_stats, dead_stream=dead_stream, bookmarks_listener=bookmarks_listener, output_switcher=output_switcher, device_preview=device_preview, ctype_preview=ctype_preview, make_capture=make_capture)


PAUSE_REMINDER_S = 600


def set_paused(run: RecordingRun, request: str) -> None:
    """Pause ("pause"), resume ("resume") or flip ("toggle") the recording.

    A pause stops both ffmpeg processes, so nothing is recorded; resuming
    starts new ones writing part files, joined to the masters at close.
    """
    st, stats = run.state, run.state_stats
    want = not st["paused"] if request == "toggle" else request == "pause"
    if want == st["paused"]:
        return
    if want:
        run.capture.stop()
        # The files, not the clock: a stop drops the ~1-3 s the noise filters hold.
        stats["paused_offset_s"] = recorded_seconds(run.session_dir, run.session_id)
        stats["paused_at"] = time.monotonic()
        st["paused"] = True
        run.printer("⏸️  Paused: nothing is recorded until you resume (`jarvis-record pause` again).")
        _notify("Jarvis — paused", "Nothing is recorded until you resume.")
        return
    offset = stats["paused_offset_s"]
    capture = run.make_capture(run.part + 1, offset)
    try:
        capture.start()
    except (RuntimeError, FileNotFoundError) as e:
        run.printer(f"❌ Could not resume, still paused: {e}")
        _notify("Jarvis — could not resume", "Still paused. Try again, or stop the recording.")
        return
    paused_for = time.monotonic() - stats["paused_at"]
    run.capture, stats["capture"], run.part = capture, capture, run.part + 1
    stats.update(paused_at=None, paused_s=stats["paused_s"] + paused_for,
                 part_offset_s=offset, part_started=time.monotonic())
    st["paused"] = False
    took = f"{paused_for:.0f} s" if paused_for < 60 else f"{paused_for / 60:.0f} min"
    run.writer.add_bookmark(label=f"⏸️ paused {took}", offset_s=offset)
    run.printer(f"▶️  Recording again (paused {took}).")
    _notify("Jarvis — recording", "Recording again.")


def run_recording(run: RecordingRun) -> None:
    """Wait until Ctrl+C or the capture ends; act on pause requests."""
    touched = reminded = 0.0
    while run.state["running"] and (run.state["paused"] or run.capture.is_alive()):
        request, run.state["request"] = run.state["request"], None
        if request:
            set_paused(run, request)
        if run.state["paused"]:
            now = time.monotonic()
            if now - touched >= 60:
                # The client agent sends a session whose files stop changing for
                # 10 min; a long pause must not look like a finished recording.
                for p in run.capture.masters.values():
                    if p.exists():
                        os.utime(p)
                touched = now
            if now - max(reminded, run.state_stats["paused_at"]) >= PAUSE_REMINDER_S:
                _notify("Jarvis — still paused",
                        f"Paused for {(now - run.state_stats['paused_at']) / 60:.0f} min. "
                        "`jarvis-record pause` resumes.")
                reminded = now
        time.sleep(0.5)


def finish_recording(run: RecordingRun) -> None:
    """Close the session. Runs from `finally`, so a Ctrl+C that lands before it starts
    still closes it. One during the close aborts it ("Forced exit"); in client mode
    the WAVs stay in the outbox, and `pack()` (the agent or `push`) sends them later."""
    args = run.args
    cfg = run.cfg
    session_id = run.session_id
    session_dir = run.session_dir
    capture = run.capture
    writer = run.writer
    transcriber = run.transcriber
    printer = run.printer
    display = run.display
    state_stats = run.state_stats
    dead_stream = run.dead_stream
    bookmarks_listener = run.bookmarks_listener
    output_switcher = run.output_switcher
    device_preview = run.device_preview
    ctype_preview = run.ctype_preview
    # Capture is done; switch the Waybar indicator to "processing" while
    # we transcribe/diarize, then clear it at the very end of this block.
    mark_processing()
    bookmarks_listener.stop()
    display.stop()
    capture.stop()
    duration = recorded_s(state_stats)
    if join_parts(session_dir, session_id):
        printer(f"🧩 Joined the {run.part} recorded parts (paused {state_stats['paused_s'] / 60:.1f} min in all).")
        duration = recorded_seconds(session_dir, session_id)
        writer.set_metadata(paused_s=round(state_stats["paused_s"], 1))
    # Restore the user's original system output BEFORE the (potentially
    # long) diarization/summarize post-processing.
    output_switcher.stop()

    # Single mode without WhisperX: transcribe the masters now.
    # With WhisperX, skip this pass — the diarizer re-transcribes both
    # WAVs and replaces every segment, so a live model would only waste GPU.
    if transcriber is not None:
        if args.mode == "single":
            ts = datetime.datetime.now().strftime("%H:%M:%S")
            for speaker, path in capture.masters.items():
                if not (path.exists() and path.stat().st_size > 44):
                    continue
                # Hallucination guard: a fully silent stream makes small
                # models emit confident nonsense in bursts. Skip it.
                if stream_is_silent(path, silence_rms=cfg.audio.silence_rms):
                    printer(f"⏭️  {speaker} master is silent — skipped (hallucination guard)")
                    continue
                printer(f"💾 Transcribing master ({speaker}): {path.name}")
                transcriber.submit(_make_master_chunk(path, speaker, ts))

        if not transcriber.queue.empty():
            printer(f"⏳ Processing {transcriber.queue.qsize()} remaining fragment(s)...")
        transcriber.wait_drain()
        transcriber.shutdown()

    writer.set_metadata(
        ended_at=datetime.datetime.now().isoformat(timespec="seconds"),
        duration_s=duration,
        device=transcriber.device if transcriber is not None else device_preview,
        compute_type=(
            transcriber.compute_type if transcriber is not None else ctype_preview
        ),
        diarize_backend=cfg.diarize.backend,
    )

    # Diarization hook: mutates `writer.segments` by adding speaker_id and
    # populates writer.speakers. Today NoopDiarizer does nothing.
    #
    # For backend=whisperx: re-transcribes BOTH WAVs (mic + others) with
    # WhisperX and completely replaces writer.segments. The live streaming
    # was only visual feedback during recording; the final output is
    # always produced by WhisperX. This unifies behavior with
    # `--reprocess-whisperx` (produces equivalent output).
    #
    # For backend=pyannote: keeps the segments from the live pipeline and
    # only replaces the `others` with pyannote diarization (legacy
    # behavior: pyannote does not re-transcribe, only assigns speaker_id).
    try:
        diarizer = make_diarizer(
            cfg.diarize.backend,
            pyannote_cfg=cfg.diarize.pyannote,
            whisperx_cfg=cfg.diarize.whisperx,
            whisper_cfg=cfg.whisper,
            voiceid_cfg=cfg.diarize.voiceid,
        )
        others_path = capture.masters.get("others")
        mic_path = capture.masters.get("you")
        has_audio = (others_path is not None and others_path.exists()) or (
            mic_path is not None and mic_path.exists()
        )
        if diarizer.enabled and has_audio:
            # Free the live model's VRAM BEFORE the diarizer loads its
            # own. Critical for WhisperX on CUDA: live large-v3 (~3 GB) +
            # WhisperX large-v3 (~6 GB) + pyannote (~1 GB) does not fit
            # on a 4070 (12 GB) if we don't unload first.
            if transcriber is not None and cfg.diarize.backend in ("whisperx", "pyannote"):
                freed = transcriber.unload()
                if freed.get("freed_mb", 0) > 50:
                    printer(
                        f"🧹 Live Whisper model unloaded "
                        f"({freed['freed_mb']:.0f} MB of VRAM freed)."
                    )

            if cfg.diarize.backend == "whisperx":
                # Language: majority of the live corpus if we transcribed
                # during the session; otherwise --lang / config (jarvis-record
                # always passes --lang en). `auto` with no live segments → en.
                lang_counts = Counter(s.lang for s in writer.segments if s.lang)
                if lang_counts:
                    lang, _ = lang_counts.most_common(1)[0]
                else:
                    lang = cfg.whisper.language or "en"
                if lang == "auto":
                    lang = "en"
                printer(
                    f"🗣️  WhisperX: reprocessing the full session "
                    f"(mic + others) with lang='{lang}'..."
                )
                from .reprocess import run_whisperx_on_session_wavs, set_asr_context

                set_asr_context(diarizer, cfg)  # type: ignore[arg-type]
                result = run_whisperx_on_session_wavs(
                    diarizer=diarizer,  # type: ignore[arg-type]
                    mic_wav=mic_path,
                    others_wav=others_path,
                    lang=lang,
                    printer=printer,
                )
                if result is not None:
                    new_segments, new_profiles = result
                    # Replace EVERYTHING: live was only visual feedback;
                    # the final output is produced by WhisperX over the WAVs.
                    writer.segments = new_segments
                    writer.set_speakers(new_profiles)
                    # Write speakers.toml template (does not overwrite if it exists).
                    from .diarize import write_speakers_template
                    write_speakers_template(
                        session_dir, session_id, new_profiles,
                    )
                    named = sum(1 for s in new_profiles if s.name)
                    if named:
                        printer(
                            f"✓ WhisperX complete: {len(new_profiles)} speaker(s), "
                            f"{named} named from speakers.toml."
                        )
                    else:
                        printer(
                            f"✓ WhisperX complete: {len(new_profiles)} speaker(s) "
                            f"detected. Template `<session>.speakers.toml` "
                            f"created so you can assign names. Run:\n"
                            f"    ./jarvis-cli --label-speakers {session_id}   "
                            f"(interactive, recommended)\n"
                            f"  or edit the .toml by hand and run:\n"
                            f"    ./jarvis-cli --re-finalize {session_id}"
                        )
                else:
                    printer(
                        "⚠️  WhisperX failed; preserving segments "
                        "from the live pipeline as fallback."
                    )
            else:
                # Pyannote backend (or any other legacy): only diarizes
                # `others`, keeps the live segments as the text source.
                printer(f"🗣️  Diarizing with backend '{cfg.diarize.backend}'...")
                speakers = diarizer.diarize(
                    audio_path=others_path,
                    segments=writer.segments,
                    speaker_role="others",
                )
                writer.set_speakers(speakers)
                named = sum(1 for s in speakers if s.name)
                if named:
                    printer(
                        f"✓ Diarization complete: {len(speakers)} speaker(s) "
                        f"detected, {named} named from speakers.toml."
                    )
                else:
                    printer(
                        f"✓ Diarization complete: {len(speakers)} speaker(s) "
                        f"detected. Template `<session>.speakers.toml` "
                        f"created so you can assign names. Run:\n"
                        f"    ./jarvis-cli --label-speakers {session_id}   "
                        f"(interactive, recommended)\n"
                        f"  or edit the .toml by hand and run:\n"
                        f"    ./jarvis-cli --re-finalize {session_id}"
                    )

            # Voice fingerprinting (§3.9 Block B): match the just-detected
            # SPEAKER_XX against the cross-session voice store and pre-fill
            # `<id>.speakers.toml`. Backend/device agnostic: it embeds the
            # `others.wav` produced by whichever diarizer (pyannote/whisperx)
            # just ran. No-op until the store has at least one enrolled
            # person. Per-run override via `--voiceid on|off`.
            voiceid_on = cfg.diarize.voiceid.enabled
            if getattr(args, "voiceid", None) == "on":
                voiceid_on = True
            elif getattr(args, "voiceid", None) == "off":
                voiceid_on = False
            if voiceid_on and writer.speakers:
                try:
                    from .voiceid import auto_match_session

                    auto_match_session(
                        cfg,
                        session_dir,
                        session_id,
                        writer.speakers,
                        segments=writer.segments,
                        printer=printer,
                    )
                except Exception as e:
                    printer(f"⚠️  Voice fingerprinting skipped: {e}")
    except Exception as e:
        printer(f"⚠️  Diarization failed (continuing without it): {e}")

    # Optional end-of-session title prompt (opt-in via `[ui]
    # prompt_title_at_close = true` in the TOML). The recording / display
    # threads are already stopped by this point, so stdin is free and the
    # status bar won't fight with `input()`. We only ask when:
    #   - the user enabled the feature in config,
    #   - they didn't already pass `--title "..."` (CLI wins),
    #   - stdin is a real TTY (skip on cron / piped / hotkey-launched runs),
    # and we wrap input() in try/except so KeyboardInterrupt or EOF at the
    # prompt doesn't abort the session — outputs would still be written.
    if (
        cfg.ui.prompt_title_at_close
        and not (writer.metadata.get("meeting_title") or "").strip()
        and sys.stdin.isatty()
    ):
        # Belt-and-suspenders: even though capture/WhisperX subprocesses
        # now run with `stdin=DEVNULL`, anything else that touches the TTY
        # during the session (a misbehaving lib, a child spawned via a
        # hotkey, etc.) can leave it in raw mode. Symptom would be exactly
        # the bug we're guarding against: at this prompt, typed chars
        # don't echo and Enter doesn't submit. So we (1) re-enable
        # ICANON/ECHO/ICRNL, (2) flush any stale bytes that may have been
        # buffered while the TTY was non-canonical, and (3) swap the
        # recording's SIGINT handler for the default one so Ctrl+C here
        # raises KeyboardInterrupt cleanly (caught below) instead of
        # taking the "Forced exit" path that aborts the session — outputs
        # still get written after we leave this block.
        from .label_speakers import _ensure_cooked_tty
        _ensure_cooked_tty()
        try:
            import termios
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        except Exception:
            pass
        prev_sigint = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            printer("")
            printer("📝 What was this meeting about? (Enter to skip)")
            try:
                title_input = input("   Title: ").strip()
            except (EOFError, KeyboardInterrupt):
                title_input = ""
                printer("")  # newline after a possible ^C
            if title_input:
                writer.set_metadata(meeting_title=title_input)
                printer(f'   → saved as "{title_input}"')
        finally:
            signal.signal(signal.SIGINT, prev_sigint)

    outputs = writer.finalize()

    # Quality metrics (independent of finalize() so we don't break
    # the flow if the writer fails; these need capture+transcriber
    # already stopped, which is why they go here and not in SessionWriter).
    try:
        metrics_path = write_metrics(
            path=session_dir / f"{session_id}.metrics.json",
            segments=writer.segments,
            capture_metrics=capture.metrics(),  # shortcut: after a pause, the last part's only; sum the parts if these are ever read
            transcriber_metrics=(
                transcriber.metrics() if transcriber is not None else {}
            ),
            session_id=session_id,
            duration_s=duration,
            whisperx_timings=getattr(diarizer, "timings", None),
            master_wavs=dict(capture.masters),
            audio_cfg=cfg.audio,
            dead_stream=dead_stream or None,
        )
        outputs["metrics"] = metrics_path
    except Exception as e:
        printer(f"⚠️  Could not write metrics.json: {e}")

    if outputs:
        print("📦 Session saved:")
        for kind, path in outputs.items():
            print(f"   • {kind}: {path}")
    # Masters
    for speaker, path in capture.masters.items():
        if path.exists():
            print(f"   • wav.{speaker}: {path}")

    if not args.record_only:
        _maybe_notify(outputs.get("md"))

    # Auto-trigger §5.18 post-session summarize pipeline, inline.
    # Default OFF; opt in either GLOBALLY (`[summarize] auto = true`)
    # or PER-RUN (`--auto-summarize`). The recommended flow is manual:
    # label speakers → re-finalize → summarize, so the LLM sees real
    # names instead of SPEAKER_XX. --auto-summarize wins over
    # --no-summarize (explicit per-run wins over global opt-out).
    will_auto_summarize = not args.record_only and (
        args.auto_summarize
        or (cfg.summarize.auto and not args.no_summarize)
    )
    if args.record_only:
        from .remote.client import hand_off

        hand_off(session_dir, session_id, printer=printer,
                 config_path=getattr(args, "config", None) and Path(args.config).expanduser())
    elif not will_auto_summarize:
        printer("")
        printer("➡️  Next steps (manual):")
        printer("   1) Label speakers (interactive, recommended):")
        printer(f"        ./jarvis-cli --label-speakers {session_id}")
        printer("   2) Regenerate transcript with real names:")
        printer(f"        ./jarvis-cli --re-finalize {session_id}")
        printer("   3) Run AI summary (decisions + action items):")
        printer(f"        ./jarvis-cli --summarize {session_id}")
        printer("   (To auto-run the summary at session close, set "
                "`[summarize] auto = true` in ~/.config/jarvis/config.toml)")
    if will_auto_summarize:
        try:
            from .llm import (
                LLMAuthError,
                LLMConfigError,
                LLMError,
                LLMRateLimitError,
                LLMTransportError,
            )
            from .pipelines.summarize import (
                SummarizeError,
                summarize_session,
            )

            if args.llm_preset:
                try:
                    _apply_llm_preset(cfg, args.llm_preset)
                except KeyError as e:
                    printer(f"⚠️  LLM preset: {e.args[0] if e.args else e}")
            summarize_session(cfg, session_id, printer=printer)
        except FileNotFoundError as e:
            printer(f"⚠️  Skip summarize: {e}")
        except SummarizeError as e:
            printer(f"⚠️  Skip summarize: {e}")
        except LLMAuthError as e:
            printer(
                f"⚠️  Skip summarize (no LLM credentials): {e}\n"
                f"   Run later with: ./jarvis-cli --summarize {session_id}"
            )
        except LLMConfigError as e:
            printer(f"⚠️  Skip summarize (config): {e}")
        except (LLMRateLimitError, LLMTransportError) as e:
            printer(
                f"⚠️  Skip summarize (provider): {e}\n"
                f"   Re-run later with: ./jarvis-cli --summarize {session_id}"
            )
        except LLMError as e:
            printer(f"⚠️  Skip summarize: {e}")
    if cfg.paths.audio_archive_dir is not None:
        try:
            from .commands.sessions import archive_session_audio

            res = archive_session_audio(cfg)
            if res["archived"] or res["failed"]:
                printer(f"🗄  Audio archived: {len(res['archived'])} old session(s), "
                        f"{len(res['failed'])} failed (WAVs kept).")
        except Exception as e:  # noqa: BLE001 - archiving must never break a session close
            printer(f"⚠️  Audio archive skipped: {e}")
    mark_recording_stop()
    print("✅ Jarvis offline.")
