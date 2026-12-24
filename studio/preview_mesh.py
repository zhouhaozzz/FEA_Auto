"""Preview solids in mm, built without importing or launching ANSYS.

Run separately from Qt so a native geometry error cannot take down the editor.
The reference frames and fixed pipe dimensions follow Geometry/FEA_auto_geom_*.
"""

import json
import math
import sys

from manifold3d import CrossSection, Manifold


def box(length, width, height, x=0, y=0, z=0):
    return Manifold.cube((length, width, height), center=True).translate((x, y, z))


def groove(v):
    """Positive Y channel in the XY plane, with the two clockwise CAD arcs."""
    x, y = v["l_ingac"] / 2, v["b"] / 2
    bottom = v["xiakuan_ingac"] / 2
    dx, dy = x - bottom, v["shen_ingac"]
    if dx == 0:
        return CrossSection.square((2 * x, dy), center=True).translate((0, y - dy / 2))
    radius = v["r"]
    chord = math.hypot(dx, dy)
    sweep = 2 * math.asin(min(1, chord / (2 * radius)))
    factor = math.sqrt(max(0, radius**2 - (chord / 2) ** 2)) / chord
    cx, cy = x - dx / 2 - dy * factor, y - dy / 2 + dx * factor
    start = math.atan2(y - cy, x - cx)
    steps = max(4, math.ceil(sweep / math.radians(3)))
    arc = [(x, y)]
    for i in range(1, steps):
        theta = start - sweep * i / steps
        arc.append((cx + radius * math.cos(theta), cy + radius * math.sin(theta)))
    arc.append((bottom, y - dy))
    return CrossSection([[(-a, b) for a, b in arc] + arc[::-1]])


def tube(length, x, y, z, inga=False):
    # The CAD sketch's horizontal axis is Z, vertical is +Y, normal is -X.
    if inga:
        profile = CrossSection(
            [
                [
                    (-1.5, 0),
                    (1.5, 0),
                    (1.5, 40),
                    (-10.5, 40),
                    (-10.5, 28),
                    (-1.5, 28),
                ]
            ]
        )
        center = (-4.5, 34)
    else:
        profile = CrossSection.square((8, 8)).translate((-8, 0))
        center = (-4, 4)
    bore = CrossSection.circle(3, 48).translate(center)
    return (
        (profile - bore)
        .extrude(length)
        .rotate((0, -90, 0))
        .translate((x + length / 2, y, z))
    )


def solids(v):
    """Yield material, split direction and the actual preview solid."""
    length, width, thickness = v["l"], v["b"], v["t"]
    mid = v["OFHC_L_mid"]
    mirror = box(length, width, thickness, z=-thickness / 2)
    if "l_ingac" not in v:
        if v["kaicao"] == "yes":
            h, w = v["cao_height"], v["cao_kuan"]
            cut = box(length, w, h, y=(width - w) / 2, z=-v["cao_optics"] - h / 2)
            mirror = mirror - cut - cut.mirror((0, 1, 0))
        yield "mirror", 0, mirror
        copper = tube(mid, 0, width / 2, -2)
        yield "copper", 1, copper
        yield "copper", -1, copper.mirror((0, 1, 0))
        return

    h = v["kuan_ingac"]
    z = -v["inga_opt"] - h / 2
    channel = groove(v).extrude(h).translate((0, 0, z - h / 2))
    mirror = mirror - channel - channel.mirror((0, 1, 0))
    if v.get("notch_enabled") == "yes":
        height = v["notch_t"]
        level = -v["notch_optics"] - height / 2
        outside = box(length, width, height, z=level)
        inside = box(
            length - 2 * v["notch_side_shen"],
            width - 2 * v["notch_top_shen"],
            height,
            z=level,
        )
        mirror = mirror - (outside - inside)
    yield "mirror", 0, mirror

    # Both sides have a channel, only +Y receives alloy and cooling hardware.
    floor = width / 2 - v["shen_ingac"]
    top = floor + v["height_inga"]
    trim = (
        CrossSection(
            [
                [
                    (-v["xiakuan_ingac"] / 2 - 200, top),
                    (v["xiakuan_ingac"] / 2 + 200, top),
                    (v["l_ingac"] / 2 + 200, width / 2 + 200),
                    (-v["l_ingac"] / 2 - 200, width / 2 + 200),
                ]
            ]
        )
        .extrude(h)
        .translate((0, 0, z - h / 2))
    )
    alloy = channel - trim
    y = floor + 2
    central = tube(mid, 0, y, z, True)
    yield "copper", 1, central
    alloy = alloy - central
    if "OFHC_L_side" in v:
        edge = mid / 2 + v["GAP_CU"]
        length = v["OFHC_L_side"]
        side = tube(length, edge + length / 2, y, z, True)
        # The mounting slots are cut after the tubes have displaced the alloy.
        alloy = alloy - side - side.mirror((1, 0, 0))
        side = side - box(
            v["kong_length"],
            v["kong_height"],
            200,
            edge + v["dw_length"] + v["kong_length"] / 2,
            y + 7 + v["kong_height"] / 2,
            -100,
        )
        yield "copper", 1, side
        yield "copper", 1, side.mirror((1, 0, 0))
    yield "alloy", 1, alloy


def scene(v):
    parts = []
    for material, direction, solid in solids(v):
        if solid.is_empty():
            raise ValueError(f"empty {material}")
        mesh = solid.to_mesh()
        parts.append(
            {
                "material": material,
                "direction": direction,
                "vertices": mesh.vert_properties[:, :3].tolist(),
                "faces": mesh.tri_verts.tolist(),
            }
        )
    # Optical imprint is a face at Z=0, not an extra slab of material.
    x, y = v["l_optics"] / 2, v["b_optics"] / 2
    parts.append(
        {
            "material": "optics",
            "direction": 0,
            "vertices": [[-x, -y, 0], [x, -y, 0], [x, y, 0], [-x, y, 0]],
            "faces": [[0, 1, 2], [0, 2, 3]],
        }
    )
    return parts


if __name__ == "__main__":
    for line in sys.stdin:
        try:
            reply = json.dumps(
                scene(json.loads(line)), allow_nan=False, separators=(",", ":")
            )
        except (ValueError, ArithmeticError, RuntimeError) as exc:
            print(exc, file=sys.stderr)
            reply = "null"
        print(reply, flush=True)
