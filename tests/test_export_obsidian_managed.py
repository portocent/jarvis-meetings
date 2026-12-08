"""Managed-section helper (`_replace_managed_section`).

These markers are how the exporter coexists with user edits: anything
between `<!-- jarvis:managed:start:X -->` and `<!-- jarvis:managed:end:X -->`
is owned by the exporter and overwritten on every run; everything
outside the markers is owned by the human and must be preserved.

Failure modes we test here:

1. Replacement does not touch surrounding text.
2. Re-running with the same body is byte-stable (no blank-line creep).
3. If the user nukes one or both markers, the next run RE-ADDS them
   at the end instead of crashing.
4. Multiple managed blocks (different names) coexist independently.
"""
from __future__ import annotations

from jarvis.export_obsidian import _managed_markers, _replace_managed_section

# ---------------------------------------------------------------------------
# Markers
# ---------------------------------------------------------------------------


def test_markers_are_distinct_per_name() -> None:
    """Different `name` arguments must produce different markers, so
    the `meetings` block in a daily note can't accidentally swallow
    the `stats` block."""
    meetings = _managed_markers("meetings")
    stats = _managed_markers("stats")
    assert meetings != stats
    assert meetings[0] != meetings[1]


def test_marker_format_stable() -> None:
    """The exact marker text is a public contract for any existing
    vault. Changing it would orphan prior managed blocks, so we lock
    the format with a test."""
    assert _managed_markers("topic") == (
        "<!-- jarvis:managed:start:topic -->",
        "<!-- jarvis:managed:end:topic -->",
    )


# ---------------------------------------------------------------------------
# Insertion path (markers missing)
# ---------------------------------------------------------------------------


class TestInsertWhenAbsent:
    def test_appends_to_empty_text(self) -> None:
        out = _replace_managed_section("", "x", "body")
        assert out == (
            "<!-- jarvis:managed:start:x -->\n"
            "body\n"
            "<!-- jarvis:managed:end:x -->\n"
        )

    def test_appends_with_blank_line_separator(self) -> None:
        """Trailing newline-less text gets a `\\n\\n` separator so the
        marker doesn't glue to the previous paragraph."""
        out = _replace_managed_section("hello", "x", "body")
        assert out.startswith("hello\n\n<!-- jarvis:managed:start:x -->")
        assert out.endswith("<!-- jarvis:managed:end:x -->\n")

    def test_appends_with_single_newline_when_text_ends_in_newline(self) -> None:
        """Text already terminating in `\\n` gets one additional
        newline (yielding exactly ONE blank line between content and
        the marker — Markdown-idiomatic). This is also what avoids
        endless blank-line growth on repeated appends."""
        out = _replace_managed_section("hello\n", "x", "body")
        # Exactly one blank line between "hello" and the marker.
        assert "hello\n\n<!-- jarvis:managed:start:x -->" in out
        # …and NOT two blank lines (would indicate growth bug).
        assert "hello\n\n\n<!-- jarvis:managed:start:x -->" not in out


# ---------------------------------------------------------------------------
# Replacement path
# ---------------------------------------------------------------------------


class TestReplaceExisting:
    def test_replaces_block_body_only(self) -> None:
        original = (
            "# Title\n\n"
            "User-edited prose.\n\n"
            "<!-- jarvis:managed:start:m -->\n"
            "old body\n"
            "<!-- jarvis:managed:end:m -->\n\n"
            "More user prose below.\n"
        )
        out = _replace_managed_section(original, "m", "new body")
        assert "old body" not in out
        assert "new body" in out
        # Crucially: the prose before and after MUST survive.
        assert "User-edited prose." in out
        assert "More user prose below." in out

    def test_idempotent_byte_equal(self) -> None:
        """Two consecutive replacements with the same body must yield
        byte-identical text. This is the property that lets us safely
        run `export-obsidian-all` on a cron."""
        original = (
            "<!-- jarvis:managed:start:m -->\n"
            "body\n"
            "<!-- jarvis:managed:end:m -->\n"
        )
        out1 = _replace_managed_section(original, "m", "body")
        out2 = _replace_managed_section(out1, "m", "body")
        assert out1 == out2

    def test_normalizes_inner_whitespace(self) -> None:
        """Body whitespace at the edges should be stripped so we get
        exactly one newline between marker and content. Otherwise
        re-runs would oscillate body padding."""
        out = _replace_managed_section("", "m", "\n\n  body  \n\n")
        assert out == (
            "<!-- jarvis:managed:start:m -->\n"
            "body\n"
            "<!-- jarvis:managed:end:m -->\n"
        )


# ---------------------------------------------------------------------------
# Recovery path (corruption)
# ---------------------------------------------------------------------------


class TestRecoveryFromCorruption:
    """User accidentally deletes a marker by hand — the next export
    must re-add a fresh managed block instead of refusing to write."""

    def test_missing_end_marker(self) -> None:
        broken = (
            "Prose.\n"
            "<!-- jarvis:managed:start:m -->\n"
            "orphan body\n"
        )
        out = _replace_managed_section(broken, "m", "fresh")
        # The orphan body and missing-end-marker chunk is preserved
        # verbatim (we don't try to repair partial blocks — too
        # ambiguous); we just APPEND a fresh, complete block.
        assert "orphan body" in out
        assert out.count("<!-- jarvis:managed:start:m -->") == 2
        assert out.count("<!-- jarvis:managed:end:m -->") == 1
        assert out.rstrip().endswith("<!-- jarvis:managed:end:m -->")

    def test_missing_start_marker(self) -> None:
        broken = (
            "Prose.\n"
            "orphan body\n"
            "<!-- jarvis:managed:end:m -->\n"
        )
        out = _replace_managed_section(broken, "m", "fresh")
        assert "orphan body" in out
        # New start+end appended.
        assert "fresh" in out
        assert out.count("<!-- jarvis:managed:start:m -->") == 1
        assert out.count("<!-- jarvis:managed:end:m -->") == 2

    def test_markers_in_wrong_order(self) -> None:
        """End BEFORE start — treat like missing markers and append fresh."""
        broken = (
            "<!-- jarvis:managed:end:m -->\n"
            "x\n"
            "<!-- jarvis:managed:start:m -->\n"
        )
        out = _replace_managed_section(broken, "m", "fresh")
        assert "fresh" in out
        # Original (broken) content must NOT be inside any managed block;
        # we never delete user data we can't unambiguously identify.
        assert "x\n" in out


# ---------------------------------------------------------------------------
# Multiple coexisting blocks
# ---------------------------------------------------------------------------


def test_two_managed_blocks_are_independent() -> None:
    """A file can contain `meetings` and `stats` blocks — replacing
    one must not disturb the other. This is how daily notes work."""
    text = (
        "<!-- jarvis:managed:start:meetings -->\n"
        "old meetings\n"
        "<!-- jarvis:managed:end:meetings -->\n\n"
        "<!-- jarvis:managed:start:stats -->\n"
        "old stats\n"
        "<!-- jarvis:managed:end:stats -->\n"
    )
    out = _replace_managed_section(text, "meetings", "new meetings")
    assert "new meetings" in out
    # Stats block is untouched.
    assert "old stats" in out
    # And vice versa.
    out2 = _replace_managed_section(out, "stats", "new stats")
    assert "new meetings" in out2
    assert "new stats" in out2
    assert "old meetings" not in out2
    assert "old stats" not in out2


# ---------------------------------------------------------------------------
# Checkbox preservation across re-exports (`_preserve_checked_states`)
# ---------------------------------------------------------------------------

from jarvis.export_obsidian import _preserve_checked_states  # noqa: E402


def test_preserve_keeps_tasks_plugin_done_date() -> None:
    """Obsidian Tasks appends `✅ date` on check; the re-export (without it)
    must stay checked and keep the date, not reopen the task."""
    existing = "- [x] Ship it — owner: **You** ✅ 2026-11-24\n"
    new = "- [ ] Ship it — owner: **You**\n- [ ] Other\n"
    assert _preserve_checked_states(new, existing) == (
        "- [x] Ship it — owner: **You** ✅ 2026-11-24\n- [ ] Other\n"
    )


def test_preserve_keeps_cancelled_and_indented() -> None:
    existing = "- [-] Drop it ❌ 2026-11-20\n  - [x] Sub step\n"
    new = "- [ ] Drop it\n  - [ ] Sub step\n"
    assert _preserve_checked_states(new, existing) == (
        "- [-] Drop it ❌ 2026-11-20\n  - [x] Sub step\n"
    )


def test_preserve_plain_check_and_untouched_open() -> None:
    existing = "- [X] Done thing\n- [ ] Still open\n"
    new = "- [ ] Done thing\n- [ ] Still open\n"
    assert _preserve_checked_states(new, existing) == (
        "- [x] Done thing\n- [ ] Still open\n"
    )
