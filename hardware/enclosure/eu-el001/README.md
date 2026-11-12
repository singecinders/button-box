# European speaker enclosure · EU S12

Reusable enclosure for the plain-box replacement speaker and the 62.5 mm square replacement microphone. S12 replaces the four shaped speaker saddles with two low guide walls that leave room for double-sided tape. The S11 side USB bays, S10 slide-in microphone cradle, S9 extended speaker bay and S8 closed floor are retained. The physical parts have no engraved numbers.

![EU S12 enclosure](review.png)

## Files

| Purpose | File |
| --- | --- |
| Editable assembled enclosure | [assembly.step](exports/assembly.step) |
| Separate solids in assembly coordinates | [base.step](exports/base.step), [lid.step](exports/lid.step) |
| Solids oriented for printing | [base-print.step](exports/base-print.step), [lid-print.step](exports/lid-print.step) |
| Matching print meshes | [base-print.stl](exports/base-print.stl), [lid-print.stl](exports/lid-print.stl) |
| Parametric CAD | [source/build.py](source/build.py), [source/front.py](source/front.py), [parameters.json](parameters.json), [rear-sketches.json](rear-sketches.json) |

Use the two `*-print` parts for slicing in millimeters. The base floor and lid roof lie on Z=0; the lid interior faces upward. `assembly.step` is a review assembly, not a third printable part. Material: PLA. Slice for the actual printer and inspect the toolpath before printing; no machine-specific G-code is included.

## Speaker guide walls in S12

The four contoured bottom saddles are removed. Two straight walls now run along the speaker sides, starting and ending 4 mm from the speaker body ends. Each wall is **54 mm long** and **2.4 mm thick**, with its top at Z=12.5 mm, **10 mm above the speaker seat**.

The nominal side clearance is **1.0 mm per side**, allowing loose alignment and room for double-sided tape. The tape provides the main speaker retention; verify its actual thickness and the speaker's rounded lower corners before assembly. The low walls leave the side USB bays open above them, but plug and cable routing still need a physical check.

## Width retained from S11

The shell, internal side walls and lid/base joint move outward **25 mm on each side** relative to S10. Nominal base size is **247 × 150 × 22.5 mm**; lid size is **247.5 × 150 × 74.5 mm**, with an assembled height of **82 mm**. Check that the 247.5 mm-wide lid fits the intended print bed before slicing.

The speaker, microphone, Raspberry Pi mounts and rear port positions remain unchanged. Rear corner fastener axes move outward with the side walls, and the recovered rear profiles are widened without scaling their corner arcs or port shapes.

Approximately **26–27 mm of open internal space on each side** of the centred speaker remains available above the low S12 guide walls for a USB plug and cable. The front aperture and guide walls align the speaker, while double-sided tape provides retention. The actual USB side, connector envelope, cable bend and routing remain unmeasured and need a physical fit check.

## Microphone cradle retained from S10

The microphone slides from the rear toward the front of the lid into a three-sided cradle beneath the roof. Two side ledges support it and a front wall stops insertion; the rear remains open. The nominal microphone envelope is **62.5 × 62.5 × 20 mm**, with **0.6 mm clearance per side** and **0.5 mm roof clearance**, giving a **63.7 × 63.7 × 20.5 mm** internal envelope.

Side and front walls are 2.4 mm thick. The support ledges project 2 mm inward and are 2.4 mm thick. These are short overhangs in the roof-down print orientation; inspect the sliced toolpath and test the actual fit and retention. The three roof sound slots are **42, 48 and 42 mm long**, each 2 mm wide. Connector position, cable bend and acoustic inlet remain unmeasured.

## Speaker geometry retained from S9

The speaker front, aperture, retaining ledge, side guide walls and rear supports are 30 mm forward of their S8 positions. The rear wall, Raspberry Pi mounts and rear ports keep their previous coordinates, preserving a flat electronics bay behind the deeper speaker.

The speaker pocket is 63.2 mm deep for the 62 mm body. The speaker is recorded as a plain 186 × 50 mm front and rear cross-section; its rear cross-section is assumed equal to the front and has not been measured. The grille reference and aperture clearance derive from the speaker width and height. The prior EL001 measurements are historical.

S7's central top support, integrated front lip, 0.8 mm front transition and lid/base joint are retained, with the joint extended at the front and widened in S11. The S8 floor closure remains: the opening is filled to Z=2.5 mm while the cable recess above the floor stays open.

## Rebuild

Run from this directory with Python 3.11 or 3.12:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
uv run .venv/bin/python source/build.py
```

The build regenerates STEP, print STL and [geometry checks](verification/geometry.json). CadQuery constructs analytic solids from dimensions and line/arc profiles; it does not wrap an STL mesh in STEP. The rear sketch profiles retain the earlier recovered outline and are widened parametrically. They are editable geometric data; some rear dimensions remain directly in `build.py`.

Axes: X across the front, negative Y toward the speaker, Z upward from the base underside. Speaker and microphone reference envelopes are used for fit checks and are not exported as printable parts; see the evidence entries in `parameters.json` for the retained modelling assumptions.

The build checks one valid solid per part, STEP round trips, watertight connected print meshes, nominal speaker/lid/base intersections at eight positions including closed, and closed-pose microphone intersections with the lid, base and speaker. STL chord tolerance is 0.001 mm and angular tolerance 0.03 rad; only zero-area triangles are removed before checking topology. STEP geometry is authoritative. STEP headers and ordering may differ between runs, so the recorded hashes identify this export rather than promise byte-identical regeneration.

The separate [reference assembly audit](verification/reference-assembly.json) is a historical S8 audit covering 41 objects and 820 closed-pose pairs plus seven lifted-lid positions. It does **not** cover the S12 shell, replacement speaker or replacement microphone, and it is not reproduced by `build.py`; third-party reference meshes are not bundled. Cable routing, button travel, fastener engagement, support engagement and continuous assembly paths still need physical verification. Earlier positive print feedback does not establish S12 physical acceptance.
