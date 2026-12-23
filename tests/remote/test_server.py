"""HTTP server: upload/commit, auth, Host/Origin guards, viewer paths."""

import json
import socket
from pathlib import Path

import httpx
import pytest

pytest.importorskip("jinja2")
pytest.importorskip("markdown_it")

from jarvis.config import Config  # noqa: E402
from jarvis.remote.protocol import build_manifest  # noqa: E402
from jarvis.remote.server import App, serve  # noqa: E402
from jarvis.remote.settings import ServerSettings  # noqa: E402

SID = "session_20261228_101500"
TOKEN = "t0k"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def srv(tmp_path):
    cfg = Config()
    cfg.paths.sessions_dir = tmp_path / "sessions"
    cfg.paths.sessions_dir.mkdir()
    cfg.export.obsidian.vault_path = str(tmp_path / "vault")
    from jarvis.people import Person, save_people

    cfg.paths.people_file = tmp_path / "people.toml"  # never the user's real catalog
    cfg.speakers.me = "Mateo"
    cfg.diarize.voiceid.store_dir = tmp_path / "voices"  # never the user's real prints
    save_people({
        "calen-tilling": Person(slug="calen-tilling", canonical="Calen Tilling"),
        "gonzalo": Person(slug="gonzalo", canonical="Gonzalo", aliases=["Gera"]),
        "jake-a": Person(slug="jake-a", canonical="Jake Adams"),
        "jake-b": Person(slug="jake-b", canonical="Jake Brown"),
    }, cfg.paths.people_file)
    (tmp_path / "vault" / "Jarvis").mkdir(parents=True)
    (tmp_path / "vault" / "Index.md").write_text("# Hi [[Note]]\n<script>x</script>")
    (tmp_path / "vault" / "Jarvis" / "Note.md").write_text("back to [[Index]]")
    (tmp_path / "secret.txt").write_text("nope")
    settings = ServerSettings(bind=["127.0.0.1"], port=_free_port(), token=TOKEN,
                              queue_dir=tmp_path / "q", min_free_gb=0,
                              tailscale_socket=tmp_path / "no.sock")
    app = App(settings, cfg_loader=lambda: cfg)
    app.resolve_network()
    servers = serve(app)  # worker NOT started: jobs stay queued
    base = f"http://127.0.0.1:{settings.port}"
    yield app, base, cfg, tmp_path
    for s in servers:
        s.shutdown()
    app.store.close()


def _pack(tmp_path: Path) -> Path:
    d = tmp_path / "client" / SID
    d.mkdir(parents=True)
    (d / f"{SID}.json").write_text(json.dumps({"metadata": {"meeting_title": "T"}}))
    (d / f"{SID}.others.flac").write_bytes(b"fLaC" + b"\0" * 100)
    m = build_manifest(d, session_id=SID, client_host="mac", started_at="x", language="en")
    (d / "manifest.json").write_text(m.to_json())
    return d


def test_upload_commit_enqueues_and_is_idempotent(srv):
    app, base, cfg, tmp = srv
    d = _pack(tmp)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    for f in (f"{SID}.json", f"{SID}.others.flac"):
        r = httpx.put(f"{base}/api/sessions/{SID}/files/{f}", content=(d / f).read_bytes(), headers=auth)
        assert r.status_code == 201
    manifest = (d / "manifest.json").read_bytes()
    r = httpx.post(f"{base}/api/sessions/{SID}/commit", content=manifest, headers=auth)
    assert r.status_code == 202, r.text
    assert (cfg.paths.sessions_dir / SID / f"{SID}.others.flac").exists()
    jobs = app.store.jobs(session_id=SID)
    assert [(j.action, j.args) for j in jobs] == [("transcribe", {"lang": "en"})]
    # retry of the same commit: accepted, nothing duplicated
    r = httpx.post(f"{base}/api/sessions/{SID}/commit", content=manifest, headers=auth)
    assert r.status_code == 202 and r.json()["already"]
    assert len(app.store.jobs(session_id=SID)) == 1


def test_commit_rejects_bad_checksum(srv):
    app, base, cfg, tmp = srv
    d = _pack(tmp)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    httpx.put(f"{base}/api/sessions/{SID}/files/{SID}.json", content=(d / f"{SID}.json").read_bytes(), headers=auth)
    httpx.put(f"{base}/api/sessions/{SID}/files/{SID}.others.flac", content=b"corrupted", headers=auth)
    r = httpx.post(f"{base}/api/sessions/{SID}/commit", content=(d / "manifest.json").read_bytes(), headers=auth)
    assert r.status_code == 409 and r.json()["files"]
    assert not (cfg.paths.sessions_dir / SID).exists()
    assert app.store.jobs(session_id=SID) == []


def test_auth_guards(srv):
    app, base, cfg, tmp = srv
    assert httpx.get(f"{base}/api/health").status_code == 401
    assert httpx.get(f"{base}/api/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert httpx.put(f"{base}/api/sessions/{SID}/files/evil.sh", content=b"x",
                     headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 400
    assert httpx.get(f"{base}/", headers={"Host": "evil.example"}).status_code == 421
    assert httpx.get(f"{base}/").status_code == 200
    # POST without a same-origin header is refused (CSRF guard)
    assert httpx.post(f"{base}/queue/pause").status_code == 403
    assert httpx.post(f"{base}/queue/pause", headers={"Origin": "http://evil.example"}).status_code == 403
    r = httpx.post(f"{base}/queue/pause", headers={"Origin": base})
    assert r.status_code == 303 and app.store.is_paused()


def test_vault_viewer_escapes_and_confines(srv):
    app, base, cfg, tmp = srv
    r = httpx.get(f"{base}/vault/Index.md")
    assert r.status_code == 200
    assert "<script>x</script>" not in r.text and "&lt;script&gt;" in r.text
    assert 'href="/vault/Jarvis/Note.md"' in r.text
    for bad in ("/vault/../secret.txt", "/vault/_raw/../secret.txt", "/vault/_raw/..%2Fsecret.txt",
                "/vault/_raw/%2E%2E/secret.txt"):
        r = httpx.get(base + bad)
        assert "nope" not in r.text and r.status_code in (200, 404), bad
    note = httpx.get(f"{base}/vault/Jarvis/Note.md").text
    assert "Enlaces entrantes" in note and 'href="/vault/Index.md">Index<' in note


def test_vault_note_times_play_the_meeting(srv):
    app, base, cfg, tmp = srv
    sid = "session_20260101_100000"
    note = tmp / "vault" / "Jarvis" / "Meeting.md"
    note.write_text(f'---\nsession_id: "{sid}"\n---\n## Transcript\n\n'
                    "> [!example]- Transcript\n> `[00:01:05]` **Ana**: hola\n")
    r = httpx.get(f"{base}/vault/Jarvis/Meeting.md").text
    assert 'class="ts"' not in r and "data-sync" not in r        # no audio on the server: plain text
    cfg.paths.audio_archive_dir = None                            # never the user's real archive
    sdir = cfg.paths.sessions_dir / sid
    sdir.mkdir()
    (sdir / f"{sid}.json").write_text("{}")
    (sdir / f"{sid}.others.flac").write_bytes(b"fLaC" + bytes(64))
    r = httpx.get(f"{base}/vault/Jarvis/Meeting.md").text
    assert f'src="/session/{sid}/audio/others"' in r and "/audio/mic" not in r
    assert 'class="ts" data-t="65"' in r


# ---------- deleting a session ----------

from jarvis.remote import client  # noqa: E402
from jarvis.remote.pipeline import SessionBusy, delete_session  # noqa: E402
from jarvis.remote.settings import ClientSettings  # noqa: E402
from jarvis.remote.store import J_RUNNING  # noqa: E402

AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _upload(base, d):
    for f in (f"{SID}.json", f"{SID}.others.flac"):
        httpx.put(f"{base}/api/sessions/{SID}/files/{f}", content=(d / f).read_bytes(), headers=AUTH)
    return httpx.post(f"{base}/api/sessions/{SID}/commit",
                      content=(d / "manifest.json").read_bytes(), headers=AUTH)


def test_delete_moves_to_trash_and_blocks_reupload(srv):
    app, base, cfg, tmp = srv
    d = _pack(tmp)
    assert _upload(base, d).status_code == 202
    archive = tmp / "archive"
    cfg.paths.audio_archive_dir = archive
    (archive / "2026-12" / SID).mkdir(parents=True)
    (archive / "2026-12" / SID / f"{SID}.mic.opus").write_bytes(b"x")

    # The web form needs a same-origin POST (CSRF guard).
    r = httpx.post(f"{base}/session/{SID}/delete", headers={"Origin": base})
    assert r.status_code == 303
    assert not (cfg.paths.sessions_dir / SID).exists()
    trashed = list((cfg.paths.sessions_dir / ".trash").iterdir())
    assert len(trashed) == 1 and (trashed[0] / f"{SID}.others.flac").exists()
    assert list((archive / ".trash").iterdir())[0].joinpath(f"{SID}.mic.opus").exists()
    assert app.store.jobs(session_id=SID) == [] and app.store.session_origin(SID) is None
    assert SID not in httpx.get(f"{base}/").text

    # A client retry must not bring it back.
    assert _upload(base, d).status_code == 410
    view = httpx.get(f"{base}/api/sessions", params={"origin": "mac"}, headers=AUTH).json()
    assert view["deleted"] == [SID] and view["sessions"] == []


def test_delete_refused_while_a_job_runs(srv):
    app, base, cfg, tmp = srv
    assert _upload(base, _pack(tmp)).status_code == 202
    job = app.store.claim_next()
    assert job.state == J_RUNNING
    with pytest.raises(SessionBusy):
        delete_session(cfg, app.store, SID)
    r = httpx.post(f"{base}/session/{SID}/delete", headers={"Origin": base})
    assert r.status_code == 409
    assert (cfg.paths.sessions_dir / SID).exists()


def test_agent_drops_outbox_copy_of_deleted_session(tmp_path, monkeypatch):
    outbox = tmp_path / "outbox"
    kept, gone = outbox / "session_20261201_090000", outbox / SID
    for d in (kept, gone):
        d.mkdir(parents=True)
        (d / "client_state.json").write_text(json.dumps({"state": "sent"}))
    s = ClientSettings(server_url="http://x", token="t", outbox_dir=outbox)
    monkeypatch.setattr(client, "push_pending", lambda s, printer: 0)
    monkeypatch.setattr(client, "fetch_server_view",
                        lambda s, origin=None: {"sessions": [], "deleted": [SID]})
    client.agent_tick(s, printer=lambda *_: None)
    assert kept.exists() and not gone.exists()


# ---------- organize page (/organize-vault, step 1) ----------


def _hub(cfg, name="Ops Follow-up"):
    from jarvis.export_obsidian import resolve_paths

    d = resolve_paths(cfg).workstreams_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.md").write_text(f"---\ntype: workstream\n---\n# {name}\n- **Purpose:** x\n")


def test_organize_page_and_manual_assign(srv, monkeypatch):
    from jarvis.obsidian.index import MeetingRef
    from jarvis.pipelines import workstream

    app, base, cfg, tmp = srv
    _hub(cfg)
    ref = MeetingRef(session_id=SID, date="2026-12-28", started_at="", duration_s=60,
                     title="Weekly sync", wikilink_target="Weekly sync", participants=["Calen"])
    monkeypatch.setattr(workstream, "organize_overview",
                        lambda cfg: {"hubs": {"Ops Follow-up": 3}, "unassigned": [ref]})
    html = httpx.get(f"{base}/organize").text
    assert "Weekly sync" in html and f'name="ws_{SID}"' in html
    assert "Asignar automáticamente (1)" in html

    origin = {"Origin": base}
    r = httpx.post(f"{base}/organize/assign", data={f"ws_{SID}": "Made Up"}, headers=origin)
    assert r.status_code == 400 and app.store.jobs(session_id=SID) == []
    r = httpx.post(f"{base}/organize/assign", data={f"ws_{SID}": "Ops Follow-up"}, headers=origin)
    assert r.status_code == 303
    [job] = app.store.jobs(session_id=SID)
    assert (job.action, job.args) == ("set_workstream", {"workstream": "Ops Follow-up"})
    assert "en cola" in httpx.get(f"{base}/organize").text

    r = httpx.post(f"{base}/organize/auto", headers=origin)
    assert r.status_code == 303
    assert [j.action for j in app.store.jobs(session_id="vault")] == ["organize"]

    # After a run, each meeting says what the automatic pass concluded.
    job = app.store.claim_next()
    while job.action != "organize":
        app.store.finish_job(job.id, "done")
        job = app.store.claim_next()
    app.store.finish_job(job.id, "done", result={
        "assigned": 0, "left": 1, "outcomes": {SID: "unsure:Daily Ops"}})
    html = httpx.get(f"{base}/organize").text
    assert "dudoso: ¿Daily Ops?" in html and "no encajaban con seguridad" in html


def test_organize_unassigned_files_only_confident_picks(tmp_path, monkeypatch):
    import types

    from jarvis import export_obsidian
    from jarvis.config import Config
    from jarvis.llm.mock import MockLLMClient
    from jarvis.obsidian.index import MeetingRef
    from jarvis.pipelines import workstream

    cfg = Config()
    cfg.paths.sessions_dir = tmp_path / "sessions"
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    (ws_dir / "Ops Follow-up.md").write_text("# Ops Follow-up\n- **Purpose:** Calen follow-up\n")
    monkeypatch.setattr(export_obsidian, "resolve_paths",
                        lambda cfg: types.SimpleNamespace(workstreams_dir=ws_dir))
    ids = ["session_20261201_090000", "session_20261202_090000", "session_20261203_090000"]
    refs = []
    for i, sid in enumerate(ids):
        d = cfg.paths.sessions_dir / sid
        d.mkdir(parents=True)
        (d / f"{sid}.json").write_text(json.dumps({"metadata": {"meeting_title": f"M{i}"}}))
        if i < 2:  # the last one has no summary yet
            (d / f"{sid}.summary.md").write_text("Calen and me reviewed the OPS plan.")
        refs.append(MeetingRef(session_id=sid, date="", started_at="", duration_s=0,
                               title=f"M{i}", wikilink_target=f"M{i}"))
    monkeypatch.setattr(workstream, "organize_overview",
                        lambda cfg: {"hubs": {}, "unassigned": refs})
    # ids[0]: three agreeing answers → filed. ids[1]: the model flips → left
    # as "unsure" (no 3rd call). ids[2]: no summary → never asked.
    answers = ["Ops Follow-up"] * 3 + ["Ops Follow-up", "NONE"]
    client = MockLLMClient(responses=answers)
    res = workstream.organize_unassigned(cfg, client=client, printer=lambda *_: None)
    assert res == {"assigned": {ids[0]: "Ops Follow-up"}, "left": [ids[1], ids[2]],
                   "outcomes": {ids[0]: "assigned:Ops Follow-up", ids[1]: "unsure:Ops Follow-up",
                                ids[2]: "no_summary"},
                   "suggestions": []}  # fewer than 3 left → nothing to group
    meta = json.loads((cfg.paths.sessions_dir / ids[0] / f"{ids[0]}.json").read_text())["metadata"]
    assert meta["workstream"] == "Ops Follow-up"


def test_suggest_new_workstreams_keeps_only_valid_groups():
    from jarvis.llm.mock import MockLLMClient
    from jarvis.pipelines.workstream import suggest_new_workstreams

    ids = [f"session_2026120{i}_090000" for i in range(1, 6)]
    meetings = [{"session_id": s, "date": "", "title": "Hybrid", "participants": ["Gonzalo"],
                 "summary": "site rollout"} for s in ids]
    reply = json.dumps({"workstreams": [
        {"name": "Site Rollout", "project": "EDI-Bus", "purpose": "Fix site rollouts",
         "core_people": ["Gonzalo", "Calen"], "cadence": "ad hoc", "meetings": ids[:3]},
        {"name": "Daily Ops", "meetings": ids[3:]},                      # existing name
        {"name": "Too Small", "meetings": ids[3:]},                      # < 3 meetings
        {"name": "Bad/Name", "meetings": ids},                           # unsafe name
        {"name": "Ghosts", "project": "Nope", "meetings": ["session_20990101_000000"] * 3},
    ]})
    out = suggest_new_workstreams(MockLLMClient(responses=["```json\n" + reply + "\n```"]),
                                  existing=["Daily Ops"], projects=["EDI-Bus"],
                                  meetings=meetings, printer=lambda *_: None)
    assert [w["name"] for w in out] == ["Site Rollout"]
    assert out[0]["project"] == "EDI-Bus" and out[0]["meetings"] == ids[:3]


def test_create_workstream_hub_matches_existing_format_and_never_overwrites(tmp_path):
    from jarvis.pipelines.workstream import create_workstream_hub, workstream_catalog

    kw = dict(name="Site Rollout", project="EDI-Bus", purpose="Fix site rollouts.",
              core_people=["Gonzalo", "Calen Tilling"], cadence="ad hoc")
    p = create_workstream_hub(tmp_path, **kw)
    text = p.read_text()
    assert text.startswith('---\ntype: workstream\nproject: "[[EDI-Bus]]"\ntags: [workstream]\n---')
    assert "- **Core people:** [[Gonzalo]], [[Calen Tilling]]" in text
    assert "Site Rollout" in workstream_catalog(tmp_path)
    with pytest.raises(FileExistsError):
        create_workstream_hub(tmp_path, **kw)
    with pytest.raises(ValueError):
        create_workstream_hub(tmp_path, **{**kw, "name": "a:b"})


def test_organize_create_from_suggestion(srv):
    from jarvis.export_obsidian import resolve_paths

    app, base, cfg, tmp = srv
    _hub(cfg)
    paths = resolve_paths(cfg)
    paths.projects_dir.mkdir(parents=True, exist_ok=True)
    for p in ("Customer Portal", "EDI-Bus"):
        (paths.projects_dir / f"{p}.md").write_text(f"# {p}\n")
    other = "session_20261229_101500"
    job_id, _ = app.store.enqueue("vault", "organize")
    app.store.claim_next()
    app.store.finish_job(job_id, "done", result={"assigned": 0, "left": 2, "outcomes": {}, "suggestions": [
        {"name": "Site Rollout", "project": "Customer Portal", "purpose": "p",
         "core_people": ["Gonzalo"], "cadence": "ad hoc", "meetings": [SID, other]}]})
    origin = {"Origin": base}
    html = httpx.get(f"{base}/organize").text
    assert '<option value="Customer Portal" selected>' in html and 'name="purpose"' in html
    assert '<option value="Calen Tilling">' in html  # people catalog for the picker
    assert '<option value="Mateo">' in html         # you (speakers.me) are pickable too

    def post(**over):
        form = {"n": "0", "name": "Site Rollouts", "project": "EDI-Bus",
                "purpose": "Site rollouts across Salesforce and NetSuite",
                "core_people": "gera, calen, Gonzalo, Jake, Nadia Pérez", "cadence": "weekly",
                "meeting": [SID]}
        form.update(over)
        return httpx.post(f"{base}/organize/create", data=form, headers=origin)

    assert post(n="7").status_code == 400                                   # unknown suggestion
    assert post(project="Made Up").status_code == 400                       # project not in vault
    assert post(meeting=["session_20990101_000000"]).status_code == 400     # not in the suggestion
    assert post(meeting=[]).status_code == 400                              # nothing ticked
    assert not paths.workstreams_dir.joinpath("Site Rollouts.md").exists()

    r = post()
    assert r.status_code == 303, r.text   # edited fields, `other` unticked
    text = (paths.workstreams_dir / "Site Rollouts.md").read_text()
    assert 'project: "[[EDI-Bus]]"' in text
    # alias and unique first name → catalog names; duplicates dropped; an
    # ambiguous first name ("Jake": two people) and a new person stay as typed.
    assert "- **Core people:** [[Gonzalo]], [[Calen Tilling]], [[Jake]], [[Nadia Pérez]]" in text
    assert "across Salesforce and NetSuite" in text and "**Cadence:** weekly" in text
    [job] = app.store.jobs(session_id=SID)
    assert (job.action, job.args) == ("set_workstream", {"workstream": "Site Rollouts"})
    assert app.store.jobs(session_id=other) == []
    assert post().status_code == 400   # the hub exists now: never overwritten


def test_match_existing_person():
    from jarvis.people import Person, match_existing_person

    people = {
        "c": Person(slug="c", canonical="Calen Tilling"),
        "g": Person(slug="g", canonical="Gonzalo", aliases=["Gera"]),
        "a": Person(slug="a", canonical="Jake Adams"),
        "b": Person(slug="b", canonical="Jake Brown"),
        "l": Person(slug="l", canonical="Lucía Gómez"),
    }
    assert match_existing_person("calen tilling", people) == "Calen Tilling"
    assert match_existing_person("GERA", people) == "Gonzalo"           # alias
    assert match_existing_person("Calen", people) == "Calen Tilling"    # unique first name
    assert match_existing_person("lucia", people) == "Lucía Gómez"     # accents folded
    assert match_existing_person("Jake", people) == ""                  # ambiguous
    assert match_existing_person("Calen Smith", people) == ""           # full new name
    assert match_existing_person("", people) == ""


# ---------- voice prints: rebuild button + guard ----------


def _voices(store_dir, slugs):
    import numpy as np

    from jarvis.voiceid import VoiceStore

    st = VoiceStore(store_dir).load()
    for slug in slugs:
        st.enroll(slug, np.ones(4, dtype=np.float32), model="pyannote/embedding")
    st.save()


def test_learn_voices_button_enqueues_global_job(srv):
    app, base, cfg, tmp = srv
    _voices(cfg.diarize.voiceid.store_dir, ["gonzalo"])
    html = httpx.get(f"{base}/label").text
    assert "1 personas tienen huella" in html and "Reconstruir huellas de voz" in html
    assert httpx.post(f"{base}/voices/learn", headers={"Origin": base}).status_code == 303
    assert [j.action for j in app.store.jobs(session_id="vault")] == ["learn_voices"]
    # The per-session action form can no longer start it under a session id.
    r = httpx.post(f"{base}/session/{SID}/action", data={"action": "learn_voices"},
                   headers={"Origin": base})
    assert r.status_code == 400


def test_learn_voices_refuses_to_drop_prints_and_backs_up(srv, monkeypatch):
    import numpy as np

    from jarvis import voiceid
    from jarvis.remote import tasks
    from jarvis.voiceid import LearnStats, VoiceStore

    app, base, cfg, tmp = srv
    sd = cfg.diarize.voiceid.store_dir
    _voices(sd, ["gonzalo", "calen-tilling"])
    monkeypatch.setattr(tasks, "setup_cuda_libs", lambda: None)

    def fake_learn(keep):
        def run(cfg, rebuild, people, printer):
            st = VoiceStore(sd).load()
            st.clear()
            for slug in keep:
                st.enroll(slug, np.full(4, 2, dtype=np.float32), model="pyannote/embedding")
            return st, LearnStats(sessions_used=len(keep))
        return run

    # Archive disk unplugged → only Gonzalo's sessions have audio: refuse.
    monkeypatch.setattr(voiceid, "learn_from_sessions", fake_learn(["gonzalo"]))
    with pytest.raises(tasks.TaskError, match="drop 1"):
        tasks.do_learn_voices(cfg, "vault", {})
    assert set(VoiceStore(sd).load().entries) == {"gonzalo", "calen-tilling"}
    assert not list(sd.parent.glob("voices.bak-*"))

    # Everyone still there (+1): saved, previous store kept as a backup.
    monkeypatch.setattr(voiceid, "learn_from_sessions",
                        fake_learn(["gonzalo", "calen-tilling", "jake-a"]))
    res = tasks.do_learn_voices(cfg, "vault", {})
    assert res["people"] == 3 and res["before"] == 2
    assert set(VoiceStore(sd).load().entries) == {"gonzalo", "calen-tilling", "jake-a"}
    [bak] = sd.parent.glob("voices.bak-*")
    assert set(VoiceStore(bak).load().entries) == {"gonzalo", "calen-tilling"}


def test_session_notes_are_saved_shown_and_can_resummarize(srv):
    app, base, cfg, tmp = srv
    sdir = cfg.paths.sessions_dir / SID
    sdir.mkdir()
    (sdir / f"{SID}.json").write_text(json.dumps({"metadata": {"meeting_title": "T"}}))
    hdr = {"Origin": base}
    r = httpx.post(f"{base}/session/{SID}/notes", headers=hdr,
                   data={"notes": "### Budget\r\n<b>ask</b> Bob", "resummarize": "1"})
    assert r.status_code == 303
    assert (sdir / f"{SID}.notes.md").read_text() == "### Budget\n<b>ask</b> Bob\n"
    assert [j.action for j in app.store.jobs(session_id=SID)] == ["summarize"]
    html = httpx.get(f"{base}/session/{SID}").text
    assert "&lt;b&gt;ask&lt;/b&gt; Bob" in html  # escaped, never rendered as HTML
    assert httpx.post(f"{base}/session/{SID}/notes", headers=hdr,
                      data={"notes": "x" * 20_001}).status_code == 413
    httpx.post(f"{base}/session/{SID}/notes", headers=hdr, data={"notes": "  "})
    assert not (sdir / f"{SID}.notes.md").exists()
    assert len(app.store.jobs(session_id=SID)) == 1  # no checkbox, no new job


def test_import_a_recording_from_the_panel(srv):
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    app, base, cfg, tmp = srv
    cfg.paths.sessions_dir = tmp / "fresh" / "sessions"  # a fresh install: not created yet
    mp3 = tmp / "rec.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=2",
                    "-ac", "2", "-ar", "44100", str(mp3)], check=True)
    assert "Importar una grabación" in httpx.get(base + "/").text
    hdr = {"Origin": base}
    r = httpx.post(f"{base}/import", params={"title": "Llamada", "lang": "es", "name": "rec.mp3"},
                   content=mp3.read_bytes(), headers=hdr)
    assert r.status_code == 201, r.text
    sid = r.json()["url"].rsplit("/", 1)[1]
    sdir = cfg.paths.sessions_dir / sid
    meta = json.loads((sdir / f"{sid}.json").read_text())["metadata"]
    assert meta["meeting_title"] == "Llamada" and meta["language"] == "es"
    assert 1.9 < meta["duration_s"] < 2.1  # 16 kHz mono PCM16
    [job] = app.store.jobs(session_id=sid)
    assert job.action == "transcribe" and job.args == {"lang": "es"}
    # Not audio: refused, nothing left behind.
    bad = httpx.post(f"{base}/import", params={"lang": "es"}, content=b"hello", headers=hdr)
    assert bad.status_code == 400
    assert not any((cfg.paths.sessions_dir / ".incoming").glob("session_*"))
    assert httpx.post(f"{base}/import", params={"lang": "es"}, content=b"x",
                      headers={"Origin": "http://evil"}).status_code == 403


def test_session_page_offers_a_share_message(srv):
    app, base, cfg, tmp = srv
    sdir = cfg.paths.sessions_dir / SID
    sdir.mkdir()
    (sdir / f"{SID}.json").write_text(json.dumps({"metadata": {"meeting_title": "Plan Q1"}}))
    assert "share-doc" not in httpx.get(f"{base}/session/{SID}").text    # nothing to share yet
    (sdir / f"{SID}.summary.md").write_text("We agreed on the **plan**. <img src=x onerror=alert(1)>\n")
    (sdir / f"{SID}.decisions.json").write_text(json.dumps(
        [{"id": "d1", "text": "Ship in March <script>", "owner": "Ana"}]))
    (sdir / f"{SID}.action_items.json").write_text(json.dumps(
        [{"id": "a1", "task": "Book the room", "assignee": "Luis", "due": "2027-01-10"}, {"id": "a2"}]))
    (sdir / f"{SID}.md").write_text("## Transcript\n\n`[00:00:01]` **Ana**: hi\n"
                                    "`[00:00:04]` **SPEAKER_02**: <b>yo</b>\n`[00:00:09]` **Luis**: ok\n")
    html = httpx.get(f"{base}/session/{SID}").text
    assert "<h2>Plan Q1</h2>" in html and "<p>2026-12-28 10:15<br><b>Asistentes:</b> Ana, Luis</p>" in html
    assert "We agreed on the <strong>plan</strong>." in html                  # the summary's Markdown, formatted
    assert "<img" not in html and "Ship in March &lt;script&gt; <i>(Ana)</i>" in html   # data never runs
    assert "<li><b>Luis:</b> Book the room <i>(para el 2027-01-10)</i></li>" in html
    assert "<b>SPEAKER_02</b>: &lt;b&gt;yo&lt;/b&gt;" in html                 # transcript, escaped
    assert 'href="mailto:?subject=Plan%20Q1"' in html

def test_correct_lines_in_the_panel(srv):
    app, base, cfg, tmp = srv
    sdir = cfg.paths.sessions_dir / SID
    sdir.mkdir()
    seg = {"lang": "en", "timestamp": "", "speaker": "others"}
    (sdir / f"{SID}.json").write_text(json.dumps({"metadata": {"meeting_title": "T"}, "segments": [
        {**seg, "speaker_id": "SPEAKER_00", "start": 1.0, "end": 2.0, "text": "Hello."},
        {**seg, "speaker_id": "SPEAKER_01", "start": 3.0, "end": 4.0, "text": "Wrong <b>person</b>."},
    ]}))
    (sdir / f"{SID}.speakers.toml").write_text('[speakers]\nSPEAKER_00 = "Ana"\nSPEAKER_01 = "Luis"\n')
    (sdir / f"{SID}.md").write_text("## Transcript\n")
    page = httpx.get(f"{base}/session/{SID}/transcript").text
    assert 'id="l1"' in page and "Wrong &lt;b&gt;person&lt;/b&gt;." in page and "Aplicar" not in page
    hdr = {"Origin": base}
    line = {"i": "1", "start": "3.0", "speaker": "Ana", "text": "Wrong  <b>person</b>.", "do": "save"}
    r = httpx.post(f"{base}/session/{SID}/line", headers=hdr, data=line)
    assert r.status_code == 303 and r.headers["location"].endswith("/transcript#l1")
    edits = json.loads((sdir / f"{SID}.edits.json").read_text())["lines"]
    assert edits == {"1": {"start": 3.0, "speaker": "Ana"}}             # same text after spacing: no text edit
    page = httpx.get(f"{base}/session/{SID}/transcript").text
    assert "(corregida)" in page and "Aplicar: rehacer el resumen y la nota" in page
    assert httpx.post(f"{base}/session/{SID}/line", headers=hdr,
                      data={**line, "start": "3.5"}).status_code == 409     # the transcript moved
    assert httpx.post(f"{base}/session/{SID}/line", headers=hdr, data={**line, "i": "7"}).status_code == 409
    httpx.post(f"{base}/session/{SID}/line", headers=hdr, data={**line, "do": "undo"})
    assert json.loads((sdir / f"{SID}.edits.json").read_text())["lines"] == {}
    from jarvis.remote.tasks import set_aside_labels
    assert ".edits.json" in " ".join(set_aside_labels(sdir, SID))           # re-transcribing sets them aside


def test_ask_a_meeting_in_the_panel(srv, monkeypatch):
    from jarvis.llm import LLMError
    from jarvis.llm.mock import MockLLMClient
    from jarvis.pipelines import ask

    app, base, cfg, tmp = srv
    sdir = cfg.paths.sessions_dir / SID
    sdir.mkdir()
    (sdir / f"{SID}.json").write_text(json.dumps({"metadata": {"meeting_title": "T"}, "segments": []}))
    assert 'id="ask-form"' not in httpx.get(f"{base}/session/{SID}").text        # no transcript, no box
    (sdir / f"{SID}.md").write_text("## Transcript\n**[00:01:05] Ana:** We ship on Friday.\n")
    (sdir / f"{SID}.notes.md").write_text("Budget is the open point.")
    sent: list[str] = []

    class Spy(MockLLMClient):
        def complete(self, prompt, **kw):
            sent.append(prompt)
            return super().complete(prompt, **kw)
    monkeypatch.setattr(ask, "make_client", lambda cfg: Spy(responses=["- Friday [00:01:05] <script>x</script>"]))
    hdr = {"Origin": base}
    r = httpx.post(f"{base}/session/{SID}/ask", headers=hdr, data={"question": "  When   do we ship? "})
    assert r.status_code == 303 and r.headers["location"].endswith(f"/session/{SID}#ask")
    assert "We ship on Friday." in sent[0] and "Budget is the open point." in sent[0]
    assert "QUESTION: When do we ship?\n\n" + ask.CITE_RULE in sent[0]
    page = httpx.get(f"{base}/session/{SID}").text
    assert ('<li>Friday <a href="#" class="ts" data-t="65" title="Escuchar desde aquí">[00:01:05]</a> '
            '&lt;script&gt;x&lt;/script&gt;</li>') in page and "When do we ship?" in page
    assert httpx.post(f"{base}/session/{SID}/ask", headers=hdr, data={"question": " "}).status_code == 400
    assert httpx.post(f"{base}/session/{SID}/ask", headers=hdr, data={"question": "x" * 1001}).status_code == 413
    assert httpx.post(f"{base}/session/{SID}/ask", data={"question": "no origin"}).status_code == 403

    def broken(cfg):
        raise LLMError("quota exceeded")
    monkeypatch.setattr(ask, "make_client", broken)
    httpx.post(f"{base}/session/{SID}/ask", headers=hdr, data={"question": "Who pays?"})
    page = httpx.get(f"{base}/session/{SID}").text
    assert "No se pudo responder: quota exceeded" in page
    assert page.index("Who pays?") < page.index("When do we ship?")                # newest first
