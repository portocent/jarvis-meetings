"""macOS device selection: avfoundation parsing, name resolution and
config persistence ([audio] mic_device_name / monitor_device_name)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from jarvis import detect
from jarvis.configfile import load_config_file, save_audio_device_names


@pytest.fixture(autouse=True)
def _force_darwin(monkeypatch):
    # detect.py captures SYSTEM at import time; on Linux CI these tests
    # would otherwise take the pactl branch of list_audio_devices().
    monkeypatch.setattr(detect, "SYSTEM", "Darwin")

FFMPEG7_STDERR = """\
ffmpeg version 7.1.1 Copyright (c) 2000-2024 the FFmpeg developers
Input #0, avfoundation, from '':
[AVFoundation indev @ 0x600001d1c0c0] AVFoundation video devices (current may be 0):
[AVFoundation indev @ 0x600001d1c0c0] [0] FaceTime HD Camera
[AVFoundation indev @ 0x600001d1c0c0] [1] Capture screen 0
[AVFoundation indev @ 0x600001d1c0c0] AVFoundation audio devices:
[AVFoundation indev @ 0x600001d1c0c0] [0] MacBook Pro Microphone
[AVFoundation indev @ 0x600001d1c0c0] [1] BlackHole 2ch
"""

FFMPEG6_STDERR = """\
ffmpeg version 6.0 Copyright (c) 2000-2023 the FFmpeg developers
Input #0, avfoundation, from '':
[AVFoundation indev @ 0x7f8a1b504000] AVFoundation video devices:
[AVFoundation indev @ 0x7f8a1b504000] [0] FaceTime HD Camera
[AVFoundation indev @ 0x7f8a1b504000] [1] Capture screen 0
[AVFoundation indev @ 0x7f8a1b504000] AVFoundation audio devices:
[AVFoundation indev @ 0x7f8a1b504000] [0] BuiltInMicrophoneDevice
[AVFoundation indev @ 0x7f8a1b504000] [1] BlackHole 2ch
[AVFoundation indev @ 0x7f8a1b504000] id: AppleHDAEngineInput:1234
"""


def test_parse_ffmpeg7_listing():
    devices = detect._parse_avfoundation_listing(FFMPEG7_STDERR)
    audio = [d for d in devices if d.kind == "audio"]
    video = [d for d in devices if d.kind == "video"]
    assert [d.name for d in video] == ["FaceTime HD Camera", "Capture screen 0"]
    assert [d.index for d in audio] == [0, 1]
    assert audio[0].name == "MacBook Pro Microphone"
    assert audio[1].name == "BlackHole 2ch"


def test_parse_ffmpeg6_listing_ignores_ids():
    devices = detect._parse_avfoundation_listing(FFMPEG6_STDERR)
    audio = [d for d in devices if d.kind == "audio"]
    assert [d.name for d in audio] == ["BuiltInMicrophoneDevice", "BlackHole 2ch"]
    # The unique-ID line must not leak in as a device.
    assert all("AppleHDAEngineInput" not in d.name for d in devices)


def test_parse_empty_and_garbage():
    assert detect._parse_avfoundation_listing("") == []
    assert detect._parse_avfoundation_listing("hello world\n[1] no section yet") == []


@pytest.fixture
def fake_devices(monkeypatch):
    devices = detect._parse_avfoundation_listing(FFMPEG7_STDERR)
    monkeypatch.setattr(detect, "list_avfoundation_devices", lambda force=False: devices)
    return devices


def test_resolve_by_name_and_index(fake_devices):
    spec, name = detect._resolve_macos_audio("BlackHole 2ch", "monitor")
    assert spec == ":1"
    assert name == "BlackHole 2ch"
    # case-insensitive + substring fallback
    spec, name = detect._resolve_macos_audio("macbook pro mic", "mic")
    assert spec == ":0"
    assert name == "MacBook Pro Microphone"
    # index passthrough
    spec, name = detect._resolve_macos_audio(":1", "monitor")
    assert spec == ":1" and name == "BlackHole 2ch"
    spec, name = detect._resolve_macos_audio("0", "mic")
    assert spec == ":0"


def test_resolve_ambiguous_and_missing(fake_devices):
    # 'e' is a substring of both device names → ambiguous.
    with pytest.raises(RuntimeError, match="ambiguous"):
        detect._resolve_macos_audio("e", "mic")
    with pytest.raises(RuntimeError, match="does not match"):
        detect._resolve_macos_audio("No Such Device", "mic")


def test_macos_default_mic_skips_loopback(fake_devices):
    # Same list but with BlackHole first (:0), as on many real Macs →
    # the default mic must skip the loopback and pick the physical mic.
    devices = [d for d in fake_devices if d.kind == "audio"]
    reordered = [d for d in devices if "BlackHole" in d.name] + \
                [d for d in devices if "BlackHole" not in d.name]
    reordered = [type(d)(i, d.name, d.kind) for i, d in enumerate(reordered)]
    assert reordered[0].name == "BlackHole 2ch"
    assert detect._macos_default_mic(reordered) == ":1"


def test_macos_default_mic_no_physical(monkeypatch):
    devices = detect._parse_avfoundation_listing(FFMPEG7_STDERR)
    devices = [d for d in devices if "BlackHole" not in d.name and d.kind == "video"]
    # Only a camera (no audio devices at all) → legacy ':0' fallback.
    assert detect._macos_default_mic(devices) == ":0"


def test_macos_sources_by_names(fake_devices):
    sources = detect._macos_sources(
        mic_override="MacBook Pro Microphone", monitor_override="BlackHole 2ch"
    )
    assert sources.mic_input == ":0"
    assert sources.monitor_input == ":1"
    assert sources.mic_device_name == "MacBook Pro Microphone"
    assert sources.monitor_device_name == "BlackHole 2ch"
    assert sources.mic_format == "avfoundation"


def test_macos_sources_env_names(monkeypatch, fake_devices):
    monkeypatch.setenv("JARVIS_MIC", "MacBook Pro Microphone")
    monkeypatch.setenv("JARVIS_MONITOR", "BlackHole 2ch")
    sources = detect._macos_sources()
    assert sources.monitor_input == ":1"
    assert sources.monitor_device_name == "BlackHole 2ch"


def test_macos_sources_missing_monitor_hint(fake_devices):
    with pytest.raises(RuntimeError, match="BlackHole"):
        detect._macos_sources(mic_override=":0", monitor_override=None)
    # With a loopback present the error lists the candidate.
    with pytest.raises(RuntimeError, match="BlackHole 2ch"):
        detect._macos_sources()


def test_macos_sources_missing_monitor_no_loopback_hint(monkeypatch):
    devices = detect._parse_avfoundation_listing(FFMPEG7_STDERR)
    devices = [d for d in devices if "BlackHole" not in d.name]
    monkeypatch.setattr(detect, "list_avfoundation_devices", lambda force=False: devices)
    with pytest.raises(RuntimeError, match="brew install blackhole-2ch"):
        detect._macos_sources()


def test_list_audio_devices_macos(fake_devices):
    text = detect.list_audio_devices()
    assert "MacBook Pro Microphone" in text
    assert ":1" in text
    assert "BlackHole 2ch" in text
    assert "--monitor-source" in text


def test_list_audio_devices_no_loopback_warns(monkeypatch, fake_devices):
    devices = [d for d in fake_devices if "BlackHole" not in d.name]
    monkeypatch.setattr(detect, "list_avfoundation_devices", lambda force=False: devices)
    text = detect.list_audio_devices()
    assert "brew install blackhole-2ch" in text


def test_is_virtual_monitor():
    assert detect.is_virtual_monitor("BlackHole 2ch")
    assert detect.is_virtual_monitor("Loopback Audio")
    assert detect.is_virtual_monitor("VB-Cable")
    assert not detect.is_virtual_monitor("MacBook Pro Microphone")
    assert not detect.is_virtual_monitor("AirPods Pro")


def test_probe_parses_rms(monkeypatch):
    import numpy as np

    class FakeProc:
        returncode = 0
        stdout = (np.ones(1600, dtype=np.float32) * 0.5).tobytes()

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: FakeProc())
    rms = detect.probe_avfoundation_device(":0", seconds=0.1)
    assert rms == pytest.approx(0.5, abs=1e-6)


def test_probe_failure_returns_minus_one(monkeypatch):
    class FakeProc:
        returncode = 1
        stdout = b""

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: FakeProc())
    assert detect.probe_avfoundation_device(":99") == -1.0


# ---------- config persistence ----------

def test_save_audio_device_names_creates_file(tmp_path: Path):
    target = tmp_path / "config.toml"
    save_audio_device_names("MacBook Pro Microphone", "BlackHole 2ch", path=target)
    data, _ = load_config_file(target)
    assert data["audio"]["mic_device_name"] == "MacBook Pro Microphone"
    assert data["audio"]["monitor_device_name"] == "BlackHole 2ch"


def test_save_audio_device_names_updates_existing(tmp_path: Path):
    target = tmp_path / "config.toml"
    target.write_text(
        '# my config\n[whisper]\nlanguage = "es"\n\n[audio]\n'
        '# mic_gain = 1.5\nmic_device_name = "Old Mic"\n\n[ui]\n',
        encoding="utf-8",
    )
    save_audio_device_names("New Mic", None, path=target)
    text = target.read_text(encoding="utf-8")
    # preserves comments and other sections
    assert "# my config" in text and "[ui]" in text and "# mic_gain = 1.5" in text
    data, _ = load_config_file(target)
    assert data["audio"]["mic_device_name"] == "New Mic"
    assert "monitor_device_name" not in data["audio"]
    assert data["whisper"]["language"] == "es"


def test_save_audio_device_names_appends_section(tmp_path: Path):
    target = tmp_path / "config.toml"
    target.write_text('[whisper]\nlanguage = "es"\n', encoding="utf-8")
    save_audio_device_names(None, "BlackHole 2ch", path=target)
    data, _ = load_config_file(target)
    assert data["audio"]["monitor_device_name"] == "BlackHole 2ch"
    assert data["whisper"]["language"] == "es"


def test_save_audio_device_names_quoting(tmp_path: Path):
    target = tmp_path / "config.toml"
    save_audio_device_names('Mic "Pro" 2ch', None, path=target)
    data, _ = load_config_file(target)
    assert data["audio"]["mic_device_name"] == 'Mic "Pro" 2ch'


def test_macos_sources_unplugged_mic_falls_back_to_builtin(fake_devices, capsys):
    sources = detect._macos_sources(
        mic_override="Micrófono externo", monitor_override="BlackHole 2ch"
    )
    assert sources.mic_input == ":0"
    assert sources.mic_device_name == "MacBook Pro Microphone"
    assert "is not connected" in capsys.readouterr().out


def test_macos_default_mic_prefers_builtin_over_iphone():
    devices = [
        detect.AVDevice(0, "BlackHole 2ch", "audio"),
        detect.AVDevice(1, "Micrófono de iPhone", "audio"),
        detect.AVDevice(2, "Micrófono del MacBook Air", "audio"),
    ]
    assert detect._macos_default_mic(devices) == ":2"
