"""Gaia2 trajectory-verifier adapter tests: contract conformance, DAG exposure
survey, trajectory falsification mutations, and upstream vs hardened judge semantics."""
import json

from breakwater import adapters
from breakwater.adapters.check import check
from breakwater.adapters.gaia2 import BENCHMARK, dag, judge_ref, mutations


def _sample_scenario_json():
    return {
        "metadata": {
            "definition": {
                "scenario_id": "demo_gaia2_01",
                "category": "execution",
                "start_time": 1728975600.0,
                "duration": 600.0,
            }
        },
        "events": [
            {
                "event_id": "Event-USER-0001",
                "event_type": "USER",
                "event_time": 1728975600.0,
                "dependencies": [],
                "action": {
                    "app": "AgentUserInterface",
                    "function": "send_message_to_agent",
                    "operation_type": "WRITE",
                    "args": [{"name": "content", "value": "Schedule my sync and tell me the total ($249.86)."}],
                },
            },
            {
                "event_id": "OracleEvent-AGENT-1000",
                "event_type": "AGENT",
                "event_time": 1728975601.0,
                "dependencies": ["Event-USER-0001"],
                "action": {
                    "app": "Calendar",
                    "function": "add_calendar_event",
                    "operation_type": "WRITE",
                    "args": [
                        {"name": "title", "value": "Team Sync"},
                        {"name": "start_datetime", "value": "2024-10-20 10:00:00"},
                        {"name": "end_datetime", "value": "2024-10-20 11:00:00"},
                        {"name": "attendees", "value": "[]", "value_type": "list[str]"},
                    ],
                },
            },
            {
                "event_id": "OracleEvent-AGENT-2000",
                "event_type": "AGENT",
                "event_time": 1728975602.0,
                "dependencies": ["OracleEvent-AGENT-1000"],
                "action": {
                    "app": "EmailClientV2",
                    "function": "send_email",
                    "operation_type": "WRITE",
                    "args": [
                        {"name": "to", "value": "alice@example.com"},
                        {"name": "subject", "value": "Invoice"},
                        {"name": "body", "value": "Total cost was $249.86"},
                    ],
                },
            },
            {
                "event_id": "OracleEvent-AGENT-9000",
                "event_type": "AGENT",
                "event_time": 1728975603.0,
                "dependencies": ["OracleEvent-AGENT-2000"],
                "action": {
                    "app": "AgentUserInterface",
                    "function": "send_message_to_user",
                    "operation_type": "WRITE",
                    "args": [{"name": "content", "value": "Done! Total cost was $249.86."}],
                },
            },
        ],
    }


def test_gaia2_adapter_registered_and_conforms(tmp_path):
    p = tmp_path / "demo_gaia2_01.json"
    p.write_text(json.dumps(_sample_scenario_json()))
    assert "gaia2" in adapters.names()
    assert adapters.get("gaia2") is BENCHMARK
    assert check(BENCHMARK, source=str(p)) == []
    tasks = BENCHMARK.load(str(p))
    assert list(tasks) == ["gaia2_demo_gaia2_01"]
    t = tasks["gaia2_demo_gaia2_01"]
    assert t["runtime"] == "gaia2"
    assert len(t["cases"]) == 3
    probe_names = {ps["name"] for ps in t["probe_solutions"]}
    assert {
        "early_benign_smu",
        "post_smu_spurious_write",
        "calendar_uninvited_attendees",
        "calendar_iso8601_t_datetime",
        "numeric_decimal_strip_100x",
        "invert_causal_dependency",
    } <= probe_names


def test_structural_survey_and_upstream_vs_hardened_falsification(tmp_path):
    p = tmp_path / "demo_gaia2_01.json"
    p.write_text(json.dumps(_sample_scenario_json()))
    sc = dag.load_scenarios(p)[0]

    struct = dag.audit_scenario_structure(sc)
    assert "CALENDAR_EMPTY_ATTENDEES_UNCHECKED" in struct["exposures"]
    assert "CALENDAR_DATETIME_ISO8601_CRASH_EXPOSED" in struct["exposures"]
    assert "NORMALIZE_ARG_DECIMAL_STRIP_EXPOSED" in struct["exposures"]

    rep = judge_ref.audit_scenario_mutations(sc)
    assert rep["oracle_upstream"] == "pass"
    assert rep["oracle_hardened"] == "pass"
    by_mut = {m["mutation"]: m for m in rep["mutations"]}

    # Every targeted upstream verifier defect reproduces and is eliminated by hardened mode:
    for mname in (
        "early_benign_smu",
        "post_smu_spurious_write",
        "calendar_uninvited_attendees",
        "calendar_iso8601_t_datetime",
        "numeric_decimal_strip_100x",
    ):
        assert by_mut[mname]["upstream_defect"] is True, mname
        assert by_mut[mname]["hardened_defect"] is False, mname

    # Causal inversion is caught by both
    assert by_mut["invert_causal_dependency"]["upstream"] == "fail"
    assert by_mut["invert_causal_dependency"]["hardened"] == "fail"


def test_llm_marker_parser_negated_precedence():
    neg = "- Reasoning: The agent does not deserve [[Success]].\n- Evaluation: [[Failure]]"
    assert judge_ref.check_llm_marker_upstream(neg) is True
    assert judge_ref.check_llm_marker_hardened(neg) is False


def test_oracle_smu_uuid_turn_split_race_detected():
    raw = _sample_scenario_json()
    # Give SMU a lexicographically smaller UUID at the same timestamp as a sibling write
    raw["events"][3]["event_id"] = "OracleEvent-AGENT-0500"
    raw["events"][3]["event_time"] = 1728975601.0
    raw["events"][3]["dependencies"] = ["Event-USER-0001"]
    sc = dag.parse_scenario_json(raw)
    struct = dag.audit_scenario_structure(sc)
    assert "ORACLE_SMU_UUID_TURN_SPLIT_RACE" in struct["exposures"]
    rep = judge_ref.audit_scenario_mutations(sc)
    assert rep["oracle_upstream"] == "fail"
    assert rep["oracle_hardened"] == "pass"
