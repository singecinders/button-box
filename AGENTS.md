# Development Guidelines

Keep changes simple, direct, and maintainable. The goal is working software that is easy to understand, not code that demonstrates cleverness.

## Approach

- Make the smallest correct change in the existing area of the codebase and avoid unrelated cleanup.
- Prefer the standard library, plain functions, and plain data structures.
- Do not add frameworks, service or repository layers, base classes, dependencies, or configuration without a concrete need.
- Keep orchestration readable. Extract code when it is reusable, independently testable, or makes a complicated invariant clearer.
- Use concise domain names and straightforward control flow.
- Do not add backward-compatibility code without a concrete need. Persisted data on deployed devices, published interfaces, and explicit requirements count; hypothetical future users do not.
- Comments should explain safety constraints, ordering, or intent rather than restating the code.

## File Placement

Put code where its purpose is obvious:

- Runtime Python belongs in `messagebox/`.
- Developer-only scripts belong in `scripts/dev/`.
- Operator commands belong in `scripts/commands/`.
- Installation helpers belong in `scripts/install/`.
- Service definitions belong in `systemd/`.
- Configuration and templates belong in `config/`.
- Tests belong in `tests/` and should follow the existing module-oriented naming.

Do not put temporary tooling or one-off scripts in production paths or the repository root. When adding a runtime file, update the explicit allowlists in `scripts/setup.sh` and `scripts/provision.sh` as needed. When adding a bounded-release file, also reconcile `scripts/dev/release-manifest.py` and `scripts/install/bounded_update.py`.

## Correctness And Safety

- Preserve fail-closed fixed-peer routing. Each job and inbound sidecar is bound to exactly one pair ID, local/peer device direction and pairing generation. Never fall back to a contact, recent sender, default recipient, hostname, inventory label or replacement peer.
- Treat unpair/re-pair as a new generation. Old outbox jobs, requests, receipts and replay identities must not become valid for a new peer.
- A successful voice ACK means durable playable-inbox publication and its deduplication record, not that anyone listened. Played receipts are separate durable jobs. Never retry an accepted message because its local send cue fails.
- Preserve atomic writes, fsync ordering, file locks, sidecar-before-WAV publication, ownership, permissions, redaction, bounded subprocesses and crash recovery.
- Keep external side effects explicit. Treat peer requests/ACKs, filesystem transitions, hardware access, tailnet policy, firewall changes and systemd operations as failure boundaries.
- Keep hardware, network and subprocess boundaries injectable when tests need control over them.
- Do not expose pair/device/message identifiers, Tailscale node IDs or addresses, pairing phrases, credentials, audio, Wi-Fi details, private command output or unrestricted logs in public APIs, routine logs or issue reports.
- Respect the fixed Raspberry Pi paths, service users, runtime/onboarding separation, no-login dashboard boundary and read-only root gates unless the task explicitly changes that architecture.
- The current product is two-box voice-only P2P. Do not reintroduce external messaging accounts, multi-recipient routing, card-based routing or video. Historical release notes and design captures may describe retired behavior only when clearly labeled historical.

## Migration And Deployment

- The legacy cutover is one way. Preserve only valid current-generation P2P jobs, media/sidecars, events and onboarding/proof state under the selective migration rules; quarantine legacy or ambiguous state in the root-owned mode-0700 quarantine.
- Never infer a fixed peer from a legacy recipient identifier, card UID, phone number, hostname or `BOX-n` label. Pairing requires the browser offer/join and Tailscale node verification.
- Bounded rollback restores only its recorded software/selector/managed-unit surface. It must not restore quarantine, re-enable retired services, delete current P2P state, or claim to undo legacy migration. Check that the restored P2P build can read preserved state.
- Tailscale is required for messaging but optional for support SSH/Serve. Keep two-node TCP 8765 and temporary 8766 ACLs distinct from support TCP 22/443 rules. Support computers never receive peer-port access; Funnel and Tailscale SSH stay disabled.
- Test and document direct and DERP/peer-relay behavior honestly. Delivery through a relay is valid, but must not be reported as direct.
- Check setup/provision allowlists, bounded-update mappings, systemd dependencies/sandboxes, root-only paths, and both peer and onboarding firewall inputs whenever deployment inputs change.

## Testing

- Add focused tests that protect changed behavior and realistic failure boundaries, including restart, lost-ACK idempotency, generation/source rejection, selective migration and crash recovery when relevant.
- Cover Tailscale identity/address validation, peer and onboarding nftables rules, firewall-before-receiver dependencies, provisioning/migration allowlists and support/messaging ACL separation in the appropriate synthetic tests.
- Prefer a few clear contract tests. Avoid trivial implementation-detail, repetitive, or coverage-only tests.
- Keep normal tests independent of credentials, network access and physical hardware.
- Run `make check` before considering a change complete.
- State clearly when physical two-Pi pairing, direct/relayed Tailscale delivery, firewall/ACL, audio, GPIO, Wi-Fi, migration, bounded rollback or cold-reboot verification is still required. Host tests are not physical P2P acceptance.

## Documentation

- Update operator or architecture documentation when behavior, installation, configuration, migration or recovery procedures change.
- After a major code or architecture change, audit related documentation for stale claims, commands, paths and recovery steps. Keep current-product documentation on fixed-peer P2P; label rather than rewrite genuinely historical artifacts.
- Keep supported environment settings documented in `config/env.example`; do not scatter undocumented environment variables through the code.
- Do not claim physical verification that was not performed. Separate repository checks, rendered previews, service status and real two-box acceptance in documentation and release notes.
