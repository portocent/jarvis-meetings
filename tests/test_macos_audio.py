"""macOS Multi-Output automation: helper runner, MOD creation and the
SessionOutputSwitcher lifecycle (start / restore on stop, exception and
Ctrl+C paths). All subprocess interaction is mocked."""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis import macos_audio
from jarvis.macos_audio import (
    MOD_NAME,
    MacosAudioError,
    SessionOutputSwitcher,
    create_jarvis_multioutput,
)


@pytest.fixture(autouse=True)
def _force_darwin(monkeypatch):
    monkeypatch.setattr(macos_audio.platform, "system", lambda: "Darwin")


LIST_OUTPUT = "\n".join([
    "output\tuid.speakers\tMacBook Air Speakers\tdefault\tphysical",
    "inout\tuid.blackhole\tBlackHole 2ch\t-\tphysical",
    "input\tuid.mic\tMacBook Air Microphone\t-\tphysical",
])

_HELPER_RESPONSES = {
    "list": LIST_OUTPUT,
    "get-default": "uid.speakers\tMacBook Air Speakers",
    "create-multioutput": f"{macos_audio.MOD_UID}\t{MOD_NAME}",
    "set-default": "ok",
    "destroy-multioutput": "ok",
}


class FakeProc:
    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = ""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


@pytest.fixture
def helper_ok(monkeypatch, tmp_path: Path):
    """Fake a compiled helper; capture the commands it 'runs'."""
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        return FakeProc(_HELPER_RESPONSES[cmd[1]])

    fake = tmp_path / "helper"
    fake.touch()
    monkeypatch.setattr(macos_audio, "helper_path", lambda: fake)
    monkeypatch.setattr(macos_audio.subprocess, "run", fake_run)
    return calls


def _patch_helper(monkeypatch, tmp_path: Path, responder):
    """Point macos_audio at a fake compiled helper with a custom responder."""
    fake = tmp_path / "helper"
    fake.touch()
    monkeypatch.setattr(macos_audio, "helper_path", lambda: fake)
    monkeypatch.setattr(macos_audio.subprocess, "run", responder)
    return fake


# ---------- helper runner ----------

def test_run_helper_parses_list(helper_ok):
    devices = macos_audio.list_devices()
    assert [d["name"] for d in devices] == [
        "MacBook Air Speakers", "BlackHole 2ch", "MacBook Air Microphone",
    ]
    assert devices[0]["default"] and not devices[1]["default"]
    assert devices[1]["kind"] == "inout"


def test_run_helper_error_raises(helper_ok, monkeypatch):
    monkeypatch.setattr(
        macos_audio.subprocess, "run",
        lambda cmd, **kw: FakeProc(returncode=1, stderr="error: boom"),
    )
    with pytest.raises(MacosAudioError, match="boom"):
        macos_audio.get_default_output()


def test_run_helper_without_binary(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(
        macos_audio, "helper_path", lambda: tmp_path / "missing"
    )
    with pytest.raises(MacosAudioError, match="not compiled"):
        macos_audio.list_devices()


def test_ensure_helper_compiles_once(monkeypatch, tmp_path: Path):
    fake_src = tmp_path / "helper.swift"
    fake_src.write_text("// helper")
    monkeypatch.setattr(macos_audio, "HELPER_SOURCE", fake_src)
    monkeypatch.setattr(
        macos_audio, "helper_path", lambda: tmp_path / "bin" / "helper"
    )
    monkeypatch.setattr(macos_audio.shutil, "which", lambda name: "/usr/bin/swiftc")
    compiles: list[list[str]] = []

    def fake_run(cmd, **kw):
        compiles.append(list(cmd))
        binary = Path(cmd[-1])  # -o <path>
        binary.write_bytes(b"\xcf\xfa\xed\xfe fake")
        return FakeProc()

    monkeypatch.setattr(macos_audio.subprocess, "run", fake_run)
    binary = macos_audio.ensure_helper()
    assert binary == tmp_path / "bin" / "helper"
    assert len(compiles) == 1
    # Second call: source unchanged → no recompile.
    macos_audio.ensure_helper()
    assert len(compiles) == 1


def test_ensure_helper_recompiles_on_source_change(monkeypatch, tmp_path: Path):
    fake_src = tmp_path / "helper.swift"
    fake_src.write_text("// helper")
    monkeypatch.setattr(macos_audio, "HELPER_SOURCE", fake_src)
    monkeypatch.setattr(
        macos_audio, "helper_path", lambda: tmp_path / "bin" / "helper"
    )
    monkeypatch.setattr(macos_audio.shutil, "which", lambda name: "/usr/bin/swiftc")
    compiles = []

    def fake_run(cmd, **kw):
        compiles.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"\xcf\xfa\xed\xfe fake")
        return FakeProc()

    monkeypatch.setattr(macos_audio.subprocess, "run", fake_run)
    macos_audio.ensure_helper()
    fake_src.write_text("// helper v2")
    macos_audio.ensure_helper()
    assert len(compiles) == 2


def test_ensure_helper_no_swiftc(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(macos_audio, "helper_path", lambda: tmp_path / "helper")
    monkeypatch.setattr(macos_audio.shutil, "which", lambda name: None)
    with pytest.raises(MacosAudioError, match="xcode-select --install"):
        macos_audio.ensure_helper()


# ---------- create_jarvis_multioutput ----------

def test_create_multioutput_members(helper_ok):
    info = create_jarvis_multioutput()
    # Master = current default output (physical), then the loopback.
    assert info["members"] == ["uid.speakers", "uid.blackhole"]
    assert info["name"] == MOD_NAME


def test_create_multioutput_default_is_loopback(helper_ok, monkeypatch):
    # Broken setup: output routed directly to BlackHole → pick the first
    # physical output as master instead.
    def fake_run(cmd, **kw):
        if cmd[1] == "get-default":
            return FakeProc("uid.blackhole\tBlackHole 2ch")
        return FakeProc(_HELPER_RESPONSES[cmd[1]])

    monkeypatch.setattr(macos_audio.subprocess, "run", fake_run)
    info = create_jarvis_multioutput()
    assert info["members"][0] == "uid.speakers"
    assert "uid.blackhole" in info["members"]


def test_create_multioutput_skips_aggregates(helper_ok, monkeypatch):
    # A hand-made Multi-Output Device (aggregate) must never become the
    # master subdevice of our MOD (nested aggregates break routing).
    def fake_run(cmd, **kw):
        if cmd[1] == "get-default":
            return FakeProc("uid.usermod\tDispositivo de salida múltiple")
        if cmd[1] == "list":
            return FakeProc("\n".join([
                "output\tuid.usermod\tDispositivo de salida múltiple\tdefault\taggregate",
                "inout\tuid.blackhole\tBlackHole 2ch\t-\tphysical",
                "output\tuid.speakers\tMacBook Air Speakers\t-\tphysical",
                "input\tuid.mic\tMacBook Air Microphone\t-\tphysical",
            ]))
        return FakeProc(_HELPER_RESPONSES[cmd[1]])

    monkeypatch.setattr(macos_audio.subprocess, "run", fake_run)
    info = create_jarvis_multioutput()
    assert info["members"][0] == "uid.speakers"
    assert "uid.usermod" not in info["members"]
    assert "uid.blackhole" in info["members"]


def test_create_multioutput_no_loopback(helper_ok, monkeypatch):
    def fake_run(cmd, **kw):
        if cmd[1] == "get-default":
            return FakeProc("uid.speakers\tMacBook Air Speakers")
        if cmd[1] == "list":
            return FakeProc("output\tuid.speakers\tMacBook Air Speakers\tdefault")
        return FakeProc("ok")

    monkeypatch.setattr(macos_audio.subprocess, "run", fake_run)
    with pytest.raises(MacosAudioError, match="blackhole-2ch"):
        create_jarvis_multioutput()


# ---------- SessionOutputSwitcher ----------

def test_switcher_start_stop_restores(helper_ok, capsys):
    sw = SessionOutputSwitcher()
    assert sw.start() is True
    assert sw.active is True
    # The last command issued was set-default to the MOD.
    last = helper_ok[-1]
    assert last[1] == "set-default"
    sw.stop()
    texts = capsys.readouterr().out
    assert "restored" in texts
    assert sw.active is False
    # The restore went back to the original output.
    last = helper_ok[-1]
    assert last[1] == "set-default" and last[2] == "uid.speakers"


def test_switcher_stop_is_idempotent(helper_ok):
    sw = SessionOutputSwitcher()
    sw.start()
    sw.stop()
    sw.stop()  # must not raise nor issue a second restore
    assert sw.active is False
    set_defaults = [c for c in helper_ok if len(c) > 1 and c[1] == "set-default"]
    assert len(set_defaults) == 2  # one switch + one restore


def test_switcher_stops_on_exception(helper_ok):
    sw = SessionOutputSwitcher()
    sw.start()
    try:
        raise RuntimeError("simulated crash / Ctrl+C")
    except RuntimeError:
        pass
    finally:
        sw.stop()
    assert sw.active is False
    last = helper_ok[-1]
    assert last[1] == "set-default" and last[2] == "uid.speakers"


def test_switcher_disabled_is_noop(helper_ok):
    sw = SessionOutputSwitcher(enabled=False)
    assert sw.start() is False
    assert sw.active is False
    sw.stop()  # must not raise
    assert helper_ok == []  # helper never invoked


def test_switcher_installs_and_removes_signal_handlers(helper_ok):
    import signal as _signal

    sw = SessionOutputSwitcher()
    assert sw.start() is True
    # SIGTERM/SIGHUP now restore-and-die instead of the default kill.
    assert _signal.getsignal(_signal.SIGTERM) not in (_signal.SIG_DFL, None)
    sw.stop()
    # Handlers are back to default after a clean stop.
    assert _signal.getsignal(_signal.SIGTERM) == _signal.SIG_DFL


def test_switcher_does_not_clobber_existing_handlers(helper_ok):
    import signal as _signal

    def my_handler(signum, frame):  # pragma: no cover
        pass

    old = _signal.signal(_signal.SIGTERM, my_handler)
    try:
        sw = SessionOutputSwitcher()
        sw.start()
        assert _signal.getsignal(_signal.SIGTERM) is my_handler
        sw.stop()
        assert _signal.getsignal(_signal.SIGTERM) is my_handler
    finally:
        _signal.signal(_signal.SIGTERM, old)


def test_switcher_already_on_mod(helper_ok, monkeypatch):
    def fake_run(cmd, **kw):
        if cmd[1] == "get-default":
            return FakeProc(f"{macos_audio.MOD_UID}\t{MOD_NAME}")
        return FakeProc(_HELPER_RESPONSES[cmd[1]])

    monkeypatch.setattr(macos_audio.subprocess, "run", fake_run)
    sw = SessionOutputSwitcher()
    assert sw.start() is False  # already switched → nothing to do
    assert sw.active is False


def test_switcher_failure_never_raises(monkeypatch, tmp_path: Path, capsys):
    _patch_helper(monkeypatch, tmp_path,
                  lambda cmd, **kw: (_ for _ in ()).throw(MacosAudioError("helper exploded")))
    sw = SessionOutputSwitcher()
    assert sw.start() is False  # contained
    assert "Recording continues" in capsys.readouterr().out
    sw.stop()  # no-op, must not raise


def test_switcher_restore_failure_is_contained(monkeypatch, tmp_path: Path, capsys):
    calls: list[str] = []

    def fake_run(cmd, **kw):
        calls.append(cmd[1])
        if cmd[1] == "set-default" and len(cmd) > 2 and cmd[2] == "uid.speakers":
            return FakeProc(returncode=1, stderr="error: cannot restore")
        return FakeProc(_HELPER_RESPONSES.get(cmd[1], "ok"))

    _patch_helper(monkeypatch, tmp_path, fake_run)
    sw = SessionOutputSwitcher()
    sw.start()
    sw.stop()  # restore fails → warns, does not raise
    out = capsys.readouterr().out
    assert "Could not restore" in out


def test_switcher_rebuilds_mod_around_current_output(helper_ok):
    # A stale MOD (built when other outputs were active) must not be reused:
    # start() destroys it first, then creates it around the current output.
    sw = SessionOutputSwitcher()
    assert sw.start() is True
    verbs = [c[1] for c in helper_ok]
    assert verbs.index("destroy-multioutput") < verbs.index("create-multioutput")
    create = next(c for c in helper_ok if c[1] == "create-multioutput")
    assert create[create.index("--add") + 1] == "uid.speakers"
    sw.stop()


def test_switcher_already_on_mod_does_not_destroy(helper_ok, monkeypatch):
    # Another session is recording through the MOD → leave it alone.
    monkeypatch.setitem(_HELPER_RESPONSES, "get-default", f"{macos_audio.MOD_UID}\t{MOD_NAME}")
    sw = SessionOutputSwitcher()
    assert sw.start() is False
    assert all(c[1] != "destroy-multioutput" for c in helper_ok)
