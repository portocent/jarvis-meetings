"""Parallel mic + monitor capture with per-stream VAD.

Two independent `ffmpeg` processes:
  - mic       → master `*.mic.wav` + s16le on stdout for live chunking.
  - monitor   → master `*.others.wav` + s16le on stdout for live chunking.

Each stream has its own VAD-by-RMS thread that emits `CaptureChunk` objects
with `speaker = "you" | "others"` to a callback (the transcriber's queue).
"""

from __future__ import annotations

import collections
import datetime
import json
import signal
import subprocess
import sys
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread

import numpy as np

from .config import AudioConfig
from .detect import AudioSources


@dataclass
class CaptureChunk:
    path: Path
    speaker: str             # "you" | "others"
    offset_s: float          # offset from the start of the stream
    timestamp: str           # local time hh:mm:ss


def get_rms(audio_bytes: bytes) -> float:
    arr = np.frombuffer(audio_bytes, dtype=np.int16)
    if arr.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))


def write_wav(path: Path, audio_bytes: bytes, audio_cfg: AudioConfig) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(audio_cfg.bytes_per_sample)
        wf.setframerate(audio_cfg.sample_rate)
        wf.writeframes(audio_bytes)


def _pcm(path: Path) -> tuple[int, int, tuple[int, int, int]] | None:
    """(data offset, payload bytes, (channels, sample width, rate)) of a WAV,
    or None when it holds no audio.

    Reads the payload size from the file, not the header: a WAV whose
    ffmpeg was killed still has placeholder sizes.
    """
    if not path.exists() or path.stat().st_size <= 44:
        return None
    with wave.open(str(path), "rb") as wf:
        fmt = (wf.getnchannels(), wf.getsampwidth(), wf.getframerate())
    offset = StreamSilenceWatchdog._data_offset(path)
    frame = fmt[0] * fmt[1]
    size = path.stat().st_size - offset
    return offset, size - size % frame, fmt


def _pieces(session_dir: Path, session_id: str) -> list[list[Path]]:
    """[[mic, others] of the first part, then of each later part, in order]."""
    numbers = set()
    for p in session_dir.glob(f"{session_id}.part*.wav"):
        n = p.name[len(session_id) + len(".part"):].split(".")[0]
        if n.isdigit():
            numbers.add(int(n))
    stems = [session_id] + [f"{session_id}.part{n}" for n in sorted(numbers)]
    return [[session_dir / f"{s}.mic.wav", session_dir / f"{s}.others.wav"] for s in stems]


def join_parts(session_dir: Path, session_id: str) -> int:
    """Append the part files of a paused recording to the master WAVs.

    Each part's mic and others start together, so the shorter of the two is
    padded with silence to the longer before the next part, which keeps the
    tracks aligned. Returns how many parts were joined (0: nothing to do).
    """
    pieces = _pieces(session_dir, session_id)
    if len(pieces) == 1:
        return 0
    info = [[_pcm(p) for p in piece] for piece in pieces]
    for i in (0, 1):
        fmts = [x[i][2] for x in info if x[i] is not None]
        if not fmts:
            continue  # this stream was not recorded
        master = pieces[0][i]
        tmp = master.with_suffix(".joining.wav")
        with wave.open(str(tmp), "wb") as out:
            out.setnchannels(fmts[0][0])
            out.setsampwidth(fmts[0][1])
            out.setframerate(fmts[0][2])
            for piece, pinfo in zip(pieces, info, strict=True):
                own = 0
                if pinfo[i] is not None:
                    offset, own, _ = pinfo[i]
                    with open(piece[i], "rb") as f:
                        f.seek(offset)
                        left = own
                        while left > 0 and (block := f.read(min(left, 1 << 20))):
                            out.writeframes(block)
                            left -= len(block)
                longest = max((x[1] for x in pinfo if x is not None), default=0)
                out.writeframes(bytes(longest - own))
        tmp.replace(master)
    for piece in pieces[1:]:
        for p in piece:
            p.unlink(missing_ok=True)
    return len(pieces) - 1


def recorded_seconds(session_dir: Path, session_id: str) -> float:
    """Length of the recording so far, as join_parts() lays it out."""
    total = 0.0
    for piece in _pieces(session_dir, session_id):
        info = [x for x in map(_pcm, piece) if x is not None]
        total += max((size / (fmt[0] * fmt[1] * fmt[2]) for _, size, fmt in info), default=0.0)
    return total


def _clip_runs(blocks: list[np.ndarray]) -> tuple[int, int]:
    """Longest run of consecutive full-scale samples, and how many runs.

    Reads `longest_clip_ms` as the difference between a click and real
    saturation: a run under ~1 ms is a transient, a run of many milliseconds
    is a gain that is genuinely too hot.
    """
    if not blocks:
        return 0, 0
    joined = np.concatenate(blocks).view(np.int8)
    if not joined.any():
        return 0, 0
    diff = np.diff(np.concatenate(([0], joined, [0])))
    starts = np.flatnonzero(diff == 1)
    ends = np.flatnonzero(diff == -1)
    lengths = ends - starts
    return int(lengths.max()), int(lengths.size)


def _percentile_from_histogram(hist: np.ndarray, total: int, pct: float) -> int:
    """Approximate percentile of |sample| from the 32-wide bin histogram."""
    if total <= 0:
        return 0
    target = total * pct / 100.0
    cum = np.cumsum(hist)
    idx = int(np.searchsorted(cum, target, side="left"))
    idx = min(idx, hist.size - 1)
    return int(min(idx * 32 + 16, 32767))


def measure_wav_levels(
    path: Path,
    audio_cfg: AudioConfig,
) -> dict[str, float | int] | None:
    """Level stats for a master WAV, for sessions the chunker never measured.

    In `--mode single` the VAD never runs, so `DualCapture.metrics()` returns
    structural zeros: `peak_rms: 0.0` means "no chunker", not "muted audio".
    That reading is a trap — a dead ALSA/PipeWire device writes an empty or
    silent stream and looks identical to a healthy meeting. This re-derives
    the same fields straight from the recorded PCM so a zero peak is a real
    alarm.

    Frames are `audio_cfg.frame_ms` long and the same `silence_rms` threshold
    is applied, so `silence_ratio` means the same thing it does when the
    chunker is live. Chunk counters stay absent: nothing emitted chunks.

    Clipping is reported as a DISTRIBUTION, not as `peak_rms`. A single
    impulsive sample drives peak to 32767, which is how one earlier reading of
    this function produced a false "the mic is clipping" alarm on 12 of 15
    sessions: the real figure was 0.015% of samples, in runs of 15 samples
    (under 1 ms) — transient clicks, not saturation. `clipped_pct` and
    `longest_clip_ms` are the numbers to act on; `peak_rms` is kept for
    continuity but cannot distinguish a click from real clipping.
    """
    if not path.exists():
        return None
    try:
        with wave.open(str(path), "rb") as wf:
            if wf.getsampwidth() != 2 or wf.getnchannels() != 1:
                return None
            rate = wf.getframerate()
            frame_len = max(1, int(rate * audio_cfg.frame_ms / 1000))
            rms_hist: list[float] = []
            peak = 0.0
            total_sq = 0.0
            n_samples = 0
            silent = 0
            at_full = 0
            # 1024 bins over |sample| 0..32767: 32-wide, so percentiles are
            # accurate to ~0.1% for 4 KB of state. Holding every sample of a
            # 60-minute meeting in memory would be 150 MB per stream just to
            # report a headroom figure.
            hist = np.zeros(1024, dtype=np.int64)
            # Samples AT full scale, so runs of them can be measured at the
            # end rather than tracked per block.
            full_flags: list[np.ndarray] = []
            while True:
                block = wf.readframes(frame_len)
                if not block:
                    break
                # A recording killed mid-write leaves a partial trailing
                # frame; frombuffer rejects an odd byte count outright.
                usable = len(block) - (len(block) % 2)
                if usable <= 0:
                    continue
                arr = np.frombuffer(block[:usable], dtype=np.int16)
                if arr.size == 0:
                    continue
                # get_rms is defined on int16 PCM; reuse its scaling.
                block_rms = float(np.sqrt(np.mean(arr.astype(np.float64) ** 2)))
                rms_hist.append(block_rms)
                abs_arr = np.abs(arr.astype(np.int32))
                peak = max(peak, float(abs_arr.max()))
                # np.minimum guards the -32768 asymmetry of int16.
                binned = np.minimum(abs_arr >> 5, 1023).astype(np.int64)
                hist += np.bincount(binned, minlength=1024)
                full = abs_arr >= 32767
                if full.any():
                    at_full += int(full.sum())
                    full_flags.append(full)
                total_sq += float(np.square(arr.astype(np.float64)).sum())
                n_samples += int(arr.size)
                if block_rms < audio_cfg.silence_rms:
                    silent += 1
    except (wave.Error, OSError):
        return None

    if not n_samples:
        return None
    longest_clip, clip_runs = _clip_runs(full_flags)
    arr_hist = np.asarray(rms_hist, dtype=np.float32)
    frames_total = len(rms_hist)
    return {
        "frames_total": frames_total,
        "frames_silent": silent,
        "silence_ratio": round(silent / frames_total, 4),
        "active_s": round(
            (frames_total - silent) * audio_cfg.frame_ms / 1000.0, 2
        ),
        "peak_rms": round(peak, 2),
        "rms_mean": round(float(np.sqrt(total_sq / n_samples)), 2),
        "rms_p50": round(float(np.percentile(arr_hist, 50)), 2),
        "rms_p95": round(float(np.percentile(arr_hist, 95)), 2),
        # Headroom: 99.9th percentile of |sample|. 32767 is full scale, so
        # ~21000 leaves about 6 dB. This is the number that says whether the
        # gain is sane; `peak_rms` above cannot, because one impulsive
        # sample drives it to full scale.
        "p99_9": _percentile_from_histogram(hist, n_samples, 99.9),
        "samples_at_full_scale": at_full,
        "clipped_pct": round(100.0 * at_full / n_samples, 5),
        "clip_runs": clip_runs,
        "longest_clip_ms": round(1000.0 * longest_clip / rate, 2),
        "chunks_emitted": 0,
        "chunks_at_max_cap": 0,
        "avg_chunk_duration_ms": 0.0,
        "source": "wav_scan",
    }


def build_ffmpeg_command(
    input_format: str,
    input_name: str,
    master_wav: Path,
    audio_cfg: AudioConfig,
    gain: float,
    afftdn_nf: int,
    dyn_f: int,
    dyn_g: int,
    stream_to_stdout: bool = True,
) -> list[str]:
    """Build the ffmpeg command for a single stream with pre-processing.

    Applies: highpass → afftdn → dynaudnorm → volume
    If `stream_to_stdout`, splits the output (asplit) into master WAV +
    s16le to stdout for live chunking. Otherwise only writes the master WAV.
    """
    base = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", input_format, "-i", input_name,
    ]
    if stream_to_stdout:
        filter_chain = (
            f"highpass=f={audio_cfg.highpass_hz},"
            f"afftdn=nf={afftdn_nf},"
            f"dynaudnorm=f={dyn_f}:g={dyn_g},"
            f"volume={gain},"
            f"asplit=2[afile][astdout]"
        )
        return base + [
            "-filter_complex", filter_chain,
            "-map", "[afile]",
            "-ac", "1", "-ar", str(audio_cfg.sample_rate),
            "-c:a", "pcm_s16le", "-f", "wav", str(master_wav),
            "-map", "[astdout]",
            "-ac", "1", "-ar", str(audio_cfg.sample_rate),
            "-f", "s16le", "-",
        ]
    filter_chain = (
        f"highpass=f={audio_cfg.highpass_hz},"
        f"afftdn=nf={afftdn_nf},"
        f"dynaudnorm=f={dyn_f}:g={dyn_g},"
        f"volume={gain}"
    )
    return base + [
        "-af", filter_chain,
        "-ac", "1", "-ar", str(audio_cfg.sample_rate),
        "-c:a", "pcm_s16le", "-f", "wav", str(master_wav),
    ]


def _die_with_parent() -> None:
    """preexec_fn: have the kernel SIGINT this ffmpeg when Jarvis dies.

    ffmpeg runs in its own session (so a terminal Ctrl+C reaches only
    Jarvis), which also means nothing stops it if Jarvis crashes or is
    killed. Three orphans kept recording until the next reboot (57 h,
    145 h, 22 h). SIGINT lets ffmpeg finalize the WAV header.
    """
    import ctypes

    PR_SET_PDEATHSIG = 1
    ctypes.CDLL(None, use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGINT)


def _pin_pulse_stream(pid: int, source: str, timeout_s: float = 1.0) -> bool:
    """Pin ffmpeg's PipeWire/Pulse record stream to `source`.

    Asking pipewire-pulse for the *current default* device by name makes the
    stream follow the default: when a volume panel switched the default sink
    mid-meeting (`20261008_140124`), the monitor jumped to a silent card and
    16 min of `others` were zeros. An explicit move sets `target.object`, so
    WirePlumber leaves the stream where we put it.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            outputs = json.loads(subprocess.check_output(
                ["pactl", "-f", "json", "list", "source-outputs"],
                text=True, stderr=subprocess.DEVNULL,
            ))
        except (OSError, subprocess.CalledProcessError, ValueError):
            return False
        for out in outputs:
            if out.get("properties", {}).get("application.process.id") == str(pid):
                return subprocess.run(
                    ["pactl", "move-source-output", str(out["index"]), source],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                ).returncode == 0
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


class StreamSilenceWatchdog:
    """Catch a capture stream that is delivering literal zeros.

    In `--mode single` nothing reads ffmpeg's stdout (that stream is only
    opened for live chunking), so the master WAVs are the only evidence
    that a device is delivering audio. This tails them while they grow.

    Real audio essentially never produces an exact-zero window across
    several seconds — there is always a dither or a noise floor — so a run
    of all-zero windows means "not quiet", it means the device is not
    delivering what we asked for. Two causes, one signal:

      * the monitor loopback is broken, or
      * the call is routed to a different output device, so this monitor
        has nothing to loop back.

    Neither is visible until the session closes, by which point the whole
    meeting is unrecoverable. Observed on 2 of 146 recorded sessions
    (`20260929_110939`: 23 min of exact zeros; `20261001_090202`: one
    10-second blip then nothing for 8 min).

    Firing requires the mic to have been active in the same window, so a
    genuinely one-sided meeting — where nobody else spoke and the monitor is
    correctly silent — does not trigger it.
    """

    def __init__(
        self,
        masters: dict[str, Path],
        audio_cfg: AudioConfig,
        on_dead_stream: Callable[[str, dict], None],
        reference: str = "mic",
        monitor: str = "monitor",
        grace_s: float = 90.0,
        check_every_s: float = 10.0,
        min_signal_s: float = 20.0,
    ) -> None:
        self.masters = masters
        self.audio_cfg = audio_cfg
        self.on_dead_stream = on_dead_stream
        self.reference = reference
        self.monitor = monitor
        self.grace_s = grace_s
        self.check_every_s = check_every_s
        self.min_signal_s = min_signal_s
        self._stop = Event()
        self._thread: Thread | None = None
        self._fired = False
        # bytes of payload already inspected, per stream
        self._consumed: dict[str, int] = {}
        self._zero_s: dict[str, float] = {}
        self._signal_s: dict[str, float] = {}
        self.result: dict[str, object] = {}

    def start(self) -> None:
        self._thread = Thread(target=self._run, name="jarvis-silence-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    @property
    def fired(self) -> bool:
        return self._fired

    def _bytes_per_second(self) -> int:
        return self.audio_cfg.sample_rate * self.audio_cfg.bytes_per_sample

    @staticmethod
    def _data_offset(path: Path) -> int:
        """Byte offset of the WAV `data` payload, or 0 if not yet written.

        ffmpeg finalizes the RIFF size fields at close, so the header is
        present but the length fields are placeholders while recording.
        Scanning for the `data` chunk tag is therefore more reliable than
        trusting the declared sizes.
        """
        try:
            with open(path, "rb") as f:
                head = f.read(4096)
        except OSError:
            return 0
        idx = head.find(b"data")
        return idx + 8 if idx >= 0 else 0

    def _new_bytes(self, path: Path) -> bytes:
        """Payload bytes appended since the last check."""
        try:
            size = path.stat().st_size
        except OSError:
            return b""
        start = self._consumed.get(str(path))
        if start is None:
            offset = self._data_offset(path)
            if offset == 0:
                return b""  # header not written yet
            start = offset
        if size <= start:
            return b""
        try:
            with open(path, "rb") as f:
                f.seek(start)
                data = f.read(size - start)
        except OSError:
            return b""
        self._consumed[str(path)] = start + len(data)
        return data

    def _ingest(self, label: str, path: Path, bps: int) -> None:
        data = self._new_bytes(path)
        if not data:
            return
        usable = len(data) - (len(data) % 2)
        if usable <= 0:
            return
        arr = np.frombuffer(data[:usable], dtype=np.int16)
        # Count nonzero SAMPLES, not "this window had any". A 10-second read
        # holding a single click contains 0.05 s of signal; rounding that up
        # to 10 s would let an isolated pop satisfy the zero-run threshold
        # and take the whole accumulator over it.
        signal = int(np.count_nonzero(arr)) / bps
        if signal > 0.0:
            self._zero_s[label] = 0.0
            self._signal_s[label] = self._signal_s.get(label, 0.0) + signal
        else:
            self._zero_s[label] = self._zero_s.get(label, 0.0) + (usable / bps)

    def _run(self) -> None:
        bps = self._bytes_per_second()
        started = time.monotonic()
        while not self._stop.wait(self.check_every_s):
            elapsed = time.monotonic() - started
            if elapsed < self.grace_s:
                continue
            for label, path in self.masters.items():
                self._ingest(label, path, bps)
            zero = self._zero_s.get(self.monitor, 0.0)
            signal = self._signal_s.get(self.reference, 0.0)
            if zero >= self.min_signal_s and signal >= self.min_signal_s:
                self._fired = True
                self.result = {
                    "fired_after_s": round(elapsed, 1),
                    "monitor": self.monitor,
                    "monitor_zero_s": round(zero, 1),
                    "reference_signal_s": round(signal, 1),
                    "monitor_device": str(self.masters.get(self.monitor, "")),
                }
                try:
                    self.on_dead_stream(self.monitor, dict(self.result))
                except Exception:
                    pass
                return


class _StreamCapture:
    """Reads an `ffmpeg` stdout, runs VAD by RMS and emits CaptureChunks."""

    def __init__(
        self,
        name: str,
        speaker: str,
        process: subprocess.Popen,
        on_chunk: Callable[[CaptureChunk], None],
        audio_cfg: AudioConfig,
        temp_dir: Path,
    ) -> None:
        self.name = name
        self.speaker = speaker
        self.process = process
        self.on_chunk = on_chunk
        self.audio_cfg = audio_cfg
        self.temp_dir = temp_dir
        self.keep_running = True
        self.thread = Thread(target=self._run, daemon=True, name=f"capture-{name}")
        # Per-stream health metrics (live, read from the main thread):
        # - peak_rms: max RMS seen since the start
        # - recent_window: deque (monotonic_ts, rms) for the last ~5 s, used
        #   as the "current level"
        # - active_seconds: cumulative time where rms >= silence_rms (real signal)
        self.peak_rms = 0.0
        self.bytes_read = 0
        self.recent_window: collections.deque[tuple[float, float]] = collections.deque()
        self.active_seconds = 0.0

        # Lifetime metrics for session_*.metrics.json (read post-shutdown):
        # - frames_total / frames_silent: used to derive silence_ratio
        # - rms_history: per-frame RMS samples (for p50/p95/mean)
        # - chunks_emitted / chunks_at_max_cap / chunk_durations_ms: VAD health
        self.frames_total = 0
        self.frames_silent = 0
        self.rms_history: list[float] = []
        self.chunks_emitted = 0
        self.chunks_at_max_cap = 0
        self.chunk_durations_ms: list[int] = []

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.keep_running = False

    def join(self, timeout: float | None = None) -> None:
        self.thread.join(timeout=timeout)

    def _run(self) -> None:
        cfg = self.audio_cfg
        bytes_per_second = cfg.sample_rate * cfg.bytes_per_sample
        frame_bytes = (bytes_per_second * cfg.frame_ms) // 1000
        pre_roll_frames = max(1, cfg.pre_roll_ms // cfg.frame_ms)
        pre_roll: collections.deque[bytes] = collections.deque(maxlen=pre_roll_frames)

        buffer = bytearray()
        chunk_ms = 0
        silence_ms = 0
        in_speech = False
        chunk_start_offset = 0.0
        elapsed_bytes = 0

        stdout = self.process.stdout
        if stdout is None:
            return

        try:
            while self.keep_running:
                frame = stdout.read(frame_bytes)
                if not frame:
                    break
                if len(frame) < frame_bytes:
                    # Partial frame at shutdown: include it if we were in speech.
                    elapsed_bytes += len(frame)
                    if in_speech:
                        buffer.extend(frame)
                    break

                elapsed_bytes += len(frame)
                self.bytes_read = elapsed_bytes
                rms_now = get_rms(frame)
                if rms_now > self.peak_rms:
                    self.peak_rms = rms_now
                now_mono = time.monotonic()
                self.recent_window.append((now_mono, rms_now))
                # Keep only the last ~5 seconds.
                while self.recent_window and now_mono - self.recent_window[0][0] > 5.0:
                    self.recent_window.popleft()
                is_speech = rms_now >= cfg.silence_rms
                if is_speech:
                    self.active_seconds += cfg.frame_ms / 1000.0
                self.frames_total += 1
                if not is_speech:
                    self.frames_silent += 1
                self.rms_history.append(rms_now)

                if in_speech:
                    buffer.extend(frame)
                    chunk_ms += cfg.frame_ms
                    if is_speech:
                        silence_ms = 0
                    else:
                        silence_ms += cfg.frame_ms
                        if silence_ms >= cfg.min_silence_ms:
                            self._flush(buffer, chunk_start_offset, chunk_ms)
                            buffer.clear()
                            chunk_ms = silence_ms = 0
                            in_speech = False
                            pre_roll.clear()
                            continue
                    if chunk_ms >= cfg.max_chunk_ms:
                        self.chunks_at_max_cap += 1
                        self._flush(buffer, chunk_start_offset, chunk_ms)
                        buffer.clear()
                        chunk_ms = silence_ms = 0
                        in_speech = False
                        pre_roll.clear()
                else:
                    if is_speech:
                        in_speech = True
                        pre_roll_bytes = b"".join(pre_roll)
                        chunk_start_byte = (
                            elapsed_bytes - len(frame) - len(pre_roll_bytes)
                        )
                        chunk_start_offset = chunk_start_byte / bytes_per_second
                        buffer.extend(pre_roll_bytes)
                        buffer.extend(frame)
                        chunk_ms = (len(pre_roll) + 1) * cfg.frame_ms
                        silence_ms = 0
                        pre_roll.clear()
                    else:
                        pre_roll.append(frame)

            if in_speech and buffer:
                self._flush(buffer, chunk_start_offset, chunk_ms)
        except Exception as e:
            print(f"❌ [{self.name}] capture error: {e}")

    def _flush(self, buf: bytearray, offset_s: float, chunk_ms: int) -> None:
        if not buf:
            return
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        fname = self.temp_dir / f"chunk_{self.speaker}_{int(time.time() * 1000)}.wav"
        try:
            write_wav(fname, bytes(buf), self.audio_cfg)
        except Exception as e:
            print(f"❌ [{self.name}] could not write chunk: {e}")
            return
        self.chunks_emitted += 1
        self.chunk_durations_ms.append(chunk_ms)
        self.on_chunk(CaptureChunk(
            path=fname, speaker=self.speaker, offset_s=offset_s, timestamp=ts,
        ))


class DualCapture:
    """Two parallel `ffmpeg` pipelines: mic (you) + monitor (others).

    If `chunking=True` (batch mode), each stream goes through VAD and emits
    chunks live. If `chunking=False` (single mode), ffmpeg only writes the
    master WAV.
    """

    def __init__(
        self,
        sources: AudioSources,
        audio_cfg: AudioConfig,
        session_dir: Path,
        session_id: str,
        temp_dir: Path,
        on_chunk: Callable[[CaptureChunk], None],
        chunking: bool = True,
        enable_mic: bool = True,
        enable_system: bool = True,
        on_dead_stream: Callable[[str, dict], None] | None = None,
        part: int = 1,
    ) -> None:
        if not enable_mic and not enable_system:
            raise ValueError(
                "DualCapture requires at least one active stream "
                "(enable_mic=False and enable_system=False is invalid)."
            )

        self.sources = sources
        self.audio_cfg = audio_cfg
        self.session_dir = session_dir
        self.session_id = session_id
        self.temp_dir = temp_dir
        self.on_chunk = on_chunk
        self.chunking = chunking
        self.enable_mic = enable_mic
        self.enable_system = enable_system

        # After a pause (part 2, 3, ...) ffmpeg writes to part files, which
        # join_parts() appends to the masters when the recording closes.
        stem = session_id if part == 1 else f"{session_id}.part{part}"
        self.mic_wav = session_dir / f"{stem}.mic.wav"
        self.monitor_wav = session_dir / f"{stem}.others.wav"
        if chunking:
            self.temp_dir.mkdir(parents=True, exist_ok=True)

        self.mic_process: subprocess.Popen | None = None
        self.monitor_process: subprocess.Popen | None = None
        self.mic_capture: _StreamCapture | None = None
        self.monitor_capture: _StreamCapture | None = None
        self.start_monotonic = 0.0
        self.watchdog: StreamSilenceWatchdog | None = None
        self._on_dead_stream = on_dead_stream

    def start(self) -> None:
        self.start_monotonic = time.monotonic()
        stdout_target = subprocess.PIPE if self.chunking else subprocess.DEVNULL

        if self.enable_mic:
            mic_cmd = build_ffmpeg_command(
                self.sources.mic_format, self.sources.mic_input, self.mic_wav,
                self.audio_cfg, self.audio_cfg.mic_gain,
                self.audio_cfg.afftdn_nf_mic,
                self.audio_cfg.dynaudnorm_f_mic, self.audio_cfg.dynaudnorm_g_mic,
                stream_to_stdout=self.chunking,
            )
            self.mic_process = subprocess.Popen(
                mic_cmd, stdin=subprocess.DEVNULL,
                stdout=stdout_target, stderr=subprocess.PIPE,
                start_new_session=True,
                preexec_fn=_die_with_parent if sys.platform.startswith("linux") else None,
            )

        if self.enable_system:
            monitor_cmd = build_ffmpeg_command(
                self.sources.monitor_format, self.sources.monitor_input,
                self.monitor_wav,
                self.audio_cfg, self.audio_cfg.system_gain,
                self.audio_cfg.afftdn_nf_system,
                self.audio_cfg.dynaudnorm_f_system, self.audio_cfg.dynaudnorm_g_system,
                stream_to_stdout=self.chunking,
            )
            self.monitor_process = subprocess.Popen(
                monitor_cmd, stdin=subprocess.DEVNULL,
                stdout=stdout_target, stderr=subprocess.PIPE,
                start_new_session=True,
                preexec_fn=_die_with_parent if sys.platform.startswith("linux") else None,
            )

        # Health check: if ffmpeg dies within the first 800 ms (invalid
        # sink/source, disconnected device, unsupported format), we catch
        # the error with a useful message instead of silently recording an
        # empty WAV.
        self._health_check(deadline_ms=800)

        for proc, fmt, source in (
            (self.mic_process, self.sources.mic_format, self.sources.mic_input),
            (self.monitor_process, self.sources.monitor_format, self.sources.monitor_input),
        ):
            if proc is not None and fmt == "pulse" and not _pin_pulse_stream(proc.pid, source):
                print(f"⚠️  Could not pin {source}; it may follow default-device changes.")

        if self.chunking:
            if self.enable_mic and self.mic_process is not None:
                self.mic_capture = _StreamCapture(
                    "mic", "you", self.mic_process, self.on_chunk,
                    self.audio_cfg, self.temp_dir,
                )
                self.mic_capture.start()
            if self.enable_system and self.monitor_process is not None:
                self.monitor_capture = _StreamCapture(
                    "monitor", "others", self.monitor_process, self.on_chunk,
                    self.audio_cfg, self.temp_dir,
                )
                self.monitor_capture.start()
        elif self._on_dead_stream is not None and self.enable_system:
            # Single mode opens no stdout stream, so the master WAVs are the
            # only evidence a device is alive. A monitor that delivers exact
            # zeros for a minute while the mic is loud means the whole meeting
            # is being written to a file that will never be recoverable.
            self.watchdog = StreamSilenceWatchdog(
                masters={"mic": self.mic_wav, "monitor": self.monitor_wav},
                audio_cfg=self.audio_cfg,
                on_dead_stream=self._on_dead_stream,
            )
            self.watchdog.start()

    def is_alive(self) -> bool:
        if self.chunking:
            for cap in (self.mic_capture, self.monitor_capture):
                if cap and cap.thread.is_alive():
                    return True
            return False
        # In single mode, alive as long as at least one ffmpeg keeps running.
        for proc in (self.mic_process, self.monitor_process):
            if proc and proc.poll() is None:
                return True
        return False

    def stop(self) -> None:
        # 1) Ask ffmpeg to shut down cleanly (it will close stdout and let us read EOF).
        for proc in (self.mic_process, self.monitor_process):
            if proc and proc.poll() is None:
                try:
                    proc.send_signal(signal.SIGINT)
                except Exception:
                    pass

        # 2) Wait for ffmpeg with escalating severity.
        for proc in (self.mic_process, self.monitor_process):
            if not proc:
                continue
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()

        # 3) Wait for the capture threads to finish their final flush.
        for cap in (self.mic_capture, self.monitor_capture):
            if cap:
                cap.stop()
                cap.join(timeout=15)

        if self.watchdog is not None:
            self.watchdog.stop()

    @property
    def masters(self) -> dict[str, Path]:
        """speaker→master WAV map, only for the enabled streams."""
        out: dict[str, Path] = {}
        if self.enable_mic:
            out["you"] = self.session_dir / f"{self.session_id}.mic.wav"
        if self.enable_system:
            out["others"] = self.session_dir / f"{self.session_id}.others.wav"
        return out

    def audio_health(self) -> dict[str, dict[str, float]]:
        """Per-stream report: lifetime peak, recent peak (5s) and active time."""
        out: dict[str, dict[str, float]] = {}
        for label, cap in (("mic", self.mic_capture), ("monitor", self.monitor_capture)):
            if cap is None:
                out[label] = {
                    "peak_rms": 0.0, "recent_rms": 0.0,
                    "active_s": 0.0, "bytes": 0.0,
                }
                continue
            recent = (
                max((rms for _, rms in cap.recent_window), default=0.0)
                if cap.recent_window else 0.0
            )
            out[label] = {
                "peak_rms": cap.peak_rms,
                "recent_rms": recent,
                "active_s": cap.active_seconds,
                "bytes": float(cap.bytes_read),
            }
        return out

    def metrics(self) -> dict[str, dict[str, float | int]]:
        """Lifetime per-stream metrics for `session_*.metrics.json`.

        Call ONLY after `stop()` (the threads are no longer writing to the
        counters). Computes:
        - silence_ratio: fraction of silent frames over the total
        - chunks_emitted / chunks_at_max_cap: how many chunks were emitted
          and how many were cut off at the hard cap (a symptom of VAD not
          detecting the end of the phrase)
        - avg_chunk_duration_ms: average duration of emitted chunks
        - rms_mean / rms_p50 / rms_p95: per-frame RMS stats
        """
        out: dict[str, dict[str, float | int]] = {}
        for label, cap in (("mic", self.mic_capture), ("monitor", self.monitor_capture)):
            if cap is None:
                out[label] = {
                    "frames_total": 0,
                    "frames_silent": 0,
                    "silence_ratio": 0.0,
                    "active_s": 0.0,
                    "peak_rms": 0.0,
                    "rms_mean": 0.0,
                    "rms_p50": 0.0,
                    "rms_p95": 0.0,
                    "chunks_emitted": 0,
                    "chunks_at_max_cap": 0,
                    "avg_chunk_duration_ms": 0.0,
                }
                continue
            silence_ratio = (
                cap.frames_silent / cap.frames_total if cap.frames_total else 0.0
            )
            if cap.rms_history:
                arr = np.asarray(cap.rms_history, dtype=np.float32)
                rms_mean = float(arr.mean())
                rms_p50 = float(np.percentile(arr, 50))
                rms_p95 = float(np.percentile(arr, 95))
            else:
                rms_mean = rms_p50 = rms_p95 = 0.0
            avg_chunk_ms = (
                sum(cap.chunk_durations_ms) / len(cap.chunk_durations_ms)
                if cap.chunk_durations_ms else 0.0
            )
            out[label] = {
                "frames_total": cap.frames_total,
                "frames_silent": cap.frames_silent,
                "silence_ratio": round(silence_ratio, 4),
                "active_s": round(cap.active_seconds, 2),
                "peak_rms": round(cap.peak_rms, 2),
                "rms_mean": round(rms_mean, 2),
                "rms_p50": round(rms_p50, 2),
                "rms_p95": round(rms_p95, 2),
                "chunks_emitted": cap.chunks_emitted,
                "chunks_at_max_cap": cap.chunks_at_max_cap,
                "avg_chunk_duration_ms": round(avg_chunk_ms, 1),
            }
        return out

    def _health_check(self, deadline_ms: int) -> None:
        """Wait briefly and verify both ffmpeg processes are still alive."""
        deadline = time.monotonic() + deadline_ms / 1000.0
        while time.monotonic() < deadline:
            problems = self._collect_dead_processes()
            if problems:
                self._abort_with_errors(problems)
            time.sleep(0.05)
        # One final check at the end of the deadline.
        problems = self._collect_dead_processes()
        if problems:
            self._abort_with_errors(problems)

    def _collect_dead_processes(self) -> list[tuple[str, subprocess.Popen]]:
        problems: list[tuple[str, subprocess.Popen]] = []
        if self.mic_process and self.mic_process.poll() is not None:
            problems.append(("mic", self.mic_process))
        if self.monitor_process and self.monitor_process.poll() is not None:
            problems.append(("monitor", self.monitor_process))
        return problems

    def _abort_with_errors(self, problems: list[tuple[str, subprocess.Popen]]) -> None:
        # Kill the other process (if still alive) and build a useful message.
        for proc in (self.mic_process, self.monitor_process):
            if proc and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    pass
        details = []
        for name, proc in problems:
            stderr = b""
            try:
                stderr = proc.stderr.read() if proc.stderr else b""  # type: ignore[union-attr]
            except Exception:
                pass
            msg = stderr.decode(errors="replace").strip() or "(no stderr)"
            details.append(f"  [{name}] exit={proc.returncode}\n    {msg.replace(chr(10), chr(10) + '    ')}")
        raise RuntimeError(
            "ffmpeg died on startup. Possible causes: wrong sink/source, "
            "disconnected device, audio permissions, unsupported format.\n"
            + "\n".join(details)
        )
