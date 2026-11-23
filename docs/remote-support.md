# Remote support with Tailscale

Tailscale is **required for fixed-peer messaging**, but remote support is
optional. A box can exchange voice messages with its one peer without enabling
remote SSH or a tailnet dashboard. Support access never needs access to peer
messaging/pairing ports.

Tailscale does not make an offline box reachable and does not replace OpenSSH
keys, local recovery, backups or tested releases. The client exchanges
connection/diagnostic metadata with Tailscale's control plane; include that in
the household's consent decision. The application adds no support heartbeat or
telemetry.

## Keep messaging and support authorization separate

Review the tailnet policy as distinct rules:

| Purpose | Exact source | Exact destination/port | Required? |
| --- | --- | --- | --- |
| Voice messages and played receipts | The other paired box only | This box, TCP 8765 | Yes, in both directions |
| Short-lived offer/join | The other intended box only | This box, TCP 8766 | Only until pairing; then remove |
| Optional ordinary OpenSSH support | Named support devices only | Selected box, TCP 22 | Only if remote shell support is wanted |
| Optional private Serve dashboard | Named support devices only | Selected box, TCP 443 | Only if remote dashboard support is wanted |

Do not grant support computers, support users, broad tags/groups or other
tailnet members access to TCP 8765/8766. Do not use the messaging rules as
support rules. The peer service additionally requires its shared secret,
literal source address and current generation, and its local firewall accepts
peer ports only on `tailscale0`.

The dashboard has **no login**. Anyone who can reach it on household Wi-Fi, the
active setup hotspot or an authorized Serve origin can change settings, manage
the peer and play audio. Restrict Serve to named support devices and never
publish it with Funnel or router port forwarding. Tailscale SSH remains disabled;
ordinary OpenSSH keys control shell access.

## Provision optional support before shipping

First complete the messaging installation/enrollment on both boxes. Prepare
ordinary OpenSSH only on boxes that need support: the administrator must be
non-root, have the operator's public key in `~/.ssh/authorized_keys`, and have
passwordless `sudo` for this unattended model. Protect the operator private key
with a passphrase and keep a second authorized computer or recovery key.

From a clean reviewed checkout on a computer with LAN/Ethernet access to the
selected Pi, run:

```sh
./scripts/provision-tailscale.sh admin@button-box-001.local
```

The helper:

1. Refuses root, malformed targets and unsupported hostnames. The Tailscale and
   device hostnames must match.
2. Installs Tailscale from its signed official Debian 13 repository if needed,
   enables `tailscaled`, and interactively authorizes an unenrolled device. No
   reusable auth key is accepted or stored.
3. Disables client auto-update, Tailscale SSH, accepted/advertised routes,
   exit-node use and the Tailscale web client. Funnel is not enabled.
4. Discovers the exact MagicDNS name, stores it only in private runtime
   configuration, and enables Tailscale Serve on HTTPS 443 to the dashboard's
   loopback listener. A conflicting existing HTTPS 443 Serve mapping stops
   provisioning rather than being replaced.
5. Holds the package for attended updates and prints a reminder to create the
   separate two-node messaging ACLs. It does not install tailnet policy.

If the box is already enrolled for messaging, rerunning the helper preserves the
node identity but reasserts this narrow support profile. Do not run it merely to
make messaging work; Serve and support SSH are optional.

Keep the LAN session open. Move the operator computer to a genuinely different
network, then test the privately printed address using ordinary OpenSSH:

```sh
ssh admin@100.x.y.z
```

`tailscale ssh` is deliberately not used. Confirm both the remote path and LAN
fallback before shipping. On an authorized support device, also open the exact
printed private URL, for example `https://button-box-001.example-tailnet.ts.net/`.
Tailscale provisions its certificate and retains the Serve mapping over reboot.
Bare tailnet IPs and unrecognized `.ts.net` origins are not accepted dashboard
browser origins. Example addresses here are placeholders; do not publish real
ones.

## Key expiry, revocation and recovery

Tailscale device keys can expire, and an expired remote box stops accepting
tailnet connections. Choose and document one policy per box:

- If an operator can reauthorize locally, retain key expiry and schedule local
  recovery before expiry.
- For a trusted unattended box, deliberately choose **Disable key expiry** on
  its Machines entry. This reduces security. Record the exception and revoke or
  remove the node immediately if the box is lost, replaced, transferred or no
  longer supported.

Do not run `tailscale up --force-reauth` over the only remote connection. If
access expires, use the local hostname/Ethernet or a household helper and
complete interactive authorization locally. Preserve the existing node identity
when possible. Replacing a Tailscale node or changing its address can invalidate
ACLs and fixed-peer configuration; review the policy and deliberately re-pair a
new generation rather than pointing an old generation at another physical box.

Before shipping and after membership/policy changes, verify that each machine is
online, key expiry has the intended setting, Tailscale SSH and Funnel are off,
no routes/exit node are advertised, auto-update is off, and private Serve works
only from the intended second support device. Revoke stale support users,
OpenSSH keys and nodes promptly. Revoking a box's node also interrupts messaging
and requires local peer/network recovery.

The repository does not install tailnet rules because public code must not
contain private tailnet identities or policy. The operator must verify the
actual rules in the admin console.

## On-demand support

During a consented support session, connect with ordinary OpenSSH and start with
bounded checks:

```sh
tailscale status --self=true --peers=false
messageboxctl services
messageboxctl status
systemctl --failed
df -h /
```

Read only logs needed for the incident. Before sharing any output, redact peer,
pair, device and message identifiers; Tailscale node IDs, account details,
MagicDNS names and addresses; pairing phrases; credentials/authentication state;
Wi-Fi details; recordings; private URLs/addresses; and raw private command or
log output. Do not copy `peer.json`, queue media, outboxes, events or legacy
quarantine into a support bundle.

Application updates remain deliberate deployments from a reviewed commit. Use
[Manifest-bounded updates](bounded-updates.md), including its one-way migration
and rollback warnings. Record the installed commit, manifest and rollback
location, and confirm disk space before deploying. Do not combine a remote
application update with an OS update unless both passed physical testing and a
local recovery path is available.

For an attended Tailscale package update:

```sh
ssh admin@100.x.y.z
sudo apt-mark unhold tailscale
sudo apt-get update
sudo apt-get install --only-upgrade tailscale
sudo apt-mark hold tailscale
tailscale version
tailscale status --self=true --peers=false
```

Keep the first SSH session open until a second connection and fixed-peer health
both succeed. Apply Raspberry Pi OS updates separately, in small reviewed
batches, while a local helper is available.

## Recovery and removal

Tailscale cannot recover power loss, failed storage, broken home Internet or a
Wi-Fi network the Pi cannot join. Before shipping, ensure someone at each
household can power-cycle the box, repeat phone Wi-Fi onboarding and connect
Ethernet when requested. If remote access fails, try the local hostname or
router address over Ethernet. Do not reset application data merely to repair
the network.

### Remove only remote support

To disable the private dashboard while retaining required messaging, run
locally:

```sh
sudo tailscale serve --https=443 off
```

Remove `MSGBOX_TAILSCALE_HOST` from `/etc/messagebox/env` and restart the active
dashboard. Remove only the support TCP 22/443 rules and stale OpenSSH
authorization as appropriate. Keep the two-box TCP 8765 rule and Tailscale
enrollment. Do not use `tailscale serve reset`, which can erase unrelated Serve
mappings, and do not log out merely to disable support.

### Decommission Tailscale entirely

Full removal stops fixed-peer messaging and is appropriate only when
decommissioning or deliberately rebuilding connectivity. Quiesce Button Box and
warn both households first. Then, with local access:

```sh
sudo tailscale serve --https=443 off
sudo tailscale logout
sudo systemctl disable --now tailscaled
sudo apt-mark unhold tailscale
sudo apt-get purge tailscale
sudo rm -f /etc/apt/sources.list.d/tailscale.list
sudo rm -f /usr/share/keyrings/tailscale-archive-keyring.gpg
```

Remove `MSGBOX_TAILSCALE_HOST` from `/etc/messagebox/env` and restart the active
dashboard if the application remains installed. Delete or expire the device in
the admin console and review its messaging/support rules. Full removal does not
remove OpenSSH keys, pair configuration, media or legacy quarantine; handle each
explicitly when transferring or retiring a box.

## Tailscale references

- [Linux installation](https://tailscale.com/docs/install/linux)
- [CLI reference](https://tailscale.com/kb/1080/cli)
- [Device key expiry](https://tailscale.com/docs/features/access-control/key-expiry)
- [Standard SSH compared with Tailscale SSH](https://tailscale.com/kb/1193/tailscale-ssh)
