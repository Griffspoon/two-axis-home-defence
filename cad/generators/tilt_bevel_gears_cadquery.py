"""True B-rep straight bevel gears (Tredgold back-cone approximation) in CadQuery.
Tooth flanks are involutes of the virtual spur gear on the back cone, lofted (ruled)
toward the cone apex, so every flank line passes through the apex like a real straight bevel."""
import math, cadquery as cq
from cadquery import Vector as V

M_ = 1.25; PA = math.radians(20); FW = 8.0; LASH = 0.05   # LASH = tooth-thickness reduction per gear (mm, at heel)
ZG, ZP = 45, 15
XP = 0.20                       # profile shift: + on pinion, - on gear (avoids pinion undercut)

def inv(a): return math.tan(a) - a

def bevel(Z, Zmate, x, backing):
    d = math.atan2(Z, Zmate)                      # pitch cone half-angle
    R = M_ * Z / 2                                # heel pitch radius
    A = R / math.sin(d)                           # cone distance
    zA = A * math.cos(d)                          # apex height (heel pitch plane is z=0)
    s = (A - FW) / A                              # toe scale about the apex
    ha, hf = M_ * (1 + x), M_ * (1.25 - x)        # addendum / dedendum
    Zv = Z / math.cos(d); Rv = M_ * Zv / 2; rb = Rv * math.cos(PA)
    t_p = M_ * (math.pi / 2 + 2 * x * math.tan(PA)) - LASH
    psi = t_p / (2 * Rv)
    r_tip, r_root, r_sink = Rv + ha, Rv - hf, Rv - hf - 0.6
    def half_ang(r):
        if r <= rb: r = rb
        phi = math.acos(rb / r)
        return psi + inv(PA) - inv(phi)
    # 2-D tooth in (t, r) = (tangential, radial from virtual centre)
    r0 = max(rb, r_root)
    n = 14
    rs = [r0 + (r_tip - r0) * (i / n) ** 1.0 for i in range(n + 1)]
    right = [(r * math.sin(half_ang(r)), r * math.cos(half_ang(r))) for r in rs]
    th_tip = half_ang(r_tip)
    tipmid = (0.0, r_tip)
    root_r = (right[0][0], r_sink) if r_root < r0 else None
    # map 2-D (t, r) onto the back-cone plane at the heel
    nvec = V(math.cos(d), 0, math.sin(d)); yvec = V(0, 1, 0)
    Cv = V(0, 0, -R * math.tan(d))
    apex = V(0, 0, zA)
    def P3(t, r, scale=1.0):
        p = Cv + nvec * r + yvec * t
        return apex + (p - apex) * scale
    def wire(scale):
        R_ = [P3(t, r, scale) for t, r in right]
        L_ = [P3(-t, r, scale) for t, r in reversed(right)]
        b_r = P3(right[0][0], r_sink, scale); b_l = P3(-right[0][0], r_sink, scale)
        e = [cq.Edge.makeLine(b_l, b_r),
             cq.Edge.makeLine(b_r, R_[0]),
             cq.Edge.makeSpline(R_),
             cq.Edge.makeThreePointArc(R_[-1], P3(0, r_tip, scale), L_[0]),
             cq.Edge.makeSpline(L_),
             cq.Edge.makeLine(L_[-1], b_l)]
        return cq.Wire.assembleEdges(e)
    tooth = cq.Solid.makeLoft([wire(1.0), wire(s)], True)
    # blank (revolved): axis, back face, root cone, toe face
    Hr = (R - hf * math.cos(d), -hf * math.sin(d))
    Tr = (s * Hr[0], zA + s * (Hr[1] - zA))
    zbot = Hr[1] - backing
    prof = [(0, zbot), (Hr[0], zbot), (Hr[0], Hr[1]), (Tr[0], Tr[1]), (0, Tr[1])]
    blank = (cq.Workplane("XZ").polyline(prof).close().revolve(360, (0, 0, 0), (0, 1, 0))).val()
    teeth = [tooth.rotate(V(0, 0, 0), V(0, 0, 1), 360 / Z * i) for i in range(Z)]
    g = blank.fuse(*teeth).clean()
    info = dict(delta=math.degrees(d), R=R, A=A, zA=zA, zbot=zbot, toe_top=Tr[1], Rv=Rv, Zv=Zv,
                tip_heel=R + ha * math.cos(d))
    return g, info

SCREW, NAF, NT = 3.3, 5.8, 2.7
nh = NAF / 2 / math.cos(math.radians(30))
def cyl(d, h, z0, axis="Z"):
    c = cq.Solid.makeCylinder(d / 2, h, V(0, 0, z0), V(0, 0, 1))
    return c
def box(x0, x1, y0, y1, z0, z1): return cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, V(x0, y0, z0))

def tilt_gear():
    g, info = bevel(ZG, ZP, -XP, backing=4.0)
    G_BORE, HUB_D, HUB_TOP = 8.3, 20, 11.0
    g = g.fuse(cyl(HUB_D, HUB_TOP - info["zbot"], info["zbot"]))
    g = g.cut(cyl(G_BORE, 80, -40))
    zc = HUB_TOP - 4
    g = g.cut(cq.Solid.makeCylinder(SCREW / 2, HUB_D, V(0, 0, zc), V(1, 0, 0)))
    g = g.cut(box(G_BORE / 2 + 1.2, G_BORE / 2 + 1.2 + NT, -NAF / 2, NAF / 2, zc - nh, 60))
    return g.clean(), info

def motor_pinion():
    p, info = bevel(ZP, ZG, XP, backing=3.0)
    P_BORE, P_FLAT, HUB_D, HUB_BOT = 5.15, 4.6, 14, -11.0
    p = p.fuse(cyl(HUB_D, 0 - HUB_BOT, HUB_BOT))
    dcut = cyl(P_BORE, 80, -40).intersect(box(-P_BORE / 2, -P_BORE / 2 + P_FLAT, -5, 5, -40, 40))
    p = p.cut(dcut)
    zc = -7.0
    p = p.cut(cq.Solid.makeCylinder(SCREW / 2, HUB_D, V(0, 0, zc), V(1, 0, 0)))
    p = p.cut(box(P_FLAT - P_BORE / 2 + 1.0, P_FLAT - P_BORE / 2 + 1.0 + NT, -NAF / 2, NAF / 2, -60, zc + nh))
    return p.clean(), info


if __name__ == "__main__":
    # Run with: python tilt_bevel_gears_cadquery.py   (needs: pip install cadquery)
    G, gi = tilt_gear(); P, pi_ = motor_pinion()
    cq.exporters.export(cq.Workplane().add(G), "TiltGear_45T_m1.25_bevel_3to1.step")
    cq.exporters.export(cq.Workplane().add(P), "MotorPinion_15T_m1.25_bevel_3to1.step")
    asm = cq.Assembly(name="tilt_bevel_pair")
    asm.add(G, name="TiltGear_45T")
    asm.add(P.rotate(V(0,0,0), V(0,1,0), 90).translate(V(-28.125, 0, 9.375)), name="MotorPinion_15T")
    asm.save("TiltBevelPair_assembly_meshed.step")
    print("gear", gi); print("pinion", pi_)
