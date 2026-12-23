"""Guard: no private data in the repo files (and, on request, in its history).

The word lists live outside the repo: the people catalog, the workstream hub
names and `private-denylist.txt` next to the catalog. A failure names the
files, never the word. Where neither list exists (the public CI) the tests
skip; with JARVIS_PRIVATE_SCAN=required they fail instead.

Denylist lines: `word` is matched as a whole word in any case. `!word`
moves the word to a case-sensitive list (with the catalog's capitals), for
a name part that is also an ordinary word in lowercase. `-word` drops it
from the single-word checks altogether (a word that is ordinary even with a
capital, like "Field"); the person's other name
words and slug still catch them.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def merge_lists(words: set[str], deny_lines: list[str]) -> tuple[set[str], set[str]]:
    """(nocase, exact) from the catalog and hub words plus the denylist lines."""
    lines = [s.strip() for s in deny_lines]
    lines = [s for s in lines if s and not s.startswith("#")]
    words = words | {s for s in lines if s[0] not in "!-"}
    marked = {s[1:].strip().lower() for s in lines if s[0] in "!-"} - {""}
    by_lower = {w.lower(): w for w in words}
    exact = {by_lower.get(s[1:].strip().lower(), s[1:].strip()) for s in lines if s[0] == "!"}
    nocase = {w for w in words if w.lower() not in marked}
    return nocase - {""}, exact - {""}


def _denylist_path() -> Path:
    from jarvis.people import default_people_path

    return default_people_path().parent / "private-denylist.txt"


def _hub_names() -> set[str]:
    from jarvis.obsidian.paths import resolve_paths
    from jarvis.pipelines.workstream import workstream_catalog
    from jarvis.remote.tasks import load_cfg

    d = resolve_paths(load_cfg()).workstreams_dir
    if str(d) in {"", "."}:  # not configured: reading it would read the repo root
        return set()
    return set(workstream_catalog(d))


def build_lists() -> tuple[set[str], set[str]] | None:
    """The two word lists, or None when neither private source exists."""
    from jarvis.people import default_people_path, load_people

    catalog, deny = default_people_path(), _denylist_path()
    if not catalog.exists() and not deny.exists():
        return None
    words: set[str] = set()
    for p in load_people(catalog).values() if catalog.exists() else []:
        words |= {w for n in p.names() for w in n.split() if len(w) >= 3}
        words.add(p.slug)
    words |= _hub_names()
    lines = deny.read_text(encoding="utf-8").splitlines() if deny.exists() else []
    return merge_lists(words, lines)


def _lists_or_skip() -> tuple[set[str], set[str]]:
    lists = build_lists()
    if lists is None:
        if os.environ.get("JARVIS_PRIVATE_SCAN") == "required":
            pytest.fail("private lists not found (people catalog, private-denylist.txt)", pytrace=False)
        pytest.skip("no private lists on this machine")
    return lists


def _grep_args(tmp: str, name: str, words: set[str]) -> list[str]:
    f = Path(tmp) / f"{name}.txt"
    f.write_text("\n".join(sorted(words)) + "\n", encoding="utf-8")
    return ["-I", "-w", "-F", *(["-i"] if name == "nocase" else []), "-f", str(f)]


def scan_tree(root: Path, nocase: set[str], exact: set[str]) -> set[str]:
    """Tracked files under `root` (a git checkout) that hold a listed word."""
    found: set[str] = set()
    with tempfile.TemporaryDirectory() as tmp:
        for name, words in (("nocase", nocase), ("exact", exact)):
            if not words:
                continue
            r = subprocess.run(
                ["git", "grep", "-l", *_grep_args(tmp, name, words)],
                cwd=root, capture_output=True, text=True,
            )
            if r.returncode not in (0, 1):  # 1 = nothing found
                raise RuntimeError(f"git grep failed: {r.stderr.strip()}")
            found |= set(r.stdout.splitlines())
    return found


def count_history(root: Path, nocase: set[str], exact: set[str]) -> tuple[int, int]:
    """Matching lines in every commit's content and message (not its headers)."""
    log = subprocess.run(
        ["git", "log", "--all", "-p", "--format=%B"], cwd=root, capture_output=True, check=True,
    ).stdout
    counts = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, words in (("nocase", nocase), ("exact", exact)):
            if not words:
                counts.append(0)
                continue
            r = subprocess.run(["grep", "-c", *_grep_args(tmp, name, words)], input=log, capture_output=True)
            if r.returncode not in (0, 1):
                raise RuntimeError(f"grep failed: {r.stderr.decode(errors='replace').strip()}")
            counts.append(int(r.stdout or 0))
    return counts[0], counts[1]


def _report(files: set[str]) -> str:
    return "private data in: " + ", ".join(sorted(files))


def test_tree_clean():
    nocase, exact = _lists_or_skip()
    files = scan_tree(ROOT, nocase, exact)
    if files:
        pytest.fail(_report(files), pytrace=False)


@pytest.mark.skipif(
    os.environ.get("JARVIS_PRIVATE_SCAN_HISTORY") != "1",
    reason="set JARVIS_PRIVATE_SCAN_HISTORY=1 to scan every commit",
)
def test_history_clean():
    nocase, exact = _lists_or_skip()
    a, b = count_history(ROOT, nocase, exact)
    if a or b:
        pytest.fail(f"private data in the history: {a} + {b} lines", pytrace=False)


def test_merge_lists_marks():
    nocase, exact = merge_lists(
        {"Mira", "Holt", "Rowan", "Field", "rowan_field"},
        ["# comment", "", "acme", "!mira", "-Field", "!XYZ", "!"],
    )
    assert nocase == {"Holt", "Rowan", "rowan_field", "acme"}
    assert exact == {"Mira", "XYZ"}  # the catalog's capitals; as written otherwise


def test_scan_reports_files_not_words(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "a.md").write_text("met zorblax today\n")
    (tmp_path / "b.md").write_text("Quuxa said hi\n")
    (tmp_path / "c.md").write_text("quuxa is a plain word here, zorblaxes too\n")
    (tmp_path / "d.md").write_text("nothing here\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)

    files = scan_tree(tmp_path, nocase={"Zorblax"}, exact={"Quuxa"})

    assert files == {"a.md", "b.md"}  # any case for the first list; only "Quuxa" for the second
    msg = _report(files)
    assert "a.md" in msg and "b.md" in msg
    assert "zorblax" not in msg.lower() and "quuxa" not in msg.lower()
