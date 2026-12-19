# IVR testing

PhoneSimul tests IVRs two ways: **by ear**, interactively, and **by script**, using audio-level detection instead of fixed sleeps.

## Listening live

- **GUI:** `phonesimul` (or `phonesimul --config my.yaml`). Choose your headset in the **Audio** tab, dial the IVR, and use the keypad (or your keyboard's digits) to send DTMF. **Play WAV** injects a recorded answer, and **Record** saves the call.
- **CLI:** `phonesimul call sip:8001@pbx.example.com --dtmf 1 --dtmf-delay 6 -d 30` plays the far end on the default sound device. Select devices by name with `media.capture_device` / `media.playback_device` (`phonesimul devices` lists them).

Scenarios and load tests run headless (null audio device) by default, so automated runs never take over your speakers. To listen while a scenario runs, add `--audio`: `phonesimul scenario scenarios/ivr_test.yaml --audio`.

## Waiting for prompts instead of sleeping

A fixed `wait: 5` breaks as soon as a prompt is re-recorded. Wait for the audio itself:

```yaml
- action: wait_for_audio        # the greeting has started
  timeout: 10
- action: wait_for_silence      # ...and finished
  min_duration: 1.0
  timeout: 30
- action: send_dtmf
  digits: "1"
```

Both steps poll the level of audio received from the far end (0-255) every 50 ms.

| Field | `wait_for_audio` | `wait_for_silence` | Tuning |
|---|---|---|---|
| `threshold` | 8 | 8 | The level that counts as sound. Raise it (15-30) on lines with comfort noise or hiss |
| `min_duration` | 0.2 s | 1.0 s | How long the condition must hold. For silence, make it longer than the pauses *inside* a prompt (0.8-1.5 s), or you will press keys mid-sentence |
| `timeout` | 10 s | 30 s | The step fails after this, unless `required: false` |

`required: false` turns a missed detection into a note instead of a failure. This is useful when a prompt is optional (e.g. "your call may be recorded").

## DTMF

| Method | How it is sent | Use when |
|---|---|---|
| `auto` (default) | RFC 2833 if the call negotiated `telephone-event`, otherwise SIP INFO | Almost always |
| `rfc2833` | RTP events. Fails if the peer did not negotiate `telephone-event` | You must test RFC 2833 specifically |
| `sip_info` | One SIP INFO per digit (`application/dtmf-relay`), carrying your `INFO` custom headers | Platforms that only accept INFO, or when you need headers on DTMF |
| `inband` | Audio tones mixed into the stream | Legacy IVRs that detect tones in audio |

Tips:

- `duration_ms` sets the tone length (default 160 ms, 40-5000).
- `interval` sends digits one at a time with a pause, which helps slow IVRs that drop digits sent back-to-back.
- Allowed digits are `0-9 * # A-D`.

To check what the IVR sends back, use `wait_for_dtmf` (step) or `dtmf_received` (assertion).

## Playing audio into the call

`play_audio` (scenario), `--play-audio` (CLI) and the GUI's **Play WAV** inject a file into what the far end hears. This lets you test speech recognition or answer a voice prompt.

Files are checked before the call so they fail early with a fix-it hint. Requirements:

- A RIFF/WAVE file
- **Mono**
- **16-bit PCM**, or 8-bit A-law / u-law
- 8, 16, 32, 44.1 or 48 kHz. Others are resampled, with a warning

Convert anything with ffmpeg:

```bash
ffmpeg -i input.mp3 -ac 1 -ar 8000 -acodec pcm_s16le prompt.wav
```

```yaml
- action: play_audio
  file: audio/say_billing.wav       # relative to the scenario file
  wait: true                        # block until it has played
```

## Recording

```yaml
- action: record_start
  file: "recordings/${RUN_ID}-menu.wav"   # templated; must end in .wav; folders are created
  both_directions: false                  # true = also record what we sent
- action: wait_for_silence
- action: record_stop
```

Recordings stop automatically when the call ends. `listen --record-dir DIR` records every incoming call.

## Checking what the IVR says

Waiting for audio tells you *that* a prompt played, not *which* prompt. Speech recognition reads the words, so a scenario can fail when the wrong prompt (or a re-recorded one with different wording) plays.

It runs **offline** with [Vosk](https://alphacephei.com/vosk/): the call audio never leaves the machine, and nothing is uploaded. Set it up once:

```bash
pip install "phonesimul[speech]"
phonesimul speech download-model     # about 50 MB, English, saved in ~/.phonesimul/models
phonesimul speech status             # confirms Vosk and the model are found
```

Use a model you already have by setting `speech.model_path` in the config, or the `PHONESIMUL_SPEECH_MODEL` environment variable.

```yaml
- action: record_start
  file: "recordings/menu-${RUN_ID}.wav"
  transcribe: true                  # the text is also saved as menu-<id>.txt
- action: wait_for_silence
  min_duration: 1.5
- action: record_stop               # transcription happens here (about 1 s per 10 s of audio)
- action: expect_speech
  phrase: "press 1 for sales"
  match: fuzzy                      # contains (default) | exact | fuzzy
  threshold: 0.8
```

- Both sides are normalised before comparing: case and punctuation are ignored and digits are spelled out, so `press 1` matches what the recogniser writes, `press one`.
- `contains` needs the phrase as whole words. `fuzzy` accepts the best-matching stretch of the transcript scoring at least `threshold` (0 to 1), which absorbs a misheard word.
- The `speech_contains` assertion checks every transcript of a call at the end of the run. The transcripts are also in the JSON report (`transcripts`).
- A missing Vosk or model fails the `record_start` step straight away, before the call has gone on for minutes.
- Recognition is tuned for clear, scripted prompts. Noisy lines, accents and unusual product names lower accuracy: prefer `fuzzy` and short, distinctive phrases.
- Transcripts of real customer IVR audio can be confidential. They are written next to your recordings, so keep that folder out of version control.
- The packaged `.exe` does not include Vosk. Use a pip install for speech checks.

`scenarios/test-pbx/ivr_speech.yaml` is a complete example against the local test PBX.

## Complete example

```yaml
name: "Billing menu"
vars: {HOST: pbx.example.com, IVR: "8001"}
tags: [ivr]
steps:
  - action: call
    target: "sip:${IVR}@${HOST}"
    headers: ["X-Test-Run: ${RUN_ID}"]
  - action: record_start
    file: "recordings/billing-${RUN_ID}.wav"
  - action: wait_for_audio
  - action: wait_for_silence
    min_duration: 1.2
  - action: send_dtmf          # main menu: 2 = billing
    digits: "2"
  - action: wait_for_audio
  - action: wait_for_silence
    min_duration: 1.2
  - action: send_dtmf          # account number, one digit at a time
    digits: "40021337#"
    interval: 0.25
  - action: wait_for_audio
    timeout: 15
  - action: record_stop
  - action: hangup
assertions:
  - type: call_connected
  - type: min_duration
    expected: 10
  - type: header_matches       # the IVR tags its answer with the queue it chose
    header: X-Queue
    pattern: "^billing"
    direction: recv
    method: INVITE
    status: 200
  - type: no_errors
```

## Rehearsing without an IVR

In demo mode the far end plays a 2 s "prompt" after answering and a 1.5 s prompt after each digit. Dialling `echo` also echoes your DTMF back, so the flow above can be rehearsed with `--demo` (use `--var HOST=demo.phonesimul --var IVR=echo`). Demo audio levels are synthetic: they exercise the logic of your scenario, not the IVR.
