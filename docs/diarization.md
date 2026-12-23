# Speaker diarization and quality metrics

## Speaker diarization (`pyannote-audio`)

By default, the `others` side is attributed generically. If you want to
distinguish who said what (María vs Carlos vs …), enable the `pyannote`
backend. The info is added after the session over the `*.others.wav` WAV,
so it doesn't affect live transcription.

### Setup (one-time)

1. **Accept the terms of use** on Hugging Face. There are 2 gated repos
   (free, they only ask for your name for usage tracking):
   - <https://huggingface.co/pyannote/speaker-diarization-community-1>
   - <https://huggingface.co/pyannote/embedding> (voice fingerprints)

   Another pipeline in `diar_model`, such as `speaker-diarization-3.1`, also
   needs its own terms and those of `pyannote/segmentation-3.0`.

2. **Generate an access token** at
   <https://huggingface.co/settings/tokens> (the *read* role is enough).

3. **Export the token** in your shell:

   ```bash
   echo 'export HF_TOKEN=hf_xxxxxxxxxxxxx' >> ~/.zshrc   # or ~/.bashrc
   source ~/.zshrc
   ```

   If you prefer a different variable, change it in the config:
   `diarize.pyannote.hf_token_env = "MY_HF_TOKEN"`.

> **Note**: `pyannote.audio` ships installed in `.venv` via
> `./scripts/setup.sh` (it's part of `requirements/base.lock`). No manual
> `pip install` needed.

### Enable per session

**Normal case (you don't know how many speakers there'll be until the end):**

```bash
# Auto-detect, no need to configure the count at all.
./jarvis-cli --diarize pyannote
```

**To bound the range if you have some hint** (improves accuracy without
pinning):

```bash
# You know the team is at most 8 people (but not how many show up today).
# This is the best lever when you don't want to pin the number.
./jarvis-cli --diarize pyannote --max-speakers 8

# You know there are at least 2 (you + client, but more might join).
./jarvis-cli --diarize pyannote --min-speakers 2

# Full band.
./jarvis-cli --diarize pyannote --min-speakers 2 --max-speakers 5
```

**Only when you know for sure** (1:1 daily, recurring standup):

> The hint applies to the `others.wav` only — your own voice is auto-counted
> as 1 on the mic side. So `--num-speakers N` means "N other people in the
> meeting" (not counting you). The same flags work with both backends.

```bash
# 1:1 with a client → 1 other voice on 'others'.
./jarvis-cli --diarize pyannote --num-speakers 1

# Standup with 4 attendees besides you.
./jarvis-cli --diarize pyannote --num-speakers 4

# Same hints work on the WhisperX backend.
./jarvis-cli --diarize whisperx --num-speakers 4
```

Or leave it as a default in the config (same thing: if you leave it all
blank, auto-detect):

```toml
[diarize]
backend = "pyannote"

[diarize.pyannote]
# device = "auto"        # auto | cuda | cpu | mps
# num_speakers = 4       # ONLY if you know for sure
# min_speakers = 2       # lower bound (no ceiling)
# max_speakers = 8       # upper bound (no floor) — the most useful one
```

> **Rule of thumb**: if you have to think for more than 2 seconds about
> which number to put, **don't put any and leave auto-detect**. It's what
> pyannote is optimized to do, and the cost of getting it wrong manually
> (forcing 2 when there were 3, or forcing 5 when there were 2) is bigger
> than the cost of auto-detect.

### Assign real names (`<session>.speakers.toml`)

#### Your own speaker: `[speakers] me`

The mic always records under the internal role `"you"` (it is never a
SPEAKER_XX, so it never appears in the labeling TUI). To have your turns
rendered with your name in MD/TXT/SRT, summaries and Obsidian exports:

```toml
[speakers]
me = "Mateo"
```

or pass `--me Mateo` for a single run. A per-session `you = "Someone"`
key in `<id>.speakers.toml` wins over both (hand-editable, preserved by
`--label-speakers`). The JSON keeps the raw role; this is a render-time
rename only. After changing it, run `--re-finalize <id>` (and
`--re-summarize <id>`) to refresh old sessions.

Precedence: `you=` in speakers.toml > `--me` CLI > `[speakers] me` > raw `"you"`.

When a session ends with `pyannote` or `whisperx`, Jarvis creates a
template inside the session folder:

```
~/Jarvis_Logs/sessions/session_20260517_160000/session_20260517_160000.speakers.toml
```

with the detected speakers:

```toml
[speakers]
SPEAKER_00 = ""  # 47 segments, 12.3 min spoken
SPEAKER_01 = ""  # 22 segments, 5.8 min spoken
```

#### Option A: edit by hand (quick if you recognize the voices from the text)

Edit the values with the real names and regenerate the derived outputs
(it does not re-transcribe or re-diarize, it just rewrites MD/TXT/SRT
with the names):

```bash
./jarvis-cli --re-finalize session_20260517_160000
```

#### Option B: interactive TUI with audio (`--label-speakers`)

If the meeting had a lot of speakers or you're not sure who is who just
from reading, open the interactive tool:

```bash
./jarvis-cli --label-speakers session_20260517_160000
```

It shows a table with the detected SPEAKER_XX entries (stats: segs, talk
time, sample text). Speakers that are already assigned are marked with
`✓` on a green row; pending ones with a gray `·`. The title includes a
progress counter (`3/8 named`) so you can see progress at a glance.

You select one by its number and enter the detail view: top-10 fragments
by duration (the longest are usually clean monologues, ideal for voice
ID). You play each fragment with `<N>` (`ffplay` over the master WAV,
no temp files); **Enter during playback cuts it** so you don't have to
listen to the whole fragment if you already identified the voice. When
you're sure, type `name Juan` to save it in the toml.

Below the fragments table the TUI also renders a **Catalog suggestions**
block with the top entries from `~/.config/jarvis/people.toml` (ranked
by `sample_count`). If the person you want is in the top-5 you can just
`pick <N>` instead of typing the name. When the catalog grows past
five — typing `search lu` filters it to entries matching "lu" on
canonical, aliases, or slug (accent-insensitive, prefix matches first).
The number column then indexes into the filtered list, so `pick 1`
assigns the top match. Bare `search` (no args) resets to the default
top-5 view.

```
📂 session_20260519_093222  (29:22, lang=en, 3/8 named)
┏━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━┳━━━━━━━┳────────────┳──────────────┓
┃ N ┃ Speaker         ┃  Talk ┃ Segs ┃ Words ┃ Status     ┃ Sample text  ┃
┡━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━╇━━━━━━━╇────────────╇──────────────┩
│ ✓ │ SPEAKER_02      │ 06:43 │  114 │  1067 │ → Juan     │ I thought... │
│ · │ SPEAKER_01      │ 05:39 │   69 │   793 │ —          │ hi guys...   │
│ ✓ │ SPEAKER_06      │ 02:22 │   27 │   308 │ → María    │ Okay, so...  │
└───┴─────────────────┴───────┴──────┴───────┴────────────┴──────────────┘

> 2

🎤 SPEAKER_01  (69 segs, 05:39 talk, 793 words)
   WAV: session_20260519_093222.others.wav

  ┌───┬─────────────────┬──────┬─────────────────────────────────┐
  │ N │ Time            │  Dur │ Text                            │
  ├───┼─────────────────┼──────┼─────────────────────────────────┤
  │ 1 │ 17:04 → 17:25   │ 21.6s│ do whatever she wants to the…   │
  │ 2 │ 18:26 → 18:46   │ 19.2s│ ordering part the the only thing│
  │ … │                 │      │                                 │
  └───┴─────────────────┴──────┴─────────────────────────────────┘

Commands: <N> play · name <X> assign · clear · back · ? help
> 1
▶ 17:04 → 17:25  "do whatever she wants to the board..."
  (Enter to stop)

> name Fabian
✓ SPEAKER_01 → "Fabian" saved.
```

Every `name` is saved instantly to the `.speakers.toml` (you never lose
work if you're interrupted with Ctrl+C). On exit it offers to run
`--re-finalize` automatically to apply the mapping.

**Requirements**: `ffplay` (ships with `ffmpeg`, already a transitive dep
of the project) and a terminal with input support (doesn't work over
`ssh` without a TTY, or if you redirect to a pipe). The TUI forces
cooked mode on the terminal and restores the state on exit, so it's
robust against libraries (sounddevice, torch) that leave stdin in raw
mode.

#### Source of truth

The main `.json` keeps the raw IDs (`SPEAKER_00`) as the source of truth,
in case you want to redo the mapping later. The `.toml` is editable as
many times as you want: every `--re-finalize` applies it.

> **Automatic voice fingerprinting** (cross-session mapping without
> re-labeling every session) is planned for a later phase. For now, with
> each new face you edit the toml once (or use the TUI) and you're done.

### Correct single lines (`<session>.edits.json`)

A name fixes a whole speaker. For one line said by someone else, with a
wrong word, or that is noise (a TV, a side talk), use the panel: the
session's page, **Corregir líneas**. Each line can get another speaker,
a corrected text, or be hidden; **Deshacer** brings the original back.

The corrections go to `<id>.edits.json`, keyed by the line's index and
start time; the JSON stays as transcribed. They apply when the transcript
is regenerated with the names (the summary job, `--re-finalize`), so the
MD/TXT/SRT, the summary and the Obsidian note follow after **Aplicar**.
Re-transcribing sets the file aside (`.bak-<time>`) with the names,
because the lines change. Voice prints still learn from the speaker
groups, not from corrected lines.

### Meeting titles (`--set-title`, optional end-of-session prompt)

Sessions are stored under their technical ID (`session_YYYYMMDD_HHMMSS`),
but Jarvis also tracks a human-readable `meeting_title` field that
flows into the MD header (`# <title>`), the Obsidian note name and the
workstream inheritance (same title → same workstream). There
are three ways to set it:

1. **At session start** with `--title`:

   ```bash
   ./jarvis-cli --diarize whisperx --title "Sprint Retro Q3"
   ```

2. **After the recording finishes**, with `--set-title` (the most
   convenient flow for meetings that start fast and you only know the
   real topic afterwards):

   ```bash
   # Set or update
   ./jarvis-cli --set-title session_20260520_100531 --title "Sprint Retro Q3"

   # Clear (back to "Meeting" in the MD)
   ./jarvis-cli --set-title session_20260520_100531 --title ""

   # Interactive: prompts on stdin if --title is omitted (only on a TTY)
   ./jarvis-cli --set-title session_20260520_100531
   ```

   This edits `metadata.meeting_title` in the JSON and re-runs
   `--re-finalize` internally so MD/TXT/SRT get rewritten with the new
   title.

3. **An end-of-session prompt** that asks for the title right before
   Jarvis writes the outputs. It's **opt-in**:

   ```toml
   # ~/.config/jarvis/config.toml
   [ui]
   prompt_title_at_close = true
   ```

   When enabled, after the session ends and diarization finishes you'll
   see:

   ```
   📝 What was this meeting about? (Enter to skip)
      Title: _
   ```

   The prompt is **skipped silently** when:
   - you already passed `--title "..."` on the recording command (CLI wins);
   - stdin is not a TTY (cron / hotkey launchers / piped runs);
   - you hit Enter without typing anything (treated as "skip").

   Whatever you type is stored as `metadata.meeting_title` **before**
   `finalize()`, so the title appears in the very first MD/JSON written —
   no follow-up `--re-finalize` needed, and the auto-summarize pipeline
   (if enabled) already sees the right title.

### Triage your backlog (`--list-sessions`)

Companion to `--set-title`: lists every session under `sessions_dir`
with the four status flags that drive the post-recording workflow.

```bash
./jarvis-cli --list-sessions
```

Sample output:

```
ID                       Started               Dur  Spk  L S  Title                People
-----------------------------------------------------------------------------------------
session_20260520_100531  2026-05-20 10:05  00:47:23    4  ✗ ✗  (untitled)           —
session_20260519_093222  2026-05-19 09:32  01:12:08    3  ✓ ✓  Sprint planning Q3   Bob, Ana +1
session_20260518_141201  2026-05-18 14:12  00:32:15    2  ✓ ✗  1:1 with PM          Carlos

3 session(s).
Pending: 1 untitled, 1 unlabeled, 1 unsummarized.
Legend: L=labeled  S=summarized
```

`People` shows canonical names from `~/.config/jarvis/people.toml`
(aliases like "Robert" are collapsed to canonical "Bob"). The list is
truncated to two names with `+N` when more participated; pass `--json`
to see the full array.

Status columns:

- **L** — at least one speaker in `<id>.speakers.toml` has a real name.
  Sessions recorded with `--diarize noop` (no SPEAKER_XX) report `✗`
  because there is nothing to label.
- **S** — `<id>.summary.md` exists. A stale summary (transcript edited
  since) still reports `✓`; use `--re-summarize` to refresh.

Filters (each one is additive — combine to scope further):

| Goal | Flag |
|---|---|
| Only show untitled sessions | `--untitled` |
| Only show sessions with unlabeled speakers | `--unlabeled` |
| Only show sessions without a summary | `--unsummarized` |
| Only show sessions where NAME participated | `--with NAME` (resolves aliases) |
| Date range | `--since YYYY-MM-DD` / `--until YYYY-MM-DD` |
| Cap rows (default 30) | `--limit N` or `--all` |
| Machine-readable output | `--json` |

Examples:

```bash
# Find this week's untitled sessions to rename them.
./jarvis-cli --list-sessions --untitled --since 2026-05-15

# Show every session ever recorded, no cap.
./jarvis-cli --list-sessions --all

# Show only sessions where Bob participated (resolves "Robert" alias too).
./jarvis-cli --list-sessions --with bob

# Pipe into a shell loop to rename a batch (--json gives stable keys).
./jarvis-cli --list-sessions --untitled --json --all \
  | jq -r '.[].session_id' \
  | while read id; do
      read -p "Title for $id: " title
      ./jarvis-cli --set-title "$id" --title "$title"
    done
```

### People catalog (`~/.config/jarvis/people.toml`)

Jarvis keeps a cross-session catalog of every person you label, so you
never have to retype the same name twice and you never end up with "Bob"
and "Robert" being silently treated as two different people downstream
(summaries, the Obsidian export).

**The file is created automatically** the first time you accept the
"Add 'Bob' to your people catalog?" prompt in `--label-speakers`. It
lives by default at `~/.config/jarvis/people.toml`; override with
`[paths] people_file = "..."` in `config.toml` if you want it
elsewhere (e.g. synced via dotfiles).

Shape:

```toml
[people.bob]
canonical    = "Bob"
aliases      = ["Robert", "bob.j"]
voice_id     = ""                  # reserved for voice-print matching (future PR)
sample_count = 8                   # cached counter (drift-tolerant)
first_seen   = "2024-03-15"
last_seen    = "2026-05-20"
role         = ""                  # free-form tag (optional)
```

`sample_count` and `last_seen` are **cached denormalizations** —
populated on every TUI assignment and rebuildable from scratch by
scanning the per-session TOMLs. The file size stays **constant per
person**, no matter how many sessions you record (no `sessions = [...]`
array that grows linearly with use). If you ever suspect drift (after
bulk relabeling or hand-editing the TOML), run:

```bash
./jarvis-cli --recompute-people
```

It zeroes the counters and recomputes them by walking every
`<id>.speakers.toml` under `sessions_dir`. Idempotent — safe to run any
time.

#### Bootstrapping the catalog from existing sessions

If you already have a backlog of labeled sessions when you adopt the
catalog, seed it by running a small one-shot script (read existing
mappings, create catalog entries, then recompute counters):

```python
from jarvis.config import Config
from jarvis.configfile import apply_config_data, load_config_file
from jarvis.people import (
    load_people, save_people, slugify, unique_slug, Person,
    recompute_counts_from_sessions, resolve_canonical,
)
from jarvis.storage import list_sessions

cfg = Config()
data, _ = load_config_file(None)
apply_config_data(cfg, data)

people_path = cfg.paths.resolve_people_file()
people = load_people(people_path)

for entry in list_sessions(cfg.paths.sessions_dir):
    for name in entry.participants:
        _, person = resolve_canonical(name, people)
        if person is None:
            slug = unique_slug(slugify(name), set(people.keys()))
            people[slug] = Person(slug=slug, canonical=name)

recompute_counts_from_sessions(people, cfg.paths.sessions_dir)
save_people(people, people_path)
```

After running, edit `~/.config/jarvis/people.toml` to merge duplicates
(`canonical = "Bob"` + `aliases = ["Robert"]`) and re-run
`./jarvis-cli --recompute-people` to reflect the alias collapse in
the counters.

Workflow integrations:

| Where | What it does |
|---|---|
| `--label-speakers <id>` | Shows a **Catalog suggestions** table ranked by `sample_count` (top 5). Use `pick <N>` to one-keystroke-assign a known person. When the catalog grows past the top-5 view, use `search <query>` to filter the catalog by substring (accent-insensitive, alias-aware) — `pick <N>` then indexes into the filtered list. Bare `search` resets to the default top-5. Typing `name Robert` while Bob has Robert as alias auto-resolves to canonical "Bob". Brand-new names trigger a "Add to catalog?" prompt (defaults to yes). |
| `--re-finalize <id>` / end-of-labeling auto-finalize | Applies catalog aliases when regenerating MD/TXT/SRT, so the transcript shows one canonical spelling even if the session TOML uses an alias. The session's `.json` keeps the raw mapping as source of truth. |
| `--set-title <id>` | Calls re-finalize, so canonical names propagate to the MD H1 / transcript at the same time as the new title. |
| `--list-sessions` | Shows the **People** column with canonical names. `--with NAME` filters using alias resolution. |
| `--list-people` | Read-only dump of the catalog (text or `--json`). |
| `--recompute-people` | Zero out `sample_count` / `first_seen` / `last_seen` and re-derive them from every session's `.speakers.toml`. Idempotent. |

```bash
# See who's registered.
./jarvis-cli --list-people

# JSON for scripting.
./jarvis-cli --list-people --json | jq '.[].canonical'

# Pair with --with for "every session with Ana":
./jarvis-cli --list-sessions --with ana
```

Hand-editing is fully supported: change `canonical = "Bob J."` and the
next `--re-finalize` will surface that everywhere. Adding aliases later
also works: if a future session said "Robbie" and you forgot to mark
it as an alias, just add `"Robbie"` to `aliases` and re-finalize that
session.

`voice_id` bridges a catalog person to the voice-print store (see the
next section). It is set automatically to the person's slug the first
time you enroll their voice (by labeling a session or running
`--learn-voices`); new entries start empty (`""`).

### Automatic voice recognition (voice fingerprinting)

Once you've labeled a person a few times, Jarvis can recognize them by
**how their voice sounds** in new sessions and pre-fill the
`.speakers.toml` for you — no more naming `SPEAKER_XX` every meeting for
recurring participants. This is Roadmap §3.9 Block B, implemented in
[`jarvis/voiceid.py`](../jarvis/voiceid.py).

**How it works (independent of backend and device).** Both diarization
backends (`pyannote` on CUDA/CPU and `whisperx` via subprocess) end up
producing the same thing at session close: segments tagged with
`SPEAKER_XX` plus a `<id>.others.wav`. Voice fingerprinting runs *after*
diarization, on that WAV: it embeds each speaker's audio with a small
speaker-embedding model and matches the centroid against a per-person
store. So it doesn't matter whether you're on a GPU box, a Mac, or a
CPU-only PC, nor which diarizer ran. The embedding model defaults to
**CPU** (extraction is cheap and we avoid contending with the diarizer
for VRAM; MPS is flaky on Mac, same caveat as the pyannote backend).

**One-time setup.** The model is `pyannote/embedding` (already part of
`pyannote.audio`, no new install) — the canonical x-vector / SincNet
speaker-embedding model (~2.8% EER on VoxCeleb1 with plain cosine
distance). Accept its terms once on Hugging Face and make sure your
`HF_TOKEN` is exported (the same token diarization uses):

- Accept the model terms: [pyannote/embedding on Hugging Face](https://huggingface.co/pyannote/embedding)
- Create / copy a token: [huggingface.co/settings/tokens](https://huggingface.co/settings/tokens), then `export HF_TOKEN=hf_...`

**Seed the store from data you already have** ("learn from existing
data"):

```bash
# Scan every session that has a <id>.speakers.toml + <id>.others.wav,
# embed each named SPEAKER_XX, and build per-person voice centroids.
./jarvis-cli --learn-voices

# After changing the embedding model (or to start clean), wipe + rebuild:
./jarvis-cli --learn-voices --rebuild
```

The store lives in `~/.config/jarvis/voices/`: a `voices.json` manifest
(model, dim, per-person sample counts) plus one `<slug>.npy` centroid per
person. Centroids are a running mean of unit vectors, so every new
session of a person sharpens their fingerprint.

**What happens in new sessions.** After diarization (live or
`--reprocess-*`), each detected voice is matched against the store:

| Cosine similarity | Action |
|---|---|
| `>= threshold` (default **0.80**) | Name is **auto-written** into `<id>.speakers.toml`, annotated `auto (voiceid 0.83) - verify`. |
| `>= suggest_threshold` (default **0.70**) and `< threshold` | Surfaced as a **prioritized suggestion** in `--label-speakers` (recorded in a `<id>.voiceid.json` sidecar). Not auto-written. |
| below | Stays `SPEAKER_XX` for manual naming. |

The session `.json` always keeps the raw `SPEAKER_XX` as the source of
truth — nothing here is destructive, and you can always fix an auto-match
in `--label-speakers` (which now ranks catalog suggestions by **voice
similarity** when an embedding is available). Auto-recognition turns on
by itself once the store has at least one enrolled person; disable it
with `[diarize.voiceid].enabled = false` or per-run with `--voiceid off`
(or force it on with `--voiceid on`).

**Incremental learning.** Every time you confirm a name in
`--label-speakers`, that session's embedding is folded into the person's
centroid automatically — the system keeps getting better at recognizing
them without any extra step.

**Manage enrollments:**

```bash
# List enrolled voices (person, samples, model). Add --json for scripting.
./jarvis-cli --list-voices

# Remove someone's voice-print (by canonical name, alias, or slug).
./jarvis-cli --forget-voice "Bob"
```

Tuning lives under `[diarize.voiceid]` in `config.toml` (`enabled`,
`model`, `device`, `threshold`, `suggest_threshold`, `hf_token_env`,
`min_speaker_seconds`, `store_dir`, `merge_small_share`,
`merge_min_similarity`) — see `config.example.toml` for the fully
commented block.

**Echo groups.** The diarizer sometimes gives one person a second, small
group, made mostly of overlapped speech, so the same person shows up twice
to label. Right after diarization, a group with under 10 % of the others'
speech joins its most similar larger group when their voice prints (the
voice-id model, over the transcript's segments) reach cosine 0.65; the log
shows `🔗 small speaker groups joined …`. The diarizer's own centroids cannot
do this: two echoes look more like each other than like their owners. On
AMI it took DER from 13.5 % to 12.2 % (validation) and from 15.7 % to
14.6 % (test), and WDER from 10.1 % to 8.8 % and from 10.9 % to 10.0 %
(`docs/bench/results.tsv`), with no merge of two different people there
or in 27 real labeled sessions. On VoxConverse (TV debates and news) it
almost never fires: no merge in dev (DER 5.00 % either way), and one in
the 232 test files, of two different people at cosine 0.667 (DER 8.41 →
8.43 %). `merge_min_similarity = 0` turns it off.

### Full reprocess with WhisperX (`--reprocess-whisperx`)

Re-processes an already-recorded session using exactly the **same
pipeline** as the live `--diarize whisperx` flow. The only difference:
it doesn't capture new audio (it uses the WAVs already on disk) and it
makes a defensive backup of the original JSON. The output is
**equivalent** to what you'd have gotten if the original session had run
with `--diarize whisperx` from the start.

Typical cases:

- You ran the session without `--diarize whisperx` and you want
  word-level alignment + integrated diarization (the most common).
- The original diarization failed (missing HF_TOKEN, OOM, etc.) and you
  want to retry it on the WAVs that were saved.
- You're iterating on the speaker hints (`--max-speakers`,
  `--num-speakers`) and you want to try several without re-recording the
  meeting.

```bash
./jarvis-cli --reprocess-whisperx session_20260519_093222 \
    --max-speakers 10 \
    --lang en
```

What it does (step by step):

1. Locates `<session>.mic.wav` and `<session>.others.wav` in the
   `sessions_dir`.
2. Makes a **defensive backup** of the original JSON as
   `<session>.json.bak.<timestamp>` (the source of truth of the live
   segments, in case you want to revert).
3. Runs WhisperX on each WAV using the helper shared with the live flow
   (`run_whisperx_on_session_wavs`):
   - `mic.wav` with `num_speakers=1` → segments tagged `you`, no
     `speaker_id` (not needed; the role already identifies the user).
   - `others.wav` with the `--num-speakers/--min-speakers/--max-speakers`
     hints.
4. Merges the segments by timestamp.
5. Regenerates every output (`.json/.txt/.srt/.md/.metrics.json`).
6. Creates `<session>.speakers.toml` with the detected SPEAKER_XX entries
   (only if it doesn't already exist, so it doesn't overwrite edited
   names).

Differences with the live `--diarize whisperx` flow:

| | Live | Reprocess |
|---|---|---|
| Captures audio | Yes | No (uses existing WAVs) |
| Streaming feedback on screen | Yes | No |
| Final output (md/txt/srt/json) | **Identical** | **Identical** |
| `metrics.json` with VAD + RMS | Yes | No (capture_metrics empty) |
| Backup of previous JSON | No | Yes (`.json.bak.<ts>`) |
| `metadata.reprocessed_at` | Absent | Present |

Expected performance (NVIDIA RTX 4070 GPU):

- 30 min session × 2 WAVs ≈ ~3-5 min total.
- On CPU, multiply by 8-12× (~30-60 min).

Reprocess respects the same flags as the live flow: `--cpu`,
`--cpu-threads`, `--max-speakers`, `--num-speakers`, `--lang`. If you
don't pass `--lang`, it's inferred from the original JSON's
`metadata.language`.

### Pyannote-only reprocess (`--reprocess-pyannote`)

When you already have a good transcript in `<session>.json` but the
**system-audio** side was diarized poorly (or not at all), you can
re-run **only** the pyannote step on `<session>.others.wav` without
paying for a full WhisperX re-transcription.

Typical cases:

- You recorded with `--diarize pyannote` and want to retry with
  different `--num-speakers` / `--max-speakers` hints.
- You recorded with `--diarize noop` and only need diarization on
  `others` (mic stays as role `you`); faster than `--reprocess-whisperx`
  when the text is already acceptable.
- WhisperX is overkill or unavailable, but you still have `others.wav`
  and a JSON with `speaker: "others"` segments.

```bash
./jarvis-cli --reprocess-pyannote session_20260519_093222 --max-speakers 8
```

What it does:

1. Requires `<session>.others.wav` and `<session>.json`.
2. Backs up the JSON (same `.json.bak.<ts>` pattern as WhisperX reprocess).
3. Loads segments from JSON, runs `make_diarizer("pyannote", ...)`, and
   applies new `speaker_id` only on rows with `speaker == "others"`.
4. Regenerates `.json/.txt/.srt/.md/.metrics.json` and refreshes
   `<session>.speakers.toml` **only if missing** (same rule as the other
   reprocess flows).

Mutually exclusive with `--reprocess-whisperx` (pass only one). Respects
`--num-speakers`, `--min-speakers`, `--max-speakers`, and
`--diarize-device` the same way as live `--diarize pyannote`.

### Expected performance

- **NVIDIA (Linux/Windows, e.g. 4070)**: ~50× realtime (10 min of audio
  → ~12 s) on CUDA.
- **Mac Apple Silicon (M1/M2/M3/M4) on CPU**: ~10–20× realtime (10 min
  → ~30–60 s). Conservative default — works out of the box without any
  Mac-specific install.
- **Mac Apple Silicon with `--whisper-backend mlx`** (**recommended on
  Mac**): transcription runs on the M-series GPU via unified memory.
  Several × the CPU speedup on `medium`; combine with
  `--diarize-device mps` to keep diarization on the GPU too. See the
  "Mac M-series and the GPU" section below for installation and the
  full opt-in flow.
- **Mac Apple Silicon with `--diarize-device mps`** (diarization
  acceleration in isolation): ~10× faster than CPU when it works, but
  there's an open bug on M4 + PyTorch 2.8 + pyannote 4.0.4 (the
  versions Jarvis pins in `requirements/base.in`) that crashes during
  embedding extraction ([pytorch/pytorch#181650](https://github.com/pytorch/pytorch/issues/181650)).
  Jarvis automatically enables `PYTORCH_ENABLE_MPS_FALLBACK=1` and
  **retries on CPU** if inference fails halfway — the session finishes
  but loses the speedup.
- **Mac Intel / modern CPU**: ~5–10× realtime (10 min → ~1–2 min).
- On every platform Whisper is unloaded from VRAM before pyannote is
  invoked to avoid OOM.

### Cross-platform compatibility

| Platform | Whisper | pyannote | Notes |
|---|---|---|---|
| Linux + NVIDIA | ✅ cuda + float16 | ✅ cuda | Recommended, ~50× realtime |
| Linux + AMD/Intel iGPU | ⚠️ cpu + int8 | ⚠️ cpu | CTranslate2 doesn't support ROCm |
| **macOS Apple Silicon (M1–M4)** | **✅ mlx** (opt-in) / ⚠️ cpu + int8 default | **⚠️ cpu** default, `mps` opt-in | `--whisper-backend mlx` runs on the GPU (unified memory) |
| macOS Intel | ⚠️ cpu | ⚠️ cpu | No GPU available |
| Windows + NVIDIA | ✅ cuda + float16 | ✅ cuda | Same flow as Linux |

### Mac M-series and the GPU: actual state (2026)

Important if you plan to run this on a MacBook:

- **`faster-whisper` / CTranslate2 still does NOT use the Mac GPU**,
  neither Metal nor MPS. CTranslate2 is CPU-only on Apple Silicon
  (there's an experimental PR
  [#1819](https://github.com/OpenNMT/CTranslate2/pull/1819) but it isn't
  merged). That's why Jarvis ships a **second backend**.
- In practice, `medium` on CPU on an M3/M4 still runs at 3-5× realtime,
  which is **enough to record and transcribe meetings live**. If you
  want to stay on the historical path, use `--cpu --model medium` and
  forget about it.
- **Recommended for Mac (everything on the GPU)**: enable the **`mlx`**
  backend — it runs
  [MLX-Whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper)
  on the M-series GPU via unified memory — and target **MPS** on
  pyannote so both transcription AND diarization stay on the Apple Silicon
  GPU. ``medium`` is the sweet spot for meetings on Mac: quality is
  indistinguishable from ``large-v3`` for conversational audio, and it
  halves the unified-memory footprint so MLX + pyannote MPS fit
  comfortably on a 16 GB Mac:

      uv pip install --python .venv/bin/python mlx-whisper   # macOS only
      ./jarvis-cli --whisper-backend mlx --diarize pyannote \
                   --diarize-device mps --model medium

  Or pin it in `~/.config/jarvis/config.toml` (no flags needed
  thereafter):

      [whisper]
      backend     = "mlx"     # "auto" picks it on macOS when mlx-whisper is installed
      model_size  = "medium"

      [diarize.pyannote]
      device      = "mps"     # transcription and diarization both on the GPU

  Notes:

    - Models come from the `mlx-community` Hugging Face org. Your `--model`
      name (`large-v3`, `medium`, `small`, ...) is mapped automatically to
      the corresponding `mlx-community/whisper-*` repo. You can also pass
      a full HF repo (e.g. `--model mlx-community/whisper-large-v3-turbo`).
    - `--compute-type` and `--cpu-threads` are **ignored** by this backend:
      precision is baked into the chosen MLX repo and inference runs on the GPU.
    - **pyannote on MPS has a known fallback path**: Jarvis sets
      ``PYTORCH_ENABLE_MPS_FALLBACK=1`` automatically and, if inference
      fails halfway on a quirky combo (e.g. M4 + torch 2.8 + pyannote
      4.0.4), retries on CPU without losing the session. If you see the
      ``⚠️  pyannote failed on `mps`...`` line, that's the fallback firing —
      the session still finishes, just slower. Pin
      ``[diarize.pyannote] device = "cpu"`` to skip MPS upfront if it
      keeps failing on your chip.
    - WhisperX still uses faster-whisper internally, so `--diarize whisperx`
      stays on the CPU path on Mac. Use `--diarize pyannote` for the
      Mac-friendly fast path.
    - Heuristics to push pyannote further: pass `--num-speakers N` when
      you know how many people are on the `others` side (skips cluster
      search) or `--max-speakers N` to cap it. Cuts both runtime and the
      ``1 speaker(s) detected`` false-mono case on short recordings.
- **Expected speedup of the recommended combo**: when pyannote works on
  MPS, diarization is roughly **~10× faster than CPU** on M-series, and
  MLX transcribes `medium` at several × realtime on the M4 GPU. Net
  result: near-instant session close on short meetings, and minutes
  instead of tens of minutes on long ones.
- `whisper.cpp + CoreML` would be a third option but is not wired into Jarvis.

> On Mac the installation of `pyannote.audio` is identical
> (`pip install 'pyannote.audio>=3.3,<5'`). The first
> `--diarize pyannote` downloads ~500 MB of models to
> `~/.cache/huggingface/`.

## Per-word speakers with WhisperX (`--diarize whisperx`)

At session close Jarvis processes both master WAVs (yours and the others')
in a subprocess, `tools/run_whisperx.py`. This is the path `jarvis-server`
uses, and the one measured on the bench (`docs/bench/results.tsv`):

1. **Speech recognition.** Qwen3-ASR by default
   (`[diarize.whisperx] asr = "qwen3"`); `"parakeet"` and `"whisper"` are the
   other choices. Qwen3 and Parakeet fall back to Whisper when their venv is
   missing, when they fail, or when the language is not one of theirs.
2. **Word timings** with a wav2vec2 alignment model (torchaudio), or with
   Qwen3-ForcedAligner (`run_whisperx.py --aligner qwen3`).
3. **Speaker diarization** with `pyannote/speaker-diarization-community-1`,
   and then a speaker for **each word**, not for the whole segment.

Your side is one speaker (you); the other side gets full diarization. Both
are merged by timestamp into one transcript.

Where a speaker per word matters:

- **Speaker per segment** (`--diarize pyannote`): Whisper produces a segment
  `[10s-15s] "yeah no that's right exactly"` and pyannote sees
  `[10s-12s]=SPEAKER_00`, `[12s-15s]=SPEAKER_01`. By temporal majority
  everything goes to SPEAKER_01, and SPEAKER_00's "yeah no" is lost.
- **Speaker per word** (WhisperX): the same audio comes out as two turns,
  `SPEAKER_00: "yeah no"` and `SPEAKER_01: "that's right exactly"`.

### Setup

WhisperX, Qwen3-ASR and pyannote are in `requirements/base.lock`, which the
server image and `./scripts/setup.sh` install. The first run downloads the
models (see the README's model list) into the Hugging Face and torch caches.

### Usage

```bash
./jarvis-cli --diarize whisperx --max-speakers 3

# Combinable with CPU-only.
./jarvis-cli --cpu --diarize whisperx --max-speakers 3 --no-mic
```

On a GPU, a 39-minute meeting's other side looks like this:

```
[whisperx-runner] audio=others.wav  model=large-v3-turbo  device=cuda
[whisperx-runner] audio_duration=2317.8s
[whisperx-runner] qwen3: 183 segments in 35.4s (Qwen/Qwen3-ASR-1.7B, cuda)
[whisperx-runner] aligned in 11.5s  (4598 words, wav2vec2)
[whisperx-runner] diarized in 41.4s
[whisperx-runner] speakers=4  segments=434  words=4598
[whisperx-runner] DONE total=100.1s
```

(`model=` is the Whisper model used if Qwen3 falls back.)

If the subprocess fails (no HF token, out of memory, …), Jarvis **does not
abort the session**: it logs a warning and keeps what the live pipeline
produced.

### Fine-grained configuration

The `[diarize.whisperx]` block in the TOML. The most useful settings:

```toml
[diarize.whisperx]
# The text model: "qwen3" (default), "parakeet" or "whisper".
asr = "qwen3"

# The Whisper model for asr = "whisper" and for the fallback.
model = "medium"

# Another pyannote pipeline for the diarization step.
diar_model = "pyannote/speaker-diarization-3.1"

# "auto" takes [diarize.pyannote].device, or cuda when there is one.
device = "cuda"
```

### Live auto-tune when WhisperX is active

With `--diarize whisperx` and live transcription (`--mode batch`), Jarvis
makes the live lines faster, because the final transcript comes from the
re-pass anyway. It changes only what you have not set yourself:

| Field | Default | Auto-tune |
|---|---|---|
| `whisper.model_size` | `large-v3-turbo` | `medium` |
| `audio.min_silence_ms` | 700 | 400 |
| `audio.max_chunk_ms` | 30000 | 10000 |
| `diarize.whisperx.model` | `auto` (inherits the live model) | `large-v3-turbo` |

With `--mode single` there is no live model, and only the last line
applies. Jarvis prints what it changed at startup. To keep a value, set it
in `config.toml` or with its CLI flag.

## Quality metrics (`session_*.metrics.json`)

When each session closes, a JSON with aggregated histograms and counters
is written. **Without these numbers, tuning `silence_rms` / `mic_gain` /
the blacklist is shooting in the dark**; with them you can decide based
on data, not intuition.

### Schema

```json
{
  "session_id": "session_20260517_153000",
  "duration_s": 1842.5,
  "n_segments": 312,
  "whisper": {
    "avg_logprob_histogram": { "[-1.50,-1.00)": 8, "[-1.00,-0.50)": 45, ... },
    "no_speech_prob_histogram": { "[0.00,0.10)": 280, ... },
    "low_confidence_count": 8,
    "temperature_fallback_count": 14,
    "temperature_fallback_by_step": { "0.2": 10, "0.4": 3, "0.6": 1 }
  },
  "vad": {
    "mic":     { "silence_ratio": 0.42, "active_s": 1068, "chunks_emitted": 180,
                 "chunks_at_max_cap": 3, "avg_chunk_duration_ms": 5800 },
    "monitor": { "silence_ratio": 0.78, "active_s": 405, "chunks_emitted": 95,
                 "chunks_at_max_cap": 0, "avg_chunk_duration_ms": 4200 }
  },
  "audio": {
    "mic":     { "peak_rms": 8500, "rms_mean": 1450, "rms_p50": 900, "rms_p95": 5200, "frames_total": 60000 },
    "monitor": { "peak_rms": 5100, "rms_mean": 620,  "rms_p50": 400, "rms_p95": 2100, "frames_total": 60000 }
  },
  "hallucinations": {
    "total_dropped": 7,
    "by_pattern": { "Thanks for watching": 4, "Subtitles by …": 2, "<empty_after_normalize>": 1 }
  },
  "speakers": { "you_segments": 142, "others_segments": 170 },
  "languages": { "es": 305, "en": 7 }
}
```

### Quick interpretation (when to tweak what)

| Symptom in `metrics.json` | What to tweak | How |
|---|---|---|
| `vad.<stream>.silence_ratio > 0.7` and there's real speech | lower `audio.silence_rms` | to 150-200 |
| `vad.<stream>.silence_ratio < 0.2` | raise `audio.silence_rms` | to 350-500 (noise passing as speech) |
| `vad.<stream>.chunks_at_max_cap` > 5% of `chunks_emitted` | VAD doesn't detect phrase ends | lower `silence_rms` or raise `min_silence_ms` |
| `vad.<stream>.avg_chunk_duration_ms` < 800 | chunks fragmented on micropauses | raise `silence_rms` to 350-500 |
| `audio.mic.rms_mean < 200` and `rms_p95 < 1000` | mic too quiet | `pactl set-source-volume @DEFAULT_SOURCE@ 130%` and/or `audio.mic_gain = 2.0` |
| `audio.monitor.rms_mean < 200` with a real meeting | wrong sink or low gain | check `--monitor-source` or raise `audio.system_gain` |
| `whisper.temperature_fallback_count / n_segments > 0.3` | dirty audio or unusual vocab | lower gain (clipping), revisit `proper_nouns`, consider `compute_type=float16` |
| `whisper.avg_logprob_histogram` with a long tail in `<=-2.0` | low ASR quality on many segments | improve audio (gain, noise), try `--model large-v3-turbo` |
| `hallucinations.by_pattern` with a new recurring pattern | outdated blacklist | add the pattern to `whisper.hallucination_blacklist` in the TOML |
| `hallucinations.<empty_after_normalize>` high | a lot of silence/noise passing the initial VAD | raise `silence_rms` or raise `no_speech_threshold` to 0.7 |

### Quick examples with `jq`

```bash
# Mic silence ratio in the last session
LAST=$(command ls -td ~/Jarvis_Logs/sessions/session_* | head -1)
jq '.vad.mic.silence_ratio' "$LAST"/*.metrics.json

# Top 5 hallucination patterns most frequently dropped in the last month
jq -s 'map(.hallucinations.by_pattern) | add | to_entries | sort_by(-.value) | .[:5]' \
   ~/Jarvis_Logs/sessions/*/session_*.metrics.json

# Average temperature-fallback rate (signal of difficult audio)
jq -s 'map({n: .whisper.temperature_fallback_count, t: .n_segments})
       | reduce .[] as $i ({n:0,t:0}; .n += $i.n | .t += $i.t)
       | .n / .t' ~/Jarvis_Logs/sessions/*/session_*.metrics.json
```
