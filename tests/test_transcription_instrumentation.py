"""Instrumentation tests: the quality signals the WhisperX path used to fake.

Under `--mode single --diarize whisperx` every number in
`session_*.metrics.json` used to be a structural zero, and they looked like
measurements. These cover the four fixes that make them real:

  - `avg_logprob` propagates from the WhisperX payload into
    `TranscribedSegment`, including when one turn is split across speakers.
  - "not measured" stays distinguishable from 0.0 (which means "measured,
    fully confident") — `None` survives the payload, the dataclass, the
    JSON round-trip and the histogram.
  - the WhisperX re-pass wall clock and realtime factor are recorded.
  - a stream the chunker never measured gets its levels scanned off the WAV.

No GPU, no audio device, no network: everything below is synthetic.
"""
from __future__ import annotations

import json
import subprocess
import sys
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from jarvis.capture import measure_wav_levels
from jarvis.config import AudioConfig, WhisperConfig, WhisperXConfig
from jarvis.diarize import as_float_or_none
from jarvis.diarize_whisperx import (
    WhisperXDiarizer,
    _stream_label,
    _timing_record,
)
from jarvis.storage import is_low_confidence, write_metrics
from jarvis.transcribe import TranscribedSegment

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from run_whisperx import _budget_hotwords  # noqa: E402


def _word(text: str, speaker: str | None) -> dict:
    return {"word": text, "start": 0.0, "end": 0.0, "speaker": speaker}


# ---------------------------------------------------------------------------
# avg_logprob: payload -> TranscribedSegment
# ---------------------------------------------------------------------------


class TestSegmentsFromPayload:
    def test_single_speaker_turn_carries_logprob(self):
        payload = {
            "language": "en",
            "segments": [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "text": " hello world",
                    "speaker": "SPEAKER_00",
                    "avg_logprob": -0.42,
                    "words": [_word("hello", "SPEAKER_00"), _word("world", "SPEAKER_00")],
                }
            ],
        }
        segs = WhisperXDiarizer._segments_from_payload(payload, "others")
        assert len(segs) == 1
        assert segs[0].avg_logprob == pytest.approx(-0.42)

    def test_split_turn_inherits_parent_logprob_on_every_subsegment(self):
        """One Whisper turn decoded once, split into 2 speaker runs.

        The decoder scored the turn as a whole, so there is nothing finer to
        average — every sub-segment must inherit the parent value rather
        than inventing per-subsegment numbers.
        """
        payload = {
            "language": "en",
            "segments": [
                {
                    "start": 0.0,
                    "end": 2.0,
                    "text": " hello yes",
                    "speaker": "SPEAKER_00",
                    "avg_logprob": -1.75,
                    "words": [
                        _word("hello", "SPEAKER_00"),
                        _word("yes", "SPEAKER_01"),
                    ],
                }
            ],
        }
        segs = WhisperXDiarizer._segments_from_payload(payload, "others")
        assert [s.speaker_id for s in segs] == ["SPEAKER_00", "SPEAKER_01"]
        assert all(s.avg_logprob == pytest.approx(-1.75) for s in segs)

    def test_split_turn_keeps_each_runs_words_and_timings(self):
        """Word data used to be dropped here; each speaker run keeps its own."""
        payload = {
            "language": "en",
            "segments": [
                {
                    "start": 0.0,
                    "end": 2.0,
                    "text": " hello there yes",
                    "speaker": "SPEAKER_00",
                    "words": [
                        {"word": "hello", "start": 0.1, "end": 0.4, "speaker": "SPEAKER_00"},
                        {"word": "there", "start": 0.5, "end": 0.9, "speaker": "SPEAKER_00"},
                        {"word": "yes", "start": 1.2, "end": 1.5, "speaker": "SPEAKER_01"},
                    ],
                }
            ],
        }
        segs = WhisperXDiarizer._segments_from_payload(payload, "others")
        assert [s.words for s in segs] == [
            [{"word": "hello", "start": 0.1, "end": 0.4},
             {"word": "there", "start": 0.5, "end": 0.9}],
            [{"word": "yes", "start": 1.2, "end": 1.5}],
        ]
        assert [s.text for s in segs] == ["hello there", "yes"]
        assert (segs[0].start, segs[0].end) == (0.1, 0.9)

    def test_unaligned_segment_still_carries_logprob(self):
        """No words => single segment; the confidence is still ours to keep."""
        payload = {
            "language": "en",
            "segments": [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "text": " no alignment",
                    "speaker": "SPEAKER_02",
                    "avg_logprob": -0.9,
                    "words": [],
                }
            ],
        }
        segs = WhisperXDiarizer._segments_from_payload(payload, "others")
        assert len(segs) == 1
        assert segs[0].avg_logprob == pytest.approx(-0.9)

    def test_missing_logprob_stays_none_not_zero(self):
        payload = {
            "language": "en",
            "segments": [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "text": " hi",
                    "speaker": "SPEAKER_00",
                    "words": [_word("hi", "SPEAKER_00")],
                }
            ],
        }
        segs = WhisperXDiarizer._segments_from_payload(payload, "others")
        assert segs[0].avg_logprob is None

    def test_no_speech_prob_is_never_reported_by_whisperx(self):
        """WhisperX never computes it, so writing 0.0 would be a claim."""
        payload = {
            "language": "en",
            "segments": [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "text": " hi",
                    "speaker": "SPEAKER_00",
                    "avg_logprob": -0.3,
                    "words": [_word("hi", "SPEAKER_00")],
                }
            ],
        }
        segs = WhisperXDiarizer._segments_from_payload(payload, "others")
        assert segs[0].no_speech_prob is None


class TestAsFloatOrNone:
    @pytest.mark.parametrize(
        "value, expected",
        [
            (None, None),
            (-1.5, -1.5),
            (0, 0.0),
            (np.float32(-2.25), -2.25),
            ("not a number", None),
            ([], None),
        ],
    )
    def test_coercion(self, value, expected):
        assert as_float_or_none(value) == expected


# ---------------------------------------------------------------------------
# re-pass timings
# ---------------------------------------------------------------------------


class TestTimingRecord:
    def test_stream_label_from_master_path(self):
        assert _stream_label(Path("s1.mic.wav")) == "mic"
        assert _stream_label(Path("s1.others.wav")) == "others"
        assert _stream_label(Path("plain.wav")) == "plain"

    def test_timings_and_rtfx_recorded(self):
        rec = _timing_record(
            {
                "audio_duration_s": 3600.0,
                "n_words": 9000,
                "timings": {
                    "whisper": 1800.0,
                    "align": 600.0,
                    "diarize": 300.0,
                    "total": 2700.0,
                },
            }
        )
        assert rec["whisper_s"] == 1800.0
        assert rec["total_s"] == 2700.0
        assert rec["rtfx"] == pytest.approx(1.333, abs=1e-3)

    def test_rtfx_absent_when_timing_missing(self):
        """Never divide by zero and never invent a realtime factor."""
        rec = _timing_record({"audio_duration_s": 100.0, "timings": {}})
        assert "rtfx" not in rec
        assert rec["total_s"] == 0.0


# ---------------------------------------------------------------------------
# WAV level scan (the --mode single fallback)
# ---------------------------------------------------------------------------


def _write_wav(path: Path, samples: np.ndarray, truncate_bytes: int = 0) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(samples.astype("<i2").tobytes())
    if truncate_bytes:
        raw = path.read_bytes()
        path.write_bytes(raw[:-truncate_bytes])


class TestMeasureWavLevels:
    def test_loud_and_quiet_streams_differ(self, tmp_path):
        cfg = AudioConfig()
        frame = int(cfg.sample_rate * cfg.frame_ms / 1000)
        quiet = tmp_path / "q.wav"
        loud = tmp_path / "l.wav"
        _write_wav(quiet, np.zeros(frame * 20, dtype=np.int16))
        _write_wav(loud, np.full(frame * 20, 8000, dtype=np.int16))

        qs = measure_wav_levels(quiet, cfg)
        ls = measure_wav_levels(loud, cfg)
        assert qs is not None and ls is not None
        assert qs["peak_rms"] == 0.0
        assert qs["silence_ratio"] == 1.0
        assert ls["peak_rms"] == pytest.approx(8000.0, abs=1.0)
        assert ls["silence_ratio"] == 0.0

    def test_clean_signal_reports_no_clipping(self, tmp_path):
        cfg = AudioConfig()
        p = tmp_path / "clean.wav"
        _write_wav(p, np.full(20000, 8000, dtype=np.int16))
        st = measure_wav_levels(p, cfg)
        assert st is not None
        assert st["samples_at_full_scale"] == 0
        assert st["clipped_pct"] == 0.0
        assert st["clip_runs"] == 0
        assert st["longest_clip_ms"] == 0.0
        assert st["p99_9"] == pytest.approx(8000, abs=64)

    def test_transient_click_is_distinguishable_from_saturation(self, tmp_path):
        """The reason peak_rms alone was misleading.

        Both signals reach 32767, but one is three isolated samples and the
        other is a held plateau. Only the run length tells them apart, and
        reading the peak produced a false "the mic is clipping" alarm.
        """
        cfg = AudioConfig()
        click = tmp_path / "click.wav"
        held = tmp_path / "held.wav"
        quiet = np.zeros(20000, dtype=np.int16)

        a = quiet.copy()
        a[1000:1003] = 32767
        _write_wav(click, a)

        b = quiet.copy()
        b[1000:5000] = 32767
        _write_wav(held, b)

        c = measure_wav_levels(click, cfg)
        h = measure_wav_levels(held, cfg)
        assert c is not None and h is not None
        # Same peak, wildly different meaning.
        assert c["peak_rms"] == h["peak_rms"] == 32767.0
        assert c["samples_at_full_scale"] == 3
        assert c["clip_runs"] == 1
        assert c["longest_clip_ms"] < 1.0
        assert h["samples_at_full_scale"] == 4000
        assert h["longest_clip_ms"] > 200.0

    def test_isolated_click_in_quiet_stream_shows_in_p99_9(self, tmp_path):
        """The real session case: peak at full scale, p99.9 near silence.

        Reporting only the peak would read as heavy clipping.
        """
        cfg = AudioConfig()
        p = tmp_path / "sparse.wav"
        a = np.zeros(20000, dtype=np.int16)
        a[100:103] = 32767
        _write_wav(p, a)
        st = measure_wav_levels(p, cfg)
        assert st is not None
        assert st["peak_rms"] == 32767.0
        assert st["p99_9"] < 500
        assert st["clipped_pct"] < 0.05

    def test_truncated_trailing_frame_does_not_raise(self, tmp_path):
        """A recording killed mid-write leaves an odd byte count."""
        cfg = AudioConfig()
        p = tmp_path / "trunc.wav"
        _write_wav(p, np.full(4000, 1000, dtype=np.int16), truncate_bytes=1)
        assert measure_wav_levels(p, cfg) is not None

    def test_missing_or_non_pcm_wav_returns_none(self, tmp_path):
        cfg = AudioConfig()
        assert measure_wav_levels(tmp_path / "nope.wav", cfg) is None
        empty = tmp_path / "empty.wav"
        _write_wav(empty, np.array([], dtype=np.int16))
        assert measure_wav_levels(empty, cfg) is None


# ---------------------------------------------------------------------------
# metrics.json shape
# ---------------------------------------------------------------------------


def _seg(**kw) -> TranscribedSegment:
    base = dict(
        speaker="others",
        start=0.0,
        end=1.0,
        text="hello",
        lang="en",
        timestamp="00:00:00",
        no_speech_prob=None,
        avg_logprob=None,
    )
    base.update(kw)
    return TranscribedSegment(**base)


class TestWriteMetrics:
    def _write(self, tmp_path, segments, **kw) -> dict:
        out = tmp_path / "m.json"
        write_metrics(
            path=out,
            segments=segments,
            capture_metrics=kw.pop("capture_metrics", {"others": _zero_cap()}),
            transcriber_metrics={},
            session_id="s1",
            duration_s=10.0,
            **kw,
        )
        return json.loads(out.read_text())

    def test_histogram_is_null_when_nothing_measured(self, tmp_path):
        """The exact failure this fixes: asserting 100% confidence."""
        data = self._write(tmp_path, [_seg(), _seg()])
        assert data["whisper"]["avg_logprob_histogram"] is None
        assert data["whisper"]["no_speech_prob_histogram"] is None
        assert data["whisper"]["segments_with_avg_logprob"] == 0

    def test_histogram_counts_only_measured_segments(self, tmp_path):
        segs = [_seg(avg_logprob=-0.4), _seg(avg_logprob=None), _seg(avg_logprob=-1.4)]
        data = self._write(tmp_path, segs)
        hist = data["whisper"]["avg_logprob_histogram"]
        assert hist is not None
        assert data["whisper"]["segments_with_avg_logprob"] == 2
        assert sum(hist.values()) == 2
        assert data["whisper"]["low_confidence_count"] == 1

    def test_unmeasured_streams_are_scanned_not_left_at_zero(self, tmp_path):
        cfg = AudioConfig()
        wav = tmp_path / "s1.others.wav"
        _write_wav(wav, np.full(16000, 6000, dtype=np.int16))
        data = self._write(
            tmp_path,
            [_seg()],
            master_wavs={"others": wav},
            audio_cfg=cfg,
        )
        assert data["audio"]["others"]["source"] == "wav_scan"
        assert data["audio"]["others"]["peak_rms"] == pytest.approx(6000.0, abs=1.0)
        assert data["vad"]["others"]["source"] == "wav_scan"

    def test_unavailable_wav_does_not_abort_metrics_write(self, tmp_path):
        data = self._write(
            tmp_path,
            [_seg()],
            capture_metrics={},
            master_wavs={"others": tmp_path / "missing.wav"},
            audio_cfg=AudioConfig(),
        )
        assert data["vad"]["others"]["source"] == "unavailable"
        assert data["audio"]["others"]["source"] == "unavailable"
        assert data["audio"]["others"]["peak_rms"] is None

    def test_clipping_stats_appear_only_for_wav_scans(self, tmp_path):
        """The live chunker has no per-sample view, so it must not claim
        `clipped_pct: 0.0` — that would read as a clean measurement."""
        data = self._write(
            tmp_path, [_seg()], capture_metrics={"others": {**_zero_cap()}}
        )
        assert data["audio"]["others"]["source"] == "vad"
        assert "clipped_pct" not in data["audio"]["others"]
        assert "p99_9" in data["audio"]["others"]

    def test_wav_scan_reports_clipping_stats(self, tmp_path):
        cfg = AudioConfig()
        wav = tmp_path / "s1.others.wav"
        a = np.zeros(20000, dtype=np.int16)
        a[100:140] = 32767
        _write_wav(wav, a)
        data = self._write(
            tmp_path, [_seg()], master_wavs={"others": wav}, audio_cfg=cfg
        )
        audio = data["audio"]["others"]
        assert audio["clipped_pct"] > 0
        assert audio["clip_runs"] == 1
        assert audio["longest_clip_ms"] > 2.0

    def test_repass_block_absent_without_timings(self, tmp_path):
        assert "repass" not in self._write(tmp_path, [_seg()])

    def test_repass_block_records_streams(self, tmp_path):
        data = self._write(
            tmp_path,
            [_seg()],
            whisperx_timings={"others": {"total_s": 5.0, "rtfx": 2.0}},
        )
        assert data["repass"]["backend"] == "whisperx"
        assert data["repass"]["streams"]["others"]["rtfx"] == 2.0


class TestLowConfidence:
    def test_none_is_not_low_confidence(self):
        """Absence of a measurement is not evidence of a bad decode."""
        assert is_low_confidence(_seg(avg_logprob=None)) is False

    def test_below_threshold_flags(self):
        assert is_low_confidence(_seg(avg_logprob=-1.2)) is True

    def test_healthy_segment_does_not_flag(self):
        assert is_low_confidence(_seg(avg_logprob=-0.1)) is False


def _zero_cap() -> dict:
    """What DualCapture.metrics() returns when the chunker never ran."""
    return {
        "frames_total": 0,
        "frames_silent": 0,
        "silence_ratio": 0.0,
        "active_s": 0.0,
        "peak_rms": 0.0,
        "rms_mean": 0.0,
        "rms_p50": 0.0,
        "rms_p95": 0.0,
        "chunks_emitted": 0,
        "chunks_at_max_cap": 0,
        "avg_chunk_duration_ms": 0.0,
    }


# ---------------------------------------------------------------------------
# hotwords: proper_nouns -> the pass that actually produces the transcript
# ---------------------------------------------------------------------------


class TestBudgetHotwords:
    def test_empty_yields_empty(self):
        assert _budget_hotwords("") == ""
        assert _budget_hotwords("   ,  , ") == ""

    def test_normal_list_passes_through(self):
        assert (
            _budget_hotwords("Abdelkarim Ottmar, Dmitri Zelenko")
            == "Abdelkarim Ottmar, Dmitri Zelenko"
        )

    def test_never_exceeds_budget(self):
        """faster-whisper raises ValueError when the prompt overflows."""
        cases = [
            ",".join(f"Name{i} Surname{i}" for i in range(40)),
            "a" * 500,
            "Abdelkarim Ottmar,Dmitri Zelenko,Peter Hollis",
            "one single extremely long phrase " * 12,
        ]
        for raw in cases:
            assert len(_budget_hotwords(raw)) <= 300, raw[:30]

    def test_overflowing_entry_is_cut_not_dropped(self):
        """Partial bias beats none when one entry is itself too long."""
        raw = "ProductName " + "x" * 400
        out = _budget_hotwords(raw)
        assert out
        assert out.startswith("ProductName")


class TestHotwordsReachSubprocess:
    """`proper_nouns` used to stop at the live pass, whose output is discarded."""

    def _cmd(self, names, tmp_path) -> list[str]:
        captured: dict = {}

        def fake_run(cmd, **kw):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 1, b"", b"stop")

        wav = tmp_path / "s.others.wav"
        wav.write_bytes(b"\0" * 128)
        d = WhisperXDiarizer(
            cfg=WhisperXConfig(), whisper_cfg=WhisperConfig(proper_nouns=names)
        )
        with patch.object(d, "_resolve_python_bin", return_value=Path("/py")), patch.object(
            d, "_resolve_runner_script", return_value=Path("/run.py")
        ), patch("jarvis.diarize_whisperx.subprocess.run", fake_run):
            d.run_on_wav(wav, speaker_role="others", lang="en")
        return captured["cmd"]

    def test_nouns_become_a_single_hotwords_arg(self, tmp_path):
        cmd = self._cmd(["Abdelkarim Ottmar", "Dmitri Zelenko", "  "], tmp_path)
        assert "--hotwords" in cmd
        assert cmd[cmd.index("--hotwords") + 1] == "Abdelkarim Ottmar,Dmitri Zelenko"

    def test_empty_list_omits_the_flag(self, tmp_path):
        """No flag means whisperx's own default (no biasing), not a crash."""
        for names in ([], None, ["", "   "]):
            assert "--hotwords" not in self._cmd(names, tmp_path)


class TestAsrChoiceReachesSubprocess:
    """`asr = "qwen3"`/"parakeet" ask the runner for that model; "whisper" does not."""

    def _cmd(self, asr, tmp_path, asr_python="") -> list[str]:
        return self._run(WhisperXDiarizer(cfg=WhisperXConfig(asr=asr, asr_python=asr_python),
                                          whisper_cfg=WhisperConfig()), tmp_path)

    def _run(self, d, tmp_path) -> list[str]:
        captured: dict = {}

        def fake_run(cmd, **kw):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 1, b"", b"stop")

        wav = tmp_path / "s.others.wav"
        wav.write_bytes(b"\0" * 128)
        with patch.object(d, "_resolve_python_bin", return_value=Path("/py")), patch.object(
            d, "_resolve_runner_script", return_value=Path("/run.py")
        ), patch("jarvis.diarize_whisperx.subprocess.run", fake_run):
            d.run_on_wav(wav, speaker_role="others", lang="en")
        return captured["cmd"]

    def test_parakeet_passes_its_python(self, tmp_path):
        py = tmp_path / "python"
        py.write_text("")
        cmd = self._cmd("parakeet", tmp_path, asr_python=str(py))
        assert cmd[cmd.index("--asr") + 1] == "parakeet"
        assert cmd[cmd.index("--asr-python") + 1] == str(py)

    def test_qwen3_passes_its_name_and_python(self, tmp_path):
        py = tmp_path / "python"
        py.write_text("")
        cmd = self._cmd("qwen3", tmp_path, asr_python=str(py))
        assert cmd[cmd.index("--asr") + 1] == "qwen3"
        assert cmd[cmd.index("--asr-python") + 1] == str(py)

    def test_only_qwen3_gets_the_people_names_as_context(self, tmp_path):
        for asr, expected in (("qwen3", "Acme,Bob Smith"), ("whisper", "Acme")):
            d = WhisperXDiarizer(cfg=WhisperXConfig(asr=asr),
                                 whisper_cfg=WhisperConfig(proper_nouns=["Acme"]))
            d.context_names = ["Bob Smith", "Acme"]
            cmd = self._run(d, tmp_path)
            assert cmd[cmd.index("--hotwords") + 1] == expected

    def test_qwen3_is_the_default_and_whisper_leaves_the_runner_on_whisper(self, tmp_path):
        assert WhisperXConfig().asr == "qwen3"
        assert "--asr" not in self._cmd("whisper", tmp_path)


class TestQwen3GetsTheNamesAsContext:
    """The runner hands Qwen3-ASR the whole hotwords list as a context file."""

    def test_context_file_holds_every_name_and_is_removed(self, tmp_path):
        import argparse

        import run_whisperx

        py = tmp_path / "python"
        py.write_text("")
        out = tmp_path / "s.qwen3.json"
        args = argparse.Namespace(asr="qwen3", lang="en", asr_python=str(py), audio="a.wav",
                                  device="cuda", hotwords="Sarita Bhatt, Gonzalo")
        seen: dict = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            seen["ctx"] = Path(cmd[cmd.index("--context-file") + 1]).read_text()
            out.write_text("[]")
            return subprocess.CompletedProcess(cmd, 0, "", "qwen3: 0 segments")

        with patch("subprocess.run", fake_run):
            assert run_whisperx.run_external_asr(args, out) == out
        assert seen["cmd"][seen["cmd"].index("--lang") + 1] == "en"
        assert "Sarita Bhatt, Gonzalo" in seen["ctx"]
        assert not out.with_suffix(".context.txt").exists()

    def test_unsupported_language_falls_back_to_whisper(self, tmp_path):
        import argparse

        import run_whisperx

        args = argparse.Namespace(asr="qwen3", lang="eu", asr_python="", hotwords="")
        assert run_whisperx.run_external_asr(args, tmp_path / "x.json") is None

    def test_without_a_venv_it_runs_in_this_python_when_the_model_is_here(self, tmp_path, monkeypatch):
        import argparse
        import importlib.util

        import run_whisperx

        out = tmp_path / "s.qwen3.json"
        args = argparse.Namespace(asr="qwen3", lang="en", asr_python="", audio="a.wav",
                                  device="cuda", hotwords="")
        seen: dict = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            out.write_text("[]")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(importlib.util, "find_spec", lambda name: object() if name == "qwen_asr" else None)
        with patch("subprocess.run", fake_run):
            assert run_whisperx.run_external_asr(args, out) == out
        assert seen["cmd"][0] == sys.executable


class TestModelCacheAndWhisperFallback:
    """3a: the HF cache follows HF_HUB_CACHE / HF_HOME, and the Whisper
    fallback counts among the models an offline run needs."""

    def test_hf_hub_cache_dir_order(self, monkeypatch, tmp_path):
        from jarvis.runtime_env import hf_hub_cache_dir

        monkeypatch.delenv("HF_HUB_CACHE", raising=False)
        monkeypatch.delenv("HF_HOME", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))
        assert hf_hub_cache_dir() == tmp_path / ".cache" / "huggingface" / "hub"
        monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
        assert hf_hub_cache_dir() == tmp_path / "hf" / "hub"
        monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub2"))
        assert hf_hub_cache_dir() == tmp_path / "hub2"

    def test_required_repos(self):
        import argparse

        import run_whisperx

        def repos(diar, model):
            return run_whisperx._required_repos(argparse.Namespace(diar_model=diar, model=model))

        # community-1 is self-contained: no segmentation-3.0, which is never cached.
        assert repos(None, "large-v3-turbo") == [
            "pyannote/speaker-diarization-community-1",
            "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
        ]
        assert repos("pyannote/speaker-diarization-3.1", "nope") == [
            "pyannote/segmentation-3.0", "pyannote/speaker-diarization-3.1",
        ]

    def test_whisper_repos_match_faster_whisper(self):
        utils = pytest.importorskip("faster_whisper.utils")
        import run_whisperx

        for name, repo in run_whisperx.WHISPER_REPOS.items():
            assert utils._MODELS[name] == repo

    def test_prefetch_downloads_only_when_missing(self, monkeypatch):
        utils = pytest.importorskip("faster_whisper.utils")
        import run_whisperx

        calls: list[str] = []
        monkeypatch.setattr(utils, "download_model", lambda m: calls.append(m))
        monkeypatch.setattr(run_whisperx, "_is_repo_cached", lambda r: True)
        run_whisperx._prefetch_whisper("large-v3-turbo")
        assert calls == []
        monkeypatch.setattr(run_whisperx, "_is_repo_cached", lambda r: False)
        run_whisperx._prefetch_whisper("large-v3-turbo")
        run_whisperx._prefetch_whisper("some-local-model")  # unknown: never downloaded
        assert calls == ["large-v3-turbo"]


class TestParallelAsrAndDiarization:
    """3e: diarize while the external ASR runs, when the GPU has room."""

    def test_serial_only_runs_the_asr(self):
        import run_whisperx

        calls: list[str] = []
        segs, diar = run_whisperx._asr_and_diarize(
            False, start_asr=lambda: calls.append("start"), finish_asr=lambda p: calls.append("finish"),
            run_asr_serial=lambda: calls.append("serial") or "segs.json",
            diarize=lambda: calls.append("diarize"))
        assert (segs, diar, calls) == ("segs.json", None, ["serial"])

    def test_parallel_starts_the_asr_before_diarizing_and_waits_after(self):
        import run_whisperx

        calls: list[str] = []
        segs, diar = run_whisperx._asr_and_diarize(
            True, start_asr=lambda: calls.append("start") or "proc",
            finish_asr=lambda p: calls.append(f"finish {p}") or "segs.json",
            run_asr_serial=lambda: calls.append("serial"),
            diarize=lambda: calls.append("diarize") or ("turns", 1.0))
        assert (segs, diar) == ("segs.json", ("turns", 1.0))
        assert calls == ["start", "diarize", "finish proc"]

    def test_a_failed_parallel_asr_runs_again_in_series(self):
        import run_whisperx

        calls: list[str] = []
        segs, _ = run_whisperx._asr_and_diarize(
            True, start_asr=lambda: "proc", finish_asr=lambda p: None,
            run_asr_serial=lambda: calls.append("serial") or "segs.json",
            diarize=lambda: ("turns", 1.0))
        assert (segs, calls) == ("segs.json", ["serial"])

    def test_a_failed_diarization_kills_the_asr(self):
        import run_whisperx

        killed: list[bool] = []

        class Proc:
            def kill(self):
                killed.append(True)

        def boom():
            raise SystemExit(1)

        with pytest.raises(SystemExit):
            run_whisperx._asr_and_diarize(True, start_asr=Proc, finish_asr=lambda p: None,
                                          run_asr_serial=lambda: None, diarize=boom)
        assert killed == [True]

    def test_start_and_finish_run_the_asr_in_the_background(self, tmp_path, monkeypatch):
        import argparse

        import run_whisperx

        out = tmp_path / "s.qwen3.json"
        script = ("import sys, pathlib; pathlib.Path(sys.argv[1]).write_text('[]'); "
                  "print('qwen3: 0 segments', file=sys.stderr); print('noise', file=sys.stderr)")
        monkeypatch.setattr(run_whisperx, "_external_asr_cmd",
                            lambda a, o: ([sys.executable, "-c", script, str(o)], {}))
        logged: list[str] = []
        monkeypatch.setattr(run_whisperx, "log", logged.append)
        args = argparse.Namespace(asr="qwen3")
        proc = run_whisperx.start_external_asr(args, out)
        assert run_whisperx.finish_external_asr(proc, args, out) == out
        assert logged == ["qwen3: 0 segments"]  # same filter as run_external_asr
        assert not out.with_suffix(".asr.log").exists()

    def test_parallel_needs_cuda_an_external_asr_and_a_threshold(self):
        import argparse

        import run_whisperx

        def ok(**kw):
            base = dict(parallel_min_free_gb=8.0, device="cuda", asr="qwen3", asr_segments=None)
            return run_whisperx._parallel_ok(argparse.Namespace(**{**base, **kw}))

        assert not ok(parallel_min_free_gb=0.0)
        assert not ok(device="cpu")
        assert not ok(asr="whisper")
