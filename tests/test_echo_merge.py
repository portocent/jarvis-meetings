"""Small echo speaker groups join the voice they match (jarvis.voiceid.echo_merges / merge_echo_groups)."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from jarvis.config import VoiceIdConfig
from jarvis.storage import TranscribedSegment
from jarvis.voiceid import echo_merges, merge_echo_groups


def _seg(sid: str, start: float, end: float) -> TranscribedSegment:
    return TranscribedSegment(speaker="others", start=start, end=end, text="x", lang="en", timestamp="",
                              no_speech_prob=0.0, avg_logprob=-0.1, speaker_id=sid)


def _unit(*v: float) -> np.ndarray:
    a = np.asarray(v, dtype=np.float32)
    return a / np.linalg.norm(a)


SEGS = [_seg("A", 0, 60), _seg("B", 60, 110), _seg("C", 110, 115), _seg("D", 115, 119),
        _seg("SPEAKER_UNKNOWN", 119, 121)]
CENT = {"A": _unit(1, 0, 0), "B": _unit(0, 1, 0), "C": _unit(0.9, 0.3, 0.1), "D": _unit(0.1, 0.1, 1),
        "SPEAKER_UNKNOWN": _unit(1, 0, 0)}


def test_a_small_group_joins_the_larger_voice_it_matches():
    assert echo_merges(SEGS, CENT, max_share=0.10, min_similarity=0.60) == {"C": "A"}   # D matches nobody
    assert echo_merges(SEGS, CENT, max_share=0.03, min_similarity=0.60) == {}           # C is 4 % of speech
    assert echo_merges(SEGS, CENT, max_share=0.10, min_similarity=0.99) == {}


def test_chains_resolve_to_the_largest_group():
    cent = {**CENT, "D": _unit(0.85, 0.35, 0.1)}                # D looks like C, which looks like A
    segs = [_seg("A", 0, 60), _seg("B", 60, 110), _seg("C", 110, 116), _seg("D", 116, 119)]
    assert echo_merges(segs, cent, max_share=0.10, min_similarity=0.60) == {"C": "A", "D": "A"}


def test_merge_rewrites_the_segments_and_can_be_turned_off():
    class Fake:
        def embed_speakers(self, wav, intervals):
            return {k: CENT[k] for k in intervals}
    segs = [_seg(s.speaker_id, s.start, s.end) for s in SEGS]
    assert merge_echo_groups(segs, Path("x.wav"), VoiceIdConfig(merge_min_similarity=0), embedder=Fake()) == {}
    assert merge_echo_groups(segs, Path("x.wav"), VoiceIdConfig(), embedder=Fake()) == {"C": "A"}
    assert [s.speaker_id for s in segs] == ["A", "B", "A", "D", "SPEAKER_UNKNOWN"]


def test_the_settings_load_from_the_config_file():
    from jarvis.config import Config
    from jarvis.configfile import apply_config_data

    cfg = Config()
    assert apply_config_data(cfg, {"diarize": {"voiceid": {"merge_min_similarity": 0, "merge_small_share": 0.2}}}) == []
    assert (cfg.diarize.voiceid.merge_min_similarity, cfg.diarize.voiceid.merge_small_share) == (0.0, 0.2)
