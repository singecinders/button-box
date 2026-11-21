# Two-box P2P architecture

Button Box uses exactly one explicitly paired peer. Voice audio and played
receipts travel between the two Raspberry Pis over Tailscale; WhatsApp and any
other message service are outside the design.

## Decisions

These decisions were made during the P2P migration where the existing product
did not provide an answer:

1. **Tailscale is the private network, not the message protocol.** Its hosted
   coordination service and end-to-end-encrypted DERP/peer-relay fallback are
   accepted. No third party stores or processes application messages. Direct
   packet delivery is desirable but is not a delivery requirement.
2. **One fixed peer replaces contacts and groups.** Phone-number recipients,
   recent-sender/default routing, and NFC recipient selection are retired.
   Re-pairing is deliberate and creates a new pairing generation.
3. **Voice notes are the only P2P media.** The existing mono 48 kHz Ogg Opus
   encoding is the wire format and mono 48 kHz WAV remains the local playback
   boundary. WhatsApp-only incoming video support is not carried forward.
4. **The peer API is separate from the dashboard.** A small HTTP service binds
   only to the local Tailscale address. Tailscale supplies WireGuard encryption
   and stable node routing. An exact peer address check and a random 256-bit
   pair credential provide application-level authorization. Additional TLS and
   a second certificate authority are intentionally omitted.
5. **A shared credential is sufficient for one pair.** Both boxes hold the same
   random secret and authenticate every request with it. The source address and
   envelope identities must also match the configured peer. The secret is never
   exposed through the browser, logs, Activity, or public status.
6. **Push plus durable retry replaces polling.** The sender keeps each outbox
   job until the receiver acknowledges a durable playable-inbox commit. There
   is no central queue, latest-N polling window, or backfill service.
7. **Delivery and listening are different states.** The send-success cue means
   the peer durably accepted the message. A separate durable played receipt is
   sent only after successful playback.
8. **Legacy WhatsApp routes are never migrated implicitly.** Existing outbound
   work is quarantined before P2P starts. A JID, NFC UID, hostname, or `BOX-n`
   label never becomes a peer identity.
9. **Tailscale remote support remains separate.** Device-specific messaging ACLs
   do not grant messaging access to support computers. Existing Serve/OpenSSH
   support is optional and has independent authorization.
10. **Old release notes remain historical.** Current runtime, onboarding, and
    operator documentation describes only P2P messaging.

## Identities

A peer configuration contains a random `pair_id`, random local and peer device
IDs, stable Tailscale node IDs and literal Tailscale IP addresses, a display
label, timestamps, and the pair secret. `BOX-n` remains an inventory label and
is not an authentication input.

Every message carries the pair ID, origin device ID, intended recipient device
ID, and a random message ID. A receiver accepts only its current pair ID, its
configured peer as origin, and itself as recipient. The HTTP source address
must also be the configured literal Tailscale address.

Unpairing or replacing a peer changes the pair ID and secret. Data from an old
pairing generation must not be delivered to a new peer.

## Wire protocol

The protocol version is 1. Requests use a fixed maximum size, a request timeout,
and JSON responses with safe error codes. Raw network and subprocess output is
never returned to callers.

### Send a message

`POST /v1/messages` has content type
`application/vnd.messagebox.message+octet-stream`. Its body is:

- a four-byte unsigned big-endian metadata length;
- a UTF-8 JSON metadata object;
- the Ogg Opus bytes.

Metadata has exactly these fields:

| Field | Contract |
| --- | --- |
| `version` | Integer `1` |
| `pair_id` | 32 lowercase hexadecimal characters |
| `origin_device` | 32 lowercase hexadecimal characters |
| `recipient_device` | 32 lowercase hexadecimal characters |
| `message_id` | 32 lowercase hexadecimal characters |
| `reply_to` | `null` or another 32-character message ID |
| `created_at` | Finite nonnegative Unix seconds |
| `media_type` | Literal `ogg-opus` |
| `duration` | Finite, greater than zero, at most 120 seconds |
| `size` | Actual audio byte count, from 1 through 2 MiB |
| `sha256` | Lowercase SHA-256 digest of the audio bytes |

The metadata JSON is at most 16 KiB. The whole request is at most 2 MiB plus
the metadata framing. The receiver validates the metadata and digest, decodes
and duration-checks the audio with bounded subprocesses, fsyncs temporary
files, publishes the sidecar before the WAV, and persists its deduplication
record before acknowledging.

The deduplication key is `(pair_id, origin_device, message_id)`. An identical
duplicate returns the original success ACK without creating another message.
The same key with different metadata or audio is rejected. Peer-supplied IDs
are hashed before use in local filenames.

Inbox records move through `receiving`, `committed`, and `published`. Only a
`published` record is a generation-lifetime tombstone that can ACK after played
media has been pruned. A `committed` record still requires durable media
publication. Played-history archiving finalizes a crash-interrupted record
before it can move or prune the corresponding media. Validated WAV contents and
their parent directories are fsynced before the published record and ACK.

Ogg demuxing is forced with file-only ffmpeg protocols; playlist-driven network
access and alternate containers are rejected. Capacity reservation and final
publication are serialized across message IDs, and staged bytes count toward
the queue limit.

A successful response is HTTP 200 with `status: "accepted"`, the pair ID,
message ID, and audio digest. Authentication/validation failures are 4xx and
are permanent. A transient local failure is 5xx and may be retried with the
same message ID. No response is an ACK until durable queue publication and the
deduplication record both succeed.

### Send a played receipt

`POST /v1/receipts/played` uses a bounded JSON object with `version`, `pair_id`,
`origin_device`, `recipient_device`, `message_id`, and finite `played_at`.
`message_id` identifies the original voice message sent by the receipt's
recipient. The receipt is durably and idempotently committed before its ACK.

### Health

`GET /v1/health` requires the same peer authentication and returns only protocol
and pair-generation status. It exposes no address, secret, message ID, or audio
metadata.

## Crash and retry model

Outbound jobs persist `sending` before the request. Unlike the old ambiguous
WhatsApp command boundary, a P2P job left in `sending` at startup returns to
`pending`: retrying the same ID is safe because the receiver deduplicates after
a lost ACK. Both guided and hold/release recordings use this job model.

The receiver treats media rejection as permanent and local I/O, decode timeout,
or storage failure as retryable. It never acknowledges disk-full or partial
writes. Identical concurrent requests are serialized by a filesystem lock.

Played receipts have their own durable outbound jobs. They are retried while
the origin is offline and deduplicated on ingestion. Direction and local
played-receipt correlation are validated and persisted before the voice network
send, so even a receipt arriving before the voice ACK has a valid tracked
original. As with other audible announcements, a power cut after sound output
but before local completion can repeat an announcement; exactly-once audio
output is not claimed.

Deduplication records contain hashes and IDs, not audio. They are retained for
the life of a pairing generation. Starting a new generation creates a new
namespace; old requests are rejected rather than becoming valid again.

## Network security

- Enroll exactly the two boxes as device-specific Tailscale nodes.
- Allow only those nodes to reach each other's dedicated peer TCP port.
- Do not grant that port to support users, other tailnet members, or Funnel.
- Bind the application to the literal local Tailscale address and enforce the
  expected remote address again in the application.
- Keep peer configuration mode 0600 and writes locked, fsynced, and atomic.
- Require bounded request bodies, JSON shapes, timestamps, media sizes, and
  subprocess durations.
- Return sanitized error codes and redact network addresses, node identities,
  message IDs, credentials, and command output from routine service output.
- Disable key expiry only deliberately for unattended boxes, and document
  revocation and local recovery. Tailscale package updates remain attended.
- Test direct and relayed connections. Never report a direct connection when
  Tailscale reports a relay.
