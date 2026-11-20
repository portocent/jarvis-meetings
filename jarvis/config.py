"""Global configuration for the transcription pipeline.

All constants live here so the rest of the modules stay easy to read and to
prepare for the future migration to a TOML at ~/.config/jarvis/config.toml.
"""

from __future__ import annotations

import os
import platform
import site
from dataclasses import dataclass, field
from pathlib import Path

HOME = Path.home()
SYSTEM = platform.system()  # "Linux", "Darwin", "Windows"


@dataclass
class AudioConfig:
    sample_rate: int = 16000
    bytes_per_sample: int = 2
    mic_gain: float = 1.5
    system_gain: float = 1.0

    frame_ms: int = 100
    silence_rms: int = 250
    min_silence_ms: int = 700
    pre_roll_ms: int = 300
    max_chunk_ms: int = 30_000

    highpass_hz: int = 80
    afftdn_nf_mic: int = -25
    afftdn_nf_system: int = -20
    dynaudnorm_f_mic: int = 150
    dynaudnorm_g_mic: int = 10
    dynaudnorm_f_system: int = 200
    dynaudnorm_g_system: int = 15

    # Saved audio devices (mainly macOS, where avfoundation indexes shift
    # between boots). Referenced by NAME; resolved to an index at runtime.
    # Empty string = not configured (fall back to env / platform default).
    mic_device_name: str = ""
    monitor_device_name: str = ""

    # macOS only: switch the system output to the "Jarvis Multi-Output"
    # device at session start and restore the original at close (so
    # BlackHole receives the call audio while you still hear it). Requires
    # `--setup-macos-audio` once. See jarvis/macos_audio.py.
    auto_switch_output: bool = True


@dataclass
class WhisperConfig:
    model_size: str = "large-v3"
    device: str = "auto"           # "auto" | "cuda" | "cpu"
    compute_type: str = "auto"     # "auto" | "float16" | "int8_float16" | "int8" | "float32"
    # Transcription engine. "auto" picks `mlx` on macOS Apple Silicon when
    # `mlx-whisper` is importable, otherwise `faster` (faster-whisper /
    # CTranslate2). Explicit values: "faster" | "mlx".
    backend: str = "auto"
    beam_size: int = 10
    language: str = "auto"         # "es" | "en" | "auto"
    # Threading for CPU (no GPU). 0 = autodetect all physical cores
    # (CTranslate2 default). Only applied when device resolves to "cpu".
    # Also propagated to torch (pyannote/diarization) when loading the pipeline.
    cpu_threads: int = 0
    # Parallel Whisper workers. Useful to process several chunks at once.
    # Defaults to 1 (a single sequential worker) because our pipeline already
    # serializes chunks via a queue. Raising it > 1 multiplies RAM per worker.
    num_workers: int = 1
    log_prob_threshold: float = -1.5
    compression_ratio_threshold: float = 2.6
    no_speech_threshold: float = 0.6
    vad_min_silence_ms: int = 500
    temperatures: list[float] = field(default_factory=lambda: [0.0, 0.2, 0.4, 0.6])
    # Proper nouns or domain-specific terms (e.g. participant names in
    # another language, products, jargon). Injected into the initial_prompt
    # to bias Whisper only toward those tokens, without dragging the entire
    # output toward a single domain.
    proper_nouns: list[str] = field(default_factory=list)

    # Typical phrases Whisper "hallucinates" when it receives silence or
    # mild noise (signatures from the subtitle dataset it was trained on).
    # The comparison is against the normalized text (lowercase, no
    # punctuation, collapsed whitespace). Each entry is interpreted as a
    # full match after normalization. The TOML can override or extend this
    # list.
    hallucination_blacklist: list[str] = field(default_factory=lambda: [
        "subtitles by subtitle workshop",
        "subtitles by the amara org community",
        "subtitles by amara org community",
        "subtitles by amara org",
        "subtitled by",
        "subtitles",
        "thanks for watching",
        "thank you for watching",
        "thanks for watching everyone",
        "please subscribe",
        "subscribe to my channel",
        "subscribe to the channel",
        "like and subscribe",
        "like comment and subscribe",
        "translated by",
        "gracias por ver",
        "gracias por ver el video",
        "suscríbete",
        "suscribete",
        "música",
        "music",
        "♪",
        "♪ ♪",
        "♪ ♪ ♪",
    ])


@dataclass
class PathsConfig:
    log_dir: Path = field(default_factory=lambda: HOME / "Jarvis_Logs")
    sessions_dir: Path = field(default_factory=lambda: HOME / "Jarvis_Logs" / "sessions")
    temp_dir: Path = field(default_factory=lambda: HOME / "Jarvis_Logs" / "temp_chunks")
    # Cross-session people catalog. Lives next to `config.toml` by default
    # (XDG-aware), separate from the per-user data dir so the user can sync
    # it across machines with their dotfiles if they want to.
    # `None` means "use jarvis.people.default_people_path()" — the loader
    # resolves it lazily so changing $XDG_CONFIG_HOME between runs is honored.
    people_file: Path | None = None
    # Where session WAVs older than `audio_archive_after_days` are moved as
    # Opus (`<dir>/YYYY-MM/<id>/`). `None` disables archiving.
    audio_archive_dir: Path | None = None
    audio_archive_after_days: int = 30
    # Month folders older than this are deleted: transcripts are the record.
    audio_archive_keep_months: int = 12

    def ensure(self) -> None:
        for p in (self.log_dir, self.sessions_dir, self.temp_dir):
            p.mkdir(parents=True, exist_ok=True)

    def resolve_people_file(self) -> Path:
        """Return the effective ``people.toml`` location.

        Honors an explicit override from ``config.toml`` / CLI; otherwise
        delegates to ``jarvis.people.default_people_path()``. Centralizing
        this here keeps the CLI / TUI from having to know the XDG dance.
        """
        if self.people_file is not None:
            return self.people_file
        from .people import default_people_path
        return default_people_path()

    def session_dir(self, session_id: str) -> Path:
        """Return the directory dedicated to a session: `sessions_dir/<id>/`.

        Change 2026-05-19: each session lives in its own folder to group all
        of its files (.json/.md/.txt/.srt/.metrics.json/.wav/.speakers.toml/
        .bak) and to make share/cleanup/listing easier. Older sessions
        remain in the flat layout and are resolved dynamically via
        `jarvis.storage.resolve_session_dir`.
        """
        return self.sessions_dir / session_id

    def ensure_session(self, session_id: str) -> Path:
        """Create (if missing) and return the session directory."""
        d = self.session_dir(session_id)
        d.mkdir(parents=True, exist_ok=True)
        return d


@dataclass
class PyannoteConfig:
    pipeline: str = "pyannote/speaker-diarization-3.1"
    hf_token_env: str = "HF_TOKEN"
    device: str = "auto"
    num_speakers: int | None = None
    min_speakers: int | None = None
    max_speakers: int | None = None
    # Torch threads when diarizing on CPU. 0 = autodetect (os.cpu_count()).
    # Only applied if the effective device is "cpu". On GPU, torch manages
    # its own streams.
    cpu_threads: int = 0


@dataclass
class WhisperXConfig:
    """Configuration for the `whisperx` backend (subprocess in the same venv).

    WhisperX (faster-whisper + wav2vec2 alignment + pyannote) has lived in
    Jarvis' main venv since 2026-05-17 (previously there was a separate
    `.venv-whisperx/` due to torch incompatibilities).

    It is still executed as a subprocess to isolate the heavy model during
    the re-pass: Jarvis frees VRAM via `transcriber.unload()` BEFORE
    invoking it. This avoids OOM on mid-range GPUs.
    """
    # Path to the python used by the subprocess. Empty (default) = same
    # interpreter that runs Jarvis (sys.executable). Override is useful if
    # you have an optional isolated venv (legacy). Env override:
    # JARVIS_WHISPERX_PYTHON.
    python_bin: str = ""
    # Path to the runner script (relative to the repo or absolute).
    runner_script: str = "tools/run_whisperx.py"
    # Whisper model used inside WhisperX. If "auto" (default), it takes
    # `cfg.whisper.model_size`. The override lets you use a lighter model
    # just for the WhisperX re-pass without touching the live transcription.
    model: str = "auto"
    # Device for the WhisperX pass. "auto" takes `cfg.diarize.pyannote.device`
    # (or cuda if available). On CPU the rerun adds ~1-2× the audio
    # duration at session close.
    device: str = "auto"
    # CTranslate2 compute_type for WhisperX. "auto" → int8 on CPU, float16 on GPU.
    compute_type: str = "auto"
    # Batch size for WhisperX's batched inference. 16 is WhisperX's official
    # default and works well for `large-v3` on GPUs with 10+ GB free
    # (typical: RTX 3060/4070/4080 with browser/IDE open, thanks to Jarvis
    # calling `transcriber.unload()` before the subprocess to free the live
    # model). If your GPU is small (<6 GB free), lower it to 4-8. If a CUDA
    # OOM happens, the runner automatically retries with batch_size//2 down
    # to 2 before aborting.
    batch_size: int = 16
    # Override for the diarization pipeline (None = WhisperX's default,
    # currently `pyannote/speaker-diarization-community-1`). Set to
    # `pyannote/speaker-diarization-3.1` to align with the pyannote backend.
    diar_model: str | None = None
    # Env variable holding the HF token (same as pyannote).
    hf_token_env: str = "HF_TOKEN"
    # Subprocess timeout (seconds). Audios >2h may need more.
    timeout_s: int = 1800
    # How many days to wait between online "is there a new version?" checks
    # against Hugging Face for the pyannote pipelines. Within the window the
    # runner sets HF_HUB_OFFLINE=1 and uses whatever is in
    # `~/.cache/huggingface/hub/` — zero outbound HTTP. A timestamp per repo
    # is kept in `~/.cache/jarvis/hf_last_check.json` (created automatically).
    # Set to 0 to always check (legacy behavior); set to a huge number (e.g.
    # 36500) to effectively never check after the first successful download.
    update_check_days: int = 30


@dataclass
class VoiceIdConfig:
    """Automatic voice fingerprinting (Roadmap §3.9 Block B).

    Cross-session speaker recognition by voice-print centroids. Runs as a
    post-diarization layer (independent of the pyannote / whisperx backend
    and of the device): after diarization labels segments with SPEAKER_XX,
    this embeds each speaker's audio from `<id>.others.wav` and matches the
    centroid against a per-person store in `~/.config/jarvis/voices/`.

    Behavior on a match:
      - score >= `threshold`        → auto-write the name into
                                       `<id>.speakers.toml` (annotated, the
                                       user verifies). JSON keeps raw IDs.
      - `suggest_threshold`..`threshold` → surfaced as a prioritized
                                       suggestion in `--label-speakers`.

    Auto-recognition activates automatically once the store has >= 1 enrolled
    person. Set `enabled = false` to turn it off without wiping the store.
    """

    # Master switch. Even when true, matching only happens if the store is
    # non-empty (so a fresh install does nothing until you label/learn voices).
    enabled: bool = True

    # Embedding model (pyannote.audio). Requires accepting its terms on HF
    # with the same token as diarization. `pyannote/embedding` is the classic
    # 512-d x-vector model; switching models requires `--learn-voices --rebuild`.
    model: str = "pyannote/embedding"

    # Device for embedding extraction. "auto" resolves to CPU (cheap, avoids
    # contending with the diarizer for VRAM; MPS is flaky on Mac). Set
    # "cuda" explicitly to use the GPU.
    device: str = "auto"

    # Cosine thresholds. >= threshold ⇒ auto-write; >= suggest_threshold ⇒
    # suggestion only. The 0.75 default from the roadmap is split into a
    # high/medium band to keep auto-writes conservative.
    threshold: float = 0.80
    suggest_threshold: float = 0.70

    # Env var holding the HF token (same as pyannote/whisperx).
    hf_token_env: str = "HF_TOKEN"

    # How many days to wait between online "is there a new version?" checks
    # against Hugging Face for the embedding model. Within the window the
    # loader sets HF_HUB_OFFLINE=1 and uses only the local cache (zero outbound
    # HTTP) — same policy and same `~/.cache/jarvis/hf_last_check.json` file as
    # the WhisperX diarization models. 0 = always check.
    update_check_days: int = 30

    # Override for the store location. None ⇒ `~/.config/jarvis/voices/`.
    store_dir: Path | None = None

    # Minimum total seconds of audio a SPEAKER_XX must have to be embedded
    # (too little signal ⇒ unreliable fingerprint). Such clusters are skipped.
    min_speaker_seconds: float = 3.0


@dataclass
class DiarizeConfig:
    backend: str = "noop"
    pyannote: PyannoteConfig = field(default_factory=PyannoteConfig)
    whisperx: WhisperXConfig = field(default_factory=WhisperXConfig)
    voiceid: VoiceIdConfig = field(default_factory=VoiceIdConfig)


@dataclass
class OpenAICompatibleConfig:
    """Configuration for the OpenAI Chat Completions HTTP protocol (§5.17).

    The same client speaks to ALL of these providers by just changing
    `base_url` + `api_key_env` + `model`:

      - OpenRouter (default; gateway to Claude/GPT/Gemini/Llama/etc.):
            base_url    = https://openrouter.ai/api/v1
            api_key_env = OPENROUTER_API_KEY
            model       = "anthropic/claude-sonnet-4.5" | "openai/gpt-4o" | ...
      - OpenAI direct:
            base_url    = https://api.openai.com/v1
            api_key_env = OPENAI_API_KEY
            model       = "gpt-4o"
      - Ollama (local):
            base_url    = http://localhost:11434/v1
            api_key_env = OLLAMA_API_KEY  (any non-empty value; not validated)
            model       = "llama3.1:8b"
      - vLLM / LM Studio (local):
            base_url    = http://localhost:8000/v1   (vLLM) or :1234 (LM Studio)
            api_key_env = (any)
            model       = (whatever you served / loaded)

    For local URLs (localhost / 127.0.0.1), a missing API key is silently
    replaced with the stub "local" because those servers do not validate it.
    """

    # OpenRouter by default: one API key → 100+ models (Claude, GPT,
    # Gemini, Llama, Mistral, etc.). Trivial to switch by overriding the
    # three fields below.
    base_url: str = "https://openrouter.ai/api/v1"
    api_key_env: str = "OPENROUTER_API_KEY"
    model: str = "anthropic/claude-sonnet-4.5"

    # Extra HTTP headers forwarded on every request. OpenRouter accepts
    # (and recommends) two optional headers for attribution:
    #   "HTTP-Referer": "https://github.com/<you>/<your-fork>"
    #   "X-Title":      "Jarvis"
    extra_headers: dict[str, str] = field(default_factory=dict)

    # Append-only JSONL audit log of every LLM call. Empty string disables.
    audit_log: str = str(HOME / "Jarvis_Logs" / "llm_calls.jsonl")

    # Request timeout in seconds (total, including stream).
    timeout_s: float = 120.0


@dataclass
class LLMConfig:
    """Top-level LLM block.

    The MVP ships a single provider, `openai_compat`, which covers
    OpenAI/OpenRouter/Ollama/vLLM/LM Studio/etc. Future providers can be
    added by creating a sub-config + registering a factory in
    `jarvis.llm._REGISTRY`.

    `custom_presets` holds user-defined LLM presets parsed from
    `[llm.presets.<name>]` in the TOML. They are merged with the built-in
    set (`jarvis.llm.presets.BUILTIN_PRESETS`) at resolve time, with
    custom presets winning on name collision. Use them with
    `./jarvis-cli --llm-preset <name>`.
    """

    provider: str = "openai_compat"     # registry key; only one in the MVP
    max_input_tokens: int = 180_000     # safety margin under most model windows
    max_output_tokens: int = 8192
    openai_compat: OpenAICompatibleConfig = field(default_factory=OpenAICompatibleConfig)
    # User-defined presets from `[llm.presets.*]`. Type is loosened to dict
    # to avoid an import cycle with `jarvis.llm.presets`; the loader fills
    # it with `LLMPreset` instances.
    custom_presets: dict = field(default_factory=dict, repr=False)


@dataclass
class ArchitectureSummarizeConfig:
    """Second-pass architecture analysis generated after the main summary."""

    # Run a focused architecture pass after the normal summary. Enabled by
    # default because the artifact is part of the user's summary workflow.
    enabled: bool = True

    # Max tokens for the architecture response. 0 = inherit the effective
    # summarize output cap.
    max_output_tokens: int = 0

    # Override for the architecture system prompt template. Empty = use the
    # built-in default in `jarvis.pipelines.summarize`.
    system_prompt: str = ""


@dataclass
class TopicSynthesisConfig:
    """Third-pass living-topic synthesis generated after the summary.

    For every topic the session touched, produces an updated prose
    synthesis (what has been decided about this topic so far) that the
    Obsidian exporter writes into the topic note's managed `synthesis`
    block. Best-effort: never fails the summary.
    """

    enabled: bool = True

    # Max tokens for the synthesis response. 0 = inherit the effective
    # summarize output cap.
    max_output_tokens: int = 0

    # Override for the synthesis system prompt template. Empty = use the
    # built-in default in `jarvis.pipelines.summarize`.
    system_prompt: str = ""

    # Project a topic is assigned to when the LLM's own classification
    # is missing or not in the project list. Must be a Projects/ hub name.
    default_project: str = "Operaciones & Gestión"


@dataclass
class SummarizeConfig:
    """Post-session summarize pipeline (§5.18).

    Triggered automatically at the end of a regular session (unless
    `auto = false` or `--no-summarize` is passed). Produces:

      - `<session>.summary.md`           — flowing narrative
      - `<session>.decisions.json`       — structured list
      - `<session>.action_items.json`    — structured list
      - `<session>.architecture.md/json` — architecture-focused second pass
      - `<session>.summary.metrics.json` — tokens, cost, latency, retries
      - `<session>.summary.hash`         — sha256 of transcript for idempotency

    The summary language matches the transcript language by default (taken
    from `metadata.language`). Set `language` here to force a different one.
    """

    # Run automatically at session close. Default OFF: the recommended
    # workflow is to first label the speakers (interactive) and
    # `--re-finalize` to get real names into the transcript, then
    # summarize manually with `--summarize <id>` so the LLM sees the
    # proper attribution. Set `auto = true` here, or pass `--summarize`
    # on the recording command, to enable end-of-session auto-trigger.
    auto: bool = False

    # Idempotency: skip when the transcript hash matches the stored hash.
    # `--re-summarize` bypasses this.
    idempotent: bool = True

    # Max retries when the LLM response fails schema validation. Each retry
    # adds the previous error to the prompt asking for a corrected response.
    max_retries: int = 2

    # Hard cap on the input size sent to the model (tokens, roughly
    # estimated as len(transcript) / 4). If exceeded, the pipeline aborts
    # with an actionable error pointing to §7.2 (map-reduce, not implemented
    # in the MVP). 0 = inherit from `cfg.llm.max_input_tokens`.
    max_input_tokens: int = 0

    # Max tokens for the model's response. 0 = inherit from
    # `cfg.llm.max_output_tokens`.
    max_output_tokens: int = 0

    # Force a specific output language. "auto" = match the transcript
    # (taken from session metadata). Use ISO codes ("en", "es", "fr", ...)
    # or a free-form descriptor ("formal English").
    language: str = "auto"

    # Override for the system prompt template. Empty = use the built-in
    # default in `jarvis.pipelines.summarize`. The string supports the
    # `{language}` placeholder.
    system_prompt: str = ""

    architecture: ArchitectureSummarizeConfig = field(
        default_factory=ArchitectureSummarizeConfig
    )

    topic_synthesis: TopicSynthesisConfig = field(
        default_factory=TopicSynthesisConfig
    )


@dataclass
class RagConfig:
    """Cross-session retrieval-augmented generation (§5.19).

    LEANN-backed vector index over every session's `transcript.md` +
    `summary.md`. Enables semantic queries like
    `./jarvis-cli --ask "what did we decide about the rollout"`.

    Design choices (see jarvis/rag/):
      - Backend HNSW with `is_compact=False` → supports `update_index()`
        (append-only incremental) so we can add one session at a time
        without rebuilding from scratch.
      - `is_recompute=False` → stored embeddings. Trade-off: slightly more
        disk usage (~200 MB per 1000 sessions) in exchange for ZERO
        residual ZMQ daemon at query time. Aligns with the project's
        "nothing running in the background" requirement.
      - `use_daemon=False` on the searcher → same reasoning: each
        `--ask` / `--search` call opens, queries, and closes cleanly.
        Cost: ~3-5 s of cold-start per query (model load); first query
        of the day is slow, subsequent calls within the same Python
        process reuse the loaded model.
      - Embeddings: `intfloat/multilingual-e5-large` via
        sentence-transformers (local, no API calls). Supports 100+
        languages including Spanish, English, French, German.
    """

    # Master kill switch. When false, summarize does NOT update the index
    # and the CLI commands (--ask / --search / --reindex) exit with a
    # helpful error message. Useful to disable RAG temporarily without
    # uninstalling LEANN.
    enabled: bool = True

    # Name of the index. Stored under `<paths.logs>/rag/<name>.leann`.
    # Multiple indexes are possible (e.g. "meetings", "personal-notes")
    # but the MVP uses a single one.
    index_name: str = "meetings"

    # Embedding model. `intfloat/multilingual-e5-large` is a good
    # multilingual default (1024 dims, ~2 GB on disk). Alternatives:
    #   - "intfloat/multilingual-e5-base"   → 768 dims, ~1 GB, faster
    #   - "BAAI/bge-m3"                     → 1024 dims, multilingual + sparse
    #   - "sentence-transformers/all-MiniLM-L6-v2"  → 384 dims, English-only,
    #                                                 lightning fast but lower
    #                                                 recall on Spanish
    embedding_model: str = "intfloat/multilingual-e5-large"

    # HNSW build parameters. Defaults are sane for < 100k chunks.
    graph_degree: int = 32
    complexity: int = 64

    # Chunking. We chunk by structure (markdown sections, conversation
    # turns) rather than by fixed character windows — see
    # jarvis/rag/chunker.py. These knobs cap chunks that would otherwise
    # be too large for the embedding model's context window (typically
    # 512 tokens for e5-large).
    max_chunk_chars: int = 1800
    chunk_overlap_chars: int = 150

    # Default top-K for `--ask` and `--search`. Higher = more context
    # to the LLM but more tokens. 12 is a good middle ground for
    # indexes with 500+ chunks (a single 1h meeting easily hits that):
    # 8 was leaving the LLM without enough material to answer
    # broad-scope questions like "what did we decide today?".
    top_k: int = 12

    # What to feed the LLM in --ask. "metadata" inlines session_id +
    # date + speakers; "plain" only the text. Metadata helps the LLM
    # cite sources but burns ~30 tokens per chunk.
    context_format: str = "metadata"  # "metadata" | "plain"

    # Override for the --ask system prompt. Empty = use the built-in
    # default in jarvis.pipelines.ask.
    ask_system_prompt: str = ""

    # Use the LLM to plan retrieval before searching: it reads the
    # question and decides which filters (type / since / until /
    # session_id) and which rewritten query to send to LEANN. Costs
    # ~1 small extra LLM call (~80 in / ~150 out tokens). Without it,
    # the user has to pass --type / --since manually to get accurate
    # results for queries like "what did we decide today?".
    #
    # Override per-call with --no-plan; explicit CLI filters always
    # win over whatever the planner suggested.
    auto_plan: bool = True

    # Override for the planner system prompt. Empty = use the built-in
    # default in jarvis.pipelines.query_planner. Useful to customize
    # the type-mapping heuristics or temporal phrases for non-Spanish/
    # English users.
    planner_system_prompt: str = ""

    # Fallback retrieval: when the planned filters produce 0 chunks,
    # retry once WITHOUT filters so the user gets *some* answer rather
    # than "no matches". Honors --no-fallback to opt out.
    plan_fallback_unfiltered: bool = True

    # "Wide" mode: instead of retrieving chunks via the vector index,
    # feed the LLM the FULL transcript(s) of the most relevant
    # session(s). Activated in two ways:
    #
    #   (a) Automatically as a last-resort fallback when both the
    #       planned and the unfiltered chunked searches returned 0
    #       chunks. The idea: rather than tell the user "no encontré
    #       nada", load the most plausible session in its entirety and
    #       let the LLM read it. Controlled by `wide_fallback`.
    #
    #   (b) Forced by passing `--wide` (or `auto_plan=False` +
    #       `wide=True`). Useful for generic questions like
    #       "resumime todo lo de hoy" where chunked retrieval would
    #       pick semantically-close-but-shallow snippets.
    #
    # Cost: a session's transcript is typically 5k-20k tokens. We cap
    # both per-session and total input via `wide_max_chars_*` below.
    wide_fallback: bool = True

    # Maximum number of session transcripts the wide loader will fetch
    # in one call. Recent sessions first. 5 covers a working week
    # without blowing the context window.
    wide_max_sessions: int = 5

    # Cumulative chars across all loaded transcripts. ~4 chars per
    # token, so 200k chars ≈ 50k tokens — fits comfortably in any
    # modern instruct model's window.
    wide_max_chars: int = 200_000

    # Per-session ceiling. Prevents one 6-hour standup from
    # monopolizing the budget. 80k chars ≈ 20k tokens.
    wide_max_chars_per_session: int = 80_000


@dataclass
class UIConfig:
    """User-interface knobs (interactive prompts, status bar).

    Kept separate from the heavy `[whisper]`/`[audio]`/`[diarize]` blocks
    so that purely UX-driven toggles don't pollute the inference config.
    """

    # If true, after a recording session finishes Jarvis prompts on stdin
    # for a meeting title — only when `--title` was NOT already passed and
    # only when stdin is a TTY (so cron / piped runs are unaffected). The
    # value, if any, is stored as `metadata.meeting_title` BEFORE
    # `writer.finalize()`, so the MD/JSON/RAG all pick it up from the
    # start without needing a follow-up `--re-finalize`.
    #
    # Default OFF to preserve the current behavior. Recommended for users
    # who don't want to type `--title "..."` at session start.
    prompt_title_at_close: bool = False


@dataclass
class SpeakersConfig:
    """Speaker labeling knobs for the derived outputs (MD/TXT/SRT/Obsidian).

    `me` is the display name for the mic speaker (role "you"). The JSON
    keeps the internal role untouched — this is a render-time rename only.
    Per-session override: a `you = "..."` key in `<id>.speakers.toml` wins
    over this value; the `--me` CLI flag wins over both (for one run).
    """

    me: str = ""


@dataclass
class ObsidianExportConfig:
    """One-way exporter from Jarvis sessions to an Obsidian vault.

    The flow is **strictly read-from-Jarvis, write-to-vault**: nothing in
    `~/Jarvis_Logs` is ever modified by this code path. The output is
    intentionally designed to coexist with hand-written notes in the same
    vault: every auto-generated section is wrapped in
    `<!-- jarvis:managed:start:X --> ... <!-- jarvis:managed:end:X -->`
    markers so the user can add free-form context around them and a
    re-export only refreshes the managed regions (PR 2; PR 1 always
    rewrites the file in full).

    Wikilinks are built off the **canonical** name from the cross-session
    people catalog (`~/.config/jarvis/people.toml`), so the same person
    shows up under one node in Obsidian's graph view even when different
    sessions labeled them with different aliases.

    All paths support `~` expansion and resolve relative to `vault_path`.
    """

    # Master kill switch. When false, `--export-obsidian` exits with a
    # clear "obsidian export is disabled" message — useful to keep the
    # config section around (for path/vault) without ever auto-firing
    # the export from a future `auto_on_summarize` hook.
    enabled: bool = True

    # Where the Obsidian vault lives. The exporter writes inside
    # `<vault_path>/<subfolder>/`. Default points at the path the user
    # confirmed; override per call with `--vault PATH` on the CLI.
    vault_path: str = "~/obsidian_vault"

    # Subfolder inside the vault that Jarvis owns. Keeps the generated
    # notes (`Meetings/`, `People/`, future `Daily/`) namespaced so they
    # don't collide with whatever the user already has in the vault root.
    # Set to "" to write at the vault root (not recommended).
    subfolder: str = "Jarvis"

    # Sub-paths under `<vault>/<subfolder>/`. Configurable so users with
    # a different organizational scheme (e.g. "01-meetings/") don't have
    # to fight the tool.
    meetings_subdir: str = "Meetings"
    people_subdir: str = "People"
    daily_subdir: str = "Daily"
    # One markdown file per topic (`Topics/AWS migration.md`). Each
    # file has a managed block listing every meeting tagged with that
    # topic. Set to "" to disable topic note creation; the topics will
    # still appear in meeting note frontmatter and inline links.
    topics_subdir: str = "Topics"
    # Standalone architecture notes (`Architecture/<date title> (Architecture).md`),
    # written ONLY by `--export-architecture` / `--export-architecture-all`.
    # Each note links back to its meeting note via a wikilink and is never
    # touched by the regular meeting export, so it is safe to use alongside
    # an already-organized vault (no duplication / reorganization). Set to ""
    # to disable.
    architecture_subdir: str = "Architecture"

    # One markdown file per project (`Projects/Customer Portal.md`): a hub
    # note grouping the topics assigned to that project (via `project_map`)
    # with a managed meetings list. Set to "" to disable project notes.
    projects_subdir: str = "Projects"

    # One hub note per workstream (`Workstreams/Ops Follow-up.md`): a
    # recurring group of meetings with the same people and purpose, set as
    # `metadata.workstream` in the session JSON (or inherited from an earlier
    # session with the same title). Set to "" to disable workstream notes.
    workstreams_subdir: str = "Workstreams"

    # Topic → project mapping that drives the `Projects/` hub notes.
    # Topics not listed simply don't appear in any project. Personal
    # default for this installation; override per topic in config.toml
    # (`[export.obsidian].project_map = { "Topic" = "Project" }`).
    project_map: dict[str, str] = field(default_factory=lambda: {
        # Customer Portal
        "Customer Portal Development": "Customer Portal",
        "Authentication Model": "Customer Portal",
        "Authorization Model": "Customer Portal",
        "IDP Transition": "Customer Portal",
        "Microfrontend Implementation": "Customer Portal",
        "QuoteDesk Integration": "Customer Portal",
        "Tyk API Gateway": "Customer Portal",
        "User Management": "Customer Portal",
        "Permission Management": "Customer Portal",
        "Intake Process": "Customer Portal",
        "Requirements Alignment": "Customer Portal",
        "API Integration Updates": "Customer Portal",
        "Salesforce Integration": "Customer Portal",
        "Customer Asset Management": "Customer Portal",
        "Case History Management": "Customer Portal",
        "Data Security": "Customer Portal",
        "Shared Front-end Libraries": "Customer Portal",
        "Automated UI Testing": "Customer Portal",
        "Developer Page": "Customer Portal",
        "API Rate Limiting": "Customer Portal",
        "White Labeling": "Customer Portal",
        "PT&I Security": "Customer Portal",
        "Kickoff Deck Refinement": "Customer Portal",
        "Premier Partner Program": "Customer Portal",
        # ERP / ESB
        "ERP Release Management": "EDI-Bus",
        "NetSuite Integration": "EDI-Bus",
        "NetSuite Upgrade Roadmap": "EDI-Bus",
        "Sales Order Modifications": "EDI-Bus",
        "Order Line Item Management": "EDI-Bus",
        "Billing Process Improvements": "EDI-Bus",
        "Itemized Discounts": "EDI-Bus",
        "SureTax Plugin Upgrade": "EDI-Bus",
        "SureTax Integration": "EDI-Bus",
        "Revenue Recognition": "EDI-Bus",
        "Deferred Revenue Corrections": "EDI-Bus",
        "Invoice Process Improvements": "EDI-Bus",
        "Salesforce Winter Upgrade": "EDI-Bus",
        "Timestamp Handling": "EDI-Bus",
        "Real-time Processing": "EDI-Bus",
        "Testing Strategy": "EDI-Bus",
        "Staging Environment": "EDI-Bus",
        "Database Access": "EDI-Bus",
        "Tableau Reporting": "EDI-Bus",
        # Automation & Tools
        "AI Strategy": "Automation & Tools",
        "AI Architecture": "Automation & Tools",
        "AI Agent Integration": "Automation & Tools",
        "AI-Assisted Development": "Automation & Tools",
        "AI Compute Infrastructure": "Automation & Tools",
        "Tooling Evaluation": "Automation & Tools",
        "Developer Tooling": "Automation & Tools",
        "Speech Processing Models": "Automation & Tools",
        "MCP and Access": "Automation & Tools",
        # Operaciones & Gestión
        "Architecture Management": "Operaciones & Gestión",
        "Risk Management": "Operaciones & Gestión",
        "Project Governance": "Operaciones & Gestión",
        "KPIs and Metrics": "Operaciones & Gestión",
        "Objectives Review": "Operaciones & Gestión",
        "Professional Growth": "Operaciones & Gestión",
        "Sprint Planning": "Operaciones & Gestión",
        "Sprint Retrospective": "Operaciones & Gestión",
        "Jira Workflow Adoption": "Operaciones & Gestión",
        "Documentation Review": "Operaciones & Gestión",
        "Resource Utilization": "Operaciones & Gestión",
        "On-call Management": "Operaciones & Gestión",
        "Infrastructure Planning": "Operaciones & Gestión",
        "Application Deployment Strategy": "Operaciones & Gestión",
        "Application Performance": "Operaciones & Gestión",
        "Data Warehouse": "Operaciones & Gestión",
        "Data Center Migration": "Operaciones & Gestión",
        "VoIP Device Procurement": "Operaciones & Gestión",
        "E911 Migration": "Operaciones & Gestión",
        "MSP and Access": "Operaciones & Gestión",
        "NetTeam Program": "Operaciones & Gestión",
        "Vendor Communications": "Operaciones & Gestión",
        "Ticket Automation": "Operaciones & Gestión",
        "Automation Program Coordination": "Operaciones & Gestión",
    })

    # How to embed the transcript in each meeting note:
    #   "collapsed"     → wrapped in a `> [!example]- Transcript` callout
    #                     that Obsidian shows folded by default. Text is
    #                     there if you click, the graph stays clean.
    #                     RECOMMENDED.
    #   "full"          → transcript inline, expanded. Heavy notes.
    #   "summary_only"  → transcript NOT included in the meeting note.
    #                     The original `<id>.md` in Jarvis_Logs is still
    #                     the source of truth if you need the verbatim.
    #   "none"          → alias of "summary_only".
    transcript_mode: str = "collapsed"

    # When true, the end of every successful `--summarize` (and
    # `--re-summarize`) automatically writes the just-summarized
    # session into the configured vault. Off by default so users who
    # don't use Obsidian aren't surprised by a new folder appearing
    # under `~/obsidian_vault/Jarvis/`. Failures here NEVER fail the
    # summarize — they are logged as warnings.
    auto_on_summarize: bool = False

    # The vault is personal: nobody else can check off tasks in it, so
    # action items assigned to other people would sit unchecked
    # forever. When true (default), the exporter renders other people's
    # tasks pre-checked (`- [x]`) — informational, invisible to `not
    # done` queries — while your own tasks and unassigned ones stay
    # `- [ ]`.
    auto_check_others_tasks: bool = True


@dataclass
class ExportConfig:
    """Namespace for all outbound exporters.

    A separate `[export]` block keeps the per-exporter knobs grouped and
    leaves room for future targets (Notion, Anki, Logseq) without
    polluting the top-level config.
    """

    obsidian: ObsidianExportConfig = field(default_factory=ObsidianExportConfig)


@dataclass
class Config:
    audio: AudioConfig = field(default_factory=AudioConfig)
    whisper: WhisperConfig = field(default_factory=WhisperConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    diarize: DiarizeConfig = field(default_factory=DiarizeConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    summarize: SummarizeConfig = field(default_factory=SummarizeConfig)
    rag: RagConfig = field(default_factory=RagConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    export: ExportConfig = field(default_factory=ExportConfig)
    speakers: SpeakersConfig = field(default_factory=SpeakersConfig)
    system: str = SYSTEM
    # Tracking of fields set EXPLICITLY by the user (config.toml or CLI),
    # using dotted paths: "whisper.model_size", "audio.min_silence_ms".
    # Not serialized (init=False, hidden from repr). Used by auto-tuning
    # presets (e.g. WhisperX live snappy) to respect user overrides.
    user_overrides: set[str] = field(default_factory=set, repr=False)


def setup_cuda_libs() -> list[str]:
    """On Linux, add pip-installed CUDA libs to LD_LIBRARY_PATH.

    This must be called BEFORE importing faster_whisper / ctranslate2.
    Returns the list of added paths (may be empty if there is no GPU/libs).
    On macOS/Windows it is a no-op.

    Supports two directory layouts:
    - **Old** (torch ≤2.11, standalone nvidia-*-cu12):
      `nvidia/cublas/lib/libcublas.so.12`, `nvidia/cudnn/lib/libcudnn.so.9`
    - **New** (torch ≥2.12, grouped by major):
      `nvidia/cu13/lib/libcublas.so.13`, etc.

    Both layouts can coexist (e.g. torch 2.12 installed cu13 + the user
    installed standalone cu12 for faster-whisper). In that case both paths
    are added and the linker resolves by exact name (`.so.12` vs `.so.13`).
    """
    if SYSTEM != "Linux":
        return []

    candidates: list[Path] = []
    seen: set[str] = set()
    search_roots = []
    try:
        search_roots.extend(site.getsitepackages())
    except Exception:
        pass
    try:
        search_roots.append(site.getusersitepackages())
    except Exception:
        pass

    for root in search_roots:
        if not root or root in seen:
            continue
        seen.add(root)
        nvidia_root = Path(root) / "nvidia"
        if not nvidia_root.exists():
            continue
        # Old layout (standalone cu12).
        for sub in ("cublas/lib", "cudnn/lib"):
            p = nvidia_root / sub
            if p.exists():
                candidates.append(p)
        # New layout (torch ≥2.12 groups by major version: cu13, cu14, ...).
        # We iterate so we don't hardcode "cu13": if torch uses cu14 in the future, it's picked up.
        for sub in nvidia_root.iterdir():
            if sub.is_dir() and sub.name.startswith("cu") and sub.name[2:].isdigit():
                lib = sub / "lib"
                if lib.exists():
                    candidates.append(lib)

    if not candidates:
        return []

    # Dedupe preserving order (standalone cu12 comes first if present, so it
    # wins for CT2 which looks up .so.12 explicitly; cu13 is also added for torch).
    seen_paths: set[str] = set()
    deduped: list[Path] = []
    for c in candidates:
        s = str(c)
        if s not in seen_paths:
            seen_paths.add(s)
            deduped.append(c)

    new_paths = [str(p) for p in deduped]
    current = os.environ.get("LD_LIBRARY_PATH", "")
    parts = new_paths + ([current] if current else [])
    os.environ["LD_LIBRARY_PATH"] = ":".join(parts)
    return new_paths


def resolve_device(cfg: WhisperConfig) -> tuple[str, str]:
    """Resolve `auto` to a (device, compute_type) valid for faster-whisper.

    - cuda + float16 if there is an NVIDIA GPU.
    - cpu + int8 otherwise (good performance/quality on x86 with AVX2/AVX512
      and on Apple Silicon — CTranslate2 dispatches to the appropriate kernel).
    Call ONLY after setup_cuda_libs().
    """
    device = cfg.device
    if device == "auto":
        device = "cpu"
        try:
            import ctranslate2  # type: ignore

            if ctranslate2.get_cuda_device_count() > 0:
                device = "cuda"
        except Exception:
            device = "cpu"

    compute_type = cfg.compute_type
    if compute_type == "auto":
        compute_type = "float16" if device == "cuda" else "int8"

    return device, compute_type


def resolve_cpu_threads(cfg: WhisperConfig) -> int:
    """Return the number of threads to use on CPU (0 ⇒ os.cpu_count()).

    Useful for showing the user the effective value being used and for
    propagating to torch (pyannote) when there is no GPU. CTranslate2
    accepts 0 as "all available physical cores".
    """
    if cfg.cpu_threads and cfg.cpu_threads > 0:
        return cfg.cpu_threads
    return os.cpu_count() or 1


def detect_gpu_info() -> tuple[str | None, int | None]:
    """Return `(gpu_name, vram_mb)` for the first NVIDIA GPU, or (None, None).

    Uses `pynvml` (via nvidia-ml-py installed in base.lock) if available.
    Falls back to `nvidia-smi` via subprocess otherwise. Never raises: if
    nothing detects a GPU, returns (None, None).

    Call ONLY after `setup_cuda_libs()` (the CUDA libs must be on
    LD_LIBRARY_PATH for pynvml to work).
    """
    try:
        import pynvml  # type: ignore

        pynvml.nvmlInit()
        if pynvml.nvmlDeviceGetCount() > 0:
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            name_raw = pynvml.nvmlDeviceGetName(handle)
            name = name_raw.decode() if isinstance(name_raw, bytes) else name_raw
            mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            vram_mb = int(mem.total / (1024 * 1024))
            pynvml.nvmlShutdown()
            return name, vram_mb
        pynvml.nvmlShutdown()
    except Exception:
        pass

    try:
        import subprocess

        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        if r.returncode == 0 and r.stdout.strip():
            first = r.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first.split(",")]
            if len(parts) >= 2:
                try:
                    return parts[0], int(parts[1])
                except ValueError:
                    return parts[0], None
    except Exception:
        pass

    return None, None
