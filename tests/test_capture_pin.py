"""Tests for `_pin_pulse_stream` — keeps ffmpeg on its device when the default changes.

Session `20261008_140124` lost 16 min of `others`: a volume panel switched the
default sink and the monitor stream followed it to a silent card.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis import capture  # noqa: E402

OUTPUTS = json.dumps([
    {"index": 7, "properties": {"application.process.id": "111"}},
    {"index": 9, "properties": {"application.process.id": "222"}},
])


def _patch(monkeypatch, calls):
    monkeypatch.setattr(capture.subprocess, "check_output", lambda *a, **k: OUTPUTS)

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(capture.subprocess, "run", fake_run)


def test_moves_the_stream_owned_by_pid(monkeypatch):
    calls: list = []
    _patch(monkeypatch, calls)
    assert capture._pin_pulse_stream(222, "jabra.monitor") is True
    assert calls == [["pactl", "move-source-output", "9", "jabra.monitor"]]


def test_unknown_pid_gives_up_without_moving(monkeypatch):
    calls: list = []
    _patch(monkeypatch, calls)
    assert capture._pin_pulse_stream(333, "jabra.monitor", timeout_s=0.2) is False
    assert calls == []
