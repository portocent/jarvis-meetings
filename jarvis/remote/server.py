"""jarvis-server: receives sessions, runs the pipeline queue, serves the web UI.

    jarvis-server [--port N] [--config PATH]
    jarvis-server --init          # print a new random token

Security model (single user, private Tailscale network):
  * listens only on the Tailscale IP(s) and 127.0.0.1;
  * every request must carry an allowed Host header (DNS-rebinding guard);
  * /api/* (the recording client) needs the bearer token;
  * web pages: 127.0.0.1 is the same machine; Tailscale callers must be one
    of `allowed_logins` (default: the owner of this node), checked with
    tailscaled's whois; POSTs must come from the same Origin.
"""

from __future__ import annotations

import argparse
import datetime
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ..config import Config
from .errors import HttpError
from .pipeline import HIGH, SessionBusy, delete_session, session_status
from .protocol import Manifest, ProtocolError, check_file_name, check_session_id, sha256_file
from .settings import ServerSettings, load_server_settings
from .store import ACTIVE, J_QUEUED, J_RUNNING, Store
from .tasks import load_cfg
from .tsapi import TailscaleAPI
from .worker import Worker

STATIC_DIR = Path(__file__).parent / "web" / "static"
USER_ACTIONS = {"transcribe", "summarize", "export", "set_title"}
SID = r"(session_\d{8}_\d{6})"


class App:
    def __init__(self, settings: ServerSettings, cfg_loader=load_cfg) -> None:
        self.settings = settings
        self.cfg_loader = cfg_loader
        self.store = Store(settings.queue_dir / "jarvis.db")
        self.logs_dir = settings.queue_dir / "logs"
        self.ts = TailscaleAPI(settings.tailscale_socket)
        self.allowed_hosts: set[str] = {"localhost", "127.0.0.1", "[::1]"}
        self.allowed_logins = set(settings.allowed_logins)
        self.bind_ips: list[str] = []
        self.worker: Worker | None = None
        from .web.render import Renderer

        self.render = Renderer(self)

    # -- setup ----------------------------------------------------------

    def resolve_network(self) -> None:
        ts_ips: list[str] = []
        last_err: Exception | None = None
        # Wait up to 20 s for tailscaled at boot, but only if we bind to Tailscale.
        tries = 20 if "tailscale" in self.settings.bind else 1
        for attempt in range(tries):
            if self.ts.available():
                try:
                    st = self.ts.status()
                    if st and st.get("ips"):
                        ts_ips = st["ips"]
                        for h in (st["dns_name"], st["host_name"], st["dns_name"].split(".")[0]):
                            if h:
                                self.allowed_hosts.add(h.lower())
                        if not self.allowed_logins and ts_ips:
                            owner = self.ts.login_for(ts_ips[0])
                            if owner:
                                self.allowed_logins.add(owner)
                        last_err = None
                        break
                except Exception as e:
                    last_err = e
            if attempt + 1 < tries:
                time.sleep(1)
        if last_err is not None:
            print(f"⚠️  Tailscale LocalAPI unavailable: {last_err}")

        self.allowed_hosts.update(ts_ips)
        for extra in os.environ.get("JARVIS_ALLOWED_HOSTS", "").split(","):
            if extra.strip():
                self.allowed_hosts.add(extra.strip().lower())
        for b in self.settings.bind:
            if b == "tailscale":
                self.bind_ips.extend(ts_ips)
            else:
                self.bind_ips.append(b)
                self.allowed_hosts.add(b)
        self.bind_ips = list(dict.fromkeys(self.bind_ips))

    def start_worker(self) -> None:
        recovered = self.store.recover_running()
        if recovered:
            print(f"♻️  {len(recovered)} interrupted job(s) back in the queue: {recovered}")
        self._clean_incoming()
        self.worker = Worker(self.store, self.cfg_loader, self.logs_dir,
                             auto_retries=self.settings.auto_retries,
                             gpu_min_free_gb=self.settings.gpu_min_free_gb)
        self.worker.start()

    def incoming_root(self, cfg: Config) -> Path:
        # Same filesystem as the sessions → the final rename is atomic.
        return cfg.paths.sessions_dir / ".incoming"

    def _clean_incoming(self) -> None:
        root = self.incoming_root(self.cfg_loader())
        if not root.exists():
            return
        cutoff = time.time() - 24 * 3600
        for p in root.glob("*/*.part"):
            if p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)

    def public_url(self, host: str = "") -> str:
        if self.settings.public_url:
            return self.settings.public_url
        return f"http://{host}" if host else f"http://127.0.0.1:{self.settings.port}"


class Handler(BaseHTTPRequestHandler):
    server_version = "jarvis-server"
    app: App  # set on the subclass in serve()

    # -- plumbing -------------------------------------------------------

    def log_message(self, fmt: str, *args: Any) -> None:  # quieter access log
        if os.environ.get("JARVIS_ACCESS_LOG"):
            super().log_message(fmt, *args)

    def _host(self) -> str:
        return (self.headers.get("Host") or "").strip().lower()

    def _hostname(self) -> str:
        h = self._host()
        if h.startswith("["):
            return h[: h.find("]") + 1]
        return h.rsplit(":", 1)[0] if ":" in h else h

    def send_bytes(self, status: int, body: bytes, ctype: str,
                   headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status: int, data: Any) -> None:
        self.send_bytes(status, json.dumps(data, ensure_ascii=False).encode(), "application/json")

    def send_html(self, html: str, status: int = 200) -> None:
        self.send_bytes(status, html.encode(), "text/html; charset=utf-8",
                        {"Content-Security-Policy": "default-src 'self'; media-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'"})

    def redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_ranged(self, data: bytes | Path, ctype: str) -> None:
        """Serve bytes/file with HTTP Range support (Safari/iOS audio needs it)."""
        size = data.stat().st_size if isinstance(data, Path) else len(data)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
            if not m or (not m.group(1) and not m.group(2)):
                self.send_bytes(416, b"", "text/plain", {"Content-Range": f"bytes */{size}"})
                return
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:  # suffix range: last N bytes
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end or start >= size:
                self.send_bytes(416, b"", "text/plain", {"Content-Range": f"bytes */{size}"})
                return
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        if isinstance(data, Path):
            with open(data, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        else:
            self.wfile.write(data[start:end + 1])

    def read_body(self, limit: int) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise HttpError(413, "body too large")
        return self.rfile.read(n) if n else b""

    def form(self) -> dict[str, str]:
        body = self.read_body(1 << 20).decode("utf-8", "replace")
        return {k: v[-1] for k, v in urllib.parse.parse_qs(body, keep_blank_values=True).items()}

    # -- auth -------------------------------------------------------------

    def check_host(self) -> None:
        if self._hostname() not in self.app.allowed_hosts:
            raise HttpError(421, f"unknown host {self._host()!r}")

    def require_token(self) -> None:
        expected = self.app.settings.token
        got = self.headers.get("Authorization", "")
        if not expected or not hmac.compare_digest(got.encode(), f"Bearer {expected}".encode()):
            raise HttpError(401, "bad or missing token")

    def require_user(self) -> None:
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1"):
            return
        login = self.app.ts.login_for(ip) if self.app.ts.available() else None
        if not login or login not in self.app.allowed_logins:
            raise HttpError(403, "this Tailscale user is not allowed")

    def require_same_origin(self) -> None:
        origin = self.headers.get("Origin")
        if origin is None:  # some browsers omit it on same-origin form posts
            ref = self.headers.get("Referer", "")
            origin = "/".join(ref.split("/")[:3]) if ref else None
        if not origin or urllib.parse.urlparse(origin).netloc.lower() != self._host():
            raise HttpError(403, "cross-origin request refused")

    # -- dispatch -----------------------------------------------------------

    def do_HEAD(self) -> None:
        self._dispatch("GET")

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def _dispatch(self, method: str) -> None:
        url = urllib.parse.urlsplit(self.path)
        self.query = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
        path = url.path
        try:
            self.check_host()
            for m, pattern, fn, kind in ROUTES:
                if m != method:
                    continue
                match = re.fullmatch(pattern, path)
                if not match:
                    continue
                if kind == "api":
                    self.require_token()
                elif kind in ("web", "post"):
                    self.require_user()
                    if kind == "post":
                        self.require_same_origin()
                fn(self, *match.groups())
                return
            raise HttpError(404, "not found")
        except HttpError as e:
            if path.startswith("/api/"):
                self.send_json(e.status, {"error": e.message})
            else:
                self.send_bytes(e.status, e.message.encode(), "text/plain; charset=utf-8")
        except ProtocolError as e:
            self.send_json(400, {"error": str(e)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # never kill the server thread silently
            import traceback

            traceback.print_exc()
            try:
                self.send_bytes(500, f"internal error: {e}".encode(), "text/plain; charset=utf-8")
            except Exception:
                pass

    # -- client API -----------------------------------------------------------

    def _refuse_deleted(self, sid: str) -> None:
        if self.app.store.is_deleted(sid):
            raise HttpError(410, "this session was deleted on the server")

    def api_put_file(self, sid: str, name: str) -> None:
        check_session_id(sid)
        check_file_name(sid, name)
        self._refuse_deleted(sid)
        cfg = self.app.cfg_loader()
        n = int(self.headers.get("Content-Length") or -1)
        if n < 0:
            raise HttpError(411, "Content-Length required")
        if n > self.app.settings.max_upload_bytes:
            raise HttpError(413, "file too large")
        d = self.app.incoming_root(cfg) / sid
        d.mkdir(parents=True, exist_ok=True)
        part = d / f"{name}.part"
        self._receive_body(part, n)
        part.replace(d / name)
        self.send_json(201, {"ok": True, "name": name, "size": n})

    def _receive_body(self, dest: Path, n: int) -> None:
        """Stream an n-byte request body to `dest` without holding it in memory."""
        left = n
        with open(dest, "wb") as f:
            while left > 0:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            dest.unlink(missing_ok=True)
            raise HttpError(400, "upload truncated")

    def api_commit(self, sid: str) -> None:
        check_session_id(sid)
        m = Manifest.from_json(self.read_body(1 << 20))
        if m.session_id != sid:
            raise ProtocolError("manifest session_id does not match the URL")
        self._refuse_deleted(sid)
        names = {f.name for f in m.files}
        if f"{sid}.json" not in names or not any(n.endswith(".flac") for n in names):
            raise ProtocolError("manifest needs the session JSON and at least one FLAC")
        cfg = self.app.cfg_loader()
        app, store = self.app, self.app.store
        target = cfg.paths.sessions_dir / sid
        incoming = app.incoming_root(cfg) / sid
        known = store.session_origin(sid)
        if target.exists():
            if known and known["origin"] == m.client_host:
                shutil.rmtree(incoming, ignore_errors=True)
                self.send_json(202, self._commit_reply(sid, cfg, already=True))
                return
            raise HttpError(409, "a different session with this id already exists")
        bad = []
        for f in m.files:
            p = incoming / f.name
            if not p.exists():
                bad.append(f"{f.name}: missing")
            elif p.stat().st_size != f.size or sha256_file(p) != f.sha256:
                bad.append(f"{f.name}: checksum mismatch")
        if bad:
            self.send_json(409, {"error": "verification failed", "files": bad})
            return
        free_gb = shutil.disk_usage(cfg.paths.sessions_dir).free / 1024**3
        if free_gb < app.settings.min_free_gb:
            raise HttpError(507, f"only {free_gb:.1f} GB free")
        (incoming / "manifest.json").write_text(m.to_json(), encoding="utf-8")
        os.replace(incoming, target)  # same filesystem: atomic
        store.register_session(sid, m.client_host or "remote")
        store.enqueue(sid, "transcribe", args={"lang": m.language} if m.language else {})
        self.send_json(202, self._commit_reply(sid, cfg))

    def _commit_reply(self, sid: str, cfg: Config, already: bool = False) -> dict[str, Any]:
        queued = self.app.store.jobs(states=(J_QUEUED, J_RUNNING), limit=500)
        pos = next((i + 1 for i, j in enumerate(reversed(queued))
                    if j.session_id == sid), 0)
        return {"status": "queued", "already": already, "position": pos,
                "url": f"{self.app.public_url(self._host())}/session/{sid}"}

    def api_session(self, sid: str) -> None:
        check_session_id(sid)
        cfg = self.app.cfg_loader()
        st = session_status(cfg, self.app.store, sid)
        st["url"] = f"{self.app.public_url(self._host())}/session/{sid}"
        st["label_url"] = f"{self.app.public_url(self._host())}/label/{sid}"
        self.send_json(200, st)

    def api_sessions(self) -> None:
        """Statuses of sessions this client sent (for the agent's notifications)."""
        cfg = self.app.cfg_loader()
        origin = self.query.get("origin", "")
        origins = self.app.store.session_origins()
        active = self.app.store.active_jobs_by_session()
        ids = [s for s, o in origins.items() if not origin or o["origin"] == origin]
        base = self.app.public_url(self._host())
        out = []
        for sid in sorted(ids, reverse=True)[:100]:
            st = session_status(cfg, self.app.store, sid, active.get(sid, []))
            st["url"] = f"{base}/session/{sid}"
            st["label_url"] = f"{base}/label/{sid}"
            out.append(st)
        self.send_json(200, {"version": self.app.store.version(), "sessions": out,
                             "deleted": self.app.store.deleted_sessions(origin or None)})

    def api_health(self) -> None:
        self.send_json(200, {"ok": True, "paused": self.app.store.is_paused()})

    # -- web: pages ------------------------------------------------------------

    def web_panel(self) -> None:
        self.send_html(self.app.render.panel(self.query.get("f", "all")))

    def web_session(self, sid: str) -> None:
        self.send_html(self.app.render.session(sid))

    def web_transcript(self, sid: str) -> None:
        self.send_html(self.app.render.transcript(sid))

    def post_line(self, sid: str) -> None:
        """Save or undo the correction of one transcript line."""
        check_session_id(sid)
        from .web.lines import save_line

        i = save_line(self.app.cfg_loader(), sid, self.form())
        self.redirect(f"/session/{sid}/transcript#l{i}")

    def post_ask(self, sid: str) -> None:
        """Ask the meeting a question; the answer shows on its page."""
        check_session_id(sid)
        from .web.ask import post_ask

        post_ask(self.app.cfg_loader(), sid, self.form())
        self.redirect(f"/session/{sid}#ask")

    def web_queue(self) -> None:
        self.send_html(self.app.render.queue())

    def web_label_inbox(self) -> None:
        self.send_html(self.app.render.label_inbox())

    def web_label(self, sid: str) -> None:
        self.send_html(self.app.render.label(sid))

    def web_vault(self, rel: str) -> None:
        from .web.viewer import serve_vault

        serve_vault(self, urllib.parse.unquote(rel or ""))

    def web_static(self, name: str) -> None:
        p = STATIC_DIR / name
        if not re.fullmatch(r"[a-z0-9_.-]+", name) or not p.is_file():
            raise HttpError(404)
        ctype = {"css": "text/css", "js": "text/javascript", "svg": "image/svg+xml"}.get(
            name.rsplit(".", 1)[-1], "application/octet-stream")
        self.send_bytes(200, p.read_bytes(), ctype, {"Cache-Control": "max-age=300"})

    def web_ui_version(self) -> None:
        self.send_json(200, {"version": self.app.store.version()})

    def web_job_log(self, job_id: str) -> None:
        log = self.app.logs_dir / f"{int(job_id)}.log"
        if not log.exists():
            self.send_bytes(200, b"", "text/plain; charset=utf-8", {"X-Offset": "0"})
            return
        offset = max(0, int(self.query.get("offset", "0") or 0))
        size = log.stat().st_size
        if offset == 0 and size > 200_000:
            offset = size - 200_000
        with open(log, "rb") as f:
            f.seek(min(offset, size))
            data = f.read()
        job = self.app.store.get_job(int(job_id))
        self.send_bytes(200, data, "text/plain; charset=utf-8",
                        {"X-Offset": str(size), "X-Job-State": job.state if job else ""})

    def web_audio(self, sid: str, stream: str) -> None:
        cfg = self.app.cfg_loader()
        from .pipeline import _sdir

        sdir = _sdir(cfg, sid)
        if sdir is None:
            raise HttpError(404)
        from ..commands.sessions import find_session_audio

        p = find_session_audio(cfg, sdir, sid, stream)
        if p is None:
            raise HttpError(404, "no audio")
        ctype = {"wav": "audio/wav", "flac": "audio/flac", "opus": "audio/ogg"}[p.suffix[1:]]
        self.send_ranged(p, ctype)

    def web_clip(self, sid: str, speaker: str, n: str) -> None:
        from .web.labeler import clip_wav

        data = clip_wav(self.app.cfg_loader(), sid, speaker, int(n))
        self.send_ranged(data, "audio/wav")

    # -- web: actions ------------------------------------------------------------

    def post_session_action(self, sid: str) -> None:
        check_session_id(sid)
        f = self.form()
        action = f.get("action", "")
        if action not in USER_ACTIONS:
            raise HttpError(400, "unknown action")
        args: dict[str, Any] = {}
        if action == "set_title":
            args["title"] = f.get("title", "").strip()[:300]
        self.app.store.enqueue(sid, action, requested_by="user", args=args,
                               priority=HIGH if action in ("set_title", "export") else 0)
        self.redirect(f"/session/{sid}")

    def post_session_notes(self, sid: str) -> None:
        """Save the user's notes for a session; the summary reads them."""
        check_session_id(sid)
        from ..pipelines.summarize import NOTES_SUFFIX
        from .pipeline import _sdir

        sdir = _sdir(self.app.cfg_loader(), sid)
        if sdir is None:
            raise HttpError(404, "session not found")
        f = self.form()
        notes = f.get("notes", "").replace("\r\n", "\n").strip()
        if len(notes) > MAX_NOTES_CHARS:
            raise HttpError(413, f"notes too long (max {MAX_NOTES_CHARS:,} characters)")
        path = sdir / f"{sid}{NOTES_SUFFIX}"
        if notes:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(notes + "\n", encoding="utf-8")
            tmp.replace(path)
        else:
            path.unlink(missing_ok=True)
        if f.get("resummarize"):
            self.app.store.enqueue(sid, "summarize", requested_by="user", priority=HIGH)
        self.redirect(f"/session/{sid}")

    def post_import(self) -> None:
        """A recording made elsewhere becomes a session (anarlog's session-ingest).

        The browser sends the file as the raw body, so no multipart parsing.
        Everyone is in one track, so it lands as `others` and gets diarized.
        """
        cfg = self.app.cfg_loader()
        n = int(self.headers.get("Content-Length") or -1)
        if n <= 0:
            raise HttpError(411, "Content-Length required")
        if n > self.app.settings.max_upload_bytes:
            raise HttpError(413, "file too large")
        cfg.paths.sessions_dir.mkdir(parents=True, exist_ok=True)  # a fresh install has none yet
        free_gb = shutil.disk_usage(cfg.paths.sessions_dir).free / 1024**3
        if free_gb < self.app.settings.min_free_gb:
            raise HttpError(507, f"only {free_gb:.1f} GB free")
        lang = self.query.get("lang", "")
        if not re.fullmatch(r"[a-z]{2}", lang):
            raise HttpError(400, "pick a language")
        start = datetime.datetime.now()
        for k in range(60):  # ids are per second: step past a session from the same second
            sid = (start + datetime.timedelta(seconds=k)).strftime("session_%Y%m%d_%H%M%S")
            target = cfg.paths.sessions_dir / sid
            incoming = self.app.incoming_root(cfg) / sid
            if target.exists() or self.app.store.session_origin(sid):
                continue
            try:
                incoming.mkdir(parents=True)  # atomic: claims the id against a parallel import
                break
            except FileExistsError:
                continue
        else:
            raise HttpError(409, "no free session id: try again")
        try:
            upload = incoming / "upload.part"
            self._receive_body(upload, n)
            wav = incoming / f"{sid}.others.wav"
            r = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(upload),
                 "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", str(wav)],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
            )
            upload.unlink(missing_ok=True)
            if r.returncode != 0 or not wav.exists() or wav.stat().st_size <= 44:
                raise HttpError(400, "not an audio file ffmpeg can read")
            meta = {"meeting_title": self.query.get("title", "").strip()[:300],
                    "language": lang, "duration_s": round((wav.stat().st_size - 44) / 32000, 1),
                    "source": "import", "original_name": self.query.get("name", "")[:200]}
            (incoming / f"{sid}.json").write_text(
                json.dumps({"metadata": meta, "segments": []}, ensure_ascii=False), encoding="utf-8")
            os.replace(incoming, target)  # same filesystem: atomic
        except BaseException:
            shutil.rmtree(incoming, ignore_errors=True)
            raise
        self.app.store.register_session(sid, "importado")
        self.app.store.enqueue(sid, "transcribe", requested_by="user", priority=HIGH,
                               args={"lang": lang})
        self.send_json(201, {"url": f"/session/{sid}"})

    def post_voices_learn(self) -> None:
        from .tasks import GLOBAL_SID

        self.app.store.enqueue(GLOBAL_SID, "learn_voices", requested_by="user")
        self.redirect("/label")

    def web_organize(self) -> None:
        self.send_html(self.app.render.organize())

    def post_organize_auto(self) -> None:
        from .tasks import GLOBAL_SID

        self.app.store.enqueue(GLOBAL_SID, "organize", requested_by="user", priority=HIGH)
        self.redirect("/organize")

    def post_organize_assign(self) -> None:
        """Manual picks from the organize page: one set_workstream job each
        (it re-exports the note when the meeting has a summary)."""
        from ..export_obsidian import resolve_paths
        from ..pipelines.workstream import workstream_catalog

        cfg = self.app.cfg_loader()
        hubs = set(workstream_catalog(resolve_paths(cfg).workstreams_dir))
        for key, value in self.form().items():
            m = re.fullmatch(r"ws_(session_\d{8}_\d{6})", key)
            name = value.strip()
            if not m or not name:
                continue
            if name not in hubs:
                raise HttpError(400, f"unknown workstream: {name}")
            self.app.store.enqueue(m.group(1), "set_workstream", requested_by="user",
                                   priority=HIGH, args={"workstream": name})
        self.redirect("/organize")

    def post_organize_create(self) -> None:
        """Create a hub the automatic pass suggested and file its meetings.

        Every field comes edited from the form; the meetings must be a subset
        of that suggestion (stored in the last organize job's result) and the
        project one of the vault's projects."""
        from ..export_obsidian import resolve_paths
        from ..pipelines.workstream import create_workstream_hub
        from .tasks import GLOBAL_SID

        raw = urllib.parse.parse_qs(self.read_body(1 << 20).decode("utf-8", "replace"),
                                    keep_blank_values=True)
        f = {k: v[-1] for k, v in raw.items()}
        last = self.app.store.last_job(GLOBAL_SID, "organize")
        sugg = (last.result.get("suggestions") or []) if last else []
        try:
            w = sugg[int(f.get("n", "-1"))]
        except (ValueError, IndexError):
            raise HttpError(400, "unknown suggestion") from None
        meetings = [m for m in dict.fromkeys(raw.get("meeting", [])) if m in w["meetings"]]
        if not meetings:
            raise HttpError(400, "Marca al menos una reunión.")
        cfg = self.app.cfg_loader()
        paths = resolve_paths(cfg)
        project = f.get("project", "").strip()
        if project and not (paths.projects_dir / f"{project}.md").is_file():
            raise HttpError(400, f"unknown project: {project}")
        name = f.get("name", "").strip()[:80]
        from ..people import load_people, match_existing_person

        catalog = load_people(cfg.paths.resolve_people_file())
        me = (cfg.speakers.me or "").strip()
        people: list[str] = []
        for typed in (p.strip() for p in f.get("core_people", "").split(",")):
            person = match_existing_person(typed, catalog) or (
                me if me and typed.casefold() == me.casefold() else typed)
            if person and person.casefold() not in {x.casefold() for x in people}:
                people.append(person)
        people = people[:12]
        try:
            create_workstream_hub(paths.workstreams_dir, name=name, project=project,
                                  purpose=f.get("purpose", "").strip()[:300],
                                  core_people=people, cadence=f.get("cadence", "").strip()[:40])
        except (ValueError, FileExistsError) as e:
            raise HttpError(400, str(e)) from None
        for sid in meetings:
            check_session_id(sid)
            self.app.store.enqueue(sid, "set_workstream", requested_by="user",
                                   priority=HIGH, args={"workstream": name})
        self.redirect("/organize")

    def post_session_delete(self, sid: str) -> None:
        check_session_id(sid)
        try:
            delete_session(self.app.cfg_loader(), self.app.store, sid)
        except SessionBusy:
            raise HttpError(409, "Hay un trabajo en marcha en esta sesión: cancélalo y vuelve a intentarlo.") from None
        self.redirect("/")

    def post_label(self, sid: str) -> None:
        check_session_id(sid)
        f = self.form()
        names = {k[5:]: v.strip()[:120] for k, v in f.items()
                 if k.startswith("name_") and re.fullmatch(r"name_[A-Za-z0-9_]{1,40}", k)}
        what = f.get("do", "save")
        store = self.app.store
        if what == "skip":
            store.enqueue(sid, "summarize", requested_by="user", priority=HIGH)
        else:
            store.enqueue(sid, "apply_labels", requested_by="user", priority=HIGH,
                          args={"names": names, "then_summarize": what == "save"})
        self.redirect(f"/session/{sid}" if what != "later" else "/label")

    def post_job(self, job_id: str, op: str) -> None:
        jid = int(job_id)
        store = self.app.store
        if op == "cancel":
            store.request_cancel(jid)
        elif op == "up":
            store.move_job(jid, +1)
        elif op == "down":
            store.move_job(jid, -1)
        back = self.headers.get("Referer") or "/queue"
        self.redirect(urllib.parse.urlsplit(back).path or "/queue")

    def post_queue(self, op: str) -> None:
        self.app.store.set_paused(op == "pause")
        self.redirect("/queue")


MAX_NOTES_CHARS = 20_000

ROUTES = [
    ("PUT", rf"/api/sessions/{SID}/files/([A-Za-z0-9_.]+)", Handler.api_put_file, "api"),
    ("POST", rf"/api/sessions/{SID}/commit", Handler.api_commit, "api"),
    ("GET", rf"/api/sessions/{SID}", Handler.api_session, "api"),
    ("GET", r"/api/sessions", Handler.api_sessions, "api"),
    ("GET", r"/api/health", Handler.api_health, "api"),
    ("GET", r"/", Handler.web_panel, "web"),
    ("GET", rf"/session/{SID}", Handler.web_session, "web"),
    ("GET", rf"/session/{SID}/audio/(mic|others)", Handler.web_audio, "web"),
    ("POST", rf"/session/{SID}/action", Handler.post_session_action, "post"),
    ("POST", rf"/session/{SID}/delete", Handler.post_session_delete, "post"),
    ("POST", rf"/session/{SID}/notes", Handler.post_session_notes, "post"),
    ("GET", rf"/session/{SID}/transcript", Handler.web_transcript, "web"),
    ("POST", rf"/session/{SID}/line", Handler.post_line, "post"),
    ("POST", rf"/session/{SID}/ask", Handler.post_ask, "post"),
    ("POST", r"/import", Handler.post_import, "post"),
    ("GET", r"/queue", Handler.web_queue, "web"),
    ("POST", r"/queue/(pause|resume)", Handler.post_queue, "post"),
    ("POST", r"/jobs/(\d+)/(cancel|up|down)", Handler.post_job, "post"),
    ("GET", r"/jobs/(\d+)/log", Handler.web_job_log, "web"),
    ("GET", r"/label", Handler.web_label_inbox, "web"),
    ("GET", r"/organize", Handler.web_organize, "web"),
    ("POST", r"/voices/learn", Handler.post_voices_learn, "post"),
    ("POST", r"/organize/auto", Handler.post_organize_auto, "post"),
    ("POST", r"/organize/assign", Handler.post_organize_assign, "post"),
    ("POST", r"/organize/create", Handler.post_organize_create, "post"),
    ("GET", rf"/label/{SID}", Handler.web_label, "web"),
    ("POST", rf"/label/{SID}", Handler.post_label, "post"),
    ("GET", rf"/label/{SID}/clip/([A-Za-z0-9_]{{1,40}})/(\d{{1,2}})", Handler.web_clip, "web"),
    ("GET", r"/vault/?(.*)", Handler.web_vault, "web"),
    ("GET", r"/static/([A-Za-z0-9_.-]+)", Handler.web_static, "public"),
    ("GET", r"/ui/version", Handler.web_ui_version, "web"),
]


def serve(app: App) -> list[ThreadingHTTPServer]:
    handler = type("BoundHandler", (Handler,), {"app": app})
    servers = []
    for ip in app.bind_ips:
        try:
            srv = ThreadingHTTPServer((ip, app.settings.port), handler)
        except OSError as e:
            print(f"⚠️  cannot listen on {ip}:{app.settings.port}: {e}")
            continue
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True, name=f"http-{ip}").start()
        print(f"🌐 listening on http://{ip}:{app.settings.port}/")
        servers.append(srv)
    return servers


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="jarvis-server")
    p.add_argument("--port", type=int, default=None, help="overrides JARVIS_PORT / [server] port")
    p.add_argument("--config", type=Path, default=None)
    p.add_argument("--init", action="store_true", help="print a new random token and exit")
    a = p.parse_args(argv)
    if a.init:
        print(secrets.token_urlsafe(32))
        return 0
    settings = load_server_settings(a.config, port=a.port)
    if not settings.token:
        print("❌ No token. Set JARVIS_TOKEN (generate one with `jarvis-server --init`).")
        return 2
    app = App(settings)
    app.resolve_network()
    if not app.bind_ips:
        print("❌ Nothing to listen on (no Tailscale IP and no explicit bind).")
        return 2
    print(f"🔐 web users allowed: {', '.join(sorted(app.allowed_logins)) or '(127.0.0.1 only)'}")
    app.start_worker()
    servers = serve(app)
    if not servers:
        return 2
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        for s in servers:
            s.shutdown()
        if app.worker:
            app.worker.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["App", "Handler", "main", "serve", "ACTIVE"]
