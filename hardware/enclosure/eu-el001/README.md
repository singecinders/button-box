# European speaker enclosure · EU S9

Reusable enclosure for the plain-box replacement speaker, based on the S7 full-box print that Dan reported was great on 15 September 2026. S9 extends the front of the S8 case by 30 mm for the 62 mm-deep speaker while retaining the rear electronics layout. S8's closed floor opening and lack of engraved identifiers are retained; the physical parts have no numbers.

![EU S9 enclosure](review.png)

## Files

| Purpose | File |
| --- | --- |
| Editable assembled enclosure | [assembly.step](exports/assembly.step) |
| Separate solids in assembly coordinates | [base.step](exports/base.step), [lid.step](exports/lid.step) |
| Solids oriented for printing | [base-print.step](exports/base-print.step), [lid-print.step](exports/lid-print.step) |
| Matching print meshes | [base-print.stl](exports/base-print.stl), [lid-print.stl](exports/lid-print.stl) |
| Parametric CAD | [source/build.py](source/build.py), [source/front.py](source/front.py), [parameters.json](parameters.json), [rear-sketches.json](rear-sketches.json) |

Use the two `*-print` parts for slicing in millimeters. The base floor and lid roof lie on Z=0; the lid interior faces upward. `assembly.step` is a review assembly, not a third printable part. Material: PLA. Slice for the actual printer and inspect the toolpath before printing; no machine-specific G-code is included.

## Change from S8

The speaker front, aperture, retaining ledge, saddles and rear supports move forward 30 mm. The outer front wall moves with them, while the rear wall, Raspberry Pi mounts and rear ports keep their previous coordinates. This preserves a flat electronics bay behind the deeper speaker.

Nominal base size is **197 × 150 × 22.5 mm**; lid size is **197.5 × 150 × 74.5 mm**, with an assembled height of **82 mm**. The existing lid width compensation is intentional and unchanged. The grille reference and aperture clearance now derive from the speaker width and height rather than the old EL001 dimensions.

S7's B 30 mm central top support, integrated front lip, 0.8 mm front transition and lid/base joint are retained, with the mating joint extended at the front. The S8 floor closure remains: the opening is filled to Z=2.5 mm while the cable recess above the floor stays open.

## Rebuild

Run from this directory with Python 3.11 or 3.12:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
uv run .venv/bin/python source/build.py
```

The build regenerates STEP, print STL and [geometry checks](verification/geometry.json). CadQuery constructs analytic solids from dimensions and line/arc profiles; it does not wrap an STL mesh in STEP. The rear sketch profiles retain the earlier recovered outline. They are editable geometric data; some rear dimensions remain directly in `build.py`.

Axes: X across the front, negative Y toward the speaker, Z upward from the base underside. The speaker reference is used for fit checks and is not exported as a printable part. The replacement speaker is recorded as a plain 186 × 50 mm front and rear cross-section with a 62 mm body depth; see the evidence entries in `parameters.json` for the retained modelling assumptions.

The build checks one valid solid per part, STEP round trips, watertight connected print meshes, and nominal speaker/lid/base intersections at eight positions including closed. STL chord tolerance is 0.001 mm and angular tolerance 0.03 rad; only zero-area triangles are removed before checking topology. STEP geometry is authoritative. STEP headers and ordering may differ between runs, so the recorded hashes identify this export rather than promise byte-identical regeneration.

The pocket is 63.2 mm deep for the 62 mm body. The rear cross-section is assumed equal to the front and has not been measured. The prior EL001 measurements (front 187 × 56 mm, rear 186 × 54 mm, total depth 37.5 mm) are historical; the STEP exports and preview now reflect the S9 replacement-speaker fit.

The separate [reference assembly audit](verification/reference-assembly.json) is a historical S8 audit covering 41 objects and 820 closed-pose pairs plus seven lifted-lid positions. It does **not** cover the S9 shell or establish physical clearance for the replacement speaker, and it is not reproduced by `build.py`; third-party reference meshes are not bundled. Cable routing, button travel, fastener engagement, support engagement and continuous assembly paths still need physical verification. S7's positive print feedback does not establish S9 physical acceptance.
