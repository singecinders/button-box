# Button Box dashboard · mobile-first visual proposal

**Review artifact only.** This proposal does not change the production dashboard,
a live Button Box, device state, provisioning or deployment. The editable
prototype now uses the current fixed-peer terminology and boundaries; it remains
a mock with sample data.

Originally prepared 15 September 2026 from canonical repository
`button-box/button-box` at `57c63bb7e0129b842bce476dcc3564dd520755da`. See
[implementation evidence](implementation.md) for the separately implemented
visual system.

## Review scope

1. **Brand fit:** use a warm-paper, heavy-outline, high-contrast extension of the
   button.box language for the local caregiver dashboard.
2. **Information hierarchy:** put ready/needs attention first, followed by setup,
   recent activity and caregiver controls.
3. **Navigation:** keep five canonical routes visible on mobile: Home, Setup,
   Settings, Activity and Advanced. Pairing and voice-proof stages remain nested
   under Setup.
4. **Support identity:** keep customer-facing **Box ID** out of the prominent
   header and in a low-key support footer with Copy/manual-copy guidance.
   `BOX-DEMO` is sample prototype data, not a real assignment.
5. **Fixed-peer boundary:** show Wi-Fi, one peer box and setup/peer health. Setup
   is Wi-Fi → pair exactly two boxes → receive/play/reply proof. There is no
   contact list, default-recipient manager, card-pairing stage or video surface.
6. **Implementation boundary:** route behavior, API contracts, privacy controls,
   fail-closed generation binding and recovery semantics remain authoritative in
   production code, not in this visual proposal.

Open [`prototype.html`](prototype.html) and use its route tabs and **Preview
state** menu. Its offer phrase and household data are synthetic and nonfunctional.

## Historical screenshots (pre-P2P)

The images below are **historical design captures**. They predate the fixed-peer
product and may show retired account, recipient or card concepts. They are not
current UI documentation or acceptance evidence, and their pixels were not
rewritten during the P2P documentation update.

- [`mobile-home.jpg`](screenshots/mobile-home.jpg) · 390 × 844
- [`mobile-setup.jpg`](screenshots/mobile-setup.jpg) · 390 × 844
- [`mobile-activity.jpg`](screenshots/mobile-activity.jpg) · 390 × 844
- [`mobile-advanced.jpg`](screenshots/mobile-advanced.jpg) · 390 × 844
- [`mobile-support-footer.jpg`](screenshots/mobile-support-footer.jpg) · 390 × 844
- [`mobile-home-full.jpg`](screenshots/mobile-home-full.jpg) · 390 × 2066
- [`desktop-home.jpg`](screenshots/desktop-home.jpg) · 1280 × 800

## Evidence used

### Current canonical dashboard code

- `messagebox/onboarding/static/index.html` defines the five household routes,
  Wi-Fi stages, peer offer/join, voice proof and completion views.
- `messagebox/onboarding/static/app.js` owns state transitions, polling, loading,
  errors, focus movement, fixed-peer pairing/proof, settings revisions, activity
  queue actions and support/recovery flows.
- `messagebox/dashboard/app.py` serves the household UI and API: state, settings,
  peer pairing/health, activity/audio queues, replay, Wi-Fi change, listened
  status, ringtone, hold, trash and reinstate operations.
- `messagebox/onboarding/peer.py` owns short-lived offer/join and Tailscale node
  checks; `messagebox/peer_service.py` is the separate authenticated peer API.

### What “Play the ringtone” demonstrates

The proposal uses **Play the ringtone** and places its evidence boundary next to
the action.

- A successful response demonstrates only that `POST /api/ring` created, or
  found, the idempotent ring-request marker and returned `202 queued`.
- The button service checks that marker only while idle, then plays the selected
  ringtone through the configured speaker and flashes the lamp. A press can stop
  the ring.
- Hearing the ringtone near the identified box is a speaker/ringtone-path check.
  It does not demonstrate peer authentication, receipt, queue creation, physical
  button recording/review, durable peer-inbox ACK, played receipts or reboot
  persistence.
- Full acceptance remains the separate physical two-box proof: each box receives
  and plays a message from its current peer, then the peer durably accepts that
  box's reply. Actual listening is separate from inbox acceptance.

### Visual language

Measured from the public site on 15 September 2026:

| Role | Value | Proposed dashboard use |
| --- | --- | --- |
| Paper | `#fbf9f4` | app background |
| Ink | `#1a1a1a` | text and 2 px outlines |
| Muted | `#6f706a` | supporting copy |
| Button blue | `#5ea7ff` | product identity and primary household action |
| Signal yellow | `#ffc94d` | setup/in-progress and attention |
| Peer green | `#25d366` | connected/complete states only |
| Error | `#a13326` | blocking failure and destructive emphasis |
| Body type | Avenir Next stack | labels, body, controls |
| Display type | Futura stack | short route titles and primary status |
| Button treatment | 2 px ink border, 11 px radius, 4 px hard shadow | primary actions; reduced to 2 px pressed state |

The dashboard does not copy the website's oversized editorial layout. It keeps
the recognizable palette, condensed display type, uppercase eyebrows, outlined
pills, chunky buttons and paper-like warmth with calm operational density.

## Proposed component system

| Component | Purpose | Variants and states |
| --- | --- | --- |
| `AppHeader` | persistent product identity and current health | online, setup, attention; no physical identifier in the header |
| `PrimaryNav` | five stable caregiver destinations | current, idle, keyboard focus; bottom-fixed on small screens |
| `HeroStatus` | one plain-language household answer | ready, setup in progress, needs attention, unavailable |
| `StatusTile` | Wi-Fi, fixed peer and runtime/setup health | checking, paired/reachable, degraded, attention, unknown |
| `TaskRow` | required/optional setup progress | complete, to do, active, blocked, optional |
| `ChoiceCard` | large touch-friendly settings choice | default, selected, disabled, saving, error |
| `Notice` | privacy, safety, recovery or non-blocking warning | neutral, success, attention, danger |
| `ActionButton` | explicit state-changing or recovery action | primary, secondary, quiet, danger; busy and disabled |
| `PairingStage` | create/copy an offer or join with a phrase | unpaired, offer active, joining, paired, expired/error |
| `VoiceProof` | current-generation receive/play/reply evidence | testing, partial, complete; no listened-overclaim |
| `ActivityRow` | content-free interaction outcome | new message, reply, accepted, played, attention |
| `AudioMessageCard` | queue playback and state transition | queue, history, hold, trash; loading/claimed/conflict/error |
| `SettingsSection` | progressive grouping without capability loss | recording, after-listening, duration, ringtone/volume, arrival, quiet hours |
| `TechnicalDetails` | local support details inside Advanced | hostname/software revision; not a substitute for Box ID |
| `SupportFooter` | low-priority identity and recovery guidance | sample/persisted Box ID boundary and Copy result |
| `InlineStatus` | announce async feedback next to an action | loading, saved, queued, retryable error, revision conflict |
| `Skeleton` | retain layout during fetch/poll | tiles, rows, cards; never real data |

## Route and view inventory

### Canonical routes

| Route | Existing capabilities to preserve | Proposed presentation | Required states |
| --- | --- | --- | --- |
| `#home` | Wi-Fi/peer/runtime status, setup attention, shortcuts, ring request | hero, three status tiles, useful actions, ringtone evidence boundary | loading, ready, setup, degraded peer, ring queued/error, fetch error |
| `#setup` | required Wi-Fi, exactly-two-box pairing and voice proof; optional personalization; resumable progress | checklist with saved-state copy | loading, complete, active, attention, blocked, route/API error |
| `#settings` | recording mode, after-listening, max duration, ringtone/volume, arrival and quiet hours/time zone; revisioned save | grouped cards, sticky mobile Save, explicit dirty/saved state | loading, loaded, dirty, saving, saved, invalid, API error, revision conflict |
| `#activity` | content-free totals/timeline, queued audio/history, hold, trash, reinstate and replay | privacy notice, compact totals, interaction feed and message sections | loading, no setup, empty, populated, playing, moving, claimed conflict, retryable error |
| `#advanced` | no-login disclosure, runtime/software/peer health, peer management and Wi-Fi rollback | technical health first, then guarded recovery; Box ID stays in footer | loading, setup/runtime, peer degraded, Wi-Fi changing/recovered/failed, confirmations |
| `#continue` | resume the exact onboarding phase | same state components as the relevant nested stage | every setup phase; no invented fallback |

### Nested rendered views/state machine

| View ID | Trigger/meaning | Must preserve |
| --- | --- | --- |
| `home-view`, `setup-view`, `settings-view`, `activity-view`, `advanced-view` | canonical routes | the capabilities above, safe errors and current navigation |
| `wifi-view` | `WIFI_SELECT` | scanning/manual network entry, protected/open choice, setup URL copy and validation |
| `checking-view` | Wi-Fi connecting/associated | progress without false completion and reconnect guidance |
| `failed-view` | association/Internet failure | distinct safe copy, recheck, choose network and start-over behavior |
| `peer-view` | unpaired/paired peer management | one fixed peer, offer/join actions, deliberate unpair and no fallback route |
| `offer-view` | active short-lived offer | sensitive one-time phrase, copy/cancel/expiry and matching offer handle |
| `join-view` | joining the other box | bounded phrase input, safe errors, join plus confirmation |
| `voice-test-view` | current pair is testing | received → played → replied proof, live polling and physical steps |
| `voice-success-view` | local proof complete | confirmed scope only and setup/runtime-appropriate next action |
| `complete-view` | onboarding handoff accepted | messaging-active claim only after accepted backend completion |
| global `page-error` | request/state error | assertive safe copy and retry without losing context |

Dynamic states include Wi-Fi scanning/results/errors; pairing busy, expired,
mismatched generation and temporary failure; voice-proof polling; settings
last-valid fallback and revision conflict; activity setup-gating, unavailable
audio and destination conflicts; and background refresh without focus theft.

## Accessibility and privacy acceptance

- Preserve one semantic `main`, labelled navigation, route-level `h1`,
  fieldsets/legends, associated labels and native controls.
- Move focus only when the view changes, not on background polls. Keep tap
  targets at least 44 × 44 CSS px and navigation keyboard accessible.
- Status is never color-only. Use `aria-current`, appropriate live regions and
  `role="alert"` only for blocking failures.
- Maintain visible focus outlines, `prefers-reduced-motion`, 200% zoom and a
  usable 320 px single column without horizontal page scrolling.
- Do not expose pair/device/message identifiers, Tailscale node IDs or addresses,
  long-term secrets, raw private logs or unrestricted audio. A pairing phrase is
  shown only for its deliberate short-lived task and must still be treated as
  sensitive.
- Error and empty states keep the relevant recovery action next to the
  explanation.

## Deliberate boundaries

- The prototype uses sample data and calls no device API. `BOX-DEMO` proves only
  footer placement/copy presentation; production identity behavior is defined in
  [Dashboard support identity](../../dashboard-identity.md).
- Keep assets local and compatible with the same-origin CSP; do not add webfont
  dependencies.
- Implementation should preserve endpoint contracts, current-generation binding,
  durable ACK semantics and fail-closed routing rather than infer behavior from
  the mock.
- Production acceptance needs focused unit/UI contracts plus real two-Pi Wi-Fi,
  Tailscale direct/relayed, firewall, audio, physical-button, migration and
  recovery verification. A rendered proposal is not device acceptance.

## Recommended implementation slice

1. Add design tokens/shared primitives behind existing markup and state.
2. Restyle Home, global navigation, notices, status tiles, buttons, forms and
   focus states without API changes.
3. Validate 320/390/768/desktop layouts, keyboard and reduced-motion behavior.
4. Migrate Setup, peer and voice-proof views in small groups with state tests.
5. Migrate Settings, Activity and Advanced while preserving queue/replay identity,
   recovery behavior and the support-identity contract.

No production work should start until the applicable review gate is cleared.
