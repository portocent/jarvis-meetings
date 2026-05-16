"""Status display en terminal con una línea que se refresca en sitio.

Uso:
    display = StatusDisplay(get_stats=lambda: f"elapsed={...}")
    display.start()
    display.println("📝 hola")       # imprime arriba de la línea de status
    ...
    display.stop()

Si el stdout no es un TTY, degrada a prints normales sin ANSI.
"""

from __future__ import annotations

import sys
import time
from threading import Lock, Thread
from typing import Callable


_ANSI_CLEAR_LINE = "\r\033[K"


class StatusDisplay:
    def __init__(
        self,
        get_status: Callable[[], str],
        interval_s: float = 1.0,
    ) -> None:
        self.get_status = get_status
        self.interval_s = interval_s
        self._lock = Lock()
        self._thread = Thread(target=self._run, daemon=True, name="status-display")
        self._running = False
        self._last_status = ""
        self._is_tty = sys.stdout.isatty()

    def start(self) -> None:
        self._running = True
        if self._is_tty:
            self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._is_tty:
            with self._lock:
                sys.stdout.write(_ANSI_CLEAR_LINE)
                sys.stdout.flush()

    def println(self, msg: str) -> None:
        """Imprime una línea por encima de la status bar y la redibuja."""
        if not self._is_tty:
            print(msg)
            return
        with self._lock:
            sys.stdout.write(_ANSI_CLEAR_LINE)
            sys.stdout.write(msg + "\n")
            self._draw_locked()

    def _draw_locked(self) -> None:
        if not self._running:
            return
        try:
            self._last_status = self.get_status()
        except Exception:
            return
        sys.stdout.write(_ANSI_CLEAR_LINE + self._last_status)
        sys.stdout.flush()

    def _run(self) -> None:
        while self._running:
            with self._lock:
                self._draw_locked()
            time.sleep(self.interval_s)
