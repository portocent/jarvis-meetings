"""WhisperX subprocess runner, invoked by Jarvis when `--diarize whisperx`.

Since 2026-05-17 it lives in the same venv as Jarvis (previously it had its own).
We still run it as a subprocess to isolate VRAM: Jarvis frees the live model
with `transcriber.unload()` before calling it, avoiding CUDA OOM on mid-range
GPUs (8-12 GB).

Invocation contract (Jarvis → this script):

    .venv/bin/python tools/run_whisperx.py \\
        --audio <path.wav> \\
        --output-json <path.json> \\
        --model large-v3 \\
        --lang en \\
        --device cpu --compute-type int8 \\
        --max-speakers 3 \\
        --hf-token-env HF_TOKEN

The output is a JSON with a stable structure that Jarvis knows how to read. Any
fatal error goes to stderr with the prefix `[whisperx-runner]` and the script
exits with a non-zero exit code.

JSON schema:
{
    "audio_duration_s": float,
    "timings": {"whisper": float, "align": float, "diarize": float, "total": float},
    "language": str,
    "asr": str,                      # "parakeet-tdt-0.6b-v3" or "whisper-<model>"
    "speakers": [str, ...],          # unique IDs detected (SPEAKER_XX)
    "n_words": int,
    "segments": [
        {
            "start": float, "end": float, "text": str,
            "speaker": str | null,   # majority speaker of the segment
            "avg_logprob": float | null,  # decoder confidence; null = not reported
            "words": [
                {"word": str, "start": float, "end": float, "speaker": str | null},
                ...
            ]
        },
        ...
    ]
}
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time
from pathlib import Path
from typing import NoReturn

_REPO = Path(__file__).resolve().parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
from jarvis.runtime_env import hf_hub_cache_dir  # noqa: E402

# WhisperX and heavy deps are imported after parsing so that `--help`
# is instant and argv errors are reported before loading torch.


def log(msg: str) -> None:
    print(f"[whisperx-runner] {msg}", file=sys.stderr, flush=True)


def warn(msg: str) -> None:
    print(f"[whisperx-runner] ⚠️  {msg}", file=sys.stderr, flush=True)


def die(msg: str, code: int = 1) -> NoReturn:
    print(f"[whisperx-runner] ❌ {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def _as_float_or_none(value) -> float | None:
    """JSON-boundary coercion for decoder signals.

    WhisperX hands back numpy scalars that `json.dump` refuses, and a
    segment can lack the signal entirely. Both collapse to None, because
    0.0 is a real measurement and writing it for an absent one made the
    metrics histograms read as 100% confidence. The in-process twin of
    this lives in `jarvis/diarize.py::as_float_or_none`; it is duplicated
    rather than imported because this runner is a standalone subprocess
    script that must not depend on the `jarvis` package being importable.
    """
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# faster-whisper caps the hotwords prompt at max_length//2 - 1 tokens and
# hard-fails if the assembled prompt exceeds max_length (448 for
# large-v3). English names and product terms run roughly 1.4 characters per
# token, so ~310 chars stays comfortably inside 223 tokens. Over that the
# whole re-pass would die with a ValueError on a list the user only meant
# as a hint, so we drop the overflow instead.
_HOTWORD_CHAR_BUDGET = 300

# Below this, a fragment of a cut-off entry is noise rather than a hint.
_MIN_HOTWORD_CHARS = 12


def _budget_hotwords(raw: str) -> str:
    """Clean the comma-separated hotword list and trim it to fit the prompt."""
    parts = [p.strip() for p in (raw or "").split(",") if p.strip()]
    kept: list[str] = []
    size = 0
    for p in parts:
        cost = len(p) + (2 if kept else 0)
        if size + cost <= _HOTWORD_CHAR_BUDGET:
            kept.append(p)
            size += cost
            continue
        # A single entry can still be too long on its own (a pasted phrase,
        # or a list joined by spaces instead of commas). Cut it at a word
        # boundary rather than dropping it: partial bias beats none.
        room = _HOTWORD_CHAR_BUDGET - size - (2 if kept else 0)
        if room >= _MIN_HOTWORD_CHARS:
            head = p[:room].rsplit(" ", 1)[0]
            if head:
                kept.append(head)
        break
    out = ", ".join(kept)
    if len(parts) > len(kept) or (out and out != ", ".join(parts)):
        warn(
            f"hotwords trimmed to {_HOTWORD_CHAR_BUDGET} chars "
            f"({len(kept)}/{len(parts)} entries). Irrelevant entries act as "
            f"distractors, so a short list is also the accurate one."
        )
    return out


# Persistent record of when each pyannote repo was last successfully verified
# against Hugging Face. Used to decide if the next run can stay offline (no
# outbound HTTP) or needs to call HF for an update check. The file is a simple
# `{"<repo_id>": <unix_ts_float>, ...}`.
_LAST_CHECK_FILE = Path.home() / ".cache" / "jarvis" / "hf_last_check.json"


COMMUNITY_1 = "pyannote/speaker-diarization-community-1"

# faster-whisper's names → their HF repos (as in faster_whisper.utils._MODELS,
# which a test checks). Kept here because importing faster_whisper this early
# would import huggingface_hub and freeze HF_HUB_OFFLINE.
WHISPER_REPOS = {
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "medium": "Systran/faster-whisper-medium",
}


def _required_repos(args: argparse.Namespace) -> list[str]:
    """HF repos this run may load: the diarization pipeline, and the Whisper
    model, which the Qwen3 path loads only as a fallback, so it must already
    be cached when the run is offline.

    community-1 bundles its segmentation and embedding models; the 3.x
    pipelines pull in segmentation-3.0.
    """
    pipeline = args.diar_model or COMMUNITY_1
    repos = [pipeline] if pipeline == COMMUNITY_1 else ["pyannote/segmentation-3.0", pipeline]
    whisper = WHISPER_REPOS.get(args.model)
    if whisper:
        repos.append(whisper)
    else:
        log(f"Whisper model {args.model!r} has no known HF repo: its cache is not checked.")
    return repos


def _hf_cache_dir_for(repo_id: str) -> Path:
    """Local cache directory `huggingface_hub` uses for a given repo."""
    return hf_hub_cache_dir() / f"models--{repo_id.replace('/', '--')}"


def _prefetch_whisper(model: str) -> None:
    """Download the Whisper model now if this online run lacks it, so a later
    offline run can still fall back to it. A failure only logs."""
    repo = WHISPER_REPOS.get(model)
    if not repo or _is_repo_cached(repo):
        return
    log(f"downloading the Whisper fallback ({repo}) for offline runs...")
    try:
        from faster_whisper.utils import download_model

        download_model(model)
    except Exception as e:  # the run itself does not need it
        warn(f"could not download {repo}: {type(e).__name__}: {e}")


def _is_repo_cached(repo_id: str) -> bool:
    """True if the user has *something* on disk for `repo_id` (snapshot dir
    with at least one entry). We delegate exact integrity to huggingface_hub
    at load time; this only guards the decision to attempt offline."""
    d = _hf_cache_dir_for(repo_id)
    if not d.is_dir():
        return False
    snap = d / "snapshots"
    try:
        return snap.is_dir() and any(snap.iterdir())
    except OSError:
        return False


def _has_pyannote_cache() -> bool:
    """Backwards-compatible heuristic kept for the early `die()` message:
    do we have any pyannote model on disk to fall back to?"""
    hub = hf_hub_cache_dir()
    if not hub.is_dir():
        return False
    try:
        return any(p.name.startswith("models--pyannote--") for p in hub.iterdir())
    except OSError:
        return False


def _read_last_check() -> dict:
    try:
        return json.loads(_LAST_CHECK_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_last_check(data: dict) -> None:
    try:
        _LAST_CHECK_FILE.parent.mkdir(parents=True, exist_ok=True)
        _LAST_CHECK_FILE.write_text(
            json.dumps(data, indent=2, sort_keys=True), encoding="utf-8",
        )
    except OSError:
        # Best-effort: a permissions/space issue here just degrades to the
        # "go online next time" path; no need to fail the session.
        pass


def _should_go_online(repos: list[str], update_days: int) -> tuple[bool, str]:
    """Decide whether this run needs to actually contact Hugging Face.

    Returns `(need_online, human_readable_reason)`.

    Need online if either:
      - any repo is missing from the local cache (must download), or
      - any repo has never been verified, or
      - any repo's last verification is older than `update_days`.

    A negative `update_days` (or 0) disables the timer (every run checks).
    """
    if update_days <= 0:
        return True, "update_check_days disabled (always check)"
    last_check = _read_last_check()
    now = time.time()
    for repo in repos:
        if not _is_repo_cached(repo):
            return True, f"{repo} not cached locally"
        last_ts = float(last_check.get(repo, 0.0) or 0.0)
        if last_ts <= 0:
            return True, f"{repo} never verified online"
        age_days = (now - last_ts) / 86400.0
        if age_days > update_days:
            return True, f"{repo} last checked {age_days:.0f}d ago (> {update_days}d)"
    return False, f"all repos cached & checked within {update_days}d"


def _record_successful_check(repos: list[str]) -> None:
    """Persist a fresh timestamp for every repo we just confirmed online."""
    data = _read_last_check()
    now = time.time()
    for r in repos:
        if _is_repo_cached(r):
            data[r] = now
    _write_last_check(data)


def _looks_like_network_or_auth_error(exc: BaseException) -> bool:
    """Decide if an exception from `Pipeline.from_pretrained` smells like a
    transient network/auth/gated failure rather than a programming bug.

    Used to decide whether to retry the pipeline load in offline mode after a
    failure. Conservative: when in doubt, return False and let the normal
    error path raise — better to surface a real bug loudly than to silently
    fall back to a stale cache.
    """
    name = type(exc).__name__
    # huggingface_hub raises HfHubHTTPError / GatedRepoError / RepositoryNotFoundError
    # / RevisionNotFoundError / LocalEntryNotFoundError; requests raises
    # ConnectionError / Timeout; urllib3 raises MaxRetryError. We match by
    # name to avoid importing huggingface_hub just for an isinstance() check
    # (the import is heavy and only reachable after pyannote loads).
    suspicious = {
        "HfHubHTTPError", "GatedRepoError", "RepositoryNotFoundError",
        "RevisionNotFoundError", "LocalEntryNotFoundError",
        "ConnectionError", "ConnectTimeout", "ReadTimeout", "Timeout",
        "MaxRetryError", "SSLError",
    }
    if name in suspicious:
        return True
    # Walk the cause/context chain in case it's wrapped (pyannote wraps a lot).
    for attr in ("__cause__", "__context__"):
        nested = getattr(exc, attr, None)
        if nested is not None and nested is not exc:
            if _looks_like_network_or_auth_error(nested):
                return True
    return False


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--audio", type=Path, required=True, help="Input WAV.")
    p.add_argument("--output-json", type=Path, required=True,
                   help="Path to write the JSON with segments + words + speakers.")
    p.add_argument("--model", default="large-v3-turbo", help="Whisper model.")
    p.add_argument("--lang", default="en", help="Forced language (en/es/...).")
    p.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    p.add_argument("--compute-type", default="int8")
    p.add_argument("--batch-size", type=int, default=16,
                   help="Inference batch size (default 16, the official "
                        "WhisperX value; OK on GPUs with ≥10 GB free). The runner "
                        "automatically retries with batch//2 on CUDA OOM, "
                        "down to 2 before aborting.")
    p.add_argument("--cpu-threads", type=int, default=0,
                   help="CPU threads (only applies when device=cpu). 0 = "
                        "autodetect (os.cpu_count()).")
    p.add_argument("--num-speakers", type=int, default=None)
    p.add_argument("--min-speakers", type=int, default=None)
    p.add_argument("--max-speakers", type=int, default=None)
    p.add_argument("--hf-token-env", default="HF_TOKEN")
    p.add_argument(
        "--diar-model", default=None,
        help="Override for the diarization pipeline (default: whatever WhisperX picks).",
    )
    p.add_argument(
        "--update-check-days", type=int, default=30,
        help="Days to wait between online update checks against Hugging Face "
             "for pyannote models. Within the window the runner sets "
             "HF_HUB_OFFLINE=1 and uses only the local cache (zero outbound "
             "HTTP). Default 30. Use 0 to always check.",
    )
    p.add_argument("--asr-segments", type=Path, default=None,
                   help="JSON [{start,end,text}] from another ASR: skip Whisper, still align + diarize.")
    p.add_argument("--asr", choices=["whisper", "parakeet", "qwen3"], default="whisper",
                   help="Text model. parakeet and qwen3 fall back to whisper on any problem.")
    p.add_argument("--asr-python", default="",
                   help="Python of the parakeet/qwen3 venv; empty = this one if it has the model.")
    p.add_argument("--aligner", choices=["wav2vec2", "qwen3"], default="wav2vec2",
                   help="Word timings: wav2vec2 (a model per language) or Qwen3-ForcedAligner-0.6B.")
    # 8.5 = the two peaks measured alone on a 33-min AMI meeting (Qwen3-ASR 6.1 GiB,
    # diarization 2.35 GiB), minus this process's own CUDA context (~0.5 GiB, already
    # in use when the free VRAM is read), plus 0.5 GiB of margin. Bench 3e: -6 %.
    # On real meetings, with the people catalog as context, Qwen3 then halves its batch
    # to 8: ~0.5 % of the words change, AMI quality does not (bench rows "Phase 5").
    p.add_argument("--parallel-min-free-gb", type=float, default=8.5,
                   help="Diarize while the external ASR runs if this much VRAM is free (0 = never).")
    p.add_argument(
        "--hotwords", default="",
        help="Comma-separated proper nouns / domain terms to bias decoding "
             "toward. Goes to faster-whisper's native `hotwords` prompt, which "
             "is the channel this is designed for: dedicated biasing cuts the "
             "word error rate on the listed terms by up to ~88%% relative. Keep "
             "it SHORT — irrelevant entries act as distractors and can make "
             "things worse (up to 55%% degradation on non-read speech).",
    )
    return p.parse_args()


def _setup_cpu_threading(n_threads: int) -> int:
    """Configures threading so the CPU saturates all available cores.

    Sets BLAS env vars (OMP/MKL/OpenBLAS) that affect torch alignment and
    pyannote. For CTranslate2 (Whisper) use `threads=` in `load_model`
    separately. Call BEFORE importing torch/whisperx so it takes effect.
    """
    if n_threads <= 0:
        n_threads = os.cpu_count() or 1
    n_str = str(n_threads)
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS",
                "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(var, n_str)
    return n_threads


# Languages each alternative ASR takes; anything else goes to Whisper.
# name: (script, label in the payload, languages, module that must import)
EXTERNAL_ASR = {
    "parakeet": ("asr_parakeet.py", "parakeet-tdt-0.6b-v3",
                 {"bg", "hr", "cs", "da", "nl", "en", "et", "fi", "fr", "de", "el", "hu", "it",
                  "lv", "lt", "mt", "pl", "pt", "ro", "sk", "sl", "es", "sv", "ru", "uk"}, "onnx_asr"),
    "qwen3": ("asr_qwen3.py", "qwen3-asr-1.7b",
              {"en", "es", "fr", "de", "it", "pt", "nl", "ru", "zh", "ja", "ko"}, "qwen_asr"),
}


def _external_asr_cmd(args, out_json: Path) -> tuple[list[str], dict] | None:
    """The command and environment for Parakeet or Qwen3-ASR, or None so the
    caller uses Whisper."""
    import glob
    import importlib.util
    import site

    script, _, langs, module = EXTERNAL_ASR[args.asr]
    if args.lang not in langs:
        log(f"{args.asr} does not support '{args.lang}': using Whisper")
        return None
    # No venv of its own: this venv, when the model's package is installed here
    # (qwen-asr is, through requirements/base.lock).
    if (not args.asr_python or not Path(args.asr_python).exists()) and importlib.util.find_spec(module):
        args.asr_python = sys.executable
    if not args.asr_python or not Path(args.asr_python).exists():
        log(f"⚠️  {args.asr} venv not found ({args.asr_python or 'not set'}): using Whisper. "
            f"Install it as tools/{script} explains, or set asr = \"whisper\".")
        return None
    env = os.environ.copy()
    cmd = [args.asr_python, str(Path(__file__).with_name(script)), str(args.audio),
           str(out_json), "--device", args.device]
    if args.asr == "parakeet" and args.asr_python != sys.executable:
        # The Parakeet venv has no CUDA wheels of its own: lend it torch's (CUDA 12).
        libs = [d for sp in site.getsitepackages() for d in glob.glob(f"{sp}/nvidia/*/lib")]
        env["LD_LIBRARY_PATH"] = ":".join(libs + [env.get("LD_LIBRARY_PATH", "")]).strip(":")
    else:
        cmd += ["--lang", args.lang]
        hotwords = [h.strip() for h in (args.hotwords or "").split(",") if h.strip()]
        if hotwords:  # Qwen3-ASR takes free-text context: the whole list, no budget
            ctx = out_json.with_suffix(".context.txt")
            ctx.write_text("Names and terms that may come up: " + ", ".join(hotwords) + ".",
                           encoding="utf-8")
            cmd += ["--context-file", str(ctx)]
    return cmd, env


def _external_asr_outcome(args, out_json: Path, returncode: int, stderr: str) -> Path | None:
    """Log the ASR's lines as always; the segments file, or None on failure."""
    out_json.with_suffix(".context.txt").unlink(missing_ok=True)
    for line in stderr.splitlines():
        if line.startswith(f"{args.asr}:") or returncode:
            log(line)
    if returncode or not out_json.exists():
        log(f"⚠️  {args.asr} failed (exit {returncode}): using Whisper")
        return None
    return out_json


def run_external_asr(args, out_json: Path) -> Path | None:
    """Text segments from Parakeet or Qwen3-ASR, or None so the caller uses Whisper."""
    import subprocess

    built = _external_asr_cmd(args, out_json)
    if built is None:
        return None
    cmd, env = built
    r = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return _external_asr_outcome(args, out_json, r.returncode, r.stderr)


def start_external_asr(args, out_json: Path):
    """Start the ASR in the background (a Popen), or None so the caller uses Whisper.
    stderr goes to a file: a pipe nobody reads while diarizing would fill and block it."""
    import subprocess

    built = _external_asr_cmd(args, out_json)
    if built is None:
        return None
    cmd, env = built
    with out_json.with_suffix(".asr.log").open("w") as err:
        return subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=err)


def finish_external_asr(proc, args, out_json: Path) -> Path | None:
    """Wait for `start_external_asr`'s process; same result as `run_external_asr`."""
    returncode = proc.wait()
    err = out_json.with_suffix(".asr.log")
    stderr = err.read_text(errors="replace") if err.exists() else ""
    err.unlink(missing_ok=True)
    return _external_asr_outcome(args, out_json, returncode, stderr)


def _asr_and_diarize(parallel: bool, start_asr, finish_asr, run_asr_serial, diarize):
    """(segments file or None, diarization result or None).

    Serial: only the ASR, as before; the caller diarizes after aligning.
    Parallel: start the ASR, diarize while it runs, then wait for it. If
    the ASR failed there (out of memory, say), it runs again in series
    before the caller falls back to Whisper.
    """
    if not parallel:
        return run_asr_serial(), None
    proc = start_asr()
    try:
        diarized = diarize()
    except BaseException:  # die() included: do not leave the ASR running
        if proc is not None:
            proc.kill()
        raise
    if proc is None:  # unsupported language or no venv: Whisper, as in series
        return None, diarized
    segs = finish_asr(proc)
    if segs is None:
        log("ASR failed alongside the diarization: running it again alone")
        segs = run_asr_serial()
    return segs, diarized


def _parallel_ok(args) -> bool:
    """Run the external ASR and the diarization at once only on CUDA, with an
    external ASR, and with at least --parallel-min-free-gb of free VRAM."""
    if args.parallel_min_free_gb <= 0 or not str(args.device).startswith("cuda"):
        return False
    if args.asr not in EXTERNAL_ASR or args.asr_segments:
        return False
    try:
        import torch

        free_gb = torch.cuda.mem_get_info()[0] / 1024**3
    except Exception:
        return False
    ok = free_gb >= args.parallel_min_free_gb
    log(f"parallel ASR + diarization: {'yes' if ok else 'no'} "
        f"({free_gb:.1f} GB free, needs {args.parallel_min_free_gb:g})")
    return ok


def _diarize(args, audio, hf_token: str | None, repos_needed: list[str]):
    """Load the pyannote pipeline (offline fallback included), diarize, and
    free the model. Returns (segments, seconds)."""
    from whisperx.diarize import DiarizationPipeline

    t_d = time.monotonic()
    # API compat: WhisperX < 3.x used `use_auth_token`, 3.x+ uses `token`.
    # Also: tolerate network/auth/gated failures when the model is already in
    # the local HF cache — fall back to HF_HUB_OFFLINE=1 and retry instead of
    # aborting the session (the user can still diarize with whatever they
    # downloaded last; we surface a clear warning so they know to set the
    # token next time they want updates).
    kwargs_extra: dict = {"device": args.device}
    if args.diar_model:
        kwargs_extra["model_name"] = args.diar_model

    def _build_pipeline(token_value: str | None) -> tuple[object | None, Exception | None]:
        """Try `token=…` first (WhisperX 3.x+), then `use_auth_token=…` (<3.x).
        Returns `(pipeline, None)` on success or `(None, last_exception)`."""
        last: Exception | None = None
        for kw in ("token", "use_auth_token"):
            try:
                return DiarizationPipeline(**{kw: token_value}, **kwargs_extra), None
            except TypeError as e:
                last = e  # signature mismatch → try the next kwarg name
            except Exception as e:
                # A real load error (network, auth, file not found in cache):
                # bubble up so the caller decides whether to retry offline.
                return None, e
        return None, last

    went_online = os.environ.get("HF_HUB_OFFLINE") != "1"
    diar, load_err = _build_pipeline(hf_token)
    if diar is None and load_err is not None and _looks_like_network_or_auth_error(load_err):
        if _has_pyannote_cache() and os.environ.get("HF_HUB_OFFLINE") != "1":
            warn(
                f"Could not reach Hugging Face ({type(load_err).__name__}: "
                f"{load_err}). Falling back to the cached pyannote models "
                f"(HF_HUB_OFFLINE=1); diarization will use whatever you have "
                f"locally. No session data lost."
            )
            os.environ["HF_HUB_OFFLINE"] = "1"
            went_online = False
            # Pass `token=None` on the offline retry so huggingface_hub doesn't
            # try to validate it; the cache lookup doesn't need it.
            diar, load_err = _build_pipeline(None)
    if diar is None:
        die(
            f"DiarizationPipeline could not be loaded: "
            f"{type(load_err).__name__ if load_err else 'unknown'}: {load_err}"
        )

    # We successfully loaded the pipeline AND we did so online → bump the
    # per-repo timestamps so the next runs can stay offline. We don't write
    # on the offline fallback path, because there we never actually verified
    # against HF.
    if went_online:
        _prefetch_whisper(args.model)
        _record_successful_check(repos_needed)

    diar_call_kwargs: dict = {}
    if args.num_speakers:
        diar_call_kwargs["num_speakers"] = args.num_speakers
    if args.min_speakers:
        diar_call_kwargs["min_speakers"] = args.min_speakers
    if args.max_speakers:
        diar_call_kwargs["max_speakers"] = args.max_speakers

    diar_segments = diar(audio, **diar_call_kwargs)
    t_diar = time.monotonic() - t_d
    log(f"diarized in {t_diar:.1f}s")
    del diar
    gc.collect()
    try:
        import torch

        torch.cuda.empty_cache()
    except Exception:
        pass
    return diar_segments, t_diar


def main() -> None:
    args = parse_args()

    if not args.audio.exists():
        die(f"Audio does not exist: {args.audio}")
    # Decide whether this run is allowed to talk to Hugging Face at all.
    # Privacy/quota policy: stay offline if every required pyannote repo is
    # already cached and has been verified online within `update_check_days`.
    # The runner records a per-repo timestamp under ~/.cache/jarvis/.
    #
    # Behavior matrix (token × cache × freshness):
    #
    #     online window expired or cache missing:
    #         token present  → try online; on network/auth error, fall back
    #                          to offline+warn IF any cache exists, else die.
    #         token absent   → if any cache exists, warn and run offline;
    #                          else die with an actionable message.
    #
    #     online window still fresh (default 30d) AND cache complete:
    #         token present  → respect the policy, force HF_HUB_OFFLINE=1,
    #                          log a one-liner so the user can audit.
    #         token absent   → same as above (offline is the default anyway).
    hf_token = os.environ.get(args.hf_token_env) or None
    repos_needed = _required_repos(args)
    need_online, online_reason = _should_go_online(repos_needed, args.update_check_days)

    if need_online and not hf_token:
        if not _has_pyannote_cache():
            die(
                f"Missing the Hugging Face token in ${args.hf_token_env} "
                f"and no pyannote models cached in {hf_hub_cache_dir()}. "
                f"Set the token once (see README) or run `huggingface-cli login` "
                f"so the gated pyannote pipelines can download."
            )
        warn(
            f"No ${args.hf_token_env} and HF check needed ({online_reason}); "
            f"running offline (HF_HUB_OFFLINE=1). To pick up model updates "
            f"in the future, set the token again."
        )
        os.environ["HF_HUB_OFFLINE"] = "1"
        need_online = False
    elif not need_online:
        # Quiet, audit-friendly: one log line so the user can see why this
        # session did not phone home.
        log(f"HF offline policy: {online_reason}; no outbound check this run.")
        os.environ["HF_HUB_OFFLINE"] = "1"
    args.output_json.parent.mkdir(parents=True, exist_ok=True)

    # Set up threading BEFORE heavy imports (BLAS/OpenMP read env vars at init).
    if args.device == "cpu":
        effective_threads = _setup_cpu_threading(args.cpu_threads)
    else:
        effective_threads = 0

    # torchcodec (pyannote, transitive) must find Homebrew FFmpeg *.dylib on macOS.
    from jarvis.runtime_env import apply_darwin_dyld_for_torchcodec

    apply_darwin_dyld_for_torchcodec()

    # Heavy imports after validating argv and setting env.
    import whisperx
    from whisperx.diarize import assign_word_speakers

    if args.device == "cpu":
        # torch (wav2vec2 alignment + pyannote diarization) uses its own pools.
        try:
            import torch
            torch.set_num_threads(effective_threads)
            torch.set_num_interop_threads(max(1, effective_threads // 2))
        except Exception:
            pass

    t0 = time.monotonic()
    log(f"audio={args.audio.name}  model={args.model}  device={args.device}"
        + (f"  cpu_threads={effective_threads}" if args.device == "cpu" else ""))

    # --- Load audio (resample to 16k mono) ---
    audio = whisperx.load_audio(str(args.audio))
    audio_duration_s = len(audio) / 16000
    log(f"audio_duration={audio_duration_s:.1f}s")

    # --- Whisper transcribe (batched VAD) ---
    t_w = time.monotonic()
    asr_used = f"whisper-{args.model}"
    tmp_asr = None
    diarized = None  # (segments, seconds) when the diarization ran alongside the ASR
    parallel = _parallel_ok(args)
    if args.asr in EXTERNAL_ASR and not args.asr_segments:
        # Not "<out>.<asr>.json": the bench keeps its saved copies under that name.
        asr_out = args.output_json.with_suffix(f".{args.asr}-segments.tmp.json")
        tmp_asr, diarized = _asr_and_diarize(
            parallel,
            start_asr=lambda: start_external_asr(args, asr_out),
            finish_asr=lambda proc: finish_external_asr(proc, args, asr_out),
            run_asr_serial=lambda: run_external_asr(args, asr_out),
            diarize=lambda: _diarize(args, audio, hf_token, repos_needed),
        )
        args.asr_segments = tmp_asr
    if args.asr_segments:
        asr_used = EXTERNAL_ASR[args.asr][1] if tmp_asr else args.asr_segments.name
        # Phase 2: another ASR (tools/asr_parakeet.py) wrote the text; keep
        # alignment and diarization, so each word still gets its speaker.
        transcribe_result = {"segments": json.loads(args.asr_segments.read_text()),
                             "language": args.lang}
        t_whisper = time.monotonic() - t_w  # Parakeet's time, when it ran here
        if tmp_asr:
            tmp_asr.unlink(missing_ok=True)
        log(f"ASR segments from {args.asr_segments.name}: {len(transcribe_result['segments'])}")
    else:
        load_kwargs: dict = {
            "device": args.device,
            "compute_type": args.compute_type,
            "language": args.lang,
        }
        if args.device == "cpu":
            # CT2 default is threads=4. On 16-32 core CPUs, bumping this
            # gives a 2-3× speedup with no tradeoffs.
            load_kwargs["threads"] = effective_threads

        hotwords = _budget_hotwords(args.hotwords)
        if hotwords:
            # `hotwords` is the purpose-built channel: faster-whisper injects it
            # before the decoder starts. Note that `initial_prompt` would land
            # AFTER it in the same prompt (faster_whisper.get_prompt) and each
            # gets max_length//2 - 1 tokens, so passing both at full size
            # overflows max_length and raises ValueError. Hotwords alone is both
            # the right channel for proper nouns and the only safe pairing.
            load_kwargs["asr_options"] = {"hotwords": hotwords}
            log(f"hotwords ({len(hotwords)} chars): {hotwords}")

        asr = whisperx.load_model(args.model, **load_kwargs)
        # Retry-on-OOM: on CUDA OOM, halve batch_size down to 2. This avoids
        # aborting the session due to VRAM held by other processes (browser, IDE, etc.).
        batch = args.batch_size
        transcribe_result = None
        while batch >= 2:
            try:
                transcribe_result = asr.transcribe(audio, batch_size=batch, language=args.lang)
                if batch != args.batch_size:
                    log(f"⚠️  batch_size dropped from {args.batch_size} to {batch} due to CUDA OOM "
                        f"(consider lowering the default in [diarize.whisperx].batch_size).")
                break
            except RuntimeError as e:
                msg = str(e).lower()
                if "out of memory" not in msg and "cuda failed" not in msg:
                    raise
                log(f"⚠️  CUDA OOM with batch_size={batch}, retrying with {batch // 2}...")
                # A CTranslate2 model that hit OOM fails every later call
                # ("invalid device ordinal"), so the retry needs a fresh one.
                del asr
                gc.collect()
                try:
                    import torch
                    torch.cuda.empty_cache()
                except Exception:
                    pass
                batch //= 2
                asr = whisperx.load_model(args.model, **load_kwargs)
        if transcribe_result is None:
            die(
                "Persistent CUDA OOM even with batch_size=2. Fixes:\n"
                "  1) Force CPU: `./jarvis-cli --diarize whisperx --cpu`\n"
                "  2) Use a lighter model in [diarize.whisperx].model = \"medium\"\n"
                "  3) Free VRAM (close browser/IDE/other models)\n"
                "  4) Change compute_type: in config [diarize.whisperx].compute_type = \"int8_float16\""
            )
        t_whisper = time.monotonic() - t_w
        log(f"transcribed in {t_whisper:.1f}s  ({len(transcribe_result['segments'])} raw segs, batch={batch})")
        del asr
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:
            pass

    # --- Word-level alignment (wav2vec2, or Qwen3-ForcedAligner) ---
    t_a = time.monotonic()
    if args.aligner == "qwen3":
        import align_qwen3
        aligned = align_qwen3.align(transcribe_result["segments"], audio, args.lang, args.device)
    else:
        align_model, align_meta = whisperx.load_align_model(
            language_code=args.lang, device=args.device,
        )
        aligned = whisperx.align(
            transcribe_result["segments"], align_model, align_meta, audio, args.device,
            return_char_alignments=False,
        )
        del align_model
    t_align = time.monotonic() - t_a
    n_words = sum(len(s.get("words", [])) for s in aligned["segments"])
    log(f"aligned in {t_align:.1f}s  ({n_words} words, {args.aligner})")

    # --- Diarization (already done if it ran alongside the ASR) ---
    diar_segments, t_diar = diarized or _diarize(args, audio, hf_token, repos_needed)

    # --- Word → speaker assignment ---
    final = assign_word_speakers(diar_segments, aligned)
    final_segments = final["segments"]

    # --- Build JSON payload ---
    out_segments: list[dict] = []
    speakers_seen: set[str] = set()
    for s in final_segments:
        words_out: list[dict] = []
        for w in s.get("words", []):
            sp = w.get("speaker")
            if sp:
                speakers_seen.add(sp)
            words_out.append({
                "word": (w.get("word") or "").strip(),
                "start": float(w.get("start", 0.0) or 0.0),
                "end": float(w.get("end", 0.0) or 0.0),
                "speaker": sp,
            })
        seg_speaker = s.get("speaker")
        if seg_speaker:
            speakers_seen.add(seg_speaker)
        out_segments.append({
            "start": float(s.get("start", 0.0)),
            "end": float(s.get("end", 0.0)),
            "text": (s.get("text") or "").strip(),
            "speaker": seg_speaker,
            "avg_logprob": _as_float_or_none(s.get("avg_logprob")),
            "words": words_out,
        })

    payload = {
        "audio_duration_s": round(audio_duration_s, 2),
        "timings": {
            "whisper": round(t_whisper, 2),
            "align": round(t_align, 2),
            "diarize": round(t_diar, 2),
            "total": round(time.monotonic() - t0, 2),
            "parallel": parallel,
        },
        "language": args.lang,
        "asr": asr_used,  # what wrote the text: whisper-<model>, parakeet-..., qwen3-...
        "speakers": sorted(speakers_seen),
        # Raw pyannote turns, overlap included: what the diarizer said before
        # words were attached. Lets the bench score the diarizer on its own.
        "diarization": [
            [round(float(r.start), 3), round(float(r.end), 3), str(r.speaker)]
            for r in diar_segments.itertuples()
        ],
        "n_words": n_words,
        "segments": out_segments,
    }

    args.output_json.write_text(
        json.dumps(payload, ensure_ascii=False, indent=None), encoding="utf-8",
    )
    log(f"wrote {args.output_json}")
    log(f"speakers={len(speakers_seen)}  segments={len(out_segments)}  words={n_words}")
    log(f"DONE total={payload['timings']['total']:.1f}s")


if __name__ == "__main__":
    main()
