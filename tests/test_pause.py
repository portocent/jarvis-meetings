"""Pausing a recording: parts are joined to the masters, aligned (jarvis.capture / record_session)."""

from __future__ import annotations

import os
import shutil
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis.bookmarks import BookmarkListener
from jarvis.capture import AudioSources, DualCapture, join_parts, recorded_seconds
from jarvis.config import AudioConfig
from jarvis.record_session import recorded_s, run_recording, set_paused

SID = "session_20261223_100000"
RATE = 16000


def _wav(path: Path, seconds: float, value: int, killed: bool = False) -> None:
    frames = int(seconds * RATE)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE)
        w.writeframes(int(value).to_bytes(2, "little", signed=True) * frames)
    if killed:  # ffmpeg killed mid-write: the header still has placeholder sizes
        raw = bytearray(path.read_bytes())
        raw[4:8] = raw[40:44] = b"\xff\xff\xff\xff"
        path.write_bytes(bytes(raw))


def _read(path: Path) -> list[int]:
    with wave.open(str(path), "rb") as w:
        data = w.readframes(w.getnframes())
    return [int.from_bytes(data[i:i + 2], "little", signed=True) for i in range(0, len(data), 2)]


def test_parts_join_to_the_masters_with_the_tracks_aligned(tmp_path):
    _wav(tmp_path / f"{SID}.mic.wav", 1.0, 1)
    _wav(tmp_path / f"{SID}.others.wav", 0.5, 2)            # stopped a bit earlier than the mic
    _wav(tmp_path / f"{SID}.part2.mic.wav", 0.25, 3, killed=True)
    _wav(tmp_path / f"{SID}.part2.others.wav", 0.75, 4)
    assert recorded_seconds(tmp_path, SID) == pytest.approx(1.75)
    assert join_parts(tmp_path, SID) == 1
    mic, others = _read(tmp_path / f"{SID}.mic.wav"), _read(tmp_path / f"{SID}.others.wav")
    assert len(mic) == len(others) == int(1.75 * RATE)
    assert mic[RATE - 1:RATE + 1] == [1, 3] and mic[-1] == 0          # part 2 starts at 1 s in both
    assert others[RATE // 2 - 1:RATE // 2 + 1] == [2, 0] and others[RATE] == 4
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{SID}.mic.wav", f"{SID}.others.wav"]
    assert join_parts(tmp_path, SID) == 0


def test_the_fifo_takes_pause_commands_and_bookmarks(tmp_path):
    got: list[tuple[str, str]] = []
    bl = BookmarkListener(lambda label: got.append(("mark", label)), lambda _m: None,
                          fifo_path=tmp_path / "f.fifo", on_command=lambda c: got.append(("cmd", c)))
    bl.start()
    try:
        fd = os.open(tmp_path / "f.fifo", os.O_WRONLY)
        os.write(fd, b"/pause\nkey point\n/resume\n")
        os.close(fd)
        for _ in range(50):
            if len(got) == 3:
                break
            time.sleep(0.02)
    finally:
        bl.stop()
    assert got == [("cmd", "pause"), ("mark", "key point"), ("cmd", "resume")]


class _Cap:
    def __init__(self, part: int, offset: float) -> None:
        self.part, self.offset, self.running = part, offset, False
        self.masters: dict[str, Path] = {}

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False

    def is_alive(self) -> bool:
        return self.running


def _run(tmp_path: Path) -> SimpleNamespace:
    marks: list[tuple[str, float]] = []
    stats = {"paused_at": None, "paused_s": 0.0, "part_offset_s": 0.0, "part_started": time.monotonic(),
             "paused_offset_s": 0.0, "capture": None}
    first = _Cap(1, 0.0)
    first.start()
    return SimpleNamespace(
        state={"running": True, "paused": False, "request": None}, state_stats=stats, capture=first, part=1,
        make_capture=_Cap, session_dir=tmp_path, session_id=SID, printer=lambda _m: None,
        writer=SimpleNamespace(add_bookmark=lambda label, offset_s: marks.append((label, offset_s))), marks=marks)


def test_pause_stops_the_capture_and_resume_starts_part_two(tmp_path, monkeypatch):
    monkeypatch.setattr("jarvis.record_session._notify", lambda *_: None)
    _wav(tmp_path / f"{SID}.mic.wav", 2.0, 1)
    run = _run(tmp_path)
    first = run.capture
    set_paused(run, "toggle")
    assert run.state["paused"] and not first.running
    assert recorded_s(run.state_stats) == pytest.approx(2.0)   # the files' length, not the clock
    set_paused(run, "pause")                                                         # already paused: nothing
    set_paused(run, "resume")
    assert not run.state["paused"] and run.capture is not first
    assert (run.capture.part, run.capture.offset, run.capture.running) == (2, pytest.approx(2.0), True)
    assert run.state_stats["part_offset_s"] == pytest.approx(2.0)
    assert run.marks and run.marks[0][1] == pytest.approx(2.0) and "paused" in run.marks[0][0]


def test_the_wait_loop_keeps_going_while_paused_and_stops_on_ctrl_c(tmp_path, monkeypatch):
    monkeypatch.setattr("jarvis.record_session._notify", lambda *_: None)
    run = _run(tmp_path)
    run.state["request"] = "pause"
    calls = {"n": 0}

    def fake_sleep(_s: float) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            run.state["running"] = False                                             # Ctrl+C
    monkeypatch.setattr("jarvis.record_session.time.sleep", fake_sleep)
    run_recording(run)
    assert run.state["paused"] and calls["n"] == 3


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_a_real_capture_pauses_and_joins(tmp_path):
    src = "sine=frequency=440:sample_rate=48000,arealtime"
    sources = AudioSources(src, "lavfi", src, "lavfi", "test", "test")
    caps = [DualCapture(sources, AudioConfig(), tmp_path, SID, tmp_path / "t", lambda _c: None,
                        chunking=False, part=n) for n in (1, 2)]
    for cap in caps:
        cap.start()
        time.sleep(4.0 if cap is caps[0] else 1.0)  # part 1 outlasts the normalizer's ~3 s buffer, which a stop drops
        cap.stop()
    expected = recorded_seconds(tmp_path, SID)
    assert expected > 2.0
    assert join_parts(tmp_path, SID) == 1
    with wave.open(str(tmp_path / f"{SID}.mic.wav")) as a, wave.open(str(tmp_path / f"{SID}.others.wav")) as b:
        assert a.getnframes() == b.getnframes() == round(expected * a.getframerate())
    assert not list(tmp_path.glob("*.part*"))
