"""End-to-end macOS capture test (REAL hardware, opt-in).

Runs a real `./jarvis-cli` recording, plays synthetic speech through the
system output (routed via the Jarvis Multi-Output Device into BlackHole),
stops the session and asserts:

  1. the system output was switched to the Multi-Output Device and restored,
  2. the `others` master WAV carries real signal (the speech arrived),
  3. the session JSON records `system_output_switched: true`.

This needs a real Mac with the audio chain working (BlackHole + Multi-Output
+ mic permission for the terminal). It writes one real session under
~/Jarvis_Logs/sessions/ and is therefore OPT-IN:

    JARVIS_E2E=1 .venv/bin/python -m pytest -m e2e tests/test_e2e_macos_capture.py -v

Never runs in CI (plain pytest skips it).
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import wave
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(sys.platform != "darwin", reason="macOS end-to-end"),
    pytest.mark.skipif(
        os.environ.get("JARVIS_E2E") != "1",
        reason="real-hardware test; opt in with JARVIS_E2E=1",
    ),
]

REPO_ROOT = Path(__file__).resolve().parent.parent
SESSIONS_DIR = Path.home() / "Jarvis_Logs" / "sessions"
SPEECH = "Hello. This is the Jarvis end to end audio capture test."


def _wav_peak_rms(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        assert w.getsampwidth() == 2
        raw = w.readframes(w.getnframes())
    import numpy as np

    samples = np.frombuffer(raw, dtype="<i2").astype("float64")
    return float((samples**2).mean() ** 0.5) if samples.size else 0.0


def _latest_session() -> Path:
    dirs = sorted(SESSIONS_DIR.glob("session_*"), key=lambda p: p.stat().st_mtime)
    assert dirs, "no session folder created"
    return dirs[-1]


def test_system_audio_capture_flow(tmp_path: Path):
    # 0. Make sure we start on a PHYSICAL output, so the switch to the
    # Multi-Output Device during the session is real (not a leftover MOD
    # default from a crashed previous run).
    from jarvis.macos_audio import (
        MOD_NAME,
        is_loopback_name,
        list_devices,
        set_default_output,
    )

    outputs = [d for d in list_devices() if d["kind"] in ("output", "inout")]
    physical = [
        d for d in outputs
        if not is_loopback_name(d["name"])
        and d["name"] != MOD_NAME
        and not d["aggregate"]
    ]
    if physical:
        set_default_output(physical[0]["uid"])

    # 1. Synthetic speech (macOS TTS) played through the speakers during recording.
    aiff = tmp_path / "speech.aiff"
    subprocess.run(["say", "-o", str(aiff), SPEECH], check=True, timeout=60)

    log_path = tmp_path / "jarvis.log"
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    log = log_path.open("w")
    proc = subprocess.Popen(
        [
            str(REPO_ROOT / "jarvis-cli"),
            "--no-confirm", "--lang", "en", "--model", "tiny",
            "--mode", "single", "--diarize", "noop",
            "--title", "e2e pytest",
        ],
        stdout=log, stderr=subprocess.STDOUT, env=env,
        cwd=str(REPO_ROOT),
    )
    try:
        # 2. Wait for the recording loop (tiny model load takes a bit).
        deadline = time.time() + 300
        while time.time() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"jarvis exited early:\n{log_path.read_text()}")
            text = log_path.read_text() if log_path.exists() else ""
            if "Recording..." in text:
                break
            time.sleep(1)
        else:
            pytest.fail(f"recording never started:\n{log_path.read_text()}")

        time.sleep(1)
        # 3. Speech → default output (= Multi-Output during the session) → BlackHole.
        subprocess.run(["afplay", str(aiff)], check=True, timeout=60)
        time.sleep(2)
    finally:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=900)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise
        log.close()

    text = log_path.read_text()
    # 4. Output switch + restore happened around the session.
    assert "System output" in text and (
        "restored" in text or "already on the Jarvis Multi-Output" in text
    )

    # 5. The speech made it into the 'others' master.
    session_dir = _latest_session()
    others = session_dir / f"{session_dir.name}.others.wav"
    assert others.exists(), f"no others master in {session_dir}"
    rms = _wav_peak_rms(others)
    assert rms > 100, f"others.wav looks silent (RMS {rms:.0f})"

    # 6. Metadata records the auto switch.
    import json

    data = json.loads((session_dir / f"{session_dir.name}.json").read_text())
    assert data["metadata"].get("system_output_switched") is True
