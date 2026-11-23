# Contributing to Button Box

Button Box is an open-source, screen-free voice messaging device for families.
The current product exchanges voice notes between one fixed pair of boxes over
Tailscale. Contributions are welcome — bug reports, docs fixes, features and
hardware notes. This file describes the bar for getting a change merged.

## The one rule

**Nothing lands in `main` that isn't tested.** `main` is the branch people build
real boxes from. CI runs `make check` on every PR, and anything that touches
hardware behavior must also be validated on real hardware before merge.

## Pull requests

1. Fork the repo, create a branch, open a PR against `main`.
2. Keep PRs small and focused. A 1,300-line PR covering five features will be
   sent back and asked to split — small PRs get reviewed in days, big ones
   stall for weeks.
3. **Tests:** behavior changes need tests. CI must be green before merge, no
   exceptions.
4. **Hardware/deployment-touching changes** (button handling, audio, GPIO,
   install scripts, power behavior, peer transport, Tailscale/firewall or
   migration): say how they were tested in the PR description — hardware model,
   software version, commands/scenarios and observed results. P2P changes need
   the applicable real two-Pi, direct/relayed path and reboot checks; a host
   test is not a substitute. If you cannot test on hardware, say so; a
   maintainer will add the `needs-hardware-test` label and run it on the bench.
   It merges after that.
5. **Docs-only PRs** (README, guides, comments): fast lane — review and merge,
   no hardware needed, but do not claim physical verification that was not done.

One maintainer review is required before merge, and review comments must be
resolved. Draft PRs are fine for early feedback — mark them ready when they're
actually ready.

## Issues

Good bug reports get fixed fastest. Include:

- Box model (for example Pi 3 A+ or Pi 4) and software version/commit
- What you expected versus what happened
- Steps to reproduce with synthetic data
- Relevant trimmed logs only after redaction

Never include peer/pair/device/message identifiers, Tailscale node IDs or
addresses, pairing phrases, credentials/authentication state, Wi-Fi details,
legacy NFC identifiers, recordings, private URLs/addresses or raw private
command output. Do not attach pair configuration, queues, outboxes, events or
legacy quarantine.

Feature requests: describe the problem you're solving, not just the solution.
"If we had X, then Y would work" beats "add X". Preserve the one-peer,
fail-closed, voice-only product boundary unless a separate architecture review
explicitly changes it.

## Triage

Issues and PRs are triaged weekly. If yours goes quiet for more than a week, a
polite ping is welcome — things slip, pings don't offend.

## Code of conduct

Be kind. We're building something for families — act like it. Assume good faith,
disagree on the merits, and remember there's a human on the other side of every
issue.
