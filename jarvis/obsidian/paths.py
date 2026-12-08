"""Vault path resolution and filesystem sanitization."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..config import Config

_ILLEGAL_FS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ILLEGAL_LINK_CHARS = re.compile(r"[\[\]|#^]")
_MULTI_SPACE = re.compile(r"\s+")


class ObsidianExportError(Exception):
    """Raised on unrecoverable export errors (vault missing, IO failure)."""


@dataclass
class ExportPaths:
    """All the directories the exporter writes into for one run."""

    vault_root: Path
    jarvis_root: Path
    meetings_dir: Path
    people_dir: Path
    daily_dir: Path
    topics_dir: Path
    architecture_dir: Path = Path()
    projects_dir: Path = Path()
    workstreams_dir: Path = Path()
    initiatives_dir: Path = Path()


def resolve_paths(cfg: Config, vault_override: str | None = None) -> ExportPaths:
    """Compute and return the full set of paths from config + CLI override."""
    obs = cfg.export.obsidian
    raw_vault = (vault_override or obs.vault_path or "").strip()
    if not raw_vault:
        raise ObsidianExportError(
            "Obsidian vault path is empty. Set `[export.obsidian].vault_path` "
            "in your config.toml or pass `--vault PATH` on the CLI."
        )
    vault_root = Path(raw_vault).expanduser().resolve()
    jarvis_root = vault_root / obs.subfolder if obs.subfolder else vault_root
    meetings_dir = jarvis_root / obs.meetings_subdir
    people_dir = jarvis_root / obs.people_subdir
    daily_dir = jarvis_root / obs.daily_subdir
    topics_dir = jarvis_root / obs.topics_subdir if obs.topics_subdir else Path("")
    architecture_dir = (
        jarvis_root / obs.architecture_subdir
        if obs.architecture_subdir
        else Path("")
    )
    projects_dir = (
        jarvis_root / obs.projects_subdir
        if getattr(obs, "projects_subdir", "")
        else Path("")
    )
    workstreams_dir = (
        jarvis_root / obs.workstreams_subdir
        if getattr(obs, "workstreams_subdir", "")
        else Path("")
    )
    initiatives_dir = (
        jarvis_root / obs.initiatives_subdir
        if getattr(obs, "initiatives_subdir", "")
        else Path("")
    )
    return ExportPaths(
        workstreams_dir=workstreams_dir,
        initiatives_dir=initiatives_dir,
        vault_root=vault_root,
        jarvis_root=jarvis_root,
        meetings_dir=meetings_dir,
        people_dir=people_dir,
        daily_dir=daily_dir,
        topics_dir=topics_dir,
        architecture_dir=architecture_dir,
        projects_dir=projects_dir,
    )


def _safe_filename(name: str, *, fallback: str = "untitled") -> str:
    """Render `name` as a safe filename component (no extension)."""
    cleaned = _ILLEGAL_FS_CHARS.sub("-", name or "")
    cleaned = _MULTI_SPACE.sub(" ", cleaned).strip(" .")
    return cleaned or fallback


def _safe_wikilink_text(name: str) -> str:
    """Strip characters that would corrupt an Obsidian `[[…]]` link."""
    return _ILLEGAL_LINK_CHARS.sub("", name or "").strip()
