#!/usr/bin/env python
"""Compare LLM models on jarvis's real summarize pipeline.

Runs the exact production summarize flow (same prompts, same JSON schema
validation) over a session copy for each candidate model, then audits the
results:

  - pipeline metrics: tokens in/out, latency, retries, schema_errors
  - deterministic grounding checks ($0): speaker names / source timestamps /
    topics in the summary must be traceable to the transcript
  - optional LLM-as-judge pass (--judge) scoring faithfulness/completeness

Usage:
    ./tools/compare_llm.py [SESSION_ID] \
        --models go-ds41flash go-glm53flash gemini-3.5-flash-lite \
        [--judge gemini-3.1-pro] [--out DIR] [--config PATH]

Each --models entry is either a preset name (custom `[llm.presets.*]` or
built-in) or a raw model ID resolved against your `[llm.openai_compat]`
config. The real session is never touched: everything runs on copies under
the output directory.

Cost estimates use the inline PRICES table (USD per 1M tokens). OpenCode
Go models are billed inside the $10/mo subscription quota, so their
marginal cost is $0 within limits — the table still shows list prices.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Bootstrap: re-exec with the repo venv if run with a python lacking deps
# (e.g. `./tools/compare_llm.py` from a shell without the venv activated).
try:
    import openai  # noqa: F401
except ModuleNotFoundError:
    _venv_py = Path(__file__).resolve().parent.parent / ".venv" / "bin" / "python"
    if _venv_py.exists() and sys.executable != str(_venv_py):
        os.execv(str(_venv_py), [str(_venv_py), str(Path(__file__).resolve()), *sys.argv[1:]])
    raise

# Fallback: source the OpenCode Go key from opencode's auth store when the
# shell didn't export it (interactive zsh does, cron/others may not).
if not os.environ.get("OPENCODE_GO_API_KEY"):
    try:
        _auth = json.loads(
            (Path.home() / ".local/share/opencode/auth.json").read_text())
        _key = (_auth.get("opencode-go") or {}).get("key")
        if _key:
            os.environ["OPENCODE_GO_API_KEY"] = _key
    except (OSError, json.JSONDecodeError):
        pass

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import argparse  # noqa: E402
import copy  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import time  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402

from jarvis.config import Config  # noqa: E402
from jarvis.configfile import apply_config_data, load_config_file  # noqa: E402
from jarvis.llm import resolve_preset  # noqa: E402
from jarvis.llm.client import LLMError  # noqa: E402
from jarvis.pipelines.summarize import SummarizeError, summarize_session  # noqa: E402
from jarvis.storage import resolve_session_dir  # noqa: E402

# List prices (USD per 1M tokens: input, output) for the "est cost" column.
PRICES: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-pro": (2.00, 12.00),
    "gemini-3.1-pro-preview": (2.00, 12.00),
    "gemini-3.8-flash": (0.75, 3.75),
    "deepseek-v4.1-flash": (0.15, 0.60),
    "deepseek-v4-flash": (0.15, 0.60),
    "glm-5.3-flash": (0.15, 0.50),
    "mimo-v2.6-flash": (0.14, 0.28),
    "mimo-v2.5": (0.14, 0.28),
    "qwen3.8-flash": (0.15, 0.47),
    "minimax-m2.7": (0.30, 1.20),
}

JUDGE_SYSTEM = (
    "You are a strict, neutral evaluator of meeting summaries. "
    "Compare the summary against the raw transcript and return ONLY the "
    "requested JSON object — no markdown fences, no extra text."
)

JUDGE_PROMPT = """\
You are auditing an automatically generated meeting summary against the \
full transcript it was derived from.

TRANSCRIPT:
{transcript}

SUMMARY TO EVALUATE:
{summary}

STRUCTURED EXTRACTS (decisions and action items produced alongside):
{structured}

Return ONE JSON object with EXACTLY this shape:
{{
  "faithfulness": <1-10, every claim in the summary must be supportable \
from the transcript>,
  "completeness": <1-10, key decisions / action items / topics of the \
meeting are captured>,
  "hallucinations": [{{"claim": "...", "why": "not supported by transcript"}}],
  "speaker_errors": ["attributed X to A when the transcript shows B"]
}}

RULES:
- List a claim as a hallucination only when you are sure the transcript \
does NOT support it.
- speaker_errors: only mismatched ATTRIBUTIONS of speech, not mere mentions.
- Empty lists when nothing found. JSON only.
"""


@dataclass
class ModelResult:
    entry: str
    model: str = ""
    status: str = "ok"
    error: str = ""
    in_tok: int = 0
    out_tok: int = 0
    latency_s: float = 0.0
    retries: int = 0
    schema_errors: int = 0
    speaker_err: int = 0
    ts_err: int = 0
    topic_miss: int = 0
    faithfulness: str = "—"
    completeness: str = "—"
    hallucinations: list = field(default_factory=list)
    judge_error: str = ""
    summary_md: str = ""


def resolve_entry(entry: str, cfg: Config) -> tuple[str, str, str, dict[str, str]]:
    """Map a --models entry to (model, base_url, api_key_env, extra_headers).

    Preset name (custom or built-in) wins; anything else is a raw model ID
    resolved against the configured `[llm.openai_compat]` provider.
    """
    try:
        p = resolve_preset(entry, cfg.llm.custom_presets)
        return p.model, p.base_url, p.api_key_env, dict(p.extra_headers)
    except KeyError:
        sub = cfg.llm.openai_compat
        return entry, sub.base_url, sub.api_key_env, dict(sub.extra_headers or {})


def _estimate(model: str, in_tok: int, out_tok: int) -> float:
    price = PRICES.get(model) or PRICES.get(model.split("/")[-1])
    if price is None:
        return 0.0
    return in_tok * price[0] / 1e6 + out_tok * price[1] / 1e6


def check_grounding(md_text: str, structured: list[dict], topics: list[str]) -> tuple[int, int, int]:
    """Deterministic traceability audit. Returns (speaker_err, ts_err, topic_miss).

    - speaker_err: owner/assignee/source_speaker values that appear nowhere
      in the transcript (invented speakers — the SPEAKER_01 failure mode).
    - ts_err: source_ts not present as a `[HH:MM:SS]` transcript marker.
    - topic_miss: topics not found (casefolded substring) in the transcript.
    """
    low = md_text.casefold()
    ts_markers = set(re.findall(r"`\[([0-9:]{4,8})\]`", md_text))

    speakers = ts_bad = 0
    for item in structured:
        for key in ("owner", "assignee", "source_speaker"):
            name = (item.get(key) or "").strip()
            if name and f"**{name}**" not in md_text and name.casefold() not in low:
                speakers += 1
        ts = (item.get("source_ts") or "").strip()
        if ts and ts not in ts_markers:
            ts_bad += 1

    topics_bad = 0
    for topic in topics:
        t = re.sub(r"[\s.,;:!?]+$", "", str(topic)).casefold().strip()
        if t and t not in low:
            topics_bad += 1
    return speakers, ts_bad, topics_bad


def _extract_json(text: str) -> dict:
    """Pull the first JSON object out of a judge response."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object found")
    return json.loads(text[start : end + 1])


def run_judge(judge_entry: str, cfg: Config, md_text: str, summary_md: str,
              structured: list[dict]) -> tuple[dict | None, str]:
    """One judge pass. Returns (verdict|None, last_error)."""
    from jarvis.llm.openai_compat import OpenAICompatibleClient

    model, base_url, api_key_env, headers = resolve_entry(judge_entry, cfg)
    client = OpenAICompatibleClient(
        model=model, base_url=base_url, api_key_env=api_key_env,
        extra_headers=headers,
    )
    from jarvis.skills import load_skill

    judge_skill = load_skill("judge", fallback_prompt=JUDGE_PROMPT)
    prompt = judge_skill.render_system(
        transcript=md_text[:120_000],
        summary=summary_md[:8000],
        structured=json.dumps(structured, ensure_ascii=False, indent=1)[:8000],
    )
    last_err = ""
    for _ in range(2):
        try:
            resp = client.complete(prompt, system=JUDGE_SYSTEM, max_tokens=2000)
            return _extract_json(resp.text), ""
        except (LLMError, ValueError, KeyError, TypeError) as e:
            last_err = f"{type(e).__name__}: {e}"
    return None, last_err


def latest_session(sessions_root: Path) -> str:
    """Most recent session that has both .md and .json (any layout)."""
    best = ""
    for md in sessions_root.rglob("session_*.md"):
        sid = md.name[: -len(".md")]
        if md.with_name(f"{sid}.json").exists() and sid > best:
            best = sid
    if not best:
        raise SystemExit(f"No finalized sessions found under {sessions_root}")
    return best


def slug(entry: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", entry)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("session", nargs="?", default=None,
                    help="Session ID (default: most recent finalized one)")
    ap.add_argument("--models", nargs="+", required=True,
                    help="Preset names or raw model IDs to compare")
    ap.add_argument("--judge", default=None, metavar="PRESET_OR_ID",
                    help="Strong judge model (NOT one of --models) scoring "
                         "faithfulness/completeness (~$0.03/pass with "
                         "gemini-3.1-pro-preview)")
    ap.add_argument("--out", default=str(Path.home() / "Jarvis_Logs/model_compare"),
                    help="Output root (default: ~/Jarvis_Logs/model_compare)")
    ap.add_argument("--config", default=None, help="Alternative config.toml")
    args = ap.parse_args()

    cfg = Config()
    apply_config_data(cfg, load_config_file(
        Path(args.config).expanduser() if args.config else None)[0])

    session_id = args.session or latest_session(cfg.paths.sessions_dir)
    try:
        real_dir = resolve_session_dir(cfg.paths.sessions_dir, session_id)
    except FileNotFoundError as e:
        print(f"❌ {e}")
        return 1
    if not (real_dir / f"{session_id}.md").exists():
        print(f"❌ {session_id}: no transcript (.md) — finalize the session first")
        return 1

    out_root = Path(args.out).expanduser() / time.strftime("%Y%m%d_%H%M%S")
    print(f"📊 Comparing {len(args.models)} model(s) on {session_id}")
    print(f"   output: {out_root}\n")

    if args.judge:
        judge_model = resolve_entry(args.judge, cfg)[0]
        if judge_model in [resolve_entry(m, cfg)[0] for m in args.models]:
            print(f"⚠️  judge '{args.judge}' is also a candidate — bias risk")

    md_text = (real_dir / f"{session_id}.md").read_text(encoding="utf-8")
    results: list[ModelResult] = []
    last_structured: list[dict] = []
    for model_entry in args.models:
        res = ModelResult(entry=model_entry)
        work = out_root / slug(model_entry) / "sessions"
        try:
            model, base_url, api_key_env, headers = resolve_entry(model_entry, cfg)
            sdir = work / session_id
            sdir.mkdir(parents=True)
            for ext in (".md", ".json"):
                shutil.copy2(real_dir / f"{session_id}{ext}", sdir / f"{session_id}{ext}")

            cfg2 = copy.deepcopy(cfg)
            cfg2.paths.sessions_dir = work
            sub = cfg2.llm.openai_compat
            sub.model, sub.base_url = model, base_url
            sub.api_key_env, sub.extra_headers = api_key_env, headers
            sub.audit_log = ""

            summarize_session(cfg2, session_id, force=True, printer=lambda _: None)

            metrics = json.loads(
                (sdir / f"{session_id}.summary.metrics.json").read_text())
            last_structured = (
                json.loads((sdir / f"{session_id}.action_items.json").read_text())
                + json.loads((sdir / f"{session_id}.decisions.json").read_text())
            )
            try:
                topics = json.loads((sdir / f"{session_id}.topics.json").read_text())
            except FileNotFoundError:
                topics = []

            res.model = metrics.get("model", model)
            res.in_tok = metrics.get("input_tokens", 0)
            res.out_tok = metrics.get("output_tokens", 0)
            res.latency_s = round(metrics.get("latency_ms", 0) / 1000, 1)
            res.retries = metrics.get("retries", 0)
            res.schema_errors = len(metrics.get("schema_errors", []) or [])
            res.speaker_err, res.ts_err, res.topic_miss = check_grounding(
                md_text, last_structured, topics)
            res.summary_md = (sdir / f"{session_id}.summary.md").read_text(
                encoding="utf-8")
        except (SummarizeError, LLMError, FileNotFoundError,
                json.JSONDecodeError, OSError) as e:
            res.status = "error"
            res.error = f"{type(e).__name__}: {e}"
        results.append(res)
        if res.status == "ok":
            print(f"   ✓ {model_entry}: {res.in_tok} in / {res.out_tok} out, "
                  f"{res.latency_s}s, est ${_estimate(res.model, res.in_tok, res.out_tok):.4f}")
        else:
            print(f"   ✗ {model_entry}: {res.error[:100]}")

    # ----- judge pass -----
    if args.judge:
        print(f"\n   🧑‍⚖️  judge: {args.judge}")
        for res in results:
            if res.status != "ok":
                continue
            verdict, jerr = run_judge(
                args.judge, cfg, md_text, res.summary_md, last_structured)
            if verdict is not None:
                res.faithfulness = str(verdict.get("faithfulness", "—"))
                res.completeness = str(verdict.get("completeness", "—"))
                res.hallucinations = verdict.get("hallucinations", []) or []
                print(f"      {res.entry}: faithf {res.faithfulness}, "
                      f"compl {res.completeness}, "
                      f"{len(res.hallucinations)} hallucinations")
            else:
                res.judge_error = jerr
                print(f"      {res.entry}: judge error → {jerr[:100]}")

    # ----- table -----
    judge_cols = bool(args.judge)
    hdr = ("| model | in tok | out tok | est cost $ | latency s | retries | "
           "schema_err | speaker_err | ts_err | topic_miss"
           + (" | faithf. | compl. |" if judge_cols else ""))
    lines = [hdr, "|" + "---|" * (11 if judge_cols else 9)]
    for res in results:
        if res.status != "ok":
            lines.append(f"| {res.entry} | ERROR: {res.error[:70]} |")
            continue
        est = f"{_estimate(res.model, res.in_tok, res.out_tok):.4f}"
        row = (f"| {res.model or res.entry} | {res.in_tok} | {res.out_tok} | {est} | "
               f"{res.latency_s} | {res.retries} | {res.schema_errors} | "
               f"{res.speaker_err} | {res.ts_err} | {res.topic_miss}")
        if judge_cols:
            row += f" | {res.faithfulness} | {res.completeness}"
        lines.append(row + " |")
    table = "\n".join(lines)
    print("\n" + table)

    # ----- report -----
    report = [f"# Model comparison — {session_id}\n", table, ""]
    if args.judge:
        report.append(
            f"_Judge: {args.judge}. OpenCode Go models run inside the $10/mo "
            "subscription quota — their marginal cost is $0 within limits; "
            "'est cost' shows list prices._\n")
    for res in results:
        report.append(f"\n## {res.entry}\n")
        if res.status == "error":
            report.append(f"**ERROR:** {res.error}\n")
            continue
        if res.faithfulness not in ("—", ""):
            report.append(f"_judge: faithfulness {res.faithfulness}/10, "
                          f"completeness {res.completeness}/10_")
            for h in res.hallucinations[:10]:
                report.append(f"- 🚩 {h.get('claim', '?')} — {h.get('why', '')}")
        elif res.judge_error:
            report.append(f"_judge error: {res.judge_error}_")
        report.append(f"\n```markdown\n{res.summary_md}\n```")
    (out_root / "report.md").write_text("\n".join(report), encoding="utf-8")
    print(f"\n📄 report: {out_root / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
