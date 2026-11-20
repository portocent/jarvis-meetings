from jarvis.pipelines.topic_synthesis import drop_unknown_links

KNOWN = {"2026-09-23 PT IdP and architecture decisions", "Calen Tilling"}


def test_keeps_real_links_and_drops_invented_citations():
    text = (
        "On 2026-09-23 BFF was chosen ([[2026-09-23 PT IdP and architecture decisions]]). "
        "On 2027-04-12 it was reverted ([[2027-04-12 Finance Release Sync]]). "
        "Owner [[Calen Tilling]], see [[Weekly Catch-up Meeting|the weekly]] and "
        "[[Meetings/2026-11-26 Architecture Sync]]."
    )
    assert drop_unknown_links(text, KNOWN) == (
        "On 2026-09-23 BFF was chosen ([[2026-09-23 PT IdP and architecture decisions]]). "
        "On 2027-04-12 it was reverted. "
        "Owner [[Calen Tilling]], see the weekly and 2026-11-26 Architecture Sync."
    )


def test_path_and_heading_links_resolve_by_stem():
    text = "[[Topics/Calen Tilling#Role|Calen]]"
    assert drop_unknown_links(text, KNOWN) == text
