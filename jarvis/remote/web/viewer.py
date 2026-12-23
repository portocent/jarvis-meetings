"""Read-only Obsidian vault viewer: tree, notes with wikilinks, backlinks, search.

Raw HTML inside notes is escaped (markdown-it `html=False`); every path is
resolved and must stay inside the vault.
"""

from __future__ import annotations

import html
import re
import threading
import time
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..server import Handler

WIKILINK = re.compile(r"(!?)\[\[([^\]\|#]+)?(#[^\]\|]*)?(?:\|([^\]]*))?\]\]")
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"}
RAW_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".svg": "image/svg+xml", ".pdf": "application/pdf",
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".wav": "audio/wav", ".md": "text/plain; charset=utf-8",
}
RESCAN_S = 60


class VaultIndex:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.by_name: dict[str, Path] = {}     # lower-case stem / file name → path
        self.by_rel: dict[str, Path] = {}      # lower-case relative path (no .md) → path
        self.backlinks: dict[Path, set[Path]] = {}
        self.files: list[Path] = []
        self.scanned = 0.0

    def scan(self) -> None:
        files, by_name, by_rel = [], {}, {}
        for p in sorted(self.root.rglob("*")):
            rel = p.relative_to(self.root)
            if any(part.startswith(".") for part in rel.parts) or not p.is_file():
                continue
            files.append(p)
            by_name.setdefault(p.name.lower(), p)
            if p.suffix == ".md":
                by_name.setdefault(p.stem.lower(), p)
                by_rel[str(rel.with_suffix("")).lower()] = p
        self.files, self.by_name, self.by_rel = files, by_name, by_rel
        back: dict[Path, set[Path]] = {}
        for p in files:
            if p.suffix != ".md":
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for m in WIKILINK.finditer(text):
                target = self.resolve(m.group(2) or "")
                if target and target != p:
                    back.setdefault(target, set()).add(p)
        self.backlinks = back
        self.scanned = time.monotonic()

    def resolve(self, name: str) -> Path | None:
        name = name.strip()
        if not name:
            return None
        key = name.lower().removesuffix(".md")
        return self.by_rel.get(key) or self.by_name.get(key) or self.by_name.get(
            name.lower().split("/")[-1]
        )

    def url(self, p: Path) -> str:
        return "/vault/" + urllib.parse.quote(str(p.relative_to(self.root)))

    def raw_url(self, p: Path) -> str:
        return "/vault/_raw/" + urllib.parse.quote(str(p.relative_to(self.root)))


_indexes: dict[Path, VaultIndex] = {}
_lock = threading.Lock()


def get_index(root: Path) -> VaultIndex:
    with _lock:
        idx = _indexes.get(root)
        if idx is None:
            idx = _indexes[root] = VaultIndex(root)
        if time.monotonic() - idx.scanned > RESCAN_S:
            idx.scan()
        return idx


def split_frontmatter(text: str) -> tuple[list[tuple[str, str]], str]:
    if not text.startswith("---\n"):
        return [], text
    end = text.find("\n---", 4)
    if end < 0:
        return [], text
    fm, body = text[4:end], text[end + 4:].lstrip("\n")
    rows = []
    for line in fm.splitlines():
        if ":" in line and not line.startswith((" ", "-")):
            k, v = line.split(":", 1)
            rows.append((k.strip(), v.strip()))
        elif line.strip().startswith("-") and rows:
            rows[-1] = (rows[-1][0], (rows[-1][1] + " " + line.strip()).strip())
    return rows, body


def render_note(idx: VaultIndex, path: Path) -> tuple[list[tuple[str, str]], str]:
    from markdown_it import MarkdownIt

    text = path.read_text(encoding="utf-8", errors="replace")
    fm, body = split_frontmatter(text)

    def wl(m: re.Match) -> str:
        embed, name, anchor, alias = m.group(1), m.group(2) or "", m.group(3) or "", m.group(4)
        target = idx.resolve(name) if name else path
        label = (alias or name or anchor.lstrip("#")).replace("[", "(").replace("]", ")")
        if target is None:
            return f"\u27e6missing:{label}\u27e7"
        if embed and target.suffix.lower() in IMAGE_EXT:
            return f"![{label}]({idx.raw_url(target)})"
        frag = "#" + urllib.parse.quote(anchor[1:].strip().lower().replace(" ", "-")) if anchor else ""
        link = idx.url(target) if target.suffix == ".md" else idx.raw_url(target)
        return f"[{label}]({link}{frag})"

    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)  # Jarvis managed-block markers
    # Obsidian callouts: "> [!summary] Title" → bold heading inside the quote.
    body = re.sub(r"^(>[ \t]*)\[!(\w+)\][+-]?[ \t]*(.*)$",
                  lambda m: f"{m.group(1)}**{m.group(3) or m.group(2).capitalize()}**",
                  body, flags=re.M)
    out = md.render(WIKILINK.sub(wl, body))
    out = re.sub("\u27e6missing:(.*?)\u27e7",
                 lambda m: f'<span class="wikilink missing">{m.group(1)}</span>', out)
    out = out.replace("<li>[ ] ", '<li>☐ ').replace("<li>[x] ", "<li>☑ ")
    return fm, out


def _safe(idx: VaultIndex, rel: str) -> Path:
    from ..errors import HttpError

    p = (idx.root / rel).resolve()
    if p != idx.root and idx.root not in p.parents:
        raise HttpError(404)
    if any(part.startswith(".") for part in p.relative_to(idx.root).parts):
        raise HttpError(404)
    return p


def _tree(idx: VaultIndex, current: Path | None) -> str:
    """Nested list of folders and notes (folders collapsed except the open one)."""
    tree: dict[str, Any] = {}
    for p in idx.files:
        if p.suffix != ".md":
            continue
        node = tree
        for part in p.relative_to(idx.root).parts[:-1]:
            node = node.setdefault(part + "/", {})
        node[p.name] = p
    open_parts = set()
    if current is not None:
        rel = current.relative_to(idx.root)
        acc = ""
        for part in rel.parts[:-1]:
            acc += part + "/"
            open_parts.add(acc)

    def walk(node: dict, prefix: str) -> str:
        items = []
        for k in sorted(node, key=lambda k: (not k.endswith("/"), k.lower())):
            v = node[k]
            if k.endswith("/"):
                path = prefix + k
                op = " open" if path in open_parts else ""
                items.append(f"<li><details{op}><summary>{html.escape(k[:-1])}</summary>"
                             f"<ul>{walk(v, path)}</ul></details></li>")
            else:
                cls = ' class="on"' if v == current else ""
                items.append(f'<li><a{cls} href="{html.escape(idx.url(v))}">'
                             f"{html.escape(k.removesuffix('.md'))}</a></li>")
        return "".join(items)

    return f"<ul>{walk(tree, '')}</ul>"


_TS_CODE = re.compile(r"(?:<code>)?\[(\d+):([0-5]\d):([0-5]\d)\](?:</code>)?")  # notes: in code; answers: plain


def note_audio(cfg, fm: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """`(label, url)` of each audio track of the meeting a note belongs to (its `session_id`)."""
    from ...commands.sessions import find_session_audio
    from ..pipeline import _sdir
    from ..protocol import SESSION_ID_RE

    sid = dict(fm).get("session_id", "").strip("\"'")
    sdir = _sdir(cfg, sid) if SESSION_ID_RE.match(sid) else None
    return [(label, f"/session/{sid}/audio/{s}") for s, label in (("mic", "Tú (mic)"), ("others", "Otros"))
            if sdir and find_session_audio(cfg, sdir, sid, s)]


def link_times(body_html: str) -> str:
    """Make each transcript time `[HH:MM:SS]` a link that plays the meeting from there."""
    def link(m: re.Match) -> str:
        t = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        return f'<a href="#" class="ts" data-t="{t}" title="Escuchar desde aquí">{m.group(0)}</a>'
    return _TS_CODE.sub(link, body_html)


def serve_vault(h: Handler, rel: str) -> None:
    from ..errors import HttpError

    cfg = h.app.cfg_loader()
    root = Path(cfg.export.obsidian.vault_path).expanduser()
    if not root.is_dir():
        raise HttpError(404, f"vault not found at {root}")
    idx = get_index(root)
    render = h.app.render

    if rel.startswith("_raw/"):
        p = _safe(idx, rel[5:])
        if not p.is_file():
            raise HttpError(404)
        h.send_ranged(p, RAW_TYPES.get(p.suffix.lower(), "application/octet-stream"))
        return
    if rel == "_search":
        q = (h.query.get("q") or "").strip()
        hits = []
        if q:
            ql = q.lower()
            for p in idx.files:
                if p.suffix != ".md":
                    continue
                try:
                    text = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                pos = text.lower().find(ql)
                if pos >= 0 or ql in p.stem.lower():
                    snippet = text[max(0, pos - 80): pos + 120] if pos >= 0 else ""
                    hits.append({"url": idx.url(p), "name": p.stem,
                                 "folder": str(p.parent.relative_to(idx.root)), "snippet": snippet})
                if len(hits) >= 60:
                    break
        h.send_html(render._page("vault.html", nav="vault", tree=_tree(idx, None), q=q,
                                 hits=hits, mode="search"))
        return

    target = _safe(idx, rel) if rel else root / "Index.md"
    if target.is_dir():
        target = target / "Index.md" if (target / "Index.md").exists() else None
    if target is None or not target.is_file():
        h.send_html(render._page("vault.html", nav="vault", tree=_tree(idx, None),
                                 mode="empty", q=""))
        return
    if target.suffix != ".md":
        h.send_ranged(target, RAW_TYPES.get(target.suffix.lower(), "application/octet-stream"))
        return
    fm, body_html = render_note(idx, target)
    audio = note_audio(cfg, fm)
    if audio:
        body_html = link_times(body_html)
    back = sorted(idx.backlinks.get(target, set()), key=lambda p: p.stem.lower())
    h.send_html(render._page(
        "vault.html", nav="vault", tree=_tree(idx, target), mode="note", q="",
        name=target.stem, folder=str(target.parent.relative_to(idx.root)),
        frontmatter=fm, body=body_html, audio=audio,
        backlinks=[{"url": idx.url(p), "name": p.stem} for p in back],
    ))
