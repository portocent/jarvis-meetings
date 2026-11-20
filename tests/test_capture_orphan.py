"""ffmpeg must not outlive Jarvis.

Three sessions kept recording for 57 h, 145 h and 22 h: Jarvis died, and
ffmpeg (in its own session so Ctrl+C reaches only Jarvis) recorded until the
next reboot. `_die_with_parent` asks the kernel to SIGINT the child when its
parent dies, even on `kill -9`.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

CHILD = """
import subprocess, sys, time
sys.path.insert(0, ROOT)
from jarvis.capture import _die_with_parent
p = subprocess.Popen(["sleep", "60"], start_new_session=True, preexec_fn=_die_with_parent)
print(p.pid, flush=True)
time.sleep(60)
""".replace("ROOT", repr(str(ROOT)))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prctl is Linux-only")
def test_child_dies_when_parent_is_killed():
    parent = subprocess.Popen([sys.executable, "-c", CHILD], stdout=subprocess.PIPE, text=True)
    child_pid = int(parent.stdout.readline())
    parent.send_signal(signal.SIGKILL)
    parent.wait()
    for _ in range(50):
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(child_pid, signal.SIGKILL)
    pytest.fail("child kept running after its parent was killed")
