"""Tiny client for the Tailscale LocalAPI over tailscaled's unix socket.

Used for: who is calling (whois → login), and this node's IPs / names (for
bind addresses and the Host allowlist). No `tailscale` binary needed.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from pathlib import Path
from typing import Any


class _UnixConn(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float = 3.0) -> None:
        super().__init__("local-tailscaled.sock", timeout=timeout)
        self._path = str(path)

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


class TailscaleAPI:
    def __init__(self, socket_path: Path, cache_s: float = 300) -> None:
        self.socket_path = Path(socket_path)
        self.cache_s = cache_s
        self._whois: dict[str, tuple[float, str | None]] = {}
        self._lock = threading.Lock()

    def available(self) -> bool:
        return self.socket_path.exists()

    def _get(self, path: str) -> Any:
        conn = _UnixConn(self.socket_path)
        try:
            conn.request("GET", path, headers={"Host": "local-tailscaled.sock"})
            r = conn.getresponse()
            body = r.read()
            if r.status != 200:
                raise RuntimeError(f"tailscale localapi {path}: HTTP {r.status}")
            return json.loads(body)
        finally:
            conn.close()

    def status(self) -> dict[str, Any]:
        data = self._get("/localapi/v0/status") or {}
        s = data.get("Self") or {}
        ips = s.get("TailscaleIPs") or []
        return {
            "ips": [ip for ip in ips if ":" not in ip],
            "dns_name": (s.get("DNSName") or "").rstrip("."),
            "host_name": s.get("HostName") or "",
        }

    def login_for(self, ip: str) -> str | None:
        """LoginName of the user owning the node at `ip` (cached), or None."""
        now = time.monotonic()
        with self._lock:
            hit = self._whois.get(ip)
            if hit and now - hit[0] < self.cache_s:
                return hit[1]
        try:
            d = self._get(f"/localapi/v0/whois?addr={ip}:1")
            login = (d.get("UserProfile") or {}).get("LoginName")
        except Exception:
            login = None
        with self._lock:
            self._whois[ip] = (now, login)
        return login
