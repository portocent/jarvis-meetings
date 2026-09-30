from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from jarvis.cli import parse_args, resolve_config
from jarvis.commands import apply_llm_preset
from jarvis.config import Config


def test_parse_args_defaults():
    with patch.object(sys, "argv", ["jarvis"]):
        args = parse_args()
        assert args.mode == "batch"
        assert args.diarize is None
        assert args.lang is None
        assert args.run_skill is None
        assert args.list_skills is False


def test_parse_args_flags():
    with patch.object(
        sys,
        "argv",
        [
            "jarvis",
            "--lang", "es",
            "--mode", "single",
            "--model", "medium",
            "--llm-preset", "gemini-flash",
            "--run-skill", "summarize", "session_20260521_140028",
        ],
    ):
        args = parse_args()
        assert args.lang == "es"
        assert args.mode == "single"
        assert args.model == "medium"
        assert args.llm_preset == "gemini-flash"
        assert args.run_skill == ["summarize", "session_20260521_140028"]


def test_apply_llm_preset():
    cfg = Config()
    apply_llm_preset(cfg, "gemini-flash")
    assert cfg.llm.openai_compat.model == "gemini-2.5-flash"
    assert "generativelanguage.googleapis.com" in cfg.llm.openai_compat.base_url
    assert "llm.openai_compat.model" in cfg.user_overrides


def test_apply_unknown_llm_preset_raises():
    cfg = Config()
    with pytest.raises(KeyError, match="Unknown LLM preset"):
        apply_llm_preset(cfg, "non_existent_preset_xyz")


def test_resolve_config_defaults(tmp_path: Path):
    with patch.object(sys, "argv", ["jarvis"]):
        args = parse_args()
        cfg, resolved, warnings = resolve_config(args)
        assert isinstance(cfg, Config)
        assert isinstance(warnings, list)
