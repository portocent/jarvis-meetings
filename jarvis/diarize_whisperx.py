"""Backend de diarización basado en WhisperX (subprocess en venv aislado).

A diferencia de `PyannoteDiarizer`, este backend NO reusa los segmentos de
faster-whisper que ya produjo el pipeline live de Jarvis. Re-transcribe el
WAV maestro con WhisperX para obtener:

  1) Word-level timestamps vía forced alignment wav2vec2 (sub-100ms accuracy).
  2) Diarización pyannote integrada en el mismo pipeline.
  3) Speaker assignment a nivel de PALABRA (no de segmento), lo que evita el
     "winner takes all" del backend pyannote estándar en casos de overlap o
     turn-taking rápido.

El resultado se aplica reemplazando los segmentos con `speaker == speaker_role`
en la lista que recibe `diarize()`. Los segmentos `speaker == "you"` (mic)
quedan intactos.

Diseño subprocess:
    WhisperX ahora vive en el mismo venv que Jarvis (torch unificado en 2.8).
    Lo seguimos ejecutando como subprocess para aislar el modelo pesado
    durante el re-pass: Jarvis libera VRAM con `transcriber.unload()` ANTES
    de invocarlo. Esto evita CUDA OOM en GPUs medianas (8-12 GB) al cargar
    large-v3 + alignment + diar en simultáneo.
    El contrato es un JSON estable vía `tools/run_whisperx.py`.

Errores:
    - Si el subprocess falla, este backend **NO aborta la sesión**: loguea
      el error y devuelve []. Jarvis ya tiene las salidas del pipeline live
      (md/txt/srt) escritas en pyannote/noop. WhisperX es una mejora
      opcional, no un requisito.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .diarize import Diarizer, SpeakerProfile, write_speakers_template

if TYPE_CHECKING:
    from .config import PyannoteConfig, WhisperConfig, WhisperXConfig
    from .transcribe import TranscribedSegment


class WhisperXDiarizer(Diarizer):
    """Backend WhisperX vía subprocess al venv aislado."""

    enabled = True

    def __init__(
        self,
        cfg: "WhisperXConfig | None" = None,
        whisper_cfg: "WhisperConfig | None" = None,
        pyannote_cfg: "PyannoteConfig | None" = None,
    ) -> None:
        from .config import PyannoteConfig, WhisperConfig, WhisperXConfig

        self.cfg = cfg or WhisperXConfig()
        # Necesitamos saber qué modelo / device usar; si cfg.whisperx.model
        # es "auto", caemos al modelo configurado para el pipeline live.
        self.whisper_cfg = whisper_cfg or WhisperConfig()
        # Reusamos hints de speakers desde el bloque pyannote (mismos flags
        # CLI: --num-speakers / --min-speakers / --max-speakers).
        self.pyannote_cfg = pyannote_cfg or PyannoteConfig()

    # ----- API pública -----

    def diarize(
        self,
        audio_path: Path,
        segments: "list[TranscribedSegment]",
        speaker_role: str = "others",
    ) -> list[SpeakerProfile]:
        """Live flow: re-transcribe `audio_path` con WhisperX y mergea con `segments`.

        Mantiene el comportamiento histórico: reemplaza in-place los segmentos
        con `speaker == speaker_role` por los frescos de WhisperX, conserva el
        resto (típicamente 'you' del mic).
        """
        # Idioma del corpus de segments: mayoritario.
        lang_counts = Counter(s.lang for s in segments if s.speaker == speaker_role and s.lang)
        if not lang_counts:
            print(
                f"⚠️  WhisperX: no hay segmentos con speaker='{speaker_role}' "
                f"para inferir idioma; skip.",
                file=sys.stderr,
            )
            return []
        lang, _ = lang_counts.most_common(1)[0]

        result = self.run_on_wav(audio_path, speaker_role=speaker_role, lang=lang)
        if result is None:
            return []
        new_segments, profiles = result

        # Reemplazar in-place los segmentos de `speaker_role` por los nuevos.
        # Mantener todo lo demás (típicamente 'you' del mic).
        segments[:] = [s for s in segments if s.speaker != speaker_role] + new_segments
        segments.sort(key=lambda s: s.start)

        # Escribir el template `speakers.toml` para que el usuario nombre los
        # SPEAKER_XX. PyannoteDiarizer lo hacía hace tiempo; el backend WhisperX
        # se había quedado atrás (el CLI mentía: anunciaba "template creado"
        # pero el archivo no se escribía).
        session_dir = audio_path.parent
        session_id = audio_path.stem.split(".")[0]  # session_YYYYMMDD_HHMMSS
        write_speakers_template(session_dir, session_id, profiles)

        return profiles

    def run_on_wav(
        self,
        audio_path: Path,
        speaker_role: str,
        lang: str,
        num_speakers_override: int | None = None,
    ) -> "tuple[list[TranscribedSegment], list[SpeakerProfile]] | None":
        """Corre WhisperX sobre un WAV y devuelve segmentos + perfiles frescos.

        A diferencia de `diarize()`, NO mergea con segmentos previos. Pensado
        para reproceso de sesiones completas (ver `jarvis.reprocess`) donde
        queremos regenerar todo desde cero.

        Args:
            audio_path: WAV a procesar (mono 16 kHz ideal).
            speaker_role: rol que llevarán los segmentos devueltos ("you" |
                "others"). Solo afecta el campo `.speaker`; el `.speaker_id`
                viene de pyannote como SPEAKER_XX.
            lang: código de idioma forzado (en/es/...). Requerido porque
                este método no infiere del corpus previo.
            num_speakers_override: si se provee, fuerza ese N exacto y
                ignora los hints min/max del config. Útil para `mic.wav`
                donde sabemos que hay 1 solo speaker.

        Returns:
            `(segments, profiles)` en éxito, `None` si el subprocess falla
            (loguea al stderr y deja la decisión de continuar al caller).
        """
        if not audio_path.exists() or audio_path.stat().st_size <= 44:
            print(
                f"⚠️  WhisperX: WAV vacío o inexistente ({audio_path}); skip.",
                file=sys.stderr,
            )
            return None

        payload = self._run_subprocess(
            audio_path=audio_path,
            lang=lang,
            num_speakers_override=num_speakers_override,
        )
        if payload is None:
            return None

        self._log_timings(payload, audio_path)
        new_segments = self._segments_from_payload(payload, speaker_role)
        profiles = self._build_profiles(new_segments, speaker_role)
        return new_segments, profiles

    # ----- Internals -----

    def _run_subprocess(
        self,
        audio_path: Path,
        lang: str,
        num_speakers_override: int | None = None,
    ) -> dict | None:
        """Lanza `tools/run_whisperx.py` y devuelve el payload parseado.

        Encapsula resolución de python/runner, device/compute_type, hints
        de speakers, manejo de stderr y errores. Compartido entre el flujo
        live (`diarize()`) y el reproceso (`run_on_wav()`).
        """
        python_bin = self._resolve_python_bin()
        runner = self._resolve_runner_script()
        if python_bin is None:
            print(
                "⚠️  WhisperX: no se encontró ningún Python con `whisperx` instalado.\n"
                f"   sys.executable: {sys.executable}\n"
                "   Verificá uno de estos:\n"
                "     a) Arrancá Jarvis con `.venv/bin/python jarvis_dual.py ...`\n"
                "        (o usá el wrapper `./jarvis_dual ...`)\n"
                "     b) Reinstalá deps: `./scripts/setup.sh --recreate`\n"
                "     c) Si usás un venv custom, exportá: JARVIS_WHISPERX_PYTHON=/path/to/python\n"
                "Skip WhisperX, transcripción live preservada.",
                file=sys.stderr,
            )
            return None
        if runner is None:
            print(
                "⚠️  WhisperX: no se encontró el script runner `tools/run_whisperx.py`. "
                "Reinstalá con:\n    ./scripts/setup.sh --recreate\n"
                "Skip WhisperX, transcripción live preservada.",
                file=sys.stderr,
            )
            return None

        # Resolver model / device / compute_type efectivos.
        model = self.cfg.model if self.cfg.model not in ("auto", "") else self.whisper_cfg.model_size
        device = self.cfg.device if self.cfg.device != "auto" else _resolve_device(self.whisper_cfg)
        if device not in ("cpu", "cuda"):
            # WhisperX (faster-whisper) NO soporta mps; degradar a cpu.
            print(
                f"⚠️  WhisperX: device '{device}' no soportado (faster-whisper "
                f"solo cpu/cuda); usando cpu.",
                file=sys.stderr,
            )
            device = "cpu"
        compute_type = (
            self.cfg.compute_type if self.cfg.compute_type != "auto"
            else ("float16" if device == "cuda" else "int8")
        )

        # Resolver hints de speakers: override > pyannote_cfg.
        if num_speakers_override is not None:
            num_sp: int | None = num_speakers_override
            min_sp: int | None = None
            max_sp: int | None = None
        else:
            num_sp, min_sp, max_sp = self._speaker_hints()

        out_json = Path(tempfile.gettempdir()) / f"jarvis-whisperx-{os.getpid()}.json"
        cmd = [
            str(python_bin), str(runner),
            "--audio", str(audio_path),
            "--output-json", str(out_json),
            "--model", model,
            "--lang", lang,
            "--device", device,
            "--compute-type", compute_type,
            "--batch-size", str(self.cfg.batch_size),
            "--hf-token-env", self.cfg.hf_token_env,
        ]
        # Propagar cpu_threads cuando WhisperX corre en CPU. Usamos el del
        # bloque whisper (compartido); el usuario lo seteó vía CLI o config.
        if device == "cpu":
            cmd += ["--cpu-threads", str(self.whisper_cfg.cpu_threads or 0)]
        if num_sp:
            cmd += ["--num-speakers", str(num_sp)]
        if min_sp:
            cmd += ["--min-speakers", str(min_sp)]
        if max_sp:
            cmd += ["--max-speakers", str(max_sp)]
        if self.cfg.diar_model:
            cmd += ["--diar-model", self.cfg.diar_model]

        print(
            f"🔁 WhisperX: ejecutando re-pass ({model}, {device}, {compute_type}) "
            f"sobre {audio_path.name} ...",
            file=sys.stderr,
        )

        # Pasar el HF_TOKEN al subprocess: lo lee del environ del padre.
        env = os.environ.copy()
        try:
            result = subprocess.run(
                cmd, env=env, timeout=self.cfg.timeout_s,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                check=False,
            )
        except subprocess.TimeoutExpired:
            print(
                f"⚠️  WhisperX: subprocess excedió el timeout de {self.cfg.timeout_s}s; skip.",
                file=sys.stderr,
            )
            return None
        except FileNotFoundError as e:
            print(f"⚠️  WhisperX: no se pudo lanzar el subprocess: {e}", file=sys.stderr)
            return None

        # Reenviar stderr del runner para que el usuario vea los logs `[whisperx-runner] ...`
        stderr_text = result.stderr.decode(errors="replace")
        if stderr_text.strip():
            print(stderr_text, end="", file=sys.stderr)

        if result.returncode != 0:
            hint = self._error_hint(stderr_text, device)
            print(
                f"⚠️  WhisperX: subprocess exit={result.returncode}; skip "
                f"(transcripción live preservada).{hint}",
                file=sys.stderr,
            )
            return None

        if not out_json.exists():
            print(
                f"⚠️  WhisperX: subprocess terminó OK pero no escribió {out_json}; skip.",
                file=sys.stderr,
            )
            return None

        try:
            payload = json.loads(out_json.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"⚠️  WhisperX: JSON inválido ({e}); skip.", file=sys.stderr)
            return None
        finally:
            try:
                out_json.unlink()
            except OSError:
                pass

        return payload

    @staticmethod
    def _log_timings(payload: dict, audio_path: Path) -> None:
        """Imprime el resumen `whisper/align/diarize` del re-pass al stderr."""
        timings = payload.get("timings", {})
        print(
            f"✓ WhisperX ({audio_path.name}): "
            f"{payload.get('audio_duration_s', 0):.1f}s audio en "
            f"{timings.get('total', 0):.1f}s "
            f"(whisper={timings.get('whisper', 0):.1f}s "
            f"align={timings.get('align', 0):.1f}s "
            f"diarize={timings.get('diarize', 0):.1f}s).",
            file=sys.stderr,
        )

    def _resolve_python_bin(self) -> Path | None:
        """Resuelve el intérprete Python a usar para el subprocess.

        Prioridad:
            1. $JARVIS_WHISPERX_PYTHON (env override).
            2. cfg.python_bin si está seteado (legacy: usuarios con
               .venv-whisperx aislado).
            3. sys.executable SI tiene whisperx importable (caso ideal:
               el usuario arrancó Jarvis con .venv/bin/python directamente).
            4. .venv/bin/python del repo si existe Y tiene whisperx.
               (caso típico: el usuario arrancó Jarvis con `python jarvis_dual.py`
               usando el python del sistema, que NO tiene whisperx.)
            5. None (no se encuentra ningún python con whisperx).
        """
        env_override = os.environ.get("JARVIS_WHISPERX_PYTHON")
        if env_override:
            p = Path(env_override)
            if p.exists() and os.access(p, os.X_OK):
                return p
        if self.cfg.python_bin:
            candidates = [
                Path(self.cfg.python_bin),
                Path(__file__).resolve().parent.parent / self.cfg.python_bin,
            ]
            for c in candidates:
                if c.exists() and os.access(c, os.X_OK):
                    return c

        repo_root = Path(__file__).resolve().parent.parent
        candidates_with_check = [
            Path(sys.executable),
            repo_root / ".venv" / "bin" / "python",
            repo_root / ".venv" / "Scripts" / "python.exe",  # Windows/WSL edge case
        ]
        for c in candidates_with_check:
            if not (c.exists() and os.access(c, os.X_OK)):
                continue
            if self._has_whisperx(c):
                return c

        return None

    @staticmethod
    def _has_whisperx(python_bin: Path) -> bool:
        """¿El intérprete tiene `whisperx` importable? Subprocess corto (~200ms)."""
        try:
            r = subprocess.run(
                [str(python_bin), "-c", "import whisperx"],
                capture_output=True, timeout=10, check=False,
            )
            return r.returncode == 0
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return False

    def _resolve_runner_script(self) -> Path | None:
        candidates = [
            Path(self.cfg.runner_script),
            Path(__file__).resolve().parent.parent / self.cfg.runner_script,
        ]
        for c in candidates:
            if c.exists():
                return c
        return None

    @staticmethod
    def _error_hint(stderr_text: str, device: str) -> str:
        """Genera una pista accionable en función del stderr del subprocess."""
        low = stderr_text.lower()
        if "out of memory" in low or "cuda failed" in low:
            return (
                "\n   → Causa probable: VRAM insuficiente en GPU.\n"
                "     Soluciones (en orden de fricción):\n"
                "       • CPU: relanzá con `--cpu` (Jarvis lo propaga a WhisperX).\n"
                "       • Bajá batch: [diarize.whisperx] batch_size = 4 (o 2).\n"
                "       • Modelo más liviano: [diarize.whisperx] model = \"medium\".\n"
                "       • Liberá VRAM (cerrar browser/IDE/otros modelos)."
            )
        if "hf_token" in low or "gated" in low or "401" in low or "huggingface" in low:
            return (
                "\n   → Causa probable: token de Hugging Face faltante/inválido.\n"
                "     Verificá `echo $HF_TOKEN` y aceptación de términos en:\n"
                "       https://hf.co/pyannote/speaker-diarization-community-1\n"
                "       https://hf.co/pyannote/segmentation-3.0"
            )
        if "no module" in low or "modulenotfound" in low:
            return (
                "\n   → Causa probable: venv incompleto (falta whisperx u otra dep).\n"
                "     Reinstalá con:\n"
                "       ./scripts/setup.sh --recreate"
            )
        if "timeout" in low or "timed out" in low:
            return (
                "\n   → Causa probable: timeout descargando modelo (primera ejecución).\n"
                "     Reintentá la sesión; el cache queda en ~/.cache/huggingface/."
            )
        return f"\n   → Device usado: {device}. Revisá los logs `[whisperx-runner]` arriba para el error específico."

    def _speaker_hints(self) -> tuple[int | None, int | None, int | None]:
        """Reusa los hints num/min/max_speakers del bloque pyannote.

        WhisperX no expone hints propios en el config (lo que el usuario
        pasó por CLI ya está en `cfg.diarize.pyannote.*`). Esto evita
        duplicar flags entre backends.
        """
        p = self.pyannote_cfg
        return (p.num_speakers, p.min_speakers, p.max_speakers)

    # Label estable para segments donde pyannote no pudo asignar speaker
    # (overlaps muy cortos, audio borderline, etc.). Aparece como una "voz"
    # más en el speakers.toml; el usuario puede ignorarla o mapearla a un
    # nombre real si la inspección manual identifica de quién era.
    UNKNOWN_SPEAKER_ID = "SPEAKER_UNKNOWN"

    @classmethod
    def _segments_from_payload(
        cls,
        payload: dict,
        speaker_role: str,
    ) -> "list[TranscribedSegment]":
        """Convierte segments+words+speakers de WhisperX a TranscribedSegments.

        Re-segmenta por cambio de speaker dentro de un mismo turno de WhisperX:
        si una oración tiene words asignadas a 2 speakers distintos, emite 2
        TranscribedSegments separados (uno por speaker). Eso preserva la
        ventaja word-level del backend WhisperX.

        Words/segments sin `speaker` (caso raro: pyannote no logró asignar)
        reciben `SPEAKER_UNKNOWN` para no contaminar el display name con el
        rol genérico `others`. El usuario puede ignorar esa entrada o
        renombrarla en `speakers.toml`.
        """
        from datetime import datetime

        from .transcribe import TranscribedSegment

        lang = payload.get("language", "en")
        now_ts = datetime.now().strftime("%H:%M:%S")
        out: list[TranscribedSegment] = []
        for seg in payload.get("segments", []):
            words = seg.get("words") or []
            if not words:
                # Sin alignment para este seg: emitir uno solo con el speaker
                # del segmento (puede ser SPEAKER_UNKNOWN si pyannote no asignó).
                txt = (seg.get("text") or "").strip()
                if not txt:
                    continue
                out.append(TranscribedSegment(
                    speaker=speaker_role,
                    start=float(seg.get("start", 0.0)),
                    end=float(seg.get("end", 0.0)),
                    text=txt,
                    lang=lang,
                    timestamp=now_ts,
                    no_speech_prob=0.0,
                    avg_logprob=0.0,
                    speaker_id=seg.get("speaker") or cls.UNKNOWN_SPEAKER_ID,
                ))
                continue
            # Agrupar palabras consecutivas del mismo speaker en un sub-segmento.
            # Words sin speaker asignado quedan como SPEAKER_UNKNOWN para que
            # NO se mezclen con words que sí tienen speaker (las separamos en
            # turnos distintos, igual que con cualquier otra transición).
            cur_sp: str | None = None
            cur_words: list[str] = []
            cur_start: float | None = None
            cur_end: float | None = None
            for w in words:
                txt = (w.get("word") or "").strip()
                if not txt:
                    continue
                sp = w.get("speaker") or cls.UNKNOWN_SPEAKER_ID
                ws = float(w.get("start", cur_end or 0.0) or 0.0)
                we = float(w.get("end", ws) or ws)
                if cur_sp is None:
                    cur_sp = sp
                    cur_start = ws
                if sp != cur_sp:
                    out.append(TranscribedSegment(
                        speaker=speaker_role,
                        start=cur_start or 0.0,
                        end=cur_end or (cur_start or 0.0),
                        text=" ".join(cur_words),
                        lang=lang,
                        timestamp=now_ts,
                        no_speech_prob=0.0,
                        avg_logprob=0.0,
                        speaker_id=cur_sp,
                    ))
                    cur_sp = sp
                    cur_words = []
                    cur_start = ws
                cur_words.append(txt)
                cur_end = we
            if cur_words:
                out.append(TranscribedSegment(
                    speaker=speaker_role,
                    start=cur_start or 0.0,
                    end=cur_end or (cur_start or 0.0),
                    text=" ".join(cur_words),
                    lang=lang,
                    timestamp=now_ts,
                    no_speech_prob=0.0,
                    avg_logprob=0.0,
                    speaker_id=cur_sp,
                ))
        return out

    @staticmethod
    def _build_profiles(
        segments: "list[TranscribedSegment]",
        speaker_role: str,
    ) -> list[SpeakerProfile]:
        by_id: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"segs": 0, "words": 0, "talk_s": 0.0}
        )
        for seg in segments:
            if not seg.speaker_id:
                continue
            entry = by_id[seg.speaker_id]
            entry["segs"] += 1
            entry["words"] += len(seg.text.split())
            entry["talk_s"] += max(0.0, seg.end - seg.start)

        profiles = [
            SpeakerProfile(
                id=sp_id,
                role=speaker_role,
                name=None,
                n_segments=stats["segs"],
                talk_time_s=stats["talk_s"],
                word_count=stats["words"],
            )
            for sp_id, stats in by_id.items()
        ]
        profiles.sort(key=lambda p: -p.talk_time_s)
        return profiles


def _resolve_device(whisper_cfg: "WhisperConfig") -> str:
    """Replica la lógica de `config.resolve_device` sin import circular."""
    if whisper_cfg.device != "auto":
        return whisper_cfg.device
    try:
        import ctranslate2  # type: ignore

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda"
    except Exception:
        pass
    return "cpu"
