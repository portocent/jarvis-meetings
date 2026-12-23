#!/usr/bin/env python3
"""Measurement bench (improvement plan, phase 0): WER, DER and WDER on whole meetings.

Rebuilds whole AMI meetings from `edinburghcstr/ami` (University of
Edinburgh, CC BY 4.0). Each utterance there is a clip from the speaker's own
headset, with its text, speaker and times. Laying every clip at its begin
time gives one track with the whole meeting, plus a reference that says who
said every word. Jarvis's real WhisperX runner (`tools/run_whisperx.py`)
then processes that track as the `others` stream, and the result goes
through the same conversion Jarvis uses (`_segments_from_payload`).

  WER  - words transcribed wrong, speaker ignored.
  DER  - share of time given to the wrong speaker, on the diarizer's own
         turns (the runner's `diarization`, overlap included).
         pyannote.metrics with a 0.25 s total collar and overlap scored:
         the same definition as anarlog's `diarization-eval`, which this
         reproduces to the fourth decimal on the same RTTM.
  WDER - among words aligned to a reference word, the share given to the
         wrong speaker (hypothesis speakers mapped to reference speakers by
         the DER optimal mapping). The metric for per-word speaker.

Gaps between clips are pure silence (no room noise, no crosstalk), so the
numbers are optimistic: use them to compare runs, not as absolute figures.

VoxConverse (`--dataset voxconverse`, CC BY 4.0): TV debates and news,
1-20+ speakers, real noise and overlap. Audio from the Hugging Face
mirror `diarizers-community/voxconverse`, labels from the official v0.3
RTTMs (github.com/joonson/voxconverse). `validation` is its dev set, `test`
its test set, with no shards. It has no transcript, so only DER is scored.

Usage:
    python tools/eval_bench.py prepare --split validation --shard 0
    python tools/eval_bench.py run --split validation --shard 0 --label baseline
    python tools/eval_bench.py run --split validation --shard 0 --label turbo -- --model large-v3-turbo

Everything after `--` goes to the runner unchanged. Each run appends one
row to docs/bench/results.tsv.

Another diarizer (anarlog's `diarization-eval --dump-dir`, for instance):
    python tools/eval_bench.py export --out DIR       # <meeting>.wav + .rttm
    python tools/eval_bench.py rttm --rttm-dir DUMP --label "anarlog pyannote-local" Rule (from anarlog's PROGRAM.md): tune on
`validation`, look at `test` only at the end.
"""
from __future__ import annotations

import argparse
import bisect
import datetime
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from eval_ami import normalize_tokens  # noqa: E402

DATASET = "edinburghcstr/ami"
VOX_AUDIO = "diarizers-community/voxconverse"
VOX_LABELS = "https://github.com/joonson/voxconverse"
BENCH_DIR = Path.home() / ".cache" / "jarvis-bench"
RESULTS = ROOT / "docs" / "bench" / "results.tsv"
RESULTS_HEADER = (
    "date\tcommit\tlabel\tdata\tmeetings\tref_words\tWER\tDER\tWDER\t"
    "audio_min\trunner_s\trtfx\trunner_args\tcWER\n"
)
# cWER = WER on content words only: no numbers (Whisper writes digits, which
# normalization drops), no function words, backchannels or "you know"-type
# words. What a summary depends on; Parakeet's whole WER gain vanished here.
NUMBER_WORDS = set("""zero one two three four five six seven eight nine ten eleven twelve thirteen
fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty
ninety hundred thousand million billion first second third fourth fifth half quarter""".split())
FUNCTION_WORDS = set("""a an the and or but if so then than that this these those there here it it's
its i i'm i've i'd i'll me my we we're we've we'll our us you you're you've your they they're them
their he she him her his hers is are was were be been being am do does did done doing have has had
having will would shall should can could may might must not no yes yeah yep okay ok oh ah well just
like really very quite actually basically kind sort of to in on at by for from with about as into
onto over under up down out off again also too all any some each every both either neither one ones
what which who whom whose when where why how know mean think guess right sure mm hmm uh um mhm
uh-huh t s don't doesn't didn't isn't aren't wasn't can't won't wouldn't shouldn't couldn't that's
there's what's let's gonna wanna got get gets go goes going thing things lot bit""".split())


def is_content(tok: str) -> bool:
    return tok not in NUMBER_WORDS and tok not in FUNCTION_WORDS
SR = 16_000

# Runs in an ephemeral `uv run --with pyarrow --with soundfile` env, like
# tools/eval_ami.py: reading the corpus must not add Jarvis dependencies.
_REBUILD = r"""
import io, json, sys
from pathlib import Path
import numpy as np, soundfile as sf, pyarrow.parquet as pq
shard, out, SR = sys.argv[1], Path(sys.argv[2]), 16000
first_shard, last_shard = sys.argv[3] == "1", sys.argv[4] == "1"
d = pq.read_table(shard, columns=["meeting_id", "speaker_id", "begin_time",
                                  "end_time", "text", "audio"]).to_pydict()
by_meeting = {}  # rows come grouped by meeting, in this order
for i, m in enumerate(d["meeting_id"]):
    by_meeting.setdefault(m, []).append(i)
names = list(by_meeting)
# Only the shard's first and last meetings can continue in a neighbour
# shard; a partial meeting is a scatter of clips, not a meeting.
partial = ({names[0]} if not first_shard else set()) | ({names[-1]} if not last_shard else set())
for m in partial:
    print(f"{m}: skipped, it continues in a neighbour shard", flush=True)
for m, idx in by_meeting.items():
    if m in partial:
        continue
    end = max(d["end_time"][i] for i in idx)
    track = np.zeros(int((end + 1) * SR), dtype=np.float32)
    ref = []
    for i in idx:
        audio, sr = sf.read(io.BytesIO(d["audio"][i]["bytes"]), dtype="float32")
        if sr != SR:
            raise SystemExit(f"{m}: clip at {sr} Hz, expected {SR}")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        at = int(d["begin_time"][i] * SR)
        view = track[at:at + len(audio)]
        view += audio[:len(view)]
        ref.append({"speaker": d["speaker_id"][i], "start": d["begin_time"][i],
                    "end": d["end_time"][i], "text": d["text"][i]})
    track /= max(1.0, float(np.abs(track).max()))  # overlapping clips can sum past full scale
    mdir = out / m
    mdir.mkdir(parents=True, exist_ok=True)
    sf.write(mdir / "others.wav", track, SR, subtype="PCM_16")
    ref.sort(key=lambda r: r["start"])
    (mdir / "ref.json").write_text(json.dumps(ref))
    print(f"{m}: {len(ref)} utterances, {end / 60:.1f} min", flush=True)
"""


def _data_dir(split: str, shard: int, dataset: str = "ami") -> Path:
    if dataset == "voxconverse":
        return BENCH_DIR / f"voxconverse-{'dev' if split == 'validation' else 'test'}"
    return BENCH_DIR / f"ami-{split}-{shard}"


# Writes <file>/others.wav from the mirror's parquet shards (audio only).
_VOX_REBUILD = r"""
import io, sys
from pathlib import Path
import soundfile as sf, pyarrow.parquet as pq
out = Path(sys.argv[1])
for shard in sys.argv[2:]:
    for row in pq.read_table(shard, columns=["audio"]).to_pylist():
        name = Path(row["audio"]["path"]).stem
        audio, sr = sf.read(io.BytesIO(row["audio"]["bytes"]), dtype="float32")
        if sr != 16000:
            raise SystemExit(f"{name}: {sr} Hz, expected 16000")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        (out / name).mkdir(parents=True, exist_ok=True)
        sf.write(out / name / "others.wav", audio, sr, subtype="PCM_16")
        print(f"{name}: {len(audio) / sr / 60:.1f} min", flush=True)
"""


def _prepare_voxconverse(args: argparse.Namespace) -> None:
    from huggingface_hub import hf_hub_download, list_repo_files

    vsplit = "dev" if args.split == "validation" else "test"
    labels = BENCH_DIR / "voxconverse-labels"
    if not labels.exists():
        subprocess.run(["git", "clone", "--quiet", "--depth", "1", VOX_LABELS, str(labels)], check=True)
    shards = sorted(f for f in list_repo_files(VOX_AUDIO, repo_type="dataset")
                    if f.startswith(f"data/{vsplit}-"))
    print(f"downloading {len(shards)} shards of {VOX_AUDIO} ({vsplit}, one-off)...", flush=True)
    paths = [hf_hub_download(VOX_AUDIO, f, repo_type="dataset") for f in shards]
    out = _data_dir(args.split, 0, "voxconverse")
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(["uv", "run", "--quiet", "--no-project", "--with", "pyarrow", "--with", "soundfile",
                    "python", "-c", _VOX_REBUILD, str(out), *paths], check=True)
    missing = 0
    for mdir in sorted(p for p in out.iterdir() if (p / "others.wav").exists()):
        rttm = labels / vsplit / f"{mdir.name}.rttm"
        if not rttm.exists():
            missing += 1
            continue
        ref = [{"speaker": spk, "start": s, "end": e, "text": ""} for s, e, spk in read_rttm(rttm)]
        (mdir / "ref.json").write_text(json.dumps(sorted(ref, key=lambda r: r["start"])))
    print(f"ready: {out}" + (f" ({missing} files without v0.3 labels, left out)" if missing else ""))


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def align(ref: list[str], hyp: list[str]) -> tuple[int, list[tuple[int, int]]]:
    """Levenshtein alignment. Returns (edit distance, aligned (ref_i, hyp_j) pairs).

    Pairs are the correct words and the substitutions, the words WDER scores.
    Each row is computed with numpy: the insertion step is a running minimum,
    `D[i, j] = j + min_{k<=j}(c[k] - k)`.
    """
    n, m = len(ref), len(hyp)
    vocab: dict[str, int] = {}
    r = np.array([vocab.setdefault(t, len(vocab)) for t in ref], dtype=np.int32)
    h = np.array([vocab.setdefault(t, len(vocab)) for t in hyp], dtype=np.int32)
    ar = np.arange(m + 1, dtype=np.int32)
    D = np.empty((n + 1, m + 1), dtype=np.int32)
    D[0] = ar
    for i in range(1, n + 1):
        c = np.empty(m + 1, dtype=np.int32)
        c[0] = i
        c[1:] = np.minimum(D[i - 1, :-1] + (h != r[i - 1]), D[i - 1, 1:] + 1)
        D[i] = np.minimum.accumulate(c - ar) + ar
    pairs: list[tuple[int, int]] = []
    i, j = n, m
    while i > 0 and j > 0:
        if D[i, j] == D[i - 1, j - 1] + (r[i - 1] != h[j - 1]):
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif D[i, j] == D[i - 1, j] + 1:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return int(D[n, m]), pairs


def _chunks(ref_w: list[tuple], hyp_w: list[tuple]) -> list[tuple[list, list]]:
    """Split both word lists at moments where nobody speaks in either.

    Aligning a whole meeting at once is quadratic in its ~8,000 words; a cut
    inside a silence cannot change the alignment. Words are (token, speaker,
    start, end).
    """
    spans = sorted((w[2], w[3]) for w in ref_w + hyp_w)
    starts: list[float] = []
    last_end = -1.0
    for s, e in spans:
        if s > last_end:
            starts.append(s)
        last_end = max(last_end, e)
    out: list[tuple[list, list]] = [([], []) for _ in starts]
    for side, words in ((0, ref_w), (1, hyp_w)):
        for w in words:
            out[bisect.bisect_right(starts, w[2]) - 1][side].append(w)
    return out


def ref_words(ref: list[dict]) -> list[tuple]:
    return [
        (tok, r["speaker"], float(r["start"]), float(r["end"]))
        for r in ref
        for tok in normalize_tokens(r["text"])
    ]


def hyp_words(segments) -> list[tuple]:
    out = []
    for s in segments:
        words = s.words or [{"word": s.text, "start": s.start, "end": s.end}]
        for w in words:
            for tok in normalize_tokens(w["word"]):
                out.append((tok, s.speaker_id, float(w["start"]), float(w["end"])))
    out.sort(key=lambda w: w[2])
    return out


def score_words(ref_w: list[tuple], hyp_w: list[tuple], mapping: dict) -> dict:
    """Edit errors and wrong-speaker words over the whole meeting."""
    errors = aligned = wrong_speaker = content_errors = content_ref = 0
    for rc, hc in _chunks(ref_w, hyp_w):
        dist, pairs = align([w[0] for w in rc], [w[0] for w in hc])
        errors += dist
        aligned += len(pairs)
        wrong_speaker += sum(1 for i, j in pairs if mapping.get(hc[j][1]) != rc[i][1])
        rcc = [w[0] for w in rc if is_content(w[0])]
        content_errors += align(rcc, [w[0] for w in hc if is_content(w[0])])[0]
        content_ref += len(rcc)
    return {"ref_words": len(ref_w), "errors": errors, "aligned": aligned,
            "wrong_speaker": wrong_speaker, "content_errors": content_errors,
            "content_ref": content_ref}


def _annotations(ref: list[dict], turns: list[tuple[float, float, str]]):
    from pyannote.core import Annotation, Segment

    reference, hypothesis = Annotation(), Annotation()
    for k, r in enumerate(ref):
        reference[Segment(float(r["start"]), float(r["end"])), k] = r["speaker"]
    for k, (s, e, label) in enumerate(turns):
        if e > s:
            hypothesis[Segment(s, e), k] = label
    return reference, hypothesis


def read_rttm(path: Path) -> list[tuple[float, float, str]]:
    turns = []
    for line in path.read_text().splitlines():
        f = line.split()
        if f and f[0] == "SPEAKER":
            turns.append((float(f[3]), float(f[3]) + float(f[4]), f[7]))
    return turns


def assign_words(words: list[tuple], turns: list[tuple[float, float, str]]) -> list[tuple]:
    """anarlog's rule (pipeline.rs `assign_words`): most overlap, else the nearest turn."""
    out = []
    for tok, _spk, s, e in words:
        best = near = None
        for ts, te, label in turns:
            overlap = min(te, e) - max(ts, s)
            if overlap > 0:
                if best is None or overlap > best[0]:
                    best = (overlap, label)
            else:
                dist = s - te if te <= s else ts - e
                if near is None or dist < near[0]:
                    near = (dist, label)
        out.append((tok, (best or near or (0.0, None))[1], s, e))
    return out


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_prepare(args: argparse.Namespace) -> None:
    from huggingface_hub import hf_hub_download, list_repo_files

    if args.dataset == "voxconverse":
        return _prepare_voxconverse(args)
    names = sorted(
        f for f in list_repo_files(DATASET, repo_type="dataset")
        if f.startswith(f"ihm/{args.split}-")
    )
    if not 0 <= args.shard < len(names):
        raise SystemExit(f"--shard must be 0..{len(names) - 1} for {args.split}")
    print(f"downloading {names[args.shard]} (one-off, ~250 MB)...", flush=True)
    shard = hf_hub_download(DATASET, names[args.shard], repo_type="dataset")
    out = _data_dir(args.split, args.shard)
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["uv", "run", "--quiet", "--no-project", "--with", "pyarrow",
         "--with", "soundfile", "--with", "numpy",
         "python", "-c", _REBUILD, shard, str(out),
         str(int(args.shard == 0)), str(int(args.shard == len(names) - 1))],
        check=True,
    )
    print(f"ready: {out}")


def _meetings(args: argparse.Namespace) -> tuple[Path, list[Path]]:
    if args.dataset == "voxconverse":
        data = _data_dir(args.split, 0, "voxconverse")
        dirs = [data]
    elif args.shard == -1:  # every prepared shard of the split, scored as one set
        data = BENCH_DIR / f"ami-{args.split}-all"
        dirs = sorted(BENCH_DIR.glob(f"ami-{args.split}-[0-9]*"))
    else:
        data = _data_dir(args.split, args.shard)
        dirs = [data]
    meetings = sorted(p for d in dirs for p in d.glob("*") if (p / "ref.json").exists())
    if not meetings:
        raise SystemExit(f"no meetings in {data}; run `prepare` first")
    return data, meetings


def _jarvis_segments(mdir: Path, hyp: str = "hyp.json", merge_echo: bool = True):
    """The runner's payload, Jarvis's segments, and the diarizer's turns, as production sees them.

    With `merge_echo`, small echo groups join the voice they match
    (`jarvis.voiceid.merge_echo_groups`, default settings), in the segments
    and in the turns, as `WhisperXDiarizer.run_on_wav` does.
    """
    from jarvis.diarize_whisperx import WhisperXDiarizer

    payload = json.loads((mdir / hyp).read_text())
    segments = WhisperXDiarizer._segments_from_payload(payload, "others")
    merged: dict[str, str] = {}
    if merge_echo:
        from jarvis.config import VoiceIdConfig
        from jarvis.voiceid import merge_echo_groups

        merged = merge_echo_groups(segments, mdir / "others.wav", VoiceIdConfig())
        if merged:
            print(f"{mdir.name}: joined " + ", ".join(f"{a} → {b}" for a, b in sorted(merged.items())), flush=True)
    turns = [(s, e, merged.get(g, g)) for s, e, g in payload["diarization"]]
    return payload, segments, turns


class _Score:
    """Accumulates WER, DER and WDER over meetings and writes the results row."""

    def __init__(self) -> None:
        from pyannote.metrics.diarization import DiarizationErrorRate

        self.der = DiarizationErrorRate(collar=0.25, skip_overlap=False)
        self.totals = {"ref_words": 0, "errors": 0, "aligned": 0, "wrong_speaker": 0,
                       "content_errors": 0, "content_ref": 0}
        self.meetings = 0

    def add(self, name: str, ref: list[dict], turns: list[tuple], hyp_w: list[tuple]) -> None:
        reference, hypothesis = _annotations(ref, turns)
        meeting_der = self.der(reference, hypothesis)
        mapping = self.der.optimal_mapping(reference, hypothesis)
        s = score_words(ref_words(ref), hyp_w, mapping)
        for k in self.totals:
            self.totals[k] += s[k]
        self.meetings += 1
        if not s["ref_words"]:  # no reference transcript (VoxConverse): DER only
            print(f"{name}: DER {meeting_der:.3f}", flush=True)
            return
        print(f"{name}: WER {s['errors'] / max(1, s['ref_words']):.3f}  "
              f"DER {meeting_der:.3f}  WDER {s['wrong_speaker'] / max(1, s['aligned']):.3f}  "
              f"cWER {s['content_errors'] / max(1, s['content_ref']):.3f}",
              flush=True)

    def write(self, label: str, data: str, audio_s: float, runner_s: float,
              runner_args: str, wer_is_own: bool = True) -> None:
        t = self.totals
        wer_is_own = wer_is_own and t["ref_words"] > 0
        wer = f"{t['errors'] / max(1, t['ref_words']):.4f}" if wer_is_own else "-"
        wder = f"{t['wrong_speaker'] / max(1, t['aligned']):.4f}" if t["ref_words"] else "-"
        commit = subprocess.run(["git", "describe", "--always", "--dirty"], cwd=ROOT,
                                capture_output=True, text=True).stdout.strip()
        rtfx = f"{audio_s / runner_s:.1f}" if runner_s else "-"
        cwer = f"{t['content_errors'] / max(1, t['content_ref']):.4f}" if wer_is_own else "-"
        row = [
            datetime.date.today().isoformat(), commit, label, data, str(self.meetings),
            str(t["ref_words"]), wer, f"{abs(self.der):.4f}", wder,
            f"{audio_s / 60:.1f}", f"{runner_s:.0f}", rtfx, runner_args, cwer,
        ]
        RESULTS.parent.mkdir(parents=True, exist_ok=True)
        if not RESULTS.exists():
            RESULTS.write_text(RESULTS_HEADER)
        elif not RESULTS.read_text().startswith(RESULTS_HEADER):  # a column was added since
            lines = RESULTS.read_text().splitlines(keepends=True)
            RESULTS.write_text(RESULTS_HEADER + "".join(lines[1:]))
        with RESULTS.open("a") as f:
            f.write("\t".join(row) + "\n")
        print(f"\nWER {wer}  DER {abs(self.der):.4f}  WDER {wder}  cWER {cwer}  → {RESULTS}")


def cmd_run(args: argparse.Namespace, runner_args: list[str]) -> None:
    data, meetings = _meetings(args)
    score = _Score()
    runner_s = audio_s = 0.0
    compute = "float16" if args.device == "cuda" else "int8"
    for mdir in meetings:
        cmd = [sys.executable, str(ROOT / "tools" / "run_whisperx.py"),
               "--audio", str(mdir / "others.wav"), "--output-json", str(mdir / "hyp.json"),
               "--device", args.device, "--compute-type", compute, "--lang", "en",
               *runner_args]
        t0 = time.monotonic()
        if args.asr != "whisper":  # the production path: the runner picks the ASR's python
            cmd += ["--asr", args.asr]
            venv_py = Path.home() / f".local/share/jarvis/{args.asr}-venv/bin/python"
            if venv_py.exists():
                cmd += ["--asr-python", str(venv_py)]
        subprocess.run(cmd, check=True)
        runner_s += time.monotonic() - t0
        payload, segments, turns = _jarvis_segments(mdir, merge_echo=not args.no_merge_echo)
        if args.asr != "whisper" and not str(payload.get("asr", "")).startswith(args.asr):
            raise SystemExit(f"{mdir.name}: the runner fell back to Whisper; see its log")
        audio_s += float(payload.get("audio_duration_s") or 0.0)
        # DER on the diarizer's own turns (overlap included), like anarlog's;
        # the transcript's segments only cover words and never overlap.
        score.add(mdir.name, json.loads((mdir / "ref.json").read_text()), turns,
                  hyp_words(segments))
    score.write(args.label, data.name, audio_s, runner_s,
                " ".join(([f"--asr {args.asr}"] if args.asr != "whisper" else []) + runner_args))


def cmd_score(args: argparse.Namespace) -> None:
    """Score each meeting's saved hyp.<name>.json without transcribing again."""
    data, meetings = _meetings(args)
    score = _Score()
    audio_s = 0.0
    for mdir in meetings:
        payload, segments, turns = _jarvis_segments(mdir, f"hyp.{args.hyp_name}.json",
                                                    merge_echo=not args.no_merge_echo)
        audio_s += float(payload.get("audio_duration_s") or 0.0)
        score.add(mdir.name, json.loads((mdir / "ref.json").read_text()), turns, hyp_words(segments))
    score.write(args.label, data.name, audio_s, 0.0, f"score: hyp.{args.hyp_name}.json"
                + (" --no-merge-echo" if args.no_merge_echo else ""))


def cmd_export(args: argparse.Namespace) -> None:
    """`<meeting>.wav` + `<meeting>.rttm` pairs, the input of anarlog's `diarization-eval`."""
    _, meetings = _meetings(args)
    args.out.mkdir(parents=True, exist_ok=True)
    for mdir in meetings:
        wav = args.out / f"{mdir.name}.wav"
        if not wav.exists():
            wav.symlink_to(mdir / "others.wav")
        lines = [
            f"SPEAKER {mdir.name} 1 {r['start']:.3f} {r['end'] - r['start']:.3f} "
            f"<NA> <NA> {r['speaker']} <NA> <NA>"
            for r in json.loads((mdir / "ref.json").read_text())
        ]
        (args.out / f"{mdir.name}.rttm").write_text("\n".join(lines) + "\n")
    print(f"exported {len(meetings)} meetings to {args.out}")


def cmd_rttm(args: argparse.Namespace) -> None:
    """Score an external diarizer's RTTM output.

    DER from its turns. WDER on the words of the last `run` (each meeting's
    hyp.json), reassigned to its turns with anarlog's rule: this isolates the
    diarizer, since both systems then label the same words. WER is the last
    run's, not this system's, so it is left out.
    """
    data, meetings = _meetings(args)
    score = _Score()
    for mdir in meetings:
        turns = read_rttm(args.rttm_dir / f"{mdir.name}.rttm")
        _, segments, _ = _jarvis_segments(mdir, merge_echo=False)  # the other system's turns label them
        score.add(mdir.name, json.loads((mdir / "ref.json").read_text()), turns,
                  assign_words(hyp_words(segments), turns))
    score.write(args.label, data.name, 0.0, 0.0, f"rttm: {args.rttm_dir}", wer_is_own=False)


def cmd_correct(args: argparse.Namespace) -> None:
    """WER after the LLM word corrector (jarvis/pipelines/correct.py) on the
    last run's words. Speakers and timings cannot change, so DER is the run's."""
    from jarvis.commands.ai import apply_llm_preset
    from jarvis.config import Config
    from jarvis.configfile import apply_config_data, load_config_file
    from jarvis.llm import make_client
    from jarvis.pipelines.correct import correct_words

    cfg = Config()
    apply_config_data(cfg, load_config_file(None)[0])
    if args.llm_preset:
        apply_llm_preset(cfg, args.llm_preset)
    if args.model:
        cfg.llm.openai_compat.model = args.model
    client = make_client(cfg)
    data, meetings = _meetings(args)
    score = _Score()
    t0 = time.monotonic()
    changed = total = 0
    for mdir in meetings:
        payload, segments, turns = _jarvis_segments(mdir)
        slots = [w for s in segments for w in (s.words or [])]
        fixed, n = correct_words(client, [w["word"] for w in slots], language="English", workers=16,
                                 printer=lambda m: print(m, flush=True))
        changed, total = changed + n, total + len(slots)
        for w, text in zip(slots, fixed, strict=True):
            w["word"] = text
        score.add(mdir.name, json.loads((mdir / "ref.json").read_text()), turns,
                  hyp_words(segments))
    print(f"{changed}/{total} words changed")
    score.write(args.label, data.name, 0.0, time.monotonic() - t0,
                f"correct: {cfg.llm.openai_compat.model} ({changed} words changed)")


def main() -> None:
    argv = sys.argv[1:]
    runner_args: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, runner_args = argv[:cut], argv[cut + 1:]
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "run", "export", "rttm", "correct", "score"):
        sp = sub.add_parser(name)
        sp.add_argument("--dataset", choices=["ami", "voxconverse"], default="ami")
        sp.add_argument("--split", choices=["validation", "test"], default="validation")
        sp.add_argument("--shard", type=int, default=0,
                        help="-1 = every prepared shard (not for prepare)")
        if name == "correct":
            sp.add_argument("--llm-preset", default="")
            sp.add_argument("--model", default="", help="model id, overrides the preset's")
        if name == "score":
            sp.add_argument("--hyp-name", required=True, help="scores hyp.<name>.json")
        if name in ("run", "score"):
            sp.add_argument("--no-merge-echo", action="store_true",
                            help="keep small echo speaker groups apart (production joins them)")
        if name in ("run", "rttm", "correct", "score"):
            sp.add_argument("--label", required=True, help="What this run changes.")
        if name == "run":
            sp.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
            sp.add_argument("--asr", choices=["whisper", "parakeet", "qwen3"], default="whisper",
                            help="text model; parakeet needs ~/.local/share/jarvis/parakeet-venv")
        if name == "export":
            sp.add_argument("--out", type=Path, required=True)
        if name == "rttm":
            sp.add_argument("--rttm-dir", type=Path, required=True)
    args = p.parse_args(argv)
    if args.cmd == "prepare":
        cmd_prepare(args)
    elif args.cmd == "run":
        cmd_run(args, runner_args)
    elif args.cmd == "export":
        cmd_export(args)
    elif args.cmd == "correct":
        cmd_correct(args)
    elif args.cmd == "score":
        cmd_score(args)
    else:
        cmd_rttm(args)


if __name__ == "__main__":
    main()
