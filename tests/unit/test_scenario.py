"""Scenario schema validation and execution (demo backend)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from phonesimul.cli.reporter import format_scenarios, junit_xml
from phonesimul.cli.scenario import Scenario, ScenarioRunner, expand_paths, run_scenarios
from phonesimul.core.config import AppConfig
from phonesimul.core.errors import ScenarioError

ROOT = Path(__file__).resolve().parents[2]


def scenario_file(tmp_path, data, name="s.yaml") -> Path:
    p = tmp_path / name
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def run(demo_app, data, tmp_path):
    sc = Scenario.load(scenario_file(tmp_path, data))
    return ScenarioRunner(demo_app, sc).run()


class TestValidation:
    def test_unknown_action(self, tmp_path):
        with pytest.raises(ScenarioError, match="dance"):
            Scenario.load(scenario_file(tmp_path, {"steps": [{"action": "dance"}]}))

    def test_unknown_field(self, tmp_path):
        with pytest.raises(ScenarioError, match="colour"):
            Scenario.load(
                scenario_file(tmp_path, {"steps": [{"action": "wait", "duration": 1, "colour": "red"}]})
            )

    def test_missing_required(self, tmp_path):
        with pytest.raises(ScenarioError, match="target"):
            Scenario.load(scenario_file(tmp_path, {"steps": [{"action": "call"}]}))

    def test_empty_steps(self, tmp_path):
        with pytest.raises(ScenarioError):
            Scenario.load(scenario_file(tmp_path, {"name": "x", "steps": []}))

    def test_call_label_used_before_defined(self, tmp_path):
        with pytest.raises(ScenarioError, match="before it exists"):
            Scenario.load(scenario_file(tmp_path, {"steps": [{"action": "hangup"}]}))

    def test_assertion_unknown_call(self, tmp_path):
        data = {
            "steps": [{"action": "call", "target": "1"}],
            "assertions": [{"type": "call_connected", "call": "b"}],
        }
        with pytest.raises(ScenarioError, match="unknown call"):
            Scenario.load(scenario_file(tmp_path, data))

    def test_bad_header_and_regex(self, tmp_path):
        with pytest.raises(ScenarioError):
            Scenario.load(
                scenario_file(tmp_path, {"steps": [{"action": "call", "target": "1", "headers": ["Via: x"]}]})
            )
        data = {"steps": [{"action": "call", "target": "1"}],
                "assertions": [{"type": "header_matches", "header": "X", "pattern": "("}]}  # fmt: skip
        with pytest.raises(ScenarioError, match="regex"):
            Scenario.load(scenario_file(tmp_path, data))

    def test_transfer_needs_one_target(self, tmp_path):
        data = {"steps": [{"action": "call", "target": "1"}, {"action": "transfer"}]}
        with pytest.raises(ScenarioError, match="exactly one"):
            Scenario.load(scenario_file(tmp_path, data))

    def test_not_a_mapping_and_missing(self, tmp_path):
        p = tmp_path / "list.yaml"
        p.write_text("- a\n")
        with pytest.raises(ScenarioError, match="mapping"):
            Scenario.load(p)
        with pytest.raises(ScenarioError, match="not found"):
            Scenario.load(tmp_path / "missing.yaml")

    def test_name_defaults_to_file(self, tmp_path):
        assert (
            Scenario.load(
                scenario_file(tmp_path, {"steps": [{"action": "wait", "duration": 0}]}, "smoke.yaml")
            ).name
            == "smoke"
        )

    def test_shipped_scenarios_valid(self):
        for f in expand_paths([ROOT / "scenarios", ROOT / "scenarios" / "inbound"]):
            Scenario.load(f)


class TestExecution:
    def test_full_ivr_flow(self, demo_app, tmp_path):
        r = run(demo_app, {
            "vars": {"EXT": "echo"},
            "steps": [
                {"action": "call", "target": "sip:${EXT}@demo.phonesimul",
                 "headers": ["X-Case: ${RUN_ID}", {"name": "X-Both", "value": "b", "methods": ["INVITE", "BYE"]}]},
                {"action": "wait_for_audio", "timeout": 5},
                {"action": "wait_for_silence", "min_duration": 0.5, "timeout": 5},
                {"action": "send_dtmf", "digits": "12", "interval": 0.1},
                {"action": "wait_for_dtmf", "digits": "12"},
                {"action": "hold"}, {"action": "unhold"},
                {"action": "log", "message": "ext=${EXT}"},
                {"action": "assert", "check": {"type": "call_connected"}},
                {"action": "hangup"},
            ],
            "assertions": [
                {"type": "call_connected"},
                {"type": "header_present", "header": "X-Case", "direction": "send", "method": "INVITE"},
                {"type": "header_present", "header": "X-Both", "direction": "send", "method": "BYE"},
                {"type": "header_matches", "header": "CSeq", "pattern": "INVITE$", "status": 200},
                {"type": "message_received", "method": "INVITE", "status": 180},
                {"type": "dtmf_received", "expected": "12"},
                {"type": "max_pdd_ms", "expected": 5000},
                {"type": "response_code", "expected": 200},
                {"type": "no_errors"},
            ],
        }, tmp_path)  # fmt: skip
        assert r.passed, r.failure_summary
        assert r.steps[7].message == "ext=echo"

    def test_negative_expectation(self, demo_app, tmp_path):
        r = run(demo_app, {
            "steps": [{"action": "call", "target": "486", "expect": "fail", "expect_code": 486}],
            "assertions": [{"type": "call_connected", "expected": False}, {"type": "response_code", "expected": 486}],
        }, tmp_path)  # fmt: skip
        assert r.passed, r.failure_summary

    def test_unexpected_failure_fails_and_stops(self, demo_app, tmp_path):
        r = run(
            demo_app,
            {"steps": [{"action": "call", "target": "486"}, {"action": "wait", "duration": 0}]},
            tmp_path,
        )
        assert not r.passed and len(r.steps) == 1 and "486" in r.steps[0].message

    def test_continue_on_failure_still_fails(self, demo_app, tmp_path):
        r = run(demo_app, {"steps": [
            {"action": "call", "target": "2000"},
            {"action": "wait_for_dtmf", "digits": "9", "timeout": 0.3, "continue_on_failure": True},
            {"action": "hangup"},
        ]}, tmp_path)  # fmt: skip
        assert not r.passed and len(r.steps) == 3 and r.steps[2].passed

    def test_failed_assertion(self, demo_app, tmp_path):
        r = run(demo_app, {
            "steps": [{"action": "call", "target": "2000"}, {"action": "hangup"}],
            "assertions": [{"type": "min_duration", "expected": 60},
                           {"type": "header_present", "header": "X-Nope", "direction": "recv"}],
        }, tmp_path)  # fmt: skip
        assert not r.passed and [a.passed for a in r.assertions] == [False, False]

    def test_watchdog_timeout(self, demo_app, tmp_path):
        r = run(
            demo_app,
            {"timeout": 1, "steps": [{"action": "wait", "duration": 5}, {"action": "wait", "duration": 1}]},
            tmp_path,
        )
        assert not r.passed and "timeout" in r.steps[-1].message

    def test_cleanup_hangs_up(self, demo_app, tmp_path):
        r = run(demo_app, {"steps": [{"action": "call", "target": "2000"}]}, tmp_path)
        assert r.passed and demo_app.wait_idle(5)

    def test_multi_call_and_incoming(self, demo_app, tmp_path):
        import threading

        from phonesimul.core.demo import simulate_incoming_call

        threading.Timer(0.5, lambda: simulate_incoming_call(demo_app.get_account(), "sip:777@far")).start()
        r = run(demo_app, {"steps": [
            {"action": "call", "target": "2000", "call": "a"},
            {"action": "wait_for_incoming", "call": "b", "from_pattern": "777", "timeout": 5},
            {"action": "hangup", "call": "b"},
            {"action": "hangup", "call": "a"},
        ], "assertions": [{"type": "call_connected", "call": "a"}, {"type": "call_connected", "call": "b"}]}, tmp_path)  # fmt: skip
        assert r.passed, r.failure_summary

    def test_play_audio_relative_to_scenario(self, demo_app, tmp_path):
        import wave

        with wave.open(str(tmp_path / "p.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\x00\x00" * 800)
        r = run(demo_app, {"steps": [{"action": "call", "target": "2000"},
                                     {"action": "play_audio", "file": "p.wav", "wait": True},
                                     {"action": "hangup"}]}, tmp_path)  # fmt: skip
        assert r.passed, r.failure_summary


def test_run_scenarios_and_reports(tmp_path):
    f = scenario_file(
        tmp_path, {"name": "quick", "tags": ["t"], "steps": [{"action": "call", "target": "2000"}]}
    )
    g = scenario_file(tmp_path, {"name": "other", "steps": [{"action": "call", "target": "486"}]}, "g.yaml")
    results = run_scenarios([tmp_path], AppConfig(), demo=True, repeat=2, tags=["t"])
    assert [r.name for r in results] == ["quick", "quick"] and all(r.passed for r in results)
    results = run_scenarios([f, g], AppConfig(), demo=True, fail_fast=True)
    assert [r.passed for r in results] == [True, False]
    xml = junit_xml(results)
    assert 'tests="2"' in xml and 'failures="1"' in xml and "<failure" in xml
    assert "FAIL  other" in format_scenarios(results)
    import json

    assert json.loads(format_scenarios(results, "json"))["failed"] == 1


def test_invalid_file_fails_before_dialling(tmp_path):
    good = scenario_file(tmp_path, {"steps": [{"action": "call", "target": "2000"}]}, "a.yaml")
    bad = scenario_file(tmp_path, {"steps": [{"action": "nope"}]}, "b.yaml")
    with pytest.raises(ScenarioError):
        run_scenarios([good, bad], AppConfig(), demo=True)
