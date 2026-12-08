"""Living-topic synthesis pass (§5.20 / §7.4).

For every topic a meeting touches, folds the meeting's findings into an
updated synthesis prose ("what did we decide about X so far") and classifies
the topic into a Project hub note.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from ..config import Config
from ..llm import LLMClient
from ..skills import load_skill
from .retries import complete_with_transient_backoff

if TYPE_CHECKING:
    from .summarize import _Payload

logger = logging.getLogger(__name__)

DEFAULT_TOPIC_SYNTHESIS_SYSTEM_PROMPT = """You maintain living synthesis notes for project topics. Each topic has an existing synthesis (prose summarizing what has been decided about that topic so far, across many meetings). A NEW meeting just happened; your job is to fold its content into each affected topic's synthesis AND classify each topic into its project.

Return ONLY one JSON object — nothing else, no markdown fences:

{
  "topics": {
    "<Topic Name>": "<updated synthesis prose>"
  },
  "assignments": {
    "<Topic Name>": "<Project Name>"
  }
}

`topics`: one entry per topic listed in the user prompt, keyed EXACTLY as listed.
`assignments`: one entry per topic as well, value = the project name picked VERBATIM from the PROJECTS list in the user prompt.

Rules for each synthesis:
- ENGLISH prose, 3-8 sentences.
- Emphasize concrete decisions: state each decision with its meeting date, e.g. "On 2026-09-23 it was decided that ...".
- Merge the NEW meeting's decisions/findings into the existing synthesis: keep still-valid prior decisions, supersede or extend ones the new meeting changed (say so explicitly with both dates), and add what is new.
- Reference meetings as Obsidian wikilinks ONLY by copying a link verbatim: the THIS MEETING link given in the user prompt, or a link already present in the existing synthesis. Never construct, guess or reformat a meeting title or date; if you cannot copy a link, mention the date in plain text instead.
- Do not invent decisions that are not in the provided material. If the existing synthesis is empty, write a fresh one from the meeting content alone.
- Keep the prose compact: this note is the canonical "what did we decide about X" answer.

Rules for assignments:
- Each project in the PROJECTS list has a one-paragraph description. Match the TOPIC to the project whose description covers its subject matter.
- Use the project name EXACTLY as listed (it is a note name; renaming breaks links).
- Every topic must get exactly one assignment. When genuinely torn between two, pick the more specific fit; only fall back to the default project if none of the descriptions covers the topic at all.
"""

STATE_FIELDS = ("avance", "decisiones", "bloqueos", "abierto", "esperando_a", "proximo_hito")

STATE_REQUEST = """

ALSO add a third key "state": one object per topic, keyed exactly like "topics", saying where that topic stands AFTER this meeting:
"state": {"<Topic Name>": {"avance": F, "decisiones": F, "bloqueos": F, "abierto": F, "esperando_a": F, "proximo_hito": F}}
where each F is {"text": "<one short sentence>", "source_ts": "<timestamp copied from MEETING DECISIONS or MEETING ACTION ITEMS>"} or null when this meeting said nothing about it.
Use only what this meeting said about that topic; never invent. Write the text in the meeting's language. "esperando_a" names who we are waiting on and for what."""


def _valid_state(obj: object) -> dict[str, dict[str, str] | None] | None:
    """One topic's `state`, normalized; None when it does not validate."""
    if not isinstance(obj, dict):
        return None
    out: dict[str, dict[str, str] | None] = {}
    for f in STATE_FIELDS:
        v = obj.get(f)
        if v is None:
            out[f] = None
        elif isinstance(v, dict) and str(v.get("text") or "").strip():
            out[f] = {"text": str(v["text"]).strip(), "source_ts": str(v.get("source_ts") or "")}
        else:
            return None
    return out if any(out.values()) else None


def read_existing_topic_synthesis(topic: str, topics_dir: Path) -> str:
    """Return the current synthesis prose of `Topics/<Topic>.md`, or ""."""
    note = topics_dir / f"{topic}.md"
    try:
        text = note.read_text(encoding="utf-8")
    except OSError:
        return ""
    start = "<!-- jarvis:managed:start:synthesis -->"
    end = "<!-- jarvis:managed:end:synthesis -->"
    s = text.find(start)
    e = text.find(end, s + len(start)) if s != -1 else -1
    if s == -1 or e == -1:
        return ""
    body = text[s + len(start) : e].strip()
    return body.removeprefix("## Synthesis").strip()


def read_project_catalog(cfg: Config) -> list[tuple[str, str]]:
    """Read the Projects/ hub notes: `[(name, overview)]` per project."""
    try:
        from jarvis.export_obsidian import resolve_paths

        projects_dir = resolve_paths(cfg).projects_dir
    except Exception:  # noqa: BLE001
        return []
    if str(projects_dir) in {"", "."} or not projects_dir.is_dir():
        return []
    catalog: list[tuple[str, str]] = []
    for p in sorted(projects_dir.glob("*.md")):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r"(?m)^# (.+)$", text)
        if not m:
            continue
        name = m.group(1).strip()
        after_title = text[m.end():]
        first_marker = after_title.find("<!-- jarvis:managed:start:")
        overview = (
            after_title[:first_marker] if first_marker != -1 else after_title
        ).strip()
        overview = re.sub(r"_\([^)]*\)_", "", overview).strip()
        if name and overview:
            catalog.append((name, overview[:600]))
    return catalog


_WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]")


def drop_unknown_links(text: str, known: set[str]) -> str:
    """Remove wikilinks whose target is not an existing note stem.

    The LLM invents meeting titles (even future-dated ones); a dangling
    link reads as evidence, so a "([[fake]])" citation is dropped whole
    and any other unknown link is unwrapped to its plain text.
    """

    def ok(target: str) -> bool:
        return target.strip().split("/")[-1].removesuffix(".md") in known

    def cite(m: re.Match[str]) -> str:
        return m.group(0) if ok(m.group(1)) else ""

    def unwrap(m: re.Match[str]) -> str:
        return m.group(0) if ok(m.group(1)) else (m.group(2) or m.group(1).split("/")[-1]).strip()

    text = re.sub(r"\s*\(" + _WIKILINK.pattern + r"\)", cite, text)
    return _WIKILINK.sub(unwrap, text)


def warn_topic_duplicates(
    cfg: Config,
    topics: list[str],
    printer: Callable[[str], None],
) -> None:
    """Warn when a topic label is fuzzy-close to an existing one."""
    try:
        from jarvis.export_obsidian import resolve_paths

        topics_dir = resolve_paths(cfg).topics_dir
        if str(topics_dir) in {"", "."} or not topics_dir.is_dir():
            return
        existing = [p.stem for p in topics_dir.glob("*.md")]
    except Exception:  # noqa: BLE001
        return
    for t in topics:
        if t in existing:
            continue
        for e in existing:
            if difflib.SequenceMatcher(None, t.casefold(), e.casefold()).ratio() >= 0.85:
                printer(
                    f"⚠️  Topic '{t}' is very similar to existing '{e}' — "
                    f"consider reusing '{e}' verbatim (topics match "
                    f"case-insensitively and exactly)."
                )
                break


def generate_topic_syntheses(
    client: LLMClient,
    *,
    cfg: Config,
    summary_md: str,
    payload: _Payload,
    max_output_tokens: int,
    max_retries: int,
    printer: Callable[[str], None],
    meeting_ref: str = "",
) -> tuple[dict[str, str], dict[str, str], dict[str, dict]]:
    """Fold meeting content into syntheses, classify topics into projects and
    extract each topic's state (`{}` when the model gave none that validates)."""
    topic_skill = load_skill(
        "topic_synthesis", fallback_prompt=DEFAULT_TOPIC_SYNTHESIS_SYSTEM_PROMPT
    )
    system_prompt = (
        cfg.summarize.topic_synthesis.system_prompt
        or topic_skill.render_system()
        or DEFAULT_TOPIC_SYNTHESIS_SYSTEM_PROMPT
    )

    from jarvis.export_obsidian import resolve_paths

    paths = resolve_paths(cfg)
    topics_dir = paths.topics_dir
    catalog = read_project_catalog(cfg)

    topic_blocks = []
    for topic in payload.topics:
        existing = read_existing_topic_synthesis(topic, topics_dir)
        topic_blocks.append(
            f"### {topic}\n{existing or '(no prior synthesis — write a fresh one)'}"
        )

    project_block = ""
    if catalog:
        project_block = (
            "PROJECTS (assign every topic to one of these, name VERBATIM):\n"
            + "\n".join(f"- {n}: {d}" for n, d in catalog)
            + "\n\n"
        )

    this_meeting = (
        f"THIS MEETING: date {meeting_ref[:10]}, cite it exactly as [[{meeting_ref}]]\n\n"
        if meeting_ref
        else ""
    )
    user_prompt = (
        f"{this_meeting}"
        "TOPICS DISCUSSED IN THIS MEETING:\n"
        f"{json.dumps(list(payload.topics), ensure_ascii=False)}\n\n"
        f"{project_block}"
        f"MEETING SUMMARY:\n{summary_md}\n\n"
        "MEETING DECISIONS:\n"
        f"{json.dumps([d.model_dump() for d in payload.decisions], ensure_ascii=False, indent=2)}\n\n"
        "MEETING ACTION ITEMS:\n"
        f"{json.dumps([a.model_dump() for a in payload.action_items], ensure_ascii=False, indent=2)}\n\n"
        "TOPICS TO UPDATE (one JSON entry per topic, keyed exactly):\n"
        + "\n\n".join(topic_blocks)
    )

    last_error: str | None = None

    # One extra attempt without `state` once the normal retries run out, so
    # the extra field never costs the synthesis itself.
    for attempt, with_state in enumerate([True] * (max_retries + 1) + [False]):
        prompt = user_prompt + (STATE_REQUEST if with_state else "")
        if attempt > 0:
            printer(
                f"   ↻ Retry {attempt}/{max_retries} after topic-synthesis "
                f"schema error{'' if with_state else ' (without state)'}..."
            )
            prompt = (
                f"{prompt}\n\n--- IMPORTANT ---\nYour previous response "
                f"was invalid. Error: {last_error}\nReturn ONLY one JSON "
                f"object with the keys described above."
            )

        response = complete_with_transient_backoff(
            client,
            prompt=prompt,
            system_prompt=system_prompt,
            max_output_tokens=max_output_tokens,
            printer=printer,
        )

        try:
            raw = response.text.strip()
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
            data = json.loads(raw)
            topics = data["topics"]
            if not isinstance(topics, dict):
                raise ValueError("`topics` must be an object")
            known = {n for n, _ in catalog}
            default = cfg.summarize.topic_synthesis.default_project
            raw_assignments = data.get("assignments") or {}
            if not isinstance(raw_assignments, dict):
                raise ValueError("`assignments` must be an object")
            assignments: dict[str, str] = {}
            for t in topics:
                given = str(raw_assignments.get(t) or "")
                assignments[str(t)] = given if given in known else default
            raw_state = data.get("state") if with_state else None
            state = {
                str(t): st
                for t, raw in (raw_state.items() if isinstance(raw_state, dict) else [])
                if t in topics and (st := _valid_state(raw))
            }
            root = paths.jarvis_root
            has_vault = str(root) not in {"", "."} and root.is_dir()
            known_notes = (
                {p.stem for p in root.rglob("*.md")} | {meeting_ref} if has_vault else set()
            )
            return (
                {
                    str(k): drop_unknown_links(str(v), known_notes) if has_vault else str(v)
                    for k, v in topics.items()
                    if str(v).strip()
                },
                assignments,
                state,
            )
        except Exception as e:  # noqa: BLE001
            last_error = str(e)[:300]

    from .summarize import SummarySchemaError

    raise SummarySchemaError(
        f"Topic synthesis response failed schema validation after "
        f"{max_retries + 2} attempt(s). Last error: {last_error}"
    )


def generate_topic_syntheses_best_effort(
    client: LLMClient,
    *,
    session_id: str = "",
    cfg: Config,
    summary_md: str,
    payload: _Payload,
    max_output_tokens: int,
    max_retries: int | None = None,
    printer: Callable[[str], None],
    meeting_ref: str = "",
) -> tuple[dict[str, str], dict[str, str], dict[str, dict]] | None:
    """Wrap `generate_topic_syntheses` to never fail the summary pipeline."""
    if not payload.topics:
        return None
    effective_retries = (
        max_retries if max_retries is not None else cfg.summarize.max_retries
    )
    try:
        printer(
            f"🧠 Synthesizing topics for {session_id or 'session'}: "
            f"{', '.join(payload.topics)} ..."
        )
        warn_topic_duplicates(cfg, payload.topics, printer)
        return generate_topic_syntheses(
            client,
            cfg=cfg,
            summary_md=summary_md,
            payload=payload,
            max_output_tokens=max_output_tokens,
            max_retries=effective_retries,
            printer=printer,
            meeting_ref=meeting_ref,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("Topic synthesis pass failed (ignored): %s", e)
        printer(f"   ⚠️  Topic synthesis failed (summary is unaffected): {e}")
        return None
