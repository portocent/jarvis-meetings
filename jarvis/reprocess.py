"""Offline session reprocessing: WhisperX (full ASR re-pass) and pyannote-only.

**WhisperX** — the "live with `--diarize whisperx`" flow and the offline
"`--reprocess-whisperx`" flow produce the SAME final output. The live
streaming is only visual feedback during recording; on shutdown, WhisperX
always re-transcribes both WAVs (mic + others) from scratch to obtain:

  1) Word-level timestamps everywhere (mic and others) via wav2vec2.
  2) Integrated diarization on `others.wav`.
  3) PER-WORD (not per-segment) attribution — avoids the "winner takes all"
     behavior of the standard pyannote backend on overlaps.

The only difference between the two flows:
  - **Live**: captures audio in real time, shows streaming feedback on
    screen with the live pipeline (faster-whisper), and on close triggers
    the WhisperX re-pass over the master WAVs.
  - **Offline (`--reprocess-whisperx`)**: uses already-stored WAVs (from a
    previous session), takes a defensive backup of the original JSON, and
    triggers the same re-pass.

This unification guarantees that `--diarize whisperx` and
`--reprocess-whisperx` produce equivalent outputs on the same audio (modulo
backups and capture/VAD metrics, which only exist in live).

**Pyannote** — `--reprocess-pyannote` keeps the existing transcript segments
from the session JSON and only re-runs the pyannote pipeline over
``<session>.others.wav``, then regenerates MD/TXT/SRT/JSON (same contract as
live ``--diarize pyannote`` at session close). Does **not** re-transcribe.
"""

from __future__ import annotations

import datetime
import json
import sys
from collections.abc import Callable
from pathlib import Path

from .config import Config, resolve_device
from .diarize import (
    SpeakerProfile,
    as_float_or_none,
    make_diarizer,
    write_speakers_template,
)
from .diarize_whisperx import WhisperXDiarizer
from .storage import SessionWriter, resolve_session_dir, write_metrics
from .transcribe import TranscribedSegment


def _run_voiceid(
    cfg: Config,
    session_dir: Path,
    session_id: str,
    profiles: list[SpeakerProfile],
    segments: list[TranscribedSegment],
    printer: Callable[..., None],
) -> None:
    """Run voice fingerprinting on a reprocessed session (best-effort).

    Mirrors the live `cli.py` hook so `--reprocess-whisperx` /
    `--reprocess-pyannote` also auto-fill `<id>.speakers.toml` from the voice
    store. No-op until the store has at least one enrolled person.
    """
    if not cfg.diarize.voiceid.enabled or not profiles:
        return
    try:
        from .voiceid import auto_match_session

        auto_match_session(
            cfg, session_dir, session_id, profiles,
            segments=segments, printer=printer,
        )
    except Exception as e:  # pragma: no cover - defensive
        printer(f"⚠️  Voice fingerprinting skipped: {e}")


def _resolve_effective_whisperx_runtime(cfg: Config) -> tuple[str, str, str]:
    """Return (model, device, compute_type) that WhisperX will actually use.

    Resolves `auto` values to their concrete equivalents so the output
    metadata reflects reality (not "auto/auto"). Replicates the same
    resolution logic as `WhisperXDiarizer._run_subprocess` to keep
    consistency between what runs and what is reported.
    """
    model = cfg.diarize.whisperx.model
    if model in ("auto", ""):
        model = cfg.whisper.model_size

    device = cfg.diarize.whisperx.device
    if device == "auto":
        # resolve_device() returns (device, compute_type) from the whisper
        # config; we only care about the device here. We decide compute_type
        # ourselves based on the final device (whisperx prefers float16
        # on cuda, int8 on cpu).
        device, _ = resolve_device(cfg.whisper)
    if device not in ("cpu", "cuda"):
        # WhisperX (faster-whisper) does NOT support mps; degrade to cpu.
        device = "cpu"

    compute_type = cfg.diarize.whisperx.compute_type
    if compute_type == "auto":
        compute_type = "float16" if device == "cuda" else "int8"

    return model, device, compute_type


def set_asr_context(diarizer: WhisperXDiarizer, cfg: Config) -> None:
    """Give Qwen3-ASR the people catalog as context.

    With it, Qwen3-ASR spells more of your people's names right
    (tools/names_check.py: 40 vs 30 on 3 sessions). Whisper gets nothing.
    """
    if cfg.diarize.whisperx.asr != "qwen3":
        return
    from .people import is_unknown_label, load_people

    people = load_people(cfg.paths.resolve_people_file()).values()
    diarizer.context_names = sorted({n.strip() for p in people for n in (p.canonical, *p.aliases)
                                     if n.strip() and not is_unknown_label(n)})


def run_whisperx_on_session_wavs(
    diarizer: WhisperXDiarizer,
    mic_wav: Path | None,
    others_wav: Path | None,
    lang: str,
    printer: Callable[[str], None] = print,
) -> tuple[list[TranscribedSegment], list[SpeakerProfile]] | None:
    """Re-transcribe a session's WAVs with WhisperX and merge by timestamp.

    Helper shared between the live flow (`jarvis/cli.py` when
    `backend=whisperx`) and the offline reprocess
    (`reprocess_session_with_whisperx`).

    Args:
        diarizer: already-configured WhisperXDiarizer instance (with its
            model/device/speaker-hint config).
        mic_wav: user WAV (role "you"). If None or empty it is skipped
            (the `--no-mic` case).
        others_wav: WAV for the others (role "others"). If None or empty
            it is skipped (the `--no-system` case).
        lang: forced language for WhisperX (en/es/...). Required because
            the WhisperX batched flow does not support stable auto-detect.
        printer: callback for user-visible logs.

    Returns:
        `(segments, profiles)` with all segments merged by start time, or
        None if `others` failed or NO WAV could be processed (caller is responsible for the
        fallback: in live, preserve the live pipeline's segments; in
        offline, abort).
    """
    have_mic = mic_wav is not None and mic_wav.exists() and mic_wav.stat().st_size > 44
    have_others = (
        others_wav is not None and others_wav.exists() and others_wav.stat().st_size > 44
    )
    if not have_mic and not have_others:
        printer("⚠️  WhisperX reprocess: no processable WAVs (neither mic nor others).")
        return None

    all_segments: list[TranscribedSegment] = []
    others_profiles: list[SpeakerProfile] = []
    any_success = False

    if have_mic:
        printer(f"📥 WhisperX processing {mic_wav.name} (you, num_speakers=1)...")
        result = diarizer.run_on_wav(
            audio_path=mic_wav,
            speaker_role="you",
            lang=lang,
            num_speakers_override=1,
        )
        if result is None:
            printer("⚠️  WhisperX: mic failed; continuing with others.")
        else:
            mic_segments, _ = result
            # SPEAKER_00 from the mic adds nothing: the role "you" already
            # identifies the user. We clear it so MD/TXT/SRT shows `you` and
            # not `SPEAKER_00`.
            for s in mic_segments:
                s.speaker_id = None
            all_segments.extend(mic_segments)
            any_success = True
            printer(f"   ✓ Mic: {len(mic_segments)} segments.")

    if have_others:
        printer(f"📥 WhisperX processing {others_wav.name} (others, full diarization)...")
        result = diarizer.run_on_wav(
            audio_path=others_wav,
            speaker_role="others",
            lang=lang,
            num_speakers_override=None,  # respect min/max hints from the config
        )
        if result is None:
            # A mic-only transcript looks complete but is missing everyone else.
            printer(
                "❌ WhisperX: others failed; discarding the mic-only result. "
                "The WAVs are intact: retry with --reprocess-whisperx."
            )
            return None
        else:
            others_segments, others_profiles = result
            all_segments.extend(others_segments)
            any_success = True
            printer(
                f"   ✓ Others: {len(others_segments)} segments, "
                f"{len(others_profiles)} speaker(s) detected."
            )

    if not any_success:
        return None

    all_segments.sort(key=lambda s: s.start)
    return all_segments, others_profiles


def reprocess_session_with_whisperx(
    cfg: Config,
    session_id: str,
    lang_override: str | None = None,
    printer: Callable[[str], None] = print,
) -> dict[str, Path]:
    """Re-transcribe `mic.wav` + `others.wav` and regenerate every output.

    For behavior details, see the module docstring.

    Args:
        cfg: applied Config (sessions_dir, diarize.whisperx, etc.).
        session_id: session ID (e.g. `session_20260519_093222`).
        lang_override: forced language for WhisperX. If None, tries to
            infer from the original `.json` (metadata.language), and falls
            back to `en`.
        printer: function for user-visible output (default: print).

    Returns:
        Dict with the regenerated output paths (same keys as
        `SessionWriter.finalize()`: json/txt/srt/md, optionally metrics
        and speakers_toml).

    Raises:
        FileNotFoundError: if there are no WAVs for the session (neither
            mic nor others).
    """
    # Resolve the session directory (supports nested and flat legacy layouts).
    sessions_root = cfg.paths.sessions_dir
    try:
        session_dir = resolve_session_dir(sessions_root, session_id, must_exist=False)
    except FileNotFoundError:
        session_dir = sessions_root / session_id  # fallback: assume nested
    mic_wav = session_dir / f"{session_id}.mic.wav"
    others_wav = session_dir / f"{session_id}.others.wav"
    json_path = session_dir / f"{session_id}.json"

    have_mic = mic_wav.exists() and mic_wav.stat().st_size > 44
    have_others = others_wav.exists() and others_wav.stat().st_size > 44
    if not have_mic and not have_others:
        raise FileNotFoundError(
            f"No WAVs for session {session_id} in {session_dir}. "
            f"Expected `{mic_wav.name}` and/or `{others_wav.name}`."
        )

    # Load original metadata (if present) to preserve context.
    # Also take a defensive backup of the JSON: it is the source of truth
    # for the live segments and `writer.finalize()` will overwrite it with
    # the new ones. The backup lets us revert or audit the delta without
    # having to re-run WhisperX.
    original_metadata: dict = {}
    original_bookmarks: list = []
    if json_path.exists():
        try:
            with open(json_path, encoding="utf-8") as f:
                original = json.load(f)
            original_metadata = original.get("metadata", {}) or {}
            original_bookmarks = original.get("bookmarks", []) or []
            backup_ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_path = json_path.with_suffix(f".json.bak.{backup_ts}")
            try:
                backup_path.write_bytes(json_path.read_bytes())
                printer(f"💾 Backup of the original JSON: {backup_path.name}")
            except OSError as e:
                printer(f"⚠️  Could not back up {json_path.name}: {e}")
        except (OSError, json.JSONDecodeError) as e:
            printer(f"⚠️  Could not read {json_path.name}: {e}. Continuing without previous metadata.")

    # Resolve language: CLI override > previous metadata > 'en'.
    lang = (
        lang_override
        or original_metadata.get("language")
        or cfg.whisper.language
        or "en"
    )
    if lang == "auto":
        # WhisperX requires a concrete language (it doesn't support
        # auto-detection in the batched pipeline). We fall back to 'en' as a
        # global conservative default, unless the user overrides it.
        printer("⚠️  Language 'auto' not supported by the WhisperX runner; using 'en'.")
        lang = "en"

    printer(f"🔁 WhisperX reprocess of {session_id}")
    printer(f"   • session_dir: {session_dir}")
    printer(f"   • mic.wav:    {'yes' if have_mic else 'no'}")
    printer(f"   • others.wav: {'yes' if have_others else 'no'}")
    printer(f"   • lang:       {lang}")

    diarizer = WhisperXDiarizer(
        cfg=cfg.diarize.whisperx,
        whisper_cfg=cfg.whisper,
        pyannote_cfg=cfg.diarize.pyannote,
        voiceid_cfg=cfg.diarize.voiceid,
    )
    set_asr_context(diarizer, cfg)

    result = run_whisperx_on_session_wavs(
        diarizer=diarizer,
        mic_wav=mic_wav if have_mic else None,
        others_wav=others_wav if have_others else None,
        lang=lang,
        printer=printer,
    )
    if result is None:
        printer("❌ WhisperX failed; existing outputs were not changed.")
        return {}
    all_segments, others_profiles = result

    # ----- Build writer and regenerate -----
    writer = SessionWriter(
        session_dir=session_dir,
        session_id=session_id,
        log_dir=cfg.paths.log_dir or session_dir,
        me_name=cfg.speakers.me,
    )
    writer.segments = all_segments
    writer.bookmarks = original_bookmarks
    writer.speakers = others_profiles

    # Preserve the original metadata and mark the reprocess for traceability.
    # NOTE: the model/device/compute_type fields ARE overwritten (not
    # `setdefault`'d) because we want to reflect the engine that actually
    # produced the regenerated output, not the one from the original live
    # run.
    duration_s = max((s.end for s in all_segments), default=0.0)
    effective_model, effective_device, effective_compute = _resolve_effective_whisperx_runtime(cfg)
    writer.metadata = {
        **original_metadata,
        "duration_s": round(duration_s, 2),
        "language": lang,
        "diarize_backend": "whisperx",
        "reprocessed_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "reprocessed_with": "whisperx",
        "model": effective_model,
        "asr": diarizer.last_asr or f"whisper-{effective_model}",
        "device": effective_device,
        "compute_type": effective_compute,
    }

    outputs = writer.finalize()
    printer(f"📦 Session {session_id} regenerated:")
    for kind, path in outputs.items():
        printer(f"   • {kind}: {path}")

    # ----- Speakers.toml: write only if missing (don't overwrite edited names) -----
    speakers_toml_path = write_speakers_template(
        session_dir, session_id, others_profiles, overwrite=False
    )
    if speakers_toml_path:
        outputs["speakers_toml"] = speakers_toml_path
        printer(f"   • speakers_toml: {speakers_toml_path}")
        printer(
            f"     ✏️  Assign real names to the SPEAKER_XX entries. Two options:\n"
            f"        A) interactive (recommended; play audio fragments):\n"
            f"             ./jarvis-cli --label-speakers {session_id}\n"
            f"        B) edit the .toml by hand, then regenerate outputs:\n"
            f"             ./jarvis-cli --re-finalize {session_id}"
        )
    elif others_profiles:
        printer(
            f"   ℹ️  `{session_id}.speakers.toml` already exists; not overwritten. "
            f"If you want to regenerate it, delete it and run the reprocess again."
        )

    _run_voiceid(cfg, session_dir, session_id, others_profiles, all_segments, printer)

    # ----- Reduced metrics (without live capture/transcriber) -----
    # We don't have VAD or RMS metrics from the live run; we write a minimal
    # metrics.json with WhisperX histograms and per-speaker counts so the
    # downstream LLM still has the section.
    try:
        metrics_path = write_metrics(
            path=session_dir / f"{session_id}.metrics.json",
            segments=all_segments,
            capture_metrics={},  # no capture metrics during reprocess
            transcriber_metrics={},
            session_id=session_id,
            duration_s=duration_s,
        )
        outputs["metrics"] = metrics_path
        printer(f"   • metrics: {metrics_path}")
    except Exception as e:
        printer(f"⚠️  Could not write metrics.json: {e}", file=sys.stderr)

    return outputs


def reprocess_session_with_pyannote(
    cfg: Config,
    session_id: str,
    printer: Callable[[str], None] = print,
) -> dict[str, Path]:
    """Re-run pyannote on ``others.wav`` and regenerate outputs (no ASR re-pass).

    Keeps segment text and timestamps from the session JSON; only refreshes
    ``speaker_id`` on ``speaker == "others"`` rows by overlap with the
    pyannote timeline (same as live ``--diarize pyannote`` at session close).

    Args:
        cfg: applied Config (``sessions_dir``, ``diarize.pyannote``, …).
        session_id: e.g. ``session_20260519_093222``.
        printer: user-visible log sink.

    Returns:
        Paths written (same keys as ``SessionWriter.finalize()``), or ``{}``
        on early abort.

    Raises:
        FileNotFoundError: missing ``others.wav`` or session JSON.
        RuntimeError: pyannote backend unavailable (import / HF).
    """
    sessions_root = cfg.paths.sessions_dir
    try:
        session_dir = resolve_session_dir(sessions_root, session_id, must_exist=False)
    except FileNotFoundError:
        session_dir = sessions_root / session_id

    others_wav = session_dir / f"{session_id}.others.wav"
    json_path = session_dir / f"{session_id}.json"

    if not others_wav.exists() or others_wav.stat().st_size <= 44:
        raise FileNotFoundError(
            f"No usable `{session_id}.others.wav` in {session_dir}. "
            "Pyannote needs the system-audio master WAV."
        )
    if not json_path.exists():
        raise FileNotFoundError(f"Missing {json_path.name}; cannot load segments.")

    original_metadata: dict = {}
    original_bookmarks: list = []
    data: dict = {}
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
        original_metadata = data.get("metadata", {}) or {}
        original_bookmarks = data.get("bookmarks", []) or []
        backup_ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = json_path.with_suffix(f".json.bak.{backup_ts}")
        try:
            backup_path.write_bytes(json_path.read_bytes())
            printer(f"💾 Backup of the original JSON: {backup_path.name}")
        except OSError as e:
            printer(f"⚠️  Could not back up {json_path.name}: {e}")
    except (OSError, json.JSONDecodeError) as e:
        raise FileNotFoundError(f"Cannot read session JSON: {e}") from e

    raw_segments = data.get("segments", []) or []
    segments: list[TranscribedSegment] = [
        TranscribedSegment(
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
        for s in raw_segments
    ]

    n_others = sum(1 for s in segments if s.speaker == "others")
    if n_others == 0:
        printer(
            "❌ No segments with speaker='others'; pyannote aligns only the "
            "system-audio side. Nothing to do."
        )
        return {}

    try:
        diarizer = make_diarizer("pyannote", pyannote_cfg=cfg.diarize.pyannote)
    except RuntimeError as e:
        raise RuntimeError(str(e)) from e

    if not getattr(diarizer, "enabled", False):
        printer("❌ pyannote diarizer is not available (noop?). Check pyannote.audio install.")
        return {}

    printer(f"🔁 Pyannote reprocess of {session_id}")
    printer(f"   • session_dir: {session_dir}")
    printer(f"   • others.wav:  {others_wav.name}")
    printer(f"   • segments:    {len(segments)} total ({n_others} on `others`)")

    profiles = diarizer.diarize(others_wav, segments, speaker_role="others")
    printer(f"   ✓ pyannote: {len(profiles)} speaker profile(s).")

    duration_s = max((s.end for s in segments), default=0.0)
    writer = SessionWriter(
        session_dir=session_dir,
        session_id=session_id,
        log_dir=cfg.paths.log_dir or session_dir,
        me_name=cfg.speakers.me,
    )
    writer.segments = segments
    writer.bookmarks = original_bookmarks
    writer.metadata = {
        **original_metadata,
        "duration_s": round(duration_s, 2),
        "diarize_backend": "pyannote",
        "reprocessed_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "reprocessed_with": "pyannote",
    }
    if not writer.metadata.get("language"):
        writer.metadata["language"] = (
            original_metadata.get("language")
            or cfg.whisper.language
            or "en"
        )

    writer.speakers = profiles
    outputs = writer.finalize()
    printer(f"📦 Session {session_id} regenerated:")
    for kind, path in outputs.items():
        printer(f"   • {kind}: {path}")

    speakers_toml_path = write_speakers_template(
        session_dir, session_id, profiles, overwrite=False
    )
    if speakers_toml_path:
        outputs["speakers_toml"] = speakers_toml_path
        printer(f"   • speakers_toml: {speakers_toml_path}")
        printer(
            f"     ✏️  Assign real names to the SPEAKER_XX entries. Two options:\n"
            f"        A) interactive:\n"
            f"             ./jarvis-cli --label-speakers {session_id}\n"
            f"        B) edit the .toml by hand, then:\n"
            f"             ./jarvis-cli --re-finalize {session_id}"
        )
    elif profiles:
        printer(
            f"   ℹ️  `{session_id}.speakers.toml` already exists; not overwritten. "
            f"Delete it and re-run `--reprocess-pyannote` if you need a fresh template."
        )

    _run_voiceid(cfg, session_dir, session_id, profiles, segments, printer)

    try:
        transcriber_metrics: dict = {}
        old_metrics = session_dir / f"{session_id}.metrics.json"
        if old_metrics.exists():
            try:
                om = json.loads(old_metrics.read_text(encoding="utf-8"))
                w = om.get("whisper", {})
                transcriber_metrics = {
                    "temperature_fallback_count": int(
                        w.get("temperature_fallback_count", 0) or 0
                    ),
                    "temperature_fallback_by_step": dict(
                        w.get("temperature_fallback_by_step", {}) or {}
                    ),
                }
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                pass

        metrics_path = write_metrics(
            path=session_dir / f"{session_id}.metrics.json",
            segments=segments,
            capture_metrics={},
            transcriber_metrics=transcriber_metrics,
            session_id=session_id,
            duration_s=duration_s,
        )
        outputs["metrics"] = metrics_path
        printer(f"   • metrics: {metrics_path}")
    except Exception as e:
        printer(f"⚠️  Could not write metrics.json: {e}", file=sys.stderr)

    return outputs
