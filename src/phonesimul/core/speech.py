"""Offline speech-to-text for asserting IVR prompts (optional: pip install 'phonesimul[speech]').

Audio never leaves the machine: Vosk runs locally against a model on disk. Vosk is imported
lazily, so the rest of PhoneSimul works without it.

    phonesimul speech download-model       # fetch the small English model (about 50 MB)
    phonesimul speech status               # is Vosk installed, and where is the model?

Model lookup order: the `speech.model_path` config value, the PHONESIMUL_SPEECH_MODEL
environment variable, then ~/.phonesimul/models/<DEFAULT_MODEL>.
"""

from __future__ import annotations

import atexit
import difflib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import urllib.request
import wave
import zipfile
from array import array
from pathlib import Path
from typing import Protocol

from phonesimul.core.config import USER_DIR
from phonesimul.core.errors import SpeechError

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "vosk-model-small-en-us-0.15"
MODEL_URL = f"https://alphacephei.com/vosk/models/{DEFAULT_MODEL}.zip"
MODEL_ENV = "PHONESIMUL_SPEECH_MODEL"
TARGET_RATE = 16000

# ── Text matching ───────────────────────────────────────────────────

_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
]  # fmt: skip
_TENS = ["_", "_", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def _number_words(token: str) -> str:
    """'1' -> 'one', '42' -> 'forty two', '2024' -> 'two zero two four' (digit by digit)."""
    if len(token) > 1 and token[0] == "0":
        return " ".join(_ONES[int(d)] for d in token)
    n = int(token)
    if n < 20:
        return _ONES[n]
    if n < 100:
        tens, ones = divmod(n, 10)
        return _TENS[tens] + (f" {_ONES[ones]}" if ones else "")
    return " ".join(_ONES[int(d)] for d in token)


def normalize(text: str) -> str:
    """Lowercase, spell out numbers, drop punctuation, collapse whitespace."""
    text = text.lower().replace("'", "")
    text = re.sub(r"\d+", lambda m: f" {_number_words(m.group())} ", text)
    text = re.sub(r"[^a-z]+", " ", text)
    return " ".join(text.split())


def match_phrase(
    transcript: str, phrase: str, mode: str = "contains", threshold: float = 0.8
) -> tuple[bool, float]:
    """Compare a transcript with an expected phrase. Returns (passed, score 0-1).

    exact     the whole normalised transcript equals the phrase
    contains  the phrase occurs as whole words
    fuzzy     the best-matching stretch of the transcript scores >= threshold
    """
    t, p = normalize(transcript), normalize(phrase)
    if not p:
        raise ValueError("expected phrase is empty after normalisation")
    if mode == "exact":
        return t == p, 1.0 if t == p else difflib.SequenceMatcher(None, t, p).ratio()
    if f" {p} " in f" {t} ":
        return True, 1.0
    if mode == "contains":
        return False, _best_window(t, p)
    score = _best_window(t, p)
    return score >= threshold, score


def _best_window(transcript: str, phrase: str) -> float:
    words, n = transcript.split(), len(phrase.split())
    if not words:
        return 0.0
    best = 0.0
    for size in {max(1, n - 1), n, n + 1}:
        for i in range(max(1, len(words) - size + 1)):
            window = " ".join(words[i : i + size])
            best = max(best, difflib.SequenceMatcher(None, window, phrase).ratio())
    return round(best, 3)


# ── Transcription ───────────────────────────────────────────────────


class Transcriber(Protocol):
    def transcribe(self, wav_path: str) -> str: ...


def _read_wav(path: str) -> array:
    """Mono 16-bit samples at TARGET_RATE from a WAV file (downmixes and resamples)."""
    try:
        with wave.open(path, "rb") as w:
            channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError, OSError) as exc:
        raise SpeechError(f"cannot read {path}: {exc}") from exc
    if width != 2:
        raise SpeechError(f"{path}: only 16-bit PCM WAV is supported (got {width * 8}-bit)")
    samples = array("h")
    samples.frombytes(frames[: len(frames) - len(frames) % 2])
    if channels > 1:
        samples = array("h", (sum(samples[i : i + channels]) // channels
                              for i in range(0, len(samples) - channels + 1, channels)))  # fmt: skip
    if rate != TARGET_RATE and len(samples) > 1:
        ratio = rate / TARGET_RATE
        out = array("h")
        for i in range(int(len(samples) / ratio)):
            pos = i * ratio
            j = int(pos)
            frac = pos - j
            nxt = samples[min(j + 1, len(samples) - 1)]
            out.append(int(samples[j] * (1 - frac) + nxt * frac))
        samples = out
    return samples


class VoskTranscriber:
    """Transcribes WAV files with a Vosk model. Loading the model takes a few seconds."""

    def __init__(self, model_path: Path) -> None:
        try:
            import vosk
        except ImportError as exc:
            raise SpeechError("speech recognition needs Vosk: pip install 'phonesimul[speech]'") from exc
        vosk.SetLogLevel(-1)
        self._vosk = vosk
        try:
            self._model = vosk.Model(str(model_path))
        except Exception as exc:
            raise SpeechError(f"cannot load speech model {model_path}: {exc}") from exc

    def transcribe(self, wav_path: str) -> str:
        samples = _read_wav(wav_path)
        rec = self._vosk.KaldiRecognizer(self._model, TARGET_RATE)
        data = samples.tobytes()
        step = 8000  # 0.25 s chunks
        for i in range(0, len(data), step):
            rec.AcceptWaveform(data[i : i + step])
        return str(json.loads(rec.FinalResult()).get("text", "")).strip()


def resolve_model_path(configured: str = "") -> Path | None:
    for candidate in (configured, os.environ.get(MODEL_ENV, ""), str(USER_DIR / "models" / DEFAULT_MODEL)):
        if candidate and Path(candidate).expanduser().is_dir():
            return Path(candidate).expanduser()
    return None


_cache: dict[str, Transcriber] = {}
_cache_lock = threading.Lock()

# Free models while the interpreter is still whole: Vosk's destructor prints a traceback otherwise.
atexit.register(_cache.clear)


def availability(configured: str = "") -> str:
    """'' when speech recognition can run, else a message saying what is missing."""
    try:
        import vosk  # noqa: F401
    except ImportError:
        return "Vosk is not installed: pip install 'phonesimul[speech]'"
    if resolve_model_path(configured) is None:
        return "no speech model found: run `phonesimul speech download-model` (or set speech.model_path)"
    return ""


def get_transcriber(configured: str = "") -> Transcriber:
    """The shared transcriber (model loaded once per process). Raises SpeechError if unavailable."""
    problem = availability(configured)
    if problem:
        raise SpeechError(problem)
    path = resolve_model_path(configured)
    assert path is not None
    with _cache_lock:
        key = str(path)
        if key not in _cache:
            logger.info("Loading speech model %s", path)
            _cache[key] = VoskTranscriber(path)
        return _cache[key]


def download_model(dest: Path | None = None, url: str = MODEL_URL) -> Path:
    """Download and unpack the default Vosk model. Only the model is fetched; nothing is uploaded."""
    models = dest or (USER_DIR / "models")
    target = models / DEFAULT_MODEL
    if target.is_dir():
        return target
    models.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=models) as tmp:
        archive = Path(tmp) / "model.zip"
        logger.info("Downloading %s", url)
        try:
            with urllib.request.urlopen(url, timeout=60) as resp, open(archive, "wb") as out:  # noqa: S310
                shutil.copyfileobj(resp, out)
            with zipfile.ZipFile(archive) as z:
                z.extractall(tmp)
        except (OSError, zipfile.BadZipFile) as exc:
            raise SpeechError(f"model download failed: {exc}") from exc
        extracted = Path(tmp) / DEFAULT_MODEL
        if not extracted.is_dir():
            raise SpeechError(f"unexpected model archive layout (no {DEFAULT_MODEL}/ folder)")
        shutil.move(str(extracted), str(target))
    return target
