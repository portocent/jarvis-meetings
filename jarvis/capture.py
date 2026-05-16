"""Captura paralela mic + monitor con VAD por stream.

Dos procesos `ffmpeg` independientes:
  - mic       → master `*.mic.wav` + s16le en stdout para chunking en vivo.
  - monitor   → master `*.others.wav` + s16le en stdout para chunking en vivo.

Cada stream tiene su propio hilo VAD-by-RMS que emite `CaptureChunk` con
`speaker = "you" | "others"` a un callback (la cola del transcriptor).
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
    offset_s: float          # offset desde el inicio del stream
    timestamp: str           # hora local hh:mm:ss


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
    """Construye el comando ffmpeg para un stream con pre-procesado.

    Aplica: highpass → afftdn → dynaudnorm → volume
    Si `stream_to_stdout`, divide la salida (asplit) en master WAV + s16le a stdout
    para chunking en vivo. Si no, solo escribe el master WAV.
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
    """Lee stdout de un `ffmpeg`, hace VAD por RMS y emite CaptureChunks."""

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
        # Métricas de salud por stream:
        # - peak_rms: máximo RMS visto desde el inicio
        # - recent_window: deque (monotonic_ts, rms) últimos ~5 s para "nivel actual"
        # - active_seconds: tiempo acumulado donde rms >= silence_rms (señal real)
        self.peak_rms = 0.0
        self.bytes_read = 0
        self.recent_window: collections.deque[tuple[float, float]] = collections.deque()
        self.active_seconds = 0.0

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
                    # Frame parcial al cierre: incorporar si estábamos en speech.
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
                # Mantener sólo los últimos ~5 segundos
                while self.recent_window and now_mono - self.recent_window[0][0] > 5.0:
                    self.recent_window.popleft()
                is_speech = rms_now >= cfg.silence_rms
                if is_speech:
                    self.active_seconds += cfg.frame_ms / 1000.0

                if in_speech:
                    buffer.extend(frame)
                    chunk_ms += cfg.frame_ms
                    if is_speech:
                        silence_ms = 0
                    else:
                        silence_ms += cfg.frame_ms
                        if silence_ms >= cfg.min_silence_ms:
                            self._flush(buffer, chunk_start_offset)
                            buffer.clear()
                            chunk_ms = silence_ms = 0
                            in_speech = False
                            pre_roll.clear()
                            continue
                    if chunk_ms >= cfg.max_chunk_ms:
                        self._flush(buffer, chunk_start_offset)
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
                self._flush(buffer, chunk_start_offset)
        except Exception as e:
            print(f"❌ [{self.name}] error en captura: {e}")

    def _flush(self, buf: bytearray, offset_s: float) -> None:
        if not buf:
            return
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        fname = self.temp_dir / f"chunk_{self.speaker}_{int(time.time() * 1000)}.wav"
        try:
            write_wav(fname, bytes(buf), self.audio_cfg)
        except Exception as e:
            print(f"❌ [{self.name}] no se pudo escribir chunk: {e}")
            return
        self.on_chunk(CaptureChunk(
            path=fname, speaker=self.speaker, offset_s=offset_s, timestamp=ts,
        ))


class DualCapture:
    """Dos pipelines `ffmpeg` paralelos: mic (you) + monitor (others).

    Si `chunking=True` (modo batch), cada stream pasa por VAD y emite chunks en vivo.
    Si `chunking=False` (modo single), ffmpeg sólo escribe el WAV maestro.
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
    ) -> None:
        self.sources = sources
        self.audio_cfg = audio_cfg
        self.session_dir = session_dir
        self.session_id = session_id
        self.temp_dir = temp_dir
        self.on_chunk = on_chunk
        self.chunking = chunking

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
        mic_cmd = build_ffmpeg_command(
            self.sources.mic_format, self.sources.mic_input, self.mic_wav,
            self.audio_cfg, self.audio_cfg.mic_gain,
            self.audio_cfg.afftdn_nf_mic,
            self.audio_cfg.dynaudnorm_f_mic, self.audio_cfg.dynaudnorm_g_mic,
            stream_to_stdout=self.chunking,
        )
        monitor_cmd = build_ffmpeg_command(
            self.sources.monitor_format, self.sources.monitor_input, self.monitor_wav,
            self.audio_cfg, self.audio_cfg.system_gain,
            self.audio_cfg.afftdn_nf_system,
            self.audio_cfg.dynaudnorm_f_system, self.audio_cfg.dynaudnorm_g_system,
            stream_to_stdout=self.chunking,
        )

        self.start_monotonic = time.monotonic()
        stdout_target = subprocess.PIPE if self.chunking else subprocess.DEVNULL
        self.mic_process = subprocess.Popen(
            mic_cmd, stdout=stdout_target, stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self.monitor_process = subprocess.Popen(
            monitor_cmd, stdout=stdout_target, stderr=subprocess.PIPE,
            start_new_session=True,
        )

        # Health check: si ffmpeg muere en los primeros 800 ms (sink/source inválido,
        # dispositivo desconectado, formato no soportado), capturamos el error con
        # un mensaje útil en lugar de quedarnos grabando un WAV vacío en silencio.
        self._health_check(deadline_ms=800)

        if self.chunking:
            self.mic_capture = _StreamCapture(
                "mic", "you", self.mic_process, self.on_chunk,
                self.audio_cfg, self.temp_dir,
            )
            self.monitor_capture = _StreamCapture(
                "monitor", "others", self.monitor_process, self.on_chunk,
                self.audio_cfg, self.temp_dir,
            )
            self.mic_capture.start()
            self.monitor_capture.start()

    def is_alive(self) -> bool:
        if self.chunking:
            for cap in (self.mic_capture, self.monitor_capture):
                if cap and cap.thread.is_alive():
                    return True
            return False
        # En single, viva mientras al menos un ffmpeg siga corriendo.
        for proc in (self.mic_process, self.monitor_process):
            if proc and proc.poll() is None:
                return True
        return False

    def stop(self) -> None:
        # 1) Pedir a ffmpeg que cierre limpio (cerrará stdout y permitirá leer EOF).
        for proc in (self.mic_process, self.monitor_process):
            if proc and proc.poll() is None:
                try:
                    proc.send_signal(signal.SIGINT)
                except Exception:
                    pass

        # 2) Esperar a ffmpeg con escalado de severidad.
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

        # 3) Esperar a que los hilos de captura terminen su flush final.
        for cap in (self.mic_capture, self.monitor_capture):
            if cap:
                cap.stop()
                cap.join(timeout=15)

    @property
    def masters(self) -> dict[str, Path]:
        return {"you": self.mic_wav, "others": self.monitor_wav}

    def audio_health(self) -> dict[str, dict[str, float]]:
        """Reporte por stream: peak histórico, peak reciente (5s) y tiempo activo."""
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

    def _health_check(self, deadline_ms: int) -> None:
        """Espera brevemente y verifica que ambos ffmpeg sigan vivos."""
        deadline = time.monotonic() + deadline_ms / 1000.0
        while time.monotonic() < deadline:
            problems = self._collect_dead_processes()
            if problems:
                self._abort_with_errors(problems)
            time.sleep(0.05)
        # Una última verificación al final del deadline.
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
        # Matamos el otro proceso (si sigue vivo) y construimos un mensaje útil.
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
            msg = stderr.decode(errors="replace").strip() or "(sin stderr)"
            details.append(f"  [{name}] exit={proc.returncode}\n    {msg.replace(chr(10), chr(10) + '    ')}")
        raise RuntimeError(
            "ffmpeg murió al arrancar. Posibles causas: sink/source incorrecto, "
            "dispositivo desconectado, permisos de audio, formato no soportado.\n"
            + "\n".join(details)
        )
