# European speaker enclosure · EU S10

Reusable enclosure for the plain-box replacement speaker and the 62.5 mm square replacement microphone. S10 adds a slide-in microphone cradle and larger sound slots to S9. The S9 front extension accommodates the 62 mm-deep speaker while retaining the rear electronics layout; S8's closed floor opening and lack of engraved identifiers are retained. The physical parts have no numbers.

![EU S10 enclosure](review.png)

## Files

| Purpose | File |
| --- | --- |
| Editable assembled enclosure | [assembly.step](exports/assembly.step) |
| Separate solids in assembly coordinates | [base.step](exports/base.step), [lid.step](exports/lid.step) |
| Solids oriented for printing | [base-print.step](exports/base-print.step), [lid-print.step](exports/lid-print.step) |
| Matching print meshes | [base-print.stl](exports/base-print.stl), [lid-print.stl](exports/lid-print.stl) |
| Parametric CAD | [source/build.py](source/build.py), [source/front.py](source/front.py), [parameters.json](parameters.json), [rear-sketches.json](rear-sketches.json) |

Use the two `*-print` parts for slicing in millimeters. The base floor and lid roof lie on Z=0; the lid interior faces upward. `assembly.step` is a review assembly, not a third printable part. Material: PLA. Slice for the actual printer and inspect the toolpath before printing; no machine-specific G-code is included.

## Microphone cradle in S10

The two previous screw posts and pilot holes are removed. The replacement microphone slides from the rear toward the front of the lid into a three-sided cradle beneath the roof. Two side ledges support it and a front wall stops insertion; the rear remains open. The nominal microphone envelope is **62.5 × 62.5 × 20 mm**.

The cradle provides **0.6 mm clearance per side** and **0.5 mm roof clearance**, giving a **63.7 × 63.7 × 20.5 mm** internal envelope. Side and front walls are 2.4 mm thick. The support ledges project 2 mm inward and are 2.4 mm thick. These are short overhangs in the roof-down print orientation; inspect the sliced toolpath and test the actual fit and retention before final assembly.

The three roof sound slots are now **42, 48 and 42 mm long**, each 2 mm wide, replacing the previous 8/12/8 mm slots. The microphone connector position, cable bend and acoustic inlet are unmeasured, so cable routing and sound performance still need physical checks.

## Speaker geometry retained from S9

The speaker front, aperture, retaining ledge, saddles and rear supports are 30 mm forward of their S8 positions. The outer front wall moves with them, while the rear wall, Raspberry Pi mounts and rear ports keep their previous coordinates. This preserves a flat electronics bay behind the deeper speaker.

Nominal base size is **197 × 150 × 22.5 mm**; lid size is **197.5 × 150 × 74.5 mm**, with an assembled height of **82 mm**. The existing lid width compensation is intentional and unchanged. The grille reference and aperture clearance derive from the speaker width and height.

S7's B 30 mm central top support, integrated front lip, 0.8 mm front transition and lid/base joint are retained, with the mating joint extended at the front. The S8 floor closure remains: the opening is filled to Z=2.5 mm while the cable recess above the floor stays open.

## Rebuild

Run from this directory with Python 3.11 or 3.12:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
uv run .venv/bin/python source/build.py
```

The build regenerates STEP, print STL and [geometry checks](verification/geometry.json). CadQuery constructs analytic solids from dimensions and line/arc profiles; it does not wrap an STL mesh in STEP. The rear sketch profiles retain the earlier recovered outline. They are editable geometric data; some rear dimensions remain directly in `build.py`.

Axes: X across the front, negative Y toward the speaker, Z upward from the base underside. Speaker and microphone reference envelopes are used for fit checks and are not exported as printable parts. The speaker is recorded as a plain 186 × 50 mm front and rear cross-section with a 62 mm body depth; see the evidence entries in `parameters.json` for the retained modelling assumptions.

The build checks one valid solid per part, STEP round trips, watertight connected print meshes, nominal speaker/lid/base intersections at eight positions including closed, and closed-pose microphone intersections with the lid, base and speaker. STL chord tolerance is 0.001 mm and angular tolerance 0.03 rad; only zero-area triangles are removed before checking topology. STEP geometry is authoritative. STEP headers and ordering may differ between runs, so the recorded hashes identify this export rather than promise byte-identical regeneration.

The speaker pocket is 63.2 mm deep for the 62 mm body. Its rear cross-section is assumed equal to the front and has not been measured. The prior EL001 measurements (front 187 × 56 mm, rear 186 × 54 mm, total depth 37.5 mm) are historical; the STEP exports and preview now reflect the S10 speaker and microphone fits.

The separate [reference assembly audit](verification/reference-assembly.json) is a historical S8 audit covering 41 objects and 820 closed-pose pairs plus seven lifted-lid positions. It does **not** cover the S10 shell, replacement speaker or replacement microphone, and it is not reproduced by `build.py`; third-party reference meshes are not bundled. Cable routing, button travel, fastener engagement, support engagement and continuous assembly paths still need physical verification. Earlier positive print feedback does not establish S10 physical acceptance.
