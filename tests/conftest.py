"""Shared fixtures for the Jarvis test suite.

The fixtures here are deliberately small and composable: each one
builds exactly the piece of state a single category of tests needs,
so a unit test about wikilink rendering does not pay the cost of
materializing a full session on disk.

Naming convention:

- ``*_path`` returns a directory or file path.
- ``*_inputs`` returns an in-memory data object (no I/O).
- ``*_factory`` returns a callable that builds the thing on demand,
  for tests that need to create several variants in one function.

All filesystem fixtures use ``tmp_path`` so the tests are hermetic —
no shared state between runs, nothing to clean up.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from jarvis.config import Config
from jarvis.configfile import apply_config_data, load_config_file
from jarvis.export_obsidian import Participant
from jarvis.people import Person

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


@pytest.fixture
def base_config(tmp_path: Path) -> Config:
    """A `Config` pointing at tmp directories with obsidian export enabled.

    Avoids reading the user's real `~/.config/jarvis/config.toml` —
    we load the in-tree defaults via `load_config_file(None)` and
    then override paths to live entirely under `tmp_path`. This is
    the canonical starting point for any test that calls into the
    exporter or pipelines.
    """
    cfg = Config()
    config_data, _ = load_config_file(None)
    apply_config_data(cfg, config_data)

    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    cfg.paths.sessions_dir = sessions_dir

    vault = tmp_path / "vault"
    cfg.export.obsidian.enabled = True
    cfg.export.obsidian.vault_path = str(vault)
    # Keep tests deterministic: never embed transcripts (they're
    # tested separately) and never auto-trigger from summarize.
    cfg.export.obsidian.transcript_mode = "summary_only"
    cfg.export.obsidian.auto_on_summarize = False
    # Existing golden tests pin the legacy task lines; structured has its own tests.
    cfg.export.obsidian.task_format = "legacy"
    return cfg


# ---------------------------------------------------------------------------
# People catalog
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_people_catalog() -> dict[str, Person]:
    """Three sample Person entries with realistic aliases.

    Covers the cases the exporter's name resolution has to handle:
    - single-word canonical with aliases ("Benny" / "Bob")
    - multi-word canonical without aliases ("Mary Ann Smith")
    - common-name canonical with a longer alias chain
      ("Calen Tilling" / "Calen")
    """
    return {
        "benny": Person(
            slug="benny", canonical="Benny", aliases=["Bob", "Ricardo"]
        ),
        "calen": Person(
            slug="calen", canonical="Calen Tilling", aliases=["Calen"]
        ),
        "mary": Person(
            slug="mary", canonical="Mary Ann Smith", aliases=[]
        ),
    }


@pytest.fixture
def people_toml_path(
    tmp_path: Path, sample_people_catalog: dict[str, Person]
) -> Path:
    """Serialize `sample_people_catalog` to a `people.toml` and return its path.

    Some code paths (export_session_to_obsidian's `people_path`
    parameter) want a real file. We write it out matching the
    schema `load_people()` expects.
    """
    lines = []
    for slug, p in sample_people_catalog.items():
        lines.append(f"[people.{slug}]")
        lines.append(f'canonical = "{p.canonical}"')
        if p.aliases:
            inner = ", ".join(f'"{a}"' for a in p.aliases)
            lines.append(f"aliases = [{inner}]")
        lines.append("")
    path = tmp_path / "people.toml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Participants
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_participants(
    sample_people_catalog: dict[str, Person],
) -> list[Participant]:
    """Three participants matching the catalog: Benny, Calen Tilling, and self.

    Includes the self ("You") so tests that exercise wikilinking of
    the recorder hit the `is_self=True` branch.
    """
    return [
        Participant(
            display_name="Benny",
            person=sample_people_catalog["benny"],
            aliases=["Bob"],
        ),
        Participant(
            display_name="Calen Tilling",
            person=sample_people_catalog["calen"],
            aliases=["Calen"],
        ),
        Participant(display_name="You", is_self=True),
    ]


# ---------------------------------------------------------------------------
# Session on disk
# ---------------------------------------------------------------------------


@pytest.fixture
def session_factory(base_config: Config) -> Callable[..., Path]:
    """Return a callable that materializes a complete session under
    `base_config.paths.sessions_dir/<session_id>/`.

    The factory takes overrides for every artifact the exporter
    consumes so tests can construct edge cases (no summary, no topics,
    sparse speakers, etc.) without duplicating the boilerplate of
    writing 6+ files.

    Returns the absolute path of the freshly-created session
    directory so the test can also poke at it directly.
    """

    def _make(
        session_id: str = "session_20260521_140028",
        *,
        meeting_title: str = "Benny catchup",
        duration_s: float = 670.0,
        started_at: str = "2026-05-21T14:00:00",
        speakers_toml: dict[str, str] | None = None,
        speakers_json: list[dict[str, Any]] | None = None,
        summary: str | None = "A short test summary.",
        decisions: list[dict[str, Any]] | None = None,
        action_items: list[dict[str, Any]] | None = None,
        architecture_md: str | None = None,
        architecture: dict[str, Any] | None = None,
        topics: list[str] | None = None,
        bookmarks: list[dict[str, Any]] | None = None,
        transcript_md: str | None = None,
    ) -> Path:
        sdir = base_config.paths.sessions_dir / session_id
        sdir.mkdir(parents=True, exist_ok=True)

        meta_block: dict[str, Any] = {
            "session_id": session_id,
            "meeting_title": meeting_title,
            "started_at": started_at,
            "duration_s": duration_s,
            "language": "en",
            "source_app": "test",
        }
        json_payload: dict[str, Any] = {
            "session_id": session_id,
            "metadata": meta_block,
            "speakers": speakers_json or [],
            "bookmarks": bookmarks or [],
            "segments": [],
        }
        (sdir / f"{session_id}.json").write_text(
            json.dumps(json_payload, indent=2), encoding="utf-8"
        )

        if speakers_toml:
            toml_body = "[speakers]\n" + "\n".join(
                f'{sid} = "{name}"' for sid, name in speakers_toml.items()
            ) + "\n"
            (sdir / f"{session_id}.speakers.toml").write_text(
                toml_body, encoding="utf-8"
            )

        if summary is not None:
            (sdir / f"{session_id}.summary.md").write_text(
                summary, encoding="utf-8"
            )

        if decisions is not None:
            (sdir / f"{session_id}.decisions.json").write_text(
                json.dumps(decisions, indent=2), encoding="utf-8"
            )

        if action_items is not None:
            (sdir / f"{session_id}.action_items.json").write_text(
                json.dumps(action_items, indent=2), encoding="utf-8"
            )

        if architecture_md is not None:
            (sdir / f"{session_id}.architecture.md").write_text(
                architecture_md, encoding="utf-8"
            )

        if architecture is not None:
            (sdir / f"{session_id}.architecture.json").write_text(
                json.dumps(architecture, indent=2), encoding="utf-8"
            )

        if topics is not None:
            (sdir / f"{session_id}.topics.json").write_text(
                json.dumps(topics, indent=2), encoding="utf-8"
            )

        if transcript_md is not None:
            (sdir / f"{session_id}.md").write_text(
                transcript_md, encoding="utf-8"
            )

        return sdir

    return _make
