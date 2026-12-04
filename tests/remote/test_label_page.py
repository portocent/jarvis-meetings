"""Web labeler page: every speaker can be marked Unknown with one click."""

from __future__ import annotations

import re

from jarvis.people import UNKNOWN_LABEL
from jarvis.remote.web.render import Renderer


def _render(speakers):
    env = Renderer(app=None).env
    return env.get_template("label.html").render(
        s={"id": "session_20261016_100009", "title": "Demo", "steps": {"label": "waiting"}},
        speakers=speakers, people=["Scott Reyes"], has_others_audio=True,
        version="test", paused=False, n_queued=0, running=None, nav="",
    )


def _speaker(sid, suggestion=None):
    return {"id": sid, "name": "", "n_segments": 3, "talk_min": 1.0, "sample": "",
            "unknown_cluster": False, "suggestion": suggestion, "fragments": []}


def test_unknown_button_per_speaker_fills_the_sentinel():
    html = _render([
        _speaker("SPEAKER_00"),
        _speaker("SPEAKER_04", {"name": "Scott Reyes", "score": 0.76, "strong": False}),
    ])
    for sid in ("SPEAKER_00", "SPEAKER_04"):
        assert re.search(
            rf'data-fill="name_{sid}" data-value="{UNKNOWN_LABEL}"[^>]*>{UNKNOWN_LABEL}</button>', html)
    # The voiceid suggestion is still offered next to it.
    assert 'data-value="Scott Reyes"' in html
