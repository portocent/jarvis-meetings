from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from jarvis.commands.ai import handle_run_skill
from jarvis.config import Config
from jarvis.llm.mock import MockLLMClient


def test_handle_run_skill_success(
    base_config: Config,
    session_factory: Callable[..., Path],
):
    session_id = "session_20260521_140028"
    session_factory(
        session_id=session_id,
        transcript_md=(
            "# Meeting\n\n"
            "[00:01:00] Alice: Let's prepare the quarterly report.\n"
        ),
    )
    client = MockLLMClient(["Summary: Alice proposed quarterly report."])

    with pytest.raises(SystemExit) as exc:
        handle_run_skill(base_config, "summarize", session_id, client=client)
    assert exc.value.code == 0

    session_dir = base_config.paths.sessions_dir / session_id
    out_file = session_dir / f"{session_id}.summarize.md"
    assert out_file.exists()
    assert "Summary: Alice proposed quarterly report." in out_file.read_text(encoding="utf-8")


def test_handle_run_skill_unknown_skill(
    base_config: Config,
    session_factory: Callable[..., Path],
):
    session_id = "session_20260521_140028"
    session_factory(session_id=session_id, transcript_md="# Empty")

    with pytest.raises(SystemExit) as exc:
        handle_run_skill(base_config, "non_existent_skill_xyz", session_id)
    assert exc.value.code == 1


def test_handle_run_skill_unknown_session(base_config: Config):
    with pytest.raises(SystemExit) as exc:
        handle_run_skill(base_config, "summarize", "session_99999999_999999")
    assert exc.value.code == 1
