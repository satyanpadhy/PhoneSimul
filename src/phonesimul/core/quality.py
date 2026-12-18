"""Voice-quality metrics for a call: packet loss, jitter, round-trip time and an estimated MOS.

The numbers come from the RTP/RTCP statistics PJSIP keeps per audio stream. MOS is estimated
with a simplified ITU-T G.107 E-model (the same approach as most RTCP-XR / VoIP monitors):
it is an *estimate* from network impairments and the codec, not a listening test.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

# Codec impairment factor Ie and packet-loss robustness Bpl (ITU-T G.113 Appendix I).
# Unknown codecs fall back to G.711 values.
_CODEC_IMPAIRMENT: dict[str, tuple[float, float]] = {
    "pcmu": (0.0, 25.1),
    "pcma": (0.0, 25.1),
    "g722": (0.0, 25.1),
    "gsm": (20.0, 16.1),
    "ilbc": (11.0, 32.0),
    "speex": (10.0, 20.0),
    "g729": (11.0, 19.0),
    "opus": (0.0, 25.1),
}


def codec_params(codec: str) -> tuple[float, float]:
    return _CODEC_IMPAIRMENT.get(codec.split("/")[0].strip().lower(), _CODEC_IMPAIRMENT["pcmu"])


def estimate_mos(loss_pct: float, jitter_ms: float, rtt_ms: float = 0.0, codec: str = "PCMU") -> float:
    """Estimated MOS (1.0-4.5) from loss %, mean jitter (ms), RTT (ms) and codec."""
    ie, bpl = codec_params(codec)
    # One-way delay: half the RTT, plus a de-jitter buffer sized at ~2x jitter, plus packetisation.
    delay = max(0.0, rtt_ms) / 2 + 2 * max(0.0, jitter_ms) + 20.0
    id_ = 0.024 * delay + (0.11 * (delay - 177.3) if delay > 177.3 else 0.0)
    ppl = min(100.0, max(0.0, loss_pct))
    ie_eff = ie + (95.0 - ie) * ppl / (ppl + bpl)
    r = 93.2 - id_ - ie_eff
    if r <= 0:
        return 1.0
    if r >= 100:
        return 4.5
    return round(max(1.0, min(4.5, 1 + 0.035 * r + r * (r - 60) * (100 - r) * 7e-6)), 2)


@dataclass
class QualityStats:
    """Received-stream quality of one call (what we heard from the far end)."""

    codec: str = ""
    packets_rx: int = 0
    packets_tx: int = 0
    packets_lost: int = 0
    loss_pct: float = 0.0
    jitter_ms: float = 0.0  # mean
    jitter_max_ms: float = 0.0
    rtt_ms: float | None = None  # None when no RTCP round trip was measured
    mos: float | None = None  # None when nothing was received

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_counters(
        cls,
        codec: str,
        packets_rx: int,
        packets_tx: int,
        packets_lost: int,
        jitter_mean_us: float,
        jitter_max_us: float,
        rtt_mean_us: float | None,
    ) -> QualityStats:
        lost = max(0, packets_lost)  # duplicates can drive PJSIP's counter negative
        expected = packets_rx + lost
        loss_pct = round(100.0 * lost / expected, 2) if expected else 0.0
        jitter_ms = round(jitter_mean_us / 1000, 2)
        rtt_ms = round(rtt_mean_us / 1000, 2) if rtt_mean_us else None
        mos = estimate_mos(loss_pct, jitter_ms, rtt_ms or 0.0, codec) if packets_rx > 0 else None
        return cls(
            codec=codec,
            packets_rx=packets_rx,
            packets_tx=packets_tx,
            packets_lost=lost,
            loss_pct=loss_pct,
            jitter_ms=jitter_ms,
            jitter_max_ms=round(jitter_max_us / 1000, 2),
            rtt_ms=rtt_ms,
            mos=mos,
        )

    @classmethod
    def from_stream_stat(cls, stat: Any, codec: str = "") -> QualityStats:
        """Build from a pjsua2 `StreamStat` (as returned by `Call.getStreamStat`)."""
        rtcp = stat.rtcp
        rx = rtcp.rxStat
        rtt = rtcp.rttUsec
        return cls.from_counters(
            codec=codec,
            packets_rx=int(rx.pkt),
            packets_tx=int(rtcp.txStat.pkt),
            packets_lost=int(rx.loss),
            jitter_mean_us=float(rx.jitterUsec.mean),
            jitter_max_us=float(rx.jitterUsec.max),
            rtt_mean_us=float(rtt.mean) if int(rtt.n) > 0 else None,
        )
