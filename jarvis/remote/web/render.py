"""HTML pages (Jinja2, autoescaped). Jinja2 ships with torch in the server image."""

from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..pipeline import STEPS, list_session_ids, session_status
from ..store import ACTIVE, J_QUEUED, J_RUNNING

if TYPE_CHECKING:
    from ..server import App

STEP_LABEL = {
    "receive": "Recepción", "transcribe": "Transcripción", "label": "Etiquetado",
    "summarize": "Resumen", "export": "Obsidian",
}
STATE_LABEL = {
    "pending": "pendiente", "queued": "en cola", "running": "en curso",
    "waiting": "por etiquetar", "done": "hecho", "skipped": "no aplica",
    "failed": "falló", "stale": "desactualizado", "cancelled": "cancelado",
}
JOB_STATE_LABEL = {
    "queued": "en cola", "running": "en curso", "done": "hecho",
    "failed": "falló", "cancelled": "cancelado",
}
ACTION_LABEL = {
    "transcribe": "Transcribir", "apply_labels": "Guardar etiquetas",
    "summarize": "Resumir", "export": "Exportar a Obsidian",
    "set_title": "Cambiar título", "learn_voices": "Aprender voces", "set_workstream": "Asignar workstream",
    "organize": "Organizar reuniones",
}


def _fmt_dt(s: str) -> str:
    if not s:
        return ""
    try:
        d = _dt.datetime.fromisoformat(s)
    except ValueError:
        return s
    return d.strftime("%d-%m %H:%M")


def _fmt_dur(sec: float | int) -> str:
    sec = int(sec or 0)
    if not sec:
        return ""
    h, m = divmod(sec // 60, 60)
    return f"{h}h{m:02d}" if h else f"{m} min"


def _elapsed(started_at: str) -> str:
    if not started_at:
        return ""
    try:
        s = int((_dt.datetime.now() - _dt.datetime.fromisoformat(started_at)).total_seconds())
    except ValueError:
        return ""
    return f"{s // 60}m{s % 60:02d}s"


def _date_from_id(sid: str, fmt: str = "%d-%m %H:%M") -> str:
    try:
        return _dt.datetime.strptime(sid[8:], "%Y%m%d_%H%M%S").strftime(fmt)
    except ValueError:
        return sid


class Renderer:
    def __init__(self, app: App) -> None:
        self.app = app
        self.env = Environment(
            loader=FileSystemLoader(str(Path(__file__).parent / "templates")),
            autoescape=select_autoescape(["html"]),
            trim_blocks=True, lstrip_blocks=True,
        )
        self.env.filters.update(dt=_fmt_dt, dur=_fmt_dur, elapsed=_elapsed, sid_date=_date_from_id)
        self.env.globals.update(
            STEPS=STEPS, STEP_LABEL=STEP_LABEL, STATE_LABEL=STATE_LABEL,
            ACTION_LABEL=ACTION_LABEL, JOB_STATE_LABEL=JOB_STATE_LABEL,
        )

    def _page(self, template: str, **ctx: Any) -> str:
        store = self.app.store
        queued = store.jobs(states=(J_QUEUED,), limit=500)
        running = store.jobs(states=(J_RUNNING,), limit=5)
        ctx.setdefault("nav", "")
        return self.env.get_template(template).render(
            version=store.version(), paused=store.is_paused(),
            gpu_wait=getattr(getattr(self.app, "worker", None), "gpu_wait", ""),
            n_queued=len(queued), running=running[0] if running else None, **ctx,
        )

    def _statuses(self, limit: int = 120) -> list[dict[str, Any]]:
        cfg = self.app.cfg_loader()
        active = self.app.store.active_jobs_by_session()
        return [session_status(cfg, self.app.store, sid, active.get(sid, []))
                for sid in list_session_ids(cfg, limit)]

    # ---- pages ---------------------------------------------------------

    def panel(self, flt: str) -> str:
        rows = self._statuses()
        counts = {
            "label": sum(1 for r in rows if r["steps"]["label"] == "waiting"),
            "running": sum(1 for r in rows if r["active"]),
            "failed": sum(1 for r in rows if "failed" in r["steps"].values()),
        }
        if flt == "label":
            rows = [r for r in rows if r["steps"]["label"] == "waiting"]
        elif flt == "running":
            rows = [r for r in rows if r["active"]]
        elif flt == "failed":
            rows = [r for r in rows if "failed" in r["steps"].values()]
        return self._page("panel.html", rows=rows[:60], flt=flt, counts=counts, nav="panel",
                          lang=(self.app.cfg_loader().whisper.language or "").lower())

    def transcript(self, sid: str) -> str:
        from ...commands.sessions import find_session_audio
        from ..pipeline import _sdir
        from .lines import transcript_context

        cfg = self.app.cfg_loader()
        ctx = transcript_context(cfg, sid)
        sdir = _sdir(cfg, sid)
        audio = [(label, f"/session/{sid}/audio/{s}") for s, label in (("mic", "Tú (mic)"), ("others", "Otros"))
                 if sdir and find_session_audio(cfg, sdir, sid, s)]
        return self._page("transcript.html", s=session_status(cfg, self.app.store, sid), audio=audio, **ctx)

    def session(self, sid: str) -> str:
        cfg = self.app.cfg_loader()
        st = session_status(cfg, self.app.store, sid)
        jobs = self.app.store.jobs(session_id=sid, limit=50)
        from ..pipeline import _sdir

        sdir = _sdir(cfg, sid)
        from ...commands.sessions import find_session_audio

        audio = {s: bool(sdir and find_session_audio(cfg, sdir, sid, s)) for s in ("mic", "others")}
        summary = ""
        if sdir and (sdir / f"{sid}.summary.md").exists():
            summary = (sdir / f"{sid}.summary.md").read_text(encoding="utf-8")[:20000]
        share = None
        if sdir and summary:
            from .share import share_message

            when = _date_from_id(sid, "%Y-%m-%d %H:%M") + (f" · {_fmt_dur(st['duration_s'])}" if st.get("duration_s") else "")
            share = share_message(sdir, sid, st.get("title", ""), when, summary, st.get("language") or "")
        notes_path = sdir / f"{sid}.notes.md" if sdir else None
        notes = notes_path.read_text(encoding="utf-8") if notes_path and notes_path.exists() else ""
        asks = None  # no box until there is a transcript to ask
        if sdir and (sdir / f"{sid}.md").exists():
            from markdown_it import MarkdownIt

            from .ask import load_asks
            from .viewer import link_times

            md = MarkdownIt("commonmark", {"html": False})
            asks = [{**a, "a_html": link_times(md.render(a.get("a", "")))} for a in reversed(load_asks(sdir, sid))]
        return self._page("session.html", s=st, jobs=jobs, audio=audio, summary=summary, share=share,
                          notes=notes, asks=asks, exists=bool(sdir), nav="panel")

    def queue(self) -> str:
        store = self.app.store
        return self._page(
            "queue.html",
            queued=store.jobs(states=(J_QUEUED,), limit=200),
            running_jobs=store.jobs(states=(J_RUNNING,), limit=5),
            history=[j for j in store.jobs(limit=60) if j.state not in ACTIVE][:50],
            nav="queue",
        )

    def label_inbox(self) -> str:
        rows = [r for r in self._statuses() if r["steps"]["label"] == "waiting"]
        rows.sort(key=lambda r: r["id"])  # oldest first
        from ...voiceid import VoiceStore, _store_dir
        from ..tasks import GLOBAL_SID

        cfg = self.app.cfg_loader()
        n_voices = len(VoiceStore(_store_dir(cfg)).load().entries)
        store = self.app.store
        learning = [j for j in store.jobs(states=ACTIVE, session_id=GLOBAL_SID, limit=10)
                    if j.action == "learn_voices"]
        return self._page("label_inbox.html", rows=rows, nav="label", n_voices=n_voices,
                          learning=learning, last_learn=store.last_job(GLOBAL_SID, "learn_voices"))

    def organize(self) -> str:
        from ...pipelines.workstream import organize_overview
        from ..tasks import GLOBAL_SID

        cfg = self.app.cfg_loader()
        error, ov = "", {"hubs": {}, "unassigned": []}
        ws_rel, projects = "", []
        try:
            from ...export_obsidian import resolve_paths

            ov = organize_overview(cfg)
            paths = resolve_paths(cfg)
            vault = Path(cfg.export.obsidian.vault_path).expanduser()
            ws_rel = paths.workstreams_dir.relative_to(vault).as_posix()
            if paths.projects_dir.is_dir():
                projects = sorted(p.stem for p in paths.projects_dir.glob("*.md"))
        except Exception as e:  # noqa: BLE001  (vault missing/misconfigured)
            error = str(e)
        from ...people import load_people, match_existing_person

        people = load_people(cfg.paths.resolve_people_file())
        catalog = [{"name": p.canonical, "aliases": p.aliases}
                   for p in people.values() if p.canonical]
        me = (cfg.speakers.me or "").strip()  # you are never in people.toml
        if me and not match_existing_person(me, people):
            catalog.append({"name": me, "aliases": []})
        catalog.sort(key=lambda x: x["name"].lower())
        store = self.app.store
        busy = store.jobs(states=ACTIVE, session_id=GLOBAL_SID, limit=10)
        pending = {j.session_id for j in store.jobs(states=ACTIVE, limit=500)
                   if j.action == "set_workstream"}
        last = store.last_job(GLOBAL_SID, "organize")
        return self._page("organize.html", hubs=ov["hubs"], unassigned=ov["unassigned"],
                          organizing=[j for j in busy if j.action == "organize"], pending=pending,
                          last=last, error=error, ws_rel=ws_rel, nav="organize",
                          outcomes=(last.result.get("outcomes") or {}) if last else {},
                          suggestions=[
                              (i, {**w, "core_people": [match_existing_person(n, people) or n
                                                        for n in w.get("core_people", [])]})
                              for i, w in enumerate((last.result.get("suggestions") or []) if last else [])
                              if w["name"] not in ov["hubs"]],
                          people_catalog=catalog,
                          titles={r.session_id: r.title for r in ov["unassigned"]},
                          projects=projects)

    def label(self, sid: str) -> str:
        from .labeler import label_context

        cfg = self.app.cfg_loader()
        ctx = label_context(cfg, sid)
        st = session_status(cfg, self.app.store, sid)
        return self._page("label.html", s=st, **ctx, nav="label")
