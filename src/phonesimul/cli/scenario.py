"""YAML test scenarios: schema, validation and execution (see docs/scenarios.md).

    name: IVR main menu
    vars: {PBX: pbx.example.com}
    steps:
      - action: call
        target: "sip:8001@${PBX}"
        headers: ["X-Test-Run: ${RUN_ID}"]
      - action: wait_for_audio          # the greeting starts
      - action: wait_for_silence        # ... and ends
      - action: send_dtmf
        digits: "1"
      - action: hangup
    assertions:
      - type: call_connected
      - type: header_present
        header: X-Route
        direction: recv
        status: 200

Steps act on a named call (`call:` label, default "main"), so one scenario can drive
several calls (e.g. attended transfer). Every scenario is validated completely before
anything is dialled; unknown actions or keys are errors, not silent no-ops.
"""

from __future__ import annotations

import logging
import queue
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from phonesimul.app import PhoneSimulApp
from phonesimul.core import speech
from phonesimul.core.call_base import BaseCall, CallState
from phonesimul.core.config import (
    AppConfig,
    HeaderRule,
    IncomingCallPolicy,
    MessageBodyConfig,
    format_validation_error,
    load_config,
)
from phonesimul.core.errors import PhoneSimulError, ScenarioError
from phonesimul.core.events import EventType
from phonesimul.core.headers import parse_header_line

logger = logging.getLogger(__name__)

SCENARIO_SUFFIXES = (".yaml", ".yml")


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ── Steps ───────────────────────────────────────────────────────────


class _Step(_Base):
    call: str = Field(default="main", description="Call label this step acts on")
    description: str = ""
    continue_on_failure: bool = False


class CallStep(_Step):
    action: Literal["call"]
    target: str
    account: str | None = None
    headers: list[HeaderRule | str] = Field(default_factory=list)
    body: MessageBodyConfig | None = None
    timeout: float = Field(default=30.0, gt=0)
    expect: Literal["answer", "fail", "any"] = "answer"
    expect_code: int | None = Field(default=None, ge=100, le=699)

    @field_validator("headers")
    @classmethod
    def _check_headers(cls, v: list[HeaderRule | str]) -> list[HeaderRule | str]:
        for h in v:
            if isinstance(h, str):
                parse_header_line(h)
        return v


class WaitForIncomingStep(_Step):
    action: Literal["wait_for_incoming"]
    timeout: float = Field(default=30.0, gt=0)
    answer: bool = True
    code: int = Field(default=200, ge=200, le=299)
    delay: float = Field(default=0.0, ge=0)
    from_pattern: str = Field(default="", description="Regex the caller URI must match")


class AnswerStep(_Step):
    action: Literal["answer"]
    code: int = Field(default=200, ge=180, le=299)


class RejectStep(_Step):
    action: Literal["reject"]
    code: int = Field(default=486, ge=300, le=699)


class WaitStep(_Step):
    action: Literal["wait"]
    duration: float = Field(ge=0)


class WaitForAudioStep(_Step):
    action: Literal["wait_for_audio"]
    timeout: float = Field(default=10.0, gt=0)
    duration: float | None = Field(default=None, description="Deprecated alias of timeout")
    threshold: int = Field(default=8, ge=1, le=255)
    min_duration: float = Field(default=0.2, ge=0)
    required: bool = True


class WaitForSilenceStep(_Step):
    action: Literal["wait_for_silence"]
    timeout: float = Field(default=30.0, gt=0)
    threshold: int = Field(default=8, ge=1, le=255)
    min_duration: float = Field(default=1.0, ge=0)
    required: bool = True


class SendDtmfStep(_Step):
    action: Literal["send_dtmf"]
    digits: str
    method: Literal["auto", "rfc2833", "sip_info", "inband"] = "auto"
    duration_ms: int = Field(default=160, ge=40, le=5000)
    interval: float = Field(default=0.0, ge=0, description="Pause between digits (s)")


class WaitForDtmfStep(_Step):
    action: Literal["wait_for_dtmf"]
    digits: str | None = None
    count: int = Field(default=1, ge=1)
    timeout: float = Field(default=10.0, gt=0)


class PlayAudioStep(_Step):
    action: Literal["play_audio"]
    file: str
    wait: bool = False
    loop: bool = False
    timeout: float = Field(default=300.0, gt=0)


class StopAudioStep(_Step):
    action: Literal["stop_audio"]


class RecordStartStep(_Step):
    action: Literal["record_start"]
    file: str
    both_directions: bool = False
    transcribe: bool = Field(
        default=False, description="Transcribe the recording at record_stop (needs phonesimul[speech])"
    )


class RecordStopStep(_Step):
    action: Literal["record_stop"]


class ExpectSpeechStep(_Step):
    """Check the transcript of the last transcribed recording of this call."""

    action: Literal["expect_speech"]
    phrase: str
    match: Literal["exact", "contains", "fuzzy"] = "contains"
    threshold: float = Field(default=0.8, gt=0, le=1)
    required: bool = Field(default=True, description="false: a missing phrase is a note, not a failure")


class HoldStep(_Step):
    action: Literal["hold"]


class UnholdStep(_Step):
    action: Literal["unhold"]


class TransferStep(_Step):
    action: Literal["transfer"]
    target: str = ""
    to_call: str = Field(default="", description="Attended transfer: label of the other call")
    wait: bool = True
    timeout: float = Field(default=15.0, gt=0)

    @model_validator(mode="after")
    def _one_target(self) -> TransferStep:
        if bool(self.target) == bool(self.to_call):
            raise ValueError("transfer needs exactly one of target (blind) or to_call (attended)")
        return self


class HangupStep(_Step):
    action: Literal["hangup"]
    code: int = Field(default=0, ge=0, le=699)
    timeout: float = Field(default=5.0, gt=0)


class WaitForStateStep(_Step):
    action: Literal["wait_for_state"]
    state: CallState
    timeout: float = Field(default=30.0, gt=0)


class WaitForHangupStep(_Step):
    action: Literal["wait_for_hangup"]
    timeout: float = Field(default=60.0, gt=0)


class LogStep(_Step):
    action: Literal["log"]
    message: str


# ── Assertions ──────────────────────────────────────────────────────


class _Assertion(_Base):
    call: str = "main"


class CallConnectedAssertion(_Assertion):
    type: Literal["call_connected"]
    expected: bool = True


class ResponseCodeAssertion(_Assertion):
    type: Literal["response_code"]
    expected: int = Field(ge=100, le=699)


class MinDurationAssertion(_Assertion):
    type: Literal["min_duration"]
    expected: float = Field(ge=0)


class MaxDurationAssertion(_Assertion):
    type: Literal["max_duration"]
    expected: float = Field(ge=0)


class NoErrorsAssertion(_Assertion):
    type: Literal["no_errors"]
    expected: bool = True


class _MessageFilter(_Assertion):
    direction: Literal["send", "recv", "any"] = "recv"
    method: str | None = None
    status: int | None = Field(default=None, ge=100, le=699)


class HeaderPresentAssertion(_MessageFilter):
    type: Literal["header_present"]
    header: str
    expected: bool = True


class HeaderMatchesAssertion(_MessageFilter):
    type: Literal["header_matches"]
    header: str
    pattern: str

    @field_validator("pattern")
    @classmethod
    def _regex(cls, v: str) -> str:
        try:
            re.compile(v)
        except re.error as exc:
            raise ValueError(f"invalid regex: {exc}") from exc
        return v


class BodyMatchesAssertion(_MessageFilter):
    type: Literal["body_matches"]
    pattern: str


class MessageReceivedAssertion(_MessageFilter):
    type: Literal["message_received"]
    expected: bool = True


class DtmfReceivedAssertion(_Assertion):
    type: Literal["dtmf_received"]
    expected: str


class MaxPddAssertion(_Assertion):
    type: Literal["max_pdd_ms"]
    expected: float = Field(gt=0)


class MaxSetupAssertion(_Assertion):
    type: Literal["max_setup_ms"]
    expected: float = Field(gt=0)


class MinMosAssertion(_Assertion):
    type: Literal["min_mos"]
    expected: float = Field(ge=1, le=4.5)


class MaxPacketLossAssertion(_Assertion):
    type: Literal["max_packet_loss_pct"]
    expected: float = Field(ge=0, le=100)


class MaxJitterAssertion(_Assertion):
    type: Literal["max_jitter_ms"]
    expected: float = Field(ge=0)


class SpeechContainsAssertion(_Assertion):
    """The phrase occurs in the transcripts of this call's recordings (any of them)."""

    type: Literal["speech_contains"]
    phrase: str
    match: Literal["exact", "contains", "fuzzy"] = "contains"
    threshold: float = Field(default=0.8, gt=0, le=1)


Assertion = Annotated[
    Union[
        CallConnectedAssertion, ResponseCodeAssertion, MinDurationAssertion,
        MaxDurationAssertion, NoErrorsAssertion, HeaderPresentAssertion,
        HeaderMatchesAssertion, BodyMatchesAssertion, MessageReceivedAssertion,
        DtmfReceivedAssertion, MaxPddAssertion, MaxSetupAssertion,
        MinMosAssertion, MaxPacketLossAssertion, MaxJitterAssertion, SpeechContainsAssertion,
    ],
    Field(discriminator="type"),
]  # fmt: skip


class AssertStep(_Step):
    action: Literal["assert"]
    check: Assertion


Step = Annotated[
    Union[
        CallStep, WaitForIncomingStep, AnswerStep, RejectStep, WaitStep, WaitForAudioStep,
        WaitForSilenceStep, SendDtmfStep, WaitForDtmfStep, PlayAudioStep, StopAudioStep,
        RecordStartStep, RecordStopStep, ExpectSpeechStep, HoldStep, UnholdStep, TransferStep,
        HangupStep, WaitForStateStep, WaitForHangupStep, LogStep, AssertStep,
    ],
    Field(discriminator="action"),
]  # fmt: skip

_CREATES_CALL = (CallStep, WaitForIncomingStep)


class Scenario(_Base):
    """A parsed, validated scenario file."""

    name: str = ""
    description: str = ""
    account: str = Field(default="", description="Account id, or a config file to load")
    vars: dict[str, str] = Field(default_factory=dict)
    timeout: float = Field(default=300.0, gt=0, description="Watchdog for the whole scenario")
    tags: list[str] = Field(default_factory=list)
    steps: list[Step] = Field(min_length=1)
    assertions: list[Assertion] = Field(default_factory=list)

    path: Path | None = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def _labels_defined(self) -> Scenario:
        defined: set[str] = set()
        for i, step in enumerate(self.steps, 1):
            if isinstance(step, _CREATES_CALL):
                defined.add(step.call)
                continue
            if isinstance(step, (WaitStep, LogStep)):
                continue
            labels = {step.call}
            if isinstance(step, TransferStep) and step.to_call:
                labels.add(step.to_call)
            if isinstance(step, AssertStep):
                labels = {step.check.call}
            for label in labels:
                if label not in defined:
                    raise ValueError(f"step {i} ({step.action}) uses call {label!r} before it exists")
        for a in self.assertions:
            if a.type != "no_errors" and a.call not in defined:
                raise ValueError(f"assertion {a.type} refers to unknown call {a.call!r}")
        return self

    @classmethod
    def load(cls, path: str | Path) -> Scenario:
        p = Path(path)
        try:
            raw = yaml.safe_load(p.read_text(encoding="utf-8-sig"))
        except FileNotFoundError as exc:
            raise ScenarioError(f"scenario not found: {p}") from exc
        except (OSError, yaml.YAMLError) as exc:
            raise ScenarioError(f"{p}: cannot parse: {exc}") from exc
        if not isinstance(raw, dict):
            raise ScenarioError(f"{p}: top level must be a mapping")
        try:
            scenario = cls.model_validate(raw)
        except ValidationError as exc:
            raise ScenarioError(f"{p} is invalid:\n{format_validation_error(exc)}") from exc
        scenario.path = p
        if not scenario.name:
            scenario.name = p.stem
        return scenario


# ── Results ─────────────────────────────────────────────────────────


@dataclass
class StepResult:
    index: int
    action: str
    call: str
    passed: bool
    message: str = ""
    duration: float = 0.0


@dataclass
class AssertionResult:
    type: str
    call: str
    passed: bool
    message: str = ""


@dataclass
class ScenarioResult:
    name: str
    path: str
    passed: bool = False
    duration: float = 0.0
    iteration: int = 1
    steps: list[StepResult] = field(default_factory=list)
    assertions: list[AssertionResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    transcripts: dict[str, list[str]] = field(default_factory=dict)
    error: str = ""  # setup failure (config, engine)

    @property
    def failure_summary(self) -> str:
        if self.error:
            return self.error
        failed = [f"step {s.index} {s.action}: {s.message}" for s in self.steps if not s.passed]
        failed += [f"assert {a.type}: {a.message}" for a in self.assertions if not a.passed]
        return "; ".join(failed)

    def to_dict(self) -> dict[str, Any]:
        from dataclasses import asdict

        return asdict(self)


class StepFailedError(Exception):
    pass


# ── Runner ──────────────────────────────────────────────────────────


class ScenarioRunner:
    """Executes one Scenario on an initialized PhoneSimulApp."""

    def __init__(
        self, app: PhoneSimulApp, scenario: Scenario, variables: dict[str, str] | None = None
    ) -> None:
        self.app = app
        self.scenario = scenario
        self.vars = {**scenario.vars, **(variables or {})}
        self.calls: dict[str, BaseCall] = {}
        self.errors: list[str] = []
        self._incoming: queue.Queue[BaseCall] = queue.Queue()
        self._deadline = 0.0
        self._transcribing: set[str] = set()  # call labels whose recording is transcribed
        self.transcripts: dict[str, list[str]] = {}

    # ── helpers ─────────────────────────────────────────────────

    def _resolve(self, text: str) -> str:
        return self.app.header_injector.resolve(text, self.vars)

    def _file(self, path: str) -> str:
        p = Path(self._resolve(path)).expanduser()
        if not p.is_absolute() and self.scenario.path is not None:
            candidate = self.scenario.path.parent / p
            if candidate.exists() or not p.exists():
                p = candidate
        return str(p)

    def _remaining(self, timeout: float) -> float:
        return max(0.0, min(timeout, self._deadline - time.monotonic()))

    def _call(self, label: str) -> BaseCall:
        call = self.calls.get(label)
        if call is None:
            raise StepFailedError(f"call {label!r} does not exist (did its call step fail?)")
        return call

    def _active(self, label: str) -> BaseCall:
        call = self._call(label)
        if not call.is_active:
            raise StepFailedError(f"call {label!r} is {call.state.value}, not connected")
        return call

    # ── run ─────────────────────────────────────────────────────

    def run(self, iteration: int = 1) -> ScenarioResult:
        sc = self.scenario
        result = ScenarioResult(name=sc.name, path=str(sc.path or ""), iteration=iteration)
        start = time.monotonic()
        self._deadline = start + sc.timeout
        unsubscribe = [
            self.app.event_bus.subscribe(EventType.ERROR, self._on_error),
            self.app.event_bus.subscribe(EventType.INCOMING_CALL, self._on_incoming),
        ]
        previous_policy = self.app.incoming_policy
        self.app.incoming_policy = IncomingCallPolicy(action="ring", ring_timeout=sc.timeout)
        logger.info("Scenario %s (iteration %d)", sc.name, iteration)
        try:
            for i, step in enumerate(sc.steps, 1):
                if time.monotonic() >= self._deadline:
                    result.steps.append(StepResult(i, step.action, step.call, False,
                                                   f"scenario timeout ({sc.timeout:.0f}s)"))  # fmt: skip
                    break
                t0 = time.monotonic()
                try:
                    message = self._execute(step) or ""
                    ok = True
                except StepFailedError as exc:
                    ok, message = False, str(exc)
                except PhoneSimulError as exc:
                    ok, message = False, str(exc)
                except Exception as exc:  # a bug must fail the step, not the whole run
                    logger.exception("Step %d crashed", i)
                    ok, message = False, f"{type(exc).__name__}: {exc}"
                sr = StepResult(i, step.action, step.call, ok, message, round(time.monotonic() - t0, 3))
                result.steps.append(sr)
                logger.log(logging.INFO if ok else logging.ERROR, "  step %d %-17s %s %s",
                           i, step.action, "ok" if ok else "FAILED", message)  # fmt: skip
                if not ok and not step.continue_on_failure:
                    break
            for assertion in sc.assertions:
                result.assertions.append(self._check(assertion))
        finally:
            self._cleanup()
            self.app.incoming_policy = previous_policy
            for u in unsubscribe:
                u()
        result.errors = list(self.errors)
        result.calls = {label: c.to_dict() for label, c in self.calls.items()}
        result.transcripts = {k: list(v) for k, v in self.transcripts.items()}
        result.duration = round(time.monotonic() - start, 3)
        # A step that failed with continue_on_failure still fails the scenario
        result.passed = (
            len(result.steps) == len(sc.steps)
            and all(s.passed for s in result.steps)
            and all(a.passed for a in result.assertions)
        )
        return result

    def _on_error(self, message: str = "", **_: Any) -> None:
        self.errors.append(message)

    def _on_incoming(self, call: BaseCall | None = None, **_: Any) -> None:
        if call is not None:
            self._incoming.put(call)

    def _cleanup(self) -> None:
        live = [c for c in self.calls.values() if not c.is_ended]
        for call in live:
            try:
                call.hangup()
            except Exception:
                pass
        for call in live:
            call.wait_until_ended(5)

    # ── steps ───────────────────────────────────────────────────

    def _execute(self, step: Any) -> str | None:
        handler = getattr(self, f"_step_{step.action}")
        return handler(step)

    def _step_call(self, s: CallStep) -> str:
        if s.call in self.calls and not self.calls[s.call].is_ended:
            raise StepFailedError(f"call {s.call!r} is still active")
        body = (s.body.content_type, s.body.read()) if s.body else None
        call = self.app.make_call(
            self._resolve(s.target),
            account=s.account
            or (self.scenario.account if not _is_config_ref(self.scenario.account) else None),
            headers=s.headers,
            body=body,
            variables=self.vars,
        )
        self.calls[s.call] = call
        answered = call.wait_for_answer(self._remaining(s.timeout))
        code = call.last_status_code
        if not answered and not call.is_ended:
            call.hangup()
            call.wait_until_ended(5)
            if s.expect != "any":
                raise StepFailedError(f"no answer within {s.timeout:.0f}s")
        if s.expect_code is not None and code != s.expect_code and not (answered and s.expect_code == 200):
            raise StepFailedError(f"expected {s.expect_code}, got {code} {call.last_reason}")
        if s.expect == "answer" and not answered:
            raise StepFailedError(f"call failed: {code} {call.last_reason}".strip())
        if s.expect == "fail" and answered:
            raise StepFailedError("call was answered but a failure was expected")
        return f"{code} {call.last_reason}".strip()

    def _step_wait_for_incoming(self, s: WaitForIncomingStep) -> str:
        deadline = time.monotonic() + self._remaining(s.timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise StepFailedError(f"no incoming call within {s.timeout:.0f}s")
            try:
                call = self._incoming.get(timeout=remaining)
            except queue.Empty:
                continue
            if call.is_ended or call in self.calls.values():
                continue
            if s.from_pattern and not re.search(s.from_pattern, call.remote_uri):
                logger.info("Ignoring incoming call from %s", call.remote_uri)
                continue
            break
        self.calls[s.call] = call
        if s.answer:
            if s.delay:
                time.sleep(min(s.delay, self._remaining(s.delay)))
            call.answer(s.code)
            if not call.wait_for_answer(self._remaining(10)):
                raise StepFailedError("incoming call did not connect after answer")
        return f"from {call.remote_uri}"

    def _step_answer(self, s: AnswerStep) -> None:
        call = self._call(s.call)
        call.answer(s.code)
        if s.code >= 200 and not call.wait_for_answer(self._remaining(10)):
            raise StepFailedError("call did not connect after answer")

    def _step_reject(self, s: RejectStep) -> None:
        call = self._call(s.call)
        call.reject(s.code)
        call.wait_until_ended(self._remaining(5))

    def _step_wait(self, s: WaitStep) -> None:
        time.sleep(self._remaining(s.duration))

    def _step_wait_for_audio(self, s: WaitForAudioStep) -> str | None:
        timeout = s.duration if s.duration is not None else s.timeout
        call = self._active(s.call)
        if call.wait_for_audio(s.threshold, s.min_duration, self._remaining(timeout)):
            return None
        if s.required:
            raise StepFailedError(f"no audio above level {s.threshold} within {timeout:.0f}s")
        return "no audio (not required)"

    def _step_wait_for_silence(self, s: WaitForSilenceStep) -> str | None:
        call = self._active(s.call)
        if call.wait_for_silence(s.threshold, s.min_duration, self._remaining(s.timeout)):
            return None
        if s.required:
            raise StepFailedError(f"audio did not stop within {s.timeout:.0f}s")
        return "no silence (not required)"

    def _step_send_dtmf(self, s: SendDtmfStep) -> None:
        call = self._active(s.call)
        digits = self._resolve(s.digits)
        if s.interval > 0:
            for i, d in enumerate(digits):
                if i:
                    time.sleep(self._remaining(s.interval))
                call.send_dtmf(d, s.method, s.duration_ms)
        else:
            call.send_dtmf(digits, s.method, s.duration_ms)

    def _step_wait_for_dtmf(self, s: WaitForDtmfStep) -> str:
        call = self._call(s.call)
        expected = self._resolve(s.digits) if s.digits else None
        got = call.wait_for_dtmf(expected, s.count, self._remaining(s.timeout))
        if (expected and expected.upper() not in got) or (not expected and len(got) < s.count):
            raise StepFailedError(f"expected DTMF {expected or s.count}, received {got!r}")
        return f"received {got!r}"

    def _step_play_audio(self, s: PlayAudioStep) -> None:
        call = self._active(s.call)
        call.play_file(self._file(s.file), loop=s.loop)
        if s.wait and not s.loop and not call.wait_for_playback(self._remaining(s.timeout)):
            raise StepFailedError("playback did not finish in time")

    def _step_stop_audio(self, s: StopAudioStep) -> None:
        self._call(s.call).stop_playback()

    def _step_record_start(self, s: RecordStartStep) -> str:
        call = self._active(s.call)
        if s.transcribe:
            problem = speech.availability(self.app.config.speech.model_path)
            if problem:  # fail before the call goes on, not after a long recording
                raise StepFailedError(f"transcribe: true but {problem}")
            self._transcribing.add(s.call)
        else:
            self._transcribing.discard(s.call)
        call.start_recording(self._file(s.file), both_directions=s.both_directions)
        return call.recording_path

    def _step_record_stop(self, s: RecordStopStep) -> str:
        path = self._call(s.call).stop_recording()
        if not (path and s.call in self._transcribing):
            return path
        self._transcribing.discard(s.call)
        try:
            text = speech.get_transcriber(self.app.config.speech.model_path).transcribe(path)
        except PhoneSimulError as exc:
            raise StepFailedError(f"transcription failed: {exc}") from exc
        self.transcripts.setdefault(s.call, []).append(text)
        try:
            Path(path).with_suffix(".txt").write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            logger.warning("Cannot write transcript next to %s: %s", path, exc)
        return f"{path} -> {text!r}"

    def _step_expect_speech(self, s: ExpectSpeechStep) -> str:
        self._call(s.call)
        heard = self.transcripts.get(s.call)
        if not heard:
            raise StepFailedError(
                "no transcript yet: use record_start with transcribe: true, then record_stop"
            )
        phrase = self._resolve(s.phrase)
        ok, score = speech.match_phrase(heard[-1], phrase, s.match, s.threshold)
        detail = f"{s.match} match {score:.2f} for {phrase!r} in {heard[-1]!r}"
        if ok:
            return detail
        if not s.required:
            return f"not found (optional): {detail}"
        raise StepFailedError(f"expected speech not heard: {detail}")

    def _step_hold(self, s: HoldStep) -> None:
        self._active(s.call).hold()

    def _step_unhold(self, s: UnholdStep) -> None:
        self._active(s.call).unhold()

    def _step_transfer(self, s: TransferStep) -> None:
        call = self._active(s.call)
        if s.to_call:
            call.transfer_attended(self._active(s.to_call))
        else:
            call.transfer(self._resolve(s.target))
        if s.wait and not call.wait_until_ended(self._remaining(s.timeout)):
            raise StepFailedError("transferred call did not end (transfer not completed?)")

    def _step_hangup(self, s: HangupStep) -> None:
        call = self._call(s.call)
        call.hangup(s.code)
        if not call.wait_until_ended(self._remaining(s.timeout)):
            raise StepFailedError("call did not end after hangup")

    def _step_wait_for_state(self, s: WaitForStateStep) -> None:
        call = self._call(s.call)
        if not call.wait_for_state(s.state, timeout=self._remaining(s.timeout)):
            raise StepFailedError(f"call is {call.state.value}, expected {s.state.value}")

    def _step_wait_for_hangup(self, s: WaitForHangupStep) -> None:
        if not self._call(s.call).wait_until_ended(self._remaining(s.timeout)):
            raise StepFailedError(f"far end did not hang up within {s.timeout:.0f}s")

    def _step_log(self, s: LogStep) -> str:
        message = self._resolve(s.message)
        logger.info("  %s", message)
        return message

    def _step_assert(self, s: AssertStep) -> str:
        r = self._check(s.check)
        if not r.passed:
            raise StepFailedError(r.message)
        return r.message

    # ── assertions ──────────────────────────────────────────────

    def _check(self, a: Any) -> AssertionResult:
        try:
            passed, message = self._evaluate(a)
        except StepFailedError as exc:
            passed, message = False, str(exc)
        logger.log(logging.INFO if passed else logging.ERROR, "  assert %-16s %s %s",
                   a.type, "PASS" if passed else "FAIL", message)  # fmt: skip
        return AssertionResult(a.type, a.call, passed, message)

    def _evaluate(self, a: Any) -> tuple[bool, str]:
        if a.type == "no_errors":
            ok = (len(self.errors) == 0) == a.expected
            return ok, f"{len(self.errors)} error(s)" + (f": {self.errors[0]}" if self.errors else "")
        call = self._call(a.call)
        m = call.metrics
        if a.type == "call_connected":
            connected = m.t_answered is not None
            return connected == a.expected, f"connected={connected}"
        if a.type == "response_code":
            fallback = 200 if m.t_answered is not None else call.last_status_code
            final = self._final_code(call) or fallback
            return final == a.expected, f"final response {final}"
        if a.type == "min_duration":
            return call.duration >= a.expected, f"duration {call.duration:.1f}s"
        if a.type == "max_duration":
            return call.duration <= a.expected, f"duration {call.duration:.1f}s"
        if a.type == "dtmf_received":
            got = call.dtmf_received
            return a.expected.upper() in got, f"received {got!r}"
        if a.type == "max_pdd_ms":
            pdd = m.pdd_ms
            return pdd is not None and pdd <= a.expected, f"PDD {pdd} ms"
        if a.type == "max_setup_ms":
            setup = m.setup_ms
            return setup is not None and setup <= a.expected, f"setup {setup} ms"
        if a.type in ("min_mos", "max_packet_loss_pct", "max_jitter_ms"):
            q = call.sample_quality()
            if q is None or q.mos is None:
                return False, "no voice-quality data (no RTP received)"
            if a.type == "min_mos":
                return q.mos >= a.expected, f"MOS {q.mos} (loss {q.loss_pct}%, jitter {q.jitter_ms} ms)"
            if a.type == "max_packet_loss_pct":
                return q.loss_pct <= a.expected, f"loss {q.loss_pct}% ({q.packets_lost} packets)"
            return q.jitter_ms <= a.expected, f"jitter {q.jitter_ms} ms (max {q.jitter_max_ms} ms)"
        if a.type == "speech_contains":
            heard = self.transcripts.get(a.call)
            if not heard:
                return False, "no transcript (record_start with transcribe: true)"
            phrase = self._resolve(a.phrase)
            scores = [speech.match_phrase(t, phrase, a.match, a.threshold) for t in heard]
            ok = any(passed for passed, _ in scores)
            best = max(sc for _, sc in scores)
            return ok, f"{a.match} match {best:.2f} for {phrase!r} in {len(heard)} transcript(s)"
        msgs = call.find_messages(a.direction, a.method, a.status)
        where = f"{a.direction} {a.method or ''} {a.status or ''}".split()
        if not call.messages:
            return False, "no SIP messages captured (is engine.sip_trace enabled?)"
        if a.type == "message_received":
            return bool(msgs) == a.expected, f"{len(msgs)} matching message(s)"
        if a.type == "header_present":
            found = [m.header(a.header) for m in msgs if m.header(a.header) is not None]
            return bool(found) == a.expected, (
                f"{a.header}: {found[0]}" if found else f"{a.header} absent in {' '.join(where)}"
            )
        if a.type == "header_matches":
            values = [v for msg in msgs for v in msg.header_values(a.header)]
            for v in values:
                if re.search(a.pattern, v):
                    return True, f"{a.header}: {v}"
            return False, f"{a.header} values {values or 'absent'} do not match {a.pattern!r}"
        if a.type == "body_matches":
            for msg in msgs:
                if re.search(a.pattern, msg.body):
                    return True, f"matched in {msg.summary}"
            return False, f"no {' '.join(where)} body matches {a.pattern!r}"
        return False, f"unknown assertion {a.type}"

    @staticmethod
    def _final_code(call: BaseCall) -> int:
        """Final response to the initial INVITE, from the captured messages if available."""
        for msg in call.messages:
            if msg.status_code >= 200 and msg.method == "INVITE":
                return msg.status_code
        return 0


# ── Running files ───────────────────────────────────────────────────


def _is_config_ref(value: str) -> bool:
    return value.lower().endswith(SCENARIO_SUFFIXES)


def expand_paths(paths: Iterable[str | Path]) -> list[Path]:
    """Files as given; directories expanded to their *.yaml/*.yml (sorted)."""
    out: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(f for f in p.iterdir() if f.suffix.lower() in SCENARIO_SUFFIXES)
        else:
            out.append(p)
    return out


def run_scenarios(
    paths: Iterable[str | Path],
    config: AppConfig,
    demo: bool = False,
    variables: dict[str, str] | None = None,
    repeat: int = 1,
    fail_fast: bool = False,
    tags: Iterable[str] = (),
    audio: bool = False,
) -> list[ScenarioResult]:
    """Validate every scenario first, then run them (sharing one app per config)."""
    files = expand_paths(paths)
    scenarios = [Scenario.load(p) for p in files]  # fail before dialling anything
    wanted_tags = set(tags)
    if wanted_tags:
        scenarios = [s for s in scenarios if wanted_tags & set(s.tags)]
    apps: dict[str, PhoneSimulApp] = {}
    results: list[ScenarioResult] = []
    try:
        for scenario in scenarios:
            key = ""
            if _is_config_ref(scenario.account):
                ref = Path(scenario.account)
                if not ref.is_absolute() and scenario.path is not None:
                    ref = scenario.path.parent / ref
                key = str(ref.resolve())
            for iteration in range(1, repeat + 1):
                try:
                    app = apps.get(key)
                    if app is None:
                        cfg = load_config(key) if key else config
                        if not demo and not audio:
                            cfg.media.null_audio = True  # headless unless --audio
                        app = PhoneSimulApp(config=cfg, demo=demo)
                        app.initialize()
                        apps[key] = app
                        _wait_registrations(app)
                    result = ScenarioRunner(app, scenario, variables).run(iteration)
                except PhoneSimulError as exc:
                    result = ScenarioResult(scenario.name, str(scenario.path), error=str(exc))
                results.append(result)
                if fail_fast and not result.passed:
                    return results
    finally:
        for app in apps.values():
            app.shutdown()
    return results


def _wait_registrations(app: PhoneSimulApp, timeout: float = 10.0) -> None:
    for acc in app.accounts:
        if acc.wants_registration and not acc.wait_for_registration(timeout):
            logger.warning("Account %s is not registered (%s %s)", acc.id, acc.reg_code, acc.reg_reason)


def run_scenario(scenario_path: str, config: AppConfig, demo: bool = False) -> bool:
    """Backwards-compatible single-file runner."""
    results = run_scenarios([scenario_path], config, demo=demo)
    return bool(results) and all(r.passed for r in results)
