"""Mic-in-use watcher: which streams count, and one question per meeting."""
from jarvis.mic_watch import Watcher, mic_apps


def _out(name, binary, media="RecordStream"):
    return {"properties": {"application.name": name, "application.process.binary": binary,
                           "media.name": media}}


def test_mic_apps_skips_level_meters():
    outs = [_out("Google Chrome", "chrome"), _out("pavucontrol", "pavucontrol"),
            _out("x", "foo", media="Peak detect"),
            {"properties": {"media.name": "Remapped mic source input", "pulse.module.id": "536870918"}}]
    assert mic_apps(outs) == {"Google Chrome": "chrome"}
    assert mic_apps([_out("Voxtype", "voxtype-avx2"), _out("ffmpeg", "ffmpeg")]) == {}  # dictation, recorders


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


def test_mac_mic_in_use_reads_the_default_input_device():
    from jarvis.mic_watch import mac_mic_in_use

    def fake(props):
        return lambda obj, sel: props.get((obj, sel))
    assert mac_mic_in_use(fake({(1, "dIn "): 42, (42, "gone"): 1}))
    assert not mac_mic_in_use(fake({(1, "dIn "): 42, (42, "gone"): 0}))
    assert not mac_mic_in_use(fake({}))  # no input device, or CoreAudio failed


def test_grabar_launches_only_if_jarvis_is_still_not_recording(monkeypatch):
    import jarvis.mic_watch as mw
    launched = []
    monkeypatch.setattr(mw, "IS_MAC", False)
    monkeypatch.setattr(mw, "_ask_linux", lambda body, button: True)  # "Grabar" pressed
    monkeypatch.setattr(mw.subprocess, "Popen", lambda cmd, **kw: launched.append(cmd))
    monkeypatch.setattr(mw, "jarvis_is_recording", lambda: True)  # started meanwhile
    mw._ask({"Google Chrome"}, "/bin/rec")
    assert launched == []
    monkeypatch.setattr(mw, "jarvis_is_recording", lambda: False)
    mw._ask({"Google Chrome"}, "/bin/rec")
    assert launched == [["/bin/rec"]]


def test_ask_to_record_setting(tmp_path):
    from jarvis.remote.settings import load_client_settings
    cfg = tmp_path / "config.toml"
    cfg.write_text("[client]\ntoken = 't'\n")
    assert load_client_settings(cfg).ask_to_record is True
    cfg.write_text("[client]\ntoken = 't'\nask_to_record = false\n")
    assert load_client_settings(cfg).ask_to_record is False


def _win(title, cls="google-chrome", focus=0):
    return {"title": title, "class": cls, "focusHistoryID": focus}


def test_a_browser_counts_only_with_a_meeting_window():
    from jarvis.mic_watch import classify
    chrome = {"Google Chrome": "chrome"}
    assert classify(chrome, None) == ({"Google Chrome"}, "")        # no window titles: ask, as before
    assert classify(chrome, [_win("Inbox - Google Chrome")]) == (set(), "")   # voice search, dictation
    assert classify(chrome, [_win("Inbox", focus=0), _win("Meet – Weekly sync - Google Chrome", focus=3)]) \
        == ({"Google Chrome"}, "Weekly sync")
    assert classify({"Zoom": "zoom"}, [_win("Inbox")]) == ({"Zoom"}, "")       # a native app always counts
    web_app = [_win("Room 12", cls="chrome-meet.example.com__-Default")]
    assert classify(chrome, web_app) == (set(), "")
    assert classify(chrome, web_app, ("meet.example.com",)) == ({"Google Chrome"}, "Room 12")


def test_clean_title():
    from jarvis.mic_watch import clean_title
    assert clean_title("(2) Planning | Microsoft Teams") == "Planning"
    assert clean_title("Meet - abc-defg-hij - Google Chrome") == ""            # a Meet code is no title
    assert clean_title("Zoom Meeting") == ""
    assert clean_title("Calendar | Microsoft Teams") == ""
    assert clean_title("Design review — Mozilla Firefox") == "Design review"


def test_grabar_passes_the_title(monkeypatch):
    import jarvis.mic_watch as mw
    envs = []
    monkeypatch.setattr(mw, "IS_MAC", False)
    monkeypatch.setattr(mw, "_ask_linux", lambda body, button: True)
    monkeypatch.setattr(mw, "jarvis_is_recording", lambda: False)
    monkeypatch.setattr(mw.subprocess, "Popen", lambda cmd, env=None, **kw: envs.append(env))
    mw._ask({"Google Chrome"}, "/bin/rec", "Weekly sync")
    mw._ask({"Google Chrome"}, "/bin/rec")
    assert envs[0]["JARVIS_TITLE"] == "Weekly sync" and envs[1] is None


def test_meeting_windows_setting(tmp_path):
    from jarvis.remote.settings import load_client_settings
    cfg = tmp_path / "config.toml"
    cfg.write_text("[client]\ntoken = 't'\nmeeting_windows = ['meet.example.com', 'Sala']\n")
    assert load_client_settings(cfg).meeting_windows == ["meet.example.com", "Sala"]
