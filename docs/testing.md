# Testing

Button Box verification has two separate layers:

1. **Host checks** exercise deterministic contracts with synthetic state,
   loopback HTTP and browser fixtures.
2. **Physical two-Pi verification** exercises the exact installed candidate on
   identified hardware and a controlled tailnet.

A host pass, rendered dashboard, active service or one-way send never proves
physical acceptance. The canonical case IDs and required evidence layers live in
[the acceptance matrix](box-acceptance.md); record results with the
[sanitized run template](box-acceptance-run-template.md).

## Host checks

- `make test` runs the Python and JavaScript suites. `uv` supplies Gunicorn
  23.0.0, matching the pinned device package; Bun runs the JavaScript tests.
- `make lint` runs Ruff, ShellCheck and Biome through `uvx` and `bunx`.
- `make check` runs syntax checks, lint and all tests.
- Tools and dependencies may download on first use. The tests themselves must
  remain independent of real credentials, tailnets and physical hardware. No
  repository-local virtual environment is required.

### Current test modules

| Area | Modules and contract coverage |
| --- | --- |
| Pairing and peer configuration | `test_peer_pairing.py`, `test_peer_config.py`, `test_peer_onboarding_state.py`, `test_peer_onboarding_api.py`: five-minute offer/join/confirm, lost pairing responses, exact Tailscale identity/source, self/third-party/malformed rejection, sanitized state, generation-checked persistence and unpair. |
| Wire protocol and receiver | `test_peer_protocol.py`, `test_peer_client.py`, `test_peer_service.py`, `test_peer_inbox.py`: bounded P2P v1 framing, Ogg Opus validation, exact secret/source/direction/generation, health, durable sidecar-before-WAV publication, capacity, concurrent/duplicate/conflicting delivery and crash recovery. |
| Outbox, ACK and played receipts | `test_peer_sender.py`, `test_peer_receipts.py`, `test_send_success.py`, `test_send_swoosh_asset.py`: same-identity offline retry, permanent versus transient failure, receipt correlation, durable played-receipt jobs, idempotency, durable-inbox-only send cue and no resend after cue failure. |
| Button and recording | `test_button_routing.py`, `test_guided_reply.py`, `test_button_settings_behavior.py`: fixed-peer standalone and exact guided replies, both recording modes, review approval, unapproved/sending recovery, playback claims, durable played receipts, GPIO intent, quiet hours and generated press cues. |
| Queue and history | `test_played_history.py`, `test_dashboard_queue_hold.py`, `test_messagebox_dashboard_guided.py`: FIFO queue, hold/trash/resume, replay identity, concurrent/interrupted publication, retention/pruning, opaque browser handles and content-free activity projections. |
| Dashboard and browser UI | `test_dashboard_peer.py`, `test_dashboard_settings.py`, `test_dashboard_control_coverage.py`, `test_setup_activity.py`, `test_identity.py`, `tests/onboarding-ui.test.js`, `tests/dashboard-ui.test.js`, `tests/clipboard.test.js`: authenticated peer mutations, reachable versus merely paired state, settings revisions, same-origin boundaries, inventory identity, navigation/polling, voice-proof controls, replay and accessibility. |
| Wi-Fi and onboarding | `test_comitup_adapter.py`, `test_onboarding_connectivity.py`, `test_onboarding_http.py`, `test_onboarding_initialize.py`, `test_onboarding_mode.py`, `test_peer_setup.py`, `test_peer_completion.py`, `test_wifi_change.py`, `test_wifi_reset.py`: safe scan/connect state, bounded portals, protected initialization, exact receive/play/reply proof, completion gates, setup/runtime reconciliation and transactional Wi-Fi recovery. |
| Audio and hardware configuration | `test_audio_config.py`, `test_hardware_test.py`, `test_settings.py`, `test_acoustic_cue.py`: ALSA card-name detection and boot overrides, hardware-helper environment, settings validation/last-good state and bounded synthetic acoustic measurements. These do not operate physical audio or GPIO. |
| Tailscale and firewalls | `test_tailnet.py`, `test_tailscale_provision.py`, `test_tailscale_dashboard_install.py`, `test_onboarding_firewall.py`: exact device identity/origin validation, attended enrollment/support setup and synthetic nftables checks. Peer-firewall dependencies are also covered by the completion/service contract tests. No real tailnet ACL or path is tested. |
| Release, migration and acceptance | `test_provision.py`, `test_release_manifest.py`, `test_mode_migration.py`, `test_bounded_update.py`, `test_p2p_migration.py`, `test_acceptance_run.py`: installation allowlists, selector migration, bounded apply/rollback ordering, selective one-way P2P migration/quarantine and strict active-case/evidence validation. |

Case IDs are permanent. Add a new ID for a new requirement; never renumber or
reuse a retired ID. Every confirmed product bug needs a new or updated active
matrix case and focused regression coverage, or a documented reason automation
is impossible plus a precise physical assertion.

## Physical test scenarios

Use two identified Raspberry Pi 4Bs with freshly imaged test cards for fresh-
install acceptance. Use a separate disposable qualification pair for fault
injection, migration and rollback. Keep private node/pair/device/message IDs,
phrases, addresses, Wi-Fi details, recordings and raw logs out of public
evidence. Record the exact deployed/tested code and configuration revisions and
which unit performed each check.

The following are **required procedures, not results claimed by this document**.
Map their outcomes to active IDs in [the matrix](box-acceptance.md).

### 1. Fresh setup, mutual pairing and rejection

- Provision both boxes, verify detected microphone/speaker devices, initialize
  protected Wi-Fi onboarding and enroll both exact nodes in the intended tailnet.
- Before pairing, allow only those nodes to reach each other on TCP 8765 and
  temporary TCP 8766. Confirm the local peer firewall precedes both normal and
  scoped voice-proof receivers.
- Complete Wi-Fi setup on each box. Create an offer on A and join/confirm on B;
  verify both dashboards activate the same pair only after confirmation. After
  deliberately unpairing both boxes, repeat with B offering to A so offer and
  join roles are both exercised.
- Exercise expired/cancelled/malformed phrases, lost join and confirm responses,
  self-pairing, a third box, wrong source and an already configured different
  generation. None may become ready, replace the current pair or expose secrets.
- Complete the receive → play → reply proof on both boxes in both recording
  modes. Include early review approval, cancellation/no approval, first-word
  capture, arrival/ready/send cues, quiet hours and a new press interrupting the
  send cue without being swallowed.
- Finish setup on both, remove 8766 from both directional ACLs, and complete a
  fresh exchange in each direction.

### 2. Offline retry, duplicate delivery and lost ACK

- With the peer offline, approve a recording. Confirm it remains pending, no
  success cue plays and no alternative destination is selected. Restore the
  peer and verify the same job/message identity is retried.
- Deliver an identical retry concurrently and sequentially. The receiver returns
  the original success only after durable playable-inbox publication and its
  deduplication record; exactly one playable item exists. Reusing that identity
  with different content is rejected.
- Drop the response after the receiver commits/publishes but before the sender
  records the ACK. Retry and confirm one inbox item, one exact ACK and one local
  completion. Do not infer success from a partial write or media staging.
- Remove, interrupt or fail the local send-cue asset/player after acceptance.
  The accepted job must not be sent again. The cue means durable peer-inbox ACK,
  not listened; observe the separate played receipt after actual playback.

### 3. Power loss and restart boundaries

Use controlled fault injection to reach each window rather than treating random
power cuts as coverage. Repeat applicable cases on both boxes:

- While an outbox job is unapproved/`approving`, approved/`pending`, `sending`,
  and immediately after a valid ACK but before local completion. Unapproved work
  fails closed; approved work resumes with the same identity without a duplicate.
- After inbox `committed` media staging, after sidecar/WAV publication, after the
  durable `published` deduplication record, and before the ACK reaches the
  sender. A partial/non-durable item is never acknowledged; recovery publishes
  or deduplicates exactly one complete item.
- During playback claim, after sound output but before durable playback/receipt
  commit, after receipt enqueue but before archive, while a receipt is
  `pending`/`sending`, and after receipt correlation but before its ACK. An
  interrupted claim returns safely; once playback is recorded, its receipt is
  durable before archive and retries cannot cross generations. Distinguish a cut
  before durable commit from one after it instead of inventing a receipt for an
  ambiguous observation. A listened announcement is at least once and may repeat
  after a crash; do not claim exactly-once audible output.
- During setup completion, Wi-Fi transitions and queue replay/hold/trash moves.
  Verify root-gated mode reconciliation, complete sidecars/WAVs and no phantom
  replay after restart.

### 4. Direct and relayed Tailscale delivery

- Use private `tailscale ping`/status evidence to identify the actual path, then
  run authenticated health and a complete two-way voice exchange over a direct
  path.
- Repeat in a controlled DERP or peer-relay environment. End-to-end encrypted
  relayed delivery is valid; record the relay type and result explicitly.
- If the environment cannot select and prove both paths, mark the missing path
  blocked/not run rather than passing it. A successful message alone never
  proves direct delivery.

### 5. Firewall and third-node ACL denial

- From an unrelated third tailnet node and every authorized support computer,
  verify TCP 8765 and temporary 8766 are denied to both boxes. Keep any support
  TCP 22/443 rules separate and limited to named support devices.
- Verify the household LAN cannot reach either peer port, while the paired peer
  can still exchange authenticated messages on 8765. Check the nftables chain
  accepts peer traffic only on `tailscale0` and that the receiver cannot run
  without its firewall.
- Confirm Funnel, Tailscale SSH, subnet/exit-node use and router forwarding are
  not enabled. After pairing, verify 8766 is removed and 8765 still works.
- Exercise key expiry/revocation and local recovery. A replacement Tailscale
  identity requires ACL review and deliberate re-pairing, never silent reuse of
  the old peer generation.

### 6. Wi-Fi change and cold reboot

- Change to a proven candidate network and verify the dashboard, peer firewall,
  receiver and button service return without changing the fixed pair. Test bad
  credentials and failed association/DNS/Internet checks; the old profile is
  restored when possible, otherwise the protected hotspot returns.
- From another device on the selected LAN, resolve the `.local` name and open the
  no-login dashboard after mDNS cache expiry. A request from the box itself is
  insufficient.
- Cold-reboot both boxes with waiting, held, played, pending-outbox and pending-
  receipt fixtures. Verify correct boot mode, audio-card resolution, firewall-
  before-receiver ordering, settings, queue/history identity, ring behavior and
  one new exchange in each direction.

### 7. Unpair and re-pair

- Unpair through the confirmed dashboard operation and verify the current pair
  and voice proof are cleared. Re-pair the intended boxes through a new offer/
  join/confirm and repeat the two-way proof.
- Confirm the new generation has independent identity/credentials. Old outbox
  jobs, pairing requests, played receipts and replay identities must not become
  valid for a replacement peer; wrong-generation/cross-origin media is play-only
  or rejected according to its state and is never rerouted.
- Replays that remain valid local history keep their original P2P correlation;
  requeue does not create a new outbound route or duplicate WAV.

### 8. Legacy migration, bounded update and rollback

- On a disposable fixture containing valid current-generation P2P state plus
  legacy/ambiguous state, apply the one-way migration. Verify only schema-valid,
  exact-generation jobs, media/sidecars, events and onboarding/proof state are
  preserved; retired or ambiguous material moves to new root-owned mode-0700
  quarantine and retired units remain disabled/absent.
- Verify no old account/chat/card/phone/hostname/inventory value is inferred as
  a fixed peer. Complete browser pairing and a real two-way proof instead. Any
  historical companion revocation is a separate manual operator check described
  in [the cutover guide](bounded-updates.md#one-way-legacy-cutover), not a
  migration result.
- Apply and roll back a reviewed P2P-to-P2P bounded update. Verify the release
  hashes, selector/managed-unit surface and that the restored build reads the
  preserved current P2P state. Repeat offline recovery and two-way delivery.
- Prove rollback does not restore quarantine, recreate/re-enable retired
  services, undo migration or delete current P2P jobs/media/receipts/pair state.
  The current runtime and these physical scenarios do not install, pair or run
  `wacli`; synthetic legacy fixtures are migration inputs only.

## Unverified in this documentation update

This Phase 6 documentation work was performed on macOS without two attached
Raspberry Pis or a controlled pair of tailnet nodes. **No physical scenario
above has been executed or passed here.** GPIO/audio/acoustics, real Wi-Fi and
cold reboot, browser offer/join/voice proof, direct and relayed Tailscale paths,
third-node/firewall enforcement, power-loss timing, unpair/re-pair on hardware,
actual legacy migration and physical bounded rollback all remain unverified on
the documentation-authoring machine. Host-test results must be reported
separately and cannot close these gates.
