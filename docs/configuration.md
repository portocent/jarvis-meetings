# Configuration

Every key, with its default, is in [`config.example.toml`](../config.example.toml).

## Configuration

Jarvis optionally reads `~/.config/jarvis/config.toml` (on Linux/macOS;
`%APPDATA%/jarvis/config.toml` on Windows). Anything not in there uses
the code's defaults. CLI flags always win over the file.

### Start from the example

The `config.example.toml` file (at the repo root) lists **every**
available field with its defaults and comments. Use it as a reference. To
create your own:

```bash
cp config.example.toml ~/.config/jarvis/config.toml
$EDITOR ~/.config/jarvis/config.toml
```

Or let Jarvis generate a briefer template for you:

```bash
./jarvis-cli --init-config       # creates ~/.config/jarvis/config.toml
./jarvis-cli --init-config --force   # overwrites if it already exists
```

And to use a TOML outside the canonical location:

```bash
./jarvis-cli --config /path/to/my-config.toml
```

When Jarvis loads a file it confirms it on startup with
`📄 Config: …`. If there are unknown keys or invalid types, it reports
them as `⚠️ Config: …` and keeps running with the defaults.

### What you almost always want to tweak

```toml
[whisper]
language = "es"               # or "en", or "auto"
proper_nouns = [
  "Jacobo",                   # names of your recurring team / clients
  # "María",
  # "BIZSYS",                  # internal products / jargon
]
```

### Tuning by symptom

| Symptom | What to tweak | How |
|---|---|---|
| Chunks fragmented at every micropause | `audio.silence_rms` | raise to 350-500 |
| Never cuts and always hits the ceiling | `audio.silence_rms` | lower to 150-200 |
| Beginnings of words are lost | `audio.pre_roll_ms` | raise to 500 |
| Mic sounds quiet (`lvl mic=<200`) | PulseAudio first, then `audio.mic_gain` | `pactl set-source-volume @DEFAULT_SOURCE@ 130%`, then raise gain to 2.0 |
| System audio low | `audio.system_gain` or `audio.dynaudnorm_g_system` | gain 1.3-1.5; dynaudnorm 18-20 |
| Accents introduce invented words | `whisper.compression_ratio_threshold` | lower to 2.4 (stricter) |
| Whisper drops valid speech | `whisper.no_speech_threshold` | lower to 0.5 |
| Whisper inserts "Subtitles by …" or similar | `whisper.hallucination_blacklist` | already covered by default; extend the list for new cases |

The full reference for every field is in `config.example.toml`.

## AI layer — provider-agnostic LLM client

Once a session is transcribed and the speakers are mapped, the next phase
is sending the `.md` to an LLM for a summary + decisions + action items +
topics (see §5.18 below). The infrastructure lives in `jarvis/llm/` and is
configured under `[llm]` in `config.toml`.

The MVP is **provider-agnostic by design**: instead of binding to a single
vendor SDK, Jarvis speaks the **OpenAI Chat Completions HTTP protocol**,
which is the de-facto lingua franca of LLM endpoints. The same client
talks to all of these by changing three fields (`base_url`,
`api_key_env`, `model`):

| Provider     | base_url                              | api_key_env          | example model                       |
|--------------|---------------------------------------|----------------------|-------------------------------------|
| OpenRouter   | `https://openrouter.ai/api/v1`        | `OPENROUTER_API_KEY` | `anthropic/claude-sonnet-4.5`       |
| OpenAI       | `https://api.openai.com/v1`           | `OPENAI_API_KEY`     | `gpt-4o`                            |
| Ollama       | `http://localhost:11434/v1`           | `OLLAMA_API_KEY` (any) | `llama3.1:8b`                     |
| vLLM         | `http://localhost:8000/v1`            | (any)                | `meta-llama/Llama-3.1-8B-Instruct`  |
| LM Studio    | `http://localhost:1234/v1`            | (any)                | (whatever you loaded)               |

> **OpenRouter is the default** because it gives you a single API key
> with access to 100+ models (Claude, GPT, Gemini, Llama, Mistral,
> Qwen, DeepSeek, etc.) — perfect for trying different models for the
> §5.18 summarization without juggling provider accounts.
>
> If you want to use your **Claude Pro/Max subscription** directly
> (no API key, no per-token cost), that path is **not currently
> supported** — Anthropic does not expose subscription billing through
> their REST API, only through their official Agent SDK / Claude Code
> CLI. A future `claude_subscription` backend can be plugged into the
> registry if you change your mind (see §7).

### Quick setup (OpenRouter, recommended)

```bash
# 1) Get a key at https://openrouter.ai/keys
export OPENROUTER_API_KEY=sk-or-...

# 2) Smoke test the stack
./jarvis-cli --llm-smoke
# or with a custom prompt:
./jarvis-cli --llm-smoke "What is the capital of France?"
```

Expected output:

```
🧠 LLM smoke test
   provider: openai_compat
   model:    anthropic/claude-sonnet-4.5
   url:      https://openrouter.ai/api/v1
   audit:    /home/<you>/Jarvis_Logs/llm_calls.jsonl
   prompt:   "Say 'hello world' and nothing else."

📝 Response:
   hello world

📊 Stats:
   tokens:    12 in  /  3 out
   latency:   1240 ms
   cost:      $0.000081 USD
   stop:      stop
   actual model: anthropic/claude-sonnet-4.5
```

`❌ Auth: No API key found in $OPENROUTER_API_KEY` → export the key first.
`❌ Config: Model 'foo/bar' not found` → check the model name on the provider.
`⚠️  Transport: ...` → the server is unreachable; check `base_url` / network.

### Switching to OpenAI directly

Add to `~/.config/jarvis/config.toml`:

```toml
[llm.openai_compat]
base_url    = "https://api.openai.com/v1"
api_key_env = "OPENAI_API_KEY"
model       = "gpt-4o"
```

And `export OPENAI_API_KEY=sk-...`.

### Switching to Ollama (local, free, offline)

```bash
ollama pull llama3.1:8b
ollama serve &
export OLLAMA_API_KEY=local   # any value; Ollama does not validate it
```

```toml
[llm.openai_compat]
base_url    = "http://localhost:11434/v1"
api_key_env = "OLLAMA_API_KEY"
model       = "llama3.1:8b"
```

For local URLs (`localhost` / `127.0.0.1`), the missing-key check is
silently bypassed: the client uses the stub `"local"` when the env var
is unset, because Ollama / vLLM / LM Studio do not validate it.

### Presets (`--llm-preset NAME`)

Editing the TOML for each model is tedious when you're comparing options.
The `--llm-preset` flag applies a named bundle of overrides on top of the
config, just for that run. List all available presets with:

```bash
./jarvis-cli --list-llm-presets
```

Built-in (16, abbreviated):

| Preset | Model | Why use it |
|---|---|---|
| `openrouter-claude` | `anthropic/claude-sonnet-4.5` | best balance, default |
| `openrouter-claude-haiku` | `anthropic/claude-3.5-haiku` | cheap & fast Claude |
| `openrouter-gpt` | `openai/gpt-4o` | GPT-4o via OpenRouter |
| `openrouter-gpt-mini` | `openai/gpt-4o-mini` | cheap GPT |
| `openrouter-gemini` | `google/gemini-2.5-pro` | Gemini Pro via OpenRouter |
| `openrouter-gemini-flash` | `google/gemini-2.5-flash` | cheap & fast Gemini |
| `openrouter-llama` | `meta-llama/llama-3.3-70b-instruct` | open-weight, hosted |
| `openrouter-deepseek` | `deepseek/deepseek-chat` | cheap, strong reasoning |
| `openai` | `gpt-4o` | OpenAI direct (no markup) |
| `openai-mini` | `gpt-4o-mini` | OpenAI direct, cheap |
| `gemini` | `gemini-2.5-pro` | Google AI Studio direct |
| `gemini-flash` | `gemini-2.5-flash` | **free tier**: 60 req/min |
| `ollama` | `llama3.1:8b` | local, no cost, offline |
| `ollama-qwen` | `qwen2.5:14b` | local, stronger if you have RAM |
| `lmstudio` | (whatever you loaded) | local via LM Studio |
| `vllm` | `meta-llama/Llama-3.1-8B-Instruct` | local via vLLM |

Examples:

```bash
# Try Gemini Flash (free tier) once, without changing the config
./jarvis-cli --llm-preset gemini-flash --llm-smoke "Tell me a joke"

# Compare two models on the same prompt
./jarvis-cli --llm-preset openrouter-claude    --llm-smoke "Summarize TCP/IP"
./jarvis-cli --llm-preset openrouter-deepseek  --llm-smoke "Summarize TCP/IP"

# Use a local Ollama model when you're offline
./jarvis-cli --llm-preset ollama --llm-smoke
```

#### Custom presets

Define your own under `[llm.presets.<name>]` in
`~/.config/jarvis/config.toml`. A custom preset with the same name as a
built-in **shadows it** (yours wins):

```toml
[llm.presets.my-jarvis]
description = "OpenRouter Sonnet with my fork attribution"
base_url    = "https://openrouter.ai/api/v1"
api_key_env = "OPENROUTER_API_KEY"
model       = "anthropic/claude-sonnet-4.5"
extra_headers = { "HTTP-Referer" = "https://github.com/me/fork", "X-Title" = "Jarvis (fork)" }

[llm.presets.corp]
description = "Internal LLM proxy in front of Azure OpenAI"
base_url    = "https://llm-proxy.internal.example.com/v1"
api_key_env = "CORP_LLM_TOKEN"
model       = "gpt-4o"
```

Then:

```bash
./jarvis-cli --llm-preset my-jarvis --llm-smoke
./jarvis-cli --llm-preset corp --llm-smoke
```

### Audit log

Every LLM call appends a single JSON line to
`~/Jarvis_Logs/llm_calls.jsonl` (path is configurable). Inspect with `jq`:

```bash
# Last 5 calls
tail -n 5 ~/Jarvis_Logs/llm_calls.jsonl | jq '{ts, model, input_tokens, output_tokens, cost_usd, latency_ms}'

# Total cost so far (only providers that report cost — OpenRouter does;
# OpenAI direct does not)
jq -s 'map(select(.cost_usd) | .cost_usd) | add' ~/Jarvis_Logs/llm_calls.jsonl
```

We only log token counts, cost, latency and prompt/response **sizes** —
not the prompt or response content itself. The full structured audit
(with sanitization + retention policies) lives in §5.23 of the roadmap.

### Programmatic usage

Callers stay provider-agnostic — they only see the `LLMClient` ABC:

```python
from jarvis.config import Config
from jarvis.configfile import load_config_file, apply_config_data
from jarvis.llm import make_client

cfg = Config()
apply_config_data(cfg, load_config_file()[0])

client = make_client(cfg)
response = client.complete(
    "Summarize this meeting transcript:\n\n" + open("session.md").read(),
    system="You are a meeting note-taker. Be concise and factual.",
    max_tokens=4096,
)
print(response.text)
```

The `MockLLMClient` (in `jarvis.llm.mock`) lets you script deterministic
responses for prompt iteration without hitting any provider.

### Adding a new provider

The registry lives in `jarvis/llm/__init__.py`:

```python
def _build_my_provider(cfg):
    from .my_provider import MyProviderClient
    return MyProviderClient(...)

_REGISTRY["my_provider"] = _build_my_provider
```

Plus a sub-config dataclass in `jarvis/config.py`, a schema in
`jarvis/configfile.py`, and the new provider becomes selectable via
`[llm] provider = "my_provider"`. No caller needs to be touched.

## Post-session summarization

Once a session finishes recording and transcribing, Jarvis sends the
`.md` transcript to the configured LLM and produces six new files in
the same session folder:

| File | Content |
|---|---|
| `<session>.summary.md` | Flowing narrative (200-400 words) in the same language as the transcript |
| `<session>.decisions.json` | `[{id, text, owner, context, source_ts}]` |
| `<session>.action_items.json` | `[{id, task, assignee, due, source_ts, source_speaker}]` |
| `<session>.topics.json` | List of 3-5 short topic strings (`["AWS migration", "Q3 roadmap", …]`) — used by the Obsidian exporter to build `Topics/<name>.md` nodes |
| `<session>.architecture.md` | Architecture-focused brief (topics, risks/trade-offs, decisions, open questions, tasks). Written only when the meeting has architecture-relevant content. See `[summarize.architecture]` |
| `<session>.architecture.json` | `{architecture_topics, architecture_decisions, architecture_tasks, risks, open_questions}` — each item tagged `evidence: explicit\|inferred` |
| `<session>.summary.metrics.json` | `{provider, model, tokens, cost, latency, retries, schema_errors, ...}` (combined summary + architecture pass) |
| `<session>.summary.hash` | sha256 of the transcript (for idempotency) |

> The architecture pass is a **second LLM call** that runs after the summary
> (enabled by default via `[summarize.architecture]`). It is best-effort — a
> failure or "no architecture content" never blocks the primary summary. It
> roughly doubles the tokens of a summarize run. Backfill older sessions with
> `./jarvis-cli --architecture <id>` or `--architecture-all` without touching
> their existing summaries.

### Trigger modes (default: manual)

By **default the pipeline is OFF** at session close. The recommended
workflow is:

```
record → label speakers → re-finalize → summarize
```

so the LLM sees real names (`Alice`, `Bob`) instead of `SPEAKER_01` /
`SPEAKER_02` from the diarizer — which makes
`decisions.json` / `action_items.json` actually useful (you get
`"owner": "Alice"` instead of `"owner": "SPEAKER_01"`).

Right after a normal recording ends, Jarvis prints exactly the 3
commands you need next:

```
➡️  Next steps (manual):
   1) Label speakers (interactive, recommended):
        ./jarvis-cli --label-speakers session_20260519_103000
   2) Regenerate transcript with real names:
        ./jarvis-cli --re-finalize session_20260519_103000
   3) Run AI summary (decisions + action items):
        ./jarvis-cli --summarize session_20260519_103000
```

#### Auto-trigger (opt-in)

If you don't care about per-speaker attribution (monologues, dictation,
quick test recordings) or you'd rather summarize first and re-summarize
later, you can enable auto:

- **Globally**, in `~/.config/jarvis/config.toml`:
  ```toml
  [summarize]
  auto = true
  ```
- **For one recording only**, pass `--auto-summarize` on the command:
  ```bash
  ./jarvis-cli --diarize whisperx --auto-summarize
  ```
- **Inverse**: disable auto for one run when it's globally enabled:
  ```bash
  ./jarvis-cli --diarize whisperx --no-summarize
  ```

> **Note**: `--summarize <id>` is a standalone command (it does NOT
> record — it takes an existing session ID and runs the pipeline). For
> opt-in DURING a recording, use `--auto-summarize`.

If the LLM call fails for any reason (no credentials, rate limit,
transport error, schema retries exhausted), Jarvis logs a warning with
the recovery command and exits cleanly. Your transcript and `.wav`s are
always preserved.

### Manual mode

Run on an existing session at any time:

```bash
# Skips if the transcript hasn't changed since last run
./jarvis-cli --summarize session_20260519_093222

# Force a fresh call even if the hash matches
./jarvis-cli --re-summarize session_20260519_093222

# Try a different model just for this run
./jarvis-cli --re-summarize session_20260519_093222 --llm-preset gemini-flash
```

### Output language

By default, the summary and JSON values are produced in the **same
language as the transcript** (detected from `metadata.language`). You can
force a different language in config:

```toml
[summarize]
language = "en"   # or "es", "fr", "Japanese", "formal English", ...
```

### Idempotency

Each successful run stores `sha256(transcript.md)` in
`<session>.summary.hash`. The next call compares — if it matches, the
pipeline skips and prints:

```
⏭️  Summary up-to-date for session_20260519_093222 (transcript hash matches).
   Use --re-summarize to force.
```

This is useful after `--re-finalize` (speaker name changes alter the
transcript, so the hash changes, so the next run re-summarizes
automatically). To force a fresh call without editing the transcript,
use `--re-summarize`.

### Size guardrail

If the transcript estimated tokens (`len(transcript) / 4`) exceed
`[llm].max_input_tokens` (default 180,000), the pipeline aborts with a
clear error pointing to the future map-reduce pipeline (§7.2). It does
NOT silently fall back. Typical 4-6 h meetings (≈60-90K tokens) fit
comfortably.

### Schema validation + retry

The LLM is asked to return a strict format: narrative summary, then the
literal separator `---JSON---` on its own line, then a JSON object.
Jarvis validates the JSON with `pydantic`; on schema failure it retries
up to `max_retries` times (default 2), each retry feeding the previous
error back to the model asking for correction. After
`max_retries + 1` failed attempts, the pipeline raises
`SummarySchemaError`.

### Inspecting outputs

```bash
ls -la ~/Jarvis_Logs/sessions/session_20260519_093222/
# session_20260519_093222.md
# session_20260519_093222.summary.md
# session_20260519_093222.decisions.json
# session_20260519_093222.action_items.json
# session_20260519_093222.topics.json
# session_20260519_093222.summary.metrics.json
# session_20260519_093222.summary.hash

cat ~/Jarvis_Logs/sessions/session_20260519_093222/session_20260519_093222.summary.md

jq '.[] | {task, assignee, due}' ~/Jarvis_Logs/sessions/session_20260519_093222/session_20260519_093222.action_items.json
```

### Programmatic use

```python
from jarvis.config import Config
from jarvis.configfile import load_config_file, apply_config_data
from jarvis.pipelines.summarize import summarize_session

cfg = Config()
apply_config_data(cfg, load_config_file()[0])

# Use any pre-built LLMClient (handy with MockLLMClient for prompt iteration)
result = summarize_session(cfg, "session_20260519_093222")
if result:
    print(result.summary_md)
    for d in result.decisions:
        print(f"  • DECISION: {d['text']} ({d['owner']})")
    for a in result.action_items:
        print(f"  • ACTION:   {a['task']} → {a['assignee']} (due {a['due']})")
```
