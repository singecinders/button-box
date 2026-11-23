# Button Box acceptance run

Copy this file for each unit or explicitly identified disposable qualification
run. Keep private evidence in the operational system; public files contain only
sanitized references. Use the active **Matrix** section of
[the canonical matrix](box-acceptance.md), never its retired historical IDs.

## Run identity

- Run ID:
- Unit inventory ID (or disposable qualification unit/pair IDs):
- Related per-unit/qualification run IDs, when evidence is shared:
- Hostname (private operational hint; do not infer identity from it):
- Hardware revision and fitted current audio/GPIO options:
- Matrix revision:
- Deployed code revision / PR:
- Tested code revision (must equal deployed):
- Unit configuration revision:
- Tested configuration revision (must equal unit configuration):
- Started / completed (ISO 8601 with timezone):
- Operator:
- Physical locations/test networks (sanitized labels only):

A qualification reference does not replace physical checks on a shipping unit.
Conversely, destructive fault, migration and rollback evidence belongs on the
identified disposable qualification pair, not on the only household copy.

## Results

| Case ID | Status | Evidence layer | Timestamp | Sanitized evidence reference | Defect / PR | Notes |
|---|---|---|---|---|---|---|
| BB-BUILD-01 | Not run | PHYSICAL | | | | |
| BB-PEER-01 | Not run | TEST+UI+API+PHYSICAL | | | | Record offer/join roles without phrases or node IDs. |
| BB-P2P-02 | Not run | TEST+PHYSICAL+LOG | | | | Record durable ACK/dedup outcome, not message IDs. |
| BB-P2P-03 | Not run | TEST+PHYSICAL+LOG+ACOUSTIC | | | | Separate durable ACK, cue and played receipt. |
| BB-P2P-05 | Not run | TEST+PHYSICAL+LOG | | | | Name each injected commit/ACK/playback window. |
| BB-TAILNET-01 | Not run | TEST+PHYSICAL+LOG | | | | Record `direct`, `DERP` or `peer-relay` only when privately observed. |
| BB-TAILNET-02 | Not run | TEST+PHYSICAL+LOG | | | | Record third-node/support denial and 8766 removal. |
| BB-MIGRATE-01 | Not run | TEST+PHYSICAL+LOG | | | | Disposable fixture; record preservation/quarantine classes only. |
| BB-PERSIST-03 | Not run | PHYSICAL+API+LOG | | | | Cold reboot and fresh exchange in both directions. |

Replace/extend these example rows with **one row for every active matrix case**.
Use only `Passed`, `Failed`, `Blocked`, `Inconclusive`, `Not run` or `Not fitted`.
`Not fitted` has no applicable current case and cannot produce a ready run;
there is no legacy NFC feature exception. Never collapse a partial evidence
layer into an unconditional pass. `Blocked`/`Not run` is required when a direct
or relay path, physical device or fault window was not actually exercised.

## Sanitized evidence rules

- A reference points to private, access-controlled evidence such as
  `acceptance/RUN-ID/BB-P2P-03`; it is not a public URL or raw log dump.
- Keep timestamps, pass/fail outcomes, bounded acoustic measurements, the
  injected failure window and the privately observed direct/relay classification.
- Omit pair/device/message identifiers, Tailscale node IDs and addresses,
  MagicDNS names, pairing phrases, credentials, Wi-Fi names/passwords, audio,
  private URLs, recordings and unrestricted command/log output.
- Do not attach room audio merely to prove a cue. Follow the bounded capture and
  deletion procedure in [acoustic acceptance](acoustic-acceptance.md).
- A send-cue observation means durable peer-inbox ACK, not listened. Actual
  playback and its separate played receipt need their own evidence.
- Historical companion revocation, where applicable, is a separate manual
  operator attestation; neither migration nor rollback proves it.

## Validator JSON

Convert the completed run to JSON with these exact revision/evidence fields.
This is a skeleton, not a complete or passing run:

```json
{
  "run_id": "RUN-YYYY-NNN",
  "unit_id": "INVENTORY-OR-QUALIFICATION-ID",
  "matrix_revision": "EXACT_MATRIX_COMMIT",
  "deployed_code_revision": "EXACT_DEPLOYED_COMMIT",
  "tested_code_revision": "EXACT_DEPLOYED_COMMIT",
  "unit_configuration_revision": "EXACT_UNIT_CONFIG_REVISION",
  "tested_configuration_revision": "EXACT_UNIT_CONFIG_REVISION",
  "started_at": "YYYY-MM-DDTHH:MM:SSZ",
  "tester": "OPERATOR-ID",
  "features": {},
  "cases": [
    {
      "id": "BB-P2P-03",
      "status": "Not run",
      "evidence": [],
      "evidence_ref": "acceptance/RUN-YYYY-NNN/BB-P2P-03"
    }
  ]
}
```

For a `Passed` row, `evidence` must contain every token in that active case's
Required evidence cell and `evidence_ref` must be non-empty. Unknown, duplicate,
missing and retired IDs are rejected. No `features` value makes an active P2P
case optional.

Validate before delivery:

```sh
python3 scripts/dev/validate_acceptance_run.py RUN.json \
  --expected-matrix-revision EXACT_MATRIX_COMMIT
```

## Completion accounting

- Active matrix cases:
- Passed at every required layer:
- Failed:
- Blocked:
- Inconclusive:
- Not run:
- Acceptance decision: `Accepted` / `Not accepted`
- First unmet required case:
- Follow-up owner and next action:
- Physical scenarios explicitly still unverified:

The status totals must equal the number of active matrix cases. `Accepted`
requires validator output `READY FOR DELIVERY`, no unmet case, matching deployed
and tested revisions, and honest separation of host, live-revision, physical and
acoustic evidence.
