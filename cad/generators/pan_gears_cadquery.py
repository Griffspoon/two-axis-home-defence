"""Pan-axis herringbone gears — two-axis home defence turret.
15T pinion (on the pancake NEMA 17, rides with the turret) meshing inside a fixed 90T internal ring (in the base).
Module 1.25 (transverse), 20° pressure angle, 20° helix, 10 mm face (5 + 5 herringbone), 6:1.
Run: python pan_gears_cadquery.py   (needs: pip install cadquery)"""
import math, cadquery as cq
from cadquery import Vector as V

M_, PA, HELIX = 1.25, math.radians(20), math.radians(20)
ZP, ZR = 15, 90
FW = 10.0                      # total face width (two 5 mm helical halves)
LASH = 0.05                    # tooth-thickness change per gear at the pitch circle (mm)
CD = M_ * (ZR - ZP) / 2        # centre distance = 46.875

def inv(a): return math.tan(a) - a

def gear_wire(Z, s_pitch, r_add, r_ded, n=10):
    """External involute gear outline (transverse plane) at z=0, tooth 0 centred on +X."""
    R = M_ * Z / 2; rb = R * math.cos(PA); psi = s_pitch / (2 * R)
    def half(r):
        r = max(r, rb); return psi + inv(PA) - inv(math.acos(rb / r))
    r0 = max(rb, r_ded)
    rs = [r0 + (r_add - r0) * i / n for i in range(n + 1)]
    P = lambda r, a: V(r * math.cos(a), r * math.sin(a), 0)
    edges = []
    for i in range(Z):
        c = 2 * math.pi * i / Z
        c1 = 2 * math.pi * (i + 1) / Z
        right = [P(r, c - half(r)) for r in rs]
        left = [P(r, c + half(r)) for r in reversed(rs)]
        if r_ded < r0:
            edges.append(cq.Edge.makeLine(P(r_ded, c - half(r0)), right[0]))
        edges.append(cq.Edge.makeSpline(right))
        edges.append(cq.Edge.makeThreePointArc(right[-1], P(r_add, c), left[0]))
        edges.append(cq.Edge.makeSpline(left))
        end = P(r_ded, c + half(r0))
        if r_ded < r0:
            edges.append(cq.Edge.makeLine(left[-1], end))
        nxt = P(r_ded, c1 - half(r0))
        edges.append(cq.Edge.makeThreePointArc(end, P(r_ded, (c + c1) / 2), nxt))
    return cq.Wire.assembleEdges(edges)

def herringbone(wire, R):
    """Two opposite-hand helical halves; twist chosen so the helix angle is HELIX at radius R."""
    h = FW / 2
    tw = math.degrees(h * math.tan(HELIX) / R)
    lower = cq.Solid.extrudeLinearWithRotation(wire, [], V(0, 0, 0), V(0, 0, h), tw)
    w2 = wire.rotate(V(0, 0, 0), V(0, 0, 1), tw).translate(V(0, 0, h))
    upper = cq.Solid.extrudeLinearWithRotation(w2, [], V(0, 0, h), V(0, 0, h), -tw)
    return lower.fuse(upper).clean()

SCREW, NAF, NT = 3.3, 5.8, 2.7
nh = NAF / 2 / math.cos(math.radians(30))
def box(x0, x1, y0, y1, z0, z1): return cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, V(x0, y0, z0))

def pan_pinion():
    R = M_ * ZP / 2
    w = gear_wire(ZP, M_ * math.pi / 2 - LASH, R + M_, R - 1.25 * M_)
    g = herringbone(w, R)
    HUB_D, HUB_L, BORE, FLAT = 14.0, 7.0, 5.15, 4.6
    g = g.fuse(cq.Solid.makeCylinder(HUB_D / 2, HUB_L + 0.5, V(0, 0, FW - 0.5)))
    d = cq.Solid.makeCylinder(BORE / 2, 60, V(0, 0, -20)).intersect(box(-BORE / 2, -BORE / 2 + FLAT, -5, 5, -20, 40))
    g = g.cut(d)
    zc = FW + HUB_L / 2
    g = g.cut(cq.Solid.makeCylinder(SCREW / 2, HUB_D, V(0, 0, zc), V(1, 0, 0)))
    g = g.cut(box(FLAT - BORE / 2 + 1.0, FLAT - BORE / 2 + 1.0 + NT, -NAF / 2, NAF / 2, zc - nh, 60))
    return g.clean()

def pan_ring(OD=125.0, FLANGE_OD=140.0, FLANGE_T=3.0, HOLES=6, HOLE_D=3.4, HOLE_PCD=132.0):
    R = M_ * ZR / 2
    # cutter = external gear whose teeth are the ring's tooth spaces
    cutter_w = gear_wire(ZR, M_ * math.pi / 2 + LASH, R + 1.25 * M_, R - M_)
    cutter = herringbone(cutter_w, R)
    body = cq.Solid.makeCylinder(OD / 2, FW, V(0, 0, 0))
    flange = cq.Solid.makeCylinder(FLANGE_OD / 2, FLANGE_T, V(0, 0, -FLANGE_T)).cut(
             cq.Solid.makeCylinder(R + 1.25 * M_ + 1.0, FLANGE_T + 1, V(0, 0, -FLANGE_T - 0.5)))
    ring = body.fuse(flange).cut(cutter)
    for k in range(HOLES):
        a = 2 * math.pi * (k + 0.5) / HOLES
        ring = ring.cut(cq.Solid.makeCylinder(HOLE_D / 2, 20, V(HOLE_PCD / 2 * math.cos(a), HOLE_PCD / 2 * math.sin(a), -10)))
    return ring.clean()

if __name__ == "__main__":
    P = pan_pinion(); Rg = pan_ring()
    cq.exporters.export(cq.Workplane().add(P), "PanPinion_15T_m1.25_herringbone.step")
    cq.exporters.export(cq.Workplane().add(Rg), "PanRing_90T_internal_m1.25_herringbone.step")
    asm = cq.Assembly(name="pan_gear_pair")
    asm.add(Rg, name="PanRing_90T")
    asm.add(P.translate(V(CD, 0, 0)), name="PanPinion_15T")
    asm.save("PanGearPair_assembly_meshed.step")
