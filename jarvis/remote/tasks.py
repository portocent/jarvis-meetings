"""One pipeline action, run in its own process by the worker:

    python -m jarvis.remote.tasks <action> <session_id> [--args JSON]

Exit code 0 = success. The last stdout line `JARVIS_RESULT {...}` carries a
small JSON result back to the worker. Every action reuses existing Jarvis
functions; nothing here re-implements transcription, labeling or summary.
"""

from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from ..config import Config, setup_cuda_libs
from ..configfile import apply_config_data, load_config_file
from .protocol import check_session_id

RESULT_PREFIX = "JARVIS_RESULT "


class TaskError(RuntimeError):
    pass


def load_cfg() -> Config:
    cfg = Config()
    data, _ = load_config_file(None)
    for w in apply_config_data(cfg, data):
        print(f"⚠️  config: {w}")
    return cfg


def session_dir(cfg: Config, sid: str) -> Path:
    from ..storage import resolve_session_dir

    return resolve_session_dir(cfg.paths.sessions_dir, sid, must_exist=True)


def _ts() -> str:
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")


# ---------------------------------------------------------------- transcribe


def decode_flacs(sdir: Path, sid: str) -> list[Path]:
    """FLAC (as uploaded) → the 16 kHz mono WAV every Jarvis reader expects."""
    out = []
    for stream in ("mic", "others"):
        flac = sdir / f"{sid}.{stream}.flac"
        wav = sdir / f"{sid}.{stream}.wav"
        if not flac.exists() or (wav.exists() and wav.stat().st_mtime >= flac.stat().st_mtime):
            continue
        tmp = wav.with_suffix(".wav.part")
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(flac),
             "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", str(tmp)],
            check=True, stdin=subprocess.DEVNULL,
        )
        tmp.replace(wav)
        flac.unlink()  # the WAV is the master from here on (archive/reprocess use it)
        print(f"🎧 {flac.name} → {wav.name}")
        out.append(wav)
    return out


def _has_wavs(sdir: Path, sid: str) -> bool:
    return any(
        (p := sdir / f"{sid}.{s}.wav").exists() and p.stat().st_size > 44
        for s in ("mic", "others")
    )


def _restore_archived(cfg: Config, sid: str) -> None:
    from ..commands.sessions import handle_restore_audio

    print("📦 WAVs missing; restoring archived audio…")
    try:
        handle_restore_audio(cfg, sid)
    except SystemExit as e:
        if e.code not in (0, None):
            raise TaskError("could not restore archived audio") from None


def set_aside_labels(sdir: Path, sid: str) -> list[str]:
    """Move old speaker names away before re-transcribing.

    Diarization renumbers SPEAKER_xx on every run; keeping the old mapping
    would put old names on new clusters. voiceid refills the known voices.
    """
    moved = []
    for suffix in (".speakers.toml", ".voiceid.json", ".edits.json"):  # line edits fit the old lines only
        p = sdir / f"{sid}{suffix}"
        if p.exists():
            p.rename(p.with_name(f"{p.name}.bak-{_ts()}"))
            moved.append(p.name)
    return moved


def label_status(cfg: Config, sdir: Path, sid: str) -> dict[str, Any]:
    """Who still needs a name. Shared by the worker (auto-skip) and the panel."""
    from ..diarize import is_diarizer_unknown_id
    from ..label_speakers import aggregate_speakers, read_speakers_toml

    jpath = sdir / f"{sid}.json"
    if not jpath.exists():
        return {"speakers": 0, "unresolved": [], "transcribed": False}
    data = json.loads(jpath.read_text(encoding="utf-8"))
    mapping = read_speakers_toml(sdir / f"{sid}.speakers.toml")
    speakers = aggregate_speakers(data, mapping)
    real = [s for s in speakers if not is_diarizer_unknown_id(s.id)]
    unresolved = [s.id for s in real if not s.current_name]
    return {
        "speakers": len(real),
        "unresolved": unresolved,
        "transcribed": bool(data.get("segments")),
    }


def others_has_audio(cfg: Config, sdir: Path, sid: str) -> bool:
    from ..transcribe import stream_is_silent

    p = sdir / f"{sid}.others.wav"
    return p.exists() and p.stat().st_size > 44 and not stream_is_silent(
        p, silence_rms=cfg.audio.silence_rms
    )


def do_transcribe(cfg: Config, sid: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..reprocess import reprocess_session_with_whisperx

    sdir = session_dir(cfg, sid)
    decode_flacs(sdir, sid)
    if not _has_wavs(sdir, sid):
        _restore_archived(cfg, sid)
    if not _has_wavs(sdir, sid):
        raise TaskError(f"no audio for {sid}")
    moved = set_aside_labels(sdir, sid)
    if moved:
        print(f"🗂️  Previous labels set aside: {', '.join(moved)}")

    cfg.diarize.backend = "whisperx"
    setup_cuda_libs()
    outputs = reprocess_session_with_whisperx(
        cfg=cfg, session_id=sid, lang_override=args.get("lang") or None, printer=print
    )
    if not outputs:
        raise TaskError("WhisperX produced no segments")

    st = label_status(cfg, sdir, sid)
    if not st["transcribed"]:
        raise TaskError("no speech found in the recording (silent audio?)")
    # Skip labeling only when there is at least one real speaker and voiceid
    # named all of them. Zero speakers with non-silent "others" audio means
    # diarization found nobody: a human must look.
    if st["speakers"] > 0:
        auto = not st["unresolved"]
    else:
        auto = not others_has_audio(cfg, sdir, sid)
    st["all_recognized"] = auto
    return st


# ---------------------------------------------------------------- labels


def do_apply_labels(cfg: Config, sid: str, args: dict[str, Any]) -> dict[str, Any]:
    """Save names chosen in the web labeler, like the TUI does on `name X`.

    args = {"names": {"SPEAKER_00": "Calen", "SPEAKER_03": "Unknown", ...}}
    Empty values clear a name. Writes <id>.speakers.toml and people.toml,
    and folds each newly confirmed voice into that person's voice print.
    """
    from ..label_speakers import aggregate_speakers, read_speakers_toml, write_speakers_toml
    from ..people import (
        UNKNOWN_LABEL,
        add_or_update_person,
        is_unknown_label,
        load_people,
        save_people,
    )
    from ..voiceid import load_sidecar

    names: dict[str, str] = {str(k): str(v).strip() for k, v in (args.get("names") or {}).items()}
    sdir = session_dir(cfg, sid)
    data = json.loads((sdir / f"{sid}.json").read_text(encoding="utf-8"))
    toml_path = sdir / f"{sid}.speakers.toml"
    old = read_speakers_toml(toml_path)
    speakers = aggregate_speakers(data, old)
    known_ids = {s.id for s in speakers}
    sidecar = load_sidecar(sdir, sid)

    people_path = cfg.paths.resolve_people_file()
    people = load_people(people_path)
    session_date = (data.get("metadata", {}).get("started_at") or "")[:10]
    mapping = dict(old)
    to_enroll: dict[str, Any] = {}  # speaker id -> Person

    for spk, raw in names.items():
        if spk not in known_ids:
            continue
        if not raw:
            mapping.pop(spk, None)
            continue
        if is_unknown_label(raw):
            mapping[spk] = UNKNOWN_LABEL
            continue
        person = add_or_update_person(
            people, canonical=raw, session_id=sid, session_date=session_date,
            bump_sample=(old.get(spk) != raw),
        )
        mapping[spk] = person.canonical
        auto = sidecar.get(spk)
        confirmed_auto = bool(auto and auto.applied and auto.canonical == person.canonical)
        if old.get(spk) != person.canonical or confirmed_auto:
            to_enroll[spk] = person

    write_speakers_toml(toml_path, mapping, speakers, sid)
    print(f"✓ {toml_path.name} saved ({sum(1 for v in mapping.values() if v)} named)")

    enrolled = _enroll(cfg, sdir, sid, data, to_enroll)
    for spk, person in to_enroll.items():
        if spk in enrolled and not person.voice_id:
            person.voice_id = person.slug
    save_people(people, people_path)
    print(f"✓ people catalog saved ({people_path})")
    return {"named": len([v for v in mapping.values() if v]), "enrolled": sorted(enrolled)}


def _enroll(cfg: Config, sdir: Path, sid: str, data: dict, persons: dict[str, Any]) -> set[str]:
    if not persons or not cfg.diarize.voiceid.enabled:
        return set()
    others = sdir / f"{sid}.others.wav"
    if not others.exists():
        return set()
    try:
        setup_cuda_libs()
        from ..voiceid import (
            VoiceEmbedder,
            VoiceStore,
            _store_dir,
            speaker_intervals_from_segments,
        )

        vc = cfg.diarize.voiceid
        intervals = speaker_intervals_from_segments(
            data.get("segments", []), role="others", min_seconds=vc.min_speaker_seconds
        )
        intervals = {k: v for k, v in intervals.items() if k in persons}
        if not intervals:
            return set()
        embs = VoiceEmbedder(vc).embed_speakers(others, intervals)
        store = VoiceStore(_store_dir(cfg)).load()
        done = set()
        for spk, vec in embs.items():
            store.check_model(vc.model, dim=int(vec.shape[0]))
            store.enroll(persons[spk].slug, vec, model=vc.model)
            done.add(spk)
            print(f"🎙️  voice print updated: {persons[spk].canonical}")
        store.save()
        return done
    except Exception as e:  # never lose the names because of the voice step
        print(f"⚠️  voice print not updated: {e}")
        return set()


# ---------------------------------------------------------------- summary/export


def do_summarize(cfg: Config, sid: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..pipelines.summarize import summarize_session
    from ..storage import re_finalize_session

    re_finalize_session(
        cfg.paths.sessions_dir, sid,
        people_path=cfg.paths.resolve_people_file(), me_name=cfg.speakers.me,
    )
    print("✓ transcript regenerated with speaker names")
    # Export is its own step: keep its errors visible, never export twice.
    cfg.export.obsidian.auto_on_summarize = False
    res = summarize_session(cfg, sid, force=True, printer=print)
    if res is None:
        raise TaskError("summary skipped (see log)")
    return {"summarized": True}


def do_export(cfg: Config, sid: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..export_obsidian import export_session_to_obsidian

    res = export_session_to_obsidian(cfg, sid, people_path=cfg.paths.resolve_people_file())
    path = res.meeting_path
    print(f"✓ exported to Obsidian{f': {path}' if path else ''}")
    return {"note": str(path) if path else ""}


def do_set_title(cfg: Config, sid: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..commands.sessions import handle_set_title

    try:
        handle_set_title(cfg, argparse.Namespace(set_title=sid, title=str(args.get("title", ""))))
    except SystemExit as e:
        if e.code not in (0, None):
            raise TaskError("set-title failed") from None
    return {}


def do_learn_voices(cfg: Config, sid: str, args: dict[str, Any]) -> dict[str, Any]:
    """Rebuild every voice print from all labeled sessions (archived audio too).

    Guarded: if the new store would lose anyone who has a print today (e.g.
    the archive disk is not mounted, so old sessions have no audio), nothing
    is written and the job fails with the list. Otherwise the current store
    is copied to `voices.bak-<timestamp>` before it is replaced.
    """
    import shutil

    from ..people import load_people, save_people
    from ..voiceid import VoiceStore, _store_dir, learn_from_sessions

    setup_cuda_libs()
    store_dir = _store_dir(cfg)
    before = VoiceStore(store_dir).load()
    people_path = cfg.paths.resolve_people_file()
    people = load_people(people_path)
    if not people:
        raise TaskError(f"no people in {people_path}: label a session first")
    store, stats = learn_from_sessions(cfg, rebuild=True, people=people, printer=print)
    print(f"Scanned {stats.sessions_scanned} sessions; used {stats.sessions_used} "
          f"({stats.sessions_from_archive} from the audio archive); "
          f"{stats.skipped_no_wav} without audio.")
    lost = sorted(set(before.entries) - set(store.entries))
    if lost:
        print("Not saved: these people would lose their voice print "
              "(their sessions have no audio available right now):")
        for slug in lost:
            print(f"  - {slug}")
        raise TaskError(f"rebuild would drop {len(lost)} voice print(s); nothing changed")
    if store_dir.exists():
        backup = store_dir.with_name(f"{store_dir.name}.bak-{_ts()}")
        shutil.copytree(store_dir, backup)
        print(f"💾 previous voice prints kept in {backup}")
    store.save()
    save_people(people, people_path)
    print(f"✓ {len(store.entries)} people with a voice print "
          f"(before: {len(before.entries)}), {stats.embeddings_added} samples")
    return {"people": len(store.entries), "before": len(before.entries),
            "sessions_used": stats.sessions_used, "from_archive": stats.sessions_from_archive}


def do_set_workstream(cfg: Config, sid: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..pipelines.workstream import set_workstream

    name = str(args.get("workstream", "")).strip()
    if not name:
        raise TaskError("no workstream given")
    set_workstream(session_dir(cfg, sid) / f"{sid}.json", name)
    print(f"✓ {sid} → {name}")
    return {"workstream": name}


def do_organize(cfg: Config, sid: str, args: dict[str, Any]) -> dict[str, Any]:
    """Global job (session id "vault"): auto-file unassigned meetings, then
    re-export the ones that moved so their notes and hubs show it."""
    from ..export_obsidian import export_sessions_to_obsidian
    from ..pipelines.workstream import organize_unassigned

    res = organize_unassigned(cfg, printer=print)
    moved = sorted(res["assigned"])
    if moved:
        errors: list[tuple[str, Any]] = []
        export_sessions_to_obsidian(
            cfg, moved, people_path=cfg.paths.resolve_people_file(),
            on_session=lambda i, n, s, r, e: errors.append((s, e)) if e else None,
        )
        for s_, e in errors:
            print(f"⚠️  export {s_}: {e}")
        print(f"✓ re-exported {len(moved) - len(errors)}/{len(moved)} notes")
    print(f"Assigned {len(moved)}, left for you: {len(res['left'])}")
    return {"assigned": len(moved), "left": len(res["left"]), "outcomes": res["outcomes"],
            "suggestions": res["suggestions"]}


GLOBAL_ACTIONS = {"learn_voices", "organize"}
GLOBAL_SID = "vault"  # session_id of jobs that are not about one session

ACTIONS = {
    "transcribe": do_transcribe,
    "apply_labels": do_apply_labels,
    "summarize": do_summarize,
    "export": do_export,
    "set_title": do_set_title,
    "learn_voices": do_learn_voices,
    "set_workstream": do_set_workstream,
    "organize": do_organize,
}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="jarvis.remote.tasks")
    p.add_argument("action", choices=sorted(ACTIONS))
    p.add_argument("session_id")
    p.add_argument("--args", default="{}")
    a = p.parse_args(argv)
    if a.action not in GLOBAL_ACTIONS:
        check_session_id(a.session_id)
    cfg = load_cfg()
    try:
        result = ACTIONS[a.action](cfg, a.session_id, json.loads(a.args))
    except TaskError as e:
        print(f"❌ {e}")
        return 1
    print(RESULT_PREFIX + json.dumps(result or {}, ensure_ascii=False))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())

