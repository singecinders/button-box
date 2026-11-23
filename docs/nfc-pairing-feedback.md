# Retired historical document: runtime card-pairing feedback

> [!IMPORTANT]
> NFC/PN532 card pairing and card-based routing were removed from the current
> product. This file is retained only so old design references are not mistaken
> for current behavior. It contains no setup or acceptance instructions.

The historical design placed pairing feedback in a recipient row and used a
private enrollment-result receipt to distinguish confirmed completion from an
unconfirmed browser response. That recipient model, enrollment worker, receipt
format, physical card workflow and associated acceptance cases are all retired.
Do not purchase, wire, configure or test a reader for the current release on the
basis of this document.

Current Button Box is a voice-only, fixed two-box P2P system. Pairing uses exact
Tailscale node verification and the browser offer/join/confirm flow; it never
uses a card or old recipient mapping. See [Architecture](architecture.md),
[Installation](installation.md) and the active
[acceptance matrix](box-acceptance.md). Historical NFC case IDs are listed only
in that matrix's non-active retired section.
