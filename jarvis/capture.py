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
import signal
import subprocess
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from typing import Callable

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

        self.mic_wav = session_dir / f"{session_id}.mic.wav"
        self.monitor_wav = session_dir / f"{session_id}.others.wav"
        if chunking:
            self.temp_dir.mkdir(parents=True, exist_ok=True)

        self.mic_process: subprocess.Popen | None = None
        self.monitor_process: subprocess.Popen | None = None
        self.mic_capture: _StreamCapture | None = None
        self.monitor_capture: _StreamCapture | None = None
        self.start_monotonic = 0.0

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
            )

        # Health check: if ffmpeg dies within the first 800 ms (invalid
        # sink/source, disconnected device, unsupported format), we catch
        # the error with a useful message instead of silently recording an
        # empty WAV.
        self._health_check(deadline_ms=800)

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

    @property
    def masters(self) -> dict[str, Path]:
        """speaker→master WAV map, only for the enabled streams."""
        out: dict[str, Path] = {}
        if self.enable_mic:
            out["you"] = self.mic_wav
        if self.enable_system:
            out["others"] = self.monitor_wav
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
