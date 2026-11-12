"""Build analytic sketch wires from the stored line and arc primitives."""

import cadquery as cq


def wire(data, side_extension=0):
    def point(coords):
        x, y = coords
        if x:
            x += side_extension if x > 0 else -side_extension
        return cq.Vector(x, y, 0)

    edges = []
    for s in data:
        a = point(s["start"])
        b = point(s["end"])
        if s["type"] == "line":
            edges.append(cq.Edge.makeLine(a, b))
        else:
            edges.append(cq.Edge.makeThreePointArc(a, point(s["mid"]), b))
    return cq.Wire.assembleEdges(edges)
