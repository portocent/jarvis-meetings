# Contributing to Jarvis

Thank you for your interest in improving Jarvis! Jarvis is designed for local meeting transcription, diarization, knowledge graph integration (Obsidian), and AI meeting intelligence (summaries, architecture briefs, RAG Q&A).

This guide helps you set up your development environment, understand the repository architecture, and contribute new features or skills.

---

## Quick Start (Development Setup)

Jarvis uses [`uv`](https://docs.astral.sh/uv/) for fast, deterministic Python environment management.

### 1. Prerequisites
- Python 3.10+ (Python 3.13 recommended)
- `uv` installed (`curl -LsSf https://astral.sh/uv/install.sh | sh`)
- `ffmpeg` installed on your system (e.g. `sudo pacman -S ffmpeg` or `brew install ffmpeg`)

### 2. Set up Virtual Environment
```bash
# Clone the repository
git clone https://github.com/your-username/assistant.git
cd assistant

# Run the idempotent setup script
./scripts/setup.sh

# Install Jarvis in editable mode with the dev tools (pytest, ruff)
uv pip install --python .venv/bin/python -e ".[dev]"
```

### 3. Run Tests
The suite is hermetic: it needs no GPU, no audio devices and no network, and
only touches `tmp_path`, never your real sessions or vault.
```bash
.venv/bin/pytest
.venv/bin/pytest -m e2e          # only the end-to-end exporter tests
.venv/bin/pytest -m 'not slow'   # skip the slow tests while iterating
```

### 4. Code Formatting and Linting
We use [`ruff`](https://docs.astral.sh/ruff/) for fast linting:
```bash
.venv/bin/ruff check .
.venv/bin/ruff format .
```

---

## Creating or Customizing Skills (Prompts in Markdown)

Jarvis uses a **Skill System** where AI prompts and instructions live in clean Markdown files under `jarvis/skills/*.md`. You do **not** need to write Python code to improve prompts or create new skills.

### Directory Structure
- `jarvis/skills/*.md`: Built-in skills packaged with Jarvis.
- `~/.config/jarvis/skills/*.md`: User overrides or custom private skills.

### Skill File Format
A skill is a Markdown file with YAML frontmatter:

```markdown
---
name: my_new_skill
description: "Generates action item tickets for Jira or Linear"
version: "1.0.0"
author: "Your Name"
model_settings:
  temperature: 0.2
  max_output_tokens: 2000
parameters:
  - language
  - transcript_md
user_template: |
  Review the following transcript and extract tasks:

  {transcript_md}
---

You are a technical project manager. You extract tasks from meeting transcripts.

Output language: {language}.

OUTPUT FORMAT:
- Output Markdown bullet points with task, assignee, and priority.
```

### Listing Available Skills
Check all discovered skills with:
```bash
./jarvis-cli --list-skills
```

### Testing Your Skill
Whenever you add or modify a skill, run the skill tests:
```bash
.venv/bin/pytest tests/test_skills.py
```

---

## Repository Architecture

```
jarvis/
├── jarvis/
│   ├── skills/               # Markdown skills (summarize, architecture, topic synthesis)
│   │   ├── loader.py         # Skill loader and parameter interpolator
│   │   └── *.md              # Skill prompt definitions
│   ├── pipelines/            # LLM pipelines
│   │   ├── summarize.py      # Meeting summary + decisions + actions + architecture
│   │   ├── topic_synthesis.py # Living topic syntheses across meetings
│   │   └── workstream.py     # Files new meetings into workstream hubs
│   ├── llm/                  # Provider-agnostic OpenAI-compatible LLM client
│   ├── export_obsidian.py    # Exporter for Obsidian vaults
│   ├── capture.py            # FFmpeg dual-capture (mic + system audio)
│   ├── transcribe.py         # Whisper transcription engine
│   ├── diarize.py            # Speaker diarization (Pyannote / WhisperX)
│   ├── storage.py            # Session storage and JSON/TXT/MD serialization
│   ├── config.py             # Dataclasses and hardware auto-detection
│   ├── configfile.py         # TOML configuration loader (~/.config/jarvis/config.toml)
│   └── cli.py                # Command-line interface and dispatch
├── tests/                    # Hermetic unit tests
├── tools/                    # Diagnostics (doctor.py), benchmarks, evaluation
├── scripts/                  # Bootstrap and OS audio configuration scripts
└── pyproject.toml            # Project metadata and tool configuration
```

---

## Contribution Guidelines

1. **Keep it simple (Ponytail principle)**:
   - Prefer standard library over external dependencies.
   - Avoid unnecessary abstractions (no single-implementation interfaces, no speculative code).
   - Write clear, concise code.
2. **Hermetic tests**:
   - Every new feature or bug fix should include a fast, isolated unit test in `tests/`.
   - Tests should not require real hardware, network connections, or GPU access.
3. **Commit Messages**:
   - Write concise, descriptive commit messages matching existing repository style (e.g. `Add Jira export skill in skills/jira.md`).
4. **Pull Requests**:
   - Ensure all tests pass before submitting (`.venv/bin/pytest`).
   - Ensure linter passes (`.venv/bin/ruff check .`).
5. **Language**:
   - The README, user docs, code and comments are in English. Design records
     (`docs/adr/`, `docs/designs/`) may be in Spanish.
