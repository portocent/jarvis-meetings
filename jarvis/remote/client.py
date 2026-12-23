"""jarvis-client: send recorded sessions to jarvis-server and follow them.

Recording itself is `jarvis-cli --record-only` (same capture code as always);
at close it calls `hand_off()`, which packs the session and tries to send it.

    jarvis-client push            send every pending session in the outbox
    jarvis-client status          state of your sessions on the server
    jarvis-client open [ID]       open the panel (or one session) in a browser
    jarvis-client agent           loop: push, watch states, notify, purge; asks to record
                                  when another program opens the mic ([client] ask_to_record)

Light: stdlib + httpx (+ ffmpeg on PATH). Never imports torch.
"""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .protocol import MANIFEST_NAME, Manifest, build_manifest, check_session_id
from .settings import ClientSettings, load_client_settings

STATE_NAME = "client_state.json"
Printer = Callable[[str], None]


# ------------------------------------------------------------------ helpers


def client_host() -> str:
    return socket.gethostname().split(".")[0]


def notify(title: str, msg: str) -> None:
    """Desktop notification, best effort."""
    try:
        if platform.system() == "Darwin":
            esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
            subprocess.run(["osascript", "-e",
                            f'display notification "{esc(msg)}" with title "{esc(title)}"'],
                           check=False, timeout=5)
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", "-a", "Jarvis", title, msg], check=False, timeout=5)
    except Exception:
        pass


def read_state(d: Path) -> dict[str, Any]:
    try:
        return json.loads((d / STATE_NAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def write_state(d: Path, **kw: Any) -> dict[str, Any]:
    st = {**read_state(d), **kw}
    tmp = d / f"{STATE_NAME}.tmp"
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(d / STATE_NAME)
    return st


def _headers(s: ClientSettings) -> dict[str, str]:
    return {"Authorization": f"Bearer {s.token}"}


# ------------------------------------------------------------------ packing


def pack(session_dir: Path, sid: str, printer: Printer = print) -> Manifest:
    """WAV → FLAC (lossless, ~half size) + manifest. Removes the WAVs once
    the FLAC is written and verified by size."""
    from ..capture import join_parts

    join_parts(session_dir, sid)  # a recording that crashed after a pause
    for stream in ("mic", "others"):
        wav = session_dir / f"{sid}.{stream}.wav"
        flac = session_dir / f"{sid}.{stream}.flac"
        if not wav.exists() or wav.stat().st_size <= 44:
            continue
        tmp = session_dir / f"{sid}.{stream}.flac.part"
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav),
             "-c:a", "flac", "-compression_level", "5", "-f", "flac", str(tmp)],
            check=True, stdin=subprocess.DEVNULL,
        )
        if tmp.stat().st_size == 0:
            raise RuntimeError(f"empty FLAC for {wav.name}")
        tmp.replace(flac)
        wav.unlink()
        printer(f"🗜️  {wav.name} → {flac.name} ({flac.stat().st_size / 1e6:.1f} MB)")
    meta: dict[str, Any] = {}
    jpath = session_dir / f"{sid}.json"
    if not jpath.exists():
        # Recording crashed before close (no session JSON): send the audio
        # anyway with a minimal JSON so the server can transcribe it.
        import datetime as _dt

        started = _dt.datetime.strptime(sid[8:], "%Y%m%d_%H%M%S").isoformat()
        jpath.write_text(json.dumps({"session_id": sid, "metadata": {
            "started_at": started, "meeting_title": "", "recovered": True},
            "segments": [], "speakers": [], "bookmarks": []}), encoding="utf-8")
        printer(f"🩹 {sid}: no session JSON (interrupted recording); sending the audio anyway")
    if jpath.exists():
        data = json.loads(jpath.read_text(encoding="utf-8"))
        md = data.get("metadata", {}) or {}
        meta = {
            "ended_at": md.get("ended_at", ""),
            "title": md.get("meeting_title", ""),
            "language": md.get("language", ""),
            "mode": md.get("mode", "single"),
            "bookmarks": data.get("bookmarks", []) or [],
            "devices": {k: str(md.get(f"{k}_device", "")) for k in ("mic", "monitor")},
        }
        started = md.get("started_at", "")
    else:
        started = ""
    m = build_manifest(session_dir, session_id=sid, client_host=client_host(),
                       started_at=started, **meta)
    (session_dir / MANIFEST_NAME).write_text(m.to_json(), encoding="utf-8")
    return m


# ------------------------------------------------------------------ sending


def push_one(s: ClientSettings, d: Path, printer: Printer = print) -> dict[str, Any] | None:
    """Upload one packed session. Returns the server's commit reply or None."""
    import httpx

    m = Manifest.from_json((d / MANIFEST_NAME).read_text(encoding="utf-8"))
    base = f"{s.server_url}/api/sessions/{m.session_id}"
    timeout = httpx.Timeout(30.0, write=None, read=120.0)
    with httpx.Client(timeout=timeout, headers=_headers(s)) as http:
        to_send = [f.name for f in m.files]
        for attempt in (1, 2):
            for name in to_send:
                p = d / name
                with open(p, "rb") as fh:
                    r = http.put(f"{base}/files/{name}", content=fh,
                                 headers={"Content-Length": str(p.stat().st_size)})
                r.raise_for_status()
                printer(f"⬆️  {name} ({p.stat().st_size / 1e6:.1f} MB)")
            r = http.post(f"{base}/commit", content=m.to_json().encode(),
                          headers={"Content-Type": "application/json"})
            if r.status_code == 202:
                reply = r.json()
                write_state(d, state="sent", sent_at=time.time(), url=reply.get("url", ""))
                return reply
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if r.status_code == 409 and body.get("files") and attempt == 1:
                to_send = [f.split(":")[0] for f in body["files"]]
                printer(f"↻ resending: {', '.join(to_send)}")
                continue
            raise RuntimeError(f"commit refused ({r.status_code}): {body.get('error') or r.text[:200]}")
    return None


def outbox_sessions(s: ClientSettings) -> list[Path]:
    if not s.outbox_dir.exists():
        return []
    return sorted(p for p in s.outbox_dir.iterdir()
                  if p.is_dir() and p.name.startswith("session_"))


def push_pending(s: ClientSettings, printer: Printer = print) -> int:
    sent = 0
    for d in outbox_sessions(s):
        st = read_state(d)
        if st.get("state") not in (None, "pending", "error"):
            continue
        try:
            if not (d / MANIFEST_NAME).exists():
                newest = max((p.stat().st_mtime for p in d.iterdir()), default=0)
                if not (d / f"{d.name}.json").exists() and time.time() - newest < 600:
                    continue  # still recording (files growing, no session JSON yet)
                pack(d, d.name, printer)
            reply = push_one(s, d, printer)
            if reply:
                sent += 1
                printer(f"✅ {d.name} sent — queue position {reply.get('position') or '?'}")
        except Exception as e:
            write_state(d, state="pending", last_error=str(e)[:300], last_try=time.time())
            printer(f"⏸️  {d.name} not sent yet: {e}")
    return sent


def hand_off(session_dir: Path, sid: str, printer: Printer = print,
             config_path: Path | None = None) -> None:
    """Called by `jarvis-cli --record-only` right after the recording closes."""
    s = load_client_settings(config_path)
    try:
        pack(session_dir, sid, printer)
        write_state(session_dir, state="pending")
    except Exception as e:
        printer(f"❌ Could not pack the session ({e}). Files are kept in {session_dir}.")
        return
    import httpx

    try:
        reply = push_one(s, session_dir, printer)
    except Exception as e:
        write_state(session_dir, state="pending", last_error=str(e)[:300])
        if isinstance(e, httpx.TransportError):
            printer(f"📴 Server not reachable ({e}).")
        else:
            printer(f"⚠️  The server did not accept the session: {e}")
        printer("   The session is safe in the outbox and will be sent automatically "
                "(or run `jarvis-client push`).")
        return
    if reply:
        printer(f"📨 Sent to the server — queue position {reply.get('position') or '?'}")
        if reply.get("url"):
            printer(f"   Follow it at {reply['url']}")


# ------------------------------------------------------------------ status/agent

STEP_ES = {"receive": "recepción", "transcribe": "transcripción", "label": "etiquetado",
           "summarize": "resumen", "export": "obsidian"}
STATE_ES = {"pending": "pendiente", "queued": "en cola", "running": "en curso",
            "waiting": "por etiquetar", "done": "hecho", "skipped": "no aplica",
            "failed": "falló", "stale": "desactualizado"}


def fetch_server_view(s: ClientSettings, origin: str | None = None) -> dict[str, Any]:
    """`{"sessions": [...statuses], "deleted": [ids deleted on the server]}`."""
    import httpx

    params = {"origin": origin} if origin else {}
    r = httpx.get(f"{s.server_url}/api/sessions", params=params, headers=_headers(s), timeout=15)
    r.raise_for_status()
    return r.json()


def fetch_statuses(s: ClientSettings, origin: str | None = None) -> list[dict[str, Any]]:
    return fetch_server_view(s, origin).get("sessions", [])


def phase(st: dict[str, Any]) -> str:
    steps = st.get("steps", {})
    if "failed" in steps.values():
        return "failed"
    if steps.get("label") == "waiting":
        return "label"
    if steps.get("export") == "done" and steps.get("summarize") == "done":
        return "done"
    return "working"


def cmd_status(s: ClientSettings, all_origins: bool) -> int:
    pending = [d.name for d in outbox_sessions(s) if read_state(d).get("state") in (None, "pending", "error")]
    for sid in pending:
        print(f"{sid}  ⏸️  pendiente de envío")
    try:
        rows = fetch_statuses(s, None if all_origins else client_host())
    except Exception as e:
        print(f"📴 server not reachable: {e}")
        return 1
    for st in rows[:30]:
        steps = " · ".join(f"{STEP_ES[k]}: {STATE_ES.get(v, v)}"
                           for k, v in st["steps"].items() if k != "receive")
        flag = {"label": "🏷️ ", "failed": "❌", "done": "✅", "working": "⏳"}[phase(st)]
        print(f"{st['id']}  {flag} {st.get('title') or ''}\n    {steps}")
        if phase(st) == "label":
            print(f"    etiquetar: {st.get('label_url')}")
    return 0


def agent_tick(s: ClientSettings, printer: Printer = print) -> None:
    push_pending(s, printer)
    try:
        view = fetch_server_view(s, client_host())
    except Exception:
        return
    rows = {st["id"]: st for st in view.get("sessions", [])}
    deleted = set(view.get("deleted") or [])
    for d in outbox_sessions(s):
        if d.name in deleted:
            # Deleted from the web panel: the local copy goes too, or it
            # would sit in the outbox forever (it never reaches "done").
            shutil.rmtree(d, ignore_errors=True)
            printer(f"🗑️  removed {d.name} (deleted on the server)")
            continue
        st = rows.get(d.name)
        if st is None:
            continue
        local = read_state(d)
        ph = phase(st)
        if ph != local.get("phase"):
            title = st.get("title") or d.name
            if ph == "label":
                notify("Jarvis — lista para etiquetar", title)
            elif ph == "done":
                notify("Jarvis — reunión procesada", title)
            elif ph == "failed":
                notify("Jarvis — falló un paso", title)
            write_state(d, phase=ph, phase_at=time.time())
        if ph == "done":
            done_at = read_state(d).get("phase_at") or time.time()
            if time.time() - done_at > s.keep_days * 86400:
                shutil.rmtree(d, ignore_errors=True)
                printer(f"🧹 purged {d.name} (processed {s.keep_days}+ days ago)")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="jarvis-client")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("push", help="send pending sessions now")
    st = sub.add_parser("status", help="state of your sessions on the server")
    st.add_argument("--all", action="store_true", help="include sessions from other machines")
    op = sub.add_parser("open", help="open the web panel")
    op.add_argument("session_id", nargs="?")
    ag = sub.add_parser("agent", help="background loop: push, watch, notify, purge")
    ag.add_argument("--once", action="store_true")
    a = p.parse_args(argv)
    s = load_client_settings()
    if not s.token:
        print("❌ No token: set [client] token in config.toml or JARVIS_TOKEN.")
        return 2
    if a.cmd == "push":
        push_pending(s)
        return 0
    if a.cmd == "status":
        return cmd_status(s, a.all)
    if a.cmd == "open":
        url = s.server_url + (f"/session/{check_session_id(a.session_id)}" if a.session_id else "/")
        webbrowser.open(url)
        print(url)
        return 0
    if a.cmd == "agent":
        if s.ask_to_record and not a.once:
            from .. import mic_watch
            mic_watch.start(tuple(s.meeting_windows))
        while True:
            try:
                agent_tick(s)
            except Exception as e:  # keep the agent alive
                print(f"⚠️  agent: {e}")
            if a.once:
                return 0
            time.sleep(max(60, s.poll_minutes * 60))
    return 1


if __name__ == "__main__":
    sys.exit(main())
