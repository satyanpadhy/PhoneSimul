"""CLI commands (demo mode) and exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from phonesimul.__main__ import _wants_cli
from phonesimul.cli.runner import cli
from phonesimul.core.engine import PJSIP_AVAILABLE
from phonesimul.core.errors import ExitCode

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def runner():
    return CliRunner()


def invoke(runner, *args):
    return runner.invoke(cli, list(args), catch_exceptions=False)


def test_routing():
    assert _wants_cli(["call", "x"]) and _wants_cli(["--cli"]) and _wants_cli(["--help"])
    assert not _wants_cli([]) and not _wants_cli(["--demo"]) and not _wants_cli(["--config", "a.yaml"])


def test_call_ok(runner):
    r = invoke(runner, "--demo", "-q", "call", "2000", "-d", "0.5", "-H", "X-A: 1", "--dtmf", "1",
               "--dtmf-delay", "0.1", "--json")  # fmt: skip
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout[r.stdout.index("{") :])["state"] == "DISCONNECTED"


def test_call_busy_and_expect(runner):
    assert invoke(runner, "--demo", "-q", "call", "486").exit_code == ExitCode.FAILURE
    assert invoke(runner, "--demo", "-q", "call", "486", "--expect-code", "486").exit_code == 0


def test_call_bad_header(runner):
    r = runner.invoke(cli, ["--demo", "call", "1", "-H", "Via: x"])
    assert r.exit_code == 2 and "SIP stack" in r.output


def test_call_no_answer_timeout(runner):
    assert invoke(runner, "--demo", "-q", "call", "noanswer", "--timeout", "1").exit_code == ExitCode.FAILURE


def test_register_demo(runner):
    r = invoke(runner, "--demo", "-q", "register")
    assert r.exit_code == 0 and "OK" in r.stdout


def test_register_failure_exit_code(runner, tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(yaml.safe_dump({"accounts": [{"sip_uri": "sip:failuser@demo.phonesimul"}]}))
    assert (
        invoke(runner, "--demo", "-q", "-c", str(cfg), "register", "--timeout", "3").exit_code
        == ExitCode.REGISTRATION_FAILED
    )


def test_missing_config_file(runner):
    assert runner.invoke(cli, ["-c", "nope.yaml", "register"]).exit_code == ExitCode.USAGE


def test_invalid_config(runner, tmp_path):
    cfg = tmp_path / "bad.yaml"
    cfg.write_text("engine: {max_calls: -1}\n")
    r = runner.invoke(cli, ["-c", str(cfg), "config", "validate"])
    assert r.exit_code == ExitCode.USAGE and "max_calls" in r.output


@pytest.mark.skipif(PJSIP_AVAILABLE, reason="needs an environment without PJSIP")
def test_engine_unavailable_exit_code(runner, tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(yaml.safe_dump({"accounts": [{"sip_uri": "sip:1@pbx"}]}))
    r = runner.invoke(cli, ["-c", str(cfg), "call", "1000"])
    assert r.exit_code == ExitCode.ENGINE_UNAVAILABLE and "--demo" in r.output


def test_scenario_and_junit(runner, tmp_path):
    report = tmp_path / "out" / "junit.xml"
    r = invoke(runner, "--demo", "-q", "scenario", str(ROOT / "scenarios" / "negative_busy.yaml"),
               "--report-format", "junit", "--report-file", str(report))  # fmt: skip
    assert r.exit_code == 0, r.output
    assert 'failures="0"' in report.read_text()


def test_scenario_validate_only_and_errors(runner, tmp_path):
    assert invoke(runner, "scenario", "--validate-only", str(ROOT / "scenarios")).exit_code == 0
    bad = tmp_path / "bad.yaml"
    bad.write_text("steps: [{action: fly}]\n")
    assert runner.invoke(cli, ["--demo", "scenario", str(bad)]).exit_code == ExitCode.USAGE


def test_scenario_var_override(runner, tmp_path):
    f = tmp_path / "v.yaml"
    f.write_text(yaml.safe_dump({"vars": {"EXT": "2000"}, "steps": [{"action": "call", "target": "${EXT}"}]}))
    assert (
        invoke(runner, "--demo", "-q", "scenario", str(f), "--var", "EXT=486").exit_code == ExitCode.FAILURE
    )


def test_loadtest_json_and_thresholds(runner, tmp_path):
    out = tmp_path / "lt.json"
    per_call = tmp_path / "calls.csv"
    r = invoke(runner, "--demo", "-q", "loadtest", "2000", "--rate", "50", "--max-calls", "20", "--hold", "0.2",
               "--report-format", "json", "--report-file", str(out), "--calls-csv", str(per_call),
               "--progress-interval", "0", "--min-success-rate", "100")  # fmt: skip
    assert r.exit_code == 0, r.output
    assert json.loads(out.read_text())["calls_connected"] == 20
    assert len(per_call.read_text().splitlines()) == 21
    r = invoke(runner, "--demo", "-q", "loadtest", "486", "--rate", "50", "--max-calls", "10",
               "--progress-interval", "0", "--min-success-rate", "50")  # fmt: skip
    assert r.exit_code == ExitCode.FAILURE and "THRESHOLD FAILED" in r.output


def test_loadtest_profile(runner, tmp_path):
    prof = tmp_path / "p.yaml"
    prof.write_text(yaml.safe_dump({"targets": ["2000"], "rate": 50, "total": 5, "hold": 0.1}))
    r = invoke(runner, "--demo", "-q", "loadtest", "--profile", str(prof), "--max-calls", "3",
               "--report-format", "json", "--progress-interval", "0")  # fmt: skip
    assert r.exit_code == 0
    assert json.loads(r.stdout[r.stdout.index("{") :])["calls_attempted"] == 3  # CLI overrides profile
    prof.write_text("targets: [x]\nbogus: 1\n")
    assert runner.invoke(cli, ["--demo", "loadtest", "--profile", str(prof)]).exit_code == ExitCode.USAGE


def test_listen_demo(runner):
    r = invoke(runner, "--demo", "-q", "listen", "--duration", "2.5", "--demo-interval", "1",
               "--max-duration", "0.3", "--events", "json")  # fmt: skip
    assert r.exit_code == 0
    events = [json.loads(line)["event"] for line in r.stdout.splitlines() if line.startswith("{")]
    assert "incoming" in events and "answered" in events


def test_config_init_show_validate(runner, tmp_path, monkeypatch):
    target = tmp_path / "new.yaml"
    assert invoke(runner, "config", "init", str(target)).exit_code == 0
    assert runner.invoke(cli, ["config", "init", str(target)]).exit_code == ExitCode.USAGE  # exists
    monkeypatch.setenv("PHONESIMUL_PASSWORD", "pw")
    assert invoke(runner, "-c", str(target), "config", "validate").exit_code == 0
    cfg = tmp_path / "pw.yaml"
    cfg.write_text(yaml.safe_dump({"accounts": [{"sip_uri": "sip:a@b", "auth_password": "topsecret"}]}))
    shown = invoke(runner, "-c", str(cfg), "config", "show").stdout
    assert "topsecret" not in shown and "********" in shown


def test_devices_and_version(runner):
    assert "simulated" in invoke(runner, "--demo", "devices").stdout
    assert "phonesimul" in invoke(runner, "version").stdout
