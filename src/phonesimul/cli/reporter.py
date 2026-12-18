"""Report formatting: load test stats and scenario results as text, JSON, CSV or JUnit XML."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from phonesimul.cli.scenario import ScenarioResult
from phonesimul.core.loadtest import LoadTestStats

RULE = "=" * 60


def write_atomic(path: str | Path, text: str) -> None:
    """Write a report so readers never see a half-written file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".report-", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ── Load test ───────────────────────────────────────────────────────


def format_loadtest(stats: LoadTestStats | dict[str, Any], fmt: str = "text") -> str:
    d = stats.to_dict() if isinstance(stats, LoadTestStats) else stats
    if fmt == "json":
        return json.dumps(d, indent=2) + "\n"
    if fmt == "csv":
        flat = {k: v for k, v in d.items() if not isinstance(v, dict)}
        for key in ("pdd_ms", "setup_ms", "mos", "packet_loss_pct", "jitter_ms"):
            for stat, value in d[key].items():
                flat[f"{key}_{stat}"] = value
        flat["status_codes"] = json.dumps(d["status_codes"])
        flat["error_breakdown"] = json.dumps(d["error_breakdown"])
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=list(flat))
        writer.writeheader()
        writer.writerow(flat)
        return out.getvalue()
    pdd, setup = d["pdd_ms"], d["setup_ms"]
    lines = [
        "",
        RULE,
        "  LOAD TEST RESULTS" + (f"  (aborted: {d['aborted']})" if d["aborted"] else ""),
        RULE,
        f"  Calls attempted    : {d['calls_attempted']}",
        f"  Calls connected    : {d['calls_connected']}",
        f"  Calls failed       : {d['calls_failed']}",
        f"  Calls timed out    : {d['calls_timeout']}",
        f"  Calls not started  : {d['calls_error']}",
        f"  Success rate       : {d['success_rate_pct']}%",
        f"  Max concurrent     : {d['max_concurrent']}",
        f"  Calls/second       : {d['calls_per_second']}",
        f"  Elapsed            : {d['elapsed_s']}s",
        f"  PDD ms             : avg {pdd['avg']}  p50 {pdd['p50']}  p95 {pdd['p95']}  "
        f"p99 {pdd['p99']}  max {pdd['max']}",
        f"  Setup ms           : avg {setup['avg']}  p50 {setup['p50']}  p95 {setup['p95']}  "
        f"p99 {setup['p99']}  max {setup['max']}",
        f"  Avg duration       : {d['avg_duration_s']}s",
    ]
    if d["calls_with_quality"]:
        mos, loss, jit = d["mos"], d["packet_loss_pct"], d["jitter_ms"]
        lines += [
            f"  MOS (estimated)    : avg {mos['avg']}  min {mos['min']}  p50 {mos['p50']}  "
            f"({d['calls_with_quality']} calls)",
            f"  Packet loss %      : avg {loss['avg']}  p95 {loss['p95']}  max {loss['max']}",
            f"  Jitter ms          : avg {jit['avg']}  p95 {jit['p95']}  max {jit['max']}",
        ]
    if d["status_codes"]:
        lines.append("  Final responses    : " + ", ".join(f"{k}x{v}" for k, v in d["status_codes"].items()))
    if d["error_breakdown"]:
        lines.append("  --- Failure reasons ---")
        lines += [f"    {reason}: {count}" for reason, count in d["error_breakdown"].items()]
    lines.append(RULE)
    return "\n".join(lines) + "\n"


def format_progress(stats: LoadTestStats) -> str:
    d = stats.to_dict()
    return (
        f"[{d['elapsed_s']:>7.1f}s] attempted {d['calls_attempted']}  active {d['calls_active']}  "
        f"ok {d['calls_connected']}  failed {d['calls_failed'] + d['calls_timeout'] + d['calls_error']}  "
        f"cps {d['calls_per_second']}  pdd p95 {d['pdd_ms']['p95']}ms"
    )


def calls_csv(stats: LoadTestStats) -> str:
    out = io.StringIO()
    fields = ["index", "target", "started_at", "outcome", "status_code", "reason",
              "pdd_ms", "setup_ms", "duration_s", "mos", "loss_pct", "jitter_ms"]  # fmt: skip
    writer = csv.DictWriter(out, fieldnames=fields)
    writer.writeheader()
    for record in sorted(stats.records, key=lambda r: r.index):
        writer.writerow(asdict(record))
    return out.getvalue()


# ── Scenarios ───────────────────────────────────────────────────────


def format_scenarios(results: Iterable[ScenarioResult], fmt: str = "text") -> str:
    results = list(results)
    if fmt == "json":
        passed = sum(r.passed for r in results)
        return json.dumps(
            {"total": len(results), "passed": passed, "failed": len(results) - passed,
             "results": [r.to_dict() for r in results]},
            indent=2, default=str,
        ) + "\n"  # fmt: skip
    if fmt == "junit":
        return junit_xml(results)
    lines: list[str] = []
    for r in results:
        title = f"{r.name}" + (f" (run {r.iteration})" if r.iteration > 1 else "")
        lines.append(f"\n{'PASS' if r.passed else 'FAIL'}  {title}  [{r.duration:.1f}s]")
        if r.error:
            lines.append(f"    error: {r.error}")
        for s in r.steps:
            mark = "ok " if s.passed else "ERR"
            lines.append(f"    {mark} {s.index:>2}. {s.action:<18} {s.duration:>6.2f}s  {s.message}")
        for a in r.assertions:
            lines.append(f"    {'ok ' if a.passed else 'ERR'} assert {a.type:<16} {a.message}")
    passed = sum(r.passed for r in results)
    lines += [
        "",
        RULE,
        f"  Scenarios: {len(results)}  passed: {passed}  failed: {len(results) - passed}",
        RULE,
    ]
    return "\n".join(lines) + "\n"


def junit_xml(results: list[ScenarioResult]) -> str:
    """JUnit XML understood by Jenkins, GitLab, GitHub Actions and Azure DevOps."""
    failures = sum(not r.passed and not r.error for r in results)
    errors = sum(bool(r.error) for r in results)
    total_time = sum(r.duration for r in results)
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<testsuites name="phonesimul" tests="{len(results)}" failures="{failures}" '
        f'errors="{errors}" time="{total_time:.3f}">',
        f'  <testsuite name="phonesimul.scenarios" tests="{len(results)}" failures="{failures}" '
        f'errors="{errors}" time="{total_time:.3f}">',
    ]
    for r in results:
        name = r.name + (f" [run {r.iteration}]" if r.iteration > 1 else "")
        out.append(
            f"    <testcase classname={quoteattr(Path(r.path).stem or 'scenario')} "
            f'name={quoteattr(name)} time="{r.duration:.3f}">'
        )
        if r.error:
            out.append(f"      <error message={quoteattr(r.error[:500])}>{escape(r.error)}</error>")
        elif not r.passed:
            summary = r.failure_summary
            out.append(f"      <failure message={quoteattr(summary[:500])}>{escape(summary)}</failure>")
        log = "\n".join(
            [f"step {s.index} {s.action}: {'ok' if s.passed else 'FAILED'} {s.message}" for s in r.steps]
            + [f"assert {a.type}: {'PASS' if a.passed else 'FAIL'} {a.message}" for a in r.assertions]
        )
        out.append(f"      <system-out>{escape(log)}</system-out>")
        out.append("    </testcase>")
    out += ["  </testsuite>", "</testsuites>", ""]
    return "\n".join(out)


# Backwards-compatible collector used by older scripts
class LoadTestReporter:
    def __init__(self) -> None:
        self.stats = LoadTestStats()

    def format(self, fmt: str = "text") -> str:
        return format_loadtest(self.stats, fmt)
