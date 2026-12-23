"""Diarization backend based on WhisperX (subprocess in an isolated venv).

Unlike `PyannoteDiarizer`, this backend does NOT reuse the faster-whisper
segments already produced by Jarvis's live pipeline. It re-transcribes the
master WAV with WhisperX to obtain:

  1) Word-level timestamps via wav2vec2 forced alignment (sub-100ms accuracy).
  2) Pyannote diarization integrated into the same pipeline.
  3) Speaker assignment at the WORD level (not the segment level), which avoids
     the "winner takes all" of the standard pyannote backend in overlap or
     fast turn-taking cases.

The result is applied by replacing the segments with `speaker == speaker_role`
in the list passed to `diarize()`. Segments with `speaker == "you"` (mic) are
left untouched.

Subprocess design:
    WhisperX now lives in the same venv as Jarvis (torch unified in 2.8).
    We still run it as a subprocess to isolate the heavy model during the
    re-pass: Jarvis frees VRAM with `transcriber.unload()` BEFORE invoking
    it. This avoids CUDA OOM on mid-range GPUs (8-12 GB) when loading
    large-v3 + alignment + diar simultaneously.
    The contract is a stable JSON via `tools/run_whisperx.py`.

Errors:
    - If the subprocess fails, this backend **does NOT abort the session**: it
      logs the error and returns []. Jarvis already has the live pipeline
      outputs (md/txt/srt) written under pyannote/noop. WhisperX is an
      optional improvement, not a requirement.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .diarize import (
    DIARIZER_UNKNOWN_ID,
    Diarizer,
    SpeakerProfile,
    as_float_or_none,
    write_speakers_template,
)

if TYPE_CHECKING:
    from .config import PyannoteConfig, VoiceIdConfig, WhisperConfig, WhisperXConfig
    from .transcribe import TranscribedSegment


def _stream_label(audio_path: Path) -> str:
    """Stream name from a master WAV path: `session_X.mic.wav` -> `mic`.

    `Path.stem` only drops the last suffix, so `session_X.others` still
    carries the stream in it; the last dotted component is what we want.
    """
    return audio_path.stem.rsplit(".", 1)[-1] or audio_path.stem


def _timing_record(payload: dict) -> dict[str, float]:
    """Per-stage seconds plus realtime factor, for metrics.json.

    RTFx is audio seconds per wall-clock second (higher is faster), so a
    value under 1.0 means the re-pass took longer than the meeting lasted.
    """
    raw = payload.get("timings") or {}
    audio_s = float(payload.get("audio_duration_s") or 0.0)
    rec: dict[str, float] = {}
    for stage in ("whisper", "align", "diarize", "total"):
        rec[f"{stage}_s"] = float(raw.get(stage) or 0.0)
    rec["audio_duration_s"] = round(audio_s, 2)
    rec["n_words"] = float(payload.get("n_words") or 0)
    if rec["total_s"] > 0 and audio_s > 0:
        rec["rtfx"] = round(audio_s / rec["total_s"], 3)
    return rec


class WhisperXDiarizer(Diarizer):
    """WhisperX backend via subprocess to the isolated venv."""

    enabled = True

    def __init__(
        self,
        cfg: WhisperXConfig | None = None,
        whisper_cfg: WhisperConfig | None = None,
        pyannote_cfg: PyannoteConfig | None = None,
        voiceid_cfg: VoiceIdConfig | None = None,
    ) -> None:
        from .config import PyannoteConfig, WhisperConfig, WhisperXConfig

        self.cfg = cfg or WhisperXConfig()
        self.voiceid_cfg = voiceid_cfg  # None: no echo-group merging
        self.last_asr: str | None = None  # what wrote the text of the last run
        # Names for Qwen3-ASR's context (the people catalog). Whisper does not
        # get them: its hotwords prompt holds ~300 chars and extra names distract it.
        self.context_names: list[str] = []
        # We need to know which model / device to use; if cfg.whisperx.model
        # is "auto", fall back to the model configured for the live pipeline.
        self.whisper_cfg = whisper_cfg or WhisperConfig()
        # Reuse speaker hints from the pyannote block (same CLI flags:
        # --num-speakers / --min-speakers / --max-speakers).
        self.pyannote_cfg = pyannote_cfg or PyannoteConfig()

        # Per-stream re-pass wall clock, keyed by WAV stem ("mic"/"others"),
        # populated by run_on_wav(). Read by cli.py into metrics.json.
        # Without this the numbers only ever reached stderr and died with the
        # terminal window, so no session had a recorded realtime factor and
        # nobody could tell an ASR bottleneck from an alignment bottleneck.
        self.timings: dict[str, dict[str, float]] = {}

    # ----- Public API -----

    def diarize(
        self,
        audio_path: Path,
        segments: list[TranscribedSegment],
        speaker_role: str = "others",
    ) -> list[SpeakerProfile]:
        """Live flow: re-transcribe `audio_path` with WhisperX and merge with `segments`.

        Preserves the historical behavior: replaces in-place the segments with
        `speaker == speaker_role` with the fresh WhisperX ones, and keeps the
        rest (typically 'you' from the mic).
        """
        # Language of the segments corpus: the majority one.
        lang_counts = Counter(s.lang for s in segments if s.speaker == speaker_role and s.lang)
        if not lang_counts:
            print(
                f"⚠️  WhisperX: no segments with speaker='{speaker_role}' "
                f"to infer language; skip.",
                file=sys.stderr,
            )
            return []
        lang, _ = lang_counts.most_common(1)[0]

        result = self.run_on_wav(audio_path, speaker_role=speaker_role, lang=lang)
        if result is None:
            return []
        new_segments, profiles = result

        # Replace in-place the `speaker_role` segments with the new ones.
        # Keep everything else (typically 'you' from the mic).
        segments[:] = [s for s in segments if s.speaker != speaker_role] + new_segments
        segments.sort(key=lambda s: s.start)

        # Write the `speakers.toml` template so the user can name the
        # SPEAKER_XX entries. PyannoteDiarizer did this long ago; the WhisperX
        # backend had fallen behind (the CLI was lying: it announced
        # "template created" but the file wasn't being written).
        session_dir = audio_path.parent
        session_id = audio_path.stem.split(".")[0]  # session_YYYYMMDD_HHMMSS
        write_speakers_template(session_dir, session_id, profiles)

        return profiles

    def run_on_wav(
        self,
        audio_path: Path,
        speaker_role: str,
        lang: str,
        num_speakers_override: int | None = None,
    ) -> tuple[list[TranscribedSegment], list[SpeakerProfile]] | None:
        """Run WhisperX on a WAV and return fresh segments + profiles.

        Unlike `diarize()`, this does NOT merge with previous segments. Intended
        for full-session reprocessing (see `jarvis.reprocess`) where we want to
        regenerate everything from scratch.

        Args:
            audio_path: WAV to process (mono 16 kHz ideal).
            speaker_role: role the returned segments will carry ("you" |
                "others"). Only affects the `.speaker` field; the
                `.speaker_id` comes from pyannote as SPEAKER_XX.
            lang: forced language code (en/es/...). Required because this
                method does not infer it from a prior corpus.
            num_speakers_override: if provided, forces that exact N and
                ignores the min/max hints from the config. Useful for
                `mic.wav` where we know there is only 1 speaker.

        Returns:
            `(segments, profiles)` on success, `None` if the subprocess
            fails (logs to stderr and leaves the decision to continue to
            the caller).
        """
        if not audio_path.exists() or audio_path.stat().st_size <= 44:
            print(
                f"⚠️  WhisperX: empty or missing WAV ({audio_path}); skip.",
                file=sys.stderr,
            )
            return None

        payload = self._run_subprocess(
            audio_path=audio_path,
            lang=lang,
            num_speakers_override=num_speakers_override,
        )
        if payload is None:
            return None

        self._log_timings(payload, audio_path)
        self.timings[_stream_label(audio_path)] = _timing_record(payload)
        new_segments = self._segments_from_payload(payload, speaker_role)
        if speaker_role == "others" and self.voiceid_cfg is not None:
            try:
                from .voiceid import merge_echo_groups

                merged = merge_echo_groups(new_segments, audio_path, self.voiceid_cfg)
                if merged:
                    print("🔗 small speaker groups joined to the voice they match: "
                          + ", ".join(f"{a} → {b}" for a, b in sorted(merged.items())), file=sys.stderr)
            except Exception as e:  # never lose the transcript over it
                print(f"⚠️  echo-group merge skipped: {e}", file=sys.stderr)
        profiles = self._build_profiles(new_segments, speaker_role)
        return new_segments, profiles

    # ----- Internals -----

    def _run_subprocess(
        self,
        audio_path: Path,
        lang: str,
        num_speakers_override: int | None = None,
    ) -> dict | None:
        """Launch `tools/run_whisperx.py` and return the parsed payload.

        Encapsulates resolution of python/runner, device/compute_type,
        speaker hints, stderr handling and error reporting. Shared between
        the live flow (`diarize()`) and the reprocessing flow (`run_on_wav()`).
        """
        python_bin = self._resolve_python_bin()
        runner = self._resolve_runner_script()
        if python_bin is None:
            print(
                "⚠️  WhisperX: no Python with `whisperx` installed was found.\n"
                f"   sys.executable: {sys.executable}\n"
                "   Check one of these:\n"
                "     a) Start Jarvis with `./jarvis-cli ...` (the wrapper picks the right interpreter)\n"
                "        or, equivalently, `.venv/bin/python -m jarvis ...`\n"
                "     b) Reinstall deps: `./scripts/setup.sh --recreate`\n"
                "     c) If you use a custom venv, export: JARVIS_WHISPERX_PYTHON=/path/to/python\n"
                "Skipping WhisperX, live transcription preserved.",
                file=sys.stderr,
            )
            return None
        if runner is None:
            print(
                "⚠️  WhisperX: runner script `tools/run_whisperx.py` not found. "
                "Reinstall with:\n    ./scripts/setup.sh --recreate\n"
                "Skipping WhisperX, live transcription preserved.",
                file=sys.stderr,
            )
            return None

        # Resolve effective model / device / compute_type.
        model = self.cfg.model if self.cfg.model not in ("auto", "") else self.whisper_cfg.model_size
        device = self.cfg.device if self.cfg.device != "auto" else _resolve_device(self.whisper_cfg)
        if device not in ("cpu", "cuda"):
            # WhisperX (faster-whisper) does NOT support mps; degrade to cpu.
            print(
                f"⚠️  WhisperX: device '{device}' not supported (faster-whisper "
                f"only cpu/cuda); using cpu.",
                file=sys.stderr,
            )
            device = "cpu"
        compute_type = (
            self.cfg.compute_type if self.cfg.compute_type != "auto"
            else ("float16" if device == "cuda" else "int8")
        )

        # Resolve speaker hints: override > pyannote_cfg.
        if num_speakers_override is not None:
            num_sp: int | None = num_speakers_override
            min_sp: int | None = None
            max_sp: int | None = None
        else:
            num_sp, min_sp, max_sp = self._speaker_hints()

        out_json = Path(tempfile.gettempdir()) / f"jarvis-whisperx-{os.getpid()}.json"
        cmd = [
            str(python_bin), str(runner),
            "--audio", str(audio_path),
            "--output-json", str(out_json),
            "--model", model,
            "--lang", lang,
            "--device", device,
            "--compute-type", compute_type,
            "--batch-size", str(self.cfg.batch_size),
            "--hf-token-env", self.cfg.hf_token_env,
        ]
        # Proper nouns / domain terms as a decoder-level bias.
        #
        # This is the channel that finally matters for them: with
        # `--diarize whisperx` the live pass's `initial_prompt` is thrown
        # away (`cli.py` replaces the segments), so before this the list
        # never reached the transcript at all. faster-whisper's `hotwords`
        # is the purpose-built mechanism for it, and dedicated contextual
        # biasing cuts the word error rate on the listed terms by up to ~88%
        # relative. Kept short on purpose: irrelevant entries are distractors.
        hotwords = [n.strip() for n in (self.whisper_cfg.proper_nouns or []) if n.strip()]
        if self.cfg.asr == "qwen3":
            hotwords += [n for n in self.context_names if n not in hotwords]
        if hotwords:
            cmd += ["--hotwords", ",".join(hotwords)]
        # Propagate cpu_threads when WhisperX runs on CPU. We use the value
        # from the whisper block (shared); the user set it via CLI or config.
        if device == "cpu":
            cmd += ["--cpu-threads", str(self.whisper_cfg.cpu_threads or 0)]
        if num_sp:
            cmd += ["--num-speakers", str(num_sp)]
        if min_sp:
            cmd += ["--min-speakers", str(min_sp)]
        if max_sp:
            cmd += ["--max-speakers", str(max_sp)]
        if self.cfg.diar_model:
            cmd += ["--diar-model", self.cfg.diar_model]
        # Privacy / quota knob: how often the runner is allowed to actually
        # hit Hugging Face to check for new model versions. Within this
        # window, pyannote loads from `~/.cache/huggingface/` and makes zero
        # outbound HTTP. Default 30 days (set in WhisperXConfig).
        cmd += ["--update-check-days", str(self.cfg.update_check_days)]
        if self.cfg.asr in ("parakeet", "qwen3"):
            cmd += ["--asr", self.cfg.asr, "--asr-python", self._asr_python()]

        print(
            f"🔁 WhisperX: running re-pass ({model if self.cfg.asr == 'whisper' else self.cfg.asr}, "
            f"{device}, {compute_type}) "
            f"on {audio_path.name} ...",
            file=sys.stderr,
        )

        # Pass HF_TOKEN to the subprocess: it reads it from the parent's environ.
        env = os.environ.copy()
        if sys.platform == "darwin":
            from .runtime_env import merge_darwin_dyld_for_subprocess

            env = merge_darwin_dyld_for_subprocess(env)
        try:
            result = subprocess.run(
                cmd, env=env, timeout=self.cfg.timeout_s,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            print(
                f"⚠️  WhisperX: subprocess exceeded the timeout of {self.cfg.timeout_s}s; skip.",
                file=sys.stderr,
            )
            return None
        except FileNotFoundError as e:
            print(f"⚠️  WhisperX: could not launch the subprocess: {e}", file=sys.stderr)
            return None

        # Forward the runner's stderr so the user sees the `[whisperx-runner] ...` logs.
        stderr_text = result.stderr.decode(errors="replace")
        if stderr_text.strip():
            print(stderr_text, end="", file=sys.stderr)

        if result.returncode != 0:
            hint = self._error_hint(stderr_text, device)
            print(
                f"⚠️  WhisperX: subprocess exit={result.returncode}; skip "
                f"(live transcription preserved).{hint}",
                file=sys.stderr,
            )
            return None

        if not out_json.exists():
            print(
                f"⚠️  WhisperX: subprocess finished OK but did not write {out_json}; skip.",
                file=sys.stderr,
            )
            return None

        try:
            payload = json.loads(out_json.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"⚠️  WhisperX: invalid JSON ({e}); skip.", file=sys.stderr)
            return None
        finally:
            try:
                out_json.unlink()
            except OSError:
                pass
        self.last_asr = payload.get("asr") or self.last_asr

        return payload

    @staticmethod
    def _log_timings(payload: dict, audio_path: Path) -> None:
        """Print the `whisper/align/diarize` re-pass summary to stderr."""
        timings = payload.get("timings", {})
        print(
            f"✓ WhisperX ({audio_path.name}): "
            f"{payload.get('audio_duration_s', 0):.1f}s audio in "
            f"{timings.get('total', 0):.1f}s "
            f"({payload.get('asr', 'whisper')}={timings.get('whisper', 0):.1f}s "
            f"align={timings.get('align', 0):.1f}s "
            f"diarize={timings.get('diarize', 0):.1f}s).",
            file=sys.stderr,
        )

    def _asr_python(self) -> str:
        """A separate qwen3/parakeet venv's python, or "": the runner then uses
        its own python if the model is installed there (qwen3 is), else Whisper."""
        name = self.cfg.asr
        for c in (self.cfg.asr_python, os.environ.get("JARVIS_ASR_PYTHON", ""),
                  f"/opt/{name}-venv/bin/python",
                  str(Path.home() / f".local/share/jarvis/{name}-venv/bin/python")):
            if c and Path(c).expanduser().exists():
                return str(Path(c).expanduser())
        return ""

    def _resolve_python_bin(self) -> Path | None:
        """Resolve which Python interpreter to use for the subprocess.

        Priority:
            1. $JARVIS_WHISPERX_PYTHON (env override).
            2. cfg.python_bin if set (legacy: users with an isolated
               .venv-whisperx).
            3. sys.executable IF it has whisperx importable (ideal case:
               the user started Jarvis with .venv/bin/python directly).
            4. The repo's .venv/bin/python if it exists AND has whisperx.
               (typical case: the user started Jarvis with `python -m jarvis`
               using the system python, which does NOT have whisperx.)
            5. None (no python with whisperx was found).
        """
        env_override = os.environ.get("JARVIS_WHISPERX_PYTHON")
        if env_override:
            p = Path(env_override)
            if p.exists() and os.access(p, os.X_OK):
                return p
        if self.cfg.python_bin:
            candidates = [
                Path(self.cfg.python_bin),
                Path(__file__).resolve().parent.parent / self.cfg.python_bin,
            ]
            for c in candidates:
                if c.exists() and os.access(c, os.X_OK):
                    return c

        repo_root = Path(__file__).resolve().parent.parent
        candidates_with_check = [
            Path(sys.executable),
            repo_root / ".venv" / "bin" / "python",
            repo_root / ".venv" / "Scripts" / "python.exe",  # Windows/WSL edge case
        ]
        for c in candidates_with_check:
            if not (c.exists() and os.access(c, os.X_OK)):
                continue
            if self._has_whisperx(c):
                return c

        return None

    @staticmethod
    def _has_whisperx(python_bin: Path) -> bool:
        """Does this interpreter have `whisperx` importable? Short subprocess (~200ms)."""
        try:
            r = subprocess.run(
                [str(python_bin), "-c", "import whisperx"],
                capture_output=True, timeout=10, check=False,
            )
            return r.returncode == 0
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return False

    def _resolve_runner_script(self) -> Path | None:
        candidates = [
            Path(self.cfg.runner_script),
            Path(__file__).resolve().parent.parent / self.cfg.runner_script,
        ]
        for c in candidates:
            if c.exists():
                return c
        return None

    @staticmethod
    def _error_hint(stderr_text: str, device: str) -> str:
        """Build an actionable hint based on the subprocess stderr."""
        low = stderr_text.lower()
        if "out of memory" in low or "cuda failed" in low:
            return (
                "\n   → Likely cause: insufficient GPU VRAM.\n"
                "     Fixes (in order of friction):\n"
                "       • CPU: relaunch with `--cpu` (Jarvis propagates it to WhisperX).\n"
                "       • Lower batch: [diarize.whisperx] batch_size = 4 (or 2).\n"
                "       • Lighter model: [diarize.whisperx] model = \"medium\".\n"
                "       • Free VRAM (close browser/IDE/other models)."
            )
        if "hf_token" in low or "gated" in low or "401" in low or "huggingface" in low:
            return (
                "\n   → Likely cause: missing/invalid Hugging Face token.\n"
                "     Check `echo $HF_TOKEN` and acceptance of terms at:\n"
                "       https://hf.co/pyannote/speaker-diarization-community-1\n"
                "       https://hf.co/pyannote/embedding"
            )
        if "no module" in low or "modulenotfound" in low:
            return (
                "\n   → Likely cause: incomplete venv (whisperx or another dep is missing).\n"
                "     Reinstall with:\n"
                "       ./scripts/setup.sh --recreate"
            )
        if "timeout" in low or "timed out" in low:
            return (
                "\n   → Likely cause: timeout downloading the model (first run).\n"
                "     Retry the session; the cache stays in ~/.cache/huggingface/."
            )
        return f"\n   → Device used: {device}. Check the `[whisperx-runner]` logs above for the specific error."

    def _speaker_hints(self) -> tuple[int | None, int | None, int | None]:
        """Reuse the num/min/max_speakers hints from the pyannote block.

        WhisperX does not expose its own hints in the config (whatever the
        user passed via CLI is already in `cfg.diarize.pyannote.*`). This
        avoids duplicating flags between backends.
        """
        p = self.pyannote_cfg
        return (p.num_speakers, p.min_speakers, p.max_speakers)

    # Stable label for segments where pyannote could not assign a speaker
    # (very short overlaps, borderline audio, etc.). Re-exports the shared
    # constant from `diarize` so the rest of this module reads naturally
    # (`cls.UNKNOWN_SPEAKER_ID`) while consumers across the codebase
    # depend on a single source of truth (`DIARIZER_UNKNOWN_ID`).
    UNKNOWN_SPEAKER_ID = DIARIZER_UNKNOWN_ID

    @classmethod
    def _segments_from_payload(
        cls,
        payload: dict,
        speaker_role: str,
    ) -> list[TranscribedSegment]:
        """Convert WhisperX segments+words+speakers to TranscribedSegments.

        Re-segments on speaker change within the same WhisperX turn: if a
        sentence has words assigned to 2 distinct speakers, emit 2 separate
        TranscribedSegments (one per speaker). This preserves the word-level
        advantage of the WhisperX backend.

        Words/segments without `speaker` (rare case: pyannote could not
        assign one) receive `SPEAKER_UNKNOWN` so the display name is not
        polluted with the generic `others` role. The user can ignore that
        entry or rename it in `speakers.toml`.
        """
        from datetime import datetime

        from .transcribe import TranscribedSegment

        lang = payload.get("language", "en")
        now_ts = datetime.now().strftime("%H:%M:%S")
        out: list[TranscribedSegment] = []
        for seg in payload.get("segments", []):
            # Decoder confidence for THIS Whisper turn. When the turn holds
            # words from two speakers we emit one TranscribedSegment per
            # speaker run, and each inherits the parent value: the decoder
            # scored the turn as a whole, so there is nothing finer to
            # average. (WhisperX's own aligner aggregates the same way,
            # with `"first"`.) `no_speech_prob` is None throughout because
            # WhisperX never computes it — see TranscribedSegment.
            seg_logprob = as_float_or_none(seg.get("avg_logprob"))
            words = seg.get("words") or []
            if not words:
                # No alignment for this seg: emit just one with the segment's
                # speaker (may be SPEAKER_UNKNOWN if pyannote did not assign).
                txt = (seg.get("text") or "").strip()
                if not txt:
                    continue
                out.append(TranscribedSegment(
                    speaker=speaker_role,
                    start=float(seg.get("start", 0.0)),
                    end=float(seg.get("end", 0.0)),
                    text=txt,
                    lang=lang,
                    timestamp=now_ts,
                    no_speech_prob=None,
                    avg_logprob=seg_logprob,
                    speaker_id=seg.get("speaker") or cls.UNKNOWN_SPEAKER_ID,
                ))
                continue
            # Group consecutive words from the same speaker into a sub-segment.
            # Words without an assigned speaker become SPEAKER_UNKNOWN so they
            # do NOT mix with words that do have a speaker (we split them into
            # distinct turns, the same as with any other transition).
            cur_sp: str | None = None
            cur_words: list[dict] = []
            cur_start: float | None = None
            cur_end: float | None = None
            for w in words:
                txt = (w.get("word") or "").strip()
                if not txt:
                    continue
                sp = w.get("speaker") or cls.UNKNOWN_SPEAKER_ID
                ws = float(w.get("start", cur_end or 0.0) or 0.0)
                we = float(w.get("end", ws) or ws)
                if cur_sp is None:
                    cur_sp = sp
                    cur_start = ws
                if sp != cur_sp:
                    out.append(TranscribedSegment(
                        speaker=speaker_role,
                        start=cur_start or 0.0,
                        end=cur_end or (cur_start or 0.0),
                        text=" ".join(cw["word"] for cw in cur_words),
                        lang=lang,
                        timestamp=now_ts,
                        no_speech_prob=None,
                        avg_logprob=seg_logprob,
                        speaker_id=cur_sp,
                        words=cur_words,
                    ))
                    cur_sp = sp
                    cur_words = []
                    cur_start = ws
                cur_words.append({"word": txt, "start": ws, "end": we})
                cur_end = we
            if cur_words:
                out.append(TranscribedSegment(
                    speaker=speaker_role,
                    start=cur_start or 0.0,
                    end=cur_end or (cur_start or 0.0),
                    text=" ".join(cw["word"] for cw in cur_words),
                    lang=lang,
                    timestamp=now_ts,
                    no_speech_prob=None,
                    avg_logprob=seg_logprob,
                    speaker_id=cur_sp,
                    words=cur_words,
                ))
        return out

    @staticmethod
    def _build_profiles(
        segments: list[TranscribedSegment],
        speaker_role: str,
    ) -> list[SpeakerProfile]:
        by_id: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"segs": 0, "words": 0, "talk_s": 0.0}
        )
        for seg in segments:
            if not seg.speaker_id:
                continue
            entry = by_id[seg.speaker_id]
            entry["segs"] += 1
            entry["words"] += len(seg.text.split())
            entry["talk_s"] += max(0.0, seg.end - seg.start)

        profiles = [
            SpeakerProfile(
                id=sp_id,
                role=speaker_role,
                name=None,
                n_segments=stats["segs"],
                talk_time_s=stats["talk_s"],
                word_count=stats["words"],
            )
            for sp_id, stats in by_id.items()
        ]
        profiles.sort(key=lambda p: -p.talk_time_s)
        return profiles


def _resolve_device(whisper_cfg: WhisperConfig) -> str:
    """Replicate `config.resolve_device`'s logic without a circular import."""
    if whisper_cfg.device != "auto":
        return whisper_cfg.device
    try:
        import ctranslate2  # type: ignore

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda"
    except Exception:
        pass
    return "cpu"
