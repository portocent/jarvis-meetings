"""Mic-in-use watcher: which streams count, and one question per meeting."""
from jarvis.mic_watch import Watcher, mic_apps


def _out(name, binary, media="RecordStream"):
    return {"properties": {"application.name": name, "application.process.binary": binary,
                           "media.name": media}}


def test_mic_apps_skips_level_meters():
    outs = [_out("Google Chrome", "chrome"), _out("pavucontrol", "pavucontrol"),
            _out("x", "foo", media="Peak detect")]
    assert mic_apps(outs) == {"Google Chrome"}


def test_watcher_asks_once_after_the_mic_stays_open():
    w = Watcher(settle_s=3)
    chrome = {"Google Chrome"}
    assert w.update(chrome, 0, recording=False) == set()      # a blip is not a call
    assert w.update(set(), 1, recording=False) == set()        # closed again: reset
    assert w.update(chrome, 10, recording=False) == set()
    assert w.update(chrome, 13, recording=False) == chrome     # held 3 s: ask
    assert w.update(chrome, 20, recording=False) == set()      # same call: never again
    assert w.update(set(), 30, recording=False) == set()       # call over: re-armed
    assert w.update(chrome, 40, recording=True) == set()
    assert w.update(chrome, 45, recording=True) == set()       # already recording: no question
