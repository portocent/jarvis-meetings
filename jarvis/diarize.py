"""Diarización de hablantes (separar voces dentro del lado `others`).

Hoy esto es un **stub**: define el contrato y un `NoopDiarizer` que no hace nada.
Mañana se enchufa una implementación real (recomendado: `pyannote.audio`) sin
tocar `capture.py`, `transcribe.py` ni `storage.py`.

Diseño:
    - El audio del usuario (`speaker == "you"`) NO se diariza: ya sabemos quién es.
    - Se diariza solamente el WAV maestro de `others` (los demás participantes).
    - Cada segmento transcrito recibe `speaker_id` (ej. "SPEAKER_00" o "Carlos")
      tras la diarización. `speaker` se mantiene como rol ("you"/"others").
    - Se devuelve una lista de `SpeakerProfile` con métricas y opcionalmente
      embeddings para permitir asignar nombres entre sesiones.

Contrato para implementaciones futuras:
    class PyannoteDiarizer(Diarizer):
        def diarize(self, audio_path, segments, speaker_role="others"):
            # 1. Cargar pipeline pyannote/speaker-diarization-3.1
            # 2. Ejecutar sobre audio_path → lista de (start, end, label)
            # 3. Para cada segmento con speaker == speaker_role:
            #      - buscar el label con mayor solapamiento en [start, end]
            #      - asignarlo a seg.speaker_id (mutación in-place)
            # 4. Construir SpeakerProfile por cada label único, con conteos y
            #    embedding centroide.
            # 5. (Opcional) llamar a voice_profile_store para sustituir
            #    SPEAKER_XX por nombre conocido.
            # 6. Retornar la lista de SpeakerProfile.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .transcribe import TranscribedSegment


# Sufijo del archivo donde el usuario edita `SPEAKER_XX → "Nombre"` para
# una sesión específica. Vive acá (no en `diarize_pyannote.py`) para que
# el resto del código (storage, cli) pueda referenciarlo sin importar el
# backend.
SPEAKERS_TOML_SUFFIX = ".speakers.toml"


def write_speakers_template(
    session_dir: Path,
    session_id: str,
    profiles: "list[SpeakerProfile]",
    overwrite: bool = False,
) -> Path | None:
    """Escribe `<session_id>.speakers.toml` con el listado de speakers a nombrar.

    Es la "interfaz semi-manual" para que el usuario asocie SPEAKER_XX → nombre
    real. Skipea perfiles con `role == "you"` (el usuario es siempre `you`,
    no necesita ID).

    Si `overwrite=False` y el archivo ya existe, no hace nada (devuelve None)
    para no pisar mappings ya editados.
    """
    if not profiles:
        return None
    path = session_dir / f"{session_id}{SPEAKERS_TOML_SUFFIX}"
    if path.exists() and not overwrite:
        return None
    # Filtrar `you` antes de evaluar lista vacía (caso: solo había YOU detectado).
    others = [p for p in profiles if p.role != "you"]
    if not others:
        return None
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(
                "# Mapping de SPEAKER_XX → nombre real para esta sesión.\n"
                "# Editá los valores y volvé a generar los outputs con:\n"
                f"#     jarvis --re-finalize {session_id}\n"
                "# El JSON conserva los IDs crudos como source of truth;\n"
                "# este mapping se aplica al MD/TXT/SRT al regenerar.\n"
                "\n"
                "[speakers]\n"
            )
            for sp in sorted(others, key=lambda p: -p.talk_time_s):
                talk_min = sp.talk_time_s / 60.0
                f.write(
                    f'{sp.id} = ""  # {sp.n_segments} segmentos, '
                    f"{talk_min:.1f} min hablados\n"
                )
    except OSError:
        return None
    return path


@dataclass
class SpeakerProfile:
    """Perfil de un hablante detectado en una sesión.

    `id` es la etiqueta canónica que aparece en `TranscribedSegment.speaker_id`.
    Si la diarización conoce el nombre humano lo refleja en `name`.
    """
    id: str                          # "SPEAKER_00" o nombre asignado
    role: str = "others"             # "you" | "others"
    name: str | None = None          # nombre humano si está identificado
    n_segments: int = 0
    talk_time_s: float = 0.0
    word_count: int = 0
    # Embedding centroide para matching cross-session (futuro).
    # No se persiste por defecto en el JSON; los stores de voz lo manejan aparte.
    embedding: list[float] | None = field(default=None, repr=False)


class Diarizer:
    """Interfaz base. Implementaciones reales viven en submódulos opcionales."""

    enabled: bool = False

    def diarize(
        self,
        audio_path: Path,
        segments: "list[TranscribedSegment]",
        speaker_role: str = "others",
    ) -> list[SpeakerProfile]:
        """Anota `segments` (mutación in-place) con `speaker_id` y retorna perfiles.

        Args:
            audio_path: WAV maestro del rol a diarizar (mono 16 kHz).
            segments: todos los segmentos de la sesión. Sólo se mutan los que
                tengan `speaker == speaker_role`.
            speaker_role: rol a diarizar (típicamente "others").
        """
        raise NotImplementedError


class NoopDiarizer(Diarizer):
    """No hace nada. Default mientras la implementación real no esté lista."""

    enabled = False

    def diarize(
        self,
        audio_path: Path,
        segments: "list[TranscribedSegment]",
        speaker_role: str = "others",
    ) -> list[SpeakerProfile]:
        return []


def make_diarizer(
    backend: str = "noop",
    pyannote_cfg: "PyannoteConfig | None" = None,
    whisperx_cfg: "WhisperXConfig | None" = None,
    whisper_cfg: "WhisperConfig | None" = None,
) -> Diarizer:
    """Factory que selecciona el backend.

    Backends soportados:
      - "noop": no-op (default), no carga ningún modelo.
      - "pyannote": requiere `pyannote.audio` instalado + HF token.
      - "whisperx": pasada extra al cierre con WhisperX (alignment word-level +
        diarización integrada). Vive en el mismo venv que Jarvis (unificado el
        2026-05-17) e invocada por subprocess para aislar VRAM. Mejora la
        atribución de speakers en overlap y produce transcripciones más
        coherentes (menos repeticiones de Whisper). Tarda ~1.5-2× la duración
        del audio en CPU al cierre de la sesión.
    """
    if backend in ("noop", "off", "none", "false"):
        return NoopDiarizer()
    if backend == "pyannote":
        try:
            from .diarize_pyannote import PyannoteDiarizer  # type: ignore
        except ImportError as e:
            raise RuntimeError(
                "Backend 'pyannote' no disponible. Instalá `pip install "
                "pyannote.audio>=3.3` y volvé a intentar."
            ) from e
        return PyannoteDiarizer(cfg=pyannote_cfg)
    if backend == "whisperx":
        from .diarize_whisperx import WhisperXDiarizer  # type: ignore
        return WhisperXDiarizer(
            cfg=whisperx_cfg, whisper_cfg=whisper_cfg, pyannote_cfg=pyannote_cfg,
        )
    raise ValueError(f"Backend de diarización desconocido: {backend}")


# Forward reference para type hints sin import circular en runtime.
if TYPE_CHECKING:
    from .config import PyannoteConfig, WhisperConfig, WhisperXConfig  # noqa: F401
