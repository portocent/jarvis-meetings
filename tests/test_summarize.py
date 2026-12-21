from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from jarvis.config import Config
from jarvis.export_obsidian import (
    export_architecture_to_obsidian,
    export_session_to_obsidian,
)
from jarvis.llm.mock import MockLLMClient
from jarvis.pipelines.summarize import (
    JSON_SEPARATOR,
    summarize_architecture_session,
    summarize_session,
)

SUMMARY_RESPONSE = f"""The team discussed moving ingestion work onto an event-driven path so services can scale independently.

{JSON_SEPARATOR}
{{
  "decisions": [
    {{
      "id": "d1",
      "text": "Use an event bus for ingestion handoff.",
      "owner": "Alice",
      "context": "It decouples the API from downstream processing.",
      "source_ts": "00:02:10"
    }}
  ],
  "action_items": [
    {{
      "id": "a1",
      "task": "Draft the ingestion rollout plan.",
      "assignee": "Alice",
      "due": null,
      "source_ts": "00:03:00",
      "source_speaker": "Bob"
    }}
  ],
  "topics": ["Event-Driven Ingestion"]
}}"""


ARCHITECTURE_RESPONSE = f"""# Architecture Brief

## Architecture Tasks

- Validate the event bus ownership and failure boundaries.

{JSON_SEPARATOR}
{{
  "architecture_topics": [
    {{
      "id": "at1",
      "title": "Event-driven ingestion",
      "summary": "The ingestion handoff affects service boundaries and scaling.",
      "evidence": "explicit",
      "source_ts": "00:02:10"
    }}
  ],
  "architecture_decisions": [
    {{
      "id": "ad1",
      "text": "Use an event bus for ingestion handoff.",
      "status": "decided",
      "evidence": "explicit",
      "rationale": "It decouples synchronous API handling from processors.",
      "owner": "Alice",
      "source_ts": "00:02:10"
    }}
  ],
  "architecture_tasks": [
    {{
      "id": "aa1",
      "task": "Define retry and dead-letter handling for ingestion events.",
      "priority": "high",
      "rationale": "Failure semantics must be explicit before rollout.",
      "evidence": "inferred",
      "owner": "Alice",
      "due": null,
      "source_ts": null
    }}
  ],
  "risks": [
    {{
      "id": "ar1",
      "risk": "Event retries could duplicate downstream work.",
      "impact": "Processors may need idempotency guarantees.",
      "mitigation": "Document idempotency keys and retry policy.",
      "evidence": "inferred",
      "source_ts": null
    }}
  ],
  "open_questions": [
    {{
      "id": "aq1",
      "question": "Who owns the event schema lifecycle?",
      "why_it_matters": "Schema ownership affects compatibility and releases.",
      "evidence": "inferred",
      "source_ts": null
    }}
  ]
}}"""


EMPTY_ARCHITECTURE_RESPONSE = f"""# Architecture Brief

No architecture-relevant topics were detected in this meeting.

{JSON_SEPARATOR}
{{
  "architecture_topics": [],
  "architecture_decisions": [],
  "architecture_tasks": [],
  "risks": [],
  "open_questions": []
}}"""


def test_summarize_session_writes_architecture_artifacts(
    base_config: Config,
    session_factory: Callable[..., Path],
) -> None:
    session_id = "session_20260521_140028"
    base_config.summarize.architecture.enabled = True
    base_config.summarize.topic_synthesis.enabled = False
    session_factory(
        session_id=session_id,
        transcript_md=(
            "# Test meeting\n\n"
            "[00:02:10] Alice: We should use an event bus for ingestion handoff.\n"
            "[00:03:00] Bob: Alice can draft the rollout plan.\n"
        ),
    )
    client = MockLLMClient([SUMMARY_RESPONSE, ARCHITECTURE_RESPONSE])

    result = summarize_session(
        base_config,
        session_id,
        client=client,
        printer=lambda _: None,
    )

    assert result is not None
    assert len(client.calls) == 2
    assert "EXISTING SUMMARY:" in client.calls[1]["prompt"]
    assert "Use an event bus for ingestion handoff" in client.calls[1]["prompt"]

    session_dir = base_config.paths.sessions_dir / session_id
    architecture_md = session_dir / f"{session_id}.architecture.md"
    architecture_json = session_dir / f"{session_id}.architecture.json"
    assert architecture_md.read_text(encoding="utf-8").startswith("# Architecture Brief")
    data = json.loads(architecture_json.read_text(encoding="utf-8"))
    assert data["architecture_tasks"][0]["priority"] == "high"
    assert result.architecture["risks"][0]["evidence"] == "inferred"
    assert "architecture" in result.outputs
    assert "architecture_json" in result.outputs


def test_architecture_only_reprocess_preserves_existing_summary_artifacts(
    base_config: Config,
    session_factory: Callable[..., Path],
) -> None:
    session_id = "session_20260521_140028"
    session_factory(
        session_id=session_id,
        summary="Existing summary stays untouched.",
        decisions=[
            {
                "id": "d1",
                "text": "Use an event bus for ingestion handoff.",
                "owner": "Alice",
                "context": "It decouples the API from processing.",
                "source_ts": "00:02:10",
            }
        ],
        action_items=[
            {
                "id": "a1",
                "task": "Draft the rollout plan.",
                "assignee": "Alice",
                "due": None,
                "source_ts": "00:03:00",
                "source_speaker": "Bob",
            }
        ],
        topics=["Event-Driven Ingestion"],
        transcript_md=(
            "# Test meeting\n\n"
            "[00:02:10] Alice: We should use an event bus for ingestion handoff.\n"
        ),
    )
    session_dir = base_config.paths.sessions_dir / session_id
    preserved_paths = [
        session_dir / f"{session_id}.summary.md",
        session_dir / f"{session_id}.decisions.json",
        session_dir / f"{session_id}.action_items.json",
        session_dir / f"{session_id}.topics.json",
    ]
    before = {path.name: path.read_text(encoding="utf-8") for path in preserved_paths}

    result = summarize_architecture_session(
        base_config,
        session_id,
        client=MockLLMClient([ARCHITECTURE_RESPONSE]),
        printer=lambda _: None,
    )

    after = {path.name: path.read_text(encoding="utf-8") for path in preserved_paths}
    assert after == before
    assert set(result.outputs) == {"architecture", "architecture_json"}
    assert (session_dir / f"{session_id}.architecture.md").exists()
    assert (session_dir / f"{session_id}.architecture.json").exists()


def test_architecture_only_skips_empty_architecture_payload(
    base_config: Config,
    session_factory: Callable[..., Path],
) -> None:
    session_id = "session_20260521_140028"
    session_factory(
        session_id=session_id,
        summary="A non-technical status sync.",
        transcript_md="# Test meeting\n\n[00:01:00] Alice: We reviewed PTO dates.\n",
        architecture_md="# Stale Architecture Brief\n\nOld content.",
        architecture={
            "architecture_topics": [
                {
                    "id": "at1",
                    "title": "Stale topic",
                    "summary": "Old content.",
                    "evidence": "inferred",
                    "source_ts": None,
                }
            ],
            "architecture_decisions": [],
            "architecture_tasks": [],
            "risks": [],
            "open_questions": [],
        },
    )
    session_dir = base_config.paths.sessions_dir / session_id

    result = summarize_architecture_session(
        base_config,
        session_id,
        client=MockLLMClient([EMPTY_ARCHITECTURE_RESPONSE]),
        printer=lambda _: None,
    )

    assert result.skipped is True
    assert result.outputs == {}
    assert result.architecture == {}
    assert not (session_dir / f"{session_id}.architecture.md").exists()
    assert not (session_dir / f"{session_id}.architecture.json").exists()


def test_summarize_session_does_not_write_empty_architecture_artifacts(
    base_config: Config,
    session_factory: Callable[..., Path],
) -> None:
    session_id = "session_20260521_140028"
    session_factory(
        session_id=session_id,
        transcript_md="# Test meeting\n\n[00:01:00] Alice: We reviewed PTO dates.\n",
    )

    result = summarize_session(
        base_config,
        session_id,
        client=MockLLMClient([SUMMARY_RESPONSE, EMPTY_ARCHITECTURE_RESPONSE]),
        printer=lambda _: None,
    )

    assert result is not None
    session_dir = base_config.paths.sessions_dir / session_id
    assert result.architecture == {}
    assert "architecture" not in result.outputs
    assert "architecture_json" not in result.outputs
    assert not (session_dir / f"{session_id}.architecture.md").exists()
    assert not (session_dir / f"{session_id}.architecture.json").exists()


def test_obsidian_export_renders_architecture_section(
    tmp_path: Path,
    base_config: Config,
    session_factory: Callable[..., Path],
) -> None:
    session_id = "session_20260521_140028"
    architecture = {
        "architecture_topics": [
            {
                "id": "at1",
                "title": "Event-driven ingestion",
                "summary": "Bob raised the service boundary impact.",
                "evidence": "explicit",
                "source_ts": "00:02:10",
            }
        ],
        "architecture_decisions": [],
        "architecture_tasks": [
            {
                "id": "aa1",
                "task": "Define retry and dead-letter handling with Bob.",
                "priority": "high",
                "rationale": "Retries affect downstream idempotency.",
                "evidence": "inferred",
                "owner": "Bob",
                "due": None,
                "source_ts": None,
            }
        ],
        "risks": [],
        "open_questions": [
            {
                "id": "aq1",
                "question": "Who owns the event schema lifecycle?",
                "why_it_matters": "Compatibility must be managed across releases.",
                "evidence": "inferred",
                "source_ts": None,
            }
        ],
    }
    session_factory(
        session_id=session_id,
        speakers_toml={"SPEAKER_01": "Bob"},
        architecture_md="# Architecture Brief\n\nFallback text.",
        architecture=architecture,
    )
    people_path = tmp_path / "people.toml"
    people_path.write_text("", encoding="utf-8")

    result = export_session_to_obsidian(
        base_config,
        session_id,
        people_path=people_path,
    )
    body = result.meeting_path.read_text(encoding="utf-8")

    assert "## Architecture" in body
    assert "### Architecture Topics" in body
    assert "- [ ] Define retry and dead-letter handling with [[Bob]]" in body
    assert "[priority:: high]" in body
    assert "evidence: inferred" in body
    assert "Who owns the event schema lifecycle?" in body


def test_export_architecture_writes_standalone_note_without_touching_meeting(
    tmp_path: Path,
    base_config: Config,
    session_factory: Callable[..., Path],
) -> None:
    session_id = "session_20260521_140028"
    session_factory(
        session_id=session_id,
        meeting_title="Sprint Planning",
        speakers_toml={"SPEAKER_01": "Bob"},
        architecture_md="# Architecture Brief\n\nFallback text.",
        architecture={
            "architecture_topics": [
                {
                    "id": "at1",
                    "title": "Event-driven ingestion",
                    "summary": "Bob raised the service boundary impact.",
                    "evidence": "explicit",
                    "source_ts": "00:02:10",
                }
            ],
            "architecture_decisions": [],
            "architecture_tasks": [],
            "risks": [],
            "open_questions": [],
        },
    )
    people_path = tmp_path / "people.toml"
    people_path.write_text("", encoding="utf-8")

    result = export_architecture_to_obsidian(
        base_config,
        session_id,
        people_path=people_path,
    )

    assert result.skipped is False
    assert result.path is not None
    assert result.path.parent.name == "Architecture"
    assert result.path.name == "2026-05-21 Sprint Planning (Architecture).md"

    note = result.path.read_text(encoding="utf-8")
    assert "type: architecture" in note
    assert "# Architecture — Sprint Planning" in note
    # Links back to the meeting note (compatible with the existing vault).
    assert "[[2026-05-21 Sprint Planning]]" in note
    assert "### Architecture Topics" in note

    # The meeting note is NOT created by this command (non-destructive).
    meetings_dir = result.path.parent.parent / "Meetings"
    assert not (meetings_dir / "2026-05-21 Sprint Planning.md").exists()


def test_export_architecture_skips_when_no_architecture_content(
    tmp_path: Path,
    base_config: Config,
    session_factory: Callable[..., Path],
) -> None:
    session_id = "session_20260521_140028"
    session_factory(
        session_id=session_id,
        meeting_title="Status Sync",
        speakers_toml={"SPEAKER_01": "Bob"},
    )
    people_path = tmp_path / "people.toml"
    people_path.write_text("", encoding="utf-8")

    result = export_architecture_to_obsidian(
        base_config,
        session_id,
        people_path=people_path,
    )

    assert result.skipped is True
    assert result.path is None


def test_user_notes_reach_the_prompt_and_reopen_an_up_to_date_summary(
    base_config: Config,
    session_factory: Callable[..., Path],
) -> None:
    """Notes written in the panel steer the summary (anarlog's `enhance` idea)."""
    session_id = "session_20260521_150000"
    base_config.summarize.architecture.enabled = False
    base_config.summarize.topic_synthesis.enabled = False
    session_factory(
        session_id=session_id,
        transcript_md="# Test meeting\n\n[00:02:10] Alice: We should use an event bus.\n",
    )
    first = MockLLMClient([SUMMARY_RESPONSE])
    summarize_session(base_config, session_id, client=first, printer=lambda _: None)
    assert "USER NOTES" not in first.calls[0]["prompt"]
    assert "USER NOTES AND BOOKMARKS" in first.calls[0]["system"]

    # Same transcript, no notes: idempotency skips the call.
    assert summarize_session(base_config, session_id, client=MockLLMClient([]),
                             printer=lambda _: None) is None

    session_dir = base_config.paths.sessions_dir / session_id
    (session_dir / f"{session_id}.notes.md").write_text("### Budget\nAsk Bob for **Q3** numbers\n")
    second = MockLLMClient([SUMMARY_RESPONSE])
    assert summarize_session(base_config, session_id, client=second,
                             printer=lambda _: None) is not None
    prompt = second.calls[0]["prompt"]
    assert prompt.index("USER NOTES") < prompt.index("Ask Bob for **Q3** numbers") < prompt.index("Alice:")


def test_hub_summary_instructions_reach_a_recurring_meeting(
    base_config: Config,
    session_factory: Callable[..., Path],
) -> None:
    """A hub's "## Summary instructions" apply to its meetings (anarlog's per-folder idea)."""
    from jarvis.export_obsidian import resolve_paths
    from jarvis.pipelines.workstream import hub_summary_instructions, set_workstream

    base_config.summarize.architecture.enabled = False
    base_config.summarize.topic_synthesis.enabled = False
    transcript = "# T\n\n[00:00:05] Alice: Status of the gateway.\n"
    old = session_factory(session_id="session_20260514_100000", meeting_title="Tools Weekly review",
                          transcript_md=transcript)
    set_workstream(old / "session_20260514_100000.json", "Tools Weekly")
    session_factory(session_id="session_20260521_100000", meeting_title="Tools Weekly review",
                    transcript_md=transcript)
    hub = resolve_paths(base_config).workstreams_dir / "Tools Weekly.md"
    hub.parent.mkdir(parents=True, exist_ok=True)
    hub.write_text(
        "---\ntype: workstream\n---\n\n# Tools Weekly\n\n- **Purpose:** AI review.\n\n"
        "## Summary instructions\n\nList every licence cost mentioned.\n\n"
        "## Notes\n\nnot instructions\n\n"
        "<!-- jarvis:managed:start:meetings -->\n## Summary instructions\n\nmanaged, ignored\n"
    )
    assert hub_summary_instructions(hub.read_text()) == "List every licence cost mentioned."

    client = MockLLMClient([SUMMARY_RESPONSE])
    summarize_session(base_config, "session_20260521_100000", client=client, printer=lambda _: None)
    system = client.calls[0]["system"]
    assert 'workstream "Tools Weekly"' in system and "List every licence cost mentioned." in system
    assert "not instructions" not in system

    # Editing the instructions re-opens an up-to-date summary.
    hub.write_text(hub.read_text().replace("licence cost", "licence and gateway cost", 1))
    again = MockLLMClient([SUMMARY_RESPONSE])
    assert summarize_session(base_config, "session_20260521_100000", client=again,
                             printer=lambda _: None) is not None
