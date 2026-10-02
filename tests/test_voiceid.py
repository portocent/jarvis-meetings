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
    _print_match_summary,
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


# ---------------------------------------------------------------------------
# Never stay silent when nothing clears the suggest threshold
# ---------------------------------------------------------------------------


class TestMatchSummaryIsNeverSilent:
    """A missed name must be visible; silence turns it into a manual hunt.

    Regression: `session_20261001_100652` matched at 0.5737 (suggest=0.70) and
    the summary printed nothing at all, so the reason had to be dug out of the
    sidecar by hand.
    """

    def test_reports_best_miss_with_threshold(self):
        lines: list[str] = []
        _print_match_summary(
            [VoiceMatch("SPEAKER_00", "benny", "Benny S", 0.5737,
                        applied=False, suggested=False, n_crops=3,
                        crops_seconds=64.6)],
            lines.append, suggest_threshold=0.70, enrolled=46,
        )
        out = " ".join(lines)
        assert "Benny S" in out
        assert "0.57" in out
        assert "0.70" in out          # the threshold it missed
        assert "46 enrolled" in out   # the size of the candidate set
        assert "thin evidence" in out # 3 crops is the known weak case

    def test_healthy_match_still_reports_nothing_about_misses(self):
        lines: list[str] = []
        _print_match_summary(
            [VoiceMatch("SPEAKER_00", "alice", "Alice", 0.91,
                        applied=True, suggested=False)],
            lines.append, suggest_threshold=0.70, enrolled=46,
        )
        assert "thin evidence" not in " ".join(lines)

    def test_reports_best_miss_alongside_a_successful_match(self):
        lines: list[str] = []
        _print_match_summary(
            [
                VoiceMatch("SPEAKER_00", "alice", "Alice", 0.91, True, False),
                VoiceMatch("SPEAKER_01", "benny", "Benny", 0.57, False, False,
                           n_crops=2, crops_seconds=12.0),
            ],
            lines.append, suggest_threshold=0.70, enrolled=46,
        )
        out = " ".join(lines)
        assert "Alice" in out
        assert "Benny" in out
        assert "thin evidence" in out

    def test_no_candidate_at_all_stays_quiet(self):
        lines: list[str] = []
        _print_match_summary(
            [VoiceMatch("SPEAKER_00", None, None, 0.0,
                        applied=False, suggested=False)],
            lines.append, suggest_threshold=0.70, enrolled=0,
        )
        assert lines == []


class TestSidecarBackCompat:
    def test_old_sidecar_without_crop_fields_still_loads(self, tmp_path):
        """149 sidecars predate n_crops/crops_seconds; they must not break."""
        import json
        sid = "session_20260101_000000"
        (tmp_path / f"{sid}.voiceid.json").write_text(
            json.dumps({"session_id": sid, "matches": [
                {"speaker_id": "SPEAKER_00", "slug": "alice", "canonical": "Alice",
                 "score": 0.91, "applied": True, "suggested": False},
            ]}),
            encoding="utf-8",
        )
        m = load_sidecar(tmp_path, sid)["SPEAKER_00"]
        assert m.canonical == "Alice" and m.applied is True
        assert m.n_crops == 0 and m.crops_seconds == 0.0

    def test_round_trip_preserves_crop_provenance(self, tmp_path):
        sid = "session_20260101_000000"
        _write_sidecar(tmp_path, sid, [
            VoiceMatch("SPEAKER_00", "alice", "Alice", 0.91, True, False,
                       n_crops=7, crops_seconds=41.5),
        ])
        m = load_sidecar(tmp_path, sid)["SPEAKER_00"]
        assert m.n_crops == 7 and m.crops_seconds == 41.5


class TestLabelerReportsMissWithSuccessfulMatch:
    def test_best_miss_is_reported_and_includes_thin_evidence(self, tmp_path):
        from io import StringIO
        from types import SimpleNamespace

        from rich.console import Console

        from jarvis.label_speakers import Labeler

        class Store:
            entries = {"alice": object(), "benny": object()}

            def is_empty(self):
                return False

            def check_model(self, model):
                pass

            def match(self, embedding):
                if embedding[0] > 0:
                    return "alice", 0.74
                return "benny", 0.57

        output = StringIO()
        labeler = object.__new__(Labeler)
        labeler._cfg = SimpleNamespace(diarize=SimpleNamespace(voiceid=
            SimpleNamespace(model="test", threshold=0.80, suggest_threshold=0.70)))
        labeler.speakers = [
            SimpleNamespace(id="SPEAKER_00", current_name=""),
            SimpleNamespace(id="SPEAKER_01", current_name=""),
        ]
        labeler._voice_store = lambda: Store()
        labeler._session_embeddings = lambda: {
            "SPEAKER_00": np.array([1.0]),
            "SPEAKER_01": np.array([-1.0]),
        }
        labeler.people = {
            "alice": SimpleNamespace(canonical="Alice"),
            "benny": SimpleNamespace(canonical="Benny"),
        }
        labeler._voice_hint = {}
        labeler._session_crop_info = {"SPEAKER_01": (2, 12.0)}
        labeler.mapping = {}
        labeler.console = Console(file=output, force_terminal=False)

        labeler._auto_prefill_unassigned()

        rendered = output.getvalue()
        assert "SPEAKER_00" in rendered and "Alice" in rendered
        assert "SPEAKER_01" in rendered and "Benny" in rendered
        assert "0.57" in rendered and "0.70" in rendered
        assert "thin evidence" in rendered and "2 crops/12s" in rendered
