"""WhisperX failure handling: partial (others) failures."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jarvis.reprocess import run_whisperx_on_session_wavs


@pytest.mark.parametrize("others_result, expected", [
    (None, None),  # failed: never pass off mic-only as the full meeting
    (([], []), "mic"),  # silent: mic-only is the correct result
])
def test_others_failure_is_not_the_same_as_silence(tmp_path, others_result, expected):
    mic, others = tmp_path / "s.mic.wav", tmp_path / "s.others.wav"
    for p in (mic, others):
        p.write_bytes(b"\0" * 128)
    seg = SimpleNamespace(start=0.0, speaker_id="SPEAKER_00")

    def run_on_wav(audio_path, **kw):
        return ([seg], []) if audio_path == mic else others_result

    result = run_whisperx_on_session_wavs(
        SimpleNamespace(run_on_wav=run_on_wav), mic, others, "en", printer=lambda _: None
    )
    assert result == (None if expected is None else ([seg], []))


def test_qwen3_gets_the_people_catalog_and_whisper_does_not(tmp_path):
    from jarvis.config import Config
    from jarvis.reprocess import set_asr_context

    people = tmp_path / "people.toml"
    people.write_text('[people.bob]\ncanonical = "Bob"\naliases = ["Robert"]\n\n'
                      '[people.unknown]\ncanonical = "Unknown"\n', encoding="utf-8")
    cfg = Config()
    cfg.paths.people_file = people
    for asr, expected in (("qwen3", ["Bob", "Robert"]), ("whisper", [])):
        cfg.diarize.whisperx.asr = asr
        diarizer = SimpleNamespace(context_names=[])
        set_asr_context(diarizer, cfg)
        assert diarizer.context_names == expected
