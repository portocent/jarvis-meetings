import json
import sys
import time

import pytest

from jarvis.remote import store as st
from jarvis.remote.protocol import Manifest, ProtocolError, build_manifest
from jarvis.remote.worker import Worker

SID = "session_20261201_100000"


@pytest.fixture
def store(tmp_path):
    s = st.Store(tmp_path / "jarvis.db")
    yield s
    s.close()


def test_claim_order_priority_then_age_one_at_a_time(store):
    a, _ = store.enqueue(SID, "transcribe")
    b, _ = store.enqueue(SID, "export")
    c, _ = store.enqueue(SID, "summarize", priority=5)
    assert store.claim_next().id == c
    assert store.claim_next() is None  # single worker: one running job
    store.finish_job(c, st.J_DONE)
    assert store.claim_next().id == a
    store.finish_job(a, st.J_DONE)
    assert store.claim_next().id == b


def test_enqueue_dedup(store):
    j1, c1 = store.enqueue(SID, "summarize")
    j2, c2 = store.enqueue(SID, "summarize")
    assert c1 and not c2 and j1 == j2
    store.claim_next()
    store.finish_job(j1, st.J_DONE)
    j3, c3 = store.enqueue(SID, "summarize")
    assert c3 and j3 != j1


def test_pause_recover_cancel(store):
    j, _ = store.enqueue(SID, "transcribe")
    store.set_paused(True)
    assert store.claim_next() is None
    store.set_paused(False)
    assert store.claim_next().id == j
    assert store.recover_running() == [j]
    assert store.get_job(j).state == st.J_QUEUED
    k, _ = store.enqueue(SID, "export")
    assert store.request_cancel(k).state == st.J_CANCELLED
    store.claim_next()
    assert store.request_cancel(j).cancel_requested


def test_manifest_roundtrip_and_validation(tmp_path):
    sid = "session_20261228_101500"
    (tmp_path / f"{sid}.mic.flac").write_bytes(b"abc")
    m = build_manifest(tmp_path, session_id=sid, client_host="mac", started_at="x", title="T")
    back = Manifest.from_json(m.to_json())
    assert back.files[0].name == f"{sid}.mic.flac" and back.title == "T"
    bad = json.loads(m.to_json())
    bad["files"][0]["name"] = "../../etc/passwd"
    with pytest.raises(ProtocolError):
        Manifest.from_dict(bad)
    bad = json.loads(m.to_json())
    bad["session_id"] = "session_x"
    with pytest.raises(ProtocolError):
        Manifest.from_dict(bad)


def _fake(code_by_action):
    def cmd(job):
        code = code_by_action.get(job.action, 0)
        script = (
            "import sys,time;"
            + ("time.sleep(30);" if code == "sleep" else "")
            + f"print('JARVIS_RESULT {{\"all_recognized\": true}}');sys.exit({0 if code == 'sleep' else code})"
        )
        return [sys.executable, "-c", script]
    return cmd


def _wait(pred, timeout=15):
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_worker_chains_and_retries(store, tmp_path):
    from jarvis.config import Config

    w = Worker(store, Config, tmp_path / "logs", auto_retries=1, poll_s=0.05,
               command=_fake({"export": 3}))
    w.start()
    try:
        store.enqueue(SID, "transcribe")
        # transcribe(all_recognized) -> summarize -> export (fails, 1 retry) -> failed
        assert _wait(lambda: len(store.jobs(session_id=SID)) == 4
                     and not store.jobs(states=st.ACTIVE))
        acts = [(j.action, j.state, j.attempt) for j in reversed(store.jobs(session_id=SID))]
        assert acts == [("transcribe", "done", 1), ("summarize", "done", 1),
                        ("export", "failed", 1), ("export", "failed", 2)]
    finally:
        w.stop()


def test_worker_cancel_kills_process(store, tmp_path):
    from jarvis.config import Config

    w = Worker(store, Config, tmp_path / "logs", poll_s=0.05, command=_fake({"transcribe": "sleep"}))
    w.start()
    try:
        j, _ = store.enqueue(SID, "transcribe")
        assert _wait(lambda: store.get_job(j).pid)
        store.request_cancel(j)
        assert _wait(lambda: store.get_job(j).state == st.J_CANCELLED)
    finally:
        w.stop()


def test_claim_can_leave_gpu_jobs_queued(store):
    t, _ = store.enqueue(SID, "transcribe", priority=5)
    s, _ = store.enqueue(SID, "summarize")
    assert store.claim_next(skip={"transcribe"}).id == s
    store.finish_job(s, st.J_DONE)
    assert store.claim_next(skip={"transcribe"}) is None
    assert store.claim_next().id == t


def test_transcriptions_wait_only_while_the_gpu_is_short(store, tmp_path):
    free = {"gb": 2.0}
    w = Worker(store, lambda: None, tmp_path / "logs", gpu_min_free_gb=6.0,
               gpu_free=lambda: free["gb"])
    assert not w._gpu_busy()  # nothing for the GPU in the queue: never asks
    store.enqueue(SID, "transcribe")
    assert w._gpu_busy() and w.gpu_wait == "2.0 GB libres de 6 GB"
    free["gb"] = 9.0
    assert w._gpu_busy()  # re-read at most every GPU_CHECK_S
    w._gpu_checked_at = float("-inf")
    assert not w._gpu_busy() and w.gpu_wait == ""
    free["gb"] = None  # unreadable GPU: never block
    w._gpu_checked_at = float("-inf")
    assert not w._gpu_busy()
