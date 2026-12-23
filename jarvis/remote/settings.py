"""`[server]` / `[client]` settings, read from the same config.toml as Jarvis.

Precedence (highest first): CLI flag > environment variable > config.toml >
default. Stdlib only (the client imports it).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..configfile import load_config_file

DEFAULT_PORT = 8765


def _path(v: Any) -> Path:
    return Path(str(v)).expanduser()


@dataclass
class ServerSettings:
    bind: list[str] = field(default_factory=lambda: ["tailscale", "127.0.0.1"])
    port: int = DEFAULT_PORT
    token: str = ""
    queue_dir: Path = field(default_factory=lambda: Path.home() / "Jarvis_Queue")
    allowed_logins: list[str] = field(default_factory=list)
    min_free_gb: float = 5.0
    # Transcriptions wait while the GPU has less free VRAM than this (another
    # program is using it). A 39-min meeting peaks at 7.4 GiB in series and
    # 8.2 GiB with the diarization alongside the ASR (which the runner only
    # does with 8.5 GiB free). Qwen3-ASR halves its batch when short, so 6 is
    # enough. 0 = never wait.
    gpu_min_free_gb: float = 6.0
    auto_retries: int = 1
    tailscale_socket: Path = Path("/var/run/tailscale/tailscaled.sock")
    max_upload_bytes: int = 2 * 1024**3
    # Public base URL shown in links/notifications (e.g. http://pc:8765).
    public_url: str = ""


@dataclass
class ClientSettings:
    server_url: str = f"http://127.0.0.1:{DEFAULT_PORT}"
    token: str = ""
    outbox_dir: Path = field(default_factory=lambda: Path.home() / "Jarvis_Outbox")
    keep_days: int = 7
    poll_minutes: int = 5
    ask_to_record: bool = True  # the agent asks when another program opens the mic
    meeting_windows: list[str] = field(default_factory=list)  # more meeting windows (title or class)


def _section(name: str, config_path: Path | None) -> dict[str, Any]:
    data, _ = load_config_file(config_path)
    sec = data.get(name) or {}
    return sec if isinstance(sec, dict) else {}


def load_server_settings(
    config_path: Path | None = None, port: int | None = None
) -> ServerSettings:
    s = ServerSettings()
    sec = _section("server", config_path)
    if "bind" in sec:
        b = sec["bind"]
        s.bind = [str(x) for x in (b if isinstance(b, list) else [b])]
    if "port" in sec:
        s.port = int(sec["port"])
    if "token" in sec:
        s.token = str(sec["token"])
    if "queue_dir" in sec:
        s.queue_dir = _path(sec["queue_dir"])
    if "allowed_logins" in sec:
        s.allowed_logins = [str(x) for x in sec["allowed_logins"]]
    for key in ("min_free_gb", "gpu_min_free_gb"):
        if key in sec:
            setattr(s, key, float(sec[key]))
    for key in ("auto_retries", "max_upload_bytes"):
        if key in sec:
            setattr(s, key, int(sec[key]))
    if "tailscale_socket" in sec:
        s.tailscale_socket = _path(sec["tailscale_socket"])
    if "public_url" in sec:
        s.public_url = str(sec["public_url"]).rstrip("/")

    env = os.environ
    if env.get("JARVIS_PORT"):
        s.port = int(env["JARVIS_PORT"])
    if env.get("JARVIS_TOKEN"):
        s.token = env["JARVIS_TOKEN"]
    if env.get("JARVIS_QUEUE_DIR"):
        s.queue_dir = _path(env["JARVIS_QUEUE_DIR"])
    if env.get("JARVIS_BIND"):
        s.bind = [x.strip() for x in env["JARVIS_BIND"].split(",") if x.strip()]
    if port is not None:
        s.port = port
    return s


def load_client_settings(config_path: Path | None = None) -> ClientSettings:
    c = ClientSettings()
    sec = _section("client", config_path)
    if "server_url" in sec:
        c.server_url = str(sec["server_url"]).rstrip("/")
    if "token" in sec:
        c.token = str(sec["token"])
    if "outbox_dir" in sec:
        c.outbox_dir = _path(sec["outbox_dir"])
    for key in ("keep_days", "poll_minutes"):
        if key in sec:
            setattr(c, key, int(sec[key]))
    if "ask_to_record" in sec:
        c.ask_to_record = bool(sec["ask_to_record"])
    if "meeting_windows" in sec:
        w = sec["meeting_windows"]
        c.meeting_windows = [str(x) for x in (w if isinstance(w, list) else [w])]
    env = os.environ
    if env.get("JARVIS_SERVER_URL"):
        c.server_url = env["JARVIS_SERVER_URL"].rstrip("/")
    if env.get("JARVIS_TOKEN"):
        c.token = env["JARVIS_TOKEN"]
    return c
