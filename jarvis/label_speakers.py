"""Interactive speaker labeling via CLI with `rich` + `ffplay`.

Usage flow:
    ./jarvis-cli --label-speakers session_20260519_093222

    1. Lists the detected SPEAKER_XX with stats (segs, talk time, sample text).
    2. You select one → see the top-10 fragments by duration (the longest
       ones are usually clean monologues, the best for identifying a voice).
    3. You play each fragment (a WAV slice via ffplay, no temp files).
    4. Once you identify it, `name Juan` saves it to `<session>.speakers.toml`
       and you return to the list.
    5. On exit, offers to run `--re-finalize` automatically to regenerate
       MD/TXT/SRT with the real names.

Design:
    - Source of truth: `<session>.json` (raw segments with SPEAKER_XX).
    - Output: `<session>.speakers.toml` (mapping edited incrementally; saved
      on every `name`, not only on exit, so you never lose work).
    - WAV used: `others.wav` for SPEAKER_XX (others role); `mic.wav` if the
      `you` role is ever labeled (it does not appear in the listing today:
      the mic already has an implicit "you" speaker without SPEAKER_XX).
    - No new deps required: `rich` already ships with .venv, `ffplay` comes
      with ffmpeg which is a transitive project dep (capture uses pulse +
      ffmpeg).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.prompt import Prompt
from rich.table import Table

from .diarize import DIARIZER_UNKNOWN_ID, is_diarizer_unknown_id
from .people import (
    UNKNOWN_LABEL,
    Person,
    add_or_update_person,
    default_people_path,
    find_candidates,
    is_unknown_label,
    load_people,
    resolve_canonical,
    save_people,
    search_people,
)


# Invisible characters that some terminals (Ghostty, WSL, copy-paste from
# Windows) inject when pressing Enter or pasting text. We strip them before
# matching commands so the user doesn't get frustrated with "unrecognized
# command" when they actually typed something valid.
_CONTROL_CHARS_RX = "".join(chr(c) for c in range(32) if c not in (9,)) + chr(127)


def _sanitize(s: str) -> str:
    """Strip control chars (including CRLF's \\r) and normalize whitespace."""
    if not s:
        return ""
    for ch in _CONTROL_CHARS_RX:
        s = s.replace(ch, "")
    return s.strip()


def _ensure_cooked_tty() -> "tuple[int, list] | None":
    """Put the TTY in `cooked` mode (ICRNL + ICANON + ECHO).

    Problem observed on Ghostty/Wayland+Hyprland: one of the CLI's heavy
    imports (probably sounddevice/portaudio initializing the audio backend,
    or torch/cudnn loading CUDA symbols) modifies stdin's iflag/lflag and
    leaves `\\r` untranslated to `\\n`. Symptom: Enter shows up as `^M` and
    inputs arrive with `\\r` hanging on the end.

    We force canonical mode here (at the start of the TUI) and save the
    original state to restore it on exit. We use termios (stdlib) instead
    of `stty sane` to preserve the user's custom settings.

    Returns:
        `(fd, old_attrs)` to pass to `_restore_tty()`, or `None` if stdin
        is not a TTY (typical case: pipe, CI, redirect).
    """
    if not sys.stdin.isatty():
        return None
    try:
        import termios
    except ImportError:
        # Native Windows (not Cygwin/WSL) doesn't have termios. The CRLF
        # bug doesn't apply there either, so no-op.
        return None
    try:
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        # Copy it so we don't mutate the original we plan to restore.
        new = termios.tcgetattr(fd)
        # iflag: enable ICRNL (\\r → \\n when reading from the TTY).
        new[0] |= termios.ICRNL
        # lflag: enable ICANON (line buffering) + ECHO (typed chars visible)
        # + ECHOE (backspace erases char) + ECHOK (kill erases line).
        new[3] |= (
            termios.ICANON
            | termios.ECHO
            | termios.ECHOE
            | termios.ECHOK
            | termios.ECHONL
        )
        termios.tcsetattr(fd, termios.TCSANOW, new)
        return fd, old
    except Exception:
        # Any error (unsupported TTY, permissions, etc.) is ignored. In the
        # worst case the user still sees the ^M but the flow works anyway
        # thanks to _sanitize().
        return None


def _restore_tty(state: "tuple[int, list] | None") -> None:
    """Restore the original TTY attributes saved by `_ensure_cooked_tty`."""
    if state is None:
        return
    try:
        import termios

        fd, old = state
        termios.tcsetattr(fd, termios.TCSANOW, old)
    except Exception:
        pass


@dataclass
class SpeakerInfo:
    """Aggregated view of a speaker within a session."""

    id: str                              # "SPEAKER_02", "SPEAKER_UNKNOWN", "you"
    role: str                            # "you" | "others"
    n_segments: int = 0
    talk_time_s: float = 0.0
    word_count: int = 0
    segments: list[dict] = field(default_factory=list)
    current_name: str = ""               # existing mapping in speakers.toml


def _is_speaker_effectively_unknown(sp: SpeakerInfo) -> bool:
    """True when the row should be displayed and counted as Unknown.

    Two distinct origins converge on the same visual + semantic state:

      1. **Explicit user marking** — the user ran the `unknown` command on
         this row, so ``sp.current_name == UNKNOWN_LABEL`` was persisted to
         ``<session>.speakers.toml``. They reviewed the cluster and
         decided it cannot be identified (typically a misclustered SPEAKER_XX
         containing voices from several people).

      2. **Diarizer-implicit unknown** — ``sp.id == "SPEAKER_UNKNOWN"`` AND
         the user has not (yet) given it a real name. The diarizer itself
         flagged this cluster as "couldn't attribute a speaker"; treating
         it as anything other than Unknown would force the user to mark it
         manually for no reason. The `current_name` stays empty so the user
         can still override (`name <X>`) without having to first `clear`.

    Real names always win — a manually named SPEAKER_UNKNOWN is rendered
    green like any other resolved row.
    """
    if sp.current_name and is_unknown_label(sp.current_name):
        return True
    if not sp.current_name and is_diarizer_unknown_id(sp.id):
        return True
    return False


# ---------- Session state loading ----------


def load_session(
    sessions_root: Path, session_id: str
) -> tuple[dict, Path, Path, Path | None, Path | None]:
    """Load JSON + paths to mic/others.wav (either may be None).

    `sessions_root` is the parent directory (typically `cfg.paths.sessions_dir`).
    The actual session directory is resolved dynamically to support both
    nested layouts (the default) and the legacy flat one.

    Returns:
        `(data, json_path, session_dir, mic_wav, others_wav)`.
    """
    from .storage import resolve_session_dir

    session_dir = resolve_session_dir(sessions_root, session_id, must_exist=True)
    json_path = session_dir / f"{session_id}.json"
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)

    mic_wav = session_dir / f"{session_id}.mic.wav"
    others_wav = session_dir / f"{session_id}.others.wav"
    return (
        data,
        json_path,
        session_dir,
        mic_wav if mic_wav.exists() else None,
        others_wav if others_wav.exists() else None,
    )


def aggregate_speakers(
    data: dict, mapping: dict[str, str]
) -> list[SpeakerInfo]:
    """Group segments by `speaker_id`. Returns them sorted by talk time desc.

    Skips the `you` role (mic): it isn't labeled because we already know
    who you are. If you ever want to add an alias for it the function can
    be extended; for now we omit it from the listing to simplify the UX.
    """
    by_id: dict[str, SpeakerInfo] = {}
    for seg in data.get("segments", []):
        role = seg.get("speaker", "others")
        if role == "you":
            continue  # the mic is not labeled
        sid = seg.get("speaker_id") or DIARIZER_UNKNOWN_ID
        if sid not in by_id:
            by_id[sid] = SpeakerInfo(
                id=sid,
                role=role,
                current_name=mapping.get(sid, ""),
            )
        info = by_id[sid]
        info.n_segments += 1
        info.talk_time_s += max(0.0, float(seg.get("end", 0)) - float(seg.get("start", 0)))
        info.word_count += len(seg.get("text", "").split())
        info.segments.append(seg)
    return sorted(by_id.values(), key=lambda s: -s.talk_time_s)


def select_top_fragments(segments: list[dict], n: int = 10) -> list[dict]:
    """Top N fragments by duration (longer = better for identification)."""
    return sorted(
        segments,
        key=lambda s: -(float(s.get("end", 0)) - float(s.get("start", 0))),
    )[:n]


# ---------- speakers.toml: incremental read/write ----------


def read_speakers_toml(path: Path) -> dict[str, str]:
    """Read the current mapping from the toml (empty if missing / invalid)."""
    if not path.exists():
        return {}
    try:
        try:
            import tomllib
        except ImportError:  # pragma: no cover
            import tomli as tomllib  # type: ignore[no-redef]
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except Exception:
        return {}
    raw = data.get("speakers", data)
    if not isinstance(raw, dict):
        return {}
    return {
        k: str(v).strip()
        for k, v in raw.items()
        if isinstance(k, str) and v is not None and str(v).strip()
    }


def write_speakers_toml(
    path: Path,
    mapping: dict[str, str],
    speakers: list[SpeakerInfo],
    session_id: str,
) -> None:
    """Rewrite the toml with the updated mapping, sorted by talk time."""
    lines = [
        "# Mapping of SPEAKER_XX → real name for this session.",
        "# Edited interactively with `--label-speakers`.",
        "# Re-open the TUI any time to add/fix names:",
        f"#     jarvis --label-speakers {session_id}",
        "# Or edit the values below by hand and regenerate outputs with:",
        f"#     jarvis --re-finalize {session_id}",
        "# The JSON keeps the raw IDs as the source of truth.",
        "",
        "[speakers]",
    ]
    for sp in sorted(speakers, key=lambda s: -s.talk_time_s):
        name = mapping.get(sp.id, "")
        comment = f"  # {sp.n_segments} segments, {sp.talk_time_s / 60:.1f} min spoken"
        # TOML escape: double quotes inside the value are escaped.
        name_escaped = name.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{sp.id} = "{name_escaped}"{comment}')
    # Preserve hand-added keys that aren't diarizer clusters — e.g. `you`,
    # the per-session display-name override for the mic speaker (role).
    known = {sp.id for sp in speakers}
    for key in sorted(mapping):
        if key in known or key not in mapping or not mapping[key]:
            continue
        extra = mapping[key].replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{key} = "{extra}"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------- Playback (ffplay subprocess) ----------


def play_segment(wav: Path, start: float, end: float, console: Console) -> None:
    """Play the [start, end] slice of the WAV.

    Controls:
        - Enter (any key + Enter): cut playback and return to the prompt.
        - Ctrl+C: same (kills the ffplay child).
        - No input: terminates on its own when the audio finishes.

    Implementation:
        Launches ffplay with `Popen` (non-blocking) and polls stdin with
        `select` every 200 ms. This allows:
        - Interrupting early without killing the app (key UX for labeling
          speakers where you can already identify the voice in 2-3 s and
          want to skip to the next one).
        - Not leaving phantom threads blocked on stdin if the audio
          finishes on its own (typical issue with the threading workaround).
    """
    import select

    dur = max(0.1, end - start)
    cmd = [
        "ffplay",
        "-nodisp",
        "-autoexit",
        "-loglevel", "quiet",
        "-ss", f"{start:.2f}",
        "-t", f"{dur:.2f}",
        str(wav),
    ]
    console.print(
        f"[dim]  ▶  Playing ({dur:.1f}s)... "
        "[bold]Enter[/] to cut[/]"
    )
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        console.print(
            "[red]❌ ffplay not found. Install it with your package manager "
            "(it ships in the `ffmpeg` package).[/]"
        )
        return

    try:
        # Poll stdin + proc.poll() until: a) audio finishes, or b) user
        # presses Enter (or any key followed by Enter).
        while proc.poll() is None:
            try:
                readable, _, _ = select.select([sys.stdin], [], [], 0.2)
            except (OSError, ValueError):
                # stdin is not select-able (rare case: redirected, etc.).
                # Fall back to a blocking wait.
                proc.wait()
                break
            if readable:
                # Consume the line so it doesn't sit in the buffer for the next prompt.
                try:
                    sys.stdin.readline()
                except (OSError, EOFError):
                    pass
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                console.print("[dim]  (cut)[/]")
                break
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
        console.print("[dim]  (cut with Ctrl+C)[/]")
    finally:
        # Re-assert cooked mode: ffplay may have touched the TTY while
        # capturing keys (q to quit, etc.).
        _ensure_cooked_tty()


# ---------- Interactive loop ----------


def _fmt_time(s: float) -> str:
    """HH:MM:SS or MM:SS format."""
    s = int(s)
    h = s // 3600
    m = (s % 3600) // 60
    sec = s % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"


class Labeler:
    """State of the interactive labeling flow."""

    def __init__(
        self,
        console: Console,
        sessions_root: Path,
        session_id: str,
        people_path: Path | None = None,
        cfg: Any = None,
    ) -> None:
        self.console = console
        self.session_id = session_id
        self.sessions_root = sessions_root
        # Optional full Config — enables voice fingerprinting (§3.9 Block B):
        # ranking suggestions by voice similarity and enrolling/updating a
        # person's voice-print when you confirm a name. All voice features are
        # best-effort: a missing pyannote / HF token degrades to the classic
        # frequency-ranked flow without enrollment.
        self._cfg = cfg
        self._store: Any = None            # lazily-loaded VoiceStore (or None)
        self._session_embs: Any = None     # lazily-computed {speaker_id: vec}
        self._session_crop_info: dict[str, tuple[int, float]] = {}
        # Voice-match hints per speaker_id from the startup auto-assign pass:
        # {sid: (canonical, score, applied)}. `applied` = pre-filled into the
        # mapping (>= threshold); otherwise it's a medium-confidence suggestion.
        self._voice_hint: dict[str, tuple[str, float, bool]] = {}
        (
            self.data,
            self.json_path,
            self.session_dir,
            self.mic_wav,
            self.others_wav,
        ) = load_session(sessions_root, session_id)
        self.toml_path = self.session_dir / f"{session_id}.speakers.toml"
        self.mapping = read_speakers_toml(self.toml_path)
        self.speakers = aggregate_speakers(self.data, self.mapping)

        # Metadata useful for display.
        md = self.data.get("metadata", {}) or {}
        self.duration_s = float(md.get("duration_s", 0.0))
        self.language = md.get("language", "?")
        # ISO date `YYYY-MM-DD` extracted from `started_at` (preferred) or
        # the session_id encoding. Used to update Person.last_seen / .first_seen
        # whenever a name is assigned. Empty string if neither is available.
        self.session_date: str = self._derive_session_date(
            str(md.get("started_at", "") or ""),
            session_id,
        )

        # Cross-session people catalog (`~/.config/jarvis/people.toml`). Loaded
        # eagerly so the TUI can render suggestions on the first prompt; saved
        # on every mutation so a Ctrl+C never loses progress.
        # `_people_dirty` tracks whether we need to flush — most quick sessions
        # don't touch the catalog at all, and we want to avoid rewriting a
        # 200-line TOML on every `clear`.
        self.people_path: Path = people_path or default_people_path()
        self.people: dict[str, Person] = load_people(self.people_path)
        self._people_dirty: bool = False
        # `_last_suggestions` is the list `pick <N>` indexes into. It always
        # holds either the default top-N (find_candidates) or the most recent
        # `search <query>` results — whichever the user is looking at.
        # `_last_match_fields` runs in parallel and explains WHY each entry
        # matched, e.g. "alias 'Robert'" for a search hit on the alias side
        # of canonical "Bob"; empty string means "default suggestion / no
        # explanation needed".
        # `_active_search_query` is the string currently displayed in the
        # results header. Empty string means "showing default suggestions".
        self._last_suggestions: list[Person] = []
        self._last_match_fields: list[str] = []
        # Parallel to `_last_suggestions`: cosine voice similarity of each
        # candidate against the current speaker (None when no embedding /
        # store). Drives the "Voice" column and the similarity ordering.
        self._last_voice_scores: list[float | None] = []
        self._active_search_query: str = ""

    def run(self) -> None:
        if not self.speakers:
            self.console.print(
                "[yellow]⚠️  No labelable speakers (role 'others') in this "
                "session.[/]"
            )
            return
        if self.others_wav is None and any(sp.role == "others" for sp in self.speakers):
            self.console.print(
                f"[yellow]⚠️  Did not find `{self.session_id}.others.wav` in "
                f"{self.session_dir}; you won't be able to play fragments. "
                f"You can still assign names blindly if you know the speakers "
                f"by context.[/]\n"
            )
        self._auto_prefill_unassigned()
        try:
            self._main_loop()
        except (KeyboardInterrupt, EOFError):
            self.console.print("\n[dim]Exited with Ctrl+C.[/]")
        self._on_quit()

    # ----- Views -----

    def _main_loop(self) -> None:
        while True:
            self._show_speaker_table()
            try:
                cmd = _sanitize(Prompt.ask("[bold cyan]>[/]", default="q")).lower()
            except (KeyboardInterrupt, EOFError):
                return
            if not cmd:
                continue
            if cmd in ("q", "quit", "exit"):
                return
            if cmd in ("h", "help", "?"):
                self.console.print(
                    "\n[bold]Available commands:[/]\n"
                    f"  [cyan]1-{len(self.speakers)}[/]   select a speaker to label\n"
                    "  [cyan]q[/]      quit (offers re-finalize if you labeled anything)\n"
                    "  [cyan]?[/]      show this help\n"
                )
                continue
            if cmd.isdigit():
                idx = int(cmd)
                if 1 <= idx <= len(self.speakers):
                    self._handle_speaker(self.speakers[idx - 1])
                    continue
                self.console.print(
                    f"[red]Speaker {idx} out of range (valid: 1-{len(self.speakers)}).[/]"
                )
                continue
            self.console.print(
                f"[red]Unrecognized command: '{cmd}'[/]  "
                f"[dim](use [bold]1-{len(self.speakers)}[/], [bold]q[/] or [bold]?[/] for help)[/]"
            )

    def _show_speaker_table(self) -> None:
        # Three buckets: real names (green), Unknown (yellow, either
        # user-marked OR the diarizer's `SPEAKER_UNKNOWN` cluster left
        # untouched — both are semantically "we don't know who this is"),
        # and pending. The line below the table breaks the Unknown count
        # out so the user sees how many rows are explicitly resolved vs
        # still actionable.
        named = sum(
            1 for sp in self.speakers
            if sp.current_name and not is_unknown_label(sp.current_name)
        )
        unknown_count = sum(
            1 for sp in self.speakers if _is_speaker_effectively_unknown(sp)
        )
        reviewed = named + unknown_count
        pending = len(self.speakers) - reviewed
        if reviewed == len(self.speakers):
            progress_style = "bold green" if unknown_count == 0 else "bold yellow"
        elif reviewed > 0:
            progress_style = "bold yellow"
        else:
            progress_style = "dim"
        title = (
            f"📂 {self.session_id}  "
            f"({_fmt_time(self.duration_s)}, lang={self.language}, "
            f"[{progress_style}]{named}/{len(self.speakers)} named[/])"
        )
        table = Table(title=title, title_justify="left", show_lines=False)
        table.add_column("", justify="center", width=2)  # check column
        table.add_column("N", justify="right", style="dim")
        table.add_column("Speaker")
        table.add_column("Talk", justify="right")
        table.add_column("Segs", justify="right")
        table.add_column("Words", justify="right")
        table.add_column("Status")
        table.add_column("Sample text", max_width=60)
        for i, sp in enumerate(self.speakers, 1):
            sample = ""
            if sp.segments:
                # First "reasonable" segment (>2 words) as a sample.
                for seg in sp.segments:
                    text = seg.get("text", "").strip()
                    if len(text.split()) >= 3:
                        sample = text[:60]
                        break
                if not sample and sp.segments:
                    sample = sp.segments[0].get("text", "")[:60]

            # Conditional styling: real names in green + check, Unknown
            # rows in yellow + `?` so it's visually obvious they were
            # reviewed but left unresolved on purpose, and pending rows
            # in normal white with sample in dim gray. The "Unknown" bucket
            # covers both flavors — explicit (`unknown` command) and the
            # diarizer's own `SPEAKER_UNKNOWN` cluster — so the user does
            # not need to manually re-mark a row pyannote already gave up on.
            if _is_speaker_effectively_unknown(sp):
                check = "[yellow]?[/]"
                speaker_cell = f"[yellow]{sp.id}[/]"
                # Annotate diarizer-implicit unknowns so the user knows
                # they don't HAVE to do anything — the row is auto-handled.
                if not sp.current_name:
                    estado_cell = "[bold yellow]→ Unknown[/] [dim](diarizer)[/]"
                else:
                    estado_cell = "[bold yellow]→ Unknown[/]"
                sample_cell = f"[dim yellow]{sample}[/]"
                n_cell = f"[yellow]{i}[/]"
                talk_cell = f"[dim yellow]{_fmt_time(sp.talk_time_s)}[/]"
                segs_cell = f"[dim yellow]{sp.n_segments}[/]"
                words_cell = f"[dim yellow]{sp.word_count}[/]"
            elif sp.current_name:
                check = "[green]✓[/]"
                speaker_cell = f"[green]{sp.id}[/]"
                estado_cell = f"[bold green]→ {sp.current_name}[/]"
                sample_cell = f"[dim green]{sample}[/]"
                n_cell = f"[green]{i}[/]"
                talk_cell = f"[dim green]{_fmt_time(sp.talk_time_s)}[/]"
                segs_cell = f"[dim green]{sp.n_segments}[/]"
                words_cell = f"[dim green]{sp.word_count}[/]"
            else:
                check = "[dim]·[/]"
                speaker_cell = f"[bold]{sp.id}[/]"
                estado_cell = "[dim]—[/]"
                sample_cell = f"[dim]{sample}[/]"
                n_cell = str(i)
                talk_cell = _fmt_time(sp.talk_time_s)
                segs_cell = str(sp.n_segments)
                words_cell = str(sp.word_count)
            table.add_row(
                check,
                n_cell,
                speaker_cell,
                talk_cell,
                segs_cell,
                words_cell,
                estado_cell,
                sample_cell,
            )
        self.console.print()
        self.console.print(table)
        # Progress summary below the table. Surface the Unknown bucket
        # explicitly so the user can tell "I haven't reviewed this row yet"
        # apart from "I reviewed it and gave up identifying it".
        parts: list[str] = []
        if named:
            parts.append(f"[bold green]{named} named[/]")
        if unknown_count:
            parts.append(f"[bold yellow]{unknown_count} unknown[/]")
        if pending:
            parts.append(f"[bold]{pending} pending[/]")
        if reviewed == len(self.speakers) and unknown_count == 0:
            self.console.print(
                "\n[bold green]✓ All speakers are named.[/]  "
                "[dim]Exit with [bold]q[/] to apply the mapping.[/]"
            )
        elif reviewed == len(self.speakers):
            self.console.print(
                f"\n{', '.join(parts)}.  "
                "[dim]No pending rows. Exit with [bold]q[/] to apply.[/]"
            )
        elif parts:
            self.console.print("\n" + ", ".join(parts) + ".")
        self.console.print(
            "[dim]Commands:[/] [bold]<N>[/] select speaker · "
            "[bold]q[/] quit · [bold]?[/] help"
        )

    def _handle_speaker(self, sp: SpeakerInfo) -> None:
        wav = self.others_wav if sp.role == "others" else self.mic_wav
        top = select_top_fragments(sp.segments, n=10)
        # Refresh the suggestion cache for this speaker. `_active_search_query`
        # is reset to "" so each new speaker starts from the default top-N
        # suggestions; the previous speaker's search context would be
        # misleading here.
        sample_text = " ".join(
            (s.get("text") or "")[:120] for s in top[:3]
        )
        self._default_suggestions(sp, sample_text)

        while True:
            self._show_fragments(sp, top, wav)
            try:
                cmd = _sanitize(Prompt.ask("[bold cyan]>[/]", default="b"))
            except (KeyboardInterrupt, EOFError):
                return
            if not cmd:
                continue
            cmd_lower = cmd.lower()

            if cmd_lower in ("b", "back"):
                return
            if cmd_lower in ("s", "skip"):
                return
            if cmd_lower in ("h", "help", "?"):
                pick_line = (
                    f"  [cyan]pick <N>[/]       assign a person from the visible list (1-{len(self._last_suggestions)})\n"
                    if self._last_suggestions
                    else ""
                )
                search_line = (
                    f"  [cyan]search <query>[/] filter the catalog ({len(self.people)} entries) — `search` alone resets\n"
                    if self.people
                    else ""
                )
                self.console.print(
                    "\n[bold]Available commands:[/]\n"
                    f"  [cyan]1-{len(top)}[/]            play fragment N (WAV slice)\n"
                    '  [cyan]name <name>[/]    assign a real name to the speaker (e.g. `name Juan`)\n'
                    f"{pick_line}"
                    f"{search_line}"
                    "  [cyan]unknown[/]        mark as Unknown — diarizer mixed several voices\n"
                    "                  (no catalog entry, no voice-print enrollment)\n"
                    "  [cyan]clear[/]          remove the current mapping\n"
                    "  [cyan]b[/], [cyan]back[/]        return to the list without changes\n"
                    "  [cyan]s[/], [cyan]skip[/]        same (alias)\n"
                    "  [cyan]?[/]              show this help\n"
                )
                continue

            if cmd_lower.startswith("search"):
                # `search <query>` swaps the visible suggestions for a
                # substring + accent-fold filtered view; `pick <N>` then
                # indexes into the new list. Bare `search` (no args)
                # resets back to the default top-N candidates.
                _, _, raw = cmd.partition(" ")
                query = raw.strip()
                if not query:
                    self._default_suggestions(sp, sample_text)
                    self.console.print(
                        "[dim]Search cleared — showing default suggestions.[/]"
                    )
                    continue
                if not self.people:
                    self.console.print(
                        "[yellow]The catalog is empty — nothing to search. "
                        "Use `name <X>` to add the first person.[/]"
                    )
                    continue
                results = search_people(query, self.people, limit=20)
                if not results:
                    self.console.print(
                        f"[yellow]No matches for '{query}' in the catalog "
                        f"({len(self.people)} entries). The current "
                        f"suggestions are unchanged.[/]"
                    )
                    continue
                persons, fields, scores = self._sort_by_voice(results, sp)
                self._last_suggestions = persons
                self._last_match_fields = fields
                self._last_voice_scores = scores
                self._active_search_query = query
                continue

            if cmd_lower.startswith("pick"):
                # `pick 1`, `pick 2`, ...  → use a person from the catalog.
                _, _, raw = cmd.partition(" ")
                raw = raw.strip()
                if not raw.isdigit():
                    self.console.print(
                        '[red]Usage: pick <N>  (e.g. `pick 1` to assign the first catalog suggestion)[/]'
                    )
                    continue
                idx = int(raw)
                if not self._last_suggestions:
                    self.console.print(
                        "[yellow]The catalog is empty — use `name <X>` to add the first person.[/]"
                    )
                    continue
                if not (1 <= idx <= len(self._last_suggestions)):
                    self.console.print(
                        f"[red]No suggestion #{idx} (valid: 1-{len(self._last_suggestions)}).[/]"
                    )
                    continue
                chosen = self._last_suggestions[idx - 1]
                self._assign_name(sp, chosen.canonical, source="catalog")
                return

            if cmd_lower.startswith("name"):
                # 'name Juan' or 'name "Juan Perez"'
                _, _, raw = cmd.partition(" ")
                name = raw.strip().strip('"').strip("'")
                if not name:
                    self.console.print(
                        '[red]Usage: name <name>  (e.g. `name Juan` or `name "Juan Perez"`)[/]'
                    )
                    continue
                self._assign_name(sp, name, source="manual")
                return

            if cmd_lower in ("clear", "unname"):
                if sp.id in self.mapping:
                    del self.mapping[sp.id]
                sp.current_name = ""
                write_speakers_toml(
                    self.toml_path, self.mapping, self.speakers, self.session_id
                )
                # Clearing SPEAKER_UNKNOWN doesn't return it to "pending"
                # — the diarizer already declared it unidentifiable, so the
                # row stays as Unknown (diarizer-implicit). Make that
                # explicit in the message so the user understands the
                # post-state.
                if is_diarizer_unknown_id(sp.id):
                    self.console.print(
                        f"[yellow]✗ {sp.id} → mapping cleared. "
                        f"Row stays as [bold]Unknown[/] (diarizer default).[/]"
                    )
                else:
                    self.console.print(
                        f"[yellow]✗ {sp.id} → mapping cleared.[/]"
                    )
                return

            if cmd_lower in ("unknown", "unk"):
                self._mark_unknown(sp)
                return

            if cmd_lower.isdigit():
                idx = int(cmd_lower)
                if 1 <= idx <= len(top):
                    seg = top[idx - 1]
                    if wav is None:
                        self.console.print(
                            f"[red]No WAV available to play (role '{sp.role}').[/]"
                        )
                        continue
                    self.console.print(
                        f"[cyan]▶[/] [dim]{_fmt_time(seg['start'])} → "
                        f"{_fmt_time(seg['end'])}[/]  "
                        f'"{(seg.get("text") or "").strip()}"'
                    )
                    play_segment(
                        wav,
                        float(seg["start"]),
                        float(seg["end"]),
                        self.console,
                    )
                    continue
                self.console.print(
                    f"[red]Fragment {idx} does not exist (range: 1-{len(top)}).[/]"
                )
                continue

            self.console.print(
                f"[red]Unrecognized command: '{cmd}'[/]  "
                f"[dim](use [bold]1-{len(top)}[/], [bold]name <X>[/], "
                f"[bold]clear[/], [bold]back[/] or [bold]?[/] for help)[/]"
            )

    # ---- Voice fingerprinting (§3.9 Block B) -----

    def _voice_store(self) -> Any:
        """Lazily load the cross-session voice store (or None when disabled)."""
        if self._store is not None:
            return self._store
        if self._cfg is None:
            return None
        try:
            from .voiceid import VoiceStore, _store_dir

            self._store = VoiceStore(_store_dir(self._cfg)).load()
        except Exception:
            self._store = None
        return self._store

    def _session_embeddings(self) -> dict:
        """Lazily compute one voice embedding per SPEAKER_XX for this session.

        Heavy (loads the embedding model once) so it runs only the first time
        it is needed — when you open a speaker or assign a name. Best-effort:
        returns ``{}`` if pyannote / HF token / others.wav are unavailable.
        """
        if self._session_embs is not None:
            return self._session_embs
        self._session_embs = {}
        self._session_crop_info = {}
        if self._cfg is None:
            return self._session_embs
        try:
            from .voiceid import VoiceEmbedder, speaker_intervals_from_segments

            vc = self._cfg.diarize.voiceid
            intervals = speaker_intervals_from_segments(
                self.data.get("segments", []),
                role="others",
                min_seconds=vc.min_speaker_seconds,
            )
            if not intervals or self.others_wav is None:
                return self._session_embs
            self.console.print(
                "[dim]  (computing voice-prints for this session — first time "
                "loads the model)...[/]"
            )
            embedder = VoiceEmbedder(vc)
            self._session_embs = embedder.embed_speakers(self.others_wav, intervals)
            self._session_crop_info = embedder.last_crops.copy()
        except Exception as e:
            self.console.print(f"[dim]  (voice-print unavailable: {e})[/]")
            self._session_embs = {}
            self._session_crop_info = {}
        return self._session_embs

    def _default_suggestions(self, sp: SpeakerInfo, sample_text: str) -> None:
        """Refresh `_last_suggestions` for `sp`, voice-ranked when possible."""
        # Refuse to voice-rank against the diarizer's `SPEAKER_UNKNOWN`
        # cluster — its centroid is built from words pyannote could not
        # attribute, so similarity scores would steer the user toward
        # arbitrary catalog entries. Fall back to text + frequency
        # ranking; the user identifies via the playback fragments.
        emb = (
            None
            if is_diarizer_unknown_id(sp.id)
            else self._session_embeddings().get(sp.id)
        )
        store = self._voice_store()
        self._last_suggestions = find_candidates(
            sp.id, sample_text, self.people, top_n=5, embedding=emb, store=store
        )
        self._last_match_fields = [""] * len(self._last_suggestions)
        self._last_voice_scores = self._voice_scores_for(
            self._last_suggestions, emb, store
        )
        self._active_search_query = ""

    def _voice_scores_for(
        self, persons: list[Person], emb: Any, store: Any
    ) -> list[float | None]:
        """Cosine similarity of each person's voiceprint vs `emb` (or None)."""
        if emb is None or store is None or store.is_empty():
            return [None] * len(persons)
        from .voiceid import cosine

        scores: list[float | None] = []
        for p in persons:
            slug = p.voice_id or p.slug
            centroid = store.centroid(slug) if slug else None
            scores.append(cosine(emb, centroid) if centroid is not None else None)
        return scores

    def _fmt_voice_score(self, score: float | None) -> str:
        """Render a voice similarity score, colored by the configured bands."""
        if score is None:
            return "—"
        text = f"{score:.2f}"
        if self._cfg is not None:
            vcfg = self._cfg.diarize.voiceid
            if score >= vcfg.threshold:
                return f"[bold green]{text}[/]"
            if score >= vcfg.suggest_threshold:
                return f"[yellow]{text}[/]"
            return f"[dim]{text}[/]"
        return text

    def _sort_by_voice(
        self, results: list[tuple[Person, str]], sp: SpeakerInfo
    ) -> tuple[list[Person], list[str], list[float | None]]:
        """Re-order search results by voice similarity (desc) when an embedding
        is available; otherwise keep the incoming (match-relevance) order.
        Returns parallel (persons, match_fields, voice_scores).

        SPEAKER_UNKNOWN gets no voice ranking — see `_default_suggestions`
        for the rationale (its centroid is unreliable by definition).
        """
        emb = (
            None
            if is_diarizer_unknown_id(sp.id)
            else self._session_embeddings().get(sp.id)
        )
        store = self._voice_store()
        persons = [p for (p, _) in results]
        fields = [m for (_, m) in results]
        scores = self._voice_scores_for(persons, emb, store)
        if not any(s is not None for s in scores):
            return persons, fields, scores
        order = sorted(
            range(len(persons)),
            key=lambda i: (
                -(scores[i] if scores[i] is not None else -1.0),
                -int(persons[i].sample_count or 0),
                persons[i].canonical.lower(),
            ),
        )
        return (
            [persons[i] for i in order],
            [fields[i] for i in order],
            [scores[i] for i in order],
        )

    def _auto_prefill_unassigned(self) -> None:
        """Try to name the still-unassigned speakers by voice fingerprint.

        Runs once when the TUI opens. For every speaker WITHOUT a name yet, it
        matches the voice against the store and:
          - cosine >= threshold        → pre-fills the canonical name into the
            mapping (annotated, persisted to `<id>.speakers.toml`) so you only
            need to verify it. NOT enrolled — enrollment happens only when you
            explicitly confirm a name, to avoid reinforcing a wrong guess.
          - >= suggest_threshold        → kept as a visible suggestion shown
            when you open that speaker.

        This makes `--label-speakers` self-sufficient: even on sessions that
        never went through the live/​reprocess auto-match (older recordings,
        voiceid disabled at close), opening the labeler still recognizes known
        voices first. Best-effort and silent on any failure.
        """
        if self._cfg is None:
            return
        unnamed = [sp for sp in self.speakers if not sp.current_name]
        if not unnamed:
            return
        store = self._voice_store()
        if store is None or store.is_empty():
            return
        vcfg = self._cfg.diarize.voiceid
        try:
            from .voiceid import THIN_EVIDENCE_CROPS, VoiceStoreModelMismatch

            try:
                store.check_model(vcfg.model)
            except VoiceStoreModelMismatch as e:
                self.console.print(f"[yellow]⚠️  voiceid: {e}[/]")
                return

            embs = self._session_embeddings()
            if not embs:
                return

            applied: list[tuple[str, str, float]] = []
            suggested: list[tuple[str, str, float]] = []
            best_miss: tuple[str, str, float] | None = None
            for sp in unnamed:
                # The diarizer's `SPEAKER_UNKNOWN` is the cluster of
                # words/segments pyannote couldn't attribute — frequently
                # a mix of overlapping voices and low-SNR fragments.
                # Voice-matching it would fold a noisy centroid into
                # whichever person passed the threshold first, silently
                # poisoning the voice store. Treat the row as already
                # Unknown (the display layer does so via
                # `_is_speaker_effectively_unknown`) and skip it here.
                if is_diarizer_unknown_id(sp.id):
                    continue
                vec = embs.get(sp.id)
                if vec is None:
                    continue
                slug, score = store.match(vec)
                if not slug or slug not in self.people:
                    continue
                canonical = self.people[slug].canonical
                if score >= vcfg.threshold:
                    self.mapping[sp.id] = canonical
                    sp.current_name = canonical
                    self._voice_hint[sp.id] = (canonical, score, True)
                    applied.append((sp.id, canonical, score))
                elif score >= vcfg.suggest_threshold:
                    self._voice_hint[sp.id] = (canonical, score, False)
                    suggested.append((sp.id, canonical, score))
                elif best_miss is None or score > best_miss[2]:
                    best_miss = (sp.id, canonical, score)

            if applied:
                write_speakers_toml(
                    self.toml_path, self.mapping, self.speakers, self.session_id
                )
            if applied or suggested:
                self.console.print("[bold]🔎 Voice fingerprinting:[/]")
                for sid, name, score in applied:
                    self.console.print(
                        f"  [green]✓[/] {sid} → [bold]{name}[/] "
                        f"(voiceid {score:.2f}) [dim]auto-assigned — verify[/]"
                    )
                for sid, name, score in suggested:
                    self.console.print(
                        f"  [yellow]~[/] {sid} looks like [bold]{name}[/] "
                        f"(voiceid {score:.2f}) [dim]— confirm below[/]"
                    )
                self.console.print()
            if best_miss is not None:
                # Keep the closest miss visible even if another speaker matched.
                sid, name, score = best_miss
                line = (
                    f"🔎 voice fingerprinting: nothing cleared the suggest "
                    f"threshold — closest was {sid} → {name} at {score:.2f} "
                    f"(needs {vcfg.suggest_threshold:.2f})"
                )
                n_crops, crops_seconds = self._session_crop_info.get(sid, (0, 0.0))
                if 0 < n_crops <= THIN_EVIDENCE_CROPS:
                    line += (
                        f" — thin evidence: {n_crops} crop"
                        f"{'' if n_crops == 1 else 's'}/{crops_seconds:.0f}s"
                    )
                line += f" · {len(store.entries)} enrolled"
                self.console.print(f"[dim]{line}[/]")
        except Exception as e:  # best-effort; never block labeling
            self.console.print(f"[dim](voice auto-assign skipped: {e})[/]")

    def _enroll_voice(self, sp: SpeakerInfo, person: Person) -> None:
        """Fold this session's voice embedding for `sp` into `person`'s centroid."""
        if self._cfg is None:
            return
        vec = self._session_embeddings().get(sp.id)
        if vec is None:
            return
        store = self._voice_store()
        if store is None:
            return
        try:
            from .voiceid import VoiceStoreModelMismatch

            vc = self._cfg.diarize.voiceid
            try:
                store.check_model(vc.model, dim=int(vec.shape[0]))
            except VoiceStoreModelMismatch as e:
                self.console.print(f"[yellow]⚠️  voiceid: {e}[/]")
                return
            store.enroll(person.slug, vec, model=vc.model)
            store.save()
            if not person.voice_id:
                person.voice_id = person.slug
                self._people_dirty = True
                self._flush_people()
            n = store.entries[person.slug].n_samples
            self.console.print(
                f"[dim]  🎙️  voice-print updated for {person.canonical} "
                f"({n} sample(s)).[/]"
            )
        except Exception as e:
            self.console.print(f"[dim]  (could not update voice-print: {e})[/]")

    # ---- Name assignment + catalog persistence -----

    def _mark_unknown(self, sp: SpeakerInfo) -> None:
        """Mark `sp` as Unknown — diarizer mixed several voices into one cluster.

        Use case: the user opens a SPEAKER_XX, plays several top fragments,
        and realizes the previews come from different people (a known
        failure mode of pyannote when overlapping speech / very short turns
        confuse the embedding clustering). Naming such a cluster with any
        single real person would be wrong, and — more dangerously — it
        would fold a multi-speaker centroid into that person's voiceprint,
        degrading every future auto-match.

        This command:
          - Writes the ``UNKNOWN_LABEL`` sentinel to ``<id>.speakers.toml``.
            The session is now considered "reviewed" for that speaker
            (auto-prefill won't override it on the next open).
          - Skips the people catalog entirely (no `add_or_update_person`,
            no `sample_count` bump). Unknown is not a person.
          - Skips voice enrollment. `_enroll_voice` is NOT called.
          - Drops any pending voiceid hint for the row so the next render
            doesn't keep advertising a guess the user just rejected.
        """
        self.mapping[sp.id] = UNKNOWN_LABEL
        sp.current_name = UNKNOWN_LABEL
        self._voice_hint.pop(sp.id, None)
        write_speakers_toml(
            self.toml_path, self.mapping, self.speakers, self.session_id
        )
        self.console.print(
            f"[yellow]? {sp.id} → marked as [bold]Unknown[/] "
            f"(mixed/unidentifiable). Catalog and voice-print left untouched.[/]"
        )

    def _assign_name(self, sp: SpeakerInfo, raw_name: str, source: str) -> None:
        """Single entry point for assigning a name to a speaker.

        Args:
            sp: the speaker being labeled.
            raw_name: whatever the user typed (`name Robert`) OR the
                canonical from a `pick` (already authoritative).
            source: ``"manual"`` for `name <X>`, ``"catalog"`` for
                `pick <N>`. Catalog picks skip the alias-resolution UI
                because the canonical was chosen explicitly.

        Side effects:
            - Updates `self.mapping` and persists `<session>.speakers.toml`.
            - If the name resolves to an existing catalog entry,
              increments its `sample_count` and appends `session_id`.
            - If the name is new and the user accepts, adds an entry to
              the catalog and writes `people.toml`.
        """
        # Typing `name Unknown` (or having an alias resolve to it) must
        # never reach the "add to catalog?" prompt — Unknown is a sentinel,
        # not a person. Reroute to the dedicated mark-unknown flow so the
        # behavior matches the explicit `unknown` command exactly.
        if is_unknown_label(raw_name):
            self._mark_unknown(sp)
            return

        canonical, person = resolve_canonical(raw_name, self.people)

        if is_unknown_label(canonical):
            self._mark_unknown(sp)
            return

        # Catalog picks always bypass the "did you mean..." prompt — the
        # user just clicked a row. Manual entries that already match an
        # alias get a one-line nudge so the user knows we normalized.
        if source == "manual" and person is not None and canonical != raw_name:
            self.console.print(
                f"[cyan]ℹ️  '{raw_name}' is an alias for '[bold]{canonical}[/]' "
                f"in your catalog — using the canonical name.[/]"
            )

        self.mapping[sp.id] = canonical
        sp.current_name = canonical
        write_speakers_toml(
            self.toml_path, self.mapping, self.speakers, self.session_id
        )
        self.console.print(
            f'[green]✓ {sp.id} → "{canonical}" saved to {self.toml_path.name}[/]'
        )

        if person is not None:
            # Existing person: bump sample_count, refresh last_seen.
            # We bump unconditionally — the alternative (peeking at the
            # session TOML to see if this canonical was already there)
            # adds complexity for marginal benefit, and any drift can
            # be fixed by `./jarvis-cli --recompute-people`.
            person.sample_count = int(person.sample_count or 0) + 1
            if self.session_date and self.session_date > (person.last_seen or ""):
                person.last_seen = self.session_date
            if self.session_date and (
                not person.first_seen or self.session_date < person.first_seen
            ):
                person.first_seen = self.session_date
            self._people_dirty = True
            self._flush_people()
            self._enroll_voice(sp, person)
            return

        if source == "catalog":
            # Should not happen (pick always resolves), but be defensive.
            return

        # Brand-new name → offer to add to the catalog.
        try:
            raw = Prompt.ask(
                f"Add [bold]'{canonical}'[/] to your people catalog? [y/n]",
                default="y",
            )
            answer = _sanitize(raw).lower()
        except (KeyboardInterrupt, EOFError):
            answer = "n"
        if answer not in ("y", "yes"):
            self.console.print(
                f"[dim]Not adding to catalog. (You can do it manually by editing "
                f"{self.people_path}.)[/]"
            )
            return
        new_person = add_or_update_person(
            self.people,
            canonical=canonical,
            session_id=self.session_id,
            session_date=self.session_date,
        )
        self._people_dirty = True
        self._flush_people()
        self.console.print(
            f"[green]✓ added '[bold]{canonical}[/]' to {self.people_path.name}[/]"
        )
        self._enroll_voice(sp, new_person)

    @staticmethod
    def _derive_session_date(started_at: str, session_id: str = "") -> str:
        """Best-effort ``YYYY-MM-DD`` extraction with session_id fallback.

        Priority:
          1. ``started_at`` metadata (canonical ISO timestamp written by
             the SessionWriter, e.g. ``2026-05-20T18:00:00``).
          2. ``session_id`` encoded date (``session_YYYYMMDD_HHMMSS``).
          3. Empty string (caller defaults to "today" downstream).

        Old sessions sometimes lack ``started_at`` in metadata; the
        session_id is always present and a reliable second source.
        """
        if started_at and len(started_at) >= 10:
            return started_at[:10]
        if session_id:
            import re as _re
            m = _re.match(r"^session_(\d{4})(\d{2})(\d{2})_", session_id)
            if m:
                return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        return ""

    def _flush_people(self) -> None:
        """Persist the catalog if it has changed. Best-effort (never raises)."""
        if not self._people_dirty:
            return
        try:
            save_people(self.people, self.people_path)
        except OSError as e:
            self.console.print(
                f"[yellow]⚠️  Could not save catalog to {self.people_path}: {e}[/]"
            )
            return
        self._people_dirty = False

    def _show_fragments(
        self,
        sp: SpeakerInfo,
        top: list[dict],
        wav: Path | None,
    ) -> None:
        self.console.print()
        if _is_speaker_effectively_unknown(sp):
            # Speaker treated as Unknown — either explicitly marked by the
            # user (`unknown` command) or the diarizer's own SPEAKER_UNKNOWN
            # cluster left untouched. Yellow header so it stands out from
            # both pending and named rows. The user is likely revisiting
            # because they want to override (`name X`) or, if it was
            # previously named, `clear` it back to Unknown.
            extra = " [dim](diarizer)[/]" if not sp.current_name else ""
            header = (
                f"🎤 [bold yellow]{sp.id}[/]  [bold yellow]→ Unknown[/]{extra}  "
                f"[dim]({sp.n_segments} segs, {_fmt_time(sp.talk_time_s)} talk, "
                f"{sp.word_count} words)[/]"
            )
        elif sp.current_name:
            # Already-labeled speaker: green header so the user knows they
            # are revisiting it (may want to rename or just verify).
            header = (
                f"🎤 [bold green]{sp.id}[/]  [bold green]→ {sp.current_name}[/]  "
                f"[dim]({sp.n_segments} segs, {_fmt_time(sp.talk_time_s)} talk, "
                f"{sp.word_count} words)[/]"
            )
        else:
            header = (
                f"🎤 [bold]{sp.id}[/]  [dim]({sp.n_segments} segs, "
                f"{_fmt_time(sp.talk_time_s)} talk, {sp.word_count} words)[/]"
            )
        self.console.print(header)
        if wav is not None:
            self.console.print(f"   [dim]WAV: {wav.name}[/]")
        else:
            self.console.print("   [red]WAV not available — text read-only[/]")
        hint = self._voice_hint.get(sp.id)
        if hint is not None:
            name, score, applied = hint
            if applied:
                self.console.print(
                    f"   [green]🔎 voiceid:[/] auto-assigned [bold]{name}[/] "
                    f"({score:.2f}) — [dim]`name {name}` to confirm, or rename[/]"
                )
            else:
                self.console.print(
                    f"   [yellow]🔎 voiceid:[/] sounds like [bold]{name}[/] "
                    f"({score:.2f}) — [dim]verify before assigning[/]"
                )
        self.console.print()

        table = Table(show_lines=False)
        table.add_column("N", justify="right", style="dim")
        table.add_column("Time", style="cyan")
        table.add_column("Dur", justify="right")
        table.add_column("Text")
        for i, seg in enumerate(top, 1):
            dur = float(seg.get("end", 0)) - float(seg.get("start", 0))
            txt = (seg.get("text") or "").strip()
            if len(txt) > 90:
                txt = txt[:87] + "..."
            table.add_row(
                str(i),
                f"{_fmt_time(seg['start'])} → {_fmt_time(seg['end'])}",
                f"{dur:.1f}s",
                txt,
            )
        self.console.print(table)

        # Catalog suggestions / search results block. `_last_suggestions` is
        # the single source of truth `pick <N>` indexes into — when a search
        # is active we just swap the title and add a `Match` column showing
        # which alias / field made each row hit. Without a search we keep
        # the cleaner default layout.
        if self._last_suggestions:
            in_search = bool(self._active_search_query)
            title = (
                f"Search results for '{self._active_search_query}' "
                f"({len(self._last_suggestions)} of {len(self.people)})"
                if in_search
                else f"Catalog suggestions (top {len(self._last_suggestions)} of {len(self.people)})"
            )
            sug = Table(
                title=title,
                show_lines=False,
                title_style="dim",
            )
            has_voice = any(s is not None for s in self._last_voice_scores)
            sug.add_column("#", justify="right", style="dim")
            sug.add_column("Canonical", style="green")
            if has_voice:
                sug.add_column("Voice", justify="right")
            sug.add_column("Sessions", justify="right", style="cyan")
            sug.add_column("Aliases", style="dim")
            sug.add_column("First seen", style="dim")
            if in_search:
                sug.add_column("Match", style="yellow")
            for i, p in enumerate(self._last_suggestions, 1):
                aliases = ", ".join(p.aliases[:3])
                if len(p.aliases) > 3:
                    aliases += f", +{len(p.aliases) - 3}"
                row = [str(i), p.canonical]
                if has_voice:
                    score = (
                        self._last_voice_scores[i - 1]
                        if i - 1 < len(self._last_voice_scores)
                        else None
                    )
                    row.append(self._fmt_voice_score(score))
                row += [
                    str(int(p.sample_count or 0)),
                    aliases or "—",
                    p.first_seen or "—",
                ]
                if in_search:
                    match = self._last_match_fields[i - 1] if i - 1 < len(self._last_match_fields) else ""
                    row.append(match or "—")
                sug.add_row(*row)
            if has_voice:
                sug.caption = "ranked by voice similarity"
                sug.caption_style = "dim"
            self.console.print(sug)

        pick_hint = "[bold]pick <N>[/] · " if self._last_suggestions else ""
        search_hint = "[bold]search <q>[/] · " if self.people else ""
        self.console.print(
            "\n[dim]Commands:[/] [bold]<N>[/] play · "
            f"{pick_hint}{search_hint}"
            "[bold]name <X>[/] assign · [bold]unknown[/] mark unidentifiable · "
            "[bold]clear[/] remove · [bold]back[/] return · [bold]?[/] help"
        )

    def _on_quit(self) -> None:
        named = sum(1 for sp in self.speakers if sp.current_name)
        total = len(self.speakers)
        self.console.print(
            f"\n[bold]{named}/{total} speakers labeled[/] · "
            f"mapping at {self.toml_path}"
        )
        if named == 0:
            return
        try:
            raw = Prompt.ask(
                "Apply mapping to MD/TXT/SRT now with --re-finalize? [y/n]",
                default="y",
            )
            answer = _sanitize(raw).lower()
        except (KeyboardInterrupt, EOFError):
            answer = "n"
        if answer not in ("y", "yes"):
            self.console.print(
                f"[dim]When you want to apply it: "
                f"./jarvis-cli --re-finalize {self.session_id}[/]"
            )
            return
        self._run_refinalize()

    def _run_refinalize(self) -> None:
        """Invoke re_finalize_session reusing the same process (no subprocess)."""
        try:
            from .storage import re_finalize_session
        except ImportError:
            # Fallback: subprocess to the wrapper (very rare case: module
            # not importable).
            self.console.print(
                "[yellow]Could not import storage; falling back to "
                "subprocess ./jarvis-cli --re-finalize[/]"
            )
            repo_root = Path(__file__).resolve().parent.parent
            subprocess.run(
                [str(repo_root / "jarvis-cli"), "--re-finalize", self.session_id],
                check=False,
            )
            return
        self.console.print(f"\n[cyan]🔁 Regenerating outputs for {self.session_id}...[/]")
        try:
            outputs = re_finalize_session(
                self.sessions_root,
                self.session_id,
                people_path=self.people_path,
                me_name=(self._cfg.speakers.me if self._cfg is not None else ""),
            )
        except FileNotFoundError as e:
            self.console.print(f"[red]❌ {e}[/]")
            return
        self.console.print("[green]✓ Outputs regenerated:[/]")
        for kind, path in outputs.items():
            self.console.print(f"   • {kind}: {path}")


# ---------- Entry points ----------


def label_speakers_cli(
    sessions_dir: Path,
    session_id: str,
    people_path: Path | None = None,
    cfg: Any = None,
) -> None:
    """Entry point used from `jarvis/cli.py` (--label-speakers flag).

    Args:
        sessions_dir: root directory containing `<session_id>/`.
        session_id: target session identifier.
        people_path: optional override for the people catalog location.
            Defaults to ``jarvis.people.default_people_path()`` (XDG).
        cfg: optional full ``Config``. When provided, enables voice
            fingerprinting (§3.9 Block B): voice-ranked suggestions and
            enrolling/updating a person's voice-print on each confirmed name.
    """
    console = Console()
    try:
        labeler = Labeler(
            console, sessions_dir, session_id, people_path=people_path, cfg=cfg
        )
    except FileNotFoundError as e:
        console.print(f"[red]❌ {e}[/]")
        sys.exit(1)
    # Some heavy CLI imports leave the TTY in raw mode (symptom: ^M when
    # pressing Enter). We re-assert cooked mode and restore it on exit.
    tty_state = _ensure_cooked_tty()
    try:
        labeler.run()
    finally:
        _restore_tty(tty_state)


def _standalone_main() -> None:
    """Entry point when invoked as `python -m jarvis.label_speakers <id>`."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("session_id", help="Session ID (e.g. session_20260519_093222)")
    p.add_argument(
        "--sessions-dir", type=Path, default=None,
        help="Override the sessions_dir (default: from config.toml).",
    )
    args = p.parse_args()

    sessions_dir = args.sessions_dir
    people_path: Path | None = None
    cfg = None
    # Always load config so voice fingerprinting is available even when run
    # standalone (`python -m jarvis.label_speakers`); fall back gracefully.
    try:
        from .config import Config
        from .configfile import apply_config_data, load_config_file

        cfg = Config()
        data, _ = load_config_file(None)
        apply_config_data(cfg, data)
        if sessions_dir is None:
            sessions_dir = cfg.paths.sessions_dir
        people_path = cfg.paths.resolve_people_file()
    except Exception:
        cfg = None

    label_speakers_cli(
        sessions_dir, args.session_id, people_path=people_path, cfg=cfg
    )


if __name__ == "__main__":
    _standalone_main()
