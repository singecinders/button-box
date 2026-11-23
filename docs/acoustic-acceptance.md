# Acknowledgement acoustic acceptance

Current P2P cues have different meanings:

- The **press acknowledgement** is 880 Hz, 400 ms at +12 dB. It acknowledges
  physical button intent, not recording, delivery or playback.
- The **recording-ready** cue is 1320 Hz, 240 ms at +8 dB and indicates that
  capture is about to start.
- The three-second **send swoosh** is queued only after the exact peer ACK proves
  durable publication in the peer's playable inbox and its deduplication record.
  It does **not** mean anyone listened.
- Actual playback creates a separate durable played-receipt job. A listened
  announcement follows receipt processing and is at least once after a crash;
  exactly-once audible output is not claimed.

A missing, interrupted, stale or failed send swoosh never makes an accepted
message eligible for resend. Conversely, hearing a swoosh without matching
delivery evidence is not a P2P delivery pass. Keep acoustic, durable-inbox ACK
and played-receipt observations separate in the acceptance run.

Generated press/ready assets are refreshed at startup so an update cannot
silently retain an older cue. Caregiver volume and arrival-signal settings still
apply as designed.

## Bounded room capture

Software playback success is not acoustic acceptance. For each named box, record
a bounded local **16-bit mono PCM WAV** from the agreed room microphone: three
quiet seconds, exactly one physical action or cue, then two quiet seconds. Keep
the recording under 60 seconds. Do not record unrelated conversation or upload
room audio. Do not run another audio test while either qualification box is
recording or playing.

For a send-cue check, use non-sensitive qualification audio and begin the room
capture only after message recording has finished. Capture the local swoosh and
independently record the sanitized durable-ACK outcome; do not include message
or pair identifiers in the acoustic evidence.

Run the deterministic checks on the appropriate captures:

```sh
python3 scripts/dev/check-acoustic-cue.py press-capture.wav --frequency 880 --minimum .32 --maximum .48
python3 scripts/dev/check-acoustic-cue.py ready-capture.wav --frequency 1320 --minimum .18 --maximum .30
```

The check requires one sustained cue with the expected frequency and duration,
at least 10 dB above the baseline, and under 1% clipped samples. It rejects
duplicate cues, silence, wrong pitch, short blips and a contaminated baseline.
This is a controlled-test threshold, not a calibrated loudness measurement or
proof that a similar sound from elsewhere came from this box. The send swoosh is
a shaped multi-second asset rather than either sine cue; verify its checked-in
asset with `test_send_swoosh_asset.py` and assess its actual speaker output by a
bounded listening check instead of running either tone command against it.

Correlate the physical action and a sanitized device-event timestamp;
independently listen for comfort and clarity on the actual speaker. Check press
to start, stop and approve recording separately from recording-ready and
successful-send feedback. Verify that a deliberate new press interrupts the send
swoosh without being swallowed and does not produce another outbound message.
Test actual playback and the later listened announcement separately from the
initial send swoosh.

Retain only sanitized measurements, microphone/placement, revision and action
time in the run record. Stop the microphone and delete the temporary room WAV
after measurement. No physical or acoustic pass may be inferred from synthetic
unit tests; if capture, the real peer ACK or actual playback is unavailable, mark
that evidence layer untested rather than passing the case.
