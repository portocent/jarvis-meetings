"""Worker de transcripción basado en faster-whisper.

Consume `CaptureChunk`s desde una cola, transcribe cada uno con Whisper y
emite `TranscribedSegment` al callback (típicamente `SessionWriter.add_segment`).

Mantiene un rolling context por idioma y por hablante para mejorar coherencia
sin contaminar entre cadenas (`condition_on_previous_text=False` a nivel de Whisper).
"""

from __future__ import annotations

import queue
import re
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from typing import Callable

from .capture import CaptureChunk
from .config import WhisperConfig, resolve_device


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
        # Blacklist normalizada una sola vez al construir.
        self._hallucination_set: set[str] = {
            _normalize_text(p) for p in cfg.hallucination_blacklist if p and p.strip()
        }
        # Contador opcional para diagnóstico/log futuro.
        self.hallucinations_dropped: int = 0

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

    # ----- Interno -----

    def _load_model(self) -> None:
        from faster_whisper import WhisperModel  # import perezoso

        self.device, self.compute_type = resolve_device(self.cfg)
        if self.device == "cpu" and self.cfg.model_size in ("large-v3", "large-v2", "large"):
            self._print(
                f"⚠️  Usando '{self.cfg.model_size}' en CPU: probablemente más lento "
                f"que tiempo real. Considera --model medium o small."
            )
        self._print(
            f"🧠 [JARVIS] Cargando {self.cfg.model_size} "
            f"({self.device}, {self.compute_type})..."
        )
        self.model = WhisperModel(
            self.cfg.model_size, device=self.device, compute_type=self.compute_type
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
            if self._is_hallucination(text):
                self.hallucinations_dropped += 1
                self._print(
                    f"🧹 [{lang}/{chunk.speaker}] hallucination descartada: {text!r}"
                )
                continue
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

    def _is_hallucination(self, text: str) -> bool:
        """True si `text`, tras normalizar, está en la blacklist conocida.

        Whisper inventa frases firma del dataset de subtítulos (YouTube)
        cuando recibe silencio / ruido leve que pasa la VAD. Esto las elimina
        comparando contra una lista fija (override-able vía TOML).
        """
        if not self._hallucination_set:
            return False
        norm = _normalize_text(text)
        if not norm:
            return True  # texto que tras normalizar quedó vacío
        return norm in self._hallucination_set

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
