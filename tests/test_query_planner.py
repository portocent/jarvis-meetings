from __future__ import annotations

import json

from jarvis.config import Config
from jarvis.llm.mock import MockLLMClient
from jarvis.pipelines.query_planner import plan_query


def test_plan_query_empty():
    cfg = Config()
    plan = plan_query(cfg, "   ")
    assert plan.used_planner is False
    assert plan.query == "   "


def test_plan_query_decision_plan(base_config: Config):
    llm_payload = {
        "filters": {
            "type": "decision",
            "since": "2026-09-30",
            "until": "2026-09-30",
            "session_id": None,
            "person": None,
        },
        "rewritten_query": "rollout",
        "intent": "list",
        "reasoning": "User asked what decisions were made today about rollout.",
    }
    client = MockLLMClient([json.dumps(llm_payload)])

    plan = plan_query(
        base_config,
        "qué decidimos hoy sobre el rollout",
        client=client,
    )
    assert plan.used_planner is True
    assert plan.filters["type"] == "decision"
    assert plan.filters["since"] == "2026-09-30"
    assert plan.filters["until"] == "2026-09-30"
    assert plan.query == "rollout"
    assert plan.intent == "list"


def test_plan_query_person_filter(base_config: Config):
    llm_payload = {
        "filters": {
            "type": "action_item",
            "since": None,
            "until": None,
            "session_id": None,
            "person": "Benny",
        },
        "rewritten_query": "tasks",
        "intent": "list",
        "reasoning": "User asked about Benny's tasks.",
    }
    client = MockLLMClient([json.dumps(llm_payload)])

    plan = plan_query(
        base_config,
        "what are Benny's tasks",
        client=client,
    )
    assert plan.used_planner is True
    assert plan.filters["person"] == "Benny"
    assert plan.filters["type"] == "action_item"
    assert plan.query == "tasks"


def test_plan_query_invalid_json_fallback(base_config: Config):
    client = MockLLMClient(["Sorry, I cannot help with that. Not a JSON."])

    plan = plan_query(
        base_config,
        "what did we decide",
        client=client,
    )
    assert plan.query == "what did we decide"
    assert plan.filters == {}
