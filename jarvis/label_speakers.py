"""Etiqueta interactiva de speakers vía CLI con `rich` + `ffplay`.

Flujo de uso:
    ./jarvis_dual --label-speakers session_20260519_093222

    1. Lista los SPEAKER_XX detectados con stats (segs, talk time, sample text).
    2. Seleccionás uno → ves top-10 fragmentos por duración (los más largos
       suelen ser monólogos limpios, los mejores para identificar voz).
    3. Reproducís cada fragmento (slice del WAV vía ffplay, sin temp files).
    4. Cuando lo identificás, `name Juan` lo guarda al `<session>.speakers.toml`
       y volvés a la lista.
    5. Al salir, ofrece correr `--re-finalize` automáticamente para regenerar
       MD/TXT/SRT con los nombres reales.

Diseño:
    - Source of truth: `<session>.json` (segments crudos con SPEAKER_XX).
    - Output: `<session>.speakers.toml` (mapping editado incrementalmente; se
      guarda en cada `name`, no solo al salir, así nunca perdés trabajo).
    - WAV usado: `others.wav` para SPEAKER_XX (rol others); `mic.wav` si
      alguna vez se etiqueta el rol you (no aparece en el listado hoy: el
      mic ya tiene speaker "you" implícito sin SPEAKER_XX).
    - No requiere deps nuevas: `rich` ya viene con .venv, `ffplay` viene con
      ffmpeg que es dep transitiva del proyecto (capture usa pulse + ffmpeg).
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


# Caracteres invisibles que algunos terminales (Ghostty, WSL, copy-paste
# desde Windows) inyectan al hacer Enter o pegar texto. Los limpiamos antes
# de matchear comandos para no frustrar al usuario con "comando no reconocido"
# cuando en realidad tipeó algo válido.
_CONTROL_CHARS_RX = "".join(chr(c) for c in range(32) if c not in (9,)) + chr(127)


def _sanitize(s: str) -> str:
    """Limpia control chars (incluido \\r de CRLF) y normaliza whitespace."""
    if not s:
        return ""
    for ch in _CONTROL_CHARS_RX:
        s = s.replace(ch, "")
    return s.strip()


def _ensure_cooked_tty() -> "tuple[int, list] | None":
    """Pone el TTY en modo `cooked` (ICRNL + ICANON + ECHO).

    Problema observado en Ghostty/Wayland+Hyprland: alguno de los imports
    pesados del CLI (probablemente sounddevice/portaudio al inicializar el
    backend de audio, o torch/cudnn al cargar simbolos CUDA) modifica
    iflag/lflag del stdin y deja `\\r` sin traducirse a `\\n`. Como síntoma,
    Enter aparece como `^M` y los inputs llegan con `\\r` colgando.

    Forzamos el modo canonical aquí (al inicio del TUI) y guardamos el
    estado original para restaurarlo al salir. Usamos termios (stdlib)
    en vez de `stty sane` para preservar settings custom del usuario.

    Returns:
        `(fd, old_attrs)` para pasar a `_restore_tty()`, o `None` si stdin
        no es un TTY (caso típico: pipe, CI, redirect).
    """
    if not sys.stdin.isatty():
        return None
    try:
        import termios
    except ImportError:
        # Windows nativo (no Cygwin/WSL) no tiene termios. El bug del CRLF
        # no aplica ahí tampoco, así que no-op.
        return None
    try:
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        # Copiamos para no mutar el original que vamos a restaurar.
        new = termios.tcgetattr(fd)
        # iflag: habilitar ICRNL (\\r → \\n al leer del TTY).
        new[0] |= termios.ICRNL
        # lflag: habilitar ICANON (line buffering) + ECHO (que el char tipeado
        # se vea) + ECHOE (backspace borra char) + ECHOK (kill borra línea).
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
        # Cualquier error (TTY no soportado, permisos, etc.) lo ignoramos.
        # En el peor caso el usuario sigue viendo el ^M pero el flujo funciona
        # igual gracias al _sanitize().
        return None


def _restore_tty(state: "tuple[int, list] | None") -> None:
    """Restaura los atributos originales del TTY guardados por `_ensure_cooked_tty`."""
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
    """Vista agregada de un speaker dentro de una sesión."""

    id: str                              # "SPEAKER_02", "SPEAKER_UNKNOWN", "you"
    role: str                            # "you" | "others"
    n_segments: int = 0
    talk_time_s: float = 0.0
    word_count: int = 0
    segments: list[dict] = field(default_factory=list)
    current_name: str = ""               # mapping existente en speakers.toml


# ---------- Lectura del estado de la sesión ----------


def load_session(
    sessions_root: Path, session_id: str
) -> tuple[dict, Path, Path, Path | None, Path | None]:
    """Carga JSON + paths a mic/others.wav (cualquiera puede ser None).

    `sessions_root` es el directorio padre (típicamente `cfg.paths.sessions_dir`).
    El directorio real de la sesión se resuelve dinámicamente para soportar
    layouts nested (default) + legacy plano.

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
    """Agrupa segments por `speaker_id`. Devuelve ordenados por talk time desc.

    Skipea el rol `you` (mic): no se etiqueta porque ya sabemos quién sos.
    Si alguna vez querés agregarle un alias, se puede extender; hoy lo
    omitimos del listado para simplificar la UX.
    """
    by_id: dict[str, SpeakerInfo] = {}
    for seg in data.get("segments", []):
        role = seg.get("speaker", "others")
        if role == "you":
            continue  # no se etiqueta el mic
        sid = seg.get("speaker_id") or "SPEAKER_UNKNOWN"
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
    """Top N fragmentos por duración (más largos = mejores para identificar)."""
    return sorted(
        segments,
        key=lambda s: -(float(s.get("end", 0)) - float(s.get("start", 0))),
    )[:n]


# ---------- speakers.toml: read/write incremental ----------


def read_speakers_toml(path: Path) -> dict[str, str]:
    """Lee el mapping actual del toml (vacío si no existe / inválido)."""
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
    """Reescribe el toml con el mapping actualizado, ordenado por talk time."""
    lines = [
        "# Mapping de SPEAKER_XX → nombre real para esta sesión.",
        "# Editado interactivamente con `--label-speakers`.",
        "# Regenerá los outputs derivados con:",
        f"#     jarvis --re-finalize {session_id}",
        "# El JSON conserva los IDs crudos como source of truth.",
        "",
        "[speakers]",
    ]
    for sp in sorted(speakers, key=lambda s: -s.talk_time_s):
        name = mapping.get(sp.id, "")
        comment = f"  # {sp.n_segments} segmentos, {sp.talk_time_s / 60:.1f} min hablados"
        # TOML escape: comillas dobles dentro del valor las escapamos.
        name_escaped = name.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{sp.id} = "{name_escaped}"{comment}')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------- Playback (ffplay subprocess) ----------


def play_segment(wav: Path, start: float, end: float, console: Console) -> None:
    """Reproduce el slice [start, end] del WAV.

    Controles:
        - Enter (cualquier tecla + Enter): cortar el playback y volver al prompt.
        - Ctrl+C: idem (mata el ffplay child).
        - Sin input: termina solo cuando el audio acaba.

    Implementación:
        Lanza ffplay con `Popen` (no bloqueante) y poll-ea stdin con
        `select` cada 200 ms. Esto permite:
        - Interrumpir antes de tiempo sin matar la app (key UX para
          etiquetar speakers donde ya identificás la voz en 2-3 s y
          querés saltar al siguiente).
        - No dejar threads fantasma bloqueados en stdin si el audio
          termina solo (problema típico del workaround con threading).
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
        f"[dim]  ▶  Reproduciendo ({dur:.1f}s)... "
        "[bold]Enter[/] para cortar[/]"
    )
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        console.print(
            "[red]❌ ffplay no encontrado. Instalalo con tu package manager "
            "(viene en el paquete `ffmpeg`).[/]"
        )
        return

    try:
        # Poll stdin + proc.poll() hasta que: a) audio termina, o b) usuario
        # presiona Enter (o cualquier tecla seguida de Enter).
        while proc.poll() is None:
            try:
                readable, _, _ = select.select([sys.stdin], [], [], 0.2)
            except (OSError, ValueError):
                # stdin no es select-able (caso raro: redirected, etc.).
                # Caemos a wait bloqueante.
                proc.wait()
                break
            if readable:
                # Consumimos la línea para no dejarla en buffer del próximo prompt.
                try:
                    sys.stdin.readline()
                except (OSError, EOFError):
                    pass
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                console.print("[dim]  (cortado)[/]")
                break
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
        console.print("[dim]  (cortado con Ctrl+C)[/]")
    finally:
        # Re-asegurar modo cooked: ffplay puede haber tocado el TTY al
        # capturar teclas (q para quit, etc.).
        _ensure_cooked_tty()


# ---------- Loop interactivo ----------


def _fmt_time(s: float) -> str:
    """Formato HH:MM:SS o MM:SS."""
    s = int(s)
    h = s // 3600
    m = (s % 3600) // 60
    sec = s % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"


class Labeler:
    """Estado del flujo interactivo de etiquetado."""

    def __init__(
        self,
        console: Console,
        sessions_root: Path,
        session_id: str,
    ) -> None:
        self.console = console
        self.session_id = session_id
        self.sessions_root = sessions_root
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

        # Metadata útil para mostrar.
        md = self.data.get("metadata", {}) or {}
        self.duration_s = float(md.get("duration_s", 0.0))
        self.language = md.get("language", "?")

    def run(self) -> None:
        if not self.speakers:
            self.console.print(
                "[yellow]⚠️  No hay speakers etiquetables (rol 'others') en esta "
                "sesión.[/]"
            )
            return
        if self.others_wav is None and any(sp.role == "others" for sp in self.speakers):
            self.console.print(
                f"[yellow]⚠️  No encontré `{self.session_id}.others.wav` en "
                f"{self.session_dir}; no vas a poder reproducir fragmentos. "
                f"Podés seguir asignando nombres a ciegas si conocés a los "
                f"speakers por contexto.[/]\n"
            )
        try:
            self._main_loop()
        except (KeyboardInterrupt, EOFError):
            self.console.print("\n[dim]Salida con Ctrl+C.[/]")
        self._on_quit()

    # ----- Vistas -----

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
                    "\n[bold]Comandos disponibles:[/]\n"
                    f"  [cyan]1-{len(self.speakers)}[/]   seleccionar speaker para etiquetar\n"
                    "  [cyan]q[/]      salir (te ofrece re-finalize si etiquetaste algo)\n"
                    "  [cyan]?[/]      mostrar esta ayuda\n"
                )
                continue
            if cmd.isdigit():
                idx = int(cmd)
                if 1 <= idx <= len(self.speakers):
                    self._handle_speaker(self.speakers[idx - 1])
                    continue
                self.console.print(
                    f"[red]Speaker {idx} fuera de rango (válidos: 1-{len(self.speakers)}).[/]"
                )
                continue
            self.console.print(
                f"[red]Comando no reconocido: '{cmd}'[/]  "
                f"[dim](usá [bold]1-{len(self.speakers)}[/], [bold]q[/] o [bold]?[/] para ayuda)[/]"
            )

    def _show_speaker_table(self) -> None:
        named = sum(1 for sp in self.speakers if sp.current_name)
        pending = len(self.speakers) - named
        # Color del progreso: verde si todos asignados, amarillo si parcial,
        # gris si ninguno.
        if named == len(self.speakers):
            progress_style = "bold green"
        elif named > 0:
            progress_style = "bold yellow"
        else:
            progress_style = "dim"
        title = (
            f"📂 {self.session_id}  "
            f"({_fmt_time(self.duration_s)}, lang={self.language}, "
            f"[{progress_style}]{named}/{len(self.speakers)} con nombre[/])"
        )
        table = Table(title=title, title_justify="left", show_lines=False)
        table.add_column("", justify="center", width=2)  # check column
        table.add_column("N", justify="right", style="dim")
        table.add_column("Speaker")
        table.add_column("Talk", justify="right")
        table.add_column("Segs", justify="right")
        table.add_column("Words", justify="right")
        table.add_column("Estado")
        table.add_column("Sample text", max_width=60)
        for i, sp in enumerate(self.speakers, 1):
            sample = ""
            if sp.segments:
                # Primer segmento "razonable" (>2 palabras) como muestra.
                for seg in sp.segments:
                    text = seg.get("text", "").strip()
                    if len(text.split()) >= 3:
                        sample = text[:60]
                        break
                if not sample and sp.segments:
                    sample = sp.segments[0].get("text", "")[:60]

            # Estilizado condicional: filas asignadas en verde + check,
            # pendientes en blanco normal con sample en gris tenue.
            if sp.current_name:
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
        # Resumen del progreso debajo de la tabla.
        if named > 0 and pending > 0:
            self.console.print(
                f"\n[{progress_style}]{named} asignados[/], "
                f"[bold]{pending} pendientes[/]."
            )
        elif named == len(self.speakers):
            self.console.print(
                f"\n[bold green]✓ Todos los speakers tienen nombre.[/]  "
                "[dim]Salí con [bold]q[/] para aplicar el mapping.[/]"
            )
        self.console.print(
            "[dim]Comandos:[/] [bold]<N>[/] seleccionar speaker · "
            "[bold]q[/] salir · [bold]?[/] ayuda"
        )

    def _handle_speaker(self, sp: SpeakerInfo) -> None:
        wav = self.others_wav if sp.role == "others" else self.mic_wav
        top = select_top_fragments(sp.segments, n=10)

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
                self.console.print(
                    "\n[bold]Comandos disponibles:[/]\n"
                    f"  [cyan]1-{len(top)}[/]            reproducir fragmento N (slice del WAV)\n"
                    '  [cyan]name <nombre>[/]  asignar nombre real al speaker (ej. `name Juan`)\n'
                    "  [cyan]clear[/]          quitar mapping actual\n"
                    "  [cyan]b[/], [cyan]back[/]        volver a la lista sin cambios\n"
                    "  [cyan]s[/], [cyan]skip[/]        idem (alias)\n"
                    "  [cyan]?[/]              mostrar esta ayuda\n"
                )
                continue

            if cmd_lower.startswith("name"):
                # 'name Juan' o 'name "Juan Perez"'
                _, _, raw = cmd.partition(" ")
                name = raw.strip().strip('"').strip("'")
                if not name:
                    self.console.print(
                        '[red]Uso: name <nombre>  (ej. `name Juan` o `name "Juan Perez"`)[/]'
                    )
                    continue
                self.mapping[sp.id] = name
                sp.current_name = name
                # Guardar inmediatamente — nunca perdés trabajo si Ctrl+C.
                write_speakers_toml(
                    self.toml_path, self.mapping, self.speakers, self.session_id
                )
                self.console.print(
                    f'[green]✓ {sp.id} → "{name}" guardado en '
                    f"{self.toml_path.name}[/]"
                )
                return

            if cmd_lower in ("clear", "unname"):
                if sp.id in self.mapping:
                    del self.mapping[sp.id]
                sp.current_name = ""
                write_speakers_toml(
                    self.toml_path, self.mapping, self.speakers, self.session_id
                )
                self.console.print(f"[yellow]✗ {sp.id} → mapping limpiado.[/]")
                return

            if cmd_lower.isdigit():
                idx = int(cmd_lower)
                if 1 <= idx <= len(top):
                    seg = top[idx - 1]
                    if wav is None:
                        self.console.print(
                            f"[red]No hay WAV para reproducir (rol '{sp.role}').[/]"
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
                    f"[red]Fragmento {idx} no existe (rango: 1-{len(top)}).[/]"
                )
                continue

            self.console.print(
                f"[red]Comando no reconocido: '{cmd}'[/]  "
                f"[dim](usá [bold]1-{len(top)}[/], [bold]name <X>[/], "
                f"[bold]clear[/], [bold]back[/] o [bold]?[/] para ayuda)[/]"
            )

    def _show_fragments(
        self,
        sp: SpeakerInfo,
        top: list[dict],
        wav: Path | None,
    ) -> None:
        self.console.print()
        if sp.current_name:
            # Speaker ya etiquetado: header en verde para que el usuario sepa
            # que está re-visitando (puede querer renombrar o solo verificar).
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
            self.console.print("   [red]WAV no disponible — solo lectura de texto[/]")
        self.console.print()

        table = Table(show_lines=False)
        table.add_column("N", justify="right", style="dim")
        table.add_column("Tiempo", style="cyan")
        table.add_column("Dur", justify="right")
        table.add_column("Texto")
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
        self.console.print(
            "\n[dim]Comandos:[/] [bold]<N>[/] reproducir · "
            "[bold]name <X>[/] asignar · [bold]clear[/] quitar · "
            "[bold]back[/] volver · [bold]?[/] ayuda"
        )

    def _on_quit(self) -> None:
        named = sum(1 for sp in self.speakers if sp.current_name)
        total = len(self.speakers)
        self.console.print(
            f"\n[bold]{named}/{total} speakers etiquetados[/] · "
            f"mapping en {self.toml_path}"
        )
        if named == 0:
            return
        try:
            raw = Prompt.ask(
                "¿Aplicar mapping a MD/TXT/SRT ahora con --re-finalize? [y/n]",
                default="y",
            )
            answer = _sanitize(raw).lower()
        except (KeyboardInterrupt, EOFError):
            answer = "n"
        if answer not in ("y", "yes", "s", "si", "sí"):
            self.console.print(
                f"[dim]Cuando quieras aplicarlo: "
                f"./jarvis_dual --re-finalize {self.session_id}[/]"
            )
            return
        self._run_refinalize()

    def _run_refinalize(self) -> None:
        """Invoca re_finalize_session reusando el mismo proceso (sin subprocess)."""
        try:
            from .storage import re_finalize_session
        except ImportError:
            # Fallback: subprocess al wrapper (caso muy raro: módulo no importable).
            self.console.print(
                "[yellow]No pude importar storage; cayendo a subprocess "
                "./jarvis_dual --re-finalize[/]"
            )
            repo_root = Path(__file__).resolve().parent.parent
            subprocess.run(
                [str(repo_root / "jarvis_dual"), "--re-finalize", self.session_id],
                check=False,
            )
            return
        self.console.print(f"\n[cyan]🔁 Regenerando outputs de {self.session_id}...[/]")
        try:
            outputs = re_finalize_session(self.sessions_root, self.session_id)
        except FileNotFoundError as e:
            self.console.print(f"[red]❌ {e}[/]")
            return
        self.console.print("[green]✓ Outputs regenerados:[/]")
        for kind, path in outputs.items():
            self.console.print(f"   • {kind}: {path}")


# ---------- Entry points ----------


def label_speakers_cli(sessions_dir: Path, session_id: str) -> None:
    """Punto de entrada usado desde `jarvis/cli.py` (flag --label-speakers)."""
    console = Console()
    try:
        labeler = Labeler(console, sessions_dir, session_id)
    except FileNotFoundError as e:
        console.print(f"[red]❌ {e}[/]")
        sys.exit(1)
    # Algunos imports pesados del CLI dejan el TTY en modo raw (síntoma: ^M
    # al apretar Enter). Reforzamos modo cooked y restauramos al salir.
    tty_state = _ensure_cooked_tty()
    try:
        labeler.run()
    finally:
        _restore_tty(tty_state)


def _standalone_main() -> None:
    """Punto de entrada cuando se invoca `python -m jarvis.label_speakers <id>`."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("session_id", help="ID de la sesión (ej. session_20260519_093222)")
    p.add_argument(
        "--sessions-dir", type=Path, default=None,
        help="Override del sessions_dir (default: del config.toml).",
    )
    args = p.parse_args()

    sessions_dir = args.sessions_dir
    if sessions_dir is None:
        # Cargar config para resolver sessions_dir.
        from .config import Config
        from .configfile import apply_config_data, load_config_file

        cfg = Config()
        data, _ = load_config_file(None)
        apply_config_data(cfg, data)
        sessions_dir = cfg.paths.sessions_dir

    label_speakers_cli(sessions_dir, args.session_id)


if __name__ == "__main__":
    _standalone_main()
