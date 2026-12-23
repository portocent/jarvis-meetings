# Obsidian export

## Obsidian export (`--export-obsidian`)

For users who already live in [Obsidian](https://obsidian.md/) and want
each meeting available as a properly-linked note in their vault.
Jarvis writes a self-contained markdown file per session, plus
auto-maintained per-person and per-day index notes that surface in
Obsidian's graph view.

The export is **strictly read-from-Jarvis, write-to-vault**: nothing
under `~/Jarvis_Logs` is ever modified, so you can run it as many
times as you want without risk.

### Usage

```bash
./jarvis-cli --export-obsidian <session_id>
./jarvis-cli --export-obsidian <session_id> --vault ~/scratch_vault   # one-off override
```

For the first export — or when you want to backfill the whole backlog
into a fresh vault — use the batch mode. It reuses the same flags
that `--list-sessions` uses for date scoping:

```bash
./jarvis-cli --export-obsidian-all                          # every session
./jarvis-cli --export-obsidian-all --since 2026-05-01       # date range
./jarvis-cli --export-obsidian-all --since 2026-05-01 --until 2026-05-21
./jarvis-cli --export-obsidian-all --limit 5                # only the 5 most recent
./jarvis-cli --export-obsidian-all --vault ~/scratch_vault  # write to a scratch vault
```

The batch driver walks the filesystem **once** to build the
cross-session people/daily index, so exporting 200 sessions costs
about the same as the first 5. Per-session failures are collected and
reported at the end (and exit code 3) without stopping the rest of the
run.

Configure the default vault path in `~/.config/jarvis/config.toml`:

```toml
[export.obsidian]
enabled           = true                # master switch (default: false)
vault_path        = "~/obsidian_vault"  # absolute or ~-prefixed
subfolder         = "Jarvis"            # parent under the vault root; "" → write at vault root
meetings_subdir   = "Meetings"          # one .md per session, all in here
people_subdir     = "People"            # one .md per canonical person from people.toml
daily_subdir      = "Daily"             # one .md per date (YYYY-MM-DD.md)
topics_subdir     = "Topics"            # set to "" to skip per-topic notes
transcript_mode   = "collapsed"         # "collapsed" | "full" | "summary_only" | "none"
auto_on_summarize = false               # see "Auto-export on summarize" below
```

The four `*_subdir` knobs let you reshape the vault layout to taste —
e.g. set `meetings_subdir = "Records/Meetings"` to nest them deeper,
or empty out `topics_subdir` to keep topics in the meeting frontmatter
only (no standalone topic nodes). `subfolder` wraps all of them; if
you set `subfolder = ""` the four directories land directly at the
vault root.

### Auto-export on summarize

Flip `auto_on_summarize = true` and every successful `--summarize`
(and `--re-summarize`) automatically writes the just-summarized
session into the vault before returning. The vault is exactly what
you'd get from running `--export-obsidian <id>` manually, so people
and daily notes refresh on each pass.

```toml
[export.obsidian]
enabled           = true
vault_path        = "~/obsidian_vault"
auto_on_summarize = true
```

Failures here NEVER fail the summarize — the summary is already on
disk and that's what matters. You'll see a single warning line if
something goes wrong, with the exact recovery command:

```
⚠️  Obsidian export failed for session_20260521_140028: <reason>
   Summary is saved. Retry with `./jarvis-cli --export-obsidian session_20260521_140028`.
```

### Layout produced

```
<vault>/Jarvis/
├── Meetings/
│   └── 2026-05-21 Benny catchup - order modifications.md
├── People/
│   └── Benny.md           ← refreshed automatically on every export
├── Topics/
│   └── AWS migration.md   ← refreshed automatically on every export
└── Daily/
    └── 2026-05-21.md      ← refreshed automatically on every export
```

The meeting note carries YAML frontmatter (date, duration,
participants, **topics**, source_app, session_id), a summary callout,
an inline `**Topics:**` line of wikilinks just under the summary, a
participants list with `[[wikilinks]]`, decisions, action items in
[Obsidian Tasks](https://publish.obsidian.md/tasks/) syntax,
bookmarks with `^bkN` block anchors (so you can deep-link a moment
from elsewhere in the vault: `[[2026-05-21 Benny catchup#^bk1]]`),
and the transcript embedded according to `transcript_mode` (folded
`> [!example]-` callout by default).

**Person names inside free-form text are auto-wikilinked.** Anywhere
a decision, action item, or bookmark mentions someone the catalog
knows — even if they weren't in *this* meeting — the exporter rewrites
the mention as `[[Canonical Name]]`. So "Add a comment to Benny" inside
an action item becomes `Add a comment to [[Benny]]`, and the same
text inside the daily note's "Your action items today" bucket links
too. Matching is case-insensitive, word-boundary-aware (no `Bob`
match inside `Benny`), and longest-match-wins (`Mary Ann Smith` links
as one node, not three). Mentions already inside `[[…]]` are left
alone, so re-running the export is idempotent.

### Daily stats — at-a-glance day review

Each `Daily/<YYYY-MM-DD>.md` carries a second managed block named
`stats` that aggregates every meeting of that day. The block is
refreshed atomically alongside the `meetings` list on every export:

```markdown
<!-- jarvis:managed:start:stats -->
## Stats

- **Total meeting time:** 01:35:22 (3 meetings)
- **Unique people:** 8 — [[Abdelkarim Ottmar]], [[Anton]], [[Benny]], ...
- **Decisions:** 10 made
- **Action items:** 26 total (3 assigned to you)
- **Top topics:** [[Topics/NetSuite Integration|NetSuite Integration]] (../3) · ...

### Talk time per person

_Cumulative talk time across the day's meetings — actual minutes spoken, not meeting attendance._

- [[Abdelkarim Ottmar]] — 00:53:37
- [[Benny]] — 00:41:44
- ...

### Your action items today

- Finalize the design portion for everything related to timestamps... — in [[2026-05-21 Benny catchup - order modifications]]
- ...
<!-- jarvis:managed:end:stats -->
```

The "Talk time per person" bucket is built by joining the per-session
diarization output (`speakers[*].talk_time_s` from `<session>.json`)
with the `<session>.speakers.toml` mapping, then canonicalizing each
label through `people.toml`. So if the same person appears under
different aliases ("Bob" in one session, "Benny" in another), their
talk time merges into a single bucket. Speakers without a `.toml`
label (raw `SPEAKER_03`) are silently skipped — naming them in a
daily review is noise. The recorder (`role = "self"`) is never
listed: you always talk the most, so including yourself would bury
everyone else's signal.

The "Your action items today" bucket lists every action whose
`assignee` resolves to `you` (case-insensitive) and links back to the
source meeting note so checking it off Obsidian-Tasks-style happens
there (the Daily block refreshes on every export, so checkbox state
in the Daily itself wouldn't survive). Person names mentioned inside
the task text are auto-wikilinked the same way as in the source
meeting note — "Add a comment to Benny" becomes
"Add a comment to [[Benny]]" here too.

### Topics — auto-extracted from each meeting

When you `--summarize` a session, the LLM extracts 3-5 short topic
labels (noun phrases like `AWS migration`, `Q3 roadmap`,
`Intake process`) and writes them into `<session>.topics.json`. The
exporter then:

1. Adds a `topics: [...]` array to the meeting note frontmatter.
2. Inserts a `**Topics:** [[Topics/AWS migration|AWS migration]] · ...`
   line just below the summary callout, where it's instantly scannable.
3. Upserts one `Topics/<Topic>.md` note per topic with a managed
   block listing **every** meeting that touched it across your
   whole backlog. The graph view ends up showing the actual threads
   of work — months of "AWS migration" meetings as a single node
   you can click to see all the touchpoints.

To keep topics stable across sessions (so "AWS migration" and
"Migration to AWS" don't fork into two separate nodes), the summarize
prompt is fed the list of existing topic note filenames from your
vault and instructed to re-use them verbatim when applicable. Topics
are kept in English on purpose so cross-language meetings about the
same theme converge to the same node.

Disable topic notes (but keep frontmatter + inline links) by setting
`topics_subdir = ""` in `[export.obsidian]`. Backfill existing
sessions by running `./jarvis-cli --re-summarize <session_id>`
(needed for any session summarized before this feature shipped).

### Managed sections — you can write freely around them

`People/<name>.md` and `Daily/<date>.md` use HTML comment markers to
mark the auto-generated regions:

```markdown
<!-- jarvis:managed:start:meetings -->
## Meetings

- [[2026-05-21 Benny catchup - order modifications]] — 11 min — 2026-05-21
- [[2026-05-19 Daily Ops working session]] — 58 min — 2026-05-19
<!-- jarvis:managed:end:meetings -->

<!-- Add your own notes below — Jarvis only refreshes content between the `jarvis:managed:*` markers above. -->

## My private notes about Benny
- Lives in Portugal
- Prefers async over calls
```

Jarvis only ever rewrites what is **between** those markers; anything
outside them is left byte-for-byte intact. Feel free to add headings,
embed images, drop pictures, journal — the next `--export-obsidian`
will refresh the meeting list without touching your context.

If you accidentally delete the markers, Jarvis re-appends a fresh
managed block at the end of the file on the next export (your prior
content is preserved).

### Cross-session person identity

Wikilinks use the **canonical** name from `~/.config/jarvis/people.toml`,
so if you labeled the same person as "Bob" in one session and
"Robert" in another, both meetings link to a single `[[Bob]]` node
in the graph. Run `./jarvis-cli --list-people` to inspect the catalog
and `--recompute-people` after a bulk relabel.

The recorder themselves (the `you` pseudo-speaker) is rendered as
bold **You** in the body and is intentionally NOT wikilinked or
written as a `People/You.md` — you are not a node in your own graph.

## Workstreams and cross-session questions

Cross-session questions go through the Obsidian vault, where every
meeting links to its Day, Project, Topics and Workstream.

A **workstream** is a recurring series of meetings with the same purpose
and core people (for example a weekly follow-up with one stakeholder vs.
the dev team's check-ins on the same project). It sits between Project and
Meeting:

- The source of truth is `metadata.workstream` in `<id>.json`.
- A meeting with the same title as an earlier one inherits its workstream.
- After `--summarize`, a meeting that still has none is filed into one of
  the existing hubs with one small LLM call (`[summarize] auto_workstream`).
  The call never creates hubs.
- Each workstream has a hub note in `Jarvis/Workstreams/<name>.md`. Write
  the header (Project, Purpose, Core people, Cadence) by hand; Jarvis keeps
  the `## Meetings` list below it up to date.

```bash
./tools/workstreams.py list                        # counts + meetings without one
./tools/workstreams.py set <id> "Ops Follow-up"    # assign by hand
./tools/workstreams.py reexport                    # refresh notes that already exist
```

New workstreams and topic merges are a human decision; in Claude Code the
`/organize-vault` skill proposes them and applies what you approve.
