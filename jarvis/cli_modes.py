"""The jarvis-cli modes that do not record: they run and exit, in the order
`main()` tries them."""

from __future__ import annotations

import argparse
import datetime
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from .commands import (
    apply_llm_preset,
    handle_architecture,
    handle_archive_audio,
    handle_export_architecture,
    handle_export_obsidian,
    handle_export_obsidian_all,
    handle_forget_voice,
    handle_label_speakers,
    handle_learn_voices,
    handle_list_people,
    handle_list_sessions,
    handle_list_voices,
    handle_llm_smoke,
    handle_migrate_sessions,
    handle_re_finalize,
    handle_recompute_people,
    handle_reprocess_pyannote,
    handle_reprocess_whisperx,
    handle_restore_audio,
    handle_run_skill,
    handle_set_title,
    handle_summarize,
)
from .config import Config
from .configfile import (
    apply_config_data,
    default_config_path,
    load_config_file,
    save_audio_device_names,
    write_template,
)
from .detect import (
    is_virtual_monitor,
    list_audio_devices,
    list_avfoundation_devices,
    probe_avfoundation_device,
)
from .record_session import _SILENCE_RMS_F32, _apply_args, _interactive_pick_devices_macos


def _run_recovery(cfg: Config, args: argparse.Namespace) -> None:
    """Implement --recover-sessions / --recover-transcribe / --recover-discard.

    Ghost sessions = master WAVs on disk but no session JSON (a crash killed
    Jarvis mid-recording). Rebuilding = transcribe masters with the current
    backend config + diarize + finalize, then the session is a normal one.
    """
    from .recovery import discard_session, find_ghost_sessions, retranscribe_session

    ghosts = find_ghost_sessions(cfg.paths.sessions_dir)

    def _fmt(g: dict) -> str:
        streams = ", ".join(sorted(g["masters"]))
        when = datetime.datetime.fromtimestamp(g["mtime"]).strftime("%Y-%m-%d %H:%M")
        return f"{g['session_id']}  {g['size_mb']:.1f} MB  [{streams}]  last touched {when}"

    def _by_id(sid: str) -> dict | None:
        return next((g for g in ghosts if g["session_id"] == sid), None)

    if args.recover_discard_all:
        if not ghosts:
            print("✅ No ghost sessions found.")
            return
        for g in ghosts:
            discard_session(g["session_dir"])
            print(f"🗑️  Discarded {g['session_id']}")
        print(f"✅ {len(ghosts)} ghost session(s) discarded.")
        return

    if args.recover_discard:
        g = _by_id(args.recover_discard)
        if g is None:
            print(f"❌ '{args.recover_discard}' is not a ghost session. Run --recover-sessions to list them.")
            sys.exit(1)
        discard_session(g["session_dir"])
        print(f"🗑️  Discarded {g['session_id']}")
        return

    if args.recover_transcribe:
        g = _by_id(args.recover_transcribe)
        if g is None:
            print(f"❌ '{args.recover_transcribe}' is not a ghost session. Run --recover-sessions to list them.")
            sys.exit(1)
        try:
            outputs = retranscribe_session(
                g["session_dir"], cfg, print,
                voiceid_arg=getattr(args, "voiceid", None),
            )
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        print(f"✅ Session {g['session_id']} recovered:")
        for kind, path in outputs.items():
            print(f"   • {kind}: {path}")
        return

    # Plain listing (+ interactive prompts on a TTY).
    if not ghosts:
        print("✅ No ghost sessions found.")
        return
    print(f"👻 {len(ghosts)} ghost session(s) (WAVs present, no transcript JSON):\n")
    for g in ghosts:
        print(f"  { _fmt(g) }")
    print(
        "\nActions: --recover-transcribe <id> · --recover-discard <id> · "
        "--recover-discard-all"
    )
    if sys.stdin.isatty() and not args.no_confirm:
        for g in ghosts:
            try:
                ans = input(
                    f"\n{g['session_id']} — [t]ranscribe / [d]iscard / [s]kip? "
                ).strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                return
            if ans in ("t", "transcribe"):
                outputs = retranscribe_session(
                    g["session_dir"], cfg, print,
                    voiceid_arg=getattr(args, "voiceid", None),
                )
                print(f"✅ Session {g['session_id']} recovered:")
                for kind, path in outputs.items():
                    print(f"   • {kind}: {path}")
            elif ans in ("d", "discard"):
                discard_session(g["session_dir"])
                print(f"🗑️  Discarded {g['session_id']}")
            else:
                print("Skipped.")


def _run_macos_audio_setup() -> None:
    """One-command macOS audio setup (`--setup-macos-audio`).

    Replaces the old manual flow (brew install BlackHole → Audio MIDI
    Setup → create Multi-Output Device → route the system output):

      1. Install BlackHole 2ch via brew if no loopback is present.
      2. Compile the Swift audio helper on demand (swiftc, one time).
      3. Create the idempotent 'Jarvis Multi-Output' device (speakers +
         BlackHole).
      4. Switch the system output to it, probe BlackHole for 3s, restore.
      5. Save `monitor_device_name` in config.toml; offer the mic picker
         if no mic is saved yet.
    """
    if platform.system() != "Darwin":
        print("❌ --setup-macos-audio only applies to macOS.")
        sys.exit(2)

    from .config import Config
    from .macos_audio import (
        MacosAudioError,
        SessionOutputSwitcher,
        create_jarvis_multioutput,
        ensure_helper,
    )

    cfg = Config()
    data, _ = load_config_file(None)
    apply_config_data(cfg, data)

    # 1. BlackHole (or any virtual loopback) present?
    audio_devs = [d for d in list_avfoundation_devices(force=True) if d.kind == "audio"]
    loopbacks = [d for d in audio_devs if is_virtual_monitor(d.name)]
    if not loopbacks:
        print("📦 Installing BlackHole 2ch via Homebrew…")
        if not shutil.which("brew"):
            print("❌ Homebrew not found. Install it from https://brew.sh and re-run.")
            sys.exit(1)
        rc = subprocess.call(["brew", "install", "blackhole-2ch"])
        if rc != 0:
            print("❌ brew install blackhole-2ch failed. Install it manually and re-run.")
            sys.exit(1)
        print("  ✓ BlackHole installed (a reboot/login is sometimes needed).")
    else:
        print(f"✓ Loopback detected: {loopbacks[0].name}")

    # 2. Helper.
    try:
        ensure_helper()
    except MacosAudioError as e:
        print(f"❌ {e}")
        sys.exit(1)

    # 3. Multi-Output Device.
    try:
        mod = create_jarvis_multioutput()
    except MacosAudioError as e:
        print(f"❌ {e}")
        sys.exit(1)
    print(f"✓ Multi-Output Device ready: '{mod['name']}'")

    # 4. Switch → probe → restore.
    audio_devs = [d for d in list_avfoundation_devices(force=True) if d.kind == "audio"]
    loopbacks = [d for d in audio_devs if is_virtual_monitor(d.name)]
    if loopbacks:
        spec = f":{loopbacks[0].index}"
        switcher = SessionOutputSwitcher(enabled=True, printer=print)
        switcher.start()
        try:
            print("  🔎 Probing BlackHole for 3s (play something if you can)…")
            rms = probe_avfoundation_device(spec, seconds=3.0)
        finally:
            switcher.stop()
        if rms < 0:
            print("  ⚠️  Could not probe BlackHole via avfoundation (still fine: "
                  "ffmpeg will open it during a real session).")
        elif rms < _SILENCE_RMS_F32:
            print("  ⚠️  Silence — expected if nothing was playing during the probe.")
        else:
            print(f"  ✅ BlackHole carries signal (RMS {rms:.3f}).")

    # 5. Persist.
    if loopbacks:
        path = save_audio_device_names(monitor=loopbacks[0].name)
        print(f"💾 Saved monitor_device_name = {loopbacks[0].name!r} in {path}")

    if not cfg.audio.mic_device_name:
        print("\n🎤 No mic configured yet — pick one now (saved for future runs):")
        mic_args = argparse.Namespace(
            pick_devices=True, no_confirm=False, mic_source=None,
            monitor_source=None, no_mic=True, no_system=False,
        )
        _interactive_pick_devices_macos(mic_args, cfg)

    print("\n✅ macOS audio is set up. From now on, plain ./jarvis-cli sessions")
    print("   switch the system output to the Multi-Output Device automatically")
    print("   and restore it at the end. Verify anytime with tools/doctor.py.")


def run_early_mode(args: argparse.Namespace) -> None:
    """Modes served before the config is read."""
    if args.no_mic and args.no_system:
        print("❌ --no-mic and --no-system are mutually exclusive.")
        sys.exit(2)

    # --list-sources is served before any initialization.
    if args.list_sources:
        print(list_audio_devices())
        sys.exit(0)

    # --setup-macos-audio: self-contained one-command setup, exits after.
    if args.setup_macos_audio:
        _run_macos_audio_setup()
        sys.exit(0)

    # --list-llm-presets: print every preset (built-in + custom from TOML)
    # and exit. Honors --config so custom presets show up too.
    if args.list_llm_presets:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        cfg = Config()
        apply_config_data(cfg, config_data)
        from .llm import list_presets

        rows = list_presets(cfg.llm.custom_presets)
        max_name = max(len(n) for n, _, _ in rows)
        max_src = max(len(s) for _, _, s in rows)
        print(f"📋 LLM presets ({len(rows)} total, "
              f"{sum(1 for _,_,s in rows if s=='custom')} custom):")
        print()
        for name, preset, source in rows:
            print(f"  {name:<{max_name}}  [{source:<{max_src}}]  → {preset.model}")
            print(f"  {' ' * max_name}   {' ' * (max_src+2)}    {preset.description}")
            print(f"  {' ' * max_name}   {' ' * (max_src+2)}    url: {preset.base_url}")
            print(f"  {' ' * max_name}   {' ' * (max_src+2)}    key: ${preset.api_key_env}")
            print()
        print("Use:  ./jarvis-cli --llm-preset <name> --llm-smoke")
        print("Custom presets live under [llm.presets.<name>] in ~/.config/jarvis/config.toml.")
        sys.exit(0)

    # --list-skills: print every available skill (built-in + ~/.config/jarvis/skills)
    if args.list_skills:
        from .skills import list_skills

        skills = list_skills()
        print(f"🎯 Jarvis Skills ({len(skills)} total):")
        print()
        for s in skills:
            origin = "custom" if s.is_custom else "built-in"
            params = f" [{', '.join(s.parameters)}]" if s.parameters else ""
            print(f"  • {s.name:<18} [{origin}] v{s.version}{params}")
            if s.description:
                print(f"    {s.description}")
            if s.path:
                print(f"    source: {s.path}")
            print()
        print("Override or create new skills under ~/.config/jarvis/skills/<name>.md.")
        sys.exit(0)

    # --init-config also exits without touching audio or the model.
    if args.init_config:
        target = Path(args.config).expanduser() if args.config else default_config_path()
        try:
            written = write_template(target, overwrite=args.force)
        except FileExistsError as e:
            print(f"❌ {e}")
            sys.exit(1)
        print(f"✅ Config template created at {written}")
        sys.exit(0)


def run_config_mode(args: argparse.Namespace, cfg: Config) -> None:
    """Modes that use the config. Each branch exits or falls through, as before."""
    if args.migrate_sessions:
        handle_migrate_sessions(cfg, dry_run=args.dry_run)

    if args.archive_audio:
        handle_archive_audio(cfg, dry_run=args.dry_run)

    if args.restore_audio:
        handle_restore_audio(cfg, args.restore_audio)

    if args.list_sessions:
        handle_list_sessions(cfg, args)

    if args.list_people:
        handle_list_people(cfg, args)

    if args.recompute_people:
        handle_recompute_people(cfg)

    if args.learn_voices:
        handle_learn_voices(cfg, args)

    if args.list_voices:
        handle_list_voices(cfg, args)

    if args.forget_voice:
        handle_forget_voice(cfg, args.forget_voice)

    if args.re_finalize:
        handle_re_finalize(cfg, args.re_finalize)

    if (
        args.recover_sessions
        or args.recover_transcribe
        or args.recover_discard
        or args.recover_discard_all
    ):
        _apply_args(cfg, args)
        _run_recovery(cfg, args)
        sys.exit(0)

    if args.export_obsidian:
        handle_export_obsidian(cfg, args)

    if args.export_obsidian_all:
        handle_export_obsidian_all(cfg, args)

    if args.export_architecture or args.export_architecture_all:
        handle_export_architecture(cfg, args)

    if args.set_title:
        handle_set_title(cfg, args)

    if args.architecture or args.architecture_all:
        if args.llm_preset:
            try:
                apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        handle_architecture(cfg, args)

    if args.summarize or args.re_summarize:
        if args.llm_preset:
            try:
                apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        handle_summarize(cfg, args)

    if args.run_skill:
        skill_name, session_id = args.run_skill
        if args.llm_preset:
            try:
                apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        handle_run_skill(cfg, skill_name, session_id)

    if args.label_speakers:
        handle_label_speakers(cfg, args)

    if args.llm_smoke is not None:
        if args.llm_preset:
            try:
                apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        handle_llm_smoke(cfg, args)

    if args.reprocess_whisperx and args.reprocess_pyannote:
        print("❌ Use only one of --reprocess-whisperx or --reprocess-pyannote.")
        sys.exit(2)

    if args.reprocess_pyannote:
        _apply_args(cfg, args)
        handle_reprocess_pyannote(cfg, args)

    if args.reprocess_whisperx:
        _apply_args(cfg, args)
        handle_reprocess_whisperx(cfg, args)
