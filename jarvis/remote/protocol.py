"""Wire format shared by jarvis-client and jarvis-server.

Stdlib only: the client imports this on a laptop without torch.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1

# session_YYYYmmdd_HHMMSS — the existing id format (other code parses the
# date out of it, see storage._date_from_session_id).
SESSION_ID_RE = re.compile(r"^session_\d{8}_\d{6}$")
STREAMS = ("mic", "others")


class ProtocolError(ValueError):
    """A manifest or name that must be rejected (HTTP 400)."""


def check_session_id(session_id: str) -> str:
    if not SESSION_ID_RE.match(session_id or ""):
        raise ProtocolError(f"invalid session id: {session_id!r}")
    return session_id


def allowed_file_names(session_id: str) -> set[str]:
    """Audio (FLAC) + the session JSON written at record time (title,
    language, bookmarks, devices) + its capture metrics."""
    return {f"{session_id}.{s}.flac" for s in STREAMS} | {
        f"{session_id}.json",
        f"{session_id}.metrics.json",
    }


def check_file_name(session_id: str, name: str) -> str:
    if name not in allowed_file_names(session_id):
        raise ProtocolError(f"file name not allowed: {name!r}")
    return name


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


@dataclass
class FileEntry:
    name: str
    size: int
    sha256: str


@dataclass
class Manifest:
    session_id: str
    client_host: str
    started_at: str
    ended_at: str = ""
    title: str = ""
    language: str = ""
    mode: str = "single"
    bookmarks: list[dict[str, Any]] = field(default_factory=list)
    devices: dict[str, str] = field(default_factory=dict)
    capture_metrics: dict[str, Any] = field(default_factory=dict)
    files: list[FileEntry] = field(default_factory=list)
    version: int = MANIFEST_VERSION

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @classmethod
    def from_dict(cls, data: Any) -> Manifest:
        if not isinstance(data, dict):
            raise ProtocolError("manifest must be a JSON object")
        if data.get("version") != MANIFEST_VERSION:
            raise ProtocolError(f"unsupported manifest version: {data.get('version')!r}")
        sid = check_session_id(str(data.get("session_id", "")))
        raw_files = data.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            raise ProtocolError("manifest has no files")
        files: list[FileEntry] = []
        seen: set[str] = set()
        for f in raw_files:
            if not isinstance(f, dict):
                raise ProtocolError("bad file entry")
            name = check_file_name(sid, str(f.get("name", "")))
            if name in seen:
                raise ProtocolError(f"duplicate file: {name}")
            seen.add(name)
            sha = str(f.get("sha256", ""))
            if not re.fullmatch(r"[0-9a-f]{64}", sha):
                raise ProtocolError(f"bad sha256 for {name}")
            try:
                size = int(f.get("size", -1))
            except (TypeError, ValueError):
                raise ProtocolError(f"bad size for {name}") from None
            if size < 0:
                raise ProtocolError(f"bad size for {name}")
            files.append(FileEntry(name=name, size=size, sha256=sha))
        bookmarks = data.get("bookmarks") or []
        if not isinstance(bookmarks, list):
            raise ProtocolError("bookmarks must be a list")
        return cls(
            session_id=sid,
            client_host=str(data.get("client_host", ""))[:100],
            started_at=str(data.get("started_at", "")),
            ended_at=str(data.get("ended_at", "")),
            title=str(data.get("title", ""))[:300],
            language=str(data.get("language", ""))[:10],
            mode=str(data.get("mode", "single"))[:20],
            bookmarks=[b for b in bookmarks if isinstance(b, dict)],
            devices={str(k): str(v) for k, v in (data.get("devices") or {}).items()},
            capture_metrics=dict(data.get("capture_metrics") or {}),
            files=files,
        )

    @classmethod
    def from_json(cls, text: str | bytes) -> Manifest:
        try:
            return cls.from_dict(json.loads(text))
        except json.JSONDecodeError as e:
            raise ProtocolError(f"manifest is not JSON: {e}") from None


def build_manifest(
    session_dir: Path,
    *,
    session_id: str,
    client_host: str,
    started_at: str,
    **meta: Any,
) -> Manifest:
    """Hash the FLAC files present in `session_dir` and build the manifest."""
    files = []
    for name in sorted(allowed_file_names(session_id)):
        p = session_dir / name
        if p.exists():
            files.append(FileEntry(name=name, size=p.stat().st_size, sha256=sha256_file(p)))
    return Manifest(
        session_id=session_id,
        client_host=client_host,
        started_at=started_at,
        files=files,
        **meta,
    )
