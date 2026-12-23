"""Answer a question about one meeting from its transcript (the panel's «Preguntar»).

One call to the summary's LLM with the whole transcript, like the summary
itself; the answer cites the transcript's timestamps.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ..config import Config
from ..llm import LLMClient, make_client
from .retries import complete_with_transient_backoff
from .summarize import NOTES_SUFFIX

MAX_ANSWER_TOKENS = 2000

SYSTEM_PROMPT = """You answer questions about one meeting, using only its transcript (and the user's notes, if any).

- Answer in the language of the question, briefly and directly. Markdown lists are fine.
- Back each fact with the moment it was said, using the transcript's timestamp, like [00:12:34].
- If the transcript does not say, answer that it was not discussed in this meeting. Never guess and never use outside knowledge.
- Use people's names as the transcript writes them."""


CITE_RULE = ("After each point of your answer, write the timestamp of the transcript line it comes from, "
             "copied from that line, for example [00:12:34].")


class AskError(Exception):
    """The question cannot be sent (no transcript yet, or too long for the model)."""


def ask_session(cfg: Config, session_dir: Path, session_id: str, question: str, *,
                client: LLMClient | None = None, printer: Callable[[str], None] = print) -> str:
    """The LLM's answer to `question` about this meeting, as Markdown."""
    md = session_dir / f"{session_id}.md"
    if not md.exists():
        raise AskError("this meeting has no transcript yet")
    transcript = md.read_text(encoding="utf-8")
    notes_path = session_dir / f"{session_id}{NOTES_SUFFIX}"
    if notes_path.exists() and (notes := notes_path.read_text(encoding="utf-8").strip()):
        transcript = f"USER NOTES (written by the user, not part of the transcript):\n\n{notes}\n\n---\n\n{transcript}"
    max_in = cfg.summarize.max_input_tokens or cfg.llm.max_input_tokens
    if len(transcript) // 4 > max_in:  # ~4 characters a token, as the summary estimates
        raise AskError(f"the transcript is too long for the model (max_input_tokens={max_in:,})")
    response = complete_with_transient_backoff(
        client or make_client(cfg),
        # Repeated after the question: small models (the summary's) skip the
        # citations when the rule is only in the system prompt.
        prompt=f"TRANSCRIPT:\n\n{transcript}\n\n---\n\nQUESTION: {question}\n\n{CITE_RULE}",
        system_prompt=SYSTEM_PROMPT,
        max_output_tokens=MAX_ANSWER_TOKENS,
        printer=printer,
    )
    return response.text.strip()
