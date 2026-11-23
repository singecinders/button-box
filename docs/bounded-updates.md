# Manifest-bounded updates

Use the bounded updater for a reviewed application release on an existing Button
Box. It installs only paths named by the release manifest, preserves the current
boot mode and private P2P state, records the installed release identity, and
retains a local root-only rollback of the bounded software surface. It does not
run general setup/provisioning or back up the whole device.

This procedure does not identify a physical box, transfer a package, authorize a
deployment, or prove two-box messaging. Resolve the target and release through
the applicable operating process first.

## Prepare the release source

From the exact reviewed commit, run repository checks and write its installed-
file manifest into the package:

```sh
make check
python3 scripts/dev/release-manifest.py >release-manifest.json
```

Package the source tree without credentials, device data, logs, caches,
quarantine or generated private media. Keep the manifest next to that extracted
tree on the device. Its `commit`, `version`, paths and SHA-256 hashes are update
inputs. Verify any outer archive checksum before extraction.

Extract into a new root-owned staging directory. The source root, manifest,
every source file and every directory between them must be root-owned and not
writable by group or other users. Preserve the generator's `0755` mode:

```sh
sudo install -d -o root -g root -m 0700 /var/lib/button-box-update/RELEASE
sudo tar --extract --gzip --no-same-owner \
  --file button-box-release.tar.gz \
  --directory /var/lib/button-box-update/RELEASE
```

The updater refuses user-owned or writable staging because it loads the checked
migration modules as root. It validates every source, destination, hash,
duplicate, existing destination type, the complete canonical manifest, the
boot-mode migration and the required P2P migration before stopping a managed
unit or installing a candidate file. Adding an installed release file requires
updating the canonical release-manifest mapping, the bounded-updater mapping,
and the setup/provisioning allowlists as applicable.

## One-way legacy cutover

**Applying the P2P release is not a reversible conversion of a legacy box.** Do
not use it as an experiment on the only copy of old data. Make any separately
approved private backup before starting, use a spare migrated box for acceptance,
and keep local recovery access. The bounded backup is not a legacy-state backup.

Both `scripts/setup.sh` and bounded `apply` run the checked P2P migration before
starting the new implementation. Bounded apply creates its software backup,
stops managed active units, then invokes the staged migration. The migration
preflights fixed paths and object types, retires legacy units before filesystem
mutation, removes their enablement/runtime files, scrubs retired client
assignments from `/etc/messagebox/env`, and reloads systemd. It never invokes
the old client or performs a server-side account logout.

### Selective preservation

Migration does not blindly delete or blindly retain the runtime trees:

- Migration uses `peer.json` as the generation authority only when it can read
  the current pair ID and distinct local/peer device IDs; normal runtime applies
  the full configuration schema. Valid version-2 voice outbox jobs are retained
  only when their schema, job/audio names and digest fields are valid and their
  pair ID, local origin and sole recipient match that current generation.
  Invalid jobs, stale-generation jobs, loose files and interrupted auxiliary
  writes are quarantined.
- Queue media in the playable, in-flight, hold, trash, played and incoming areas
  is retained only with a valid `p2p-v1` sidecar for the same generation and
  exact direction. Invalid/orphaned media and sidecars are quarantined together.
  The normal played-history lock is retained.
- `events.jsonl` is filtered line by line. Valid current-generation P2P events
  and valid unscoped events remain; malformed, legacy-routing and
  wrong-generation lines are removed from the active log. The original log is
  quarantined when filtering is needed, and interrupted filtered staging is
  recovered safely on rerun.
- Valid P2P Wi-Fi/onboarding `state.json` remains; invalid or legacy onboarding
  state is quarantined. The fixed voice request is retained only when its exact
  request and generation-matched peer proof validate; otherwise that request is
  quarantined. The peer-proof file itself, current peer inbox records,
  played-receipt state and other P2P state outside the retired paths remain in
  place.
- Legacy authentication, contact/routing, polling/receipt and pairing stores
  move to quarantine. No JID, card UID, phone number, hostname, display label or
  `BOX-n` value is mapped to a peer identity. Only the browser offer/join flow
  can establish the fixed peer.

Quarantine is a new timestamped directory below
`/var/lib/messagebox-legacy/`, root-owned mode 0700, with root-owned mode-0700
parents. Moved paths retain their fixed relative layout for authorized local
inspection. Migration does not publish, automatically restore or securely erase
that material. Do not copy it into support bundles; arrange deliberate local
review and disposal under the household's data-retention policy.

For boxes that historically used a WhatsApp primary phone and linked companion,
revoking that old companion is a **manual operator step on the primary phone**
(Linked devices). Current P2P setup does not install a companion. Migration does
not contact the account, revoke the server-side link, or prove revocation was
completed.

### Cutover and rollback semantics

The migration's moves, filtering, retired-file deletion and unit retirement are
outside the bounded rollback surface. Automatic or explicit rollback therefore:

- restores only the recorded candidate program files, permissions, selector
  links and managed unit state;
- does **not** move quarantine back, restore the original unfiltered event log,
  recreate retired runtime/unit files, re-enable legacy services, or make the
  old product usable again;
- does **not** undo a valid current P2P generation or restore legacy routes; and
- does **not** delete or roll back valid current-generation P2P jobs, media,
  inbox/deduplication records, played receipts, onboarding state, pair identity,
  Tailscale enrollment or ACLs. P2P state created after the update also remains
  after a later rollback.

Consequently, rollback between P2P releases still requires a reviewed
compatibility check: preserved current state must be readable by the restored
P2P build. Revalidate the exact pair, service/firewall state, pending outbox and
two-way delivery after rollback. Never interpret rollback success as permission
to restart retired services.

## Apply

Choose a new backup directory under the device's root-only backup area, then run
from the extracted source tree:

```sh
sudo python3 /var/lib/button-box-update/RELEASE/scripts/install/bounded_update.py apply \
  --source-root /var/lib/button-box-update/RELEASE \
  --manifest /var/lib/button-box-update/RELEASE/release-manifest.json \
  --backup-dir /var/backups/button-box/RELEASE-UTC_TIMESTAMP
```

The transaction records prior candidate bytes, modes, ownership, boot-mode
marker/legacy selector links, and managed units' enabled/active states. It does
not copy `/etc/messagebox`, `/var/lib/messagebox` or
`/var/lib/messagebox-onboarding`; those trees and the selective migration are
not file-rollback data. Retired legacy targets are excluded from candidate
installation and backup restoration.

The checked boot migration removes legacy selector links and enables the
reconciliation path without changing the setup marker. Only previously active
managed units are restarted, apart from the reconciliation path and required
dependency closure: an active peer receiver requires its firewall, and active
setup portals require the pairing worker. Units start individually in fixed
order with dependency expansion suppressed, and the updater verifies the exact
intended active set. A failure after the first managed-runtime mutation invokes
the bounded rollback described above; it cannot reverse the one-way migration.

Apply and rollback share one nonblocking root-owned update lock. A concurrent
operation fails before inspecting/changing release state, and automatic rollback
keeps the apply lock throughout recovery.

On success, `/opt/messagebox/release.json` records the manifest version, exact
commit and manifest SHA-256. Compare it with the retained manifest and verify
installed hashes. These are software facts, not physical button, GPIO, audio,
Wi-Fi, Tailscale/firewall, pairing, direct/relayed delivery or cold-reboot
acceptance.

## Verify update or rollback

On both boxes, keep services quiescent during the operation, then check:

1. The intended release record/hashes, boot mode, enabled components and the
   peer firewall before the peer receiver.
2. The same fixed pair generation and no unexpected new pending failures. Old-
   generation work must not appear on a replacement peer.
3. Dashboard peer health and one new receive/play/reply exchange in each
   direction. Confirm durable-inbox acceptance separately from actual playback
   and its played receipt.
4. The real Tailscale path using private `tailscale ping`/status evidence. Accept
   a working DERP/peer-relay path as relayed; do not require or claim direct
   delivery when it was relayed. Test both direct and relayed paths where the
   acceptance plan requires them.
5. Offline retry/lost-ACK deduplication, reboot recovery, queue/history/replay
   identity, and no resend after a cue failure.
6. Two-node TCP 8765 ACLs, no support-computer peer-port access, and removal of
   TCP 8766 after pairing.

Tailscale path selection is runtime environment state, not something apply or
rollback rewinds. Rollback validation must again record the actual direct/relay
path and messaging result rather than reusing pre-update evidence.

## Roll back deliberately

Keep the backup directory unchanged and use the same updater family:

```sh
sudo python3 /var/lib/button-box-update/RELEASE/scripts/install/bounded_update.py rollback \
  --backup-dir /var/backups/button-box/RELEASE-UTC_TIMESTAMP
```

Rollback validates backup records, fixed allowed paths and stored hashes before
stopping managed units. It restores prior files, removes candidate files that
were absent, restores the marker/selector links, reloads systemd, then restores
recorded managed enablement and active units. It does not restore private state
or retired legacy services, as detailed above.

A power cut or forced termination can prevent automatic rollback. Keep the
original staging tree and completed backup. After access is restored, run the
explicit rollback before retrying an interrupted update, then repeat release,
boot, service and two-box verification. An interrupted process is not a
successful installation, and a bounded rollback is not a legacy-migration undo.
