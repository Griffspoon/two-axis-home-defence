"""Envelope (keep-out) models for the purchased parts in the pan-tilt camera.

The published CAD uses these simple bodies instead of vendor models, so the
repository stays small and carries no third-party CAD. Each envelope keeps the
outside size and, where known, the mounting holes, which is what the printed
parts mate to. Dimensions marked APPROX in ENVELOPES below must be checked
against the real part (or the vendor model) before relying on a fit.

Writes one STEP file per part (AP214, millimetres, planar faces only; round
features are 48-sided prisms). Needs only the Python standard library.

Run:  python make_envelopes.py [output_folder]     (default: ../envelopes)
"""
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

SEG = 48  # facets per circle


# ---------------------------------------------------------------- shapes
def circle(cx, cy, r, ccw=True):
    pts = [(cx + r * math.cos(2 * math.pi * i / SEG), cy + r * math.sin(2 * math.pi * i / SEG))
           for i in range(SEG)]
    return pts if ccw else pts[::-1]


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]  # counter-clockwise


def prism(outline, z0, z1, holes=()):
    """Outline counter-clockwise (seen from +Z); holes are through-holes."""
    return {"outer": outline, "holes": [h[::-1] if _area(h) > 0 else h for h in holes],
            "z0": z0, "z1": z1}


def _area(p):
    return sum(p[i][0] * p[(i + 1) % len(p)][1] - p[(i + 1) % len(p)][0] * p[i][1]
               for i in range(len(p))) / 2


# ---------------------------------------------------------------- envelopes
# name: (description, [bodies], note)
ENVELOPES = {
    "902_bearing-6804ZZ_envelope": (
        "Deep-groove ball bearing 6804ZZ, 20 x 32 x 7 mm (ISO 15)",
        [prism(circle(0, 0, 16), 0, 7, [circle(0, 0, 10)])],
        "Exact (ISO 15 boundary dimensions). Axis = Z, faces at z = 0 and 7."),
    "903_bearing-6806ZZ_envelope": (
        "Deep-groove ball bearing 6806ZZ, 30 x 42 x 7 mm (ISO 15)",
        [prism(circle(0, 0, 21), 0, 7, [circle(0, 0, 15)])],
        "Exact (ISO 15 boundary dimensions). Axis = Z, faces at z = 0 and 7."),
    "904_hall-sensor-A3144_envelope": (
        "A3144 Hall switch, 3-lead flat TO-92 (UA) package",
        [prism(rect(-2.05, 0, 2.05, 3.0), -0.5, 1.0)]
        + [prism(rect(x - 0.215, -14.5, x + 0.215, 0), 0.035, 0.465) for x in (-1.27, 0, 1.27)],
        "APPROX. Body 4.1 x 3.0 x 1.5; leads 0.43 sq x 14.5 on 1.27 pitch. "
        "Marked face toward +Z, leads along -Y."),
    "907_camera-arducam-38mm_envelope": (
        "Arducam 38 x 38 mm USB camera board with M12 lens",
        [prism(rect(-19, -19, 19, 19), 0, 1.6,
               [circle(sx * 17, sy * 17, 1.1) for sx in (-1, 1) for sy in (-1, 1)]),
         prism(rect(-8, -8, 8, 8), 1.6, 7.6),
         prism(circle(0, 0, 7), 7.6, 22.0)],
        "Board 38 x 38 x 1.6 is from the vendor model; holes (D2.2 on a 34 mm square), "
        "lens holder and lens are APPROX. Lens axis = +Z."),
    "908_controller-skr-mini-e3-v3_envelope": (
        "BIGTREETECH SKR Mini E3 V3.0 controller board",
        [prism(rect(0, 0, 103.75, 70.25), 0, 1.6),
         prism(rect(0, 0, 103.75, 70.25), 1.6, 15.0)],
        "Outline 103.75 x 70.25 from the BTT spec. Component keep-out height (13.4 mm) is APPROX. "
        "Mounting holes NOT included: copy their positions from the vendor model when swapping."),
    "909_raspberry-pi-5_envelope": (
        "Raspberry Pi 5 single-board computer",
        [prism(rect(0, 0, 85, 56), 0, 1.6,
               [circle(x, y, 1.35) for x in (3.5, 61.5) for y in (3.5, 52.5)]),
         prism(rect(65, 1.5, 87.5, 54.5), 1.6, 17.6)],
        "Board 85 x 56 and D2.7 holes on 58 x 49 from Raspberry Pi drawing RP-008347. "
        "USB/Ethernet block (overhang and 16 mm height) is APPROX."),
}


# ---------------------------------------------------------------- STEP writer
class Step:
    def __init__(self):
        self.lines, self.n = [], 0
        self.pts, self.verts, self.edges = {}, {}, {}

    def add(self, text):
        self.n += 1
        self.lines.append(f"#{self.n}={text};")
        return f"#{self.n}"

    @staticmethod
    def f(v):
        """STEP real: always has a decimal point, no negative zero."""
        v = 0.0 if abs(v) < 5e-7 else v
        return f"{v:.6f}".rstrip("0")

    def point(self, p):
        key = tuple(round(c, 6) for c in p)
        if key not in self.pts:
            self.pts[key] = self.add(f"CARTESIAN_POINT('',({','.join(self.f(c) for c in key)}))")
        return self.pts[key]

    def direction(self, d):
        return self.add(f"DIRECTION('',({','.join(self.f(c) for c in d)}))")

    def vertex(self, p):
        key = tuple(round(c, 6) for c in p)
        if key not in self.verts:
            self.verts[key] = self.add(f"VERTEX_POINT('',{self.point(key)})")
        return self.verts[key]

    def oriented_edge(self, a, b):
        ka, kb = tuple(round(c, 6) for c in a), tuple(round(c, 6) for c in b)
        if (kb, ka) in self.edges:
            return self.add(f"ORIENTED_EDGE('',*,*,{self.edges[(kb, ka)]},.F.)")
        if (ka, kb) in self.edges:
            raise ValueError("edge used twice in the same direction")
        d = [b[i] - a[i] for i in range(3)]
        L = math.sqrt(sum(c * c for c in d))
        vec = self.add(f"VECTOR('',{self.direction([c / L for c in d])},{self.f(L)})")
        line = self.add(f"LINE('',{self.point(a)},{vec})")
        e = self.add(f"EDGE_CURVE('',{self.vertex(a)},{self.vertex(b)},{line},.T.)")
        self.edges[(ka, kb)] = e
        return self.add(f"ORIENTED_EDGE('',*,*,{e},.T.)")

    def face(self, loops, normal):
        """loops[0] is the outer boundary; all loops already ordered for `normal`."""
        bounds = []
        for i, loop in enumerate(loops):
            oes = [self.oriented_edge(loop[k], loop[(k + 1) % len(loop)]) for k in range(len(loop))]
            el = self.add(f"EDGE_LOOP('',({','.join(oes)}))")
            bounds.append(self.add(f"{'FACE_OUTER_BOUND' if i == 0 else 'FACE_BOUND'}('',{el},.T.)"))
        ref = [1.0, 0.0, 0.0] if abs(normal[0]) < 0.9 else [0.0, 1.0, 0.0]
        nx = [ref[i] - normal[i] * sum(ref[j] * normal[j] for j in range(3)) for i in range(3)]
        L = math.sqrt(sum(c * c for c in nx))
        ax = self.add(f"AXIS2_PLACEMENT_3D('',{self.point(loops[0][0])},{self.direction(normal)},"
                      f"{self.direction([c / L for c in nx])})")
        plane = self.add(f"PLANE('',{ax})")
        return self.add(f"ADVANCED_FACE('',({','.join(bounds)}),{plane},.T.)")

    def solid(self, body):
        self.verts, self.edges = {}, {}  # separate bodies never share topology
        z0, z1 = body["z0"], body["z1"]
        loops2d = [body["outer"]] + body["holes"]
        faces = [
            self.face([[(x, y, z0) for x, y in lp[::-1]] for lp in loops2d], (0, 0, -1)),
            self.face([[(x, y, z1) for x, y in lp] for lp in loops2d], (0, 0, 1)),
        ]
        for lp in loops2d:
            for k in range(len(lp)):
                (ax_, ay), (bx, by) = lp[k], lp[(k + 1) % len(lp)]
                dx, dy = bx - ax_, by - ay
                L = math.hypot(dx, dy)
                faces.append(self.face([[(ax_, ay, z0), (bx, by, z0), (bx, by, z1), (ax_, ay, z1)]],
                                       (dy / L, -dx / L, 0)))
        shell = self.add(f"CLOSED_SHELL('',({','.join(faces)}))")
        return self.add(f"MANIFOLD_SOLID_BREP('',{shell})")


def write_step(path, name, description, bodies):
    s = Step()
    app = s.add("APPLICATION_CONTEXT('automotive_design')")
    s.add(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,{app})")
    pc = s.add(f"PRODUCT_CONTEXT('',{app},'mechanical')")
    prod = s.add(f"PRODUCT('{name}','{name}','{description}',({pc}))")
    pdf = s.add(f"PRODUCT_DEFINITION_FORMATION('','',{prod})")
    pdc = s.add(f"PRODUCT_DEFINITION_CONTEXT('part definition',{app},'design')")
    pd = s.add(f"PRODUCT_DEFINITION('design','',{pdf},{pdc})")
    pds = s.add(f"PRODUCT_DEFINITION_SHAPE('','',{pd})")
    length = s.add("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))")
    angle = s.add("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
    solid_angle = s.add("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
    unc = s.add(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-05),{length},'distance_accuracy_value','')")
    ctx = s.add(f"(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT(({unc}))"
                f"GLOBAL_UNIT_ASSIGNED_CONTEXT(({length},{angle},{solid_angle}))"
                "REPRESENTATION_CONTEXT('',''))")
    solids = [s.solid(b) for b in bodies]
    origin = s.add(f"AXIS2_PLACEMENT_3D('',{s.point((0, 0, 0))},{s.direction((0, 0, 1))},{s.direction((1, 0, 0))})")
    rep = s.add(f"ADVANCED_BREP_SHAPE_REPRESENTATION('{name}',({','.join(solids + [origin])}),{ctx})")
    s.add(f"SHAPE_DEFINITION_REPRESENTATION({pds},{rep})")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    text = ("ISO-10303-21;\nHEADER;\n"
            f"FILE_DESCRIPTION(('{description}'),'2;1');\n"
            f"FILE_NAME('{path.name}','{stamp}',(''),(''),'','make_envelopes.py','');\n"
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\nENDSEC;\nDATA;\n"
            + "\n".join(s.lines) + "\nENDSEC;\nEND-ISO-10303-21;\n")
    path.write_text(text, encoding="ascii")


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "envelopes"
    out.mkdir(parents=True, exist_ok=True)
    for name, (desc, bodies, note) in ENVELOPES.items():
        write_step(out / f"{name}.step", name, desc, bodies)
        print(f"{name}.step  - {note}")
