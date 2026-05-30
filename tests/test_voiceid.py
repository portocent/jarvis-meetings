"""Pure-logic tests for `jarvis.voiceid` (§3.9 Block B).

These exercise the parts that do NOT need `pyannote.audio`, a Hugging Face
token, or any audio: the cosine math, the centroid running-mean, the
on-disk `VoiceStore` round-trip + model guard, the per-session sidecar, and
the backend/device-agnostic interval reconstruction. They run in
milliseconds and guard the logic that the whole feature stands on.

The model-bearing path (`VoiceEmbedder`) is intentionally not tested here:
it is lazily loaded and guarded, and validating it requires a real WAV +
HF-gated weights.
"""
from __future__ import annotations

import numpy as np
import pytest

from jarvis.voiceid import (
    VoiceMatch,
    VoiceStore,
    VoiceStoreModelMismatch,
    cosine,
    load_sidecar,
    normalize,
    speaker_intervals_from_segments,
    _write_sidecar,
)


# ---------------------------------------------------------------------------
# cosine / normalize
# ---------------------------------------------------------------------------


class TestCosineNormalize:
    def test_normalize_unit_norm(self):
        v = normalize(np.array([3.0, 4.0], dtype=np.float32))
        assert pytest.approx(float(np.linalg.norm(v)), abs=1e-6) == 1.0

    def test_normalize_zero_vector_passes_through(self):
        v = normalize(np.zeros(4, dtype=np.float32))
        assert float(np.linalg.norm(v)) == 0.0

    def test_cosine_identical(self):
        a = np.array([1.0, 2.0, 3.0], dtype=np.float32)
        assert pytest.approx(cosine(a, a), abs=1e-6) == 1.0

    def test_cosine_orthogonal(self):
        a = np.array([1.0, 0.0], dtype=np.float32)
        b = np.array([0.0, 1.0], dtype=np.float32)
        assert pytest.approx(cosine(a, b), abs=1e-6) == 0.0

    def test_cosine_scale_invariant(self):
        a = np.array([1.0, 1.0], dtype=np.float32)
        b = np.array([5.0, 5.0], dtype=np.float32)
        assert pytest.approx(cosine(a, b), abs=1e-6) == 1.0

    def test_cosine_zero_safe(self):
        assert cosine(np.zeros(3), np.ones(3)) == 0.0


# ---------------------------------------------------------------------------
# VoiceStore: enroll / save / load / match / forget
# ---------------------------------------------------------------------------


class TestVoiceStore:
    def test_enroll_and_match(self, tmp_path):
        store = VoiceStore(tmp_path).load()
        alice = np.array([1.0, 0.0, 0.0], dtype=np.float32)
        bob = np.array([0.0, 1.0, 0.0], dtype=np.float32)
        store.enroll("alice", alice, model="m")
        store.enroll("bob", bob, model="m")

        slug, score = store.match(np.array([0.9, 0.1, 0.0], dtype=np.float32))
        assert slug == "alice"
        assert score > 0.9

        slug, score = store.match(np.array([0.1, 0.95, 0.0], dtype=np.float32))
        assert slug == "bob"

    def test_round_trip(self, tmp_path):
        store = VoiceStore(tmp_path).load()
        store.enroll("alice", np.array([1.0, 0.0], dtype=np.float32), model="m")
        store.save()

        reloaded = VoiceStore(tmp_path).load()
        assert reloaded.model == "m"
        assert reloaded.dim == 2
        assert "alice" in reloaded.entries
        assert reloaded.entries["alice"].n_samples == 1
        slug, score = reloaded.match(np.array([1.0, 0.05], dtype=np.float32))
        assert slug == "alice"
        assert score > 0.9

    def test_running_mean_centroid(self, tmp_path):
        store = VoiceStore(tmp_path).load()
        # Two unit vectors at +/-45deg from the x axis; the mean direction is
        # the x axis, and n_samples must be 2.
        store.enroll("x", np.array([1.0, 1.0], dtype=np.float32), model="m")
        store.enroll("x", np.array([1.0, -1.0], dtype=np.float32), model="m")
        assert store.entries["x"].n_samples == 2
        centroid = store.centroid("x")
        assert pytest.approx(abs(float(centroid[0])), abs=1e-5) == 1.0
        assert pytest.approx(float(centroid[1]), abs=1e-5) == 0.0

    def test_model_guard(self, tmp_path):
        store = VoiceStore(tmp_path).load()
        store.enroll("a", np.array([1.0, 0.0], dtype=np.float32), model="model-A")
        store.save()

        reloaded = VoiceStore(tmp_path).load()
        reloaded.check_model("model-A")  # same model: ok
        with pytest.raises(VoiceStoreModelMismatch):
            reloaded.check_model("model-B")

    def test_dim_guard(self, tmp_path):
        store = VoiceStore(tmp_path).load()
        store.enroll("a", np.array([1.0, 0.0], dtype=np.float32), model="m")
        with pytest.raises(VoiceStoreModelMismatch):
            store.check_model("m", dim=512)

    def test_empty_store_accepts_any_model(self, tmp_path):
        store = VoiceStore(tmp_path).load()
        assert store.is_empty()
        store.check_model("anything")  # must not raise

    def test_forget(self, tmp_path):
        store = VoiceStore(tmp_path).load()
        store.enroll("a", np.array([1.0, 0.0], dtype=np.float32), model="m")
        store.save()
        assert (tmp_path / "a.npy").exists()

        assert store.forget("a") is True
        assert store.forget("a") is False  # already gone
        assert not (tmp_path / "a.npy").exists()
        assert store.match(np.array([1.0, 0.0], dtype=np.float32)) == (None, 0.0)

    def test_clear(self, tmp_path):
        store = VoiceStore(tmp_path).load()
        store.enroll("a", np.array([1.0, 0.0], dtype=np.float32), model="m")
        store.enroll("b", np.array([0.0, 1.0], dtype=np.float32), model="m")
        store.clear()
        assert store.is_empty()
        assert store.model == ""
        assert store.dim == 0

    def test_match_empty_store(self, tmp_path):
        store = VoiceStore(tmp_path).load()
        assert store.match(np.array([1.0, 0.0], dtype=np.float32)) == (None, 0.0)


# ---------------------------------------------------------------------------
# speaker_intervals_from_segments (backend / device agnostic)
# ---------------------------------------------------------------------------


class TestSpeakerIntervals:
    def _segs(self):
        return [
            {"speaker": "you", "speaker_id": None, "start": 0.0, "end": 10.0},
            {"speaker": "others", "speaker_id": "SPEAKER_00", "start": 1.0, "end": 6.0},
            {"speaker": "others", "speaker_id": "SPEAKER_00", "start": 7.0, "end": 8.0},
            {"speaker": "others", "speaker_id": "SPEAKER_01", "start": 9.0, "end": 10.0},
        ]

    def test_groups_by_speaker_id_and_role(self):
        out = speaker_intervals_from_segments(self._segs(), min_seconds=0.0)
        assert set(out) == {"SPEAKER_00", "SPEAKER_01"}
        # 'you' role is excluded entirely.
        assert "you" not in out

    def test_min_seconds_filter(self):
        # SPEAKER_01 has only 1s total → dropped at min_seconds=3.
        out = speaker_intervals_from_segments(self._segs(), min_seconds=3.0)
        assert set(out) == {"SPEAKER_00"}

    def test_sorted_by_duration_desc(self):
        out = speaker_intervals_from_segments(self._segs(), min_seconds=0.0)
        durs = [e - s for s, e in out["SPEAKER_00"]]
        assert durs == sorted(durs, reverse=True)

    def test_accepts_objects(self):
        class Seg:
            def __init__(self, role, sid, start, end):
                self.speaker = role
                self.speaker_id = sid
                self.start = start
                self.end = end

        segs = [Seg("others", "SPEAKER_00", 0.0, 5.0), Seg("you", None, 0.0, 5.0)]
        out = speaker_intervals_from_segments(segs, min_seconds=0.0)
        assert set(out) == {"SPEAKER_00"}

    def test_skips_zero_length(self):
        segs = [{"speaker": "others", "speaker_id": "S0", "start": 2.0, "end": 2.0}]
        assert speaker_intervals_from_segments(segs, min_seconds=0.0) == {}


# ---------------------------------------------------------------------------
# Per-session sidecar round-trip
# ---------------------------------------------------------------------------


class TestSidecar:
    def test_round_trip(self, tmp_path):
        matches = [
            VoiceMatch("SPEAKER_00", "alice", "Alice", 0.91, applied=True, suggested=False),
            VoiceMatch("SPEAKER_01", "bob", "Bob", 0.74, applied=False, suggested=True),
        ]
        _write_sidecar(tmp_path, "session_20260101_000000", matches)
        loaded = load_sidecar(tmp_path, "session_20260101_000000")
        assert set(loaded) == {"SPEAKER_00", "SPEAKER_01"}
        assert loaded["SPEAKER_00"].canonical == "Alice"
        assert loaded["SPEAKER_00"].applied is True
        assert loaded["SPEAKER_01"].suggested is True

    def test_missing_sidecar(self, tmp_path):
        assert load_sidecar(tmp_path, "nope") == {}
