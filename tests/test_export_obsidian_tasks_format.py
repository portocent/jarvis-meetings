"""Structured task lines (`task_format = "structured"`) and checkbox preservation."""

from __future__ import annotations

import fcntl
from collections.abc import Callable
from pathlib import Path

import pytest

from jarvis.config import Config
from jarvis.export_obsidian import (
    _preserve_checked_states,
    export_architecture_to_obsidian,
    export_session_to_obsidian,
)
from jarvis.obsidian.managed import VaultLockTimeout, vault_lock
from jarvis.obsidian.tasks_format import (
    assign_ids,
    compute_kind,
    render_task_line,
    render_task_sections,
    task_id,
)
from jarvis.obsidian.wikilinks import Participant

ME = Participant(display_name="Jacobo", is_self=True)
BENNY = Participant(display_name="Benny")
MANAV = Participant(display_name="Manav")
LOOKUP = {"jacobo": ME, "benny": BENNY, "manav": MANAV}


# ---------- kind ----------


@pytest.mark.parametrize(
    ("assignee", "owed_to", "speaker", "kind"),
    [
        ("Jacobo", None, "Benny", "mine"),
        ("You", None, None, "mine"),
        (None, None, "Benny", "mine"),  # unassigned: the user triages it
        ("Benny", "Jacobo", "Manav", "waiting"),  # owed_to wins
        ("Benny", None, "Jacobo", "waiting"),  # falls back to source_speaker
        ("Benny", None, "Manav", "following"),
    ],
)
def test_compute_kind(assignee, owed_to, speaker, kind) -> None:
    assert compute_kind(assignee or "", owed_to or "", speaker or "", LOOKUP) == kind


# ---------- ids ----------


def test_id_ignores_text_and_namespaces_do_not_collide() -> None:
    a = task_id("a", "s1", "00:01:00", 0)
    assert a == task_id("a", "s1", "00:01:00", 0)
    assert a != task_id("aa", "s1", "00:01:00", 0)
    assert a.startswith("jv-") and len(a) == 11


def test_assign_ids_counts_position_within_same_ts() -> None:
    items = [{"source_ts": "00:01:00"}, {"source_ts": "00:02:00"}, {"source_ts": "00:01:00"}]
    ids = assign_ids("a", "s1", items)
    assert ids[0] == task_id("a", "s1", "00:01:00", 0)
    assert ids[2] == task_id("a", "s1", "00:01:00", 1)
    assert assign_ids("a", "s1", [{}])[0] == task_id("a", "s1", "-", 0)


# ---------- line format ----------


def test_mine_line_is_checkbox_with_fields_and_emoji_last() -> None:
    line = render_task_line(
        {
            "task": "Send the diagram to Manav",
            "assignee": None,
            "source_speaker": "Benny",
            "source_ts": "00:12:03",
            "due_date": "2026-12-11",
            "effort": "quick",
        },
        LOOKUP,
        tid="jv-1a2b3c4d",
    )
    assert line.startswith("- [ ] Send the diagram to [[Manav]]")
    assert "[owner:: Jacobo] [kind:: mine] [requested_by:: Benny] [effort:: quick]" in line
    assert line.endswith("📅 2026-12-11 🆔 jv-1a2b3c4d")


def test_others_line_is_plain_bullet() -> None:
    line = render_task_line(
        {"task": "Review the PR", "assignee": "Benny", "owed_to": "Jacobo"},
        LOOKUP,
        tid="jv-00000000",
    )
    assert line.startswith("- Benny: Review the PR")
    assert "- [" not in line
    assert "[owner:: Benny] [kind:: waiting] [owed_to:: Jacobo]" in line
    assert line.endswith("🆔 jv-00000000")


def test_architecture_owner_decides_checkbox() -> None:
    items = [
        {"task": "Mine", "owner": "You", "rationale": "because", "source_ts": "00:01:00"},
        {"task": "Theirs", "owner": "Benny", "rationale": "why", "source_ts": "00:02:00"},
    ]
    out = render_task_sections(
        items, LOOKUP, namespace="aa", session_id="s1",
        mine_heading="### Architecture Tasks",
        others_heading="### Others' architecture tasks",
        assignee_key="owner", why_key="rationale",
    )
    mine, others = out.split("### Others' architecture tasks")
    assert "- [ ] Mine — because" in mine
    assert "- Benny: Theirs — why" in others


# ---------- preservation ----------


def test_preserve_by_reliable_id_when_text_changes() -> None:
    old = "- [x] Old wording `[00:01:00]` [owner:: Jacobo] 🆔 jv-11111111 ✅ 2026-12-01\n"
    new = "- [ ] New wording `[00:01:00]` [owner:: Jacobo] 🆔 jv-11111111\n"
    assert _preserve_checked_states(new, old).startswith("- [x] New wording")


def test_same_ts_reordered_does_not_swap_state() -> None:
    old = (
        "- [x] Task A `[00:05:00]` 🆔 jv-aaaaaaaa ✅ 2026-12-01\n"
        "- [ ] Task B `[00:05:00]` 🆔 jv-bbbbbbbb\n"
    )
    # Re-summary swapped the order, so the position-based IDs swapped too.
    new = (
        "- [ ] Task B `[00:05:00]` 🆔 jv-aaaaaaaa\n"
        "- [ ] Task A `[00:05:00]` 🆔 jv-bbbbbbbb\n"
    )
    out = _preserve_checked_states(new, old).splitlines()
    assert out[0].startswith("- [ ] Task B")
    assert out[1].startswith("- [x] Task A")


def test_preserve_after_tasks_plugin_reorders_fields() -> None:
    # No source_ts → ID not trusted; the plugin moved 🆔 before 📅 on tick.
    old = "- [x] Ping Benny [owner:: Jacobo] [kind:: mine] 🆔 jv-12345678 📅 2026-12-11 ✅ 2026-12-09\n"
    new = "- [ ] Ping Benny [owner:: Jacobo] [kind:: mine] 📅 2026-12-11 🆔 jv-12345678\n"
    out = _preserve_checked_states(new, old)
    assert out.startswith("- [x] Ping Benny")
    assert out.rstrip().endswith("✅ 2026-12-09")


def test_legacy_line_survives_switch_to_structured() -> None:
    old = "- [x] Send [[Benny]] the doc [due:: Friday] — **You** `[00:03:10]` ✅ 2026-12-02\n"
    new = (
        "- [ ] Send [[Benny]] the doc `[00:03:10]` [owner:: Jacobo] [kind:: mine] "
        "🆔 jv-0badc0de\n"
    )
    out = _preserve_checked_states(new, old)
    assert out.startswith("- [x] Send [[Benny]] the doc")
    assert "✅ 2026-12-02" in out


def test_resummary_with_new_text_matches_unique_ts() -> None:
    old = "- [x] Send Benny the doc — **You** `[00:03:10]`\n- [ ] Other `[00:04:00]`\n"
    new = "- [ ] Share the document with Benny `[00:03:10]` [kind:: mine] 🆔 jv-0badc0de\n"
    assert _preserve_checked_states(new, old).startswith("- [x] Share the document")


# ---------- vault lock ----------


def test_vault_lock_times_out_when_held(tmp_path: Path) -> None:
    lock = tmp_path / "vault.lock"
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        with pytest.raises(VaultLockTimeout), vault_lock(timeout=0.2, path=lock):
            pass
    with vault_lock(timeout=0.2, path=lock):
        pass


# ---------- end to end ----------


def _structured(cfg: Config) -> Config:
    cfg.export.obsidian.task_format = "structured"
    return cfg


def test_e2e_structured_sections_and_reexport_keeps_closed(
    base_config: Config,
    session_factory: Callable[..., Path],
    people_toml_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    sid = "session_20260521_140028"
    session_factory(
        sid,
        speakers_toml={"SPEAKER_00": "You", "SPEAKER_01": "Benny"},
        speakers_json=[{"id": "SPEAKER_00", "role": "self"}, {"id": "SPEAKER_01"}],
        action_items=[
            {"task": "Send Benny the doc.", "assignee": "You", "source_ts": "00:01:00"},
            {"task": "Review the PR.", "assignee": "Benny", "owed_to": "You",
             "source_ts": "00:02:00"},
        ],
        architecture={
            "architecture_tasks": [
                {"id": "aa1", "task": "Draw the ESB diagram.", "priority": "high",
                 "rationale": "Needed for review", "evidence": "explicit",
                 "owner": "Benny", "source_ts": "00:03:00"},
            ]
        },
    )
    cfg = _structured(base_config)
    result = export_session_to_obsidian(cfg, sid, people_path=people_toml_path)
    note = result.meeting_path.read_text(encoding="utf-8")
    assert "## Action items" in note
    assert "## Others' action items" in note
    assert "### Others' architecture tasks" in note
    assert "- Benny: Review the PR." in note

    mine = next(line for line in note.splitlines() if line.startswith("- [ ] Send"))
    result.meeting_path.write_text(
        note.replace(mine, mine.replace("- [ ]", "- [x]") + " ✅ 2026-05-22"),
        encoding="utf-8",
    )
    export_session_to_obsidian(cfg, sid, people_path=people_toml_path)
    again = result.meeting_path.read_text(encoding="utf-8")
    assert any(
        line.startswith("- [x] Send") and line.endswith("✅ 2026-05-22")
        for line in again.splitlines()
    )


def test_architecture_reexport_keeps_closed(
    base_config: Config,
    session_factory: Callable[..., Path],
    people_toml_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    sid = "session_20260521_140028"
    session_factory(
        sid,
        speakers_toml={"SPEAKER_00": "You"},
        speakers_json=[{"id": "SPEAKER_00", "role": "self"}],
        architecture={
            "architecture_tasks": [
                {"id": "aa1", "task": "Write the ADR.", "priority": "high",
                 "rationale": "Decision record", "evidence": "explicit",
                 "owner": "You", "source_ts": "00:03:00"},
            ]
        },
    )
    cfg = _structured(base_config)
    path = export_architecture_to_obsidian(cfg, sid, people_path=people_toml_path).path
    assert path is not None
    path.write_text(
        path.read_text(encoding="utf-8").replace("- [ ] Write the ADR.", "- [x] Write the ADR."),
        encoding="utf-8",
    )
    export_architecture_to_obsidian(cfg, sid, people_path=people_toml_path)
    assert "- [x] Write the ADR." in path.read_text(encoding="utf-8")


# ---------- summary schema ----------


def test_action_item_bad_fields_become_none_and_old_payload_loads() -> None:
    from jarvis.pipelines.architecture import _ArchitectureTask
    from jarvis.pipelines.summarize import _ActionItem

    old = _ActionItem.model_validate({"id": "a1", "task": "T"})
    assert old.due_date is None and old.effort is None

    bad = _ActionItem.model_validate(
        {"id": "a1", "task": "T", "due_date": "next Friday", "effort": "huge",
         "owed_to": "  ", "initiative": "ERP"}
    )
    assert (bad.due_date, bad.effort, bad.owed_to, bad.initiative) == (None, None, None, "ERP")
    assert _ActionItem.model_validate(
        {"id": "a1", "task": "T", "due_date": "2026-02-30"}
    ).due_date is None

    arch = _ArchitectureTask.model_validate(
        {"id": "aa1", "task": "T", "priority": "low", "rationale": "r",
         "evidence": "explicit", "due_date": "2026-12-11", "effort": "quick"}
    )
    assert (arch.due_date, arch.effort) == ("2026-12-11", "quick")
