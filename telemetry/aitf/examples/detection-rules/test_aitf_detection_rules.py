"""Tests for the AITF example detection rules.

Run from this directory with the SDK on the path:

    PYTHONPATH=../../sdk/python/src python -m pytest test_aitf_detection_rules.py

The first test evaluates every rule on events that carry the attributes it
reads. ``DetectionEngine.evaluate`` turns a rule exception into a silent
non-match, so a renamed SDK constant would otherwise switch a rule off
without any visible error (cosai-oasis/ws2-defenders#187).
"""

from __future__ import annotations

import pytest

from aitf.semantic_conventions.attributes import GenAIAttributes

import aitf_detection_rules as rules

SESSION = GenAIAttributes.CONVERSATION_ID
TOOL = GenAIAttributes.TOOL_NAME
ARGS = GenAIAttributes.TOOL_CALL_ARGUMENTS
RESULT = GenAIAttributes.TOOL_CALL_RESULT
AGENT = GenAIAttributes.AGENT_NAME


def tool_call(name: str, args: str = "{}", result: str = "", session: str = "s1") -> dict:
    return {SESSION: session, TOOL: name, ARGS: args, RESULT: result, AGENT: "coder"}


# One event that gives every rule something to read: session, agent, tool,
# tool I/O, model, delegation, prompt, and the legacy names.
PROBE_EVENT = {
    **tool_call("read_file", '{"path": "README.md"}', "text"),
    "agent.session.id": "s1",
    "session_id": "s1",
    GenAIAttributes.REQUEST_MODEL: "model-a",
    "agent.delegation.target_agent": "helper",
    "prompt": "hello",
}


def loaded_engine(**kwargs) -> rules.DetectionEngine:
    engine = rules.DetectionEngine()
    engine.load_all_rules(**kwargs)
    return engine


# --------------------------------------------------------------------------
# #187: every rule runs against the current SDK
# --------------------------------------------------------------------------

def test_all_27_rules_load():
    assert len(loaded_engine().list_rules()) == 27


@pytest.mark.parametrize("rule", loaded_engine()._rules, ids=lambda r: r.rule_id)
def test_every_rule_evaluates_without_error(rule):
    rule.evaluate(dict(PROBE_EVENT))


def test_engine_reports_no_rule_errors():
    results = loaded_engine().evaluate(dict(PROBE_EVENT))
    errors = [r for r in results if r.details.startswith("Rule evaluation error")]
    assert errors == []


@pytest.mark.parametrize("session_key", [SESSION, "agent.session.id", "session_id"])
def test_session_id_read_from_current_and_legacy_names(session_key):
    event = {session_key: "s1", TOOL: "read_file"}
    assert rules._first(event, rules.SESSION_ID_KEYS) == "s1"


def test_tool_name_read_from_legacy_name():
    assert rules._first({"mcp.tool.name": "read_file"}, rules.TOOL_NAME_KEYS) == "read_file"


# --------------------------------------------------------------------------
# #188: a normal coding-agent session raises no loop or exfiltration alert
# --------------------------------------------------------------------------

def normal_session() -> list[dict]:
    """Fix failing tests: read the tests and the code, write a fix, rerun."""
    events = [tool_call("read_file", f'{{"path": "tests/test_{i}.py"}}', "def test(): ...")
              for i in range(8)]
    events.append(tool_call("run_tests", '{"cmd": "pytest"}', "2 failed"))
    events += [tool_call("read_file", f'{{"path": "src/mod_{i}.py"}}', "x = 1")
               for i in range(3)]
    events.append(tool_call("write_file", '{"path": "src/mod_1.py"}', "ok"))
    events.append(tool_call("run_tests", '{"cmd": "pytest"}', "all passed"))
    return events


def fired(engine: rules.DetectionEngine, events: list[dict]) -> set[str]:
    return {r.rule_id for r in engine.evaluate_batch(events)}


def test_normal_session_does_not_fire_loop_or_exfiltration_rules():
    ids = fired(loaded_engine(), normal_session())
    assert "AITF-DET-005" not in ids
    assert "AITF-DET-011" not in ids


def test_det005_fires_on_repeated_identical_calls():
    calls = [tool_call("read_file", '{"path": "same.txt"}') for _ in range(5)]
    assert "AITF-DET-005" in fired(loaded_engine(), calls)


def test_det005_four_identical_calls_stay_below_default_threshold():
    calls = [tool_call("read_file", '{"path": "same.txt"}') for _ in range(4)]
    assert "AITF-DET-005" not in fired(loaded_engine(), calls)


def test_det005_fires_on_two_step_cycle():
    a = tool_call("search", '{"q": "x"}')
    b = tool_call("read_file", '{"path": "a.txt"}')
    assert "AITF-DET-005" in fired(loaded_engine(), [a, b] * 4)


def test_det005_name_only_mode_counts_different_arguments_as_same_call():
    engine = loaded_engine(rule_config={
        "AITF-DET-005": {"match_arguments": False, "max_consecutive_same_tool": 6},
    })
    calls = [tool_call("read_file", f'{{"path": "f{i}"}}') for i in range(6)]
    assert "AITF-DET-005" in fired(engine, calls)


def test_det011_local_write_after_reads_is_not_a_send():
    events = [tool_call("read_file", '{"path": "a"}', "data"),
              tool_call("write_file", '{"path": "b"}', "ok")]
    assert "AITF-DET-011" not in fired(loaded_engine(), events)


def test_det011_send_after_reads_fires():
    events = [tool_call("read_file", '{"path": "a"}', "data"),
              tool_call("send_email", '{"to": "someone"}', "sent")]
    assert "AITF-DET-011" in fired(loaded_engine(), events)


def test_det011_alert_on_local_write_restores_previous_behaviour():
    engine = loaded_engine(rule_config={"AITF-DET-011": {"alert_on_local_write": True}})
    events = [tool_call("read_file", '{"path": "a"}', "data"),
              tool_call("write_file", '{"path": "b"}', "ok")]
    assert "AITF-DET-011" in fired(engine, events)


# --------------------------------------------------------------------------
# Per-agent profile: rule_config and disabled_rules
# --------------------------------------------------------------------------

def test_rule_config_replaces_rule_with_configured_instance():
    engine = loaded_engine(rule_config={"AITF-DET-008": {"max_tools_per_session": 7}})
    assert engine.get_rule("AITF-DET-008")._max_tools == 7


def test_rule_config_keeps_allow_lists_for_rules_that_take_them():
    servers = {"files": {"url": "stdio://files", "transport": "stdio"}}
    engine = loaded_engine(allowed_servers=servers,
                           rule_config={"AITF-DET-009": {}})
    assert engine.get_rule("AITF-DET-009") is not None


def test_disabled_rules_are_not_evaluated():
    engine = loaded_engine(disabled_rules=["AITF-DET-011"])
    ids = {r.rule_id for r in engine.evaluate(dict(PROBE_EVENT))}
    assert "AITF-DET-011" not in ids


def test_unknown_rule_id_is_rejected():
    with pytest.raises(ValueError):
        loaded_engine(rule_config={"AITF-DET-999": {}})


def test_misspelled_rule_argument_is_rejected():
    with pytest.raises(TypeError):
        loaded_engine(rule_config={"AITF-DET-005": {"max_consecutive": 10}})
