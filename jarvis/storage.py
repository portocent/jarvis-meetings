"""Persistencia de la sesión: WAVs (delegado a capture), JSON, TXT, SRT y MD.

El MD está diseñado para ser consumido por un LLM downstream (Claude) y separar
metadata del cuerpo de la transcripción.
"""

from __future__ import annotations

import datetime
import json
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from typing import Any

from .diarize import SpeakerProfile
from .transcribe import TranscribedSegment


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
