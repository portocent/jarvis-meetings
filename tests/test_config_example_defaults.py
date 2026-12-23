"""Guard against config.example.toml drifting from the real code defaults.

Every key in the configfile.py load schema must be documented in
config.example.toml, and the documented (commented) value must equal the
dataclass default in config.py. This is the exact bug class that shipped
`prompt_title_at_close = true` while the code default was `false`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from jarvis import configfile as CF
from jarvis.config import (
    ArchitectureSummarizeConfig,
    AudioConfig,
    Config,
    DiarizeConfig,
    LLMConfig,
    ObsidianExportConfig,
    OpenAICompatibleConfig,
    PyannoteConfig,
    SummarizeConfig,
    TopicSynthesisConfig,
    UIConfig,
    VoiceIdConfig,
    WhisperConfig,
    WhisperXConfig,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = REPO_ROOT / "config.example.toml"

SECTIONS = {
    "whisper": (CF._WHISPER_KEYS, "whisper"),
    "audio": (CF._AUDIO_KEYS, "audio"),
    "paths": (CF._PATHS_KEYS, "paths"),
    "diarize": (CF._DIARIZE_KEYS, "diarize"),
    "diarize.pyannote": (CF._PYANNOTE_KEYS, "diarize.pyannote"),
    "diarize.whisperx": (CF._WHISPERX_KEYS, "diarize.whisperx"),
    "diarize.voiceid": (CF._VOICEID_KEYS, "diarize.voiceid"),
    "llm": (CF._LLM_KEYS, "llm"),
    "llm.openai_compat": (CF._OPENAI_COMPAT_KEYS, "llm.openai_compat"),
    "summarize": (CF._SUMMARIZE_KEYS, "summarize"),
    "summarize.architecture": (CF._SUMMARIZE_ARCHITECTURE_KEYS, "summarize.architecture"),
    "summarize.topic_synthesis": (CF._SUMMARIZE_TOPIC_SYNTHESIS_KEYS, "summarize.topic_synthesis"),
    "ui": (CF._UI_KEYS, "ui"),
    "export.obsidian": (CF._EXPORT_OBSIDIAN_KEYS, "export.obsidian"),
}


def _parse_documented(path: Path) -> dict:
    """Extract `key = value` assignments (commented or active) per section.

    Treats a line that is exactly `# [section]` as a (commented-out) section
    header, so optional sub-tables like `# [summarize.architecture]` scope
    their keys correctly. Banner comments (`# [audio] — description`) are NOT
    headers (they have trailing text).
    """
    doc: dict[str, dict[str, str]] = {}
    section = None
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line.startswith("#"):
            body = line[1:].strip()
            if re.match(r"^\[[a-z_.0-9<>\-]+\]$", body):
                section = body[1:-1]
                continue
            line = body
        else:
            m = re.match(r"^\[([a-z_.0-9]+)\]$", line)
            if m:
                section = m.group(1)
                continue
        m = re.match(r"^([a-z_0-9]+)\s*=\s*(.+)$", line)
        if m and section:
            doc.setdefault(section, {}).setdefault(m.group(1), m.group(2).strip())
    return doc


def _values_match(documented: str, real) -> bool:
    if isinstance(real, bool):
        return documented.lower() == ("true" if real else "false")
    if isinstance(real, (int, float)):
        try:
            return float(documented) == float(real)
        except ValueError:
            return False
    if isinstance(real, str):
        # Path defaults are written with '~' in the docs.
        return documented == real or (
            real and documented == real.replace(str(Path.home()), "~")
        )
    return True  # None / list defaults: presence is enough


@pytest.fixture(scope="module")
def documented():
    return _parse_documented(EXAMPLE)


@pytest.mark.parametrize("section", sorted(SECTIONS))
def test_section_keys_documented_with_defaults(documented, section):
    schema, attr_path = SECTIONS[section]
    cfg = Config()
    target = cfg
    for part in attr_path.split("."):
        target = getattr(target, part)

    seen = documented.get(section, {})
    missing, mismatched = [], []
    for key in schema:
        if key not in seen:
            missing.append(f"{key} (real default: {getattr(target, key, '?')!r})")
            continue
        real = getattr(target, key, None)
        doc_val = seen[key].strip().strip('"').strip("'")
        if not _values_match(doc_val, real):
            mismatched.append(f"{key}: doc={seen[key]!r} real={real!r}")

    assert not missing, f"[{section}] keys missing from config.example.toml:\n  " + "\n  ".join(missing)
    assert not mismatched, f"[{section}] documented values differ from code defaults:\n  " + "\n  ".join(mismatched)


def test_example_is_valid_toml():
    import tomllib

    with open(EXAMPLE, "rb") as f:
        data = tomllib.load(f)
    assert isinstance(data, dict) and data


def test_no_schema_key_dropped_from_configfile():
    """Every schema key must exist on its target dataclass (catches typos in
    configfile.py, e.g. a key renamed in the dataclass but not in the schema)."""
    import dataclasses

    CLASSES = {
        "whisper": WhisperConfig,
        "audio": AudioConfig,
        "diarize": DiarizeConfig,
        "diarize.pyannote": PyannoteConfig,
        "diarize.whisperx": WhisperXConfig,
        "diarize.voiceid": VoiceIdConfig,
        "llm": LLMConfig,
        "llm.openai_compat": OpenAICompatibleConfig,
        "summarize": SummarizeConfig,
        "summarize.architecture": ArchitectureSummarizeConfig,
        "summarize.topic_synthesis": TopicSynthesisConfig,
        "ui": UIConfig,
        "export.obsidian": ObsidianExportConfig,
    }
    for section, (schema, _attr_path) in SECTIONS.items():
        cls = CLASSES.get(section)
        if cls is None:  # paths: dynamic fields on PathsConfig
            continue
        field_names = {f.name for f in dataclasses.fields(cls)}
        bad = [k for k in schema if k not in field_names]
        assert not bad, f"[{section}] schema keys missing on {cls.__name__}: {bad}"


def test_topic_synthesis_and_project_map_load_from_toml():
    """Both were documented but ignored as unknown keys until 2026-12-22."""
    cfg = Config()
    warnings = CF.apply_config_data(cfg, {
        "summarize": {"topic_synthesis": {"default_project": "Ops", "enabled": False}},
        "export": {"obsidian": {"project_map": {"Billing API": "Billing"}}},
    })
    assert warnings == []
    assert cfg.summarize.topic_synthesis.default_project == "Ops"
    assert cfg.summarize.topic_synthesis.enabled is False
    assert cfg.export.obsidian.project_map == {"Billing API": "Billing"}
