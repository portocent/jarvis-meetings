"""End-to-end exporter tests: real filesystem, real session files,
real Obsidian vault output.

These tests exercise `export_session_to_obsidian` and
`export_sessions_to_obsidian` against a fully-materialized session
under `tmp_path`. The fixtures in `conftest.py` build the source
artifacts; here we assert what landed in the vault.

Properties under test:

1. **Files in the right places.** Meeting note in `Meetings/`, person
   notes in `People/`, daily note in `Daily/`, topic notes in `Topics/`.
2. **Frontmatter accuracy.** Date, participants, topics, duration.
3. **Idempotence.** Re-running with no source changes produces a
   byte-identical vault.
4. **User-edit preservation.** Free-form text outside managed blocks
   survives a re-export.
5. **Batch resilience.** A bad session in the middle of a batch does
   not stop the others.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from jarvis.config import Config
from jarvis.export_obsidian import (
    BatchExportResult,
    ExportResult,
    ObsidianExportError,
    export_session_to_obsidian,
    export_sessions_to_obsidian,
)

pytestmark = pytest.mark.e2e


# ---------------------------------------------------------------------------
# Single-session export
# ---------------------------------------------------------------------------


class TestSingleExport:
    def test_creates_meeting_people_daily_topics(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        """A complete session (summary + decisions + actions + topics
        + diarized speakers) must produce all four kinds of notes."""
        sid = "session_20260521_140028"
        session_factory(
            sid,
            meeting_title="Benny catchup",
            speakers_toml={
                "SPEAKER_00": "You",
                "SPEAKER_01": "Benny",
            },
            speakers_json=[
                {"id": "SPEAKER_00", "role": "self", "talk_time_s": 400.0},
                {"id": "SPEAKER_01", "talk_time_s": 200.0},
            ],
            decisions=[{"text": "Ship the new dashboard by Friday."}],
            action_items=[
                {"task": "Send Benny the doc.", "assignee": "You"},
            ],
            topics=["Dashboard", "Roadmap"],
        )

        result: ExportResult = export_session_to_obsidian(
            base_config, sid, people_path=people_toml_path,
        )

        # We trust the result object's paths rather than re-discovering
        # the vault layout: that way the test isn't sensitive to where
        # the exporter chose to put "Jarvis/" inside the vault.
        assert result.meeting_path.exists()
        assert result.meeting_path.parent.name == "Meetings"
        assert "Benny catchup" in result.meeting_path.stem
        # Exactly one person note for Benny — NOT for "You".
        assert len(result.people_created) == 1
        assert "Benny" in result.people_created[0].name
        assert all("You" not in p.name for p in result.people_created)
        # Daily note created for the session's date.
        assert len(result.daily_created) == 1
        assert "2026-05-21" in result.daily_created[0].name
        # Topic notes for both topics.
        topic_names = {p.stem for p in result.topics_created}
        assert "Dashboard" in topic_names
        assert "Roadmap" in topic_names

    def test_same_title_same_day_does_not_overwrite(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        """A meeting recorded twice under one title gets two notes, and
        re-exporting either one still updates its own note in place."""
        first, second = "session_20260521_110023", "session_20260521_111257"
        for sid in (first, second):
            session_factory(sid, meeting_title="Daily Ops")
        p1 = export_session_to_obsidian(
            base_config, first, people_path=people_toml_path
        ).meeting_path
        p2 = export_session_to_obsidian(
            base_config, second, people_path=people_toml_path
        ).meeting_path

        assert p1 != p2
        assert p2.name == f"{p1.stem} (2).md"
        assert first in p1.read_text(encoding="utf-8")
        assert second in p2.read_text(encoding="utf-8")
        for sid, path in ((first, p1), (second, p2)):
            again = export_session_to_obsidian(
                base_config, sid, people_path=people_toml_path
            )
            assert again.meeting_path == path
        assert len(list(p1.parent.glob("*.md"))) == 2

    def test_meeting_note_contains_expected_sections(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        sid = "session_20260521_140028"
        session_factory(
            sid,
            meeting_title="Test meeting",
            speakers_toml={"SPEAKER_01": "Benny"},
            decisions=[{"text": "Ship Friday."}],
            action_items=[{"task": "Ping Benny.", "assignee": "You"}],
            topics=["Dashboard"],
        )
        result = export_session_to_obsidian(
            base_config, sid, people_path=people_toml_path
        )
        body = result.meeting_path.read_text(encoding="utf-8")
        # Frontmatter present. `date` is a bare YAML scalar in this
        # exporter (no quotes) — that's valid YAML and more readable.
        assert body.startswith("---\n")
        assert "date: 2026-05-21" in body
        # Topics in frontmatter as a flow sequence.
        assert "topics:" in body and "Dashboard" in body
        # Mandatory sections. Summary uses an Obsidian callout
        # (`> [!summary]`) instead of an `## Summary` heading.
        assert "[!summary]" in body
        assert "A short test summary." in body
        assert "## Decisions" in body
        assert "## Action items" in body
        # Action item with the "Benny" mention auto-wikilinked.
        assert "[[Benny]]" in body

    def test_idempotent_byte_equal_on_re_export(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        """Running the export twice in a row with NO source changes
        must produce a vault that hashes the same — no clock-based
        timestamps, no nondeterministic ordering."""
        sid = "session_20260521_140028"
        session_factory(
            sid,
            speakers_toml={"SPEAKER_01": "Benny"},
            decisions=[{"text": "d"}],
            action_items=[{"task": "Ping Benny.", "assignee": "You"}],
            topics=["X"],
        )
        export_session_to_obsidian(
            base_config, sid, people_path=people_toml_path
        )
        vault = Path(base_config.export.obsidian.vault_path)
        before = {
            str(p.relative_to(vault)): p.read_text(encoding="utf-8")
            for p in vault.rglob("*.md")
        }
        export_session_to_obsidian(
            base_config, sid, people_path=people_toml_path
        )
        after = {
            str(p.relative_to(vault)): p.read_text(encoding="utf-8")
            for p in vault.rglob("*.md")
        }
        assert before == after

    def test_preserves_user_edits_in_managed_files(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        """A user's free-form notes in a Person or Daily note (outside
        the managed block) must survive a re-export of the session."""
        sid = "session_20260521_140028"
        session_factory(
            sid,
            speakers_toml={"SPEAKER_01": "Benny"},
            topics=["X"],
        )
        export_session_to_obsidian(
            base_config, sid, people_path=people_toml_path
        )
        vault = Path(base_config.export.obsidian.vault_path)
        person_path = next(
            p for p in vault.rglob("People/*.md") if "Benny" in p.name
        )
        # Inject a user note ABOVE the managed marker.
        original = person_path.read_text(encoding="utf-8")
        edited = original + "\n\n## My private notes\n\nBenny likes lattes.\n"
        person_path.write_text(edited, encoding="utf-8")

        export_session_to_obsidian(
            base_config, sid, people_path=people_toml_path
        )
        after = person_path.read_text(encoding="utf-8")
        # Free-form note survived intact.
        assert "Benny likes lattes." in after
        assert "## My private notes" in after

    def test_raises_when_session_missing(
        self,
        base_config: Config,
        people_toml_path: Path,
    ) -> None:
        with pytest.raises(FileNotFoundError):
            export_session_to_obsidian(
                base_config, "session_19000101_000000",
                people_path=people_toml_path,
            )

    def test_raises_when_exporter_disabled(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        sid = "session_20260521_140028"
        session_factory(sid)
        base_config.export.obsidian.enabled = False
        with pytest.raises(ObsidianExportError):
            export_session_to_obsidian(
                base_config, sid, people_path=people_toml_path
            )

    def test_topics_disabled_skips_topic_files(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        """Setting `topics_subdir = ""` disables standalone topic notes
        but the meeting note's frontmatter still carries the list."""
        sid = "session_20260521_140028"
        session_factory(sid, topics=["X", "Y"])
        base_config.export.obsidian.topics_subdir = ""
        result = export_session_to_obsidian(
            base_config, sid, people_path=people_toml_path
        )
        assert result.topics_created == []
        assert result.topics_refreshed == []
        # But the frontmatter still has them.
        body = result.meeting_path.read_text(encoding="utf-8")
        assert "X" in body and "Y" in body


# ---------------------------------------------------------------------------
# Batch export
# ---------------------------------------------------------------------------


class TestBatchExport:
    def test_processes_all_sessions(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        ids = [
            "session_20260521_100000",
            "session_20260521_140000",
            "session_20260520_090000",
        ]
        for sid in ids:
            session_factory(
                sid,
                speakers_toml={"SPEAKER_01": "Benny"},
                topics=["X"],
            )

        batch: BatchExportResult = export_sessions_to_obsidian(
            base_config, ids, people_path=people_toml_path
        )
        assert batch.sessions_total == 3
        assert batch.sessions_exported == 3
        assert batch.sessions_failed == 0
        assert batch.meetings_written == 3
        # `failures` list is empty when all succeed.
        assert batch.failures == []

    def test_continues_on_per_session_failure(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        """One missing session in the middle of a batch must NOT
        abort the batch — it's recorded in `failures` and the rest
        proceed. This is what makes `--export-obsidian-all` safe to
        run on a noisy backlog."""
        good_ids = ["session_20260521_100000", "session_20260521_140000"]
        for sid in good_ids:
            session_factory(sid, topics=["X"])
        # `bad_id` is not on disk.
        bad_id = "session_19000101_000000"
        ids = [good_ids[0], bad_id, good_ids[1]]

        batch = export_sessions_to_obsidian(
            base_config, ids, people_path=people_toml_path
        )
        assert batch.sessions_total == 3
        assert batch.sessions_exported == 2
        assert batch.sessions_failed == 1
        assert len(batch.failures) == 1
        assert batch.failures[0][0] == bad_id

    def test_callback_invoked_per_session(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        """The `on_session` callback fires once per session, with the
        correct `(idx, total)` cursor and a result xor error."""
        ids = ["session_20260521_100000", "session_19000101_000000"]
        session_factory(ids[0])

        calls: list[tuple[int, int, str, bool, bool]] = []

        def cb(idx, total, sid, result, error) -> None:
            calls.append((idx, total, sid, result is not None, error is not None))

        export_sessions_to_obsidian(
            base_config, ids, people_path=people_toml_path, on_session=cb
        )
        assert len(calls) == 2
        # First call: success.
        assert calls[0][:3] == (1, 2, ids[0])
        assert calls[0][3] is True and calls[0][4] is False
        # Second call: failure.
        assert calls[1][:3] == (2, 2, ids[1])
        assert calls[1][3] is False and calls[1][4] is True

    def test_callback_errors_are_swallowed(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        people_toml_path: Path,
    ) -> None:
        """A buggy `on_session` callback must NOT abort the batch —
        the exporter is the source of truth, not the caller's
        notification UI."""
        sid = "session_20260521_100000"
        session_factory(sid)

        def bad_cb(*args, **kwargs):
            raise RuntimeError("user bug in CLI progress printer")

        # Should complete normally.
        batch = export_sessions_to_obsidian(
            base_config, [sid], people_path=people_toml_path, on_session=bad_cb
        )
        assert batch.sessions_exported == 1
