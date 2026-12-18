"""A small fake of the pjsua2 Python API, used to test PhoneSimul's PJSIP backend.

It models the attributes and calls PhoneSimul uses and simulates a far end: callbacks
are queued and delivered from Endpoint.libHandleEvents(), exactly like PJSIP with
uaConfig.threadCnt = 0. It does not validate SIP behaviour - only that PhoneSimul drives
the API the way PJSUA2 expects (right thread, right objects, right fields).

Dialled user parts: "486..." -> 486 Busy Here, anything else answers.
"""

from __future__ import annotations

import threading
from collections import deque
from types import SimpleNamespace
from typing import Any

# ── Constants ───────────────────────────────────────────────────────
PJSUA_INVALID_ID = -1
PJSIP_TRANSPORT_UDP, PJSIP_TRANSPORT_TCP, PJSIP_TRANSPORT_TLS = 1, 2, 3
PJSIP_TRANSPORT_UDP6, PJSIP_TRANSPORT_TCP6, PJSIP_TRANSPORT_TLS6 = 129, 130, 131
(PJSIP_INV_STATE_NULL, PJSIP_INV_STATE_CALLING, PJSIP_INV_STATE_INCOMING, PJSIP_INV_STATE_EARLY,
 PJSIP_INV_STATE_CONNECTING, PJSIP_INV_STATE_CONFIRMED, PJSIP_INV_STATE_DISCONNECTED) = range(7)  # fmt: skip
PJMEDIA_TYPE_AUDIO = 1
PJSUA_CALL_MEDIA_NONE, PJSUA_CALL_MEDIA_ACTIVE, PJSUA_CALL_MEDIA_LOCAL_HOLD = 0, 1, 2
PJSUA_CALL_MEDIA_REMOTE_HOLD, PJSUA_CALL_MEDIA_ERROR = 3, 4
PJSUA_CALL_UNHOLD = 1
PJSUA_DTMF_METHOD_RFC2833, PJSUA_DTMF_METHOD_SIP_INFO = 0, 1
PJMEDIA_FILE_NO_LOOP = 1
PJMEDIA_ECHO_WEBRTC = 3
PJMEDIA_SRTP_DISABLED, PJMEDIA_SRTP_OPTIONAL, PJMEDIA_SRTP_MANDATORY = 0, 1, 2
PJSUA_SIP_TIMER_INACTIVE, PJSUA_SIP_TIMER_OPTIONAL = 0, 1
PJSUA_SIP_TIMER_REQUIRED, PJSUA_SIP_TIMER_ALWAYS = 2, 3
PJSUA_100REL_NOT_USED, PJSUA_100REL_MANDATORY, PJSUA_100REL_OPTIONAL = 0, 1, 2
PJ_TURN_TP_UDP, PJ_TURN_TP_TCP, PJ_TURN_TP_TLS = 17, 6, 255
PJSIP_TLSV1_2_METHOD, PJSIP_TLSV1_3_METHOD = 12, 13


class Error(Exception):  # noqa: N818 - pjsua2's name
    def __init__(self, status: int = 1, title: str = "", reason: str = "") -> None:
        super().__init__(reason)
        self.status, self.title, self.reason = status, title, reason


def _thread_check() -> None:
    ep = Endpoint._inst
    if ep is not None and ep._owner is not None and threading.current_thread() is not ep._owner:
        raise AssertionError(f"pjsua2 called from {threading.current_thread().name}, not the SIP thread")


# ── Plain structs ───────────────────────────────────────────────────


class SipHeader:
    def __init__(self) -> None:
        self.hName = ""
        self.hValue = ""


class SipMediaType:
    def __init__(self) -> None:
        self.type = ""
        self.subType = ""


class SipMultipartPart:
    def __init__(self) -> None:
        self.headers: list[SipHeader] = []
        self.contentType = SipMediaType()
        self.body = ""


class SipTxOption:
    def __init__(self) -> None:
        self.targetUri = ""
        self.headers: list[SipHeader] = []
        self.contentType = ""
        self.msgBody = ""
        self.multipartContentType = SipMediaType()
        self.multipartParts: list[SipMultipartPart] = []


class TlsConfig:
    def __init__(self) -> None:
        self.CaListFile = self.certFile = self.privKeyFile = self.password = ""
        self.method = 0
        self.verifyServer = self.verifyClient = False


class TransportConfig:
    def __init__(self) -> None:
        self.port = 0
        self.portRange = 0
        self.boundAddress = ""
        self.publicAddress = ""
        self.tlsConfig = TlsConfig()


class EpConfig:
    def __init__(self) -> None:
        self.uaConfig = SimpleNamespace(userAgent="", maxCalls=4, threadCnt=1, mainThreadOnly=False,
                                        stunServer=[], stunIgnoreFailure=True)  # fmt: skip
        self.logConfig = SimpleNamespace(level=5, consoleLevel=4, msgLogging=True, writer=None)
        self.medConfig = SimpleNamespace(clockRate=16000, sndClockRate=0, channelCount=1, ecTailLen=200,
                                         ecOptions=0, noVad=False, jbMin=-1, jbMax=-1,
                                         sndAutoCloseTime=1)  # fmt: skip


class AuthCredInfo:
    def __init__(self, scheme: str = "", realm: str = "", username: str = "", data_type: int = 0,
                 data: str = "") -> None:  # fmt: skip
        self.scheme, self.realm, self.username, self.dataType, self.data = (
            scheme,
            realm,
            username,
            data_type,
            data,
        )


class AccountConfig:
    def __init__(self) -> None:
        self.idUri = ""
        self.regConfig = SimpleNamespace(registrarUri="", registerOnAdd=True, timeoutSec=300,
                                         retryIntervalSec=300, dropCallsOnFail=False,
                                         unregWaitMsec=4000, headers=[])  # fmt: skip
        self.sipConfig = SimpleNamespace(proxies=[], authCreds=[], transportId=-1)
        self.callConfig = SimpleNamespace(timerUse=1, prackUse=0)
        self.natConfig = SimpleNamespace(iceEnabled=False, contactRewriteUse=1, viaRewriteUse=1,
                                         sdpNatRewriteUse=0, udpKaIntervalSec=15, turnEnabled=False,
                                         turnServer="", turnUserName="", turnPasswordType=0,
                                         turnPassword="", turnConnType=17)  # fmt: skip
        self.mediaConfig = SimpleNamespace(
            transportConfig=TransportConfig(), srtpUse=0, srtpSecureSignaling=1
        )


class CallSetting:
    def __init__(self) -> None:
        self.flag = 0
        self.audioCount = 1


class CallOpParam:
    def __init__(self, use_default: bool = False) -> None:
        self.opt = CallSetting()
        self.statusCode = 0
        self.reason = ""
        self.txOption = SipTxOption()


class CallSendDtmfParam:
    def __init__(self) -> None:
        self.method = 0
        self.digits = ""
        self.duration = 160


class CallSendRequestParam:
    def __init__(self) -> None:
        self.method = ""
        self.txOption = SipTxOption()


class LogWriter:
    def write(self, entry: Any) -> None:  # pragma: no cover - overridden
        pass


# ── Media ───────────────────────────────────────────────────────────


class AudioMedia:
    def __init__(self, level: int = 0) -> None:
        self.level = level
        self.sinks: list[Any] = []

    def startTransmit(self, sink: Any) -> None:
        _thread_check()
        self.sinks.append(sink)

    def stopTransmit(self, sink: Any) -> None:
        _thread_check()
        if sink in self.sinks:
            self.sinks.remove(sink)

    # Like real pjsua2 (media.cpp): levels are 0-100 % and named from the conference bridge's
    # side, so for a call port the far end's audio is getTxLevel() and getRxLevel() is ours.
    def getTxLevel(self) -> int:
        _thread_check()
        return self.level

    def getRxLevel(self) -> int:
        _thread_check()
        return 0


class AudioMediaPlayer(AudioMedia):
    def createPlayer(self, path: str, options: int = 0) -> None:
        _thread_check()
        self.path, self.options = path, options


class AudioMediaRecorder(AudioMedia):
    def createRecorder(self, path: str, *args: Any) -> None:
        _thread_check()
        self.path = path


class _OpaqueDevIndex:
    """Real pjsua2 exposes AudioDevInfo.id as a SwigPyObject, not an int."""


class _AudDevManager:
    # Tests fill this to simulate sound hardware: list of (name, inputCount, outputCount)
    devices: list[tuple[str, int, int]] = []

    def __init__(self) -> None:
        self.null = False
        self.capture = AudioMedia()
        self.playback = AudioMedia()
        self.capture_dev: int | None = None
        self.playback_dev: int | None = None

    def setNullDev(self) -> None:
        self.null = True

    def getDevCount(self) -> int:
        return len(self.devices)

    def enumDev2(self) -> list[Any]:
        return [SimpleNamespace(id=_OpaqueDevIndex(), name=n, inputCount=i, outputCount=o, driver="fake")
                for n, i, o in self.devices]  # fmt: skip

    def getCaptureDevMedia(self) -> AudioMedia:
        return self.capture

    def getPlaybackDevMedia(self) -> AudioMedia:
        return self.playback

    def setCaptureDev(self, idx: int) -> None:
        if not isinstance(idx, int):  # like SWIG: "argument 2 of type 'int'"
            raise TypeError("in method 'AudDevManager_setCaptureDev', argument 2 of type 'int'")
        self.capture_dev = idx

    def setPlaybackDev(self, idx: int) -> None:
        if not isinstance(idx, int):
            raise TypeError("in method 'AudDevManager_setPlaybackDev', argument 2 of type 'int'")
        self.playback_dev = idx


# ── Endpoint ────────────────────────────────────────────────────────


class Endpoint:
    _inst: Endpoint | None = None

    def __init__(self) -> None:
        Endpoint._inst = self
        self._owner: threading.Thread | None = None
        self._events: deque[Any] = deque()
        self._adm = _AudDevManager()
        self.config: EpConfig | None = None
        self.transports: list[tuple[int, TransportConfig]] = []
        self.codec_priorities: dict[str, int] = {}
        self.started = False
        self.destroyed = False

    @classmethod
    def instance(cls) -> Endpoint:
        assert cls._inst is not None
        return cls._inst

    def libCreate(self) -> None:
        self._owner = threading.current_thread()

    def libInit(self, cfg: EpConfig) -> None:
        _thread_check()
        if cfg.uaConfig.maxCalls > 32:
            raise Error(70014, "pjsua_init", "Too many objects of the specified type (PJ_ETOOMANY)")
        self.config = cfg

    def transportCreate(self, kind: int, cfg: TransportConfig) -> int:
        _thread_check()
        if cfg.port and any(c.port == cfg.port and k == kind for k, c in self.transports):
            raise Error(120098, "transportCreate", "Address already in use (EADDRINUSE)")
        self.transports.append((kind, cfg))
        return len(self.transports) - 1

    def codecEnum2(self) -> list[Any]:
        names = ["PCMU/8000/1", "PCMA/8000/1", "G722/16000/1", "opus/48000/2", "speex/8000/1"]
        return [SimpleNamespace(codecId=n, priority=128) for n in names]

    def codecSetPriority(self, codec: str, prio: int) -> None:
        _thread_check()
        self.codec_priorities[codec] = prio

    def audDevManager(self) -> _AudDevManager:
        return self._adm

    def libStart(self) -> None:
        _thread_check()
        self.started = True

    def libVersion(self) -> Any:
        return SimpleNamespace(full="2.15.1-fake")

    def libHandleEvents(self, msec: int) -> int:
        _thread_check()
        count = 0
        while self._events:
            fn = self._events.popleft()
            fn()
            count += 1
        if not count:
            threading.Event().wait(min(msec, 5) / 1000)
        return count

    def hangupAllCalls(self) -> None:
        pass

    def libDestroy(self) -> None:
        _thread_check()
        self.destroyed = True
        Endpoint._inst = None

    def libRegisterThread(self, name: str) -> None:
        pass

    def post(self, fn: Any) -> None:
        self._events.append(fn)


# ── Account / Call ──────────────────────────────────────────────────


class Account:
    def __init__(self) -> None:
        self.cfg: AccountConfig | None = None
        self.registered = False

    def create(self, cfg: AccountConfig, make_default: bool = False) -> None:
        _thread_check()
        self.cfg = cfg
        if cfg.regConfig.registerOnAdd:
            self._schedule_reg(True)

    def _schedule_reg(self, renew: bool) -> None:
        def deliver() -> None:
            user = self.cfg.idUri.split(":")[1].split("@")[0] if self.cfg else ""
            if renew and user.startswith("fail"):
                self.onRegState(SimpleNamespace(code=403, reason="Forbidden", expiration=0))
            else:
                self.registered = renew
                exp = self.cfg.regConfig.timeoutSec if renew else 0
                self.onRegState(SimpleNamespace(code=200, reason="OK", expiration=exp))

        Endpoint.instance().post(deliver)

    def setRegistration(self, renew: bool) -> None:
        _thread_check()
        self._schedule_reg(renew)

    def shutdown(self) -> None:
        _thread_check()

    def onRegState(self, prm: Any) -> None:  # pragma: no cover - overridden
        pass

    def onIncomingCall(self, prm: Any) -> None:  # pragma: no cover - overridden
        pass


class Call:
    _next_id = 0

    def __init__(self, account: Account, call_id: int = PJSUA_INVALID_ID) -> None:
        _thread_check()
        self.account = account
        if call_id == PJSUA_INVALID_ID:
            call_id = Call._next_id % 4  # PJSIP reuses slot ids
            Call._next_id += 1
        self.id = call_id
        self.state = PJSIP_INV_STATE_NULL
        self.code = 0
        self.reason = ""
        self.remote = ""
        self.media_status = PJSUA_CALL_MEDIA_NONE
        self.audio = AudioMedia(level=100)
        self.sent: list[tuple[str, Any]] = []
        self.call_id_string = f"fake-{id(self):x}@test"
        self.sdp = SimpleNamespace(
            wholeSdp="v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=audio 4000 RTP/AVP 0\r\n"
        )

    def getInfo(self) -> Any:
        _thread_check()
        return SimpleNamespace(
            id=self.id, state=self.state, stateText=str(self.state), lastStatusCode=self.code,
            lastReason=self.reason, remoteUri=self.remote, localUri="sip:local@test",
            callIdString=self.call_id_string,
            media=[SimpleNamespace(type=PJMEDIA_TYPE_AUDIO, index=0, status=self.media_status)],
        )  # fmt: skip

    # RTP/RTCP counters a test can overwrite: (rx pkts, tx pkts, lost, jitter mean/max us, rtt mean us)
    stream_counters = (500, 500, 5, 2000, 6000, 40000)

    def getStreamInfo(self, med_idx: int) -> Any:
        _thread_check()
        return SimpleNamespace(codecName="PCMU", codecClockRate=8000)

    def getStreamStat(self, med_idx: int) -> Any:
        _thread_check()
        if self.state == PJSIP_INV_STATE_DISCONNECTED:
            raise Error(70016, "getStreamStat", "Invalid operation (PJ_EINVALIDOP)")
        rx, tx, lost, j_mean, j_max, rtt = self.stream_counters
        return SimpleNamespace(rtcp=SimpleNamespace(
            rxStat=SimpleNamespace(pkt=rx, loss=lost, jitterUsec=SimpleNamespace(mean=j_mean, max=j_max)),
            txStat=SimpleNamespace(pkt=tx),
            rttUsec=SimpleNamespace(mean=rtt, n=1 if rtt else 0),
        ))  # fmt: skip

    def _set(self, state: int, code: int = 0, reason: str = "") -> None:
        self.state, self.code, self.reason = state, code or self.code, reason or self.reason
        self.onCallState(SimpleNamespace())

    def makeCall(self, dest: str, prm: CallOpParam) -> None:
        _thread_check()
        if " " in dest or not dest.startswith(("sip:", "sips:", "tel:")):
            raise Error(171039, "makeCall", "Invalid URI (PJSIP_EINVALIDURI)")
        self.remote = dest
        self.sent.append(("INVITE", prm))
        prm_sdp = SimpleNamespace(sdp=self.sdp, remSdp=None)
        self.onCallSdpCreated(prm_sdp)
        self._set(PJSIP_INV_STATE_CALLING)
        user = dest.split(":", 1)[1].split("@")[0]
        ep = Endpoint.instance()
        if user.startswith("486"):
            ep.post(lambda: self._set(PJSIP_INV_STATE_DISCONNECTED, 486, "Busy Here"))
            return
        ep.post(lambda: self._set(PJSIP_INV_STATE_EARLY, 180, "Ringing"))
        ep.post(self._answer_remote)

    def _answer_remote(self) -> None:
        if self.state == PJSIP_INV_STATE_DISCONNECTED:
            return
        self.media_status = PJSUA_CALL_MEDIA_ACTIVE
        self._set(PJSIP_INV_STATE_CONFIRMED, 200, "OK")
        self.onCallMediaState(SimpleNamespace())

    def answer(self, prm: CallOpParam) -> None:
        _thread_check()
        self.sent.append(("ANSWER", prm))
        if prm.statusCode >= 200:
            Endpoint.instance().post(self._answer_remote)
        else:
            self._set(PJSIP_INV_STATE_EARLY, prm.statusCode)

    def hangup(self, prm: CallOpParam) -> None:
        _thread_check()
        self.sent.append(("HANGUP", prm))
        code = 200 if self.state == PJSIP_INV_STATE_CONFIRMED else (prm.statusCode or 487)
        Endpoint.instance().post(lambda: self._set(PJSIP_INV_STATE_DISCONNECTED, code, "Normal"))

    def setHold(self, prm: CallOpParam) -> None:
        _thread_check()
        self.sent.append(("HOLD", prm))

    def reinvite(self, prm: CallOpParam) -> None:
        _thread_check()
        self.sent.append(("REINVITE", prm))

    def xfer(self, dest: str, prm: CallOpParam) -> None:
        _thread_check()
        self.sent.append(("REFER", prm))

    def xferReplaces(self, other: Call, prm: CallOpParam) -> None:
        _thread_check()
        self.sent.append(("REFER", prm))

    def sendDtmf(self, prm: CallSendDtmfParam) -> None:
        _thread_check()
        if self.account.cfg and "nodtmf" in self.remote:
            raise Error(171141, "sendDtmf", "telephone-event not negotiated")
        self.sent.append(("DTMF", prm))

    def dialDtmf(self, digits: str) -> None:
        _thread_check()
        self.sent.append(("DTMF", digits))

    def sendRequest(self, prm: CallSendRequestParam) -> None:
        _thread_check()
        self.sent.append((prm.method, prm))

    def getAudioMedia(self, idx: int) -> AudioMedia:
        _thread_check()
        return self.audio

    # callbacks (overridden by PhoneSimul)
    def onCallState(self, prm: Any) -> None:  # pragma: no cover
        pass

    def onCallMediaState(self, prm: Any) -> None:  # pragma: no cover
        pass

    def onCallSdpCreated(self, prm: Any) -> None:  # pragma: no cover
        pass

    def onDtmfDigit(self, prm: Any) -> None:  # pragma: no cover
        pass


class ToneDigit:
    def __init__(self) -> None:
        self.digit = ""
        self.on_msec = self.off_msec = self.volume = 0


class ToneDigitVector(list):
    pass


class ToneGenerator(AudioMedia):
    def createToneGenerator(self, *args: Any) -> None:
        _thread_check()

    def playDigits(self, digits: Any, loop: bool = False) -> None:
        _thread_check()
        self.digits = [d.digit for d in digits]
