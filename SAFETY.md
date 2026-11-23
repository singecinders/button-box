# Safety

Button Box is an open-source hardware and software project built around one
large illuminated button and a fixed pair of Raspberry Pis.

Automated tests and repository review do not prove a physical two-Pi, Wi-Fi,
GPIO, audio, Tailscale, firewall or messaging journey. Say exactly what you
tested when reporting success or opening a pull request. Never turn a host-only
test, service-active result or one-way message into a claim of complete two-box
acceptance.

Each detailed step in the [build guide](README.md#build-a-button-box) ends with
a **Done when** checkpoint. If the observed result differs, stop there and
troubleshoot instead of pushing ahead.

## Parts and enclosure

This is our current [reference build](README.md#parts-with-purchase-links).
Other USB speakers and microphones, and other GPIO-connected buttons, may work
electrically and with the software, but each substitution is unvalidated. The
printable enclosure was designed for the listed parts. If you change the speaker,
microphone or another part, the 3D-print designs may need revision; do not assume
the substitute fits the same case.

A shoebox or another sturdy, non-conductive box is an alternative to 3D printing.
Whichever enclosure you use, secure the electronics, provide ventilation, and
protect cables from strain and loose metal.

## Wiring and power

The active software's GPIO configuration is:

| Connection | BCM/board name |
| --- | --- |
| Record button | BCM GPIO 17 |
| Button LED | BCM GPIO 26 |

> [!CAUTION]
> Confirm button voltage, LED current limiting, connector sizes and Pi pin
> numbering before applying power. Never connect or disconnect GPIO wiring while
> the Pi is powered. Community hardware documents may contain historical reader
> wiring; it is not part of the active P2P runtime.

**Done when:** the unpowered assembly is mechanically secure, every connection
has been independently checked, and there are no loose conductors or shorts.
Do not bypass a board-safety check on a working device.

## Installation and updates

Writing an operating-system image erases the selected card. Confirm its physical
identity, capacity and partitions before continuing. Validate installation
changes on spare Raspberry Pi 4 hardware and microSD cards. Do not overwrite a
working device without a tested recovery plan.

Before updating a working physical box:

1. Confirm the exact source commit and intended pair of boxes.
2. Stop Button Box services as required by the reviewed procedure.
3. Preserve the bounded rollback material and any separately approved private
   backup; understand that the legacy cutover is one way.
4. Apply the reviewed manifest-bounded release rather than treating general
   provisioning as a release backup/update transaction.
5. Verify release hashes, boot selection, services and the peer firewall.
6. Verify real two-way behavior on both boxes and keep repository validation
   separate from physical acceptance.

Bounded rollback preserves current P2P state but does not restore quarantined
legacy state or re-enable retired services. Read
[Bounded updates](docs/bounded-updates.md) before either operation.

## Network exposure

Tailscale is required between the two messaging peers. Restrict TCP 8765 and
short-lived TCP 8766 to those exact two nodes, remove 8766 after pairing, and do
not give support computers or other tailnet members peer-port access. Keep the
local Tailscale-only firewall enabled before the peer receiver. Relayed Tailscale
delivery is valid, but do not describe it as direct.

Remote support SSH and private Serve are optional and use separate support
rules. Tailscale SSH and Funnel remain disabled. The household/support dashboard
has no login: anyone who can reach it can change settings, manage the peer and
play queued audio. Do not forward port 80, publish the dashboard or expose it to
an untrusted tailnet member.

## Private information

Current P2P installation does not install or require an external messaging
companion. For a box migrated from the historical WhatsApp-based system, revoking
its old companion from the primary phone's Linked devices is a separate manual
operator step; migration neither performs nor verifies that revocation.

Button Box stores pair configuration, long-term shared credentials, one-time
pairing state, peer/node/device/message identifiers, Tailscale addresses,
private events, outboxes and queued audio locally on the Pis. Legacy material
may also remain in root-only quarantine. None of it belongs in Git, release
archives or public diagnostics.

Never publish peer, pair, device or message identifiers; Tailscale node IDs,
account details, MagicDNS names or addresses; pairing phrases; credentials or
authentication files/state; Wi-Fi names or passwords; legacy NFC identifiers;
recordings; private URLs/addresses; or raw private command/log output. Redact
support logs rather than assuming service redaction makes an entire journal
safe. A send cue proves durable peer-inbox acceptance, not that anyone listened;
do not include audio to demonstrate it.
