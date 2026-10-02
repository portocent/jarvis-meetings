"""Managed sections and task checkbox preservation."""

from __future__ import annotations

import re

_TASK_LINE_RE = re.compile(r"(?m)^- \[([ xX])\] (.+)$")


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


def _preserve_checked_states(new_body: str, existing_note: str) -> str:
    """Carry user checkbox states across a full-body meeting re-export."""
    if not existing_note.strip():
        return new_body
    checked = {
        " ".join(t.casefold().split())
        for mark, t in _TASK_LINE_RE.findall(existing_note)
        if mark == "x"
    }
    if not checked:
        return new_body

    def _recheck(m: re.Match) -> str:
        task = " ".join(m.group(2).casefold().split())
        if task in checked:
            return f"- [x] {m.group(2)}"
        return m.group(0)

    return _TASK_LINE_RE.sub(_recheck, new_body)
