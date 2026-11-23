# Send confirmation

`sent-swoosh.wav` is an original, synthesized three-second paper-plane swoosh:
a soft intake, sustained airy acceleration and a playful three-note landing,
48 kHz, 16-bit mono PCM. It contains no sampled Apple or other third-party audio.
It is distributed under the repository's source-code license. Reproduce it with
`python3 scripts/dev/generate-send-swoosh.py`.

The signal is band-limited and normalized to at most -6 dBFS peak, with smooth
endpoints and an audible tail rather than silence padding. This limits digital
peaks; perceived loudness and comfort still need an actual-speaker check.

The button service queues this cue only after the peer returns a valid durable-
inbox acceptance ACK, local acceptance recording succeeds, and local outbox
completion succeeds, for both guided and hold/release modes. It means **the peer
committed the message to its durable playable inbox**, not that the message was
played or listened to. Actual playback generates a separate durable played
receipt. The old immediate hold/release beep at outbox enqueue is not used.

The main button loop plays the cue when idle, using the caregiver's current
speaker volume. The sender worker never waits for the sound. A new button press
stops this cue and passes through normal press debounce without requiring a
second press. The player is stopped/reaped before the next audio operation; a
five-second watchdog bounds a stuck player. This cue does not interrupt
recording, prompts or incoming playback. Cues older than 30 seconds are
discarded to avoid confusion with a newer recording. Pending cues are transient
and are not replayed after restart. A missing asset, interrupted cue or playback
failure never retries the already accepted P2P message.

Before release, check volume and perceived meaning on the actual speaker, both
recording modes, failed/offline sends, and sends completing during playback.
Verify actual peer playback and its listened receipt separately from the
accepted-inbox cue.

## Candidate audition (after explicit test-box deployment approval)

1. Verify the exact candidate file hashes and an idle box, with no recording,
   prompt or incoming playback active. Keep the existing release unchanged until
   that separate approval; a Mac preview is not a box-speaker pass.
2. Start a bounded room capture with three quiet baseline seconds. Send one
   synthetic test message to the authorized paired test box using the normal
   flow. Confirm the peer's durable inbox acceptance without sharing identifiers.
3. Let the success swoosh finish: it should sound like one smooth, roughly
   three-second flight, with no harsh peak or repeated notification.
4. Repeat one authorized test send. During its swoosh, press the button once
   deliberately. The cue should stop promptly and that same press should begin
   the normal configured interaction; check that audio does not overlap and
   delivery was not delayed or duplicated. Finish/cancel the resulting test
   interaction normally, preserving queued messages.
5. On the peer, record actual playback and the separate played receipt. Stop
   capture and retain only sanitized measurements, then delete room audio.
