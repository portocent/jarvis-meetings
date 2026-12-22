"""Per-topic `state` extraction in the topic-synthesis pass (Working Helper F3)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from jarvis.config import Config
from jarvis.export_obsidian import _render_topic_state
from jarvis.obsidian.index import read_active_initiatives
from jarvis.obsidian.paths import resolve_paths
from jarvis.pipelines import topic_synthesis as ts
from jarvis.pipelines.summarize import _Payload

FIELD = {"text": "Esperando feedback de Benny", "source_ts": "00:12:03"}


def _run(tmp_path, monkeypatch, responses, *, max_retries=0):
    cfg = Config()
    cfg.export.obsidian.vault_path = str(tmp_path)
    prompts: list[str] = []

    def fake(client, *, prompt, **_):
        prompts.append(prompt)
        return SimpleNamespace(text=json.dumps(responses.pop(0)) if responses else "nope")

    monkeypatch.setattr(ts, "complete_with_transient_backoff", fake)
    result = ts.generate_topic_syntheses(
        None,
        cfg=cfg,
        summary_md="s",
        payload=_Payload(topics=["Site Rollouts", "Kayako"]),
        max_output_tokens=100,
        max_retries=max_retries,
        printer=lambda _: None,
    )
    return result, prompts


def _ok(state):
    return {
        "topics": {"Site Rollouts": "p1", "Kayako": "p2"},
        "assignments": {},
        "state": state,
    }


def test_state_present_and_partial(tmp_path, monkeypatch):
    (syn, _, state), prompts = _run(
        tmp_path, monkeypatch,
        [_ok({"Site Rollouts": {"esperando_a": FIELD}, "Kayako": {"avance": "bad"}})],
    )
    assert syn == {"Site Rollouts": "p1", "Kayako": "p2"}
    # Kayako's state does not validate: only that topic is dropped.
    assert list(state) == ["Site Rollouts"]
    assert state["Site Rollouts"]["esperando_a"] == FIELD
    assert state["Site Rollouts"]["avance"] is None
    assert '"state"' in prompts[0] and "MEETING ACTION ITEMS" in prompts[0]


def test_state_absent(tmp_path, monkeypatch):
    out = _ok(None)
    del out["state"]
    (syn, _, state), _ = _run(tmp_path, monkeypatch, [out])
    assert syn and state == {}


def test_last_retry_drops_state_request(tmp_path, monkeypatch):
    responses = [{"bad": 1}, _ok({"Kayako": {"avance": FIELD}})]
    (syn, _, state), prompts = _run(tmp_path, monkeypatch, responses, max_retries=0)
    assert syn and state == {}  # the answer came from the no-state attempt
    assert '"state"' in prompts[0] and '"state"' not in prompts[1]


def test_all_attempts_fail(tmp_path, monkeypatch):
    from jarvis.pipelines.summarize import SummarySchemaError

    with pytest.raises(SummarySchemaError):
        _run(tmp_path, monkeypatch, [], max_retries=1)


def test_render_topic_state_block():
    out = _render_topic_state(
        {"Site Rollouts": {"esperando_a": FIELD, "avance": None}, "Empty": {}}, {}, True
    )
    assert out.startswith("<!-- jarvis:managed:start:topic-state -->")
    assert "### [[Topics/Site Rollouts|Site Rollouts]]" in out
    assert "- **Waiting on:** Esperando feedback de Benny `[00:12:03]`" in out
    assert "Empty" not in out and "Progress" not in out
    assert _render_topic_state({}, {}, True) == ""


def test_read_active_initiatives(tmp_path):
    cfg = Config()
    cfg.export.obsidian.vault_path = str(tmp_path)
    paths = resolve_paths(cfg)
    d = paths.initiatives_dir
    d.mkdir(parents=True)
    (d / "PT-96 sign-off.md").write_text("---\ntype: initiative\nstatus: active\n---\n")
    (d / "Old.md").write_text("---\ntype: initiative\nstatus: done\n---\n")
    (d / "Loose.md").write_text("status: active\ntype: initiative\n")
    assert read_active_initiatives(paths) == ["PT-96 sign-off"]


def test_unknown_initiative_becomes_none():
    from jarvis.pipelines.summarize import _ActionItem, _drop_unknown_initiatives

    items = [
        _ActionItem(id="1", task="a", initiative="PT-96"),
        _ActionItem(id="2", task="b", initiative="Made up"),
    ]
    _drop_unknown_initiatives(items, ["PT-96"])
    assert [i.initiative for i in items] == ["PT-96", None]
