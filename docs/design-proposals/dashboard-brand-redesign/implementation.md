# Implemented household dashboard

The visual system was implemented on 16 September 2026 (Europe/Lisbon), based on
`0845e57` on main. The editable [prototype](prototype.html) remains a design
reference. The actual dashboard uses shared HTML, CSS and JavaScript, not the
prototype's mock state machine. Current product behavior is fixed two-box P2P;
the design artifacts do not define transport behavior.

## Delivered visual/system behavior

- Warm-paper button.box palette, outlined cards/buttons and local font stacks.
- Five routes with a sticky desktop rail and fixed mobile bottom navigation,
  including safe-area spacing. Nested setup/pairing views retain their parent tab.
- Home Wi-Fi/peer/setup status, explicit attention notice and **Play the
  ringtone** with request-only feedback. A ringtone does not verify messaging.
- Support footer with Box ID and Copy/manual-copy fallback, with no identifier in
  the prominent header.
- Optional read-only inventory identity for both servers. No sample ID is
  installed; missing/invalid identity displays **Not assigned**. See
  [assignment and recovery](../../dashboard-identity.md).
- Current fixed-peer offer/join, generation-matched voice proof, settings
  revisions, queued audio/history and recovery actions in the canonical handlers.

## Historical implementation-time verification

The following evidence belongs to the original visual implementation, not the
later P2P migration. It is retained as historical design evidence and was not
rerun or extended by this documentation-only update:

- At that revision, `make check` ran 320 Python tests and 16 JavaScript tests,
  plus Python/shell syntax, Ruff, ShellCheck and frontend accessibility lint.
- Tests covered identity validation, both API state contracts, missing/invalid ID
  UI, copy success/failure, readiness, request-only ringtone semantics and
  focus/scroll regressions.
- All five main routes at 320 px had document width exactly 320 px, one visible
  view and the matching current nav item.
- Synthetic settings/route/copy/error previews exercised their then-current UI;
  onboarding Wi-Fi rendered with a synthetic network and no live connection.
- Desktop/mobile screenshots were reviewed, with no console warnings/errors on
  the final runtime preview.

These historical results do not establish current P2P behavior. Run the current
`make check` and current UI contracts independently.

### Reproduce the local preview

```sh
python3 scripts/dev/dashboard-preview.py
python3 scripts/dev/dashboard-preview.py --port 8791 --state attention
python3 scripts/dev/dashboard-preview.py --port 8768 --state setup
```

Open the printed loopback URL. The helper uses synthetic sample data only,
including a sample Box ID, labels, counts/timestamps and an in-memory settings
mock. It never connects to a Pi, tailnet or inventory system. Mutations are not
backend integration evidence. Stop the process to discard mock settings. Ports
may be changed if occupied.

### Historical screenshots (pre-P2P)

These actual-app captures are **historical pre-P2P design evidence**. They may
contain retired account, recipient or card concepts and are not current UI
documentation. The images were not edited during the P2P documentation update.

| Screen | Historical screenshot |
| --- | --- |
| Home, 390 × 844 | [Mobile Home](screenshots/implemented-mobile-home.png) |
| Support footer, 390 × 844 | [Footer](screenshots/implemented-mobile-footer.png) |
| Settings, 390 × 844 | [Settings](screenshots/implemented-mobile-settings.png) |
| Setup, 390 × 844 | [Setup](screenshots/implemented-mobile-setup.png) |
| Activity, 390 × 844 | [Activity](screenshots/implemented-mobile-activity.png) |
| Advanced, 390 × 844 | [Advanced](screenshots/implemented-mobile-advanced.png) |
| Needs attention, 390 × 844 | [Attention](screenshots/implemented-mobile-attention.png) |
| Onboarding Wi-Fi, 390 × 844 | [Wi-Fi](screenshots/implemented-mobile-wifi.png) |
| Home, 1280 × 900 | [Desktop Home](screenshots/implemented-desktop-home.png) |

## Remaining gates

No live device was accessed, configured, deployed or rung for the original visual
work, and this documentation update adds no physical evidence. After an
authorized current-candidate install:

1. Reconcile/install the real unit's inventory ID and verify its footer/Copy on
   setup and runtime interfaces, including reboot/reset. Reimage restoration is
   manual.
2. Test actual phone browser/captive-portal layouts, clipboard behavior and
   narrow/large-text rendering on the household network.
3. Verify ringtone audio/lamp separately, then run both boxes through Tailscale
   offer/join, receive → play → record → review → durable peer-inbox acceptance,
   actual playback/played receipt, generation isolation and settings persistence.
4. Exercise direct and relayed paths honestly, peer firewall/ACL separation,
   Wi-Fi recovery and cold reboot. Local tests and screenshots are not physical
   or household acceptance.
