"""Implementación real de diarización con `pyannote.audio`.

Carga perezosa: `pyannote.audio` se importa SOLO al construir el diarizer
(cuando el usuario pidió explícitamente `--diarize pyannote`). Esto evita
arrastrar la dep a sesiones con `--diarize noop`, que es el default.

Flujo:
    1. Carga el pipeline `pyannote/speaker-diarization-3.1` con el HF token.
    2. Lo corre sobre `audio_path` (el WAV maestro de `others`).
    3. Para cada `TranscribedSegment` con `speaker == speaker_role`, le
       asigna el `SPEAKER_XX` cuyo intervalo de pyannote tiene mayor
       solapamiento temporal con `[seg.start, seg.end]`.
    4. Construye un `SpeakerProfile` por cada label único con stats
       agregados.
    5. (Opcional) Aplica mapping `SPEAKER_XX → "Nombre"` desde
       `<session_dir>/<session_id>.speakers.toml` si existe. Si no existe,
       deja un template inicial para que el usuario lo complete.

El `speakers.toml` es la interfaz semi-manual para nombrar voces. El
voice fingerprinting automático (matching por embeddings cross-session)
queda para §3.9 Bloque B (Fase E).
"""

from __future__ import annotations

import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .diarize import SPEAKERS_TOML_SUFFIX, Diarizer, SpeakerProfile

if TYPE_CHECKING:
    from .config import PyannoteConfig
    from .transcribe import TranscribedSegment


class PyannoteDiarizer(Diarizer):
    """Backend real basado en pyannote-audio 3.x."""

    enabled = True

    def __init__(self, cfg: "PyannoteConfig | None" = None) -> None:
        from .config import PyannoteConfig

        self.cfg = cfg or PyannoteConfig()
        self._pipeline: Any = None  # pyannote.audio.Pipeline, cargado lazy
        self._device_used: str = "cpu"  # se actualiza en _load_pipeline

    # ----- API pública -----

    def diarize(
        self,
        audio_path: Path,
        segments: "list[TranscribedSegment]",
        speaker_role: str = "others",
    ) -> list[SpeakerProfile]:
        target_segments = [s for s in segments if s.speaker == speaker_role]
        if not target_segments:
            return []
        if not audio_path.exists() or audio_path.stat().st_size <= 44:
            return []

        pipeline = self._load_pipeline()
        diarization = self._run_pipeline(pipeline, audio_path)
        if diarization is None:
            return []

        intervals = self._extract_intervals(diarization)
        if not intervals:
            return []

        self._assign_speaker_ids(target_segments, intervals)

        session_dir = audio_path.parent
        session_id = self._infer_session_id(audio_path)
        mapping = self._load_mapping(session_dir, session_id)
        if mapping:
            self._apply_mapping(target_segments, mapping)

        profiles = self._build_profiles(target_segments, mapping, speaker_role)

        if not mapping:
            self._write_template(session_dir, session_id, profiles)

        return profiles

    # ----- Carga del pipeline -----

    def _load_pipeline(self) -> Any:
        if self._pipeline is not None:
            return self._pipeline
        try:
            from pyannote.audio import Pipeline
        except ImportError as e:
            raise RuntimeError(
                "`pyannote.audio` no está instalado. Ejecutá:\n"
                "    pip install --user 'pyannote.audio>=3.3'"
            ) from e

        token = os.environ.get(self.cfg.hf_token_env)
        if not token:
            raise RuntimeError(
                f"Falta el token de Hugging Face en la variable de entorno "
                f"`${self.cfg.hf_token_env}`. Generá uno en "
                f"https://huggingface.co/settings/tokens y exportalo, o "
                f"cambiá `diarize.pyannote.hf_token_env` en el config."
            )

        # pyannote.audio 3.x usa `use_auth_token=`, 4.x lo renombró a `token=`
        # (alineado con huggingface_hub). Intentamos el nombre moderno primero
        # y caemos al legacy si el firmamento no lo acepta.
        pipeline = None
        last_error: Exception | None = None
        for kwarg_name in ("token", "use_auth_token"):
            try:
                pipeline = Pipeline.from_pretrained(
                    self.cfg.pipeline, **{kwarg_name: token}
                )
                break
            except TypeError as e:
                last_error = e
                continue
            except Exception as e:  # pragma: no cover - depende de red / HF
                raise RuntimeError(
                    f"No se pudo cargar `{self.cfg.pipeline}`. "
                    f"Verificá que aceptaste sus términos de uso en su página "
                    f"de Hugging Face (y los de `pyannote/segmentation-3.0`). "
                    f"Error original: {e}"
                ) from e
        if pipeline is None:
            raise RuntimeError(
                f"Pipeline.from_pretrained() no aceptó ni `token=` ni "
                f"`use_auth_token=`. ¿Versión de pyannote.audio incompatible? "
                f"Último error: {last_error}"
            )

        device = self._resolve_device()
        try:
            import torch
        except ImportError:
            torch = None  # type: ignore[assignment]

        # MPS (Apple Silicon): activamos el fallback automático a CPU para ops
        # que el backend Metal no implementa todavía. Mejora la probabilidad
        # de que la inferencia termine en M-series. Ver caveat conocido en
        # M4 + torch 2.11 + pyannote 4.0.4 documentado en el README.
        if device == "mps":
            os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

        # En CPU maximizamos los hilos de torch para diarización: por defecto
        # torch toma 1 thread intra-op (lento). El usuario puede forzar un
        # valor exacto vía `cpu_threads` en el config; 0 ⇒ os.cpu_count().
        if torch is not None and (device is None or device == "cpu"):
            cores = self.cfg.cpu_threads if self.cfg.cpu_threads > 0 else (os.cpu_count() or 1)
            try:
                torch.set_num_threads(int(cores))
                # set_num_interop_threads solo se puede llamar una vez por
                # proceso y antes de cualquier op; lo intentamos best-effort.
                try:
                    torch.set_num_interop_threads(max(1, int(cores) // 2))
                except RuntimeError:
                    pass
            except Exception:
                pass

        self._device_used = device or "cpu"
        if device and device != "cpu":
            try:
                assert torch is not None
                pipeline.to(torch.device(device))
            except Exception as e:
                # En Mac MPS o GPUs con drivers raros esto puede fallar
                # post-load (op no soportada, OOM, etc.). Loggeamos y
                # seguimos en CPU en vez de matar la sesión.
                import sys

                print(
                    f"⚠️  No se pudo mover pyannote a `{device}` "
                    f"({type(e).__name__}: {e}); usando CPU.",
                    file=sys.stderr,
                )
                self._device_used = "cpu"

        self._pipeline = pipeline
        return pipeline

    def _resolve_device(self) -> str | None:
        """Resuelve `cfg.device` a un identificador concreto para torch.

        - `auto` en Linux/Windows con NVIDIA → `cuda`.
        - `auto` en Mac (Apple Silicon) → `cpu` por elección conservadora:
          MPS está disponible pero pyannote-audio tiene historial de
          ops no soportadas en MPS. Si el usuario quiere probarlo, debe
          setear explícitamente `device = "mps"` en el config.
        - `auto` en cualquier otro caso → `cpu`.
        - Valor explícito (`cuda`/`cpu`/`mps`) → se respeta tal cual.
        """
        device = self.cfg.device
        if device != "auto":
            return device
        try:
            import torch
        except ImportError:
            return None
        if torch.cuda.is_available():
            return "cuda"
        return "cpu"

    # ----- Ejecución -----

    def _run_pipeline(self, pipeline: Any, audio_path: Path) -> Any:
        kwargs: dict[str, Any] = {}
        if self.cfg.num_speakers is not None:
            kwargs["num_speakers"] = self.cfg.num_speakers
        else:
            if self.cfg.min_speakers is not None:
                kwargs["min_speakers"] = self.cfg.min_speakers
            if self.cfg.max_speakers is not None:
                kwargs["max_speakers"] = self.cfg.max_speakers

        try:
            return pipeline(str(audio_path), **kwargs)
        except Exception as e:
            # Retry-en-CPU si el fallo huele a backend GPU (MPS / CUDA): bug
            # conocido en M4 + torch 2.11 (pytorch/pytorch#181650) y casos
            # de op no soportada en MPS / OOM. El usuario prefiere que la
            # sesión se complete (aunque sea más lenta) a perder los datos.
            if self._device_used not in ("cuda", "mps"):
                raise
            msg = str(e).lower()
            mps_signals = ("mps", "metal", "shader", "read-only bytes")
            if not any(s in msg for s in mps_signals) and "cuda" not in msg:
                raise
            import sys

            print(
                f"⚠️  pyannote falló en `{self._device_used}` durante la inferencia "
                f"({type(e).__name__}: {e}). Reintentando en CPU...",
                file=sys.stderr,
            )
            try:
                import torch

                pipeline.to(torch.device("cpu"))
            except Exception:
                pass
            self._device_used = "cpu"
            return pipeline(str(audio_path), **kwargs)

    @staticmethod
    def _extract_intervals(
        diarization: Any,
    ) -> list[tuple[float, float, str]]:
        """Devuelve [(start, end, label), ...] desde el output del pipeline.

        Soporta dos formatos:
          - pyannote 3.x: `pyannote.core.Annotation` directo con `.itertracks()`.
          - pyannote 4.x: `DiarizeOutput(speaker_diarization,
            exclusive_speaker_diarization, speaker_embeddings)`. Preferimos
            `exclusive_speaker_diarization` para asignar `speaker_id` por
            overlap sin ambigüedad (un timepoint = un solo speaker).
        """
        annotation = diarization
        # pyannote 4.x: extraer el Annotation que tiene .itertracks().
        if not hasattr(annotation, "itertracks"):
            for attr in ("exclusive_speaker_diarization", "speaker_diarization"):
                candidate = getattr(annotation, attr, None)
                if candidate is not None and hasattr(candidate, "itertracks"):
                    annotation = candidate
                    break
            else:
                raise RuntimeError(
                    f"Output del pipeline no expone `.itertracks()` ni "
                    f"`speaker_diarization`/`exclusive_speaker_diarization`. "
                    f"Tipo recibido: {type(diarization).__name__}"
                )

        intervals: list[tuple[float, float, str]] = []
        for turn, _, label in annotation.itertracks(yield_label=True):
            intervals.append((float(turn.start), float(turn.end), str(label)))
        intervals.sort(key=lambda x: x[0])
        return intervals

    @staticmethod
    def _assign_speaker_ids(
        segments: "list[TranscribedSegment]",
        intervals: list[tuple[float, float, str]],
    ) -> None:
        """Asigna `speaker_id` por máximo solapamiento temporal."""
        for seg in segments:
            best_label: str | None = None
            best_overlap = 0.0
            for start, end, label in intervals:
                if end < seg.start:
                    continue
                if start > seg.end:
                    break
                overlap = min(seg.end, end) - max(seg.start, start)
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_label = label
            if best_label is not None:
                seg.speaker_id = best_label

    # ----- speakers.toml (mapping semi-manual) -----

    @staticmethod
    def _infer_session_id(audio_path: Path) -> str:
        """Recupera el `session_id` desde el nombre del WAV.

        El WAV se llama `<session_id>.others.wav`, así que el id es el
        prefijo antes del primer `.`.
        """
        name = audio_path.name
        if ".others.wav" in name:
            return name.split(".others.wav", 1)[0]
        return audio_path.stem

    def _load_mapping(self, session_dir: Path, session_id: str) -> dict[str, str]:
        path = session_dir / f"{session_id}{SPEAKERS_TOML_SUFFIX}"
        if not path.exists():
            return {}
        try:
            try:
                import tomllib  # type: ignore[import-not-found]
            except ImportError:  # pragma: no cover
                import tomli as tomllib  # type: ignore[no-redef]
            with open(path, "rb") as f:
                data = tomllib.load(f)
        except Exception:
            return {}

        speakers = data.get("speakers", data)
        if not isinstance(speakers, dict):
            return {}
        mapping: dict[str, str] = {}
        for key, value in speakers.items():
            if not isinstance(key, str):
                continue
            if value is None:
                continue
            name = str(value).strip()
            if name:
                mapping[key] = name
        return mapping

    @staticmethod
    def _apply_mapping(
        segments: "list[TranscribedSegment]", mapping: dict[str, str]
    ) -> None:
        for seg in segments:
            if seg.speaker_id and seg.speaker_id in mapping:
                seg.speaker_id = mapping[seg.speaker_id]

    @staticmethod
    def _write_template(
        session_dir: Path,
        session_id: str,
        profiles: list[SpeakerProfile],
    ) -> Path | None:
        if not profiles:
            return None
        path = session_dir / f"{session_id}{SPEAKERS_TOML_SUFFIX}"
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(
                    "# Mapping de SPEAKER_XX → nombre real para esta sesión.\n"
                    "# Editá los valores y volvé a generar los outputs con:\n"
                    f"#     jarvis re-finalize {session_id}\n"
                    "# El JSON conserva los IDs crudos como source of truth;\n"
                    "# este mapping se aplica al MD/TXT/SRT al regenerar.\n"
                    "\n"
                    "[speakers]\n"
                )
                for sp in sorted(profiles, key=lambda p: -p.talk_time_s):
                    if sp.role == "you":
                        continue
                    talk_min = sp.talk_time_s / 60.0
                    f.write(
                        f'{sp.id} = ""  # {sp.n_segments} segmentos, '
                        f"{talk_min:.1f} min hablados\n"
                    )
        except OSError:
            return None
        return path

    # ----- Perfiles agregados -----

    @staticmethod
    def _build_profiles(
        segments: "list[TranscribedSegment]",
        mapping: dict[str, str],
        speaker_role: str,
    ) -> list[SpeakerProfile]:
        by_id: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"segs": 0, "words": 0, "talk_s": 0.0, "raw_id": None}
        )
        for seg in segments:
            if not seg.speaker_id:
                continue
            entry = by_id[seg.speaker_id]
            entry["segs"] += 1
            entry["words"] += len(seg.text.split())
            entry["talk_s"] += max(0.0, seg.end - seg.start)

        # Resolver el raw_id ("SPEAKER_00") para cada display_id mapeado.
        reverse: dict[str, str] = Counter()  # type: ignore[assignment]
        reverse = {v: k for k, v in mapping.items()}

        profiles: list[SpeakerProfile] = []
        for display_id, stats in by_id.items():
            raw_id = reverse.get(display_id, display_id)
            name = display_id if display_id != raw_id else None
            profiles.append(
                SpeakerProfile(
                    id=display_id,
                    role=speaker_role,
                    name=name,
                    n_segments=stats["segs"],
                    talk_time_s=stats["talk_s"],
                    word_count=stats["words"],
                )
            )
        profiles.sort(key=lambda p: -p.talk_time_s)
        return profiles
