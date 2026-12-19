"""Speech recognition: text matching, WAV handling and the scenario steps (fake transcriber)."""

from __future__ import annotations

import wave
from array import array
from pathlib import Path

import pytest
import yaml

from phonesimul.cli.scenario import Scenario, ScenarioRunner
from phonesimul.core import speech
from phonesimul.core.errors import ScenarioError, SpeechError


class TestNormalize:
    def test_case_punctuation_and_whitespace(self):
        assert speech.normalize("  Thank   you, for CALLING!  ") == "thank you for calling"

    def test_digits_become_words(self):
        assert speech.normalize("Press 1 for sales, 2 for billing") == "press one for sales two for billing"
        assert speech.normalize("dial 42") == "dial forty two"
        assert speech.normalize("PIN 2024") == "pin two zero two four"
        assert speech.normalize("option 007") == "option zero zero seven"

    def test_apostrophes_do_not_split_words(self):
        assert speech.normalize("we're closed") == "were closed"


class TestMatch:
    TRANSCRIPT = "welcome to acme press one for sales press two for billing"

    def test_contains_uses_whole_words(self):
        assert speech.match_phrase(self.TRANSCRIPT, "press 1 for sales")[0]
        assert not speech.match_phrase("pressed one", "press one")[0]

    def test_contains_is_not_fuzzy(self):
        assert not speech.match_phrase(self.TRANSCRIPT, "press one for sails", "contains")[0]

    def test_exact(self):
        assert speech.match_phrase("Press one.", "press 1", "exact")[0]
        assert not speech.match_phrase(self.TRANSCRIPT, "press one for sales", "exact")[0]

    def test_fuzzy_tolerates_a_misheard_word(self):
        ok, score = speech.match_phrase(self.TRANSCRIPT, "press one for sails", "fuzzy", 0.8)
        assert ok and 0.8 <= score < 1.0

    def test_fuzzy_rejects_a_different_phrase(self):
        assert not speech.match_phrase(self.TRANSCRIPT, "your call may be recorded", "fuzzy", 0.8)[0]

    def test_empty_transcript_never_matches(self):
        assert speech.match_phrase("", "hello", "fuzzy") == (False, 0.0)

    def test_empty_phrase_is_an_error(self):
        with pytest.raises(ValueError):
            speech.match_phrase("hello", "!!!")


def write_wav(path: Path, samples: list[int], rate: int = 8000, channels: int = 1) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(array("h", samples).tobytes())
    return path


class TestReadWav:
    def test_resamples_8k_to_16k(self, tmp_path):
        out = speech._read_wav(str(write_wav(tmp_path / "a.wav", [100] * 800, rate=8000)))
        assert len(out) == 1600

    def test_downmixes_stereo(self, tmp_path):
        out = speech._read_wav(str(write_wav(tmp_path / "s.wav", [100, 300] * 400, rate=16000, channels=2)))
        assert len(out) == 400 and set(out) == {200}

    def test_rejects_non_wav(self, tmp_path):
        bad = tmp_path / "x.wav"
        bad.write_bytes(b"not a wav")
        with pytest.raises(SpeechError):
            speech._read_wav(str(bad))


class TestAvailability:
    def test_reports_missing_model(self, tmp_path, monkeypatch):
        monkeypatch.setenv(speech.MODEL_ENV, str(tmp_path / "nope"))
        monkeypatch.setattr(speech, "USER_DIR", tmp_path / "home")
        assert speech.resolve_model_path() is None

    def test_env_var_and_config_find_a_model_folder(self, tmp_path, monkeypatch):
        model = tmp_path / "model"
        model.mkdir()
        monkeypatch.setenv(speech.MODEL_ENV, str(model))
        assert speech.resolve_model_path() == model
        other = tmp_path / "other"
        other.mkdir()
        assert speech.resolve_model_path(str(other)) == other  # explicit config wins

    def test_get_transcriber_raises_when_unavailable(self, monkeypatch):
        monkeypatch.setattr(speech, "availability", lambda configured="": "no model")
        with pytest.raises(SpeechError, match="no model"):
            speech.get_transcriber()


class FakeTranscriber:
    def __init__(self, text: str) -> None:
        self.text = text
        self.files: list[str] = []

    def transcribe(self, wav_path: str) -> str:
        self.files.append(wav_path)
        return self.text


@pytest.fixture
def fake_speech(monkeypatch):
    fake = FakeTranscriber("Welcome to Acme. Press 1 for sales, press 2 for billing.")
    monkeypatch.setattr(speech, "availability", lambda configured="": "")
    monkeypatch.setattr(speech, "get_transcriber", lambda configured="": fake)
    return fake


def scenario(tmp_path, steps, assertions=()):
    head = [{"action": "call", "target": "sip:echo@demo.phonesimul"}, {"action": "wait", "duration": 1}]
    tail = [{"action": "record_stop"}, *steps, {"action": "hangup"}]
    data = {
        "steps": [
            *head,
            {"action": "record_start", "file": str(tmp_path / "rec.wav"), "transcribe": True},
            {"action": "wait", "duration": 1},
            *tail,
        ],  # fmt: skip
        "assertions": list(assertions),
    }
    p = tmp_path / "s.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return Scenario.load(p)


class TestScenarioSteps:
    def test_expect_speech_passes_and_saves_transcript(self, demo_app, tmp_path, fake_speech):
        sc = scenario(tmp_path, [{"action": "expect_speech", "phrase": "press 1 for sales"}],
                      [{"type": "speech_contains", "phrase": "press two for billing"}])  # fmt: skip
        result = ScenarioRunner(demo_app, sc).run()
        assert result.passed, result.failure_summary
        assert result.transcripts == {"main": [fake_speech.text]}
        assert fake_speech.files == [str(tmp_path / "rec.wav")]
        assert (tmp_path / "rec.txt").read_text(encoding="utf-8").strip() == fake_speech.text

    def test_missing_phrase_fails(self, demo_app, tmp_path, fake_speech):
        sc = scenario(tmp_path, [{"action": "expect_speech", "phrase": "your call may be recorded"}])
        result = ScenarioRunner(demo_app, sc).run()
        assert not result.passed
        assert "expected speech not heard" in result.failure_summary

    def test_required_false_is_a_note(self, demo_app, tmp_path, fake_speech):
        sc = scenario(tmp_path, [{"action": "expect_speech", "phrase": "recorded", "required": False}])
        result = ScenarioRunner(demo_app, sc).run()
        assert result.passed, result.failure_summary
        assert any("optional" in s.message for s in result.steps)

    def test_speech_contains_assertion_fails_when_absent(self, demo_app, tmp_path, fake_speech):
        sc = scenario(tmp_path, [], [{"type": "speech_contains", "phrase": "goodbye"}])
        result = ScenarioRunner(demo_app, sc).run()
        assert not result.passed
        assert "speech_contains" in result.failure_summary

    def test_expect_speech_without_a_transcript_explains_itself(self, demo_app, tmp_path):
        data = {"steps": [{"action": "call", "target": "sip:echo@demo.phonesimul"},
                          {"action": "expect_speech", "phrase": "hello"}, {"action": "hangup"}]}  # fmt: skip
        p = tmp_path / "n.yaml"
        p.write_text(yaml.safe_dump(data), encoding="utf-8")
        result = ScenarioRunner(demo_app, Scenario.load(p)).run()
        assert not result.passed
        assert "transcribe: true" in result.failure_summary

    def test_unavailable_speech_fails_at_record_start(self, demo_app, tmp_path, monkeypatch):
        monkeypatch.setattr(speech, "availability", lambda configured="": "Vosk is not installed")
        result = ScenarioRunner(demo_app, scenario(tmp_path, [])).run()
        assert not result.passed
        assert "Vosk is not installed" in result.failure_summary


class TestValidation:
    def test_bad_match_mode_is_rejected(self, tmp_path):
        data = {"steps": [{"action": "call", "target": "sip:a@b"},
                          {"action": "expect_speech", "phrase": "x", "match": "psychic"}]}  # fmt: skip
        p = tmp_path / "v.yaml"
        p.write_text(yaml.safe_dump(data), encoding="utf-8")
        with pytest.raises(ScenarioError, match="expect_speech.match.*'exact', 'contains' or 'fuzzy'"):
            Scenario.load(p)

    def test_expect_speech_before_a_call_is_rejected(self, tmp_path):
        p = tmp_path / "v2.yaml"
        p.write_text(
            yaml.safe_dump({"steps": [{"action": "expect_speech", "phrase": "x"}]}), encoding="utf-8"
        )
        with pytest.raises(ScenarioError, match="before it exists"):
            Scenario.load(p)
