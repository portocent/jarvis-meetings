"""Session persistence: WAVs (delegated to capture), JSON, TXT, SRT and MD.

The MD is designed to be consumed by a downstream LLM (Claude) and to separate
metadata from the transcription body.

On-disk layout (since 2026-05-19): each session lives in its own folder
inside `sessions_dir`:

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
        └── session_20260519_093222.json.bak.<ts>  ← only if a reprocess happened

Legacy: older sessions remained in a flat layout (all files directly inside
`sessions_dir`). `resolve_session_dir()` detects both cases to preserve
backward compatibility. To migrate legacy sessions to nested, use
`./jarvis-cli --migrate-sessions`.
"""

from __future__ import annotations

import datetime
import json
import re
import shutil
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

from .capture import measure_wav_levels
from .diarize import (
    SPEAKERS_TOML_SUFFIX,
    SpeakerProfile,
    as_float_or_none,
    is_diarizer_unknown_id,
)
from .transcribe import TranscribedSegment

if TYPE_CHECKING:
    from .config import AudioConfig


# ---------- Session directory resolution (legacy + nested) ----------


def resolve_session_dir(
    sessions_root: Path,
    session_id: str,
    *,
    must_exist: bool = True,
) -> Path:
    """Return the directory where a session's files live.

    Detects layout:
      - **Nested** (default since 2026-05-19): `sessions_root/<id>/`.
      - **Legacy** (flat, pre-2026-05-19 sessions): `sessions_root/` (files
        live directly under the root).

    Strategy:
      - If `sessions_root/<id>/<id>.json` exists → nested.
      - If `sessions_root/<id>.json` exists AND nested does not → flat legacy.
      - If neither and `must_exist=False` → nested (default for new sessions).
      - If neither and `must_exist=True` → raise FileNotFoundError.

    This lets tools like `--re-finalize`, `--reprocess-whisperx` and
    `--label-speakers` work on sessions from both eras without forcing the
    user to migrate manually.
    """
    nested = sessions_root / session_id
    nested_json = nested / f"{session_id}.json"
    legacy_json = sessions_root / f"{session_id}.json"

    if nested_json.exists():
        return nested
    if legacy_json.exists():
        return sessions_root  # flat: files live in the root
    if not must_exist:
        return nested
    raise FileNotFoundError(
        f"Session {session_id} not found. Expected one of:\n"
        f"  - {nested_json}  (new layout)\n"
        f"  - {legacy_json}  (legacy layout)\n"
        f"Is sessions_dir correct and session_id valid?"
    )


def migrate_session_to_nested(
    sessions_root: Path,
    session_id: str,
    *,
    dry_run: bool = False,
) -> tuple[Path, list[Path]]:
    """Move a flat legacy session's files into its nested folder.

    Finds every file matching `<session_id>.*` under `sessions_root` and
    moves them into `sessions_root/<session_id>/`.

    Returns:
        `(nested_dir, moved_files)`. `moved_files` lists the NEW paths.
        If the session is already nested, returns `(nested, [])`.

    Raises:
        FileNotFoundError: if no files are found for `session_id`.
    """
    nested = sessions_root / session_id
    nested_json = nested / f"{session_id}.json"
    if nested_json.exists():
        return nested, []  # already migrated

    # Find every `<session_id>.*` file in sessions_root (non-recursive).
    legacy_files = [
        p for p in sessions_root.iterdir()
        if p.is_file() and p.name.startswith(f"{session_id}.")
    ]
    if not legacy_files:
        raise FileNotFoundError(
            f"No files found for {session_id} in {sessions_root}."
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
            # Conflict: a file with that name already exists in nested. Rename
            # the legacy one with a `.legacy` suffix to preserve it without
            # overwriting.
            dst = nested / f"{src.name}.legacy"
        shutil.move(str(src), str(dst))
        moved.append(dst)
    return nested, moved


# Bin edges for quality histograms. Designed as human-readable thresholds
# for the user, not for fine-grained statistical analysis.
_AVG_LOGPROB_BINS: tuple[float, ...] = (-3.0, -2.5, -2.0, -1.5, -1.0, -0.5, 0.0)
_NO_SPEECH_BINS: tuple[float, ...] = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)

# A segment is "low confidence" when the decoder's mean token log-probability
# falls below this. Segments whose pipeline never reported avg_logprob (None)
# are NOT flagged: absence of a measurement is not evidence of a bad decode.
LOW_CONF_LOGPROB = -1.0


def is_low_confidence(seg: TranscribedSegment) -> bool:
    """True when `seg` was decoded below `LOW_CONF_LOGPROB`."""
    return seg.avg_logprob is not None and seg.avg_logprob < LOW_CONF_LOGPROB


def _bin_label(low: float, high: float) -> str:
    """Human-readable label for a '[low,high)' bin."""
    return f"[{low:.2f},{high:.2f})"


def _histogram(values: list[float | None], edges: tuple[float, ...]) -> dict[str, int] | None:
    """Count how many values fall into each bin defined by `edges`.

    Includes '<= edges[0]' and '> edges[-1]' bins so outliers are not lost.

    Returns None when no pipeline reported this signal at all (every value
    is None). A WhisperX session reports avg_logprob but never
    no_speech_prob, and binning its absent values as 0.0 produced a
    histogram asserting "100% of segments fully confident" — worse than
    no reading, because it looks like data.
    """
    measured = [v for v in values if v is not None]
    if not measured:
        return None
    if not edges:
        return {}
    out: dict[str, int] = {f"<={edges[0]:.2f}": 0}
    for i in range(len(edges) - 1):
        out[_bin_label(edges[i], edges[i + 1])] = 0
    out[f">{edges[-1]:.2f}"] = 0
    for v in measured:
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
    whisperx_timings: dict[str, dict[str, float]] | None = None,
    master_wavs: dict[str, Path] | None = None,
    audio_cfg: AudioConfig | None = None,
    dead_stream: dict[str, Any] | None = None,
) -> Path:
    """Write `session_*.metrics.json` with the session's consolidated stats.

    Schema (see docs/ROADMAP.md §4.14):
      - whisper: quality histograms + temperature fallback
      - vad: silence_ratio and per-stream chunker health
      - audio: per-stream RMS stats
      - hallucinations: total + breakdown by blacklist pattern
      - repass: per-stream WhisperX wall clock + realtime factor (only when
        the whisperx backend ran; it used to be printed to stderr only)

    Streams the chunker never touched (`--mode single` writes master WAVs
    with no VAD at all) are back-filled from the WAV itself, because a
    reported `peak_rms: 0.0` has to mean "this stream is silent", never
    "nothing measured it".
    """
    capture_metrics = dict(capture_metrics)
    if audio_cfg is not None:
        for label, wav_path in (master_wavs or {}).items():
            entry = capture_metrics.setdefault(label, {})
            if entry.get("frames_total"):
                continue  # chunker ran; its numbers are the live ones
            scanned = measure_wav_levels(wav_path, audio_cfg)
            if scanned is not None:
                entry.update(scanned)
            else:
                entry["source"] = "unavailable"
    avg_logprobs: list[float | None] = [s.avg_logprob for s in segments]
    no_speech_probs: list[float | None] = [s.no_speech_prob for s in segments]
    measured_lp = [v for v in avg_logprobs if v is not None]
    low_conf = sum(1 for v in measured_lp if v < -1.0)

    data: dict[str, Any] = {
        "session_id": session_id,
        "duration_s": round(duration_s, 2),
        "n_segments": len(segments),
        "whisper": {
            "avg_logprob_histogram": _histogram(avg_logprobs, _AVG_LOGPROB_BINS),
            "no_speech_prob_histogram": _histogram(no_speech_probs, _NO_SPEECH_BINS),
            "segments_with_avg_logprob": len(measured_lp),
            "segments_with_no_speech_prob": sum(
                1 for v in no_speech_probs if v is not None
            ),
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
                "silence_ratio": cap.get("silence_ratio"),
                "active_s": cap.get("active_s"),
                "chunks_emitted": cap.get("chunks_emitted"),
                "chunks_at_max_cap": cap.get("chunks_at_max_cap"),
                "avg_chunk_duration_ms": cap.get("avg_chunk_duration_ms"),
                "source": cap.get("source", "vad"),
            }
            for label, cap in capture_metrics.items()
        },
        "audio": {
            label: {
                "peak_rms": cap.get("peak_rms"),
                "rms_mean": cap.get("rms_mean"),
                "rms_p50": cap.get("rms_p50"),
                "rms_p95": cap.get("rms_p95"),
                "p99_9": cap.get(
                    "p99_9", None if cap.get("source") == "unavailable" else 0
                ),
                "frames_total": cap.get("frames_total"),
                "source": cap.get("source", "vad"),
                # Only meaningful when the levels came from a WAV scan: the
                # live chunker has no per-sample view, so these are absent
                # rather than reported as zero (zero would read as "no
                # clipping", which is a claim it cannot support).
                **(
                    {
                        "clipped_pct": cap["clipped_pct"],
                        "clip_runs": cap["clip_runs"],
                        "longest_clip_ms": cap["longest_clip_ms"],
                    }
                    if cap.get("source") == "wav_scan"
                    else {}
                ),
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

    if whisperx_timings:
        data["repass"] = {
            "backend": "whisperx",
            "streams": dict(sorted(whisperx_timings.items())),
        }

    if dead_stream:
        # Persisted so the harness can trend how often this happens; the
        # signal is also checkable after the fact from `audio.<stream>`:
        # a monitor with peak 0 but a live mic had nothing to loop back.
        data["capture_fault"] = dict(dead_stream)
        data["capture_fault"]["watched_stream"] = "monitor"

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


def resolve_you_name(mapping: dict[str, str] | None, me_name: str = "") -> str:
    """Display name for the mic speaker (role "you").

    Precedence: `you = "..."` key in `<id>.speakers.toml` (per-session
    override) > configured `me` name (cfg.speakers.me / --me) > raw role.
    """
    if mapping:
        name = (mapping.get("you") or "").strip()
        if name:
            return name
    return (me_name or "").strip() or "you"


class SessionWriter:
    """Accumulates transcribed segments and produces the final output files."""

    def __init__(
        self,
        session_dir: Path,
        session_id: str,
        log_dir: Path,
        printer: Any = None,
        me_name: str = "",
    ) -> None:
        self.session_dir = session_dir
        self.session_id = session_id
        self.log_dir = log_dir
        self.segments: list[TranscribedSegment] = []
        self.bookmarks: list[dict[str, Any]] = []
        self.metadata: dict[str, Any] = {}
        self.speakers: list[SpeakerProfile] = []
        # Display name for the mic speaker (role "you"). Render-time only;
        # the JSON keeps the raw role. Per-session speakers.toml override
        # is resolved by the caller into this value.
        self.me_name = me_name
        self._lock = Lock()
        self.daily_log = log_dir / f"jarvis_log_{datetime.date.today()}.txt"
        # printer: callable(str) replacing print() so we don't tear apart the
        # live status bar. If None, we fall back to the regular print().
        self._print = printer if printer is not None else print

    # ----- Public API -----

    def add_segment(self, seg: TranscribedSegment) -> None:
        with self._lock:
            self.segments.append(seg)
        line = f"[{seg.timestamp}] ({seg.lang}/{seg.speaker}) {seg.text}"
        self._print(f"📝 {line}")
        try:
            with open(self.daily_log, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as e:
            self._print(f"⚠️  Could not write daily log: {e}")

    def set_metadata(self, **kwargs: Any) -> None:
        self.metadata.update(kwargs)

    def set_speakers(self, speakers: list[SpeakerProfile]) -> None:
        """Replace the speaker profiles (post-diarization)."""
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
        """Live metrics for the status bar."""
        with self._lock:
            n = len(self.segments)
            you = sum(1 for s in self.segments if s.speaker == "you")
            others = sum(1 for s in self.segments if s.speaker == "others")
            low = sum(1 for s in self.segments if is_low_confidence(s))
        return {"total": n, "you": you, "others": others, "low_conf": low}

    def finalize(self) -> dict[str, Path]:
        with self._lock:
            segs = sorted(self.segments, key=lambda s: s.start)

        outputs: dict[str, Path] = {}
        if not segs:
            # Still write the .json with metadata so we keep traceability.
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

        # Structured JSON (primary input for the downstream LLM).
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

        # Plain TXT for humans.
        txt_path = base.with_name(base.name + ".txt")
        with open(txt_path, "w", encoding="utf-8") as f:
            for s in segs:
                f.write(
                    f"[{format_srt_time(s.start)} -> {format_srt_time(s.end)}] "
                    f"({s.lang}/{self._display_key(s)}) {s.text}\n"
                )
        outputs["txt"] = txt_path

        # SRT (subtitles).
        srt_path = base.with_name(base.name + ".srt")
        with open(srt_path, "w", encoding="utf-8") as f:
            for i, s in enumerate(segs, 1):
                f.write(
                    f"{i}\n{format_srt_time(s.start)} --> {format_srt_time(s.end)}\n"
                    f"[{self._display_key(s)}] {s.text}\n\n"
                )
        outputs["srt"] = srt_path

        # MD for the downstream LLM.
        md_path = base.with_name(base.name + ".md")
        with open(md_path, "w", encoding="utf-8") as f:
            self._write_md(f, segs)
        outputs["md"] = md_path

        return outputs

    # ----- Internal -----

    def _display_key(self, s: TranscribedSegment) -> str:
        """Speaker display label: `speaker_id` if present, otherwise the role."""
        if s.speaker_id:
            return s.speaker_id
        if s.speaker == "you":
            return self.me_name or "you"
        return s.speaker

    def _speaker_stats(
        self, segs: list[TranscribedSegment]
    ) -> dict[str, dict[str, Any]]:
        """Aggregate segments, words and talk time per (speaker_id or role)."""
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
        """Serialize SpeakerProfile excluding the embedding (not in the main JSON)."""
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
        n_lowconf = sum(1 for s in segs if is_low_confidence(s))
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
            f.write(f"- Speakers identified: {len(self.speakers)} ({named} named)\n")
        f.write("\n")

        # Order: "you" first, then the rest by descending talk_s. When the
        # mic speaker has a display name (me_name), its table key is that
        # name, so compare against the resolved key instead of the raw role.
        you_key = self.me_name or "you"
        keys = sorted(
            per_speaker.keys(),
            key=lambda k: (0 if k == you_key else 1, -per_speaker[k]["talk_s"]),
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
                f.write(f"- `{bm['ts']}`{offset_str} — {bm.get('label') or '(no label)'}\n")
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

        flags = [s for s in segs if is_low_confidence(s)]
        if flags:
            f.write("\n## Quality flags\n\n")
            f.write("Segments with avg_logprob < -1.0 (review before citing):\n\n")
            for s in flags:
                f.write(
                    f"- `[{format_hms(s.start)}]` ({s.speaker}) "
                    f"avg_logprob={s.avg_logprob:.2f}: {s.text}\n"
                )


EDITS_SUFFIX = ".edits.json"


def load_line_edits(session_dir: Path, session_id: str) -> dict[int, dict[str, Any]]:
    """The user's corrections to transcript lines (`<id>.edits.json`), by segment index.

    Each one is `{"start": s, "speaker"?: name, "text"?: str, "hidden"?: true}`.
    """
    try:
        raw = json.loads((session_dir / f"{session_id}{EDITS_SUFFIX}").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    lines = raw.get("lines") if isinstance(raw, dict) else None
    return {int(k): v for k, v in (lines or {}).items()
            if str(k).isdigit() and isinstance(v, dict) and isinstance(v.get("start"), (int, float))}


def save_line_edits(session_dir: Path, session_id: str, edits: dict[int, dict[str, Any]]) -> None:
    """Write `<id>.edits.json` atomically. With no edits left it stays, empty: its date
    tells the panel that the transcript still has to be regenerated without them."""
    p = session_dir / f"{session_id}{EDITS_SUFFIX}"
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"lines": {str(k): edits[k] for k in sorted(edits)}},
                              ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


def edit_fits(segment: dict[str, Any], edit: dict[str, Any]) -> bool:
    """An edit belongs to the line it was made on; after a re-transcription the times move."""
    return abs(float(segment.get("start", 0.0)) - float(edit["start"])) < 0.01


def display_segments(
    data: dict[str, Any],
    mapping: dict[str, str],
    people: dict[str, Any],
    edits: dict[int, dict[str, Any]] | None = None,
) -> list[tuple[int, TranscribedSegment, dict[str, Any] | None]]:
    """Each segment of a session's JSON as the transcript shows it: `(index, segment, edit)`.

    The user's line edits apply first (speaker, text; a hidden line keeps its
    edit with `hidden` set, for the caller to drop or show), then the session's
    speaker names, then the people catalog's canonical spellings. `edit` is
    None for an untouched line, and for an edit that no longer fits its line.
    """
    from .people import UNKNOWN_LABEL, is_unknown_label, resolve_canonical

    out: list[tuple[int, TranscribedSegment, dict[str, Any] | None]] = []
    for i, s in enumerate(data.get("segments", []) or []):
        seg = TranscribedSegment(
            speaker=s.get("speaker", "others"),
            start=float(s.get("start", 0.0)),
            end=float(s.get("end", 0.0)),
            text=s.get("text", ""),
            lang=s.get("lang", ""),
            timestamp=s.get("timestamp", ""),
            no_speech_prob=as_float_or_none(s.get("no_speech_prob")),
            avg_logprob=as_float_or_none(s.get("avg_logprob")),
            speaker_id=s.get("speaker_id"),
            words=s.get("words"),
        )
        edit = (edits or {}).get(i)
        if edit is not None and not edit_fits(s, edit):
            edit = None
        if edit:
            if edit.get("speaker"):
                seg.speaker_id = str(edit["speaker"])
            if edit.get("text") is not None:
                seg.text, seg.words = str(edit["text"]), None  # word times no longer match
        out.append((i, seg, edit))

    # The diarizer's `SPEAKER_UNKNOWN` (words pyannote could not attribute)
    # is semantically equivalent to a user-marked Unknown — both mean
    # "we don't know who this is". Promote it to the human-readable
    # ``Unknown`` label whenever the user did NOT override it via the
    # speakers.toml so the MD shows a clean ``**Unknown**`` instead of the
    # raw internal id. A real name in the mapping always wins.
    for _, seg, _ in out:
        if seg.speaker_id and seg.speaker_id in mapping:
            seg.speaker_id = mapping[seg.speaker_id]
        elif is_diarizer_unknown_id(seg.speaker_id):
            seg.speaker_id = UNKNOWN_LABEL

    # Apply the cross-session people catalog AFTER the per-session mapping.
    # This canonicalizes aliases (e.g. "Robert" → "Bob" if your catalog
    # marks Robert as an alias of Bob). The Unknown sentinel is excluded
    # on purpose: a catalog entry named "Unknown" must not absorb it.
    canonical_cache: dict[str, str] = {}
    for _, seg, _ in out:
        if not people or not seg.speaker_id or is_unknown_label(seg.speaker_id):
            continue
        if seg.speaker_id not in canonical_cache:
            canonical_cache[seg.speaker_id], _ = resolve_canonical(seg.speaker_id, people)
        seg.speaker_id = canonical_cache[seg.speaker_id]
    return out


def re_finalize_session(
    sessions_root: Path,
    session_id: str,
    people_path: Path | None = None,
    me_name: str = "",
) -> dict[str, Path]:
    """Regenerate a session's MD/TXT/SRT by applying `<id>.speakers.toml`.

    Designed for the flow where the user edits the speaker mapping by hand,
    runs `jarvis --re-finalize <id>`, and the derived outputs get regenerated
    with the real names. The JSON keeps the raw IDs as source of truth (it
    is NOT overwritten).

    `sessions_root` is the parent directory (typically `cfg.paths.sessions_dir`).
    The actual session directory is resolved dynamically to support both
    nested and legacy layouts.

    Args:
        sessions_root: parent directory of session folders.
        session_id: target session identifier.
        people_path: optional override for the cross-session people catalog
            (``~/.config/jarvis/people.toml``). When unset, the default XDG
            path is used. The catalog is applied AFTER the per-session
            mapping so aliases collapse to a single canonical name across
            sessions: if "Robert" is an alias for "Bob" in the catalog, MD
            shows "Bob" even if the session TOML says "Robert".
        me_name: display name for the mic speaker (role "you"). A
            `you = "..."` key in the session's speakers.toml wins over it.

    Raises:
        FileNotFoundError: if the session's `.json` cannot be located.
    """
    session_dir = resolve_session_dir(sessions_root, session_id, must_exist=True)
    json_path = session_dir / f"{session_id}.json"

    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)

    mapping = _load_speakers_mapping(session_dir / f"{session_id}{SPEAKERS_TOML_SUFFIX}")
    from .people import UNKNOWN_LABEL, is_unknown_label, load_people, resolve_canonical
    people = load_people(people_path)
    lines = display_segments(data, mapping, people, load_line_edits(session_dir, session_id))
    segments = [seg for _, seg, edit in lines if not (edit and edit.get("hidden"))]

    speakers_raw = data.get("speakers", []) or []
    speakers: list[SpeakerProfile] = []
    for sp in speakers_raw:
        raw_id = sp.get("id", "")
        display_id = mapping.get(raw_id, raw_id)
        # Promote diarizer-implicit unknowns the same way segments are
        # promoted above so the per-speaker stats table in the MD shows
        # ``Unknown`` rather than ``SPEAKER_UNKNOWN``.
        if (
            is_diarizer_unknown_id(display_id)
            and not mapping.get(raw_id)
        ):
            display_id = UNKNOWN_LABEL
        # If the per-session mapping resolved to a real name (display_id !=
        # raw_id), and the catalog has it as an alias of someone, prefer
        # the catalog canonical so MD/TXT see a single spelling everywhere.
        # Unknown is a sentinel and never goes through the catalog.
        if (
            people
            and display_id
            and display_id != raw_id
            and not is_unknown_label(display_id)
        ):
            canon, _ = resolve_canonical(display_id, people)
            display_id = canon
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

    writer = SessionWriter(
        session_dir,
        session_id,
        log_dir=session_dir,
        me_name=resolve_you_name(mapping, me_name),
    )
    writer.segments = segments
    writer.bookmarks = data.get("bookmarks", []) or []
    writer.metadata = data.get("metadata", {}) or {}
    writer.speakers = speakers

    outputs = writer.finalize()
    # After `finalize()`, the main JSON was overwritten. Restore the original
    # (without re-applying the mapping) to keep it as source of truth.
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return outputs


@dataclass
class SessionListEntry:
    """One row in the `--list-sessions` output.

    Encapsulates everything a user typically wants to see at a glance to
    decide which sessions still need labeling / summarizing / renaming /
    reindexing. Designed to be cheap to build (it only opens
    `<id>.json` once per session and stats a handful of sibling files).

    Notes on the booleans:
      - `labeled` is true when the user has assigned at least one real
        name in `<id>.speakers.toml`. Sessions recorded without
        diarization (no SPEAKER_XX) have nothing to label and report
        False — they are not "broken", just don't need this step.
      - `summarized` reflects the presence of `<id>.summary.md`; a stale
        summary (transcript edited since) is still True. Use
        `--re-summarize` to refresh.
    """

    session_id: str
    session_dir: Path
    started_at: str           # ISO 8601 from metadata; "" if missing
    date: str                 # YYYY-MM-DD derived from session_id prefix
    duration_s: float
    meeting_title: str
    language: str
    diarize_backend: str      # "noop" / "pyannote" / "whisperx" / ""
    source_app: str
    n_segments: int
    n_speakers: int           # count of `speakers[]` (after diarization)
    labeled: bool
    summarized: bool
    has_wavs: bool
    # Canonical names found in this session's `.speakers.toml`, AFTER applying
    # the cross-session people catalog (aliases collapse to canonical). Empty
    # list when the session was not labeled or no SPEAKER_XX were detected.
    participants: list[str] = field(default_factory=list)


_SESSION_ID_RE = re.compile(r"^session_\d{8}_\d{6}$")
_SESSION_DATE_RE = re.compile(r"^session_(\d{4})(\d{2})(\d{2})_")


def _date_from_session_id(session_id: str) -> str:
    """Extract `YYYY-MM-DD` from `session_YYYYMMDD_HHMMSS`. Empty on mismatch."""
    m = _SESSION_DATE_RE.match(session_id)
    if not m:
        return ""
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def _session_is_labeled(speakers_toml_path: Path) -> bool:
    """True if `<id>.speakers.toml` has at least one non-empty mapping."""
    mapping = _load_speakers_mapping(speakers_toml_path)
    return any(v for v in mapping.values())


def list_sessions(
    sessions_root: Path,
    *,
    since: str = "",
    until: str = "",
    people_path: Path | None = None,
) -> list[SessionListEntry]:
    """Enumerate every session under `sessions_root` with derived status.

    Walks both layouts:
      - **Nested** (default): `sessions_root/<id>/<id>.json`.
      - **Legacy flat** (pre-2026-05-19): `sessions_root/<id>.json`.

    For each session, opens its JSON once to read metadata + counts, then
    stats a few sibling files to derive the labeled / summarized / has_wavs
    booleans. Skips any subdirectory that does not contain a matching
    `<id>.json`. Never raises on per-session errors — corrupt sessions are
    surfaced as best-effort rows (with the fields that could be read).

    Args:
        sessions_root: parent directory (typically `cfg.paths.sessions_dir`).
        since: optional lower bound on `date` field (`YYYY-MM-DD`).
            Inclusive. Empty string disables the filter.
        until: optional upper bound on `date` field (`YYYY-MM-DD`).
            Inclusive. Empty string disables the filter.
        people_path: optional override for the cross-session people catalog
            (`~/.config/jarvis/people.toml`). When provided, participant
            names found in each session's mapping are canonicalized
            through this catalog so aliases collapse to one display name.
            When None / catalog missing, raw session names are kept.

    Returns:
        List of `SessionListEntry`, sorted by `started_at` descending
        (most recent first). If `started_at` is missing in metadata,
        falls back to the date encoded in `session_id`.
    """
    if not sessions_root.exists():
        return []

    # Load the people catalog ONCE (cheap, but reading a 200-line TOML 200
    # times when scanning a year of sessions would be silly).
    from .people import Person, load_people
    people: dict[str, Person] = (
        load_people(people_path) if people_path is not None
        else load_people()
    )

    seen_ids: set[str] = set()
    candidates: list[tuple[str, Path]] = []

    for child in sessions_root.iterdir():
        if not child.is_dir():
            continue
        json_path = child / f"{child.name}.json"
        if json_path.exists() and _SESSION_ID_RE.match(child.name):
            candidates.append((child.name, child))
            seen_ids.add(child.name)

    for json_path in sessions_root.glob("session_*.json"):
        if not json_path.is_file():
            continue
        sess_id = json_path.stem
        if not _SESSION_ID_RE.match(sess_id) or sess_id in seen_ids:
            continue
        candidates.append((sess_id, sessions_root))
        seen_ids.add(sess_id)

    entries: list[SessionListEntry] = []
    for session_id, session_dir in candidates:
        date = _date_from_session_id(session_id)
        if since and date and date < since:
            continue
        if until and date and date > until:
            continue
        entries.append(
            _build_session_entry(session_id, session_dir, people)
        )

    entries.sort(
        key=lambda e: (e.started_at or e.date or e.session_id),
        reverse=True,
    )
    return entries


def _build_session_entry(
    session_id: str,
    session_dir: Path,
    people: dict[str, Any] | None = None,
) -> SessionListEntry:
    """Cheap per-session info gather (one JSON read + a few stats).

    `people` is the catalog dict produced by `jarvis.people.load_people()`;
    passed as `Any` to avoid an import cycle at the top of this module.
    When provided, participant names are canonicalized through it before
    being added to the entry's `participants` list.
    """
    json_path = session_dir / f"{session_id}.json"
    data: dict[str, Any] = {}
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        # Best-effort: keep the row visible so the user notices the
        # broken session, but with everything blank/zero.
        data = {}

    md = data.get("metadata", {}) if isinstance(data, dict) else {}
    if not isinstance(md, dict):
        md = {}
    segments = data.get("segments", []) if isinstance(data, dict) else []
    if not isinstance(segments, list):
        segments = []
    speakers = data.get("speakers", []) if isinstance(data, dict) else []
    if not isinstance(speakers, list):
        speakers = []

    speakers_toml = session_dir / f"{session_id}{SPEAKERS_TOML_SUFFIX}"
    summary_md = session_dir / f"{session_id}.summary.md"
    mic_wav = session_dir / f"{session_id}.mic.wav"
    others_wav = session_dir / f"{session_id}.others.wav"

    # Participants: read the per-session mapping, drop empties, and (if a
    # people catalog was supplied) collapse aliases to canonical. We keep
    # insertion order de-duplicated so the most-spoken speakers (the toml
    # is already sorted by talk time) come first in the display.
    raw_mapping = _load_speakers_mapping(speakers_toml)
    participants: list[str] = []
    seen: set[str] = set()
    if raw_mapping:
        # Late import: people.resolve_canonical only needed when a catalog
        # is in play. Avoids a hard dep on `jarvis.people` at module import
        # time, which keeps the storage module importable in isolation
        # (handy for tests). `is_unknown_label` is also late-imported here
        # for the same reason — keeps the import cycle minimal.
        from .people import is_unknown_label
        if people:
            from .people import resolve_canonical
        for key, name in raw_mapping.items():
            name = (name or "").strip()
            if not name:
                continue
            # The recorder (mic role / per-session `you = ...` override)
            # is NOT a participant in cross-session listings — consistent
            # with the "you" role never being a per-person node.
            if key == "you":
                continue
            # The Unknown sentinel is NOT a participant — the user marked
            # a misclustered SPEAKER_XX as unidentifiable, so listing it
            # in `--list-sessions` (or downstream attendee summaries)
            # would be misleading.
            if is_unknown_label(name):
                continue
            if people:
                name, _ = resolve_canonical(name, people)
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            participants.append(name)

    return SessionListEntry(
        session_id=session_id,
        session_dir=session_dir,
        started_at=str(md.get("started_at", "") or ""),
        date=_date_from_session_id(session_id),
        duration_s=float(md.get("duration_s", 0.0) or 0.0),
        meeting_title=str(md.get("meeting_title", "") or "").strip(),
        language=str(md.get("language", "") or ""),
        diarize_backend=str(md.get("diarize_backend", "") or ""),
        source_app=str(md.get("source_app", "") or ""),
        n_segments=len(segments),
        n_speakers=len(speakers),
        labeled=_session_is_labeled(speakers_toml),
        summarized=summary_md.exists(),
        has_wavs=mic_wav.exists() or others_wav.exists(),
        participants=participants,
    )


def _load_speakers_mapping(path: Path) -> dict[str, str]:
    """Read `<id>.speakers.toml` and return `{SPEAKER_XX: "Name"}`."""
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
