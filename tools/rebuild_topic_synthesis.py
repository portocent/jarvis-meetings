#!/usr/bin/env python3
"""Rewrite topic syntheses from scratch, from the topic's real meetings.

Older syntheses were written without the meeting's title or date in the
prompt, so the LLM invented both (future-dated meetings included). This
rebuilds a topic's `## Synthesis` from every meeting tagged with it:
summary + decisions, each headed by the exact note link to copy.

Usage:
    ./tools/rebuild_topic_synthesis.py                # topics with bad dates
    ./tools/rebuild_topic_synthesis.py "NetBox Integration" --dry-run

Writes the new prose to the topic note's managed block AND to the latest
session's `<session>.topic_synthesis.json`, so a later re-export keeps it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

try:
    import openai  # noqa: F401
except ModuleNotFoundError:
    _venv_py = Path(__file__).resolve().parent.parent / ".venv" / "bin" / "python"
    if _venv_py.exists() and sys.executable != str(_venv_py):
        os.execv(str(_venv_py), [str(_venv_py), str(Path(__file__).resolve()), *sys.argv[1:]])
    raise

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import argparse  # noqa: E402
import datetime as dt  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402

from jarvis.config import Config  # noqa: E402
from jarvis.configfile import apply_config_data, load_config_file  # noqa: E402
from jarvis.export_obsidian import resolve_paths  # noqa: E402
from jarvis.llm import make_client  # noqa: E402
from jarvis.obsidian.index import _load_meeting_index, _meetings_for_topic  # noqa: E402
from jarvis.obsidian.managed import _replace_managed_section  # noqa: E402
from jarvis.people import default_people_path  # noqa: E402
from jarvis.pipelines.retries import complete_with_transient_backoff  # noqa: E402
from jarvis.pipelines.topic_synthesis import (  # noqa: E402
    drop_unknown_links,
    read_existing_topic_synthesis,
)
from jarvis.storage import resolve_session_dir  # noqa: E402

SYSTEM = """You write the living synthesis note for one project topic: the canonical answer to "what has been decided about X so far".

You get every meeting that discussed the topic, oldest first. Each starts with a header line containing its exact Obsidian link and its date.

Rules:
- ENGLISH prose, 3-8 sentences. Return ONLY the prose, no heading, no fences.
- State concrete decisions with their meeting date, e.g. "On 2026-09-23 it was decided that ...". Use only dates from the headers.
- When a later meeting changed an earlier decision, say so explicitly with both dates. Keep still-valid decisions; drop chatter.
- Cite 1-3 key meetings by COPYING their link from a header verbatim. Never construct, guess or reformat a link.
- Do not invent anything that is not in the material."""

BAD = re.compile(r"(?i)this meeting'?s date|on this date|in this meeting")


def bad_topics(topics_dir: Path, today: str) -> list[str]:
    """Topics whose synthesis cites a future date or an undated 'this meeting'."""
    out = []
    for p in sorted(topics_dir.glob("*.md")):
        body = read_existing_topic_synthesis(p.stem, topics_dir)
        dates = re.findall(r"\b(20\d\d-\d\d-\d\d)\b", body)
        if any(d > today for d in dates) or BAD.search(body):
            out.append(p.stem)
    return out


def meeting_block(cfg: Config, m) -> str:
    sdir = resolve_session_dir(cfg.paths.sessions_dir, m.session_id, must_exist=False)
    summary = ""
    try:
        summary = (sdir / f"{m.session_id}.summary.md").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    try:
        decisions = json.loads((sdir / f"{m.session_id}.decisions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        decisions = []
    lines = [f"### [[{m.wikilink_target}]] — {m.date}", summary]
    texts = [str(d.get("text", "")).strip() for d in decisions if isinstance(d, dict)]
    if any(texts):
        lines.append("Decisions:\n" + "\n".join(f"- {t}" for t in texts if t))
    return "\n".join(x for x in lines if x)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("topics", nargs="*", help="Topic names (default: auto-detect bad ones)")
    ap.add_argument("--dry-run", action="store_true", help="Print, do not write")
    ap.add_argument("--config", default=None)
    args = ap.parse_args()

    cfg = Config()
    apply_config_data(cfg, load_config_file(Path(args.config).expanduser() if args.config else None)[0])
    paths = resolve_paths(cfg)
    today = dt.date.today().isoformat()
    index = _load_meeting_index(cfg.paths.sessions_dir, default_people_path(), paths.meetings_dir)
    known = {p.stem for p in paths.jarvis_root.rglob("*.md")}
    topics = args.topics or bad_topics(paths.topics_dir, today)
    print(f"{len(topics)} topic(s) to rebuild")
    client = make_client(cfg)

    for topic in topics:
        meetings = sorted(_meetings_for_topic(index, topic), key=lambda m: m.started_at or m.date)
        if not meetings:
            print(f"⚠️  {topic}: no meetings tagged, skipped")
            continue
        prompt = f"TOPIC: {topic}\n\n" + "\n\n".join(meeting_block(cfg, m) for m in meetings)
        resp = complete_with_transient_backoff(
            client, prompt=prompt, system_prompt=SYSTEM,
            max_output_tokens=cfg.summarize.topic_synthesis.max_output_tokens or 2000,
            printer=print,
        )
        text = drop_unknown_links(resp.text.strip(), known)
        future = [d for d in re.findall(r"\b(20\d\d-\d\d-\d\d)\b", text) if d > today]
        flag = f"  ⚠️ future dates still present: {future}" if future else ""
        print(f"\n=== {topic} ({len(meetings)} meetings){flag}\n{text}")
        if args.dry_run:
            continue

        note = paths.topics_dir / f"{topic}.md"
        note.write_text(
            _replace_managed_section(note.read_text(encoding="utf-8"), "synthesis",
                                     "## Synthesis\n\n" + text),
            encoding="utf-8",
        )
        latest = meetings[-1].session_id
        sfile = resolve_session_dir(cfg.paths.sessions_dir, latest) / f"{latest}.topic_synthesis.json"
        try:
            data = json.loads(sfile.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {"topics": {}, "assignments": {}}
        data.setdefault("topics", {})[topic] = text
        sfile.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
