"""Tests for the AMI ground-truth fixture in `tools/eval_ami.py`.

AMI-IHM is the only meeting corpus here with human-written reference
transcripts, so it is the only way to get an absolute error rate for the
engine Jarvis runs. Two real bugs lived in this tool and are pinned here:

  1. The fixture cache ignored how many clips the caller wanted, so a
     `--limit 150` run would silently shrink a full extraction and a
     cached 150 would make a full run impossible.
  2. `build_longform` originally averaged the headset tracks by mic count.
     On a meeting where only one person is speaking that divides their
     amplitude by the number of registered microphones.

Everything is synthetic: two-second WAVs written to `tmp_path`, no model,
no network, no parquet.
"""
from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import eval_ami as A  # noqa: E402


def _clip(cache: Path, name: str, samples: np.ndarray, start: float, end: float,
          mic: str = "H00", speaker: str = "MEE1", text: str = "hello there",
          meeting: str = "M1") -> tuple[str, Path, dict]:
    """Write a 16 kHz mono WAV and return the (text, path, meta) clip tuple."""
    path = cache / f"{name}.wav"
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes((samples * 32767).astype("<i2").tobytes())
    meta = {
        "wav": path.name,
        "text": text,
        "meeting_id": meeting,
        "speaker_id": speaker,
        "microphone_id": mic,
        "begin_time": start,
        "end_time": end,
    }
    return text, path, meta


def _tone(amp: float, n: int = 16000, freq: float = 220.0) -> np.ndarray:
    t = np.arange(n) / 16000.0
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float64)


# ---------------------------------------------------------------------------
# normalization
# ---------------------------------------------------------------------------


class TestNormalizeTokens:
    def test_lowercases_and_strips_punctuation(self):
        assert A.normalize_tokens("YEAH, Right?!", False) == ["yeah", "right"]

    def test_strips_numerals(self):
        assert A.normalize_tokens("seven out of 10", False) == ["seven", "out", "of"]

    def test_fillers_removed_only_when_asked(self):
        assert A.normalize_tokens("yeah mm-hmm okay", False) == [
            "yeah", "mmhmm", "okay",
        ]
        assert A.normalize_tokens("yeah mm-hmm okay", True) == ["yeah", "okay"]

    def test_hyphenated_fillers_are_actually_matched(self):
        """Regression: `-` used to become a space, so `mm-hmm` split into
        `mm hmm` and every hyphenated entry in FILLERS was dead code."""
        for text in ("mm-hmm", "MM-HMM", "mm hmm", "mhm"):
            assert A.normalize_tokens(text, True) == [], text

    def test_contractions_survive(self):
        """AMI references are full of we're/gonna; the leaderboard's
        normalizer rewrites these, ours does not, which is one documented
        reason the absolute number will not match the published one."""
        assert A.normalize_tokens("we're gonna", False) == ["we're", "gonna"]


# ---------------------------------------------------------------------------
# fixture cache
# ---------------------------------------------------------------------------


class TestReadFixture:
    def _manifest(self, cache: Path, n: int) -> None:
        cache.mkdir(parents=True, exist_ok=True)
        rows = []
        for i in range(n):
            _clip(cache, f"c{i}", _tone(0.3), 0.0, 1.0)
            rows.append({
                "wav": f"c{i}.wav", "text": "hello there", "meeting_id": "M1",
                "speaker_id": "MEE1", "microphone_id": "H00",
                "begin_time": 0.0, "end_time": 1.0,
            })
        (cache / "manifest.json").write_text(json.dumps(rows))

    def test_enough_cached_returns_clips(self, tmp_path):
        self._manifest(tmp_path, 10)
        assert len(A._read_fixture(tmp_path, 5)) == 10

    def test_too_few_cached_returns_empty(self, tmp_path):
        """The regression: a cache smaller than the request must re-extract,
        not hand back a short list that then loops forever."""
        self._manifest(tmp_path, 3)
        assert A._read_fixture(tmp_path, 150) == []

    def test_missing_manifest_returns_empty(self, tmp_path):
        assert A._read_fixture(tmp_path, None) == []


# ---------------------------------------------------------------------------
# long-form assembly
# ---------------------------------------------------------------------------


class TestBuildLongform:
    def test_one_meeting_one_track(self, tmp_path):
        clips = [
            _clip(tmp_path, "a", _tone(0.3), 0.0, 1.0, mic="H00", text="alpha"),
            _clip(tmp_path, "b", _tone(0.3), 1.0, 2.0, mic="H01", text="beta"),
        ]
        out = A.build_longform(clips)
        assert len(out) == 1
        mid, audio, reference, turns = out[0]
        assert mid == "M1"
        assert reference == "alpha beta"
        assert [t[3] for t in turns] == ["alpha", "beta"]

    def test_reference_follows_start_time_not_file_order(self, tmp_path):
        clips = [
            _clip(tmp_path, "late", _tone(0.3), 5.0, 6.0, text="second"),
            _clip(tmp_path, "early", _tone(0.3), 0.0, 1.0, text="first"),
        ]
        _mid, _audio, reference, _turns = A.build_longform(clips)[0]
        assert reference == "first second"

    def test_overlapping_headsets_sum_not_average(self, tmp_path):
        """Two mics at 0.3 over the same window must add to ~0.6.

        This is an ABSOLUTE check on purpose. Averaging by the registered mic
        count is a uniform scale factor, so no ratio between a quiet and a
        loud region can detect it — only the absolute level can. (That is
        also why averaging turned out not to be the real defect: the peak
        normalization added in the same edit undid it. The defect that did
        matter was reference ordering across interleaved microphones.)
        """
        clips = [
            _clip(tmp_path, "m0", _tone(0.30), 0.0, 1.0, mic="H00"),
            _clip(tmp_path, "m1", _tone(0.30), 0.0, 1.0, mic="H01"),
        ]
        _mid, audio, _ref, _turns = A.build_longform(clips)[0]
        both = float(np.abs(audio[:16000]).max())
        assert both == pytest.approx(0.60, abs=0.02), (
            "overlapping headsets must sum; averaging caps them at 0.3"
        )

    def test_min_duration_filter_drops_short_clips(self, tmp_path):
        clips = [
            _clip(tmp_path, "long", _tone(0.3), 0.0, 1.0, text="kept"),
            _clip(tmp_path, "short", _tone(0.3), 1.0, 1.1, text="dropped"),
        ]
        _mid, _audio, reference, _turns = A.build_longform(clips, min_duration=0.5)[0]
        assert reference == "kept"

    def test_output_is_mono_float32_in_range(self, tmp_path):
        clips = [_clip(tmp_path, "a", _tone(0.9), 0.0, 1.0)]
        _mid, audio, _r, _t = A.build_longform(clips)[0]
        assert audio.dtype == np.float32
        assert audio.ndim == 1
        assert float(np.abs(audio).max()) <= 1.0
