"""Recovery of crashed recording sessions ("ghosts").

A ghost session is a `session_*/` folder that contains real master WAVs
(mic / others) but no `session_<id>.json`. That happens when Jarvis dies
mid-recording (SIGKILL, reboot, OOM): the ffmpeg masters are on disk but
the close flow (transcribe → diarize → finalize) never ran, so the session
is invisible to `--list-sessions`, `--summarize`, RAG, etc.

Two actions:

- `retranscribe_session()` rebuilds the FULL session from the masters:
  transcribes them with the configured Whisper backend (same flags as a
  recording: --model, --whisper-backend, --cpu, --lang), optionally
  diarizes (same `--diarize` hook as the normal close flow) and finalizes
  JSON/TXT/SRT/MD. After that the session is a first-class citizen again
  (`--label-speakers`, `--summarize`, `--ask` all work).
- `discard_session()` removes the folder (for useless ghosts: silence,
  false starts).

Fully silent masters are skipped (hallucination guard, same as single
mode) — a ghost whose streams are all silent is a discard candidate.
"""

from __future__ import annotations

import datetime
import platform
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .capture import join_parts
from .config import Config
from .storage import SessionWriter
from .transcribe import Transcriber, make_master_chunk, stream_is_silent

_MIN_WAV_BYTES = 44  # a bare WAV header is exactly 44 bytes


def _has_audio(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > _MIN_WAV_BYTES


def find_ghost_sessions(sessions_dir: Path) -> list[dict[str, Any]]:
    """Ghost sessions under `sessions_dir`, oldest first.

    A ghost has at least one non-trivial master WAV and no
    `<session_id>.json`. Returns dicts with:
    `session_id`, `session_dir`, `masters` ({speaker: path}), `size_mb`,
    `mtime` (last touched).
    """
    ghosts: list[dict[str, Any]] = []
    if not sessions_dir.is_dir():
        return ghosts
    for entry in sorted(sessions_dir.iterdir()):
        if not entry.is_dir() or not entry.name.startswith("session_"):
            continue
        session_id = entry.name
        json_path = entry / f"{session_id}.json"
        if json_path.exists():
            continue
        masters: dict[str, Path] = {}
        mic = entry / f"{session_id}.mic.wav"
        others = entry / f"{session_id}.others.wav"
        if _has_audio(mic):
            masters["you"] = mic
        if _has_audio(others):
            masters["others"] = others
        if not masters:
            continue  # empty folder / stray files, nothing to recover
        size = sum(p.stat().st_size for p in masters.values())
        mtime = max(p.stat().st_mtime for p in masters.values())
        ghosts.append({
            "session_id": session_id,
            "session_dir": entry,
            "masters": masters,
            "size_mb": size / (1024 * 1024),
            "mtime": mtime,
        })
    return ghosts


def discard_session(session_dir: Path) -> None:
    """Remove a ghost session folder entirely."""
    shutil.rmtree(session_dir)


def _started_at_from_session_id(session_id: str) -> str:
    try:
        stamp = datetime.datetime.strptime(
            session_id, "session_%Y%m%d_%H%M%S"
        )
        return stamp.isoformat(timespec="seconds")
    except ValueError:
        return ""


def retranscribe_session(
    session_dir: Path,
    cfg: Config,
    printer: Callable[[str], None] = print,
    voiceid_arg: str | None = None,
    backend: Any | None = None,
) -> dict[str, Path]:
    """Rebuild a ghost session: transcribe masters → diarize → finalize.

    `backend` allows tests to inject a stub WhisperBackend; when None the
    real backend is resolved from `cfg.whisper` (make_backend).

    Returns the `writer.finalize()` outputs ({kind: path}).
    """
    session_id = session_dir.name
    join_parts(session_dir, session_id)  # a recording that crashed after a pause
    masters: dict[str, Path] = {}
    mic = session_dir / f"{session_id}.mic.wav"
    others = session_dir / f"{session_id}.others.wav"
    if _has_audio(mic):
        masters["you"] = mic
    if _has_audio(others):
        masters["others"] = others
    if not masters:
        raise FileNotFoundError(f"No master WAVs in {session_dir}")

    printer(f"♻️  Recovering {session_id} (re-transcribing {len(masters)} master(s))…")
    writer = SessionWriter(
        session_dir, session_id, cfg.paths.log_dir, printer=printer,
        me_name=cfg.speakers.me,
    )
    writer.set_metadata(
        started_at=_started_at_from_session_id(session_id),
        language=cfg.whisper.language,
        model=cfg.whisper.model_size,
        platform=f"{platform.system()} {platform.release()}",
        recovered=True,
        diarize_backend=cfg.diarize.backend,
    )

    transcriber = Transcriber(
        cfg.whisper, writer.add_segment, printer=printer, backend=backend
    )
    transcriber.start()
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    for speaker in ("you", "others"):
        path = masters.get(speaker)
        if path is None:
            continue
        if stream_is_silent(path, silence_rms=cfg.audio.silence_rms):
            printer(f"⏭️  {speaker} master is silent — skipped (hallucination guard)")
            continue
        printer(f"💾 Transcribing master ({speaker}): {path.name}")
        transcriber.submit(make_master_chunk(path, speaker, ts))
    transcriber.wait_drain()
    transcriber.shutdown()

    writer.set_metadata(
        ended_at=datetime.datetime.now().isoformat(timespec="seconds"),
        device=transcriber.device,
        compute_type=transcriber.compute_type,
    )

    # Diarization hook — mirrors the normal session close. Failures never
    # abort the recovery: outputs are written regardless.
    mic_path = masters.get("you")
    others_path = masters.get("others")
    try:
        from .diarize import make_diarizer

        diarizer = make_diarizer(
            cfg.diarize.backend,
            pyannote_cfg=cfg.diarize.pyannote,
            whisperx_cfg=cfg.diarize.whisperx,
            whisper_cfg=cfg.whisper,
            voiceid_cfg=cfg.diarize.voiceid,
        )
        if diarizer.enabled and others_path is not None:
            freed = transcriber.unload()
            if freed.get("freed_mb", 0) > 50:
                printer(f"🧹 Live Whisper model unloaded ({freed['freed_mb']:.0f} MB freed).")

            if cfg.diarize.backend == "whisperx":
                from collections import Counter

                lang_counts = Counter(s.lang for s in writer.segments if s.lang)
                lang = (
                    lang_counts.most_common(1)[0][0]
                    if lang_counts
                    else (cfg.whisper.language or "en")
                )
                if lang == "auto":
                    lang = "en"
                printer(f"🗣️  WhisperX: reprocessing the full session (lang='{lang}')…")
                from .reprocess import run_whisperx_on_session_wavs

                result = run_whisperx_on_session_wavs(
                    diarizer,  # type: ignore[arg-type]
                    mic_wav=mic_path,
                    others_wav=others_path,
                    lang=lang,
                    printer=printer,
                )
                if result is not None:
                    new_segments, new_profiles = result
                    writer.segments = new_segments
                    writer.set_speakers(new_profiles)
                    from .diarize import write_speakers_template

                    write_speakers_template(session_dir, session_id, new_profiles)
                    printer(
                        f"✓ WhisperX complete: {len(new_profiles)} speaker(s) detected."
                    )
                else:
                    printer(
                        "⚠️  WhisperX failed; keeping segments from the "
                        "faster-whisper recovery pass."
                    )
            else:
                printer(f"🗣️  Diarizing with backend '{cfg.diarize.backend}'...")
                speakers = diarizer.diarize(
                    audio_path=others_path,
                    segments=writer.segments,
                    speaker_role="others",
                )
                writer.set_speakers(speakers)
                printer(f"✓ Diarization complete: {len(speakers)} speaker(s) detected.")

            # Voice fingerprinting (§3.9B), same opt-out as the close flow.
            voiceid_on = cfg.diarize.voiceid.enabled
            if voiceid_arg == "on":
                voiceid_on = True
            elif voiceid_arg == "off":
                voiceid_on = False
            if voiceid_on and writer.speakers:
                try:
                    from .voiceid import auto_match_session

                    auto_match_session(
                        cfg, session_dir, session_id,
                        writer.speakers, segments=writer.segments, printer=printer,
                    )
                except Exception as e:
                    printer(f"⚠️  Voice fingerprinting skipped: {e}")
    except Exception as e:
        printer(f"⚠️  Diarization failed (continuing without it): {e}")

    return writer.finalize()
