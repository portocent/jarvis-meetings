"""Persistencia de la sesión: WAVs (delegado a capture), JSON, TXT, SRT y MD.

El MD está diseñado para ser consumido por un LLM downstream (Claude) y separar
metadata del cuerpo de la transcripción.

Layout en disco (desde 2026-05-19): cada sesión vive en su propia carpeta
dentro de `sessions_dir`:

    sessions_dir/
    └── session_20260519_093222/
        ├── session_20260519_093222.json        ← source of truth
        ├── session_20260519_093222.md          ← LLM-friendly
        ├── session_20260519_093222.txt
        ├── session_20260519_093222.srt
        ├── session_20260519_093222.metrics.json
        ├── session_20260519_093222.mic.wav
        ├── session_20260519_093222.others.wav
        ├── session_20260519_093222.speakers.toml
        └── session_20260519_093222.json.bak.<ts>  ← solo si hubo reprocess

Legacy: sesiones anteriores quedaron en layout plano (todos los archivos
directo en `sessions_dir`). `resolve_session_dir()` detecta ambos casos
para mantener compatibilidad. Para migrar legacy a nested, usar
`./jarvis_dual --migrate-sessions`.
"""

from __future__ import annotations

import datetime
import json
import shutil
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from typing import Any

from .diarize import SPEAKERS_TOML_SUFFIX, SpeakerProfile
from .transcribe import TranscribedSegment


# ---------- Resolución de directorio de sesión (legacy + nested) ----------


def resolve_session_dir(
    sessions_root: Path,
    session_id: str,
    *,
    must_exist: bool = True,
) -> Path:
    """Devuelve el directorio donde viven los archivos de una sesión.

    Detecta layout:
      - **Nested** (default desde 2026-05-19): `sessions_root/<id>/`.
      - **Legacy** (plano, sesiones pre-2026-05-19): `sessions_root/` (los
        archivos viven directo en el root).

    Estrategia:
      - Si `sessions_root/<id>/<id>.json` existe → nested.
      - Si `sessions_root/<id>.json` existe Y el nested no → legacy plano.
      - Si ninguno y `must_exist=False` → nested (defualt para nuevas).
      - Si ninguno y `must_exist=True` → raise FileNotFoundError.

    Esto permite a herramientas como `--re-finalize`, `--reprocess-whisperx`
    y `--label-speakers` funcionar sobre sesiones de ambas eras sin que el
    usuario tenga que migrar manualmente.
    """
    nested = sessions_root / session_id
    nested_json = nested / f"{session_id}.json"
    legacy_json = sessions_root / f"{session_id}.json"

    if nested_json.exists():
        return nested
    if legacy_json.exists():
        return sessions_root  # plano: los archivos viven en el root
    if not must_exist:
        return nested
    raise FileNotFoundError(
        f"No encontré la sesión {session_id}. Esperaba alguno de:\n"
        f"  - {nested_json}  (layout nuevo)\n"
        f"  - {legacy_json}  (layout legacy)\n"
        f"¿Sessions_dir correcto y session_id válido?"
    )


def migrate_session_to_nested(
    sessions_root: Path,
    session_id: str,
    *,
    dry_run: bool = False,
) -> tuple[Path, list[Path]]:
    """Mueve los archivos de una sesión legacy plana a su carpeta nested.

    Encuentra todos los archivos que matcheen `<session_id>.*` en
    `sessions_root` y los mueve a `sessions_root/<session_id>/`.

    Returns:
        `(nested_dir, moved_files)`. `moved_files` lista los paths NUEVOS.
        Si la sesión ya está nested, devuelve `(nested, [])`.

    Raises:
        FileNotFoundError: si no encuentra archivos para `session_id`.
    """
    nested = sessions_root / session_id
    nested_json = nested / f"{session_id}.json"
    if nested_json.exists():
        return nested, []  # ya migrada

    # Buscar todos los archivos `<session_id>.*` en sessions_root (no recursivo).
    legacy_files = [
        p for p in sessions_root.iterdir()
        if p.is_file() and p.name.startswith(f"{session_id}.")
    ]
    if not legacy_files:
        raise FileNotFoundError(
            f"No encontré archivos de {session_id} en {sessions_root}."
        )

    moved: list[Path] = []
    if not dry_run:
        nested.mkdir(parents=True, exist_ok=True)
    for src in legacy_files:
        dst = nested / src.name
        if dry_run:
            moved.append(dst)
            continue
        if dst.exists():
            # Conflicto: ya hay un archivo con ese nombre en nested. Renombrar
            # el legacy con sufijo `.legacy` para preservarlo sin pisarlo.
            dst = nested / f"{src.name}.legacy"
        shutil.move(str(src), str(dst))
        moved.append(dst)
    return nested, moved


# Bin edges para histogramas de calidad. Pensados como umbrales legibles
# para el usuario, no para análisis estadístico fino.
_AVG_LOGPROB_BINS: tuple[float, ...] = (-3.0, -2.5, -2.0, -1.5, -1.0, -0.5, 0.0)
_NO_SPEECH_BINS: tuple[float, ...] = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)


def _bin_label(low: float, high: float) -> str:
    """Etiqueta legible para una bin '[low,high)'."""
    return f"[{low:.2f},{high:.2f})"


def _histogram(values: list[float], edges: tuple[float, ...]) -> dict[str, int]:
    """Cuenta cuántos valores caen en cada bin definido por `edges`.

    Incluye bins '<= edges[0]' y '> edges[-1]' para no perder outliers.
    """
    if not edges:
        return {}
    out: dict[str, int] = {f"<={edges[0]:.2f}": 0}
    for i in range(len(edges) - 1):
        out[_bin_label(edges[i], edges[i + 1])] = 0
    out[f">{edges[-1]:.2f}"] = 0
    for v in values:
        if v <= edges[0]:
            out[f"<={edges[0]:.2f}"] += 1
            continue
        if v > edges[-1]:
            out[f">{edges[-1]:.2f}"] += 1
            continue
        for i in range(len(edges) - 1):
            if edges[i] < v <= edges[i + 1]:
                out[_bin_label(edges[i], edges[i + 1])] += 1
                break
    return out


def write_metrics(
    path: Path,
    segments: list[TranscribedSegment],
    capture_metrics: dict[str, dict[str, float | int]],
    transcriber_metrics: dict[str, Any],
    session_id: str,
    duration_s: float,
) -> Path:
    """Escribe `session_*.metrics.json` con stats consolidadas de la sesión.

    Schema (ver JARVIS_ROADMAP.md §4.14):
      - whisper: histogramas de calidad + temperature fallback
      - vad: silence_ratio y salud del chunker por stream
      - audio: stats de RMS por stream
      - hallucinations: total + desglose por patrón blacklist
    """
    avg_logprobs = [s.avg_logprob for s in segments]
    no_speech_probs = [s.no_speech_prob for s in segments]
    low_conf = sum(1 for v in avg_logprobs if v < -1.0)

    data: dict[str, Any] = {
        "session_id": session_id,
        "duration_s": round(duration_s, 2),
        "n_segments": len(segments),
        "whisper": {
            "avg_logprob_histogram": _histogram(avg_logprobs, _AVG_LOGPROB_BINS),
            "no_speech_prob_histogram": _histogram(no_speech_probs, _NO_SPEECH_BINS),
            "low_confidence_count": low_conf,
            "temperature_fallback_count": transcriber_metrics.get(
                "temperature_fallback_count", 0
            ),
            "temperature_fallback_by_step": transcriber_metrics.get(
                "temperature_fallback_by_step", {}
            ),
        },
        "vad": {
            label: {
                "silence_ratio": cap["silence_ratio"],
                "active_s": cap["active_s"],
                "chunks_emitted": cap["chunks_emitted"],
                "chunks_at_max_cap": cap["chunks_at_max_cap"],
                "avg_chunk_duration_ms": cap["avg_chunk_duration_ms"],
            }
            for label, cap in capture_metrics.items()
        },
        "audio": {
            label: {
                "peak_rms": cap["peak_rms"],
                "rms_mean": cap["rms_mean"],
                "rms_p50": cap["rms_p50"],
                "rms_p95": cap["rms_p95"],
                "frames_total": cap["frames_total"],
            }
            for label, cap in capture_metrics.items()
        },
        "hallucinations": {
            "total_dropped": transcriber_metrics.get("hallucinations_dropped", 0),
            "by_pattern": transcriber_metrics.get("hallucinations_by_pattern", {}),
        },
        "speakers": {
            "you_segments": sum(1 for s in segments if s.speaker == "you"),
            "others_segments": sum(1 for s in segments if s.speaker == "others"),
        },
        "languages": dict(Counter(s.lang for s in segments)),
    }

    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return path


def format_srt_time(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def format_hms(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


class SessionWriter:
    """Acumula segmentos transcritos y produce los archivos finales."""

    def __init__(
        self,
        session_dir: Path,
        session_id: str,
        log_dir: Path,
        printer: Any = None,
    ) -> None:
        self.session_dir = session_dir
        self.session_id = session_id
        self.log_dir = log_dir
        self.segments: list[TranscribedSegment] = []
        self.bookmarks: list[dict[str, Any]] = []
        self.metadata: dict[str, Any] = {}
        self.speakers: list[SpeakerProfile] = []
        self._lock = Lock()
        self.daily_log = log_dir / f"jarvis_log_{datetime.date.today()}.txt"
        # printer: callable(str) que sustituye a print() para no romper la
        # status bar en vivo. Si es None, usamos print() normal.
        self._print = printer if printer is not None else print

    # ----- API pública -----

    def add_segment(self, seg: TranscribedSegment) -> None:
        with self._lock:
            self.segments.append(seg)
        line = f"[{seg.timestamp}] ({seg.lang}/{seg.speaker}) {seg.text}"
        self._print(f"📝 {line}")
        try:
            with open(self.daily_log, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as e:
            self._print(f"⚠️  No se pudo escribir log diario: {e}")

    def set_metadata(self, **kwargs: Any) -> None:
        self.metadata.update(kwargs)

    def set_speakers(self, speakers: list[SpeakerProfile]) -> None:
        """Reemplaza los perfiles de hablantes (post-diarización)."""
        self.speakers = list(speakers)

    def add_bookmark(self, label: str = "", offset_s: float | None = None) -> None:
        bm = {
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "label": label,
        }
        if offset_s is not None:
            bm["offset_s"] = round(offset_s, 2)
        self.bookmarks.append(bm)

    def stats(self) -> dict[str, Any]:
        """Métricas en vivo para la status bar."""
        with self._lock:
            n = len(self.segments)
            you = sum(1 for s in self.segments if s.speaker == "you")
            others = sum(1 for s in self.segments if s.speaker == "others")
            low = sum(1 for s in self.segments if s.avg_logprob < -1.0)
        return {"total": n, "you": you, "others": others, "low_conf": low}

    def finalize(self) -> dict[str, Path]:
        with self._lock:
            segs = sorted(self.segments, key=lambda s: s.start)

        outputs: dict[str, Path] = {}
        if not segs:
            # Igual escribimos el .json con metadata para tener trazabilidad.
            json_path = self.session_dir / f"{self.session_id}.json"
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "session_id": self.session_id,
                        "metadata": self.metadata,
                        "speakers": [self._speaker_to_dict(s) for s in self.speakers],
                        "bookmarks": self.bookmarks,
                        "segments": [],
                    },
                    f, ensure_ascii=False, indent=2,
                )
            outputs["json"] = json_path
            return outputs

        base = self.session_dir / self.session_id

        # JSON estructurado (input principal para el LLM downstream).
        json_path = base.with_name(base.name + ".json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "session_id": self.session_id,
                    "metadata": self.metadata,
                    "speakers": [self._speaker_to_dict(s) for s in self.speakers],
                    "bookmarks": self.bookmarks,
                    "segments": [asdict(s) for s in segs],
                },
                f, ensure_ascii=False, indent=2,
            )
        outputs["json"] = json_path

        # TXT plano para humanos.
        txt_path = base.with_name(base.name + ".txt")
        with open(txt_path, "w", encoding="utf-8") as f:
            for s in segs:
                f.write(
                    f"[{format_srt_time(s.start)} -> {format_srt_time(s.end)}] "
                    f"({s.lang}/{s.speaker}) {s.text}\n"
                )
        outputs["txt"] = txt_path

        # SRT (subtítulos).
        srt_path = base.with_name(base.name + ".srt")
        with open(srt_path, "w", encoding="utf-8") as f:
            for i, s in enumerate(segs, 1):
                f.write(
                    f"{i}\n{format_srt_time(s.start)} --> {format_srt_time(s.end)}\n"
                    f"[{s.speaker}] {s.text}\n\n"
                )
        outputs["srt"] = srt_path

        # MD para LLM downstream.
        md_path = base.with_name(base.name + ".md")
        with open(md_path, "w", encoding="utf-8") as f:
            self._write_md(f, segs)
        outputs["md"] = md_path

        return outputs

    # ----- Interno -----

    @staticmethod
    def _display_key(s: TranscribedSegment) -> str:
        """Etiqueta de hablante para mostrar: `speaker_id` si existe, si no el rol."""
        return s.speaker_id or s.speaker

    def _speaker_stats(
        self, segs: list[TranscribedSegment]
    ) -> dict[str, dict[str, Any]]:
        """Agrega segmentos, palabras y tiempo hablado por (speaker_id o rol)."""
        out: dict[str, dict[str, Any]] = {}
        for s in segs:
            key = self._display_key(s)
            entry = out.setdefault(
                key, {"segs": 0, "words": 0, "talk_s": 0.0, "role": s.speaker}
            )
            entry["segs"] += 1
            entry["words"] += len(s.text.split())
            entry["talk_s"] += max(0.0, s.end - s.start)
        return out

    @staticmethod
    def _speaker_to_dict(sp: SpeakerProfile) -> dict[str, Any]:
        """Serializa SpeakerProfile excluyendo el embedding (no va al JSON principal)."""
        return {
            "id": sp.id,
            "role": sp.role,
            "name": sp.name,
            "n_segments": sp.n_segments,
            "talk_time_s": round(sp.talk_time_s, 2),
            "word_count": sp.word_count,
        }

    def _write_md(self, f, segs: list[TranscribedSegment]) -> None:
        md = self.metadata
        n_segs = len(segs)
        n_lowconf = sum(1 for s in segs if s.avg_logprob < -1.0)
        you_count = sum(1 for s in segs if s.speaker == "you")
        others_count = sum(1 for s in segs if s.speaker == "others")
        duration = float(md.get("duration_s", segs[-1].end if segs else 0.0))

        title = md.get("meeting_title") or "Meeting"
        f.write(f"# {title}\n\n")
        f.write("## Metadata\n\n")
        f.write(f"- **Session ID:** `{self.session_id}`\n")
        if md.get("started_at"):
            f.write(f"- **Started:** {md['started_at']}\n")
        if md.get("ended_at"):
            f.write(f"- **Ended:** {md['ended_at']}\n")
        f.write(f"- **Duration:** {format_hms(duration)}\n")
        f.write(f"- **Language:** {md.get('language', 'auto')}\n")
        f.write(f"- **Source app:** {md.get('source_app', 'unknown')}\n")
        if md.get("window_title"):
            f.write(f"- **Window:** {md['window_title']}\n")
        f.write(
            f"- **Devices:** mic=`{md.get('mic_device', '?')}` "
            f"monitor=`{md.get('monitor_device', '?')}`\n"
        )
        f.write(
            f"- **Model:** {md.get('model', '?')} "
            f"({md.get('device', '?')}/{md.get('compute_type', '?')})\n"
        )
        f.write(f"- **Platform:** {md.get('platform', '?')}\n\n")

        per_speaker = self._speaker_stats(segs)
        total_talk_s = sum(p["talk_s"] for p in per_speaker.values()) or 1.0

        f.write("## Stats\n\n")
        f.write(f"- Total segments: **{n_segs}** (you={you_count}, others={others_count})\n")
        f.write(f"- Low-confidence segments: {n_lowconf}\n")
        f.write(f"- Bookmarks: {len(self.bookmarks)}\n")
        if self.speakers:
            named = sum(1 for sp in self.speakers if sp.name)
            f.write(f"- Speakers identified: {len(self.speakers)} ({named} con nombre)\n")
        f.write("\n")

        # Orden: primero "you", luego el resto por talk_s descendente.
        keys = sorted(
            per_speaker.keys(),
            key=lambda k: (0 if k == "you" else 1, -per_speaker[k]["talk_s"]),
        )

        f.write("### Per speaker\n\n")
        f.write("| speaker | role | segments | words | talk time | talk % | words/min |\n")
        f.write("|---|---|---:|---:|---:|---:|---:|\n")
        for key in keys:
            p = per_speaker[key]
            talk_pct = 100.0 * p["talk_s"] / total_talk_s if total_talk_s else 0.0
            wpm = (60.0 * p["words"] / p["talk_s"]) if p["talk_s"] > 0 else 0.0
            f.write(
                f"| {key} | {p['role']} | {p['segs']} | {p['words']} | "
                f"{format_hms(p['talk_s'])} | {talk_pct:.1f}% | {wpm:.0f} |\n"
            )
        f.write("\n")

        if self.bookmarks:
            f.write("## Bookmarks\n\n")
            for bm in self.bookmarks:
                offset = bm.get("offset_s")
                offset_str = f" @ {format_hms(offset)}" if offset is not None else ""
                f.write(f"- `{bm['ts']}`{offset_str} — {bm.get('label') or '(sin etiqueta)'}\n")
            f.write("\n")

        f.write("## Transcript\n\n")
        last_key: str | None = None
        for s in segs:
            key = self._display_key(s)
            if key != last_key:
                if last_key is not None:
                    f.write("\n")
                last_key = key
            f.write(f"`[{format_hms(s.start)}]` **{key}**: {s.text}\n")

        flags = [s for s in segs if s.avg_logprob < -1.0]
        if flags:
            f.write("\n## Quality flags\n\n")
            f.write("Segmentos con avg_logprob < -1.0 (revisar antes de citar):\n\n")
            for s in flags:
                f.write(
                    f"- `[{format_hms(s.start)}]` ({s.speaker}) "
                    f"avg_logprob={s.avg_logprob:.2f}: {s.text}\n"
                )


def re_finalize_session(sessions_root: Path, session_id: str) -> dict[str, Path]:
    """Regenera MD/TXT/SRT de una sesión aplicando `<id>.speakers.toml`.

    Pensado para el flujo: el usuario edita el mapping de speakers a mano,
    corre `jarvis --re-finalize <id>` y los outputs derivados se regeneran
    con los nombres reales. El JSON conserva los IDs crudos como source of
    truth (NO se sobrescribe).

    `sessions_root` es el directorio padre (típicamente `cfg.paths.sessions_dir`).
    El directorio real de la sesión se resuelve dinámicamente para soportar
    layouts nested + legacy.

    Raises:
        FileNotFoundError: si no encuentra el `.json` de la sesión.
    """
    session_dir = resolve_session_dir(sessions_root, session_id, must_exist=True)
    json_path = session_dir / f"{session_id}.json"

    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)

    raw_segments = data.get("segments", []) or []
    segments: list[TranscribedSegment] = [
        TranscribedSegment(
            speaker=s.get("speaker", "others"),
            start=float(s.get("start", 0.0)),
            end=float(s.get("end", 0.0)),
            text=s.get("text", ""),
            lang=s.get("lang", ""),
            timestamp=s.get("timestamp", ""),
            no_speech_prob=float(s.get("no_speech_prob", 0.0)),
            avg_logprob=float(s.get("avg_logprob", 0.0)),
            speaker_id=s.get("speaker_id"),
        )
        for s in raw_segments
    ]

    mapping = _load_speakers_mapping(session_dir / f"{session_id}{SPEAKERS_TOML_SUFFIX}")
    if mapping:
        for seg in segments:
            if seg.speaker_id and seg.speaker_id in mapping:
                seg.speaker_id = mapping[seg.speaker_id]

    speakers_raw = data.get("speakers", []) or []
    speakers: list[SpeakerProfile] = []
    for sp in speakers_raw:
        raw_id = sp.get("id", "")
        display_id = mapping.get(raw_id, raw_id)
        speakers.append(
            SpeakerProfile(
                id=display_id,
                role=sp.get("role", "others"),
                name=display_id if display_id != raw_id else sp.get("name"),
                n_segments=int(sp.get("n_segments", 0)),
                talk_time_s=float(sp.get("talk_time_s", 0.0)),
                word_count=int(sp.get("word_count", 0)),
            )
        )

    writer = SessionWriter(session_dir, session_id, log_dir=session_dir)
    writer.segments = segments
    writer.bookmarks = data.get("bookmarks", []) or []
    writer.metadata = data.get("metadata", {}) or {}
    writer.speakers = speakers

    outputs = writer.finalize()
    # Tras `finalize()`, el JSON principal se sobrescribió. Restauramos el
    # original (sin re-aplicar mapping) para mantenerlo como source of truth.
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return outputs


def _load_speakers_mapping(path: Path) -> dict[str, str]:
    """Lee el `<id>.speakers.toml` y devuelve `{SPEAKER_XX: "Nombre"}`."""
    if not path.exists():
        return {}
    try:
        try:
            import tomllib
        except ImportError:  # pragma: no cover
            import tomli as tomllib  # type: ignore[no-redef]
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except Exception:
        return {}
    raw = data.get("speakers", data)
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or value is None:
            continue
        name = str(value).strip()
        if name:
            out[key] = name
    return out
