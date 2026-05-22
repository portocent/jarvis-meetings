"""Auto-wikilinking inside free-form text (`_wikilink_names_in_text`).

This is the function that turns "Add a comment to Benny" into
"Add a comment to [[Benny]]" inside action items, decisions, and
bookmarks. It's the highest-impact knowledge-graph contribution of
the exporter, so we cover its three trickiest properties:

1. **Word-boundary matching** — names must not match inside larger
   words (no "Bob" hit inside "Benny").
2. **Longest-match-wins** — "Mary Ann Smith" must link as one node,
   not three.
3. **Idempotence** — re-running on already-linked text must be a
   no-op; we never produce `[[[[Benny]]]]`.
"""
from __future__ import annotations

import pytest

from jarvis.export_obsidian import (
    Participant,
    _extended_name_lookup,
    _wikilink_names_in_text,
)
from jarvis.people import Person


@pytest.fixture
def lookup() -> dict[str, Participant]:
    """Compact lookup with overlapping names to stress longest-match.

    Includes:
      - "Benny" (single token) + alias "Bob" — tests word boundary
      - "Mary Ann Smith" (3 tokens) + alias "Mary Ann" — tests longest
      - "Calen Tilling" + alias "Calen" — also tests longest
    """
    catalog = {
        "benny": Person(slug="benny", canonical="Benny", aliases=["Bob"]),
        "mary": Person(
            slug="mary",
            canonical="Mary Ann Smith",
            aliases=["Mary Ann"],
        ),
        "calen": Person(slug="calen", canonical="Calen Tilling", aliases=["Calen"]),
    }
    # No participants — pure catalog. Tests the "mentioned but not
    # in this meeting" case the user originally reported with Benny.
    return _extended_name_lookup([], catalog)


# ---------------------------------------------------------------------------
# Basic substitution
# ---------------------------------------------------------------------------


class TestBasicSubstitution:
    def test_links_known_name(self, lookup) -> None:
        out = _wikilink_names_in_text("Add a comment to Benny", lookup)
        assert out == "Add a comment to [[Benny]]"

    def test_links_via_alias(self, lookup) -> None:
        """An alias on a Person record (e.g. "Bob") resolves to the
        canonical wikilink target ("Benny")."""
        out = _wikilink_names_in_text("Ping Bob about the doc", lookup)
        assert "[[Benny]]" in out
        # We use the alias name verbatim — Obsidian then redirects
        # via the wikilink alias syntax. Either "Bob" or "Benny" as
        # the display is acceptable as long as it links to Benny.
        # Current implementation preserves the matched substring's
        # display via `[[Benny]]` (no alias display); just assert
        # the underlying link target is the canonical.
        assert "Bob about" not in out  # unlinked literal would remain

    def test_case_insensitive_match_keeps_link_target(self, lookup) -> None:
        out = _wikilink_names_in_text("note: benny is offline", lookup)
        assert "[[Benny]]" in out

    def test_unknown_name_stays_unchanged(self, lookup) -> None:
        out = _wikilink_names_in_text("Carol asked about it", lookup)
        # Nothing changes — we don't make up wikilinks for unknowns.
        assert out == "Carol asked about it"


# ---------------------------------------------------------------------------
# Word boundary
# ---------------------------------------------------------------------------


class TestWordBoundary:
    def test_does_not_match_inside_larger_word(self, lookup) -> None:
        """The classic Bob/Benny trap: "Bob" should not match inside
        "Benny" because there's no word boundary between the B's."""
        # "Benny" itself IS a valid name and should link.
        out = _wikilink_names_in_text("Benny joined", lookup)
        assert "[[Benny]]" in out
        # But the substring "Bob" hiding inside another word that
        # *isn't* a registered name should NOT.
        out2 = _wikilink_names_in_text("Lobbybob is weird", lookup)
        assert out2 == "Lobbybob is weird"
        # And "Bobster" (no boundary after Bob) also stays as-is.
        out3 = _wikilink_names_in_text("Bobster the cat", lookup)
        assert out3 == "Bobster the cat"

    def test_matches_when_followed_by_punctuation(self, lookup) -> None:
        out = _wikilink_names_in_text(
            "Benny, please review. Also Bob; or Benny!", lookup
        )
        # All three references should be linked.
        assert out.count("[[Benny]]") == 3

    def test_matches_at_start_and_end(self, lookup) -> None:
        out = _wikilink_names_in_text("Benny", lookup)
        assert out == "[[Benny]]"
        out2 = _wikilink_names_in_text("ping Benny", lookup)
        assert out2.endswith("[[Benny]]")


# ---------------------------------------------------------------------------
# Longest-match-wins
# ---------------------------------------------------------------------------


class TestLongestMatch:
    def test_three_token_name_links_as_single_unit(self, lookup) -> None:
        """`Mary Ann Smith` is a single Person node — the function
        must NOT split it into separate `Mary`/`Ann`/`Smith` links."""
        out = _wikilink_names_in_text("Talk with Mary Ann Smith soon", lookup)
        assert "[[Mary Ann Smith]]" in out
        # Exactly one wikilink — no sub-tokens leak out as their own
        # links (`[[Mary]]`, `[[Mary Ann]]` etc.).
        assert out.count("[[") == 1
        assert "[[Mary]]" not in out
        assert "[[Mary Ann]]" not in out

    def test_two_token_alias_links_when_full_canonical_absent(self, lookup) -> None:
        """If the text has "Mary Ann" but not the full "Mary Ann Smith",
        the 2-token alias still wins over the 1-token "Mary"."""
        out = _wikilink_names_in_text("Mary Ann is on PTO", lookup)
        # Resolves to the canonical Mary Ann Smith node.
        assert "[[Mary Ann Smith]]" in out

    def test_colin_links_to_colin_tapping(self, lookup) -> None:
        out = _wikilink_names_in_text("Defer to Calen on this", lookup)
        # "Calen" alias → canonical "Calen Tilling".
        assert "[[Calen Tilling]]" in out


# ---------------------------------------------------------------------------
# Idempotence + existing wikilinks
# ---------------------------------------------------------------------------


class TestExistingWikilinks:
    def test_skips_inside_wikilink(self, lookup) -> None:
        """A name already inside `[[…]]` must NOT be linked again."""
        out = _wikilink_names_in_text("Ping [[Benny]] today", lookup)
        # Exactly one occurrence — no `[[[[Benny]]]]`.
        assert out.count("[[Benny]]") == 1
        assert "[[[[" not in out
        assert "]]]]" not in out

    def test_idempotent_byte_equal(self, lookup) -> None:
        text = "Ping Benny and Calen then call Mary Ann Smith"
        once = _wikilink_names_in_text(text, lookup)
        twice = _wikilink_names_in_text(once, lookup)
        assert once == twice

    def test_handles_adjacent_wikilinks(self, lookup) -> None:
        """`[[A]][[B]]` should not collapse into one giant match in
        the guard regex — both blocks must be skipped independently."""
        text = "[[Benny]][[Calen Tilling]] are paired"
        out = _wikilink_names_in_text(text, lookup)
        # Untouched — no inner re-linking.
        assert out == "[[Benny]][[Calen Tilling]] are paired"

    def test_links_outside_existing_link_in_same_sentence(self, lookup) -> None:
        """Half-linked sentence: existing link stays, unlinked names
        elsewhere get newly linked."""
        text = "[[Benny]] will help Calen tomorrow"
        out = _wikilink_names_in_text(text, lookup)
        assert out == "[[Benny]] will help [[Calen Tilling]] tomorrow"


# ---------------------------------------------------------------------------
# "You" handling
# ---------------------------------------------------------------------------


class TestYouHandling:
    def test_you_renders_bold_not_wikilink(self) -> None:
        """The recorder ("You") is rendered as `**You**`, never as a
        wikilink. This matches the rest of the exporter's convention
        (no `[[You]]` note in the vault)."""
        catalog = {"benny": Person(slug="benny", canonical="Benny", aliases=[])}
        self_p = Participant(display_name="You", is_self=True)
        lk = _extended_name_lookup([self_p], catalog)
        out = _wikilink_names_in_text("You will follow up with Benny", lk)
        assert "**You**" in out
        assert "[[You]]" not in out
        assert "[[Benny]]" in out

    def test_lowercase_you_also_bolded(self) -> None:
        """Free-form text often has lowercase "you" — same rule:
        bold, never link."""
        lk = _extended_name_lookup(
            [Participant(display_name="You", is_self=True)], {}
        )
        out = _wikilink_names_in_text("Did you check it?", lk)
        assert "**You**" in out or "**you**" in out
        assert "[[You]]" not in out


# ---------------------------------------------------------------------------
# Degenerate inputs
# ---------------------------------------------------------------------------


class TestDegenerateInputs:
    def test_empty_text_returns_empty(self, lookup) -> None:
        assert _wikilink_names_in_text("", lookup) == ""

    def test_none_lookup_is_noop(self) -> None:
        # `lookup={}` is a valid empty-catalog case (e.g. brand new
        # vault with no people.toml entries yet).
        assert _wikilink_names_in_text("hello Benny", {}) == "hello Benny"

    def test_lookup_with_only_blank_keys_is_noop(self) -> None:
        """A pathological lookup that only has empty-string keys
        (shouldn't happen but be defensive) must not produce
        garbage regex matches."""
        lookup = {"": Participant(display_name="ghost")}
        assert _wikilink_names_in_text("Benny", lookup) == "Benny"
