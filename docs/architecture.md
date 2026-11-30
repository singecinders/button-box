# Architecture

Button Box is a voice-only, fixed two-box system. Two Raspberry Pis form one
explicit pair and exchange Ogg Opus voice messages and played receipts over
Tailscale. There is one fixed peer, no contact or group routing, no card-based
routing, and no video or external messaging service. `BOX-n` is an inventory
label, never a messaging identity.

## Service topology

`messagebox.target` groups the enabled normal-runtime components. Individual
components are enabled into that target; `messageboxctl` exposes only `button`,
`peer`, and `dashboard` as selectable services.

| Unit | Role |
| --- | --- |
| `messagebox-button.service` | Own GPIO, recording, playback, the durable voice/receipt senders, and local send/listened cues |
| `messagebox-peer.service` | Receive authenticated messages and played receipts on TCP 8765, bound only to the configured local Tailscale address |
| `messagebox-dash.service` | Serve the household dashboard on the current `wlan0` IPv4 address and, only when private support Serve is configured, on loopback |
| `messagebox-peer-firewall.service` | Install the dedicated nftables chain before the peer receiver can start |
| `messagebox-audio-detect.service` | Resolve the configured ALSA card names into `/run/messagebox-audio/audio.env` before button/dashboard audio use |

The peer service requires the firewall service. The nftables chain accepts TCP
8765 and 8766 only on `tailscale0` and drops those ports on other interfaces;
it does not replace tailnet ACLs. The pairing offer server also binds only to a
literal Tailscale address. The dashboard is a different trust boundary on port
80: it is not a proxy to either peer port.

Optional hotspot setup, after manually running `scripts/install/comitup.sh`, uses
these additional units. Canonical provisioning does not install Comitup:

| Unit | Role |
| --- | --- |
| `comitup.service` / `comitup-web.service` | Manage Wi-Fi and serve the protected hotspot portal through NetworkManager |
| `messagebox-onboarding-home.service` | Serve the same portal after household Wi-Fi is available |
| `messagebox-peer-pairing.service` | Own pairing state and the private Unix-socket RPC used by the unprivileged setup portal |
| `messagebox-onboarding-voice.path` / `messagebox-onboarding-voice-gate.service` | Validate a fixed mode-0600 voice request and the current pair before activating hardware |
| `messagebox-onboarding-voice.target` | Run the scoped peer receiver and guided setup button, with the peer firewall required by the receiver |
| `messagebox-onboarding-button.service` | Provide the receive/play/reply proof without starting the normal button service |
| `messagebox-onboarding-complete.path` / `.service` | Validate a content-free completion request and perform the root-only runtime handoff |
| `messagebox-mode-generator` / `messagebox-mode-reconcile.path` / `.service` | Select and reconcile exactly one boot mode from the root-owned setup marker |
| `messagebox-wifi-reset.service` | Check the physical Wi-Fi reset gesture at boot |
| `messagebox-wifi-change.path` / `.service` | Accept a narrow private request and apply a transactional root-only Wi-Fi change |

Both setup portals use one Gunicorn `gthread` process with four request threads
and at most 64 accepted connections. Wi-Fi and pairing operations are bounded;
state writes retain their file locks and atomic replacement. The portals are
private hotspot/LAN interfaces, not public Internet endpoints.

## Pairing identity and network authorization

A pairing generation in `/var/lib/messagebox/state/peer.json` contains a random
`pair_id`, distinct random local/peer device IDs, stable Tailscale node IDs and
literal tailnet addresses, a display label, timestamps, and one shared random
256-bit secret. The file is locked and atomically replaced with mode 0600.
Configuration changes use the expected current pair ID so a concurrent unpair
cannot be overwritten.

Browser offer/join works as follows:

1. Both boxes resolve their own Tailscale node identity. The offering box
   creates a five-minute, one-time phrase containing the offer code, proposed
   pair ID, node/address and expiry, but not the long-term pair secret.
2. The joining box validates the phrase and confirms the remote stable node ID
   with Tailscale. It connects to TCP 8766 at the literal offering address and
   joins from its own literal Tailscale address.
3. The offering worker checks the one-time code, source address and Tailscale
   node identity, then issues the shared pair secret. A second join/confirm
   exchange activates the same generation on both boxes. Pairing rejects a
   third party, self-pairing and an already configured different generation.
4. The browser sees sanitized status and the deliberately displayed one-time
   phrase. It never receives the long-term secret, raw message identifiers or
   private event output. Treat the phrase itself as sensitive because it also
   contains private node/address information.

The normal peer API uses protocol version 1 and plain HTTP inside Tailscale's
WireGuard encryption; there is no second TLS stack or certificate authority.
Every request requires the shared Bearer secret, the exact configured remote
literal address, and an envelope whose pair ID, origin device and recipient
device match the current generation. Pairing-time stable-node verification does
not replace these runtime checks. Errors are small sanitized codes, not raw
network or subprocess output.

Endpoints are:

- `POST /v1/messages`: a four-byte big-endian metadata length, bounded JSON
  metadata, and Ogg Opus bytes. Metadata is at most 16 KiB, audio at most
  2 MiB and 120 seconds, and the SHA-256, size, container, stream and duration
  are checked. The content type is
  `application/vnd.messagebox.message+octet-stream`.
- `POST /v1/receipts/played`: a bounded JSON played receipt for an original
  message in the same generation.
- `GET /v1/health`: the same authentication, returning only protocol/pair
  health rather than node addresses, secrets or audio metadata.

Only mono 48 kHz Ogg Opus crosses the messaging boundary. The receiver uses
file-only ffmpeg protocols and bounded ffprobe/ffmpeg operations, then publishes
mono 48 kHz 16-bit WAV locally. It does not follow playlists or fetch network
media.

Tailscale supplies routing and encryption, not the application protocol. Its
coordination service exchanges connection metadata. Packets may travel directly
or through end-to-end-encrypted DERP/peer-relay fallback; a relay is an accepted
path when authenticated messaging and the voice proof work. Operators must
report what Tailscale actually reports and never relabel relayed delivery as
direct. No third-party application queue or backfill service exists.

## Durable messages, ACKs and crash recovery

### Voice outbox

A local version-2 outbox job binds its WAV digest and message ID to the current
`pair_id`, local origin, sole peer recipient, optional `reply_to`, and flow.
Standalone and guided-reply jobs use the same model. There is no fallback to a
default, recent sender, contact, hostname or another pair.

Jobs progress through `approving`, `pending`, `sending`, and either `failed` or
completion. Only an approved job becomes pending. Startup removes incomplete
temporary jobs, moves an unapproved `approving` job to `failed`, and returns a
`sending` job to `pending`. Retrying the same message ID after a crash or lost
ACK is safe because the receiver deduplicates it. A generation mismatch or
permanent rejection fails closed; it never reroutes the job. Transient network,
timeout and local availability failures retain the job for retry.

### Inbox and message ACK

The deduplication key is `(pair_id, origin_device, message_id)`; peer-supplied
IDs are hashed before use in local filenames. An identical duplicate returns the
original success response without adding another queue item. Reusing that key
with different metadata or audio is rejected. Per-message locks and a queue
admission lock serialize duplicates, capacity accounting and publication.

Inbox records progress through `receiving`, `committed`, `published`, or a
durable `rejected` state. The receiver stages and validates media, reserves
capacity, publishes the sidecar before the WAV, fsyncs files and directories,
and persists the `published` deduplication record before returning HTTP 200
`status: "accepted"`. A `committed` record after a crash still needs durable
media publication. Played-history archiving finalizes an interrupted record
before it can move or prune that media. The `published` tombstone survives
media pruning for the life of the generation, so a later duplicate can still be
acknowledged without recreating audio.

The sender validates the exact ACK body before recording acceptance, completing
the local outbox job and queuing the send cue. Thus the cue means **the peer
committed the message to its durable playable inbox**. It does not mean anyone
listened. Cue notices are transient, expire after 30 seconds, and are not
replayed after restart. A missing cue asset, interrupted cue or playback failure
never causes the accepted message to be sent again.

Authentication and validation failures are permanent. Local disk, decode
timeout, capacity and availability failures are retryable; no ACK is sent for a
partial or non-durable write. A lost ACK can therefore cause a network retry,
but not a second playable inbox item.

### Played receipts

Successful playback enqueues a separate pair-bound played-receipt job before
played media is archived. Receipt jobs have their own durable
`pending`/`sending`/`failed`/`sent` states and startup recovery. The original
sender correlates the receipt with a previously persisted sent-message record,
commits it idempotently, and only then ACKs it. Correlation is written before
the voice request, so a fast receipt cannot outrun local tracking.

Receipt arrival creates a durable local listened announcement. Announcement
claim/recovery is at least once: a power cut after sound output but before local
completion can repeat an announcement. Exactly-once audible output is not
claimed. Played receipts are independent of the initial durable-inbox ACK.

## Queue, history and replay identity

Incoming WAVs move through the playable queue, `.inflight`, `.hold`, `.trash`
and `.played`. The sidecar retains `protocol: "p2p-v1"`, pair/origin/recipient,
message ID, optional reply relationship and timestamps. Dashboard queue actions
use process-local opaque handles; filenames and internal message IDs do not
cross the browser boundary.

Played history retains up to 20 metadata records for 14 days, with playable
media bounded to the newest 10 files and 128 MiB. A record can remain visible
after its media is pruned. Requeue uses a fresh queue-order/replay filename but
keeps the original history and P2P message identity. The replay marker is
committed before the WAV move, and one cross-process lock coordinates replay,
player recovery, inbox finalization, hold/trash moves and pruning. Concurrent
or interrupted requeues cannot publish duplicate playable copies. A replay
remains correlated with its original message; it is not a new outbound route or
a reason to choose any other peer.

## Onboarding and boot-mode handoff

The root-owned `/etc/messagebox-onboarding/enabled` marker is the sole
persistent mode authority. At manager start and daemon reload, the generator
accepts only a root-owned regular mode-0600 file containing exactly `enabled`
and a newline. It creates one ephemeral `multi-user.target` dependency for
Comitup in setup mode or `messagebox.target` when the marker is absent. Unsafe
markers select neither mode; neither entrypoint has a persistent legacy boot
link.

Pairing persists the proof state before its fixed voice request. The root voice
gate checks the request, current peer and generation-matched proof before
starting only the scoped voice target. The normal target and dashboard remain
out of that setup flow. The proof is complete only after this box received and
played a message from the current peer and the peer acknowledged this box's
reply. Both boxes perform the proof to demonstrate both directions.

Completion and Wi-Fi reset share a transition lock and prequeue reconciliation.
The completion gate holds a shared peer-configuration read lock through final
startup, rechecks the current pair/proof, enables button, peer and dashboard,
stops the scoped voice target, atomically removes the setup marker, reloads
systemd, stops Comitup, restarts Avahi, and starts the runtime target. Failure
after marker removal restores setup mode and requests Comitup again. Reset does
not silently choose a new peer or rewrite runtime routing.

## Dashboard, settings and Wi-Fi

Setup and runtime share the same HTML, CSS and JavaScript with Home, Setup,
Settings, Activity and Advanced routes. Caregiver settings live in
`/var/lib/messagebox-settings/settings.json`; reads/writes are validated,
revision checked, locked and atomic, with a last-good snapshot. The button loop
takes a settings snapshot at a confirmed interaction boundary.

The dashboard deliberately has **no login or physical confirmation**. Anyone
on household Wi-Fi, the protected setup hotspot, or an authorized configured
private tailnet origin can change settings, manage the peer, and play queued
audio. Runtime binds to the current `wlan0` IPv4 address, plus loopback only
when `MSGBOX_TAILSCALE_HOST` configures one exact MagicDNS origin for private
Tailscale Serve. Serve requires HTTPS same-origin mutations; Funnel and
Tailscale SSH are not enabled. Do not forward port 80, publish the dashboard,
or expose peer ports to support computers.

A Wi-Fi change crosses a mode-0600 request watched by the root path unit. The
worker retains the old NetworkManager profile while proving association,
address, route, DNS and HTTPS on the candidate. Only a proven candidate replaces
the old profile. Failure restores and rechecks the old profile; if that fails,
the protected setup hotspot returns. The password goes to `nmcli --ask` over
stdin, never a process argument, response, status document or routine log.

## Sandboxes and private data

The peer receiver, pairing worker, setup portals and root gates use systemd
restrictions including `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`,
limited address families and explicit writable paths. The peer/pairing workers
also use private devices and temporary directories. The firewall has only
`CAP_NET_ADMIN` and a read-only rules file. These controls are unit-specific;
do not assume every runtime unit has an identical sandbox.

The root voice and completion gates mount `/var/lib/messagebox` read-only.
They validate fixed requests and current-generation proof before making only
their listed setup/systemd changes. They do not write pair credentials, media,
outboxes or events through that read-only view.

Pair configuration, one-time phrases, peer/node/device/message identifiers,
Tailscale addresses, events, queue media and audio stay out of public status and
routine logs. Public browser operations use labels, content-free progress and
opaque handles. Support diagnostics require separate redaction; a no-login
household dashboard is not an authorization mechanism for the peer API.

For the one-way legacy cutover and its state-preservation boundaries, see
[Manifest-bounded updates](bounded-updates.md#one-way-legacy-cutover).
