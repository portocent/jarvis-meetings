"""Cross-session people catalog (`~/.config/jarvis/people.toml`).

This module is the source of truth for "who is who" across every Jarvis
session. Where ``<session>.speakers.toml`` answers "in THIS session,
SPEAKER_01 is Bob", ``people.toml`` answers "every time you say Bob /
Robert / bob.j you mean the same person, whose canonical name is Bob".

Why split this from the per-session mapping:

  - You don't want to retype the same names every time you label a new
    session — once a person is in the catalog, the TUI offers them as
    a one-keystroke `pick <N>` candidate.
  - You don't want silent inconsistencies. If you typed "Bob" in one
    session and "Robert" in another, the rest of the pipeline (RAG
    queries, summaries, the future Obsidian export) sees two different
    people. With the catalog, "Robert" resolves to canonical "Bob"
    automatically.

The catalog is intentionally simple:

    [people.<slug>]
    canonical    = "Bob"
    aliases      = ["Robert", "bob.j"]
    voice_id     = ""          # reserved for the future voice-print store
    sample_count = 8           # how many sessions contributed
    first_seen   = "2026-04-15"
    sessions     = ["session_20260415_103022", ...]
    role         = ""          # free-form, optional

The ``slug`` (the table key) is the **stable identity**; ``canonical``
is the display name and can be edited without breaking anything that
references the person. ``voice_id`` is the bridge to the voice-print
side of the catalog (``~/.config/jarvis/voices/voice_<id>.npy``) that
will land in PR 2b/2c — it is reserved here so that adding voice
matching later is a backward-compatible change.

This module exposes a small, side-effect-free API used from
``cli.py``, ``label_speakers.py``, ``storage.py`` and (eventually)
``rag.chunker``. It never raises on missing / corrupt TOML — when in
doubt, returns an empty catalog so the rest of Jarvis keeps working
as it did before this module existed.
"""

from __future__ import annotations

import datetime
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


PEOPLE_FILENAME = "people.toml"


def default_people_path() -> Path:
    """Canonical location, honoring ``XDG_CONFIG_HOME`` and ``APPDATA``.

    Mirrors the layout used by ``jarvis.configfile.default_config_path``
    so a user who already keeps ``config.toml`` under XDG finds the
    people catalog next to it without extra setup.
    """
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "jarvis" / PEOPLE_FILENAME
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "jarvis" / PEOPLE_FILENAME


@dataclass
class Person:
    """One entry of the people catalog.

    All fields are best-effort: the TOML is hand-editable and we treat
    missing keys as defaults. ``slug`` is **not** stored inside the
    table — it is the TOML section key — but we materialize it on this
    dataclass so callers can pass a single object around.
    """

    slug: str                            # stable identity, the `[people.<slug>]` key
    canonical: str                       # display name
    aliases: list[str] = field(default_factory=list)
    voice_id: str = ""                   # reserved for voice-print store
    sample_count: int = 0
    first_seen: str = ""                 # ISO date "YYYY-MM-DD"
    sessions: list[str] = field(default_factory=list)
    role: str = ""

    # ---- Helpers used by the TUI and the resolver ----

    def names(self) -> list[str]:
        """Every string this person responds to: canonical + aliases.

        Returned in display order (canonical first); callers wanting
        membership checks should use ``matches()`` instead — it does
        the case-insensitive comparison ``names()`` does not.
        """
        out: list[str] = []
        if self.canonical:
            out.append(self.canonical)
        for a in self.aliases:
            if a and a not in out:
                out.append(a)
        return out

    def matches(self, name: str) -> bool:
        """True if `name` matches canonical or any alias (case-insensitive)."""
        target = _norm_name(name)
        if not target:
            return False
        if _norm_name(self.canonical) == target:
            return True
        return any(_norm_name(a) == target for a in self.aliases)


# ----- Low-level normalization helpers -----


_NAME_NORM_PATTERN = re.compile(r"\s+")


def _norm_name(name: str) -> str:
    """Lowercase + strip + collapse whitespace, for alias matching only.

    We do NOT strip accents because "Lucía" and "Lucia" might be two
    different people in practice (different spellings). Users who
    want them to match should add one as an alias of the other.
    """
    if not name:
        return ""
    return _NAME_NORM_PATTERN.sub(" ", name.strip().lower())


def slugify(name: str) -> str:
    """Generate a stable slug from a display name.

    Conservative: lowercases, strips accents, replaces non-alphanumerics
    with underscores, collapses runs. Never empty (falls back to
    ``"person"`` if the input is just punctuation).
    """
    if not name:
        return "person"
    nfkd = unicodedata.normalize("NFKD", name)
    ascii_only = nfkd.encode("ASCII", "ignore").decode("ASCII")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_only).strip("_").lower()
    return slug or "person"


def unique_slug(base_slug: str, taken: set[str]) -> str:
    """Return ``base_slug`` if free, otherwise append ``_2``, ``_3``, ...

    Used when adding a new person whose name slug collides with an
    existing entry (e.g. two Bobs).
    """
    if base_slug not in taken:
        return base_slug
    i = 2
    while f"{base_slug}_{i}" in taken:
        i += 1
    return f"{base_slug}_{i}"


# ----- Catalog loading -----


def _read_toml(path: Path) -> dict[str, Any]:
    """Parse the TOML at `path` into a dict. Never raises."""
    try:
        try:
            import tomllib  # Python 3.11+
        except ImportError:  # pragma: no cover
            import tomli as tomllib  # type: ignore[no-redef]
        with open(path, "rb") as f:
            data = tomllib.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_people(path: Path | None = None) -> dict[str, Person]:
    """Read the catalog from `path` (or the default location).

    Returns an empty dict (not None) if the file does not exist or is
    corrupt. This makes every caller a one-liner without needing to
    branch on missing-file.

    The dict is keyed by ``slug``. Order is preserved as written in
    the TOML.
    """
    target = path or default_people_path()
    if not target.exists():
        return {}
    raw = _read_toml(target)
    people_section = raw.get("people", {})
    if not isinstance(people_section, dict):
        return {}

    out: dict[str, Person] = {}
    for slug, entry in people_section.items():
        if not isinstance(slug, str) or not isinstance(entry, dict):
            continue
        canonical = str(entry.get("canonical", "") or "").strip()
        if not canonical:
            # Skip entries without a display name — they would be
            # impossible to refer to and would just clutter the catalog.
            continue
        aliases_raw = entry.get("aliases", []) or []
        if not isinstance(aliases_raw, list):
            aliases_raw = []
        aliases = [str(a).strip() for a in aliases_raw if str(a).strip()]

        sessions_raw = entry.get("sessions", []) or []
        if not isinstance(sessions_raw, list):
            sessions_raw = []
        sessions = [str(s).strip() for s in sessions_raw if str(s).strip()]

        out[slug] = Person(
            slug=slug,
            canonical=canonical,
            aliases=aliases,
            voice_id=str(entry.get("voice_id", "") or "").strip(),
            sample_count=int(entry.get("sample_count", 0) or 0),
            first_seen=str(entry.get("first_seen", "") or "").strip(),
            sessions=sessions,
            role=str(entry.get("role", "") or "").strip(),
        )
    return out


# ----- Catalog writing -----


def save_people(people: dict[str, Person], path: Path | None = None) -> Path:
    """Atomically write the catalog to `path` (or the default location).

    Atomicity: writes to ``<path>.tmp`` then renames over the target,
    so a Ctrl+C in the middle never leaves a partially written file.

    Order: people are written sorted by ``sample_count`` descending
    (most-known first), with ties broken by ``canonical`` ascending.
    This keeps the file readable as it grows.
    """
    target = path or default_people_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = [
        "# ~/.config/jarvis/people.toml",
        "# Canonical catalog of people Jarvis recognizes across sessions.",
        "#",
        "# - canonical:    display name (used everywhere downstream).",
        "# - aliases:      alternate names you might type that resolve to canonical.",
        "# - voice_id:     reserved for future voice-print matching (PR 2b/2c).",
        "# - sample_count: how many sessions have contributed to this entry.",
        "# - first_seen:   ISO date this person first appeared.",
        "# - sessions:     IDs of sessions in which this person was identified.",
        "# - role:         free-form tag (engineering / product / family / ...).",
        "#",
        "# Edited interactively from `./jarvis-cli --label-speakers <id>`,",
        "# or by hand. The slug (the [people.<slug>] key) is the stable",
        "# identity — `canonical` can be edited freely without breaking",
        "# references.",
        "",
    ]

    ordered = sorted(
        people.values(),
        key=lambda p: (-int(p.sample_count or 0), p.canonical.lower()),
    )
    for p in ordered:
        lines.append(f"[people.{p.slug}]")
        lines.append(f"canonical    = {_toml_str(p.canonical)}")
        if p.aliases:
            inner = ", ".join(_toml_str(a) for a in p.aliases)
            lines.append(f"aliases      = [{inner}]")
        else:
            lines.append("aliases      = []")
        lines.append(f'voice_id     = {_toml_str(p.voice_id)}')
        lines.append(f"sample_count = {int(p.sample_count or 0)}")
        if p.first_seen:
            lines.append(f"first_seen   = {_toml_str(p.first_seen)}")
        if p.sessions:
            inner = ", ".join(_toml_str(s) for s in p.sessions)
            lines.append(f"sessions     = [{inner}]")
        else:
            lines.append("sessions     = []")
        if p.role:
            lines.append(f"role         = {_toml_str(p.role)}")
        lines.append("")  # blank line between entries

    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(target)
    return target


def _toml_str(s: str) -> str:
    """Render a Python string as a TOML basic string with escapes.

    We use basic strings (double-quoted) everywhere — they are the
    most portable and play well with editors. Escape ``"`` and ``\\``
    in the value. Control characters are escaped to ``\\u00xx``.
    """
    out: list[str] = ['"']
    for ch in s or "":
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ord(ch) < 0x20:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


# ----- Resolution -----


def resolve_canonical(name: str, people: dict[str, Person]) -> tuple[str, Person | None]:
    """Return ``(canonical_name, person_or_None)`` for the given input.

    - If `name` matches the canonical or an alias of any person in the
      catalog (case-insensitive), returns that person's canonical and
      the matching ``Person``.
    - If no match, returns ``(name, None)`` unchanged. Callers can then
      decide to add a new entry to the catalog or just use the name
      as-is.

    Designed to be cheap (a single pass over the catalog). For 100+
    people the cost is still negligible compared to a Whisper segment.
    """
    if not name:
        return ("", None)
    for person in people.values():
        if person.matches(name):
            return (person.canonical, person)
    return (name, None)


def _fold_for_search(s: str) -> str:
    """Lowercase + strip accents for tolerant search matching.

    Used by `search_people`. Distinct from `_norm_name` (which is for
    alias *equality* and keeps accents to preserve identity): in search
    we want "lucia" to match "Lucía" because the user typing on the CLI
    often skips diacritics. False positives are fine — search is just
    a ranking heuristic, the user always confirms with `pick`.
    """
    if not s:
        return ""
    nfkd = unicodedata.normalize("NFKD", s)
    ascii_only = nfkd.encode("ASCII", "ignore").decode("ASCII")
    return ascii_only.lower().strip()


def search_people(
    query: str,
    people: dict[str, Person],
    *,
    limit: int = 20,
) -> list[tuple[Person, str]]:
    """Substring search over the catalog with prefix-first ranking.

    Args:
        query: user-typed query (case + accent insensitive). An empty
            or whitespace-only query returns `[]`, leaving the caller
            free to fall back to `find_candidates`.
        people: catalog dict as returned by `load_people`.
        limit: max results to return. The TUI uses this to keep the
            results table single-screen.

    Returns:
        A list of ``(person, match_field)`` tuples where `match_field`
        explains why each entry matched — useful in the TUI to show
        "via alias 'Robert'" next to a row for canonical "Bob".
        Sorted by:
          1. Prefix matches on canonical (most predictable for the user).
          2. Prefix matches on any alias.
          3. Substring matches on canonical.
          4. Substring matches on aliases (or `slug`).
        Within each band: ``sample_count`` desc, then alphabetical.

    Designed to be cheap: O(n × m) over the catalog (n = entries,
    m = average names per entry). Without voice embeddings this is
    fine up to several thousand entries — well past any realistic
    personal catalog.
    """
    q = _fold_for_search(query)
    if not q or not people:
        return []

    BAND_PREFIX_CANONICAL = 0
    BAND_PREFIX_ALIAS = 1
    BAND_SUBSTR_CANONICAL = 2
    BAND_SUBSTR_ALIAS = 3

    scored: list[tuple[int, int, str, Person, str]] = []
    for person in people.values():
        canon_fold = _fold_for_search(person.canonical)
        match_field: str | None = None
        band: int | None = None

        if canon_fold.startswith(q):
            band, match_field = BAND_PREFIX_CANONICAL, person.canonical
        else:
            for alias in person.aliases:
                if _fold_for_search(alias).startswith(q):
                    band, match_field = BAND_PREFIX_ALIAS, f"alias '{alias}'"
                    break
            if band is None and q in canon_fold:
                band, match_field = BAND_SUBSTR_CANONICAL, person.canonical
            if band is None:
                for alias in person.aliases:
                    if q in _fold_for_search(alias):
                        band, match_field = BAND_SUBSTR_ALIAS, f"alias '{alias}'"
                        break
            # Slug is a last-resort signal — useful when the user pasted
            # a slug from `--list-people`, e.g. `search bob_2`.
            if band is None and q in _fold_for_search(person.slug):
                band, match_field = BAND_SUBSTR_ALIAS, f"slug '{person.slug}'"

        if band is None or match_field is None:
            continue
        scored.append((
            band,
            -int(person.sample_count or 0),
            person.canonical.lower(),
            person,
            match_field,
        ))

    scored.sort()
    return [(p, m) for (_, _, _, p, m) in scored[:max(0, limit)]]


def find_candidates(
    speaker_id: str,
    sample_text: str,
    people: dict[str, Person],
    top_n: int = 5,
) -> list[Person]:
    """Suggest catalog entries to assign to a freshly-detected SPEAKER_XX.

    V1 ranks by ``sample_count`` desc (your most-frequent contacts
    first), then alphabetical. This is the best heuristic without
    voice embeddings — once 2b/2c lands, this function will also
    accept an optional embedding parameter and prefer matches by
    cosine similarity.

    Args:
        speaker_id: the raw label being assigned (e.g. ``SPEAKER_01``).
            Not used today; reserved for future similarity ranking.
        sample_text: a representative transcript sample. Not used
            today; reserved for the eventual semantic-match path
            (e.g. someone introducing themselves: "Soy Bob, ...").
        people: the catalog as returned by ``load_people``.
        top_n: maximum number of suggestions to return.

    Returns:
        A list of Person (highest-priority first), at most `top_n`.
    """
    del speaker_id, sample_text  # reserved for future voice / semantic ranking
    if not people:
        return []
    ranked = sorted(
        people.values(),
        key=lambda p: (-int(p.sample_count or 0), p.canonical.lower()),
    )
    return ranked[:max(0, top_n)]


# ----- Mutators (used by --label-speakers when the user assigns a name) -----


def add_or_update_person(
    people: dict[str, Person],
    *,
    canonical: str,
    alias_used: str = "",
    session_id: str = "",
    role: str = "",
    voice_id: str = "",
) -> Person:
    """Insert a new person or refresh metadata on an existing one.

    Lookup strategy:
      1. If ``canonical`` matches an existing entry (canonical or
         alias, case-insensitive), reuse that entry.
      2. Otherwise, create a new entry with a fresh slug.

    On reuse: ``sample_count`` is incremented if ``session_id`` is new,
    ``session_id`` is added to ``sessions``, and ``alias_used`` is
    added to ``aliases`` if not already known. The ``canonical`` is
    NOT overwritten (rename-safe).

    On creation: the slug is derived from `canonical`, deduplicated
    against existing slugs, and ``first_seen`` defaults to today.

    Mutates `people` in place and returns the affected Person. The
    caller is responsible for calling `save_people()` to persist.
    """
    canonical = canonical.strip()
    if not canonical:
        raise ValueError("canonical name cannot be empty")

    existing = resolve_canonical(canonical, people)[1] or (
        resolve_canonical(alias_used, people)[1] if alias_used else None
    )

    if existing is not None:
        if alias_used and not existing.matches(alias_used):
            existing.aliases.append(alias_used.strip())
        if session_id and session_id not in existing.sessions:
            existing.sessions.append(session_id)
            existing.sample_count = int(existing.sample_count or 0) + 1
        if voice_id and not existing.voice_id:
            existing.voice_id = voice_id
        if role and not existing.role:
            existing.role = role
        return existing

    slug = unique_slug(slugify(canonical), set(people.keys()))
    aliases: list[str] = []
    if alias_used and alias_used.strip().lower() != canonical.lower():
        aliases.append(alias_used.strip())
    today = datetime.date.today().isoformat()
    person = Person(
        slug=slug,
        canonical=canonical,
        aliases=aliases,
        voice_id=voice_id,
        sample_count=1 if session_id else 0,
        first_seen=today,
        sessions=[session_id] if session_id else [],
        role=role,
    )
    people[slug] = person
    return person


def remove_person(people: dict[str, Person], slug: str) -> bool:
    """Drop the entry by slug. Returns True if something was removed."""
    return people.pop(slug, None) is not None
