# European speaker enclosure · EU S15

Reusable enclosure for **two 86 × 80 × 102 mm speakers** and the 62.5 mm square replacement microphone. S14 uses separate front apertures, low alignment guides and a central divider for the speaker pair. S15 reverses the microphone cradle so it opens from the front of the lid rather than toward the rear case wall. The physical parts have no engraved numbers.

![EU S15 dual-speaker enclosure](review.png)

## Files

| Purpose | File |
| --- | --- |
| Editable assembled enclosure | [assembly.step](exports/assembly.step) |
| Separate solids in assembly coordinates | [base.step](exports/base.step), [lid.step](exports/lid.step), [microphone-floor.step](exports/microphone-floor.step) |
| Solids oriented for printing | [base-print.step](exports/base-print.step), [lid-print.step](exports/lid-print.step), [microphone-floor-print.step](exports/microphone-floor-print.step) |
| Matching print meshes | [base-print.stl](exports/base-print.stl), [lid-print.stl](exports/lid-print.stl), [microphone-floor-print.stl](exports/microphone-floor-print.stl) |
| Parametric CAD | [source/build.py](source/build.py), [source/front.py](source/front.py), [parameters.json](parameters.json), [rear-sketches.json](rear-sketches.json) |

Use the base, lid and microphone-floor `*-print` parts for slicing in millimeters. The base floor, lid roof and microphone-floor underside lie on Z=0; the lid interior faces upward. `assembly.step` is a review assembly, not another printable part. Material: PLA. Slice for the actual printer and inspect the toolpath before printing; no machine-specific G-code is included.

## Dual-speaker layout

Each speaker is modelled as an **86 mm wide × 80 mm deep × 102 mm high** plain envelope. Their centres are X=-45 mm and X=+45 mm, producing two separate front apertures. Including the central divider and fitting gaps, the pair spans X=-88…88 mm.

The divider is a **2 mm low wall**, with **1.0 mm nominal clearance** between it and each speaker. Matching outer guide walls are 2.4 mm thick and also have 1.0 mm speaker clearance. All three walls occupy Y=-82.9…-28.9 mm and rise 10 mm above the speaker seat. The divider prevents the speakers touching and helps alignment; double-sided tape provides the main retention. Verify tape thickness and engagement with the speakers' actual lower corners.

The speaker pocket is **81.2 mm deep**, giving 1.2 mm total depth allowance. Nominal roof clearance is **1.4 mm**. One rear support block lies under each speaker. The old central upper ledge/ramp and printable front transition are removed because they do not fit the compact tall-speaker layout.

Nominal base size is **247 × 160 × 22.5 mm**. Lid size is **247.5 × 160 × 100.9 mm**, giving an assembled height of **108.4 mm**. Check print-bed and build-height capacity before slicing.

## Relocated microphone

The 62.5 × 62.5 × 20 mm microphone remains in a cradle with 0.6 mm side clearance and 0.5 mm roof clearance. Its centre is **Y=20 mm**, behind the speakers and above the Raspberry Pi bay. In S15 the opening faces the front of the lid (negative Y) and the stop wall faces the rear. Slide the microphone in from the front while the lid is removed and before installing the speakers; the rear case wall no longer blocks insertion.

A separate **63.7 × 63.7 × 0.4 mm** plate fills the nominal cradle opening and rests on the existing side ledges beneath the microphone. It consumes 0.4 mm of the roof allowance, leaving **0.1 mm nominal clearance** above the microphone without changing the lid. Slide the plate in from the front, then install the microphone on top of it. The exact nominal fit, insertion friction and thin-plate flexibility need a physical test print before final assembly.

The three sound slots move to **Y=36, 40 and 44 mm**, behind a legacy reader-shaped roof outline retained only for enclosure compatibility. Their lengths remain 42, 48 and 42 mm, each 2 mm wide. The cradle crosses the internal front/rear construction boundary and is generated in both halves before joining.

Pi/HAT height, microphone cable routing, speaker cable routing and acoustic performance all need physical verification. The existing central floor cable opening is retained, but its suitability for two speakers is unverified. Fit or use of a legacy NFC reader is not evaluated or supported by the current product.

## Rebuild

Run from this directory with Python 3.11 or 3.12:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
uv run .venv/bin/python source/build.py
```

The build regenerates STEP, print STL and [geometry checks](verification/geometry.json). CadQuery constructs analytic solids from dimensions and line/arc profiles; it does not wrap an STL mesh in STEP. Rear profiles remain parametrically widened without scaling their corner arcs.

Axes: X across the front, negative Y toward the speakers, Z upward from the base underside. Speaker and microphone reference envelopes are used for fit checks and are not exported as printable parts. Speaker rear cross-sections, corner radii, grille details and connector positions remain modelling assumptions; see `parameters.json`.

The build checks one valid solid per printable part, STEP round trips, watertight connected print meshes, two speaker reference solids, expected lid height, complete microphone-cradle coverage, open microphone slots and swept 20 mm front-insertion paths for the microphone and floor. It also checks speaker/lid/base intersections at eight lid positions and closed-pose microphone/floor intersections with the lid, base and both speakers. STL chord tolerance is 0.001 mm and angular tolerance 0.03 rad. STEP geometry is authoritative; recorded hashes identify this export rather than promise byte-identical regeneration.

The separate [reference assembly audit](verification/reference-assembly.json) is a historical S8 audit. It does **not** cover S15, the speaker pair, relocated microphone or revised clearances, and it is not reproduced by `build.py`. Cable routing, button travel, fastener engagement, speaker insertion, tape retention and continuous assembly paths still need physical verification. Earlier positive print feedback does not establish S15 physical acceptance.
