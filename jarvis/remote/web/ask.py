"""Ask a meeting a question in the panel; questions and answers stay in `<id>.asks.json`."""

from __future__ import annotations

import datetime
import json
import threading
from pathlib import Path
from typing import Any

from ...config import Config
from ..errors import HttpError

ASKS_SUFFIX = ".asks.json"
MAX_QUESTION_CHARS = 1000
KEEP = 20  # newest questions kept per meeting
_lock = threading.Lock()  # one read-modify-write of an asks file at a time


def load_asks(sdir: Path, sid: str) -> list[dict[str, Any]]:
    try:
        data = json.loads((sdir / f"{sid}{ASKS_SUFFIX}").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [a for a in data.get("asks", []) if isinstance(a, dict)] if isinstance(data, dict) else []


def post_ask(cfg: Config, sid: str, form: dict[str, str]) -> None:
    """Ask the LLM and keep the question with its answer (or the error)."""
    from ...llm import LLMError
    from ...pipelines.ask import AskError, ask_session
    from ..pipeline import _sdir

    question = " ".join(form.get("question", "").split())
    if not question:
        raise HttpError(400, "empty question")
    if len(question) > MAX_QUESTION_CHARS:
        raise HttpError(413, f"question too long (max {MAX_QUESTION_CHARS:,} characters)")
    sdir = _sdir(cfg, sid)
    if sdir is None:
        raise HttpError(404, "session not found")
    entry: dict[str, Any] = {"q": question, "at": datetime.datetime.now().isoformat(timespec="minutes")}
    try:
        entry["a"] = ask_session(cfg, sdir, sid, question, printer=lambda _m: None)
    except (AskError, LLMError) as e:
        entry["error"] = str(e)[:300]
    path = sdir / f"{sid}{ASKS_SUFFIX}"
    with _lock:
        asks = (load_asks(sdir, sid) + [entry])[-KEEP:]
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"asks": asks}, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
