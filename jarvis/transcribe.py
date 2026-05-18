"""Worker de transcripción basado en faster-whisper.

Consume `CaptureChunk`s desde una cola, transcribe cada uno con Whisper y
emite `TranscribedSegment` al callback (típicamente `SessionWriter.add_segment`).

Mantiene un rolling context por idioma y por hablante para mejorar coherencia
sin contaminar entre cadenas (`condition_on_previous_text=False` a nivel de Whisper).
"""

from __future__ import annotations

import queue
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from typing import Any, Callable

from .capture import CaptureChunk
from .config import WhisperConfig, resolve_cpu_threads, resolve_device


# Caracteres no alfanuméricos (excepto ♪ que queremos preservar para detectar
# segmentos musicales típicos) los reemplazamos por espacio antes de comparar.
_NORMALIZE_RX = re.compile(r"[^\w\s♪]", re.UNICODE)
_COLLAPSE_RX = re.compile(r"\s+")


def _normalize_text(text: str) -> str:
    """Lowercase + sin puntuación + espacios colapsados.

    Pensado para comparar texto generado por Whisper contra una blacklist
    estable. Usar SOLO para matching, no para almacenar.
    """
    cleaned = _NORMALIZE_RX.sub(" ", text.lower())
    return _COLLAPSE_RX.sub(" ", cleaned).strip()


def _proc_vram_mb() -> float:
    """Devuelve VRAM usada por ESTE proceso en MB (suma de todas las GPUs).

    Usa pynvml (vía nvidia-ml-py3) si está, sino cae a `nvidia-smi`. Si nada
    está disponible devuelve 0.0 sin lanzar excepción.

    Es necesario porque faster-whisper usa CTranslate2 y NO torch, así que
    `torch.cuda.memory_allocated()` reporta 0 aunque el modelo ocupe varios GB.
    `nvidia-smi --query-compute-apps` sí ve la VRAM real del proceso.
    """
    import os

    pid = os.getpid()
    try:
        import pynvml  # type: ignore

        pynvml.nvmlInit()
        total_bytes = 0
        for i in range(pynvml.nvmlDeviceGetCount()):
            handle = pynvml.nvmlDeviceGetHandleByIndex(i)
            for proc in pynvml.nvmlDeviceGetComputeRunningProcesses(handle):
                if proc.pid == pid:
                    total_bytes += proc.usedGpuMemory or 0
        pynvml.nvmlShutdown()
        return total_bytes / (1024 * 1024)
    except Exception:
        pass

    # Fallback: nvidia-smi.
    try:
        import subprocess

        out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        total_mb = 0.0
        for line in out.stdout.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit() and int(parts[0]) == pid:
                try:
                    total_mb += float(parts[1])
                except ValueError:
                    pass
        return total_mb
    except Exception:
        return 0.0


@dataclass
class TranscribedSegment:
    speaker: str            # rol respecto al usuario: "you" | "others"
    start: float
    end: float
    text: str
    lang: str
    timestamp: str
    no_speech_prob: float
    avg_logprob: float
    # ID anónimo o nombrado producido por diarización (ej. "SPEAKER_00" o "Carlos").
    # None mientras no se haya ejecutado diarización sobre la sesión.
    speaker_id: str | None = None


class Transcriber:
    def __init__(
        self,
        cfg: WhisperConfig,
        on_segment: Callable[[TranscribedSegment], None],
        printer: Callable[[str], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.on_segment = on_segment
        self.queue: queue.Queue = queue.Queue()
        self.model = None  # cargado en el worker
        self.device: str = "?"
        self.compute_type: str = "?"
        # Rolling context por (lang, speaker) para no mezclar hilos de conversación.
        self.rolling: dict[tuple[str, str], str] = {}
        self.worker = Thread(target=self._run, daemon=True, name="transcriber")
        self._print = printer if printer is not None else print
        # Blacklist: mapeamos `normalizado → original` para poder reportar qué
        # patrón disparó cada drop en las métricas.
        self._hallucination_map: dict[str, str] = {
            _normalize_text(p): p
            for p in cfg.hallucination_blacklist
            if p and p.strip()
        }
        # Contadores para `session_*.metrics.json` (lectura post-shutdown).
        self.hallucinations_dropped: int = 0
        self.hallucinations_by_pattern: Counter[str] = Counter()
        # Cuántas veces Whisper cayó a temperatura > 0.0 (señal de audio
        # difícil / vocab raro). `temperature_fallback_by_step` desglosa por
        # el valor exacto al que cayó.
        self.temperature_fallback_count: int = 0
        self.temperature_fallback_by_step: Counter[float] = Counter()

    # ----- API pública -----

    def start(self) -> None:
        self.worker.start()

    def submit(self, chunk: CaptureChunk) -> None:
        self.queue.put(chunk)

    def wait_drain(self) -> None:
        self.queue.join()

    def shutdown(self, timeout: float = 60.0) -> None:
        self.queue.put(None)
        self.worker.join(timeout=timeout)

    def unload(self) -> dict:
        """Libera el modelo y VRAM/RAM asociadas.

        Llamarlo después de `shutdown()` y antes de la diarización (especialmente
        si esta usa CUDA, como WhisperX) para evitar que dos modelos peleen por
        la misma VRAM.

        faster-whisper usa CTranslate2 (no torch directamente), así que para medir
        VRAM real del proceso usamos `pynvml` o `nvidia-smi`. Si ninguno está
        disponible, devuelve `freed_mb=0.0` pero el descargo sigue ocurriendo.

        Returns:
            Diccionario con estadísticas: `{"freed_mb": float, "device": str}`.
        """
        import gc

        stats = {"freed_mb": 0.0, "device": self.device or "unknown"}
        before_mb = _proc_vram_mb() if self.device == "cuda" else 0.0

        self.model = None
        gc.collect()

        if self.device == "cuda":
            try:
                import torch  # type: ignore

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                    torch.cuda.synchronize()
            except Exception:
                pass
            after_mb = _proc_vram_mb()
            if before_mb > 0 and after_mb >= 0:
                stats["freed_mb"] = max(0.0, before_mb - after_mb)
        return stats

    # ----- Interno -----

    def _load_model(self) -> None:
        from faster_whisper import WhisperModel  # import perezoso

        self.device, self.compute_type = resolve_device(self.cfg)
        if self.device == "cpu" and self.cfg.model_size in ("large-v3", "large-v2", "large"):
            # En CPUs modernas con muchos cores (Ryzen/i7/i9 12+ threads,
            # Apple M3/M4) large-v3 INT8 alcanza realtime sin problema. En
            # CPUs más viejas / con pocos cores la cola puede crecer.
            # Sugerencia, no warning duro.
            self._print(
                f"ℹ️  Modelo '{self.cfg.model_size}' en CPU: en hardware moderno "
                f"(12+ cores, M3/M4) alcanza realtime; en CPUs con 4-8 cores "
                f"considerá --model medium si ves la cola crecer."
            )

        # En CPU resolvemos cuántos threads usar (0 = todos los cores físicos
        # según CTranslate2; nosotros mostramos os.cpu_count() para que el
        # usuario sepa qué techo está pidiendo). En GPU pasamos cpu_threads=0
        # para no limitar accidentalmente la cola de preprocesado.
        cpu_threads_kw = 0
        threads_msg = ""
        if self.device == "cpu":
            cpu_threads_kw = self.cfg.cpu_threads or 0
            effective = resolve_cpu_threads(self.cfg)
            threads_msg = (
                f", threads={cpu_threads_kw or 'auto'} (~{effective} cores), "
                f"workers={self.cfg.num_workers}"
            )

        self._print(
            f"🧠 [JARVIS] Cargando {self.cfg.model_size} "
            f"({self.device}, {self.compute_type}{threads_msg})..."
        )
        self.model = WhisperModel(
            self.cfg.model_size,
            device=self.device,
            compute_type=self.compute_type,
            cpu_threads=cpu_threads_kw,
            num_workers=max(1, int(self.cfg.num_workers)),
        )
        self._print("🚀 [JARVIS] Motor de transcripción listo.")

    def _pick_language(self, file_path: Path) -> str:
        choice = self.cfg.language
        if choice in ("es", "en"):
            return choice
        try:
            _, _, all_probs = self.model.detect_language(str(file_path))  # type: ignore[union-attr]
            probs = dict(all_probs)
            return "en" if probs.get("en", 0.0) > probs.get("es", 0.0) else "es"
        except Exception:
            return "es"

    def _run(self) -> None:
        self._load_model()
        while True:
            item = self.queue.get()
            try:
                if item is None:
                    return
                self._transcribe(item)
            except Exception as e:
                self._print(f"❌ Error transcribiendo: {e}")
            finally:
                self.queue.task_done()

    def _transcribe(self, chunk: CaptureChunk) -> None:
        if not chunk.path.exists() or chunk.path.stat().st_size <= 44:
            return
        assert self.model is not None

        lang = self._pick_language(chunk.path)
        rolling = self.rolling.get((lang, chunk.speaker), "")
        prompt = self._build_initial_prompt(lang, rolling)

        segments_iter, _info = self.model.transcribe(
            str(chunk.path),
            beam_size=self.cfg.beam_size,
            language=lang,
            initial_prompt=prompt,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=self.cfg.vad_min_silence_ms),
            temperature=self.cfg.temperatures,
            condition_on_previous_text=False,
            log_prob_threshold=self.cfg.log_prob_threshold,
            compression_ratio_threshold=self.cfg.compression_ratio_threshold,
            no_speech_threshold=self.cfg.no_speech_threshold,
        )

        new_texts: list[str] = []
        for seg in segments_iter:
            text = seg.text.strip()
            if not text:
                continue
            if float(getattr(seg, "no_speech_prob", 0.0)) > self.cfg.no_speech_threshold:
                continue
            if float(getattr(seg, "avg_logprob", 0.0)) < self.cfg.log_prob_threshold:
                continue
            matched_pattern = self._match_hallucination(text)
            if matched_pattern is not None:
                self.hallucinations_dropped += 1
                self.hallucinations_by_pattern[matched_pattern] += 1
                self._print(
                    f"🧹 [{lang}/{chunk.speaker}] hallucination descartada: {text!r}"
                )
                continue
            # Trackear si Whisper usó temperatura > 0 (fallback de decoding).
            seg_temp = float(getattr(seg, "temperature", 0.0))
            if seg_temp > 0.0:
                self.temperature_fallback_count += 1
                # Redondear a 1 decimal para agrupar bien las bins (0.2/0.4/0.6).
                self.temperature_fallback_by_step[round(seg_temp, 1)] += 1
            ts_seg = TranscribedSegment(
                speaker=chunk.speaker,
                start=chunk.offset_s + float(seg.start),
                end=chunk.offset_s + float(seg.end),
                text=text,
                lang=lang,
                timestamp=chunk.timestamp,
                no_speech_prob=float(getattr(seg, "no_speech_prob", 0.0)),
                avg_logprob=float(getattr(seg, "avg_logprob", 0.0)),
            )
            self.on_segment(ts_seg)
            new_texts.append(text)

        if new_texts:
            self.rolling[(lang, chunk.speaker)] = " ".join(new_texts[-3:])

        # Sólo borrar chunks temporales, nunca el WAV maestro de la sesión.
        if chunk.path.name.startswith("chunk_"):
            try:
                chunk.path.unlink()
            except OSError:
                pass

    # ----- Filtro de alucinaciones conocidas de Whisper -----

    # Pseudo-pattern usado para reportar drops por texto que quedó vacío al
    # normalizar (no matcheó la blacklist, pero igual lo descartamos).
    _EMPTY_NORMALIZED_PATTERN = "<empty_after_normalize>"

    def _match_hallucination(self, text: str) -> str | None:
        """Devuelve el patrón original de la blacklist que matcheó, o None.

        Whisper inventa frases firma del dataset de subtítulos (YouTube)
        cuando recibe silencio / ruido leve que pasa la VAD. Esto las elimina
        comparando contra una lista fija (override-able vía TOML).

        Si el texto quedó vacío después de normalizar, devolvemos el pattern
        especial `_EMPTY_NORMALIZED_PATTERN` para distinguirlo en las
        métricas de los matches contra patrones reales.
        """
        if not self._hallucination_map:
            return None
        norm = _normalize_text(text)
        if not norm:
            return self._EMPTY_NORMALIZED_PATTERN
        return self._hallucination_map.get(norm)

    # ----- Métricas para session_*.metrics.json -----

    def metrics(self) -> dict[str, Any]:
        """Snapshot de contadores agregados durante la sesión.

        Llamar SOLO después de `shutdown()` (el worker ya no escribe).
        """
        return {
            "hallucinations_dropped": self.hallucinations_dropped,
            "hallucinations_by_pattern": dict(self.hallucinations_by_pattern),
            "temperature_fallback_count": self.temperature_fallback_count,
            "temperature_fallback_by_step": {
                # JSON no soporta floats como keys; convertimos a string.
                f"{k:.1f}": v
                for k, v in sorted(self.temperature_fallback_by_step.items())
            },
        }

    # ----- Construcción de prompts -----

    def _build_initial_prompt(self, lang: str, rolling: str) -> str | None:
        """
        Construye el `initial_prompt` para Whisper.

        Prefijo con nombres propios / términos del dominio (si los hay) seguido
        del rolling context reciente. Whisper trata el prompt como "texto
        previo a la transcripción", así que verlo en lenguaje natural sesga al
        modelo a usar esos tokens si los oye, sin contaminar todo el output.
        """
        nouns = [n.strip() for n in self.cfg.proper_nouns if n and n.strip()]
        parts: list[str] = []
        if nouns:
            joined = ", ".join(nouns)
            if lang == "es":
                parts.append(f"Nombres y términos mencionados: {joined}.")
            else:
                parts.append(f"Names and terms mentioned: {joined}.")
        if rolling:
            parts.append(rolling)
        if not parts:
            return None
        prompt = " ".join(parts)
        # Whisper acepta ~224 tokens; recortamos por longitud de caracteres
        # para mantener el comportamiento previo y dejar siempre al final el
        # rolling (más relevante para coherencia inmediata).
        return prompt[-900:]

    # ----- Helpers para single-pass -----

    def transcribe_master(
        self, wav_path: Path, speaker: str, timestamp: str
    ) -> None:
        """Transcribe un WAV completo (modo single-pass)."""
        from .capture import CaptureChunk as _Chunk
        self._transcribe(_Chunk(path=wav_path, speaker=speaker, offset_s=0.0, timestamp=timestamp))
