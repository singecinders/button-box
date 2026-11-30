# Developer onboarding

## Consumer and developer boundaries

Consumer setup verifies Wi-Fi, pairs exactly two Tailscale-enrolled boxes with a
one-time browser offer/join, proves receive → play → reply on each box, and then
activates the normal runtime. During the proof it starts only the scoped peer
receiver/firewall and guided setup button; the normal `messagebox.target`
remains gated. Completion enables `button`, `peer`, and `dashboard`. One fixed
peer is the only route; there are no contacts, groups, card mappings or fallback
recipients.

`messagebox-dev-onboard` is an independent prototype workflow. It verifies or
starts Tailscale enrollment, explains the two-node ACLs, checks that browser
pairing and the voice proof are complete, tests hardware, and can start P2P
services. It does not configure Wi-Fi and is not a continuation or substitute
for browser onboarding. Development devices may use a valid lowercase ID instead
of the numbered shipping hostname defined in [Installation](installation.md).

## Internet access for a fresh card

A fresh Pi needs temporary Wi-Fi, routed Ethernet or macOS Internet Sharing
during setup. For a direct cable from a Mac, open **System Settings > General >
Sharing > Internet Sharing**, share Wi-Fi to the USB Ethernet adapter, and turn
sharing on. Reconnect the cable or reboot the Pi to request a DHCP lease.

Provision each Pi from the repository root on the development computer:

```sh
./scripts/provision.sh admin@button-box-001.local
```

Provisioning refuses to connect if any required guided prompt is absent. Pass
`--guided-prompts DIR` to test an alternate licensed set. Use the Pi's `.local`
hostname rather than assuming a fixed address. Setup installs Tailscale but does
not enroll it; enroll both boxes and configure the exact two-node TCP
8765/8766 rules as described in [Installation](installation.md). Turn Internet
Sharing off before testing consumer Wi-Fi onboarding.

## Reprovision a disposable test box

On a disposable test box reachable over SSH, run:

```sh
./scripts/dev/reprovision.sh admin@button-box-001.local
```

The helper requires confirmation and validates the expected hostname and machine
ID. It preserves Raspberry Pi OS, packages, users, the current NetworkManager
profile and hardware configuration. It deletes generated Wi-Fi onboarding
credentials/state, fixed-peer pairing/proof state, played-receipt state and
pending outbound recordings, then calls canonical provisioning. It is not a
clean-card installation test or a backup.

Do not rely on old incoming media surviving this workflow: after the helper
deletes the generation, the subsequent one-way migration cannot validate old
P2P sidecars against it and can quarantine queue/events rather than leave them
usable. Use a freshly imaged pair for first-install acceptance and a separate
approved backup for anything that must be preserved.

## Reset consumer Wi-Fi

`reset-wifi` is not a prerequisite for Tailscale or pairing. If the existing
network already works over SSH, keep it and use
[the preconfigured-network path](installation.md#use-an-already-working-network).
Follow [Installation](installation.md) for first-time hotspot initialization and
manufacturer handoff, including the optional manual Comitup installation step.
Canonical provisioning does not install Comitup. To return an initialized test
Pi to onboarding mode:

```sh
sudo messageboxctl reset-wifi
```

`reset-wifi` deletes saved infrastructure Wi-Fi profiles, stops runtime services,
resets Wi-Fi onboarding state, enables onboarding for future boots and starts
the setup hotspot. It does not unpair the fixed peer or intentionally delete the
runtime voice queue/outboxes. It is not a factory reset, and the generation's
voice proof may need to be resumed before completion.

## Standalone developer flow

Run locally as a non-root sudo-capable administrator:

```sh
messagebox-dev-onboard
```

Or run remotely in an interactive terminal:

```sh
ssh -t admin@button-box-001.local messagebox-dev-onboard
```

The flow stops Button Box services before checks. If it exits early, they may
remain stopped. It requires a paired current peer whose voice proof is complete;
it does not print node addresses, pair/device/message IDs, phrases or secrets.
After successful hardware checks it runs the equivalent of:

```sh
sudo messageboxctl enable button peer dashboard
sudo messageboxctl start
```

and fails back to disabled selected components if a required service does not
become active. An explicit override can leave hardware failures acknowledged,
but that is not physical acceptance.

## Service control

`messageboxctl` wraps common systemd and journal operations. Run
`messageboxctl --help` for the full command list. Common commands are:

```sh
messageboxctl services
messageboxctl status
messageboxctl logs peer
messageboxctl logs onboarding
sudo messageboxctl restart
sudo messageboxctl enable button peer dashboard
sudo messageboxctl disable dashboard
```

Selectable service names are exactly `button`, `peer`, and `dashboard`; logs also
accept `onboarding`. The peer firewall is a required dependency shown by
`messageboxctl status`, not a fourth selectable service. Consumer voice proof
uses `messagebox-onboarding-voice.target` and
`messagebox-onboarding-button.service`; those are not operator-selectable
runtime services.

## Hardware and dashboard checks

The interactive hardware test checks Internet access, speaker, microphone and
recording playback, LED, physical button, Tailscale enrollment and readable
fixed-peer configuration. It sends no message and does not prove peer health,
firewall/ACL behavior or a voice exchange. Its temporary recording is removed on
exit. Run it only in an interactive terminal as the `messagebox` service user:

```sh
sudo -u messagebox -H /opt/messagebox/dev/hardware-test.sh
```

The dashboard has no login. Normal runtime resolves `MSGBOX_DASH_BIND=wlan0` to
its current IPv4 address and adds loopback only for an explicitly configured
private Serve hostname. Do not bind it to every interface or publish it. Peer
TCP 8765 and short-lived pairing TCP 8766 are separate from the dashboard and
bind only to the configured literal Tailscale address.

## Repository checks

Run the complete host-side gate before considering a change complete:

```sh
make check
```

This runs Python and JavaScript tests, Python/shell syntax checks, Ruff,
ShellCheck and frontend lint. Tests must remain independent of real credentials,
tailnets and physical hardware. Add focused contract tests for changed behavior,
including restart/idempotency, source/generation rejection and failure
boundaries where relevant.

When adding or renaming an installed runtime file, review the explicit
allowlists in `scripts/setup.sh` and `scripts/provision.sh`. For a bounded-release
file, also update `scripts/dev/release-manifest.py` and
`scripts/install/bounded_update.py` so the canonical manifest and updater agree.
Check systemd units, users/groups, writable paths, runtime directories and the
peer/onboarding nftables inputs.

## Real two-Pi verification

Host tests do not establish physical acceptance. On the exact candidate revision,
use two identified Pis, authorized synthetic/non-sensitive test coordination,
and record what was actually observed without publishing private identifiers or
audio. At minimum, exercise the applicable checks:

1. Fresh two-card setup, audio detection, Wi-Fi onboarding, Tailscale enrollment
   on both boxes, exact two-node TCP 8765/8766 rules, browser offer/join and
   removal of 8766 after pairing.
2. The receive/play/reply proof on both boxes in both recording modes, speaker
   and microphone quality, GPIO/LED, quiet hours and cold reboot.
3. Both direct Tailscale delivery and DERP/peer-relay delivery. Failure to
   establish and prove either path blocks acceptance. Record each observed path
   honestly; a successful message alone does not prove a direct path.
4. The local nftables chain, LAN refusal of peer ports, no support-computer
   access to 8765/8766, Funnel/Tailscale SSH disabled, and support TCP 22/443
   rules kept separate.
5. Offline retry and lost-ACK recovery with the same message ID, no duplicate
   playable inbox item, permanent rejection without rerouting, and crash windows
   around `committed`, `published`, local completion and played-receipt jobs.
6. The send swoosh only after durable peer-inbox ACK, actual playback/listened
   receipt separately, and no message retry when the cue is missing, interrupted
   or cannot play.
7. Unpair/re-pair generation binding: old jobs/requests never become valid for
   the replacement peer. Queue, hold/trash, retention and replay retain their
   original P2P/history identity without duplicate publication.
8. Wi-Fi candidate rollback/hotspot recovery, read-only root gates, setup/
   runtime mode reconciliation, key-expiry/revocation and local Tailscale
   recovery.
9. On a disposable legacy-cutover fixture, selective current-P2P preservation,
   root-only quarantine and no implicit identity mapping. On a P2P-to-P2P bounded
   update and rollback, verify that current P2P state remains, legacy services
   stay retired, and the restored build can read that state.

A docs-only host check, a rendered dashboard, `systemctl is-active` or a single
one-way send is not a substitute for this pair-level evidence.
