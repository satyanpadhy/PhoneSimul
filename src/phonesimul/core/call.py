"""PJSIP call backend: the `_do_*` operations of BaseCall on top of pjsua2.Call.

Every method here runs on the SIP worker thread. pj objects (Call, AudioMediaPlayer,
AudioMediaRecorder, ToneGenerator) are created and destroyed only on that thread, and a
pj.Call is never deleted inside its own callback (it is released on the next loop turn).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from phonesimul.core.call_base import BaseCall, CallDirection, CallState
from phonesimul.core.errors import CallError, MediaError, describe_pj_error
from phonesimul.core.events import EventType
from phonesimul.core.headers import apply_sdp_attributes
from phonesimul.core.quality import QualityStats

if TYPE_CHECKING:
    from phonesimul.core.account import PjsuaAccount

logger = logging.getLogger(__name__)

try:
    import pjsua2 as pj

    PJSIP_AVAILABLE = True
except ImportError:
    pj = None  # type: ignore[assignment]
    PJSIP_AVAILABLE = False


def _state_map() -> dict[int, CallState]:
    return {
        pj.PJSIP_INV_STATE_NULL: CallState.NULL,
        pj.PJSIP_INV_STATE_CALLING: CallState.CALLING,
        pj.PJSIP_INV_STATE_INCOMING: CallState.INCOMING,
        pj.PJSIP_INV_STATE_EARLY: CallState.EARLY,
        pj.PJSIP_INV_STATE_CONNECTING: CallState.CONNECTING,
        pj.PJSIP_INV_STATE_CONFIRMED: CallState.CONFIRMED,
        pj.PJSIP_INV_STATE_DISCONNECTED: CallState.DISCONNECTED,
    }


def build_tx_option(
    headers: list[tuple[str, str]], body: tuple[str, str] | None = None, multipart: bool = False
) -> Any:
    """pj.SipTxOption with headers and an optional body.

    With multipart=True (INVITE) the body becomes an extra multipart/mixed part next to the
    SDP that PJSIP adds itself; otherwise it is the message's only body (INFO).
    """
    tx = pj.SipTxOption()
    for name, value in headers:
        hdr = pj.SipHeader()
        hdr.hName, hdr.hValue = name, value
        tx.headers.append(hdr)
    if body is not None:
        ctype, content = body
        if multipart:
            mtype, _, subtype = ctype.partition("/")
            part = pj.SipMultipartPart()
            part.contentType.type = mtype
            part.contentType.subType = subtype
            part.body = content
            tx.multipartContentType.type = "multipart"
            tx.multipartContentType.subType = "mixed"
            tx.multipartParts.append(part)
        else:
            tx.contentType = ctype
            tx.msgBody = content
    return tx


class PjsuaCall(BaseCall):
    """A call carried by PJSIP."""

    account: PjsuaAccount

    def __init__(self, account: PjsuaAccount, direction: CallDirection = CallDirection.OUTGOING):
        super().__init__(account, direction)
        self._pj: Any = None
        self._aud: Any = None
        self._player: Any = None
        self._recorder: Any = None
        self._tone: Any = None
        self._level_sink: Any = None  # headless: the AudioMedia connected to the null device for metering

    # ── Helpers ─────────────────────────────────────────────────

    def _tx(self, method: str, body: bool = False) -> Any:
        return build_tx_option(self.headers_for(method), self.invite_body() if body else None, multipart=body)

    def _require_pj(self) -> Any:
        if self._pj is None:
            raise CallError("call has no SIP session")
        return self._pj

    def _null_audio(self) -> bool:
        return bool(self.services.config.media.null_audio)

    def _attach(self, pj_call_id: int) -> None:
        """Wrap an incoming PJSIP call (worker thread, inside onIncomingCall)."""
        self._pj = _PjCall(self, self.account.pj_account, pj_call_id)
        ci = self._pj.getInfo()
        self.remote_uri = ci.remoteUri
        self.local_uri = ci.localUri or self.local_uri
        self._set_sip_call_id(ci.callIdString)
        self._update_state(CallState.INCOMING)

    def _release(self) -> None:
        self._release_media()
        self._pj = None

    def _release_media(self) -> None:
        for attr in ("_player", "_recorder", "_tone"):
            obj = getattr(self, attr)
            if obj is not None and self._aud is not None:
                try:
                    obj.stopTransmit(self._aud)
                except Exception:
                    pass
            setattr(self, attr, None)
        self._aud = None
        self._level_sink = None

    # ── Operations (worker thread) ──────────────────────────────

    def _do_make_call(self, dest_uri: str) -> None:
        self._pj = _PjCall(self, self.account.pj_account, pj.PJSUA_INVALID_ID)
        prm = pj.CallOpParam(True)
        prm.txOption = self._tx("INVITE", body=True)
        try:
            self._pj.makeCall(dest_uri, prm)
        except Exception as exc:
            self._pj = None
            self._update_state(CallState.DISCONNECTED, 0, describe_pj_error(exc))
            raise
        if not self.sip_call_id:
            try:
                self._set_sip_call_id(self._pj.getInfo().callIdString)
            except Exception:
                pass

    def _do_answer(self, code: int) -> None:
        prm = pj.CallOpParam(True)
        prm.statusCode = code
        prm.txOption = self._tx("RESPONSE")
        self._require_pj().answer(prm)

    def _do_hangup(self, code: int) -> None:
        if self._pj is None:
            return
        prm = pj.CallOpParam()
        prm.statusCode = code
        if self.state == CallState.CONFIRMED:
            self._store_quality()  # last chance: the stream stats go away with the media
            prm.txOption = self._tx("BYE")
        elif self.direction == CallDirection.INCOMING:
            prm.txOption = self._tx("RESPONSE")
        self._pj.hangup(prm)

    def _do_hold(self) -> None:
        prm = pj.CallOpParam(True)
        prm.txOption = self._tx("INVITE")
        self._require_pj().setHold(prm)

    def _do_unhold(self) -> None:
        prm = pj.CallOpParam(True)
        prm.opt.flag = pj.PJSUA_CALL_UNHOLD
        prm.txOption = self._tx("INVITE")
        self._require_pj().reinvite(prm)

    def _do_send_dtmf(self, digits: str, method: str, duration_ms: int) -> None:
        call = self._require_pj()
        if method in ("auto", "rfc2833"):
            try:
                prm = pj.CallSendDtmfParam()
                prm.method = pj.PJSUA_DTMF_METHOD_RFC2833
                prm.digits = digits
                prm.duration = duration_ms
                call.sendDtmf(prm)
                return
            except AttributeError:  # PJSIP < 2.10: no sendDtmf()
                try:
                    call.dialDtmf(digits)
                    return
                except Exception as exc:
                    if method == "rfc2833":
                        raise CallError(f"RFC 2833 DTMF failed: {describe_pj_error(exc)}") from exc
            except Exception as exc:
                if method == "rfc2833":
                    raise CallError(
                        "RFC 2833 DTMF unavailable (peer did not negotiate telephone-event): "
                        f"{describe_pj_error(exc)}"
                    ) from exc
                logger.info("Call #%d: RFC 2833 unavailable, falling back to SIP INFO", self.id)
            method = "sip_info"
        if method == "sip_info":
            for digit in digits:
                prm = pj.CallSendRequestParam()
                prm.method = "INFO"
                prm.txOption = build_tx_option(
                    self.headers_for("INFO"),
                    ("application/dtmf-relay", f"Signal={digit}\r\nDuration={duration_ms}\r\n"),
                )
                call.sendRequest(prm)
        elif method == "inband":
            self._play_tones(digits, duration_ms)

    def _play_tones(self, digits: str, duration_ms: int) -> None:
        if self._aud is None:
            raise MediaError("in-band DTMF needs active audio")
        if self._tone is None:
            self._tone = pj.ToneGenerator()
            self._tone.createToneGenerator()
            self._tone.startTransmit(self._aud)
        vec = pj.ToneDigitVector()
        for d in digits:
            td = pj.ToneDigit()
            td.digit = d
            td.on_msec = duration_ms
            td.off_msec = 100
            td.volume = 0
            vec.append(td)
        self._tone.playDigits(vec)

    def _do_transfer(self, dest_uri: str) -> None:
        prm = pj.CallOpParam(True)
        prm.txOption = self._tx("REFER")
        self._require_pj().xfer(dest_uri, prm)

    def _do_transfer_attended(self, target: BaseCall) -> None:
        other = getattr(target, "_pj", None)
        if other is None:
            raise CallError("attended transfer target has no SIP session")
        prm = pj.CallOpParam(True)
        prm.txOption = self._tx("REFER")
        self._require_pj().xferReplaces(other, prm)

    def _do_set_mute(self, mute: bool) -> None:
        if self._aud is None or self._null_audio():
            return
        capture = pj.Endpoint.instance().audDevManager().getCaptureDevMedia()
        if mute:
            capture.stopTransmit(self._aud)
        else:
            capture.startTransmit(self._aud)

    def _do_play_file(self, path: str, loop: bool) -> None:
        if self._aud is None:
            raise MediaError("no active audio stream (call on hold or media not negotiated)")
        self._do_stop_playback()
        player = _Player(self, loop)
        player.createPlayer(path, 0 if loop else pj.PJMEDIA_FILE_NO_LOOP)
        player.startTransmit(self._aud)
        if self._recorder is not None and self.user_data.get("record_both"):
            player.startTransmit(self._recorder)
        self._player = player

    def _do_stop_playback(self) -> None:
        if self._player is not None:
            try:
                if self._aud is not None:
                    self._player.stopTransmit(self._aud)
            except Exception:
                pass
            self._player = None

    def _do_start_recording(self, path: str, both: bool) -> None:
        if self._aud is None:
            raise MediaError("no active audio stream to record")
        self._do_stop_recording()
        rec = pj.AudioMediaRecorder()
        rec.createRecorder(path)
        self._aud.startTransmit(rec)
        self.user_data["record_both"] = both
        if both:
            if not self._null_audio():
                pj.Endpoint.instance().audDevManager().getCaptureDevMedia().startTransmit(rec)
            if self._player is not None:
                self._player.startTransmit(rec)
        self._recorder = rec

    def _do_stop_recording(self) -> None:
        if self._recorder is not None:
            try:
                if self._aud is not None:
                    self._aud.stopTransmit(self._recorder)
            except Exception:
                pass
            self._recorder = None  # the destructor finalises the WAV header

    def _do_sample_quality(self) -> QualityStats | None:
        pjc = self._pj
        if pjc is None:
            return None
        codec = ""
        try:
            codec = str(pjc.getStreamInfo(0).codecName)
        except Exception:
            pass
        return QualityStats.from_stream_stat(pjc.getStreamStat(0), codec)

    def _do_rx_level(self) -> int:
        aud = self._aud
        if aud is None:
            return 0
        if self._null_audio() and self._level_sink is not aud:
            # The conference bridge only reads (and meters) a port that transmits somewhere.
            # Headless calls are connected to nothing, so the level would stay 0: connect the
            # call to the null device on first use (load tests that never ask pay nothing).
            aud.startTransmit(pj.Endpoint.instance().audDevManager().getPlaybackDevMedia())
            self._level_sink = aud
        # pjsua2 names levels from the conference bridge's side: getTxLevel() is what the bridge
        # receives from the call port, i.e. the far end's audio (getRxLevel() is what we send).
        # Both are 0-100 %; PhoneSimul's scale (scenario thresholds, events) is 0-255.
        return min(255, int(aud.getTxLevel()) * 255 // 100)

    # ── Callback handlers (worker thread unless noted) ─────────

    def _on_call_state(self) -> None:
        pjc = self._pj
        if pjc is None:
            return
        ci = pjc.getInfo()
        self._set_sip_call_id(ci.callIdString)
        if ci.remoteUri:
            self.remote_uri = ci.remoteUri
        state = _state_map().get(ci.state, CallState.NULL)
        if state == CallState.DISCONNECTED:
            if self.metrics.t_answered is not None:
                self._store_quality()  # remote BYE: sample before the media is released
            self._release_media()
        self._update_state(state, int(ci.lastStatusCode), str(ci.lastReason))
        if state == CallState.DISCONNECTED:
            # Deleting a pj.Call inside its own callback crashes PJSIP: release next turn
            self.services.worker.call_later(0, self._release)

    def _on_media_state(self) -> None:
        pjc = self._pj
        if pjc is None:
            return
        ci = pjc.getInfo()
        for mi in ci.media:
            if mi.type != pj.PJMEDIA_TYPE_AUDIO:
                continue
            if mi.status in (pj.PJSUA_CALL_MEDIA_ACTIVE, pj.PJSUA_CALL_MEDIA_REMOTE_HOLD):
                aud = pjc.getAudioMedia(mi.index)
                self._aud = aud
                if not self._null_audio():
                    adm = pj.Endpoint.instance().audDevManager()
                    aud.startTransmit(adm.getPlaybackDevMedia())
                    if not self.muted:
                        adm.getCaptureDevMedia().startTransmit(aud)
                self._reconnect_media(aud)
                self._set_media(True, remote_hold=mi.status == pj.PJSUA_CALL_MEDIA_REMOTE_HOLD)
            else:
                self._set_media(False)
            return
        self._aud = None
        self._set_media(False)

    def _reconnect_media(self, aud: Any) -> None:
        """Reconnect the WAV player, recorder and tone generator to the call's audio port.

        A re-INVITE that restarts the stream (hold/resume, a codec change, a PBX re-INVITE) gives
        the call a new conference-bridge port, and its old connections are gone. Connecting a
        pair that is already connected is harmless, so this runs on every media update.
        """
        for source, sink, what in (
            (self._player, aud, "player"),
            (aud, self._recorder, "recorder"),
            (self._tone, aud, "tone generator"),
        ):
            if source is None or sink is None:
                continue
            try:
                source.startTransmit(sink)
            except Exception:
                logger.exception("Call #%d: could not reconnect the %s", self.id, what)

    def _on_sdp_created(self, prm: Any) -> None:
        attrs = self.sdp_attributes()
        if attrs:
            ctx = self.context()
            resolve = self.services.injector.resolve
            prm.sdp.wholeSdp = apply_sdp_attributes(prm.sdp.wholeSdp, attrs, lambda s: resolve(s, ctx))

    def _on_transfer_status(self, code: int, reason: str, final: bool) -> None:
        self.services.event_bus.emit(
            EventType.TRANSFER_STATUS, call=self, call_id=self.id,
            status_code=code, reason=reason, final=final,
        )  # fmt: skip
        if final and 200 <= code < 300 and self.services.config.engine.hangup_after_transfer:
            self.services.worker.call_later(0, lambda: self._do_hangup(0))

    def _new_stack_call(self, direction: CallDirection, uri: str = "") -> Any:
        """Wrapper for a call PJSIP creates itself (REFER target, Replaces)."""
        call = PjsuaCall(self.account, direction)
        call.remote_uri = uri
        call._pj = _PjCall(call, self.account.pj_account, pj.PJSUA_INVALID_ID)
        if self.services.register_call is not None:
            self.services.register_call(call)
        return call._pj


if PJSIP_AVAILABLE:

    class _PjCall(pj.Call):
        """pj.Call subclass forwarding callbacks to its PjsuaCall. Never raises into C++."""

        def __init__(self, owner: PjsuaCall, account: Any, call_id: int) -> None:
            super().__init__(account, call_id)
            self._owner = owner

        def onCallState(self, prm: Any) -> None:
            try:
                self._owner._on_call_state()
            except Exception:
                logger.exception("onCallState failed")

        def onCallMediaState(self, prm: Any) -> None:
            try:
                self._owner._on_media_state()
            except Exception:
                logger.exception("onCallMediaState failed")

        def onDtmfDigit(self, prm: Any) -> None:
            # May run on a PJSIP media thread: hand over to the worker, never block here
            try:
                self._owner.services.worker.submit(self._owner._on_dtmf, str(prm.digit), str(prm.method))
            except Exception:
                logger.exception("onDtmfDigit failed")

        def onCallSdpCreated(self, prm: Any) -> None:
            try:
                self._owner._on_sdp_created(prm)
            except Exception:
                logger.exception("onCallSdpCreated failed")

        def onCallTransferStatus(self, prm: Any) -> None:
            try:
                self._owner._on_transfer_status(int(prm.statusCode), str(prm.reason), bool(prm.finalNotify))
            except Exception:
                logger.exception("onCallTransferStatus failed")

        def onCallTransferRequest(self, prm: Any) -> None:
            # Incoming REFER: accept (202) and let PJSIP call the target with our wrapper
            try:
                prm.statusCode = 202
                if hasattr(prm, "newCall"):
                    prm.newCall = self._owner._new_stack_call(CallDirection.OUTGOING, str(prm.dstUri))
                logger.info("Call #%d transferred to %s", self._owner.id, prm.dstUri)
            except Exception:
                logger.exception("onCallTransferRequest failed")

        def onCallReplaced(self, prm: Any) -> None:
            try:
                if hasattr(prm, "newCall"):
                    prm.newCall = self._owner._new_stack_call(CallDirection.INCOMING)
            except Exception:
                logger.exception("onCallReplaced failed")

    class _Player(pj.AudioMediaPlayer):
        """WAV player that reports end-of-file (PJSIP >= 2.10)."""

        def __init__(self, owner: PjsuaCall, loop: bool) -> None:
            super().__init__()
            self._owner = owner
            self._loop = loop

        def onEof2(self) -> None:
            if self._loop:  # looping players report every wrap-around
                return
            try:
                owner = self._owner
                owner.services.worker.call_later(0, owner._playback_finished)
            except Exception:
                logger.exception("onEof2 failed")


# Backwards-compatible name used by older plugins / code
PhoneCall = PjsuaCall
