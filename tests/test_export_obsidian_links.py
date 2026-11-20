from pathlib import Path

from jarvis.export_obsidian import (
    _person_link,
    _read_topic_frontmatter_project,
    _render_context_line,
)
from jarvis.obsidian.index import _note_stems_by_session


def test_unknown_speaker_is_not_linked():
    assert _person_link("Unknown") == "Unknown"
    assert _person_link("Calen Tilling") == "[[Calen Tilling]]"


def test_context_line_links_day_and_projects():
    line = _render_context_line("session_20261117_100037", ["Customer Portal", "EDI-Bus"])
    assert line == "**Day:** [[2026-11-17]] · **Project:** [[Customer Portal]], [[EDI-Bus]]\n"
    assert _render_context_line("bad-id", []) == ""


def test_project_frontmatter_accepts_wikilink_form(tmp_path: Path):
    note = tmp_path / "T.md"
    note.write_text('---\ntype: topic\nproject: "[[Customer Portal|PT]]"\n---\n')
    assert _read_topic_frontmatter_project(note) == "Customer Portal"
    note.write_text("---\nproject: EDI-Bus\n---\n")
    assert _read_topic_frontmatter_project(note) == "EDI-Bus"


def test_renamed_note_is_found_by_session_id(tmp_path: Path):
    sub = tmp_path / "Daily Ops"
    sub.mkdir()
    (sub / "2026-06-18 Daily Ops working session.md").write_text(
        '---\ndate: 2026-06-18\nsession_id: "session_20260618_100038"\n---\n# x\n'
    )
    assert _note_stems_by_session(tmp_path) == {
        "session_20260618_100038": "2026-06-18 Daily Ops working session"
    }


def test_index_drops_sessions_without_note(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    import jarvis.storage
    from jarvis.obsidian.index import _load_meeting_index

    def entry(sid, title):
        return SimpleNamespace(session_id=sid, meeting_title=title, date="", started_at="",
                               duration_s=0, participants=[])

    monkeypatch.setattr(jarvis.storage, "list_sessions", lambda *a, **k: [
        entry("session_20260618_100038", "BIZSYS Team Stand-up"),
        entry("session_20260829_100000", "Test-Delete-This"),
        entry("session_20261117_100000", "New one"),
    ])
    (tmp_path / "2026-06-18 Daily Ops working session.md").write_text(
        'session_id: "session_20260618_100038"\n'
    )
    refs = _load_meeting_index(tmp_path, tmp_path / "people.toml", tmp_path,
                               also={"session_20261117_100000"})
    assert [r.wikilink_target for r in refs] == [
        "2026-06-18 Daily Ops working session",
        "2026-11-17 New one",
    ]


def test_recurring_title_inherits_latest_workstream():
    from jarvis.obsidian.index import MeetingRef, _inherit_workstreams

    def ref(sid, title, ws=""):
        return MeetingRef(session_id=sid, date="", started_at="", duration_s=0,
                          title=title, wikilink_target=title, workstream=ws)

    refs = [
        ref("session_20260908_1", "OPS - touchpoints", "Ops Follow-up"),
        ref("session_20261117_1", "OPS - Touchpoints"),
        ref("session_20261118_1", "(untitled - x)"),
        ref("session_20261119_1", "Something new"),
    ]
    _inherit_workstreams(refs)
    assert [r.workstream for r in refs] == ["Ops Follow-up", "Ops Follow-up", "", ""]


def test_context_line_and_hub_note(tmp_path: Path):
    from jarvis.export_obsidian import _upsert_workstream_note
    from jarvis.obsidian.index import MeetingRef

    line = _render_context_line("session_20261117_100037", [], "Ops Follow-up")
    assert line == "**Workstream:** [[Ops Follow-up]] · **Day:** [[2026-11-17]]\n"

    m = MeetingRef(session_id="s", date="2026-11-17", started_at="", duration_s=600,
                   title="t", wikilink_target="2026-11-17 OPS - touchpoints")
    hub = _upsert_workstream_note("Ops Follow-up", [m], tmp_path)
    hub.write_text(hub.read_text().replace("_(Purpose", "Owner: Calen. _(Purpose"))
    _upsert_workstream_note("Ops Follow-up", [m, m], tmp_path)
    text = hub.read_text()
    assert "Owner: Calen." in text and "## Meetings (2)" in text
    assert "[[2026-11-17 OPS - touchpoints]]" in text


def test_set_workstream_keeps_metadata(tmp_path: Path):
    import json

    from jarvis.pipelines.workstream import set_workstream

    f = tmp_path / "s.json"
    f.write_text(json.dumps({"session_id": "s", "metadata": {"meeting_title": "OPS"}}))
    set_workstream(f, "Ops Follow-up")
    assert json.loads(f.read_text())["metadata"] == {
        "meeting_title": "OPS", "workstream": "Ops Follow-up"}


def test_pick_workstream_accepts_only_known_hubs(tmp_path: Path):
    from jarvis.llm.mock import MockLLMClient
    from jarvis.pipelines.workstream import pick_workstream, workstream_catalog

    (tmp_path / "Ops Follow-up.md").write_text(
        "---\ntype: workstream\n---\n# Ops Follow-up\n- **Purpose:** Calen follow-up\n"
        "<!-- jarvis:managed:start:meetings -->\n## Meetings (1)\n- [[x]]\n")
    catalog = workstream_catalog(tmp_path)
    assert catalog == {"Ops Follow-up": "# Ops Follow-up\n- **Purpose:** Calen follow-up"}
    kw = dict(title="OPS sync", participants=["Calen"], summary_md="s")
    assert pick_workstream(MockLLMClient(responses=["ops follow-up."]), catalog, **kw) == "Ops Follow-up"
    assert pick_workstream(MockLLMClient(responses=["NONE"]), catalog, **kw) == ""
    assert pick_workstream(MockLLMClient(responses=["Made Up"]), catalog, **kw) == ""


def test_daily_note_links_its_briefing(tmp_path: Path):
    from jarvis.export_obsidian import _upsert_daily_note

    brief = tmp_path / "Briefings" / "2026" / "2026-09" / "2026-09-01 Daily Brief — BFF decision.md"
    brief.parent.mkdir(parents=True)
    brief.write_text("# Briefing")
    path, _ = _upsert_daily_note("2026-09-01", [], tmp_path / "Daily")
    assert "**Briefing:** [[2026-09-01 Daily Brief — BFF decision]]" in path.read_text()
    path, _ = _upsert_daily_note("2026-09-02", [], tmp_path / "Daily")
    assert "Briefing" not in path.read_text()
