# Installation

A working installation is **two identified Raspberry Pis paired only with each
other**. Validate installation changes on spare Raspberry Pi 4 hardware and
microSD cards before touching deployed boxes. Production updates need a recovery
plan; never put private device state in a release artifact.

## 1. Prepare both boxes

Assign each verified physical inventory ID using
[Dashboard support identity](dashboard-identity.md). This is optional for
operation; unassigned boxes show **Not assigned**. Keep hostnames, labels and
inventory records distinct and do not clone an assigned identity.

For each box:

1. In Raspberry Pi Imager, install Raspberry Pi OS Lite 64-bit based on Debian
   13. Enable SSH and create a non-root sudo-capable administrator. Set a unique
   hostname such as `button-box-001`, matching the physical label and inventory.
2. Connect the microphone and USB speaker before setup. Review the licensed
   guided-reply prompt set in [`sounds/README.md`](../sounds/README.md); it is
   required for the two-way voice proof.
3. From a reviewed repository clone on another computer, provision over LAN SSH:

   ```sh
   ./scripts/provision.sh admin@button-box-NNN.local
   ```

   Alternatively, clone onto that Pi and run `./scripts/setup.sh` as the
   non-root administrator. Pass `--guided-prompts DIR` to provisioning only for
   an alternate licensed prompt set. Neither path transfers runtime state,
   enrolls a peer, starts Button Box services, or installs Comitup.

   Setup installs the explicit source allowlist, validates prompts before system
   changes, checks Pi 4/Debian 13/NetworkManager/Avahi prerequisites, installs
   Tailscale without enrolling it, and holds the Tailscale package for attended
   updates. Existing NetworkManager Wi-Fi is preserved. On a fresh card it
   selects the lowest-numbered ALSA capture device and USB playback device and
   records their card names in
   `/etc/messagebox/env`; setup fails if either is missing. Existing environment
   customization is otherwise retained.

   At boot, audio detection resolves current ALSA card names into
   `/run/messagebox-audio/audio.env`. With one microphone and one USB speaker,
   moving their USB ports while powered off should not require configuration
   edits. Live hot-plug recovery and selection among multiple devices are not
   guaranteed; power down before moving hardware and repeat the physical test.
4. The Pi needs Internet access during setup. See
   [Internet access for a fresh card](developer-onboarding.md#internet-access-for-a-fresh-card).
   If that access is already working and you can SSH to the Pi, do **not** run
   `messagebox-init-wifi-onboarding` or `messageboxctl reset-wifi`; use the
   preconfigured-network path in section 4 instead.
5. Only for a box that needs consumer hotspot onboarding, install the optional
   Comitup package from a reviewed repository checkout, then configure the
   protected hotspot:

   ```sh
   ./scripts/install/comitup.sh
   sudo messagebox-init-wifi-onboarding
   ```

   Canonical provisioning does not perform the Comitup installation step.

6. For hotspot handoff, print that box's number, hotspot name, hotspot password
   and setup URL. Treat the password and URL as private; do not commit them or
   retain an unprotected digital copy. Arm recipient handoff, optionally verify
   the hotspot, then shut down:

   ```sh
   sudo messageboxctl reset-wifi
   sudo shutdown now
   ```

   Do not complete browser onboarding during manufacturing.

Repeat the whole procedure for the second box before pairing.

## 2. Enroll both boxes in Tailscale

Tailscale is **required for messaging**, independently of whether remote support
is wanted. Setup installs and starts `tailscaled` but deliberately leaves
enrollment interactive. On each box, authorize it into the intended private
tailnet using the exact device hostname:

```sh
sudo tailscale up --hostname="$(hostname)"
sudo tailscale set --ssh=false --auto-update=false --accept-routes=false \
  --advertise-routes= --advertise-exit-node=false --exit-node= --webclient=false
tailscale status --self=true --peers=false
```

Complete the private browser authorization on each box. Do not share the
authorization URL, node identity, tailnet address or raw status output publicly.
Do not enable Funnel, Tailscale SSH, subnet routing or exit-node use. Confirm
that both nodes are online and have the intended key-expiry policy. Unattended
boxes may need deliberately disabled key expiry; record that exception and the
local recovery/revocation procedure described in [Remote support](remote-support.md).

If the boxes also need consented private SSH/Serve dashboard support, use
`./scripts/provision-tailscale.sh` and the separate support procedure instead of
assuming messaging enrollment grants support access. That helper configures a
no-login dashboard origin and needs its own ACLs. It does not configure the
fixed-peer ACLs for you.

## 3. Restrict peer traffic before browser pairing

In the Tailscale admin console, create two directional, **node-specific** rules:

| Source | Destination | Allowed TCP ports | Lifetime |
| --- | --- | --- | --- |
| Box A's exact node only | Box B's exact node only | 8765 and 8766 | Until pairing is complete |
| Box B's exact node only | Box A's exact node only | 8765 and 8766 | Until pairing is complete |

Use device-specific selectors, not a user, group, tag or broad tailnet rule that
also includes support computers or other members. TCP 8765 carries authenticated
messages/receipts; TCP 8766 is only for short-lived pairing offers. The peer
protocol also checks the shared secret, literal source address and generation,
so network reachability alone is not authorization.

Keep separate support rules, if any, limited to the intended support devices and
services (ordinary SSH TCP 22 and/or private Serve HTTPS TCP 443). **No support
computer or other tailnet member gets access to 8765 or 8766.** Do not expose
either peer port through Funnel or router port forwarding.

Setup installs `/etc/nftables.d/messagebox-peer.nft` and the peer firewall unit.
The chain accepts these ports only on `tailscale0` and drops them on other
interfaces. `messagebox-peer.service` has a hard `Requires=` dependency on the
firewall; this includes the scoped voice-proof receiver. The local firewall is a
second boundary, not a substitute for the two-node ACLs.

## 4. Complete browser offer, join and voice proof

Perform these steps on **both** boxes with an operator able to coordinate the two
households.

### Use an already working network

If you can already SSH to a newly provisioned box over its working Wi-Fi, no
hotspot, Wi-Fi password re-entry or `reset-wifi` is needed. SSH connectivity is
enough for this operator-driven path; keep the existing NetworkManager profile.

1. Enroll Tailscale and apply the two-node ACLs described above. Start only the
   dashboard on each box:

   ```sh
   sudo messageboxctl enable dashboard
   sudo messageboxctl start
   ```

2. Open `http://button-box-NNN.local/` and choose **Advanced → Manage peer box**.
   Complete offer/join/confirm as in steps 3–4 of the hotspot procedure below.
3. After pairing succeeds, enable the remaining runtime units on each box:

   ```sh
   sudo messageboxctl enable button peer
   ```

   Because the target is already active, this starts the button and peer receiver
   as well as the required firewall. Starting the receiver earlier would only
   make it retry while no fixed-peer configuration exists.
4. Start or resume the voice test from the dashboard and complete the same
   two-way proof described below. The box is already in runtime mode, so there is
   no **Finish setup** or Wi-Fi completion transition.

### Configure Wi-Fi through the protected hotspot

For a box that still needs its Wi-Fi configured:

1. Power on one box, join its setup hotspot with its supplied password, and open
   its printed URL. Copy the URL before submitting Wi-Fi credentials; the
   hotspot disappears and a phone may close its captive window.
2. In the phone's Wi-Fi settings, join the exact network selected for that box,
   including a separate IoT network, then reopen the copied URL in Safari or
   Chrome. If the hotspot returns, reconnect and check the Wi-Fi details.
   Repeat Wi-Fi setup on the other box.
3. With both Tailscale nodes online and both directional ACLs active, open each
   box's dashboard and continue to **Pair your Button Boxes**.
4. On box A choose **Create a pairing offer**. Transfer its one-time phrase to
   box B through a private channel and choose **Join with a pairing phrase**
   there. The offer expires after five minutes. Do not paste the phrase into an
   issue, shared log or public chat, and clear any temporary private copy after
   use. The phrase has no long-term pair secret but still contains sensitive
   pairing and node information.
5. Wait for both dashboards to report the same fixed peer as paired. The
   exchange verifies both Tailscale node identities and requires join plus
   confirmation; an offer alone is not a completed pair.
6. Start or resume the voice test on both dashboards. For each box, have the
   other box record and send a **new** voice message, press this box's button to
   hear it, record the prompted reply, review and approve it, then wait for the
   peer to acknowledge durable inbox storage. The send swoosh means stored on
   the peer, not listened. Both boxes must show received, played and replied;
   then choose **Finish setup** on each.
7. After pairing succeeds, remove TCP **8766 from both directional tailnet
   rules**. Keep TCP 8765 restricted to the same two nodes. Temporarily restore
   8766 only for a deliberate future pairing offer, then remove it again.

Unpair/re-pair is deliberate and creates a new pair ID and secret. Old-generation
jobs and requests are not delivered to a replacement peer. Never edit an old
identity as a shortcut for pairing a different physical box.

## 5. Operator verification

On both boxes, check the enabled components and their required firewall:

```sh
messageboxctl services
messageboxctl status
systemctl is-active messagebox-peer-firewall.service messagebox-peer.service
sudo nft list table inet messagebox_peer
tailscale status --self=true --peers=false
```

Expect `button`, `peer`, and `dashboard` enabled/active, with the peer firewall
active before the receiver. Review the nft output locally; do not post raw
command output. The dashboard Home page should report the peer as reachable,
not merely paired. Pairing state alone does not prove connectivity.

Use `tailscale ping` or `tailscale status` privately to determine whether the
path is direct or relayed. A direct path is desirable but not required: DERP or
peer-relay delivery is acceptable when authenticated health and the complete
two-way proof pass. Record a relay as a relay; never claim direct delivery from
a successful message alone. Repeat the voice check after removing 8766.

Verify from the household LAN and from a support computer that neither can reach
8765 or the removed 8766 ACL, while each box can still exchange messages with
its paired peer. Check that the send cue follows durable peer acceptance, actual
playback produces a separate played receipt, and an offline peer retries the
same job without creating a duplicate. A failed/missing cue must not trigger a
resend. Reboot both boxes and repeat one exchange in each direction.

Before deployment, run the applicable
[physical test scenarios](testing.md#physical-test-scenarios) and the two-Pi
checks in [Developer onboarding](developer-onboarding.md#real-two-pi-verification).
Host tests and service-active output are not physical acceptance.

The dashboard intentionally has no login. Anyone on household Wi-Fi, the active
setup hotspot, or an authorized configured support origin can change settings
and play queued audio. Do not forward port 80 or publish it through a tunnel.
Settings cover button behavior, message length, ringtone, volume, arrival signal
and quiet hours/time zone. Activity exposes privacy-sensitive outcomes, browser
audio and queue controls to those same users.

## Existing installations

For a reviewed release on an existing box, use the
[manifest-bounded update and rollback procedure](bounded-updates.md). Fresh
setup/provisioning manages accounts, packages, configuration and enablement; it
is not the bounded in-place release updater.

The v0.2.0 cutover is one way for legacy messaging/card state. It selectively
retains valid current-generation P2P data, moves retired private state into a
root-only quarantine, and never maps an old external recipient to the fixed
peer. Bounded rollback does not restore or re-enable the retired system. Read
[One-way legacy cutover](bounded-updates.md#one-way-legacy-cutover) before
applying it.

## Boot-mode recovery

Use these checks only after stopping Button Box runtime and setup services. The
marker must be absent for runtime or be a root-owned regular mode-0600 file
containing exactly `enabled` plus a newline for setup. Symlinks, devices,
directories, unexpected content and unreadable markers intentionally select
neither mode.

After correcting an authorized marker or restoring reviewed unit files, run:

```sh
sudo systemctl daemon-reload
sudo systemctl start messagebox-mode-reconcile.path
sudo systemctl start messagebox-mode-reconcile.service
systemctl status messagebox-mode-reconcile.path messagebox-mode-reconcile.service
```

Runtime mode should have `messagebox.target` active, Comitup inactive, and every
enabled target component plus the required peer firewall active. Setup mode
should have the normal target inactive and Comitup active; verify the connected
home portal or hotspot portal before calling recovery usable. Do not recreate
legacy `multi-user.target.wants` links. The generator-owned link under `/run`
is ephemeral and must match the marker after every daemon reload.
