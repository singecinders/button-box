# Button Box

![Illustrated Button Box with a glowing blue button and family portraits](assets/readme-hero.webp)

**Button Box is a screen-free way for two households to exchange voice notes
with one large illuminated button.** A working system is exactly two Raspberry
Pis, explicitly paired with each other. Messages travel over Tailscale; there
are no external messaging accounts, contact lists, groups or video.

[Current release notes](docs/releases/v0.2.0.md) ·
[Installation reference](docs/installation.md) ·
[Testing and physical verification](docs/testing.md) ·
[Report an issue](https://github.com/button-box/button-box/issues)

> [!IMPORTANT]
> The current release is a fixed two-box P2P product. Older release notes and
> hardware references may describe retired external-messaging or card-based
> builds; they are not setup instructions for this release.

## Build a Button Box

Build and provision **two** boxes before pairing them. The journey is:

1. Buy and assemble the hardware for both boxes.
2. Image and provision both Pis.
3. Enroll both exact Pi nodes in one private tailnet and restrict their ACLs.
4. Use the existing network or complete browser Wi-Fi setup, then complete
   offer/join pairing and the voice proof on both.
5. Run the two-Pi acceptance checks before delivery.

Each numbered step has a **Done when** checkpoint. Stop and troubleshoot if the
observed result differs. Repository tests and this guide do not claim a physical
Pi, GPIO, audio, Wi-Fi, Tailscale or two-box pass.

### Step 1 — Buy and assemble the hardware

Raspberry Pi 4B is the board accepted by the current installer. Provisioning
deliberately refuses other boards, including Pi Zero 2 W; do not bypass that
check on a working device. Use Raspberry Pi OS Lite 64-bit based on Debian 13
on both Pis.

#### Parts with purchase links

Quantities below are **per box**; buy two sets for a pair. Retailer links are
examples, not endorsements. Substitutions can change electrical, acoustic and
enclosure fit and need their own physical verification.

- **Raspberry Pi 4B:** [PiShop.US](https://www.pishop.us/product/raspberry-pi-4-model-b-1gb/), [Vilros](https://vilros.com/products/raspberry-pi-4-model-b-1), or [CanaKit](https://www.canakit.com/raspberry-pi-4.html)
- **32 GB SanDisk Ultra A1 microSD card:** [Amazon](https://www.amazon.com/dp/B08L5HMJVW/)
- **TONOR G11 USB microphone:** [Amazon](https://www.amazon.com/dp/B07GVGMW59)
- **LIELONGREN 8 W USB speaker:** [Amazon](https://www.amazon.com/dp/B08QRYTPGH)
- **5 V / 4 A USB-C power supply:** [iUniker example](https://www.amazon.com/dp/B097P2NLVH), or an appropriate official Raspberry Pi supply
- **100 mm illuminated arcade button:** [Amazon](https://www.amazon.com/dp/B072JLSH34)
- **Optional M2.5 mounting hardware:** [Amazon](https://www.amazon.com/dp/B0FJ1XN2XP)
- **Hook-up wire and insulated connectors:** [arcade-button wire-pair example](https://www.adafruit.com/product/3838) and [spade-connector assortment example](https://www.adafruit.com/product/4748); confirm the terminals on the actual button
- **A microSD reader:** [USB-C example](https://www.adafruit.com/product/5212) or [USB-A example](https://www.adafruit.com/product/939)
- **An enclosure:** use a [printable enclosure](hardware/enclosure/README.md), a shoebox, or another sturdy, non-conductive container

The [US reference BOM](hardware/README.md#bom) has additional assembly notes.
For the European EU S15 dual-speaker enclosure, use its separate
[EU BOM](hardware/enclosure/eu-el001/BOM.md) and
[fit/rebuild notes](hardware/enclosure/eu-el001/README.md). Do not assume a
microphone, speaker or button from one reference build fits the other enclosure.

PN532 readers and cards belong only to retired legacy builds. They are not
required and have no current software support.

#### GPIO and mechanical assembly

The active defaults use BCM numbering, not physical header-pin numbering:

| Connection | BCM GPIO | Physical header pin |
| --- | ---: | ---: |
| Record-button switch | 17 | 11 |
| Button LED | 26 | 37 |

Use the switch's **COM** and normally-open **NO** terminals and a suitable ground.
The reference button has different switch and lamp terminal sizes; see
[reference button terminals and lamp cautions](hardware/README.md#reference-button-terminals).
The [button/LED wiring notes](hardware/README.md#community-wiring-diagram) also
explain the historical reader shown in the community image.

> [!CAUTION]
> Confirm header orientation, button voltage, LED polarity and current limiting,
> connector sizes and supply requirements before applying power. A substitute
> lamp may need a resistor, transistor or separate driver. Never connect or
> disconnect GPIO wiring while the Pi is powered. Secure the electronics,
> provide ventilation, and protect cables from strain and loose metal.

**Done when:** both unpowered assemblies are mechanically secure, every
connection has been independently checked, and there are no loose conductors or
shorts.

### Step 2 — Image and provision both Pis

For each Pi, use [Raspberry Pi Imager](https://www.raspberrypi.com/software/) to:

1. Select the exact Pi model and **Raspberry Pi OS Lite (64-bit)**, Debian 13.
2. Confirm the correct removable microSD card; imaging erases it.
3. Set a unique hostname such as `button-box-001` and `button-box-002`.
4. Create a non-root administrator such as `admin` and enable SSH, preferably
   with a dedicated public key.
5. Configure temporary Internet access through Wi-Fi, Ethernet or USB Ethernet.
6. Boot the powered-off Pi with the verified card and connect its microphone and
   USB speaker before installation.

On the provisioning computer:

```sh
git clone https://github.com/button-box/button-box.git
cd button-box
ssh -V
rsync --version
```

On macOS, use modern GNU rsync rather than built-in `openrsync`; with Homebrew,
prefix the commands below with `PATH="/opt/homebrew/bin:$PATH"`. Provision each
exact hostname from the repository root:

```sh
./scripts/provision.sh admin@button-box-001.local
./scripts/provision.sh admin@button-box-002.local
```

Provisioning installs the reviewed source into fixed system paths, detects the
attached audio devices, installs Tailscale without enrolling it, and leaves
runtime and onboarding services stopped. It does not install Comitup or pair the
boxes; existing NetworkManager Wi-Fi remains in place. Review the included
[guided prompt assets](sounds/README.md); setup fails if required prompts are
missing or invalid.

**If a Pi already has working Internet access and you can reach it over SSH, do
not initialize or reset its Wi-Fi.** Skip ahead to Tailscale enrollment; Step 4
starts its dashboard directly without changing the network.

The optional hotspot implementation remains available for manual use. For a Pi
that needs it, first run `./scripts/install/comitup.sh` from a reviewed
repository checkout on that Pi, then initialize onboarding separately and record
its hotspot name, password and setup URL privately:

```sh
ssh -t admin@button-box-001.local sudo messagebox-init-wifi-onboarding
ssh -t admin@button-box-002.local sudo messagebox-init-wifi-onboarding
```

Do not publish those credentials or complete household onboarding during
manufacture. The optional `BOX-n` support identity is assigned only from an
existing inventory record; see [dashboard support identity](docs/dashboard-identity.md).
It never selects a peer.

**Done when:** setup prints `BUTTON BOX SETUP COMPLETE` on both Pis, the intended
audio devices were detected, each hotspot-onboarding box has its private setup
details, and neither box has been paired or put into normal runtime.

### Step 3 — Enroll Tailscale and restrict the two nodes

Tailscale is required for messaging even when remote support is not wanted.
On **each** Pi, complete the private browser authorization and apply the narrow
client profile:

```sh
sudo tailscale up --hostname="$(hostname)"
sudo tailscale set --ssh=false --auto-update=false --accept-routes=false \
  --advertise-routes= --advertise-exit-node=false --exit-node= --webclient=false
tailscale status --self=true --peers=false
```

Keep authorization URLs, node identities, tailnet addresses and raw status
output private. Do not enable Funnel, Tailscale SSH, subnet routes or exit-node
use. Choose and document each node's key-expiry policy and local recovery path.

In the Tailscale admin console, create two directional, device-specific rules:

| Source | Destination | TCP ports |
| --- | --- | --- |
| Box A's exact node only | Box B's exact node only | 8765, 8766 temporarily |
| Box B's exact node only | Box A's exact node only | 8765, 8766 temporarily |

TCP 8765 carries authenticated voice messages and played receipts. TCP 8766 is
only for short-lived pairing offers. No support computer or third tailnet member
gets either port. Optional support SSH TCP 22 and private Serve HTTPS TCP 443
use separate rules; see [remote support](docs/remote-support.md).

Setup also installs a local nftables boundary that accepts peer ports only on
`tailscale0`; the peer receiver has a hard dependency on its firewall. This does
not replace the two-node ACLs. Do not forward peer ports on a router.

**Done when:** both intended nodes are online with the intended identity and
key-expiry policy, only those nodes have the directional 8765/temporary-8766
rules, and no other device has peer-port access.

### Step 4 — Complete browser pairing and the voice proof

Perform this process with an operator who can coordinate both households.

**Already working Wi-Fi:** if you can SSH to a newly provisioned box over its
existing network, keep that network and start only the dashboard:

```sh
sudo messageboxctl enable dashboard
sudo messageboxctl start
```

Open `http://button-box-NNN.local/`, choose **Advanced → Manage peer box**, and
continue with pairing step 3 below. After pairing succeeds, start the button and
receiver before the voice test:

```sh
sudo messageboxctl enable button peer
```

Because the target is already active, this also starts those units and their
required firewall. Runtime pairing needs no Wi-Fi completion handoff or
`reset-wifi`.

**Hotspot onboarding:** for a box that still needs Wi-Fi configured, arm its
protected hotspot locally if it is not already in setup mode:

```sh
sudo messageboxctl reset-wifi
```

This removes saved infrastructure Wi-Fi profiles and enters setup; it does not
choose or remove a peer. On each hotspot-onboarding box:

1. Join its setup hotspot and open its private setup URL. Copy the URL before
   submitting Wi-Fi credentials because the hotspot will disappear.
2. Join the same household Wi-Fi selected for the box, reopen the copied URL,
   and wait for Wi-Fi validation. If the hotspot returns, check the details.
3. Open **Pair your Button Boxes**. On box A choose **Create a pairing offer**;
   privately transfer its one-time phrase to box B and choose **Join with a
   pairing phrase** there. The offer expires after five minutes. Never put the
   phrase in an issue or shared log.
4. Wait for both dashboards to report the same fixed peer. Join and confirmation
   are both required; creating an offer alone is not pairing.
5. Start or resume the voice test on both dashboards. For each box, have the
   other box send a **new** voice note, press this box's button to hear it,
   record the prompted reply, review and approve it, and wait for durable peer
   acceptance. Both boxes must show received, played and replied before choosing
   **Finish setup**.

The send swoosh means **the peer committed the reply to its durable playable
inbox**. It does not mean anyone listened. Actual playback generates a separate
played receipt.

After pairing, remove TCP **8766 from both directional tailnet rules**, retain
the exact two-node TCP 8765 rules, and repeat one exchange. Temporarily restore
8766 only for a deliberate future offer. A Tailscale DERP/peer-relay path is
valid when the authenticated exchange works; record it as relayed, not direct.

**Done when:** the real button, microphone and speaker completed the proof in
both directions on the exact two Pis, both dashboards finished setup, messaging
still works after 8766 removal, and the observed Tailscale path was recorded
honestly.

### Step 5 — Operate, test and accept the pair

Check the selected runtime components and their required firewall on both boxes:

```sh
messageboxctl services
messageboxctl status
systemctl is-active messagebox-peer-firewall.service messagebox-peer.service
```

The selectable services are `button`, `peer` and `dashboard`. The separate
interactive check tests Internet access, speaker, microphone/playback, LED,
button, Tailscale enrollment and readable fixed-peer configuration, but sends no
message and proves neither peer health nor ACL behavior:

```sh
sudo -u messagebox -H /opt/messagebox/dev/hardware-test.sh
```

Use the printed household URL for the no-login dashboard:

- **Home** reports Wi-Fi, peer health and runtime state; paired is not the same
  as reachable.
- **Setup** resumes Wi-Fi, pairing and the voice proof.
- **Settings** controls button behavior, recording length, sounds, volume,
  arrival signal and quiet hours/time zone.
- **Activity** shows content-free events and privacy-sensitive browser audio,
  queue, hold/trash and replay controls.
- **Advanced** manages the fixed peer and transactional Wi-Fi changes.

Anyone on household Wi-Fi, the active setup hotspot or an authorized support
origin can use those controls. Do not forward port 80 or publish the dashboard.

If the peer is offline, an approved recording remains in its durable outbox and
retries with the same message identity. A duplicate delivery or lost ACK must
not create a second playable inbox item. Do not manually resend an accepted note
because its local cue was missing or interrupted. A played receipt is independent
of the durable-inbox ACK; after a crash, a listened announcement can repeat, so
exactly-once audible announcements are not claimed.

Before delivery, run [host checks and the real two-Pi scenarios](docs/testing.md),
then record every active case in the [canonical acceptance matrix](docs/box-acceptance.md)
using the [sanitized run template](docs/box-acceptance-run-template.md). Use a
disposable qualification pair for destructive power-loss, migration and rollback
checks. A service-active result or one successful send is not acceptance.

**Done when:** every active acceptance case has passing evidence at every
required layer on the exact candidate revision, including cold reboot, offline
recovery, generation isolation and both direct/relayed paths required by the
plan. Otherwise the pair is not ready for delivery.

## Updates, migration and recovery

### Apply a reviewed update or rollback

Do not treat general provisioning as an in-place release backup. For an existing
box, follow [manifest-bounded updates](docs/bounded-updates.md): verify the exact
source and release manifest, preserve rollback material, update both boxes
deliberately, and repeat pair, firewall, offline and two-way verification.
Bounded rollback restores only its recorded software/selector/managed-unit
surface. It does not roll back current P2P state, Tailscale enrollment or ACLs;
confirm that the restored build can read the preserved state.

### Migrate a historical installation

The legacy cutover is **one way**. Read
[One-way legacy cutover](docs/bounded-updates.md#one-way-legacy-cutover) before
using it, make any separately approved private backup, and rehearse on a
disposable box. Migration selectively preserves valid current-generation P2P
jobs, media/sidecars, events and onboarding/proof state. Legacy, stale or
ambiguous state is quarantined under `/var/lib/messagebox-legacy/` in root-owned
mode-0700 directories. No old account, chat, phone, card, hostname or inventory
identifier is converted into a peer; only browser offer/join can pair the boxes.

Rollback does not restore quarantine, recreate retired services or undo the
migration. For a box that historically used a WhatsApp companion, the operator
must separately remove that old Button Box companion from the primary phone's
**Linked devices**. Current P2P setup installs no companion, and migration
neither performs nor verifies that manual revocation.

### Recover connectivity or services

- Inspect `messageboxctl services`, `messageboxctl status`,
  `messageboxctl logs peer` and `messageboxctl logs onboarding` locally. Redact
  private output before sharing it.
- Use **Advanced → Change Wi-Fi network** for a transactional change. A failed
  candidate restores the old profile when possible; if recovery also fails, the
  protected setup hotspot returns. `sudo messageboxctl reset-wifi` is the
  deliberate broader Wi-Fi reset, not a factory reset.
- If Tailscale keys expire or a node is revoked, messaging fails closed. Recover
  authorization locally, review exact-node ACLs, and preserve the existing node
  where possible. A replacement node or address requires deliberate review and
  re-pairing; never retarget an old generation to another physical box. See
  [key expiry, revocation and recovery](docs/remote-support.md#key-expiry-revocation-and-recovery).
- To replace a peer, coordinate both households and use **Advanced → Manage peer
  box → Unpair this box**, then temporarily restore the two-node 8766 rules and
  repeat browser pairing and voice proof. Unpair/re-pair creates a new pair ID
  and secret. Old-generation jobs, requests and receipts never become valid for
  the replacement peer.
- For setup/runtime boot-selection recovery, follow the fixed-marker procedure
  in [Boot-mode recovery](docs/installation.md#boot-mode-recovery); do not create
  legacy systemd links.

## Privacy, help and development

Pair configuration, one-time phrases, peer/node/device/message identifiers,
Tailscale addresses, Wi-Fi details, recordings, events, outboxes and legacy
quarantine are private. Never commit them or paste them into public diagnostics.
A sanitized acceptance reference contains measurements and outcomes, not audio,
credentials or raw logs.

For a reproducible issue, include the Pi model, OS release, source commit, build
step, expected/actual result and sanitized error text. Clearly separate host
checks from physical two-Pi evidence.

Before opening a pull request, run:

```sh
make check
```

Runtime Python is in `messagebox/`; installation/operator scripts are in
`scripts/`; service definitions are in `systemd/`; tests are in `tests/`;
architecture and operator guides are in `docs/`. See [AGENTS.md](AGENTS.md) for
safety and development constraints.

Button Box software is licensed under the [MIT License](LICENSE). Third-party
hardware, software, audio, [Tailscale](https://tailscale.com/) and
[Comitup](https://github.com/davesteele/comitup) remain subject to their own
licenses and terms.
