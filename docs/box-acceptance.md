# Button Box acceptance matrix

This is the canonical definition of the checks required before a fixed two-box
P2P unit or qualification pair is accepted. Record each run with [the per-unit
template](box-acceptance-run-template.md). Never include pair/device/message or
Tailscale node identifiers, addresses, pairing phrases, credentials, Wi-Fi
details, chat content, recordings or raw private logs in a public run.

## Evidence and completion

- `TEST`: deterministic synthetic test; `UI`, `API` and `LOG`: observed on the
  named live revision; `PHYSICAL`: a person operated the identified hardware and
  network; `ACOUSTIC`: a bounded measurement or listening check.
- `Passed` applies only when **every** listed evidence layer passed on the exact
  candidate. `Passed (TEST)` never proves physical behavior. Use `Failed`,
  `Blocked`, `Not run` or `Inconclusive` honestly.
- Every row under **Matrix** is active and required. `Not fitted` is not
  applicable to any current case, including every P2P, pairing, Tailscale and
  migration case. There is no legacy NFC optional-hardware exception.
- Run repository checks with `make check`. Run the guided device checks with
  `sudo -u messagebox -H /opt/messagebox/dev/hardware-test.sh`; that helper does
  not send a message or prove peer health, firewall/ACL behavior or delivery.
- Use the same identified unit and deployed/tested code and configuration
  revisions throughout. Destructive power-loss, migration and rollback cases may
  use an identified disposable qualification pair at those same revisions;
  reference its sanitized evidence instead of experimenting on the only working
  household copy.
- Preserve sanitized timestamps and defect/PR links for failures. Validate a
  JSON run before delivery with
  `python3 scripts/dev/validate_acceptance_run.py RUN.json --expected-matrix-revision MATRIX_COMMIT`.
  The validator reads only the active Matrix section and rejects missing,
  non-passing, duplicate, unknown, insufficient-evidence and stale-revision
  records.

## Matrix

| ID | Required evidence | Expected result |
|---|---|---|
| BB-BUILD-01 | PHYSICAL | The recorded unit identity and final parts match the assembled box. The enclosure closes, components stay retained, cables have clearance and strain relief, and the specified power supply is used. No retired reader or card is required. |
| BB-HOME-01 | TEST+UI+API | Home truthfully distinguishes Wi-Fi, unpaired/paired/reachable/degraded peer health and setup/runtime attention. Paired alone is not reachable or completed voice proof. |
| BB-HOME-02 | UI+LOG+ACOUSTIC | Ring control records one idempotent request and produces the selected signal when idle. The browser reports requested, not proof of acoustic playback. |
| BB-SETUP-01 | UI | Current Wi-Fi, fixed-peer pairing and voice-proof tasks render, resume and navigate correctly; no retired setup task appears. |
| BB-SETUP-02 | UI | Setup-only hashes follow the authoritative mode and peer state. Runtime peer management remains available, while stale voice/completion views cannot resurrect setup or false readiness. |
| BB-NAV-01 | UI | Home, Setup, Settings, Activity and Advanced hashes show matching views, refetch appropriate state and preserve safe in-progress input/scroll behavior. |
| BB-WEB-001 | TEST+UI+PHYSICAL | Idle browser connections and a slow bounded operation do not freeze setup/runtime pages, static assets or state. On a real phone, Home, Wi-Fi, pairing and voice-proof navigation remain responsive on both hotspot and household Wi-Fi. |
| BB-WIFI-01 | TEST+UI | Initial scan/rescan normalizes safe access-point results, restores controls and exposes no credential or backend detail. |
| BB-WIFI-02 | TEST+UI+PHYSICAL | A failed candidate restores and rechecks the working profile or safely opens the protected setup hotspot; successful processing restarts dashboard, peer and firewall without changing the pair. |
| BB-WIFI-03 | UI | Copy setup URL copies the displayed URL and reports success/failure with a manual fallback. |
| BB-WIFI-04 | TEST+UI+API | Invalid Wi-Fi change input is rejected without disconnecting the box; a valid request never exposes its password in arguments, responses, status or logs. |
| BB-PEER-01 | TEST+UI+API+PHYSICAL | Two boxes complete authenticated offer/join/confirm with exact Tailscale identities, with offer and join roles exercised on both boxes. Self, third-party, wrong-source, wrong-code, conflicting-generation and malformed-phrase attempts fail closed without replacing a valid pair. |
| BB-PEER-02 | TEST+UI+API | The one-time phrase is visible only in the explicit offer response, copy works, and replacement/cancel/expiry clears it without exposing long-term credentials or private node details in routine state. Lost join/confirm responses resume the same exchange safely. |
| BB-PEER-03 | TEST+UI+API+PHYSICAL+LOG | Confirmed unpair clears the current generation and proof. Re-pairing creates independent identity/credentials and a new voice proof; old jobs, pairing requests, receipts and credentials never become valid for a later or replacement peer. |
| BB-VOICE-01 | TEST+UI+API+PHYSICAL+LOG | On both boxes, the scoped voice proof requires the exact current pair to receive, play and store a reply on the peer. Only a complete current-generation proof permits Finish setup and the button/peer/dashboard runtime handoff. |
| BB-VOICE-02 | TEST+UI+ACOUSTIC+PHYSICAL | Arrival ring/lamp behavior matches settings and quiet hours, including overnight and quiet-hours-end behavior; deliberate playback remains available. |
| BB-VOICE-03 | PHYSICAL | One deliberate press plays the intended queued P2P note once, with clean claim/release/recovery behavior. |
| BB-VOICE-04 | TEST+PHYSICAL+UI+LOG | In tap/review and hold/release modes, record, stop, listen back where offered, confirm and send reach only the fixed current peer. Cancellation and empty/unsent recordings do not send. |
| BB-VOICE-05 | TEST+PHYSICAL+LOG | Consecutive valid peer messages publish exactly once in accepted order while downloads and concurrent duplicates remain serialized; invalid media or capacity backpressure does not block later valid recovery. |
| BB-RQ-001 | TEST+UI+PHYSICAL | Requeue retained P2P voice audio after existing messages with its original history/P2P correlation and one replay per request. Active replays stay hidden from history until playback; restart, hold, trash, expiry, pruning and generation changes preserve identity and prevent duplicate publication or new outbound routing. |
| BB-P2P-01 | TEST+API+LOG | Protocol v1 accepts only the exact shared Bearer secret, literal Tailscale source, current pair and local/peer direction. Bounded metadata, digest, size, mono 48 kHz Ogg Opus and duration checks fail closed with sanitized errors; malformed, stale-generation and third-party requests never publish or reroute. |
| BB-P2P-02 | TEST+PHYSICAL+LOG | Durable inbox acceptance persists sidecar-before-WAV publication and the `published` deduplication record before the exact ACK. Identical/concurrent duplicates return that ACK with one playable item; conflicting content is rejected and duplicates remain acknowledged after media pruning. |
| BB-P2P-03 | TEST+PHYSICAL+LOG+ACOUSTIC | Offline/transient failure retains the approved outbox job and retries the same identity without a send cue. The swoosh follows only valid durable peer-inbox ACK, not listening; a missing, interrupted, stale or failed cue never resends an accepted message. |
| BB-P2P-04 | TEST+PHYSICAL+LOG+ACOUSTIC | Recorded successful playback durably enqueues a pair-bound played receipt before archiving. Receipt retry/correlation/ACK is idempotent and independent of message ACK; the resulting listened announcement is at least once after a crash, never claimed as exactly-once audio. |
| BB-P2P-05 | TEST+PHYSICAL+LOG | Controlled power loss/fault injection at approving/pending/sending, inbox committed/published/lost-ACK, playback claim/receipt/archive and local completion boundaries recovers without partial ACK, phantom media, duplicate playable publication or cross-generation routing. Cuts before durable playback/receipt commit are distinguished from durable committed work. |
| BB-P2P-06 | TEST+PHYSICAL+UI | Standalone jobs use only the fixed peer snapshot. Guided replies carry the original message ID only for the exact current pair/origin; wrong-generation or wrong-origin media is play-only and never rerouted. Early review approval approves once and skips the later prompt without swallowing a held stop press. |
| BB-TAILNET-01 | TEST+PHYSICAL+LOG | Both exact nodes are enrolled with the intended key-expiry policy and narrow client settings. Authenticated health and a fresh two-way voice exchange pass on an observed direct path and on an observed DERP/peer-relay path; each result records the actual path and never relabels relay as direct. |
| BB-TAILNET-02 | TEST+PHYSICAL+LOG | Directional ACLs grant TCP 8765 and temporary 8766 only between the exact two nodes. A third node and every support computer are denied both ports, support TCP 22/443 rules remain separate, and removing 8766 after pairing preserves messaging on 8765. |
| BB-TAILNET-03 | TEST+PHYSICAL+LOG | The nftables chain accepts peer ports only on `tailscale0` and refuses them from household LAN/other interfaces. The normal and scoped voice-proof receivers have a hard firewall dependency; Funnel, Tailscale SSH and router peer-port forwarding remain disabled. |
| BB-MIGRATE-01 | TEST+PHYSICAL+LOG | On a disposable cutover fixture, only valid current-generation P2P jobs, media/sidecars, events and onboarding/proof state survive the documented checks. Legacy, stale and ambiguous material enters new root-owned mode-0700 quarantine; retired units stay retired and no old account/chat/card/phone/hostname/inventory value becomes a peer. |
| BB-MIGRATE-02 | TEST+PHYSICAL+LOG | Bounded rollback after cutover restores only its recorded software/selector/managed-unit surface. It does not restore quarantine or retired services, undo migration or delete current P2P state; the restored P2P build reads that state and passes fresh pair/offline/two-way verification. Historical companion revocation remains a separate manual check. |
| BB-AUDIO-01 | ACOUSTIC+PHYSICAL | Press acknowledgement is audible at the intended listening position and meets the bounded frequency/duration/noise/clipping check. |
| BB-AUDIO-02 | UI+ACOUSTIC | Ringtone preview plays the selected sound and reports command failure honestly. |
| BB-AUDIO-03 | TEST+PHYSICAL+ACOUSTIC | Startup and recording-ready cues are audible, first words are captured, and a new press interrupts the three-second durable-ACK send cue without being swallowed or causing a resend. |
| BB-SET-01 | UI+API | Unchanged settings save succeeds without unintended changes. |
| BB-SET-02 | TEST+UI+API | Valid button/sound/quiet-hours changes persist and the original value restores; invalid input and stale revisions fail safely with last-good behavior. |
| BB-ACT-01 | TEST+UI+API | Content-free counters, timeline, pending outcomes, queue, hold, trash and recently played render accurately without raw pair/device/message identifiers. |
| BB-ACT-02 | TEST+UI+PHYSICAL | Hold/resume/trash move exactly one intended disposable message with complete WAV/sidecar transitions and no loss or overwrite on conflict. |
| BB-PERSIST-01 | UI+API | Browser reload preserves fixed-peer state, settings and the correct route without exposing stale proof or private identifiers. |
| BB-PERSIST-02 | TEST+API+LOG | Targeted service restart preserves pair, queue, outbox, receipt and settings state and returns healthy with firewall ordering intact. |
| BB-PERSIST-03 | PHYSICAL+API+LOG | Cold reboot restores the correct boot mode, audio-card resolution, firewall-before-receiver, pair/settings/queue/history state and ring behavior, then completes one fresh exchange in each direction. After mDNS cache expiry, another household-LAN device resolves the box's `.local` name and opens its dashboard. |
| BB-UPDATE-01 | TEST+PHYSICAL+API+LOG | Manifest-bounded P2P apply and rollback preserve valid current pair/configuration, jobs, media/sidecars, inbox/deduplication, receipts, onboarding/proof, permissions and exact prior boot selector/managed units in both setup and runtime modes. Release identity/hashes and post-change two-way health are verified. |
| BB-RECOVERY-01 | UI+API | API outage shows a clear sanitized error and clears it automatically after recovery without losing unsaved input or inventing peer state. |
| BB-RECOVERY-02 | TEST+PHYSICAL+LOG | Setup completion, Wi-Fi reset and boot-mode reconciliation accept only the fixed root-owned marker/request and retain the transition lock/read-only gates. Interrupted/failed handoff returns to a coherent setup or runtime mode with no retired component activated. |
| BB-RECOVERY-03 | TEST+PHYSICAL+LOG | Tailscale key expiry/revocation fails closed and is recoverable locally with the intended identity and ACLs. Replacing a node or address triggers deliberate policy review and re-pairing rather than retargeting an old generation. |
| BB-LAYOUT-01 | UI | Desktop controls, support identity and help link are visible, labeled and usable. |
| BB-LAYOUT-02 | UI | Narrow mobile layout scrolls and exposes every active control without retired controls. |

## Retired historical cases (non-active)

The IDs below are reserved permanently and **are not current requirements**. The
validator and frontend coverage use only the Matrix section above. Do not add
these IDs to a current run and do not reuse them for new meanings.

### External messaging, JID and multi-recipient routing

The historical WhatsApp account, JID/contact/default/multi-recipient and
recent-sender behavior is retired. These are historical descriptions only:

- `BB-NAV-02` — Advanced external-account management navigation.
- `BB-NAV-03` — Advanced external-recipient management navigation.
- `BB-WA-01` — External-account linked state and management.
- `BB-WA-02` — External-account pair/start/code/copy/cancel/expiry/retry flow.
- `BB-WA-03` — External-account unlink behavior.
- `BB-RECIP-01` through `BB-RECIP-11` — External-recipient selection,
  allow-listing, naming, default switching and deletion behavior.
- `BB-REPLY-01` — Recent-sender, explicit-default and card-based reply routing.
- `BB-RT-001` — Recent-sender routing during replay and card-priority overrides.
- `BB-RX-001` — Consecutive messages from multiple external senders through the
  retired polling/store path. Current fixed-peer ordering is `BB-VOICE-05`.
- `BB-ADV-01` — Legacy listener-profile CRUD and validation.

### NFC and card routing

PN532/NFC/card enrollment, reader health and card-priority routing are retired;
there is no current software support or physical NFC acceptance sequence:

- `BB-NFC-01` — Card-pairing browser states.
- `BB-NFC-02` — Mock tag debounce and fail-closed behavior.
- `BB-NFC-03` — Physical tag pairing/reassignment/persistence.
- `BB-NFC-04` — Card-priority routing over playback/recent replies.

### External video audio

- `BB-VIDEO-01` — WhatsApp ordinary-video soundtrack handling and circular-video
  limitations. Current P2P transport accepts voice-only Ogg Opus and has no video
  path.
