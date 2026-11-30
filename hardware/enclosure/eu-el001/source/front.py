"""Analytic speaker-facing features for the EU replacement-speaker enclosure."""

from pathlib import Path
import json
import cadquery as cq

ROOT = Path(__file__).resolve().parents[1]
P = json.loads((ROOT / "parameters.json").read_text())
S, F, H, R, M = (P[k] for k in ["speaker", "fit", "shell", "retainers", "mic"])


def box(lo, hi):
    return cq.Solid.makeBox(*[b - a for a, b in zip(lo, hi)], cq.Vector(*lo))


def fuse(*shapes):
    return shapes[0].fuse(*shapes[1:]).clean()


def rounded_wire(w, h, r):
    wire = cq.Workplane("XY").rect(w, h).val()
    return wire.fillet2D(r, wire.Vertices())


def section_wire(w, h, r, y, bottom):
    return (
        rounded_wire(w, h, r)
        .rotate((0, 0, 0), (1, 0, 0), 90)
        .translate((0, y, bottom + h / 2))
    )


def profile(w, h, r, y0, y1, bottom):
    return cq.Solid.extrudeLinear(
        section_wire(w, h, r, y1, bottom), [], cq.Vector(0, y0 - y1, 0)
    )


def xy_prism(points, z0, z1):
    w = cq.Workplane("XY").polyline(points).close().val()
    return cq.Solid.extrudeLinear(w, [], cq.Vector(0, 0, z1 - z0)).translate((0, 0, z0))


def x_prism(points, x0, x1):
    w = cq.Wire.makePolygon([cq.Vector(x0, y, z) for y, z in points], close=True)
    return cq.Solid.extrudeLinear(w, [], cq.Vector(x1 - x0, 0, 0))


def scale(shape, x=1, y=1, z=1, oz=0):
    return shape.transformGeometry(
        cq.Matrix([[x, 0, 0, 0], [0, y, 0, 0], [0, 0, z, oz], [0, 0, 0, 1]])
    )


def cylinder(x, y, z0, z1, r):
    return cq.Solid.makeCylinder(r, z1 - z0, cq.Vector(x, y, z0))


def microphone_seat_z():
    return H["roof_under_z"] - M["height"] - M["top_clearance"]


def microphone_floor():
    thickness = M["floor_thickness"]
    if not 0 < thickness < M["top_clearance"]:
        raise ValueError("microphone floor must preserve positive roof clearance")
    seat_z = microphone_seat_z()
    x0 = M["center_x"] - M["width"] / 2 - M["side_clearance"]
    x1 = M["center_x"] + M["width"] / 2 + M["side_clearance"]
    y0 = M["center_y"] - M["depth"] / 2 - M["side_clearance"]
    y1 = M["center_y"] + M["depth"] / 2 + M["side_clearance"]
    # The plate rests on the existing ledges and the microphone rests on it.
    return box([x0, y0, seat_z], [x1, y1, seat_z + thickness])


def microphone_cradle():
    seat_z = microphone_seat_z()
    bottom_z = seat_z - M["support_thickness"]
    x0 = M["center_x"] - M["width"] / 2 - M["side_clearance"]
    x1 = M["center_x"] + M["width"] / 2 + M["side_clearance"]
    y0 = M["center_y"] - M["depth"] / 2 - M["side_clearance"]
    y1 = M["center_y"] + M["depth"] / 2 + M["side_clearance"]
    wall = M["wall_thickness"]
    ledge = M["support_ledge"]
    roof_join_z = H["roof_under_z"] + 0.05
    # Open toward negative Y so the microphone loads from the front of the lid.
    return fuse(
        box([x0 - wall, y0, bottom_z], [x0, y1 + wall, roof_join_z]),
        box([x1, y0, bottom_z], [x1 + wall, y1 + wall, roof_join_z]),
        box([x0 - wall, y1, bottom_z], [x1 + wall, y1 + wall, roof_join_z]),
        box([x0 - wall, y0, bottom_z], [x0 + ledge, y1, seat_z]),
        box([x1 - ledge, y0, bottom_z], [x1 + wall, y1, seat_z]),
    )


def microphone_slots():
    slots = []
    for y, length in zip(M["slot_y"], M["slot_lengths"]):
        slots.append(
            cq.Workplane("XY")
            .slot2D(length, M["slot_width"])
            .extrude(4)
            .val()
            .translate((M["slot_center_x"], y, H["roof_under_z"] - 0.5))
        )
    return slots


def add_microphone(cap):
    cap = fuse(cap, microphone_cradle())
    for slot in microphone_slots():
        cap = cap.cut(slot)
    return cap


def microphone_reference():
    seat_z = microphone_seat_z() + M["floor_thickness"]
    return box(
        [
            M["center_x"] - M["width"] / 2,
            M["center_y"] - M["depth"] / 2,
            seat_z,
        ],
        [
            M["center_x"] + M["width"] / 2,
            M["center_y"] + M["depth"] / 2,
            seat_z + M["height"],
        ],
    )


def build():
    # Extend only the front; the rear electronics and port datum remains at Y=60.
    dy = -H.get("front_extension", 0)
    outer = (
        cq.Workplane("XY")
        .rect(H["base_width"], H["depth"])
        .extrude(H["height"])
        .edges("|Z")
        .fillet(H["outer_corner_radius"])
        .faces(">Z or <Z")
        .edges()
        .fillet(H["edge_radius"])
        .val()
        .translate((0, dy / 2, 0))
    )
    front_edge = dy / 2 - H["depth"] / 2
    x_clip = H["base_width"] / 2 + 11.5
    z_clip = H["height"] + 8
    speaker_centers = S["centers_x"]
    assert len(speaker_centers) == 2
    assert H["roof_under_z"] >= S["floor_z"] + S["front_height"] + F["top_clearance"]
    clip = box([-x_clip, front_edge - 5, -1], [x_clip, H["crop_rear_y"], z_clip])
    # The existing mating skirt follows a rounded inner envelope, not the outer wall.
    inner_wire = rounded_wire(H["base_width"] - 5, H["depth"] - 5, 4).translate((0, dy / 2, 0))
    joint = cq.Solid.extrudeLinear(inner_wire, [], cq.Vector(0, 0, z_clip))
    xf = H["legacy_side_front_x"]
    yt = H["legacy_side_transition_y"]
    xr = H["legacy_side_rear_x"]
    cavity_points = [
        (-xf, H["inner_front_y"]),
        (xf, H["inner_front_y"]),
        (xf, -56.2 + dy),
        (xr, yt),
        (H["inner_half_width"], yt),
        (H["inner_half_width"], 65),
        (-H["inner_half_width"], 65),
        (-H["inner_half_width"], yt),
        (-xr, yt),
        (-xf, -56.2 + dy),
    ]
    cavity = xy_prism(cavity_points, 0, H["roof_under_z"])
    cap = outer.intersect(box([-x_clip, front_edge - 5, H["seam_z"]], [x_clip, 65, z_clip])).cut(cavity)
    skirt = joint.intersect(
        box([-x_clip, -56.2 + dy, H["skirt_bottom_z"]], [x_clip, yt, H["seam_z"] + 0.01])
    ).cut(cavity)
    cap = fuse(cap, skirt)
    # Base cavity preserves the R4 joint and flat 2.5 mm speaker seat.
    base_cavity = fuse(joint, box([-xf, -57.1 + dy, 0], [xf, 65, z_clip]))
    base_cavity = base_cavity.intersect(box([-x_clip, front_edge - 5, S["floor_z"]], [x_clip, 65, z_clip]))
    base = outer.intersect(box([-x_clip, front_edge - 5, 0], [x_clip, 65, H["seam_z"]])).cut(base_cavity)
    inner_front = S["front_y"] - F["front_clearance"]
    apertures = [
        profile(
            S["front_width"] - 2 * F["front_overlap"],
            S["front_height"] - 2 * F["front_overlap"],
            S["corner_radius_trial"] - F["front_overlap"],
            -62 + dy,
            -55 + dy,
            S["floor_z"] + F["front_overlap"],
        ).translate((center, 0, 0))
        for center in speaker_centers
    ]
    # Remove the original openings before constructing the integrated retaining face.
    cap = cap.cut(*apertures)
    front = outer.intersect(
        box([-x_clip, -61 + dy, 0], [x_clip, inner_front, H["roof_under_z"]])
    )
    cap = fuse(
        cap,
        front.cut(*apertures).intersect(
            box([-x_clip, front_edge - 5, H["seam_z"]], [x_clip, 65, z_clip])
        ),
    )
    seam = H["seam_z"]
    old = S["floor_z"] + F["front_overlap"]
    new = S["floor_z"] + F["bottom_overlap"]
    factor = (seam - new) / (seam - old)
    lower_apertures = [scale(aperture, z=factor, oz=seam * (1 - factor)) for aperture in apertures]
    # Only the lower profiles are scaled; the upper halves keep the tested apertures.
    base = base.cut(*apertures)
    base = fuse(
        base,
        front.cut(*lower_apertures).intersect(
            box([-x_clip, front_edge - 5, 0], [x_clip, 65, seam])
        ),
    )
    rear_face = inner_front + F["pocket_depth"]
    rear_ramp_start = rear_face + 2.9
    assert H["crop_rear_y"] > rear_ramp_start, "Rear speaker-support ramp collapsed"
    for a, b in R["rear_x_ranges"]:
        base = fuse(
            base,
            box(
                [a, rear_face, 2.3],
                [b, rear_face + R["rear_thickness"], R["rear_top_z"]],
            ),
            x_prism(
                [
                    (rear_ramp_start, 2.3),
                    (H["crop_rear_y"], 2.3),
                    (rear_ramp_start, 20.5),
                ],
                a,
                b,
            ),
        )
    # Roof details: partial button opening and a rear-loading microphone cradle.
    roof_cut_top = H["height"] + 1
    cap = cap.cut(
        cylinder(-43, 0, H["roof_under_z"] - 0.01, roof_cut_top, 43.5),
        cylinder(-43, -43.5, H["roof_under_z"] - 0.01, roof_cut_top, 3),
    )
    cap = add_microphone(cap)
    # Shallow roof outline: 0.25 mm round groove, with front corner radius 4.75.
    groove_path = rounded_wire(54.5, 70, 4.75).translate((52.75, -3.25, H["height"]))
    # Sweep starts on the first edge to avoid a guessed workplane orientation.
    edge = groove_path.Edges()[0]
    start = edge.startPoint()
    tangent = edge.tangentAt(0)
    circle = cq.Wire.makeCircle(0.25, start, tangent)
    groove = cq.Solid.sweep(circle, [], groove_path, True, False)
    cap = cap.cut(groove)
    cap = cap.intersect(clip)
    base = base.intersect(clip)
    # Preserve V7 exterior-only compensation; never scale the speaker pocket.
    factor = 1 + H["lid_extra_each_side"] / (H["base_width"] / 2)
    skin = scale(cap, x=factor).cut(scale(outer, x=1 - 0.02 / (H["base_width"] / 2)))
    skin = skin.intersect(box([-x_clip, front_edge - 5, seam], [x_clip, H["crop_rear_y"], z_clip]))
    cap = fuse(cap, skin)
    speakers = []
    grilles = []
    grille_clears = []
    for center in speaker_centers:
        front_rim = profile(
            S["front_width"],
            S["front_height"],
            S["corner_radius_trial"],
            S["front_y"],
            S["front_y"] + S["front_rim_depth"],
            S["floor_z"],
        ).translate((center, 0, 0))
        w1 = section_wire(
            S["front_width"],
            S["front_height"],
            S["corner_radius_trial"],
            S["front_y"] + S["front_rim_depth"],
            S["floor_z"],
        ).translate((center, 0, 0))
        w2 = section_wire(
            S["rear_width"],
            S["rear_height"],
            S["corner_radius_trial"],
            S["front_y"] + S["body_depth"],
            S["floor_z"],
        ).translate((center, 0, 0))
        body = fuse(front_rim, cq.Solid.makeLoft([w1, w2], ruled=True))
        grille = profile(
            S["front_width"] - 4,
            S["front_height"] - 3.8,
            S["corner_radius_trial"] - 1.8,
            S["front_y"] - S["grille_projection"],
            S["front_y"] + 0.1,
            S["floor_z"] + 2,
        ).translate((center, 0, 0))
        grille_clear = profile(
            S["front_width"] - 3.6,
            S["front_height"] - 3.4,
            S["corner_radius_trial"] - 1.6,
            S["front_y"] - 1.7,
            S["front_y"] + 0.2,
            S["floor_z"] + 1.8,
        ).translate((center, 0, 0))
        speakers.append(fuse(body, grille))
        grilles.append(grille)
        grille_clears.append(grille_clear)

    # Outer guides and a low central divider leave 1 mm tape/alignment clearance.
    half_pair_span = max(
        abs(center) + max(S["front_width"], S["rear_width"]) / 2
        for center in speaker_centers
    )
    side_wall_inner = half_pair_span + F["side_wall_clearance"]
    side_wall_outer = side_wall_inner + R["side_wall_thickness"]
    divider_half = R["divider_thickness"] / 2
    side_wall_y0, side_wall_y1 = R["side_wall_y"]
    side_walls = []
    for a, b in [
        (-side_wall_outer, -side_wall_inner),
        (-divider_half, divider_half),
        (side_wall_inner, side_wall_outer),
    ]:
        side_walls.append(
            box(
                [a, side_wall_y0, S["floor_z"] - 0.2],
                [b, side_wall_y1, R["side_wall_top_z"]],
            ).intersect(outer)
        )
    base = fuse(base, *side_walls)
    cable = box(
        [R["cable_slot_x"][0], S["front_y"] + S["body_depth"] - 5, -1],
        [R["cable_slot_x"][1], -12, R["cable_slot_top_z"]],
    )
    # Optional floor closure keeps the existing cable space above the seat.
    if P.get("close_floor_opening", False):
        cable = cable.intersect(box([-x_clip, front_edge - 5, S["floor_z"]], [x_clip, 65, z_clip]))
    base = base.cut(cable, *grille_clears).clean()
    return {
        "base": base,
        "lid": cap.clean(),
        "speaker-reference": cq.Compound.makeCompound(speakers),
        "microphone-reference": microphone_reference(),
        "grille-reference": cq.Compound.makeCompound(grilles),
    }, {"cable": cable, "side_walls": fuse(*side_walls)}


def info(shape):
    b = shape.BoundingBox()
    return {
        "valid": shape.isValid(),
        "solids": len(shape.Solids()),
        "volume_mm3": shape.Volume(),
        "bounds_mm": [[b.xmin, b.ymin, b.zmin], [b.xmax, b.ymax, b.zmax]],
        "faces": len(shape.Faces()),
        "surface_types": dict(
            __import__("collections").Counter(f.geomType() for f in shape.Faces())
        ),
    }
