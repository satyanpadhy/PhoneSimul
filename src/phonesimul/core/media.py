"""Audio devices and WAV file checks.

Per-call playback/recording lives on the call objects (core/call.py); this module
validates WAV files up front - a bad file must fail with a clear message before the call,
not as an opaque PJSIP error mid-scenario - and manages sound devices.
"""

from __future__ import annotations

import logging
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from phonesimul.core.errors import MediaError

if TYPE_CHECKING:
    from phonesimul.core.worker import SipWorker

logger = logging.getLogger(__name__)

try:
    import pjsua2 as pj

    PJSIP_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on the environment
    pj = None  # type: ignore[assignment]
    PJSIP_AVAILABLE = False

# WAVE format tags PJMEDIA's file player understands
_WAV_PCM, _WAV_ALAW, _WAV_ULAW = 1, 6, 7
_WAV_EXTENSIBLE = 0xFFFE


@dataclass(frozen=True)
class WavInfo:
    path: str
    channels: int
    sample_rate: int
    bits: int
    format_tag: int
    duration: float


def validate_wav(path: str | Path) -> WavInfo:
    """Check that PJSIP can play `path`: RIFF/WAVE, mono, PCM16 (or 8-bit A-law/u-law).

    Raises MediaError with a fix-it hint otherwise.
    """
    p = Path(path)
    hint = "convert with: ffmpeg -i in.wav -ac 1 -ar 8000 -acodec pcm_s16le out.wav"
    if not p.is_file():
        raise MediaError(f"audio file not found: {p}")
    try:
        with p.open("rb") as f:
            header = f.read(12)
            if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
                raise MediaError(f"{p.name} is not a WAV file ({hint})")
            fmt: tuple[int, int, int, int] | None = None
            data_size = 0
            while True:
                chunk = f.read(8)
                if len(chunk) < 8:
                    break
                cid, size = chunk[:4], struct.unpack("<I", chunk[4:])[0]
                if cid == b"fmt ":
                    body = f.read(size)
                    if len(body) < 16:
                        raise MediaError(f"{p.name}: truncated fmt chunk")
                    tag, channels, rate, _, _, bits = struct.unpack("<HHIIHH", body[:16])
                    if tag == _WAV_EXTENSIBLE and len(body) >= 26:
                        tag = struct.unpack("<H", body[24:26])[0]
                    fmt = (tag, channels, rate, bits)
                elif cid == b"data":
                    data_size = size
                    break
                else:
                    f.seek(size + (size & 1), 1)
    except OSError as exc:
        raise MediaError(f"cannot read {p}: {exc}") from exc
    if fmt is None:
        raise MediaError(f"{p.name}: no fmt chunk ({hint})")
    tag, channels, rate, bits = fmt
    if channels != 1:
        raise MediaError(f"{p.name} has {channels} channels; PhoneSimul needs mono ({hint})")
    if not ((tag == _WAV_PCM and bits == 16) or (tag in (_WAV_ALAW, _WAV_ULAW) and bits == 8)):
        raise MediaError(f"{p.name}: unsupported encoding (tag={tag}, {bits}-bit) ({hint})")
    if rate not in (8000, 16000, 32000, 44100, 48000):
        logger.warning("%s: unusual sample rate %d Hz; it will be resampled", p.name, rate)
    bytes_per_sec = rate * channels * (bits // 8) or 1
    return WavInfo(str(p), channels, rate, bits, tag, data_size / bytes_per_sec)


@dataclass
class AudioDeviceInfo:
    """Audio device information for UI display."""

    index: int
    name: str
    input_count: int
    output_count: int
    driver: str = ""

    @property
    def is_input(self) -> bool:
        return self.input_count > 0

    @property
    def is_output(self) -> bool:
        return self.output_count > 0


class MediaManager:
    """Sound device enumeration/selection. Every PJSIP call runs on the SIP worker."""

    def __init__(self, worker: SipWorker | None = None, demo: bool = False) -> None:
        self._worker = worker
        self._demo = demo
        self.null_device = False

    def _endpoint(self) -> Any:
        return pj.Endpoint.instance() if PJSIP_AVAILABLE else None

    def _available(self) -> bool:
        return PJSIP_AVAILABLE and not self._demo and self._worker is not None and self._worker.is_running

    def list_audio_devices(self) -> list[AudioDeviceInfo]:
        """Enumerate audio devices; demo/no-PJSIP mode returns a placeholder device."""
        if not self._available():
            return [AudioDeviceInfo(0, "Default device (simulated)", 1, 1, "demo")]
        assert self._worker is not None
        try:
            return self._worker.call(self._enumerate)
        except Exception:
            logger.exception("Error enumerating audio devices")
            return []

    def _enumerate(self) -> list[AudioDeviceInfo]:
        adm = self._endpoint().audDevManager()
        devices = []
        try:
            infos = list(adm.enumDev2())
        except AttributeError:  # PJSIP < 2.10
            infos = [adm.getDevInfo(i) for i in range(adm.getDevCount())]
        for i, info in enumerate(infos):
            devices.append(
                AudioDeviceInfo(
                    # The device index is the position in this list. Never read info.id: SWIG
                    # wraps pjmedia_aud_dev_index as an opaque pointer (not an int), which
                    # setCaptureDev() rejects and which prints "swig/python detected a memory leak".
                    index=i,
                    name=info.name,
                    input_count=info.inputCount,
                    output_count=info.outputCount,
                    driver=info.driver,
                )
            )
        return devices

    def get_input_devices(self) -> list[AudioDeviceInfo]:
        return [d for d in self.list_audio_devices() if d.is_input]

    def get_output_devices(self) -> list[AudioDeviceInfo]:
        return [d for d in self.list_audio_devices() if d.is_output]

    def find_device(self, name: str, want_input: bool) -> AudioDeviceInfo | None:
        """First device whose name contains `name` (case-insensitive). Indexes shift when
        devices are plugged in, so configs refer to devices by name."""
        needle = name.lower()
        for dev in self.list_audio_devices():
            if needle in dev.name.lower() and (dev.is_input if want_input else dev.is_output):
                return dev
        return None

    def set_audio_devices(self, capture_idx: int, playback_idx: int) -> None:
        if not self._available():
            return
        assert self._worker is not None

        def apply() -> None:
            adm = self._endpoint().audDevManager()
            adm.setCaptureDev(capture_idx)
            adm.setPlaybackDev(playback_idx)
            self.null_device = False

        try:
            self._worker.call(apply)
            logger.info("Audio devices set: capture=%d playback=%d", capture_idx, playback_idx)
        except Exception:
            logger.exception("Error setting audio devices")

    def apply_config(self, capture_name: str, playback_name: str, null_audio: bool) -> None:
        """Worker thread: pick devices from config, falling back to the null device on
        machines without sound hardware (servers, containers, CI)."""
        if not PJSIP_AVAILABLE or self._demo:
            return
        adm = self._endpoint().audDevManager()
        try:
            count = adm.getDevCount()
        except Exception:
            count = 0
        if null_audio or count == 0:
            adm.setNullDev()
            self.null_device = True
            if not null_audio:
                logger.warning("No sound devices found: using the null audio device")
            return
        devices = self._enumerate()
        for name, is_input in ((capture_name, True), (playback_name, False)):
            if not name:
                continue
            match = next(
                (d for d in devices if name.lower() in d.name.lower()
                 and (d.is_input if is_input else d.is_output)),
                None,
            )  # fmt: skip
            if match is None:
                logger.warning("Audio device %r not found; using the default", name)
            elif is_input:
                adm.setCaptureDev(match.index)
            else:
                adm.setPlaybackDev(match.index)

    def stop_all(self) -> None:
        """Kept for API compatibility: per-call media is released with the calls."""
