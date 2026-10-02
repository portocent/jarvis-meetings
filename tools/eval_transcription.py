"""Quality metrics for stored sessions — the harness §9.2 said was missing.

There is no WER/CER measurement anywhere in CI, `tools/compare_models.py`
reports vocabulary Jaccard rather than error rate, and the one diarization
spike was run on audio without real overlap. So the two highest-value
questions — "does the transcript spell my colleagues' names correctly?" and
"how much speech goes unattributed?" — had no answer. This closes that.

Every metric here runs against sessions you already have, with no GPU, no
audio device, no network and no new dependency:

  names       per-participant spelling variants. Leverages the fact that the
              same colleague appears across ~90 sessions: a variant that
              recurs is the ASR mis-hearing them, a one-off is noise. No
              dictionary and no hand transcription needed.
  unattributed share of segments and talk time with no speaker (or
              SPEAKER_UNKNOWN). A direct diarization quality read.
  turns       speaker changes per minute. Fragmentation proxy: more turns
              than speakers usually means over-segmentation.
  coverage    whether the session carries real decoder confidence. Sessions
              recorded before the WhisperX instrumentation landed have
              avg_logprob hardcoded to 0.0 and are reported as unmeasured
              instead of being silently counted as "perfectly confident".
  wer         real word error rate, but ONLY for sessions with a hand-made
              reference in --reference-dir (named <session_id>.ref.txt).
              That is the honest gate: agreement and name variants are
              proxies, and this is the metric that decides a model swap.

Usage:

    # baseline over everything recorded so far
    .venv/bin/python tools/eval_transcription.py

    # a specific meeting, with a hand reference you wrote
    .venv/bin/python tools/eval_transcription.py \\
        --session session_20260928_120110 \\
        --reference-dir ~/jarvis-refs

    # A/B a candidate re-pass against what is already stored
    .venv/bin/python tools/eval_transcription.py --diff /tmp/candidate

    --json out.json writes machine-readable results for trend tracking.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
import wave
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_WORD_RX = re.compile(r"[a-z0-9']+")
# Below this length, fuzzy name matching produces more noise than signal
# ("Joe"/"Jo", "Ann"/"Ana"). Only tokens worth comparing are considered.
_MIN_NAME_LEN = 4
_MAX_EDIT_DIST = 2
# A mis-heard name truncates or gains a suffix; it does not become a word of
# a completely different length.
_MAX_LEN_DELTA = 2
# A variant must recur before it is called a mis-transcription rather than
# an incidental typo.
_MIN_VARIANT_COUNT = 3


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------


@dataclass
class Session:
    session_id: str
    path: Path
    duration_s: float
    segments: list[dict] = field(default_factory=list)
    speakers: list[dict] = field(default_factory=list)
    confirmed: dict[str, str] = field(default_factory=dict)  # SPEAKER_XX -> name
    metadata: dict = field(default_factory=dict)

    @property
    def has_real_confidence(self) -> bool:
        """True when any segment carries a measured (non-zero) logprob."""
        return any(
            isinstance(s.get("avg_logprob"), (int, float)) and s["avg_logprob"] != 0.0
            for s in self.segments
        )

    def words(self) -> list[str]:
        out: list[str] = []
        for seg in self.segments:
            out.extend(_WORD_RX.findall((seg.get("text") or "").lower()))
        return out


def _toml(path: Path) -> dict:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def load_sessions(root: Path, only: str | None = None) -> list[Session]:
    sessions: list[Session] = []
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        if only and d.name != only:
            continue
        jsons = [
            p
            for p in d.glob("*.json")
            if not any(
                p.name.endswith(
                    s
                )
                for s in (
                    ".metrics.json",
                    ".decisions.json",
                    ".action_items.json",
                    ".topics.json",
                    ".voiceid.json",
                    ".summary.metrics.json",
                    ".topic_synthesis.json",
                )
            )
        ]
        if not jsons:
            continue
        try:
            data = json.loads(jsons[0].read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict) or "segments" not in data:
            continue
        md = data.get("metadata") or {}
        sp = _toml(d / f"{d.name}.speakers.toml").get("speakers") or {}
        sessions.append(
            Session(
                session_id=d.name,
                path=d,
                duration_s=float(md.get("duration_s") or 0.0),
                segments=data.get("segments") or [],
                speakers=data.get("speakers") or [],
                confirmed={k: v for k, v in sp.items() if isinstance(v, str)},
                metadata=md,
            )
        )
    return sessions


def load_people(path: Path) -> dict[str, str]:
    """canonical name + aliases from the cross-session catalog."""
    names: dict[str, str] = {}
    for entry in (_toml(path).get("people") or {}).values():
        if not isinstance(entry, dict):
            continue
        canonical = (entry.get("canonical") or "").strip()
        if canonical:
            names[canonical] = canonical
        for alias in entry.get("aliases") or []:
            if isinstance(alias, str) and alias.strip():
                names[alias.strip()] = canonical or alias.strip()
    return names


# ---------------------------------------------------------------------------
# text distance
# ---------------------------------------------------------------------------


def edit_distance(a: str, b: str, cap: int = _MAX_EDIT_DIST) -> int:
    """Levenshtein distance, bailing out once it exceeds `cap`."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(
                min(
                    prev[j] + 1,
                    cur[j - 1] + 1,
                    prev[j - 1] + (ca != cb),
                )
            )
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def tokens(text: str) -> list[str]:
    return _WORD_RX.findall(text.lower())


_POSSESSIVE_RX = re.compile(r"'s?$")


def name_form(token: str) -> str:
    """Strip the English possessive so `jake's` is not an error on `jake`."""
    return _POSSESSIVE_RX.sub("", token)


def name_tokens(names: set[str]) -> set[str]:
    return {t for n in names for t in tokens(n) if len(t) >= _MIN_NAME_LEN}


# ---------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------


def word_error_rate(reference: list[str], hypothesis: list[str]) -> float | None:
    """Token-level WER. 0.0 when the hypothesis is empty and ref is not."""
    if not reference:
        return None
    prev = list(range(len(hypothesis) + 1))
    for i, r in enumerate(reference, 1):
        cur = [i]
        for j, h in enumerate(hypothesis, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h)))
        prev = cur
    return prev[-1] / len(reference)


@dataclass
class NameReport:
    canonical: str
    exact: int = 0
    variants: Counter = field(default_factory=Counter)
    sessions: set[str] = field(default_factory=set)

    @property
    def total(self) -> int:
        return self.exact + sum(self.variants.values())

    @property
    def error_rate(self) -> float | None:
        t = self.total
        return None if t == 0 else sum(self.variants.values()) / t


def analyze_names(sessions: list[Session], catalog: dict[str, str]) -> list[NameReport]:
    """Per-participant spelling accuracy from recurring transcript variants.

    Edit distance alone is useless here: "this" is 2 edits from "chas",
    "item" is 1 from "anton", "said" is 1 from "raid". A variant is only
    counted when it clears three filters that a real mis-hearing passes and
    an ordinary English word does not:

    1. same first letter — a mis-heard name keeps its onset;
    2. length within 2 — real variants truncate or gain a suffix rather
       than becoming a different word of another shape;
    3. concentration — the variant must appear far more often, per session,
       in meetings this person was in than in meetings they were not.

    Filter 3 is normalized per session on purpose. A raw count ratio breaks
    for people present in most meetings (Gonzalo: 88 of 148 sessions), where
    every common word trivially clears it. Dividing by the number of
    eligible sessions on each side is what keeps "taking" out of "Tilling"
    while keeping "raul" in "Ruiz".

    This makes the metric self-supervised: no dictionary, no hand
    transcription. The output is still a candidate list, not a verdict.
    """
    reports: dict[str, NameReport] = {}

    # Every name token in play, so "Chas" is never a typo of "Christian".
    protected: set[str] = name_tokens(
        set(catalog)
        | {n for s in sessions for n in s.confirmed.values() if n and n != "Unknown"}
    )

    present: dict[str, set[str]] = {}
    for sess in sessions:
        for name in {n for n in sess.confirmed.values() if n and n != "Unknown"}:
            present.setdefault(catalog.get(name, name), set()).add(sess.session_id)

    # Session-level counts, possessives stripped, so "jake's" counts as "jake".
    per_session: dict[str, Counter] = {}
    for sess in sessions:
        per_session[sess.session_id] = Counter(
            name_form(t) for t in sess.words()
        )
    corpus_counts: Counter = Counter()
    for counts in per_session.values():
        corpus_counts.update(counts)
    n_sessions = len(per_session)

    for sess in sessions:
        here = {
            catalog.get(n, n)
            for n in sess.confirmed.values()
            if n and n != "Unknown"
        }
        for name in here:
            rep = reports.setdefault(name, NameReport(name))
            rep.sessions.add(sess.session_id)
            counts = per_session[sess.session_id]
            want_tokens = [t for t in tokens(name) if len(t) >= _MIN_NAME_LEN]
            for tok, n in counts.items():
                if len(tok) < _MIN_NAME_LEN:
                    continue
                if tok in protected:
                    if tok in want_tokens:
                        rep.exact += n
                    continue
                if not _is_variant(tok, want_tokens):
                    continue
                in_person = sum(
                    per_session[s].get(tok, 0) for s in present[name]
                )
                out_person = corpus_counts[tok] - in_person
                if not _concentrated(
                    in_person, len(present[name]),
                    out_person, n_sessions - len(present[name]),
                ):
                    continue
                rep.variants[tok] += n
    return sorted(reports.values(), key=lambda r: -r.total)


def _is_variant(tok: str, want_tokens: list[str]) -> bool:
    """Near-miss of any name token, by onset + length + edit distance."""
    for want in want_tokens:
        if tok[0] != want[0] or abs(len(tok) - len(want)) > _MAX_LEN_DELTA:
            continue
        if edit_distance(tok, want) <= _MAX_EDIT_DIST:
            return True
    return False


def _concentrated(
    in_person: int, n_in: int, out_person: int, n_out: int, factor: float = 3.0
) -> bool:
    """Is this token roughly `factor`x more frequent per session in N's meetings?

    Rates rather than raw counts, so a person who attends most meetings
    does not make every common word look like their name.
    """
    if n_in == 0 or n_out == 0:
        return False
    rate_in = in_person / n_in
    rate_out = out_person / n_out
    return rate_in >= factor * rate_out


def dead_monitor(sess: Session, audio_cfg=None) -> dict:
    """Did the `others` monitor deliver literal zeros while the mic worked?

    Scans the master WAVs. Two of 146 recorded sessions lost the whole remote
    stream this way (`20260929_110939`: 23 min of exact zeros;
    `20261001_090202`: one 10-second blip then 8 min of nothing), and in both
    the WAV was a normal-looking file of the right size — the loss was only
    visible in the transcript.

    The test is exact-zero, not level: a genuinely quiet meeting still has a
    noise floor, while a monitor with nothing to loop back writes literal
    zeros. A level threshold would fire on quiet rooms; this does not. The
    signal is also cumulative rather than instantaneous, so a brief mute in
    the middle of a meeting cannot trigger it.
    """
    from jarvis.config import AudioConfig as _AC

    cfg = audio_cfg or _AC()
    bps = cfg.sample_rate * cfg.bytes_per_sample
    out: dict = {"monitor_signal_s": 0.0, "mic_signal_s": 0.0}
    # The master WAVs are named for the SPEAKER role, not the device: the mic
    # stream is "mic" and the monitor stream is "others". Inventing
    # "monitor.wav" here silently reported 0 s for every healthy session.
    for label, stream in (("mic", "mic"), ("monitor", "others")):
        path = sess.path / f"{sess.session_id}.{stream}.wav"
        if not path.exists():
            continue
        samples = 0
        try:
            with wave.open(str(path), "rb") as wf:
                if wf.getsampwidth() != 2:
                    continue
                while True:
                    block = wf.readframes(bps * 10)
                    if not block:
                        break
                    usable = len(block) - (len(block) % 2)
                    if usable <= 0:
                        continue
                    # Count nonzero SAMPLES, not blocks containing any. A
                    # 10-second window with one click in it holds 0.05 s of
                    # signal, and rounding that up to 10 s put a real failure
                    # (3.6 s of greeting) right on the threshold.
                    samples += int(np.count_nonzero(
                        np.frombuffer(block[:usable], dtype=np.int16)
                    ))
        except (wave.Error, OSError):
            continue
        out[f"{label}_signal_s"] = round(samples / bps, 1)
    # 30 s is a wide margin in both directions: a healthy session shows tens
    # of minutes, the observed failures show 0.0 s and 3.6 s.
    out["dead_monitor"] = (
        out["mic_signal_s"] > 60.0 and out["monitor_signal_s"] < 30.0
    )
    return out


def session_shape(sess: Session) -> dict:
    total = sum(1 for _ in sess.segments)
    # Only remote speech should carry a diarized speaker: the mic stream is
    # run as a single forced speaker (`reprocess.py` nulls its speaker_id),
    # so counting it as "unattributed" would report ~100% always. What is
    # genuinely lost is speech on the `others` channel that pyannote could
    # not attribute — very short overlaps, borderline VAD.
    remote = [s for s in sess.segments if s.get("speaker") == "others"]
    unattr = [
        s
        for s in remote
        if not s.get("speaker_id") or s.get("speaker_id") in ("SPEAKER_UNKNOWN", "")
    ]

    def talk(xs: list[dict]) -> float:
        return sum(float(s.get("end", 0)) - float(s.get("start", 0)) for s in xs)

    total_talk = talk(remote) or 0.0
    ordered = sorted(sess.segments, key=lambda s: float(s.get("start", 0)))
    turns = sum(
        1
        for a, b in zip(ordered, ordered[1:], strict=False)
        if (a.get("speaker_id") or a.get("speaker")) != (b.get("speaker_id") or b.get("speaker"))
    )
    minutes = sess.duration_s / 60 or 1.0
    return {
        "session_id": sess.session_id,
        "duration_s": round(sess.duration_s, 1),
        "segments": total,
        "segments_per_min": round(total / minutes, 1),
        "speakers": len({s.get("speaker_id") for s in sess.segments if s.get("speaker_id")}),
        "turns_per_min": round(turns / minutes, 2),
        "unattributed_segments": len(unattr),
        "unattributed_segment_pct": round(100 * len(unattr) / len(remote), 1)
        if remote
        else 0.0,
        "unattributed_talk_pct": round(100 * talk(unattr) / total_talk, 1)
        if total_talk
        else 0.0,
        "has_real_confidence": sess.has_real_confidence,
    }


def load_reference(reference_dir: Path, session_id: str) -> list[str] | None:
    p = reference_dir / f"{session_id}.ref.txt"
    if not p.exists():
        return None
    return tokens(p.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# reporting
# ---------------------------------------------------------------------------


def print_shape(sessions: list[Session], shapes: list[dict]) -> None:
    if not shapes:
        return
    print(f"\n{'=' * 74}\nSESSION SHAPE  ({len(shapes)} sessions)\n{'=' * 74}")
    print(
        f"{'metric':<32}{'min':>10}{'median':>10}{'mean':>10}{'max':>10}"
    )
    for key in (
        "duration_s",
        "segments_per_min",
        "speakers",
        "turns_per_min",
        "unattributed_segment_pct",
        "unattributed_talk_pct",
    ):
        vals = sorted(float(s[key]) for s in shapes)
        n = len(vals)
        print(
            f"{key:<32}{vals[0]:>10.1f}{vals[n // 2]:>10.1f}"
            f"{sum(vals) / n:>10.1f}{vals[-1]:>10.1f}"
        )
    unmeasured = sum(1 for s in shapes if not s["has_real_confidence"])
    print(
        f"\ndecoder confidence measured : {len(shapes) - unmeasured}/{len(shapes)}"
        f"\nrecorded before instrumentation: {unmeasured}"
        "   (avg_logprob hardcoded 0.0 — these are NOT evidence of quality)"
    )

    dead = [s for s in shapes if s.get("dead_monitor")]
    if dead:
        print(
            f"\n⚠️  DEAD MONITOR on {len(dead)}/{len(shapes)} sessions "
            f"({100 * len(dead) / len(shapes):.1f}%): the `others` stream was "
            "exact zeros while the mic worked, so nobody remote was transcribed."
        )
        for s in sorted(dead, key=lambda x: -x["duration_s"])[:10]:
            print(
                f"     {s['session_id']}  {s['duration_s'] / 60:5.1f}min  "
                f"mic={s['mic_signal_s']:.0f}s  others={s['monitor_signal_s']:.0f}s"
            )
        if len(dead) > 10:
            print(f"     ... and {len(dead) - 10} more")
    else:
        print("\ndead monitor: none — every session captured remote audio.")


def print_names(reports: list[NameReport], min_count: int, n_sessions: int) -> None:
    ranked = [r for r in reports if r.total >= min_count]
    if not ranked:
        print("\nNo participant reached the mention threshold.")
        return
    if n_sessions < 20:
        print(
            f"\n⚠️  Only {n_sessions} sessions in scope. The name filters compare a\n"
            "    token's rate in one person's meetings against the rest of the\n"
            "    corpus, which needs scale — on a handful of sessions every common\n"
            "    word looks concentrated. Re-run over the full set before reading\n"
            "    anything into the table below."
        )
    print(f"\n{'=' * 74}\nNAME SPELLING  ({len(ranked)} participants)\n{'=' * 74}")
    print(
        f"{'participant':<24}{'sess':>5}{'exact':>8}{'variants':>10}"
        f"{'err%':>7}  top variants"
    )
    for r in ranked:
        top = ", ".join(
            f"{v}×{c}" for v, c in r.variants.most_common(3) if c >= _MIN_VARIANT_COUNT
        )
        rate = "n/a" if r.error_rate is None else f"{100 * r.error_rate:5.1f}"
        print(
            f"{r.canonical[:23]:<24}{len(r.sessions):>5}{r.exact:>8}"
            f"{sum(r.variants.values()):>10}{rate:>7}  {top}"
        )
    worst = [r for r in ranked if r.error_rate and r.error_rate > 0.01]
    if worst:
        print(f"\n{len(worst)} participants with >1% of mentions off-spelling.")
        print(
            "Candidate variants, not verdicts: read the top rows and confirm the\n"
            "real ones by hand before acting. Filters (first letter, length, and\n"
            "concentration in that person's sessions) remove ordinary English\n"
            "words, not everything."
        )
    else:
        print("\nNo participant above 1% misspelling.")


def print_wer(sessions: list[Session], reference_dir: Path) -> int:
    rows = []
    for sess in sessions:
        ref = load_reference(reference_dir, sess.session_id)
        if ref is None:
            continue
        hyp = sess.words()
        w = word_error_rate(ref, hyp)
        if w is not None:
            rows.append((sess.session_id, w, len(ref)))
    if not rows:
        print(
            f"\nNo hand references in {reference_dir}. Real WER needs one: write\n"
            f"  {reference_dir}/<session_id>.ref.txt  for a few sessions, then re-run.\n"
            "  Until then every other number here is a proxy, not an error rate."
        )
        return 0
    print(f"\n{'=' * 74}\nWORD ERROR RATE  ({len(rows)} with hand reference)\n{'=' * 74}")
    for sid, w, n in rows:
        print(f"{sid}  WER {100 * w:6.2f}%  ({n} reference words)")
    vals = [w for _, w, _ in rows]
    print(f"\nmean WER {100 * sum(vals) / len(vals):.2f}%   worst {100 * max(vals):.2f}%")
    return len(rows)


def compare_dirs(sessions: list[Session], candidate: Path) -> None:
    """A/B a candidate re-pass against the stored transcript."""
    cand = {s.session_id: s for s in load_sessions(candidate)}
    if not cand:
        print(f"\nNo sessions found under {candidate}")
        return
    print(f"\n{'=' * 74}\nDIFF vs stored  ({len(cand)} candidate sessions)\n{'=' * 74}")
    print(f"{'session':<28}{'word agree':>11}{'turns Δ':>9}{'unattr Δ':>10}")
    stored = {s.session_id: s for s in sessions}
    for sid, cs in sorted(cand.items()):
        ss = stored.get(sid)
        if ss is None:
            continue
        a, b = ss.words(), cs.words()
        agree = 1 - (word_error_rate(a, b) or 0.0)
        cs_shape, ss_shape = session_shape(cs), session_shape(ss)
        print(
            f"{sid[-24:]:<28}{100 * agree:>10.1f}%"
            f"{cs_shape['turns_per_min'] - ss_shape['turns_per_min']:>+9.2f}"
            f"{cs_shape['unattributed_talk_pct'] - ss_shape['unattributed_talk_pct']:>+10.1f}"
        )
    print(
        "\n'word agree' is candidate-vs-stored, not WER: it shows WHERE a change\n"
        "moved the transcript, not which one is right. Confirm the direction on\n"
        "a hand reference or by reading the flagged names."
    )


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--sessions", type=Path, default=Path.home() / "Jarvis_Logs" / "sessions"
    )
    p.add_argument("--session", help="evaluate a single session id")
    p.add_argument("--limit", type=int, default=0, help="only the N most recent")
    p.add_argument(
        "--people", type=Path, default=Path.home() / ".config" / "jarvis" / "people.toml"
    )
    p.add_argument(
        "--reference-dir",
        type=Path,
        help="dir of hand-made <session_id>.ref.txt files; enables real WER",
    )
    p.add_argument("--diff", type=Path, help="candidate sessions dir to A/B")
    p.add_argument(
        "--min-mentions",
        type=int,
        default=20,
        help="only report participants mentioned at least this often",
    )
    p.add_argument("--json", type=Path, help="write results here")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if not args.sessions.is_dir():
        print(f"✗ sessions dir not found: {args.sessions}", file=sys.stderr)
        return 1
    sessions = load_sessions(args.sessions, only=args.session)
    if args.limit:
        sessions = sessions[-args.limit :]
    if not sessions:
        print(f"✗ no sessions under {args.sessions}", file=sys.stderr)
        return 1

    catalog = load_people(args.people)
    for sess in sessions:
        for name in sess.confirmed.values():
            catalog.setdefault(name, name)

    shapes = [session_shape(s) for s in sessions]
    reports = analyze_names(sessions, catalog)
    for shape, sess in zip(shapes, sessions, strict=True):
        shape.update(dead_monitor(sess))

    print(f"{'=' * 74}\nJARVIS TRANSCRIPTION QUALITY\n{'=' * 74}")
    print(f"sessions : {len(sessions)}  ({args.sessions})")
    print(f"people   : {len(catalog)} known names from {args.people.name}")
    print_shape(sessions, shapes)
    print_names(reports, args.min_mentions, len(sessions))
    n_wer = print_wer(sessions, args.reference_dir) if args.reference_dir else 0
    if args.diff:
        compare_dirs(sessions, args.diff)

    if args.json:
        args.json.write_text(
            json.dumps(
                {
                    "sessions": len(sessions),
                    "shape": shapes,
                    "names": [
                        {
                            "canonical": r.canonical,
                            "sessions": len(r.sessions),
                            "exact": r.exact,
                            "variants": dict(r.variants),
                            "error_rate": r.error_rate,
                        }
                        for r in reports
                    ],
                    "wer_sessions": n_wer,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\nwrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
