"""Managed sections and task checkbox preservation."""

from __future__ import annotations

import fcntl
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .paths import ObsidianExportError

_TASK_LINE_RE = re.compile(r"(?m)^(\s*)- \[([ xX-])\] (.+)$")
# Obsidian Tasks appends "✅ YYYY-MM-DD" / "❌ YYYY-MM-DD" when a task is
# done/cancelled; it must not break the match against the re-export.
_DONE_SUFFIX_RE = re.compile(r"\s*(?:✅|❌)\s*\d{4}-\d{2}-\d{2}\s*$")


def _task_key(text: str) -> str:
    return " ".join(_DONE_SUFFIX_RE.sub("", text).casefold().split())


def _managed_markers(name: str) -> tuple[str, str]:
    """Return the `(start, end)` HTML comment markers for `name`."""
    return (
        f"<!-- jarvis:managed:start:{name} -->",
        f"<!-- jarvis:managed:end:{name} -->",
    )


def _replace_managed_section(text: str, name: str, body: str) -> str:
    """Return `text` with the `[start … end]` block named `name` replaced."""
    start, end = _managed_markers(name)
    start_idx = text.find(start)
    end_idx = text.find(end, start_idx + len(start)) if start_idx != -1 else -1

    new_block = f"{start}\n{body.strip()}\n{end}"

    if start_idx != -1 and end_idx != -1:
        return text[:start_idx] + new_block + text[end_idx + len(end):]

    sep = "\n\n" if text and not text.endswith("\n") else ("\n" if text else "")
    return text + sep + new_block + "\n"


_DONE_FIELD_RE = re.compile(r"(?:✅|❌)\s*\d{4}-\d{2}-\d{2}")
# Every Obsidian Tasks emoji field. The plugin rewrites (and reorders) the
# whole line when a task is ticked, so keys must ignore these fields.
_TASKS_FIELD_RE = re.compile(
    r"\s*(?:(?:📅|⏳|🛫|➕|✅|❌)\s*\d{4}-\d{2}-\d{2}|(?:🆔|⛔)\s*\S+|[🔺⏫🔼🔽⏬])"
)
_ID_RE = re.compile(r"🆔\s*(\S+)")
_TS_RE = re.compile(r"`\[(\d{1,2}:\d{2}(?::\d{2})?)\]`")
_WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")
_DESC_CUT_RE = re.compile(r" \[| — | `")


def _field_free_key(text: str) -> str:
    return " ".join(_TASKS_FIELD_RE.sub("", text).casefold().split())


def _description_key(text: str) -> str:
    """Task text before its fields; survives the legacy → structured switch."""
    plain = _WIKILINK_RE.sub(lambda m: m.group(2) or m.group(1), text)
    return _field_free_key(_DESC_CUT_RE.split(plain, maxsplit=1)[0])


def _task_features(note: str) -> list[tuple[str, str, str, str, str]]:
    """`(mark, text, id, ts, …)` per task line, with `id` kept only when reliable.

    An ID hashes the task's position among tasks sharing its timestamp, so
    a re-summary that reorders those tasks would swap IDs: only trust an ID
    whose timestamp appears on a single task line of the note.
    """
    lines = _TASK_LINE_RE.findall(note)
    ts_of = [(_TS_RE.search(t).group(1) if _TS_RE.search(t) else "") for _i, _m, t in lines]
    counts: dict[str, int] = {}
    for ts in ts_of:
        if ts:
            counts[ts] = counts.get(ts, 0) + 1
    out = []
    for (_indent, mark, text), ts in zip(lines, ts_of, strict=True):
        m = _ID_RE.search(text)
        has_id = bool(m)
        tid = m.group(1) if m and ts and counts[ts] == 1 else ""
        unique_ts = ts if ts and counts[ts] == 1 else ""
        out.append((mark, text, tid, unique_ts, "id" if has_id else ""))
    return out


def _preserve_checked_states(new_body: str, existing_note: str) -> str:
    """Carry user checkbox states across a full-body meeting re-export.

    A new open task takes the state of the old closed task found by, in order:
    1. its reliable `🆔`; 2. its full text minus Tasks emoji fields;
    3. for old lines without `🆔`, description + `[ts]`; 4. the `[ts]` alone,
    when it is on a single task line in both notes.
    """
    if not existing_note.strip():
        return new_body
    by_id: dict[str, tuple[str, str]] = {}
    by_text: dict[str, tuple[str, str]] = {}
    by_desc: dict[str, tuple[str, str]] = {}
    by_ts: dict[str, tuple[str, str]] = {}
    for mark, text, tid, unique_ts, has_id in _task_features(existing_note):
        if mark not in "xX-":
            continue
        done = _DONE_FIELD_RE.search(text)
        hit = ("x" if mark in "xX" else "-", " " + done.group(0) if done else "")
        if tid:
            by_id[tid] = hit
        by_text[_field_free_key(text)] = hit
        ts = _TS_RE.search(text)
        if not has_id:
            by_desc[_description_key(text) + "|" + (ts.group(1) if ts else "")] = hit
        if unique_ts:
            by_ts[unique_ts] = hit
    if not by_text:
        return new_body

    new_features = iter(_task_features(new_body))

    def _recheck(m: re.Match) -> str:
        indent, mark, text = m.groups()
        _mark, _text, tid, unique_ts, _has_id = next(new_features)
        if mark != " ":
            return m.group(0)
        ts = _TS_RE.search(text)
        hit = (
            (by_id.get(tid) if tid else None)
            or by_text.get(_field_free_key(text))
            or by_desc.get(_description_key(text) + "|" + (ts.group(1) if ts else ""))
            or (by_ts.get(unique_ts) if unique_ts else None)
        )
        if hit is None:
            return m.group(0)
        new_mark, suffix = hit
        if suffix and not _DONE_FIELD_RE.search(text):
            text = text.rstrip() + suffix
        return f"{indent}- [{new_mark}] {text}"

    return _TASK_LINE_RE.sub(_recheck, new_body)


class VaultLockTimeout(ObsidianExportError):
    """The shared vault lock stayed busy past the timeout."""


def _vault_lock_path() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get(
        "XDG_CACHE_HOME", str(Path.home() / ".cache")
    )
    return Path(base) / "obsidian-vault.lock"


@contextmanager
def vault_lock(timeout: float = 30.0, path: Path | None = None) -> Iterator[None]:
    """Exclusive `flock` shared with Working Helper. Not reentrant."""
    lock_path = path or _vault_lock_path()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a") as fh:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise VaultLockTimeout(
                        f"Vault lock {lock_path} still busy after {timeout:.0f}s"
                    ) from None
                time.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
