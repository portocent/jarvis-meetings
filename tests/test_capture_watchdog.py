"""Tests for `StreamSilenceWatchdog` — the dead-monitor detector.

Two of 146 recorded sessions lost the whole `others` stream to a monitor
that was writing exact zeros: `20260929_110939` (23 min of nothing) and
`20261001_090202` (one 10-second blip, then 8 min of nothing). Both looked
fine until the session was closed, by which point the meeting was gone.

The detection rests on one asymmetry: real audio never produces an
exact-zero window across seconds (there is always a dither or noise floor),
so all-zero windows mean the device is not delivering, not that the room was
quiet. These tests pin that distinction, and pin the condition that keeps a
genuinely one-sided meeting from tripping it.
"""
from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis.capture import StreamSilenceWatchdog  # noqa: E402
from jarvis.config import AudioConfig  # noqa: E402


def _open_wav(path: Path) -> wave.Wave_write:
    wf = wave.open(str(path), "wb")
    wf.setnchannels(1)
    wf.setsampwidth(2)
    wf.setframerate(16000)
    return wf


def _append(wf: wave.Wave_write, samples: np.ndarray) -> None:
    wf.writeframes((samples * 32767).astype("<i2").tobytes())


def _speech(n: int, seed: int = 0) -> np.ndarray:
    """Signal with a real noise floor — never exactly zero."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / 16000.0
    return (0.25 * np.sin(2 * np.pi * 220 * t) + 0.001 * rng.standard_normal(n)).astype(
        np.float64
    )


def _drive(tmp_path, monitor_fn, mic_fn, cycles=6, seconds=1.0, callback=None, **kw):
    """Run the watchdog while both WAVs grow. Returns the fired result."""
    cfg = AudioConfig()
    mic = tmp_path / "mic.wav"
    mon = tmp_path / "mon.wav"
    mwf, mnf = _open_wav(mic), _open_wav(mon)
    n = int(seconds * cfg.sample_rate)
    _append(mwf, mic_fn(n, 0))
    _append(mnf, monitor_fn(n, 0))

    fired: list[dict] = []
    wd = StreamSilenceWatchdog(
        masters={"mic": mic, "monitor": mon},
        audio_cfg=cfg,
        on_dead_stream=callback or (lambda label, info: fired.append({**info, "label": label})),
        grace_s=kw.pop("grace_s", 0.0),
        check_every_s=kw.pop("check_every_s", 0.2),
        min_signal_s=kw.pop("min_signal_s", 2.0),
        **kw,
    )
    wd.start()
    try:
        for i in range(1, cycles + 1):
            time.sleep(0.25)
            _append(mwf, mic_fn(n, i))
            _append(mnf, monitor_fn(n, i))
            if fired:
                break
    finally:
        wd.stop()
        mwf.close()
        mnf.close()
    return wd, (fired[0] if fired else None)


class TestDeadMonitorDetection:
    def test_fires_when_monitor_is_exactly_zero_and_mic_is_loud(self, tmp_path):
        wd, info = _drive(tmp_path, lambda n, s: np.zeros(n), _speech)
        assert info is not None, "watchdog missed a monitor writing exact zeros"
        assert info["label"] == "monitor"
        assert info["monitor_zero_s"] >= 2.0
        assert wd.fired is True

    def test_does_not_fire_when_both_streams_carry_audio(self, tmp_path):
        wd, info = _drive(tmp_path, _speech, _speech)
        assert info is None
        assert wd.fired is False

    def test_does_not_fire_when_mic_is_also_silent(self, tmp_path):
        """A quiet room on both channels is not a broken monitor."""
        wd, info = _drive(
            tmp_path, lambda n, s: np.zeros(n), lambda n, s: np.zeros(n)
        )
        assert info is None
        assert wd.fired is False

    def test_quiet_monitor_with_noise_floor_does_not_fire(self, tmp_path):
        """A real but very quiet room still has a noise floor, not zeros.

        This is the case that makes the zero test meaningful rather than
        just a level threshold: 0.1% amplitude must not be confused with a
        dead device.
        """
        def very_quiet(n, s):
            rng = np.random.default_rng(s)
            return (0.001 * rng.standard_normal(n)).astype(np.float64)

        wd, info = _drive(tmp_path, very_quiet, _speech)
        assert info is None

    def test_grace_period_suppresses_early_false_positive(self, tmp_path):
        """Before a call joins, both channels are legitimately quiet."""
        wd, info = _drive(
            tmp_path,
            lambda n, s: np.zeros(n),
            _speech,
            cycles=2,
            grace_s=60.0,
        )
        assert info is None

    def test_recovery_resets_the_counter(self, tmp_path):
        """Audio coming back means the monitor works; the counter clears."""
        cfg = AudioConfig()
        mic, mon = tmp_path / "mic.wav", tmp_path / "mon.wav"
        mwf, mnf = _open_wav(mic), _open_wav(mon)
        n = int(1.0 * cfg.sample_rate)
        fired: list[dict] = []
        wd = StreamSilenceWatchdog(
            masters={"mic": mic, "monitor": mon},
            audio_cfg=cfg,
            on_dead_stream=lambda label, info: fired.append(info),
            grace_s=0.0, check_every_s=0.15, min_signal_s=1.5,
        )
        # Zero run shorter than min_signal_s, then healthy audio.
        _append(mwf, _speech(n, 0))
        _append(mnf, np.zeros(n))
        wd.start()
        try:
            time.sleep(0.6)
            for i in range(1, 5):
                _append(mwf, _speech(n, i))
                _append(mnf, _speech(n, i))
                time.sleep(0.25)
        finally:
            wd.stop()
            mwf.close()
            mnf.close()
        assert not fired
        assert wd.fired is False


    def test_isolated_click_does_not_count_as_whole_window(self, tmp_path):
        """A 10 s read holding one click is 0.05 s of signal, not 10 s.

        Counting "this window had any nonzero sample" would let a single pop
        satisfy the zero-run threshold, and that miscount is what put a real
        failure (3.6 s of greeting) exactly on the boundary.
        """
        cfg = AudioConfig()
        mon = tmp_path / "mon.wav"
        wf = _open_wav(mon)
        n = int(10.0 * cfg.sample_rate)
        sparse = np.zeros(n)
        sparse[100:103] = 32767
        _append(wf, sparse)
        wf.close()
        wd = StreamSilenceWatchdog(
            masters={"monitor": mon}, audio_cfg=cfg, on_dead_stream=lambda *_: None
        )
        wd._ingest("monitor", mon, cfg.sample_rate * cfg.bytes_per_sample)
        assert wd._signal_s["monitor"] == pytest.approx(3 / 16000, abs=1e-4)
        assert wd._zero_s.get("monitor", 0.0) == 0.0


class TestDataOffset:
    def test_finds_data_chunk(self, tmp_path):
        p = tmp_path / "x.wav"
        wf = _open_wav(p)
        _append(wf, np.zeros(1600))
        wf.close()
        assert StreamSilenceWatchdog._data_offset(p) == 44

    def test_missing_file_is_zero(self, tmp_path):
        assert StreamSilenceWatchdog._data_offset(tmp_path / "nope.wav") == 0

    def test_header_only_file_is_zero(self, tmp_path):
        """ffmpeg may not have written the data chunk yet."""
        p = tmp_path / "partial.bin"
        p.write_bytes(b"RIFF" + b"\x00" * 8)
        assert StreamSilenceWatchdog._data_offset(p) == 0


class TestStopIsSafe:
    def test_stop_without_start(self, tmp_path):
        cfg = AudioConfig()
        wd = StreamSilenceWatchdog(
            masters={}, audio_cfg=cfg, on_dead_stream=lambda *_: None
        )
        wd.stop()  # must not raise

    def test_callback_exception_does_not_kill_the_thread(self, tmp_path):
        def boom(label, info):
            raise RuntimeError("notifier exploded")

        wd, info = _drive(
            tmp_path, lambda n, s: np.zeros(n), _speech,
            callback=boom,
        )
        # The verdict is still recorded even though the notification failed.
        assert wd.fired is True
        assert wd.result.get("monitor_zero_s", 0) >= 2.0

    def test_fires_only_once(self, tmp_path):
        calls: list[dict] = []
        cfg = AudioConfig()
        mic, mon = tmp_path / "mic.wav", tmp_path / "mon.wav"
        mwf, mnf = _open_wav(mic), _open_wav(mon)
        n = int(2.0 * cfg.sample_rate)
        _append(mwf, _speech(n, 0))
        _append(mnf, np.zeros(n))
        wd = StreamSilenceWatchdog(
            masters={"mic": mic, "monitor": mon},
            audio_cfg=cfg,
            on_dead_stream=lambda label, info: calls.append(info),
            grace_s=0.0, check_every_s=0.12, min_signal_s=1.0,
        )
        wd.start()
        try:
            for i in range(1, 8):
                _append(mwf, _speech(n, i))
                _append(mnf, np.zeros(n))
                time.sleep(0.15)
        finally:
            wd.stop()
            mwf.close()
            mnf.close()
        assert len(calls) == 1


@pytest.mark.parametrize("label", ["mic", "monitor"])
def test_both_labels_are_tracked(label, tmp_path):
    cfg = AudioConfig()
    wd = StreamSilenceWatchdog(
        masters={label: tmp_path / f"{label}.wav"},
        audio_cfg=cfg,
        on_dead_stream=lambda *_: None,
    )
    assert wd.reference == "mic"
    assert wd.monitor == "monitor"
