"""Data for the web labeling page, reusing the terminal labeler's helpers.

Nothing here loads torch: voice suggestions come from the `<id>.voiceid.json`
sidecar written by the transcription job; saving names (and updating voice
prints) is an `apply_labels` job run by the worker.
"""

from __future__ import annotations

import subprocess
from typing import Any

from ...config import Config
from ..protocol import check_session_id

MAX_CLIP_S = 30.0
N_FRAGMENTS = 10


def _load(cfg: Config, sid: str):
    from ...label_speakers import aggregate_speakers, load_session, read_speakers_toml

    check_session_id(sid)
    data, _json_path, sdir, mic, others = load_session(cfg.paths.sessions_dir, sid)
    mapping = read_speakers_toml(sdir / f"{sid}.speakers.toml")
    return data, sdir, mic, others, mapping, aggregate_speakers(data, mapping)


def label_context(cfg: Config, sid: str) -> dict[str, Any]:
    from ...commands.sessions import find_session_audio
    from ...diarize import is_diarizer_unknown_id
    from ...label_speakers import select_top_fragments
    from ...people import load_people
    from ...voiceid import load_sidecar

    data, sdir, _mic, _others, mapping, speakers = _load(cfg, sid)
    sidecar = load_sidecar(sdir, sid)
    people = load_people(cfg.paths.resolve_people_file())
    vcfg = cfg.diarize.voiceid
    rows = []
    for sp in speakers:
        m = sidecar.get(sp.id)
        suggestion = None
        if m and m.canonical and m.score >= vcfg.suggest_threshold:
            suggestion = {"name": m.canonical, "score": m.score,
                          "strong": m.score >= vcfg.threshold}
        frags = []
        for i, seg in enumerate(select_top_fragments(sp.segments, N_FRAGMENTS)):
            start, end = float(seg.get("start", 0)), float(seg.get("end", 0))
            frags.append({"n": i, "start": start, "end": end,
                          "text": (seg.get("text") or "").strip()})
        rows.append({
            "id": sp.id,
            "unknown_cluster": is_diarizer_unknown_id(sp.id),
            "name": sp.current_name,
            "n_segments": sp.n_segments,
            "talk_min": sp.talk_time_s / 60,
            "suggestion": suggestion,
            "fragments": frags,
            "sample": next((f["text"] for f in frags if len(f["text"]) > 20), ""),
        })
    names = sorted({p.canonical for p in people.values() if p.canonical})
    has_others = find_session_audio(cfg, sdir, sid, "others") is not None
    return {"speakers": rows, "people": names, "has_others_audio": has_others,
            "title": (data.get("metadata") or {}).get("meeting_title", "")}


def clip_wav(cfg: Config, sid: str, speaker: str, n: int) -> bytes:
    """WAV bytes for fragment `n` of `speaker` (cut on the fly with ffmpeg)."""
    from ...commands.sessions import find_session_audio
    from ...label_speakers import select_top_fragments
    from ..errors import HttpError

    data, sdir, _mic, _others, _mapping, speakers = _load(cfg, sid)
    sp = next((s for s in speakers if s.id == speaker), None)
    if sp is None:
        raise HttpError(404, "unknown speaker")
    frags = select_top_fragments(sp.segments, N_FRAGMENTS)
    if not 0 <= n < len(frags):
        raise HttpError(404, "unknown fragment")
    # Archived sessions keep their audio as Opus outside the session folder.
    wav = find_session_audio(cfg, sdir, sid, "others" if sp.role == "others" else "mic")
    if wav is None:
        raise HttpError(404, "no audio for this speaker")
    start = max(0.0, float(frags[n].get("start", 0)) - 0.2)
    dur = min(MAX_CLIP_S, float(frags[n].get("end", 0)) - start + 0.4)
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.2f}",
         "-t", f"{dur:.2f}", "-i", str(wav), "-ac", "1", "-c:a", "pcm_s16le", "-f", "wav", "-"],
        capture_output=True, check=False, stdin=subprocess.DEVNULL, timeout=30,
    )
    if out.returncode != 0 or not out.stdout:
        raise HttpError(500, "could not cut the clip")
    return out.stdout


__all__ = ["clip_wav", "label_context"]
