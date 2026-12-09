// Tilt-axis bevel gear pair — two-axis home defence turret
// 3:1 straight bevel, 90° shaft angle, module 1.25, 20° pressure angle
// Requires BOSL2: https://github.com/BelfrySCAD/BOSL2  (put in Documents\OpenSCAD\libraries\BOSL2)
//
// PART = "gear"     -> 45T gear for the tilt shaft (print back face down, hub up)
// PART = "pinion"   -> 15T pinion for the 17HE08-1004S motor (print hub up, small end on the bed)
// PART = "assembly" -> both gears meshed, for checking fit (don't print)
//
// Mesh geometry (all mm):
//   Pinion pitch base sits 28.125 mm from the tilt axis (along the motor axis).
//   Gear pitch base sits 9.375 mm from the motor axis (along the tilt axis).
//   The motor axis must pass through the tilt axis (bevel gear axes must intersect).

include <BOSL2/std.scad>
include <BOSL2/gears.scad>

PART = "assembly";   // [gear, pinion, assembly]

/* [Gear pair] */
MOD   = 1.25;   // module
ZG    = 45;     // tilt-shaft gear teeth
ZP    = 15;     // motor pinion teeth
FW    = 8;      // face width
PA    = 20;     // pressure angle
LASH  = 0.05;   // backlash allowance per gear; take up the rest by sliding the motor along its axis

/* [Tilt gear (45T)] */
G_BACKING = 4;     // solid material behind the teeth
G_BORE    = 8.3;   // bore for M8 axle; change to your tilt-shaft diameter + 0.3
G_HUB_D   = 20;
G_HUB_L   = 8;     // hub on the tooth side (toward the motor axis); stays clear of the pinion

/* [Motor pinion (15T)] */
P_BACKING = 3;
P_BORE    = 5.15;  // 5 mm motor shaft + clearance
P_FLAT    = 4.6;   // across-flat size of the D bore (shaft D-flat is 4.5)
P_HUB_D   = 14;
P_HUB_L   = 8;

/* [Set screws] */
SCREW_D = 3.3;     // M3 clearance
NUT_AF  = 5.8;     // M3 nut across flats + clearance
NUT_T   = 2.7;

$fn = 96;

RG = pitch_radius(mod=MOD, teeth=ZG);   // 28.125
RP = pitch_radius(mod=MOD, teeth=ZP);   //  9.375

module gear_teeth(teeth, mate, backing)
    bevel_gear(mod=MOD, teeth=teeth, mate_teeth=mate, shaft_angle=90,
               face_width=FW, pressure_angle=PA, backlash=LASH,
               spiral=0, cutter_radius=0, backing=backing, slices=1);

module d_bore(d, flat, h)
    intersection() {
        cylinder(d=d, h=h, $fn=48);
        translate([-d/2, -d/2, 0]) cube([flat, d, h]);   // flat on the +X side
    }

module tilt_gear() {
    top_z = 30;
    difference() {
        union() {
            gear_teeth(ZG, ZP, G_BACKING);
            // hub rising from the gear centre on the tooth side
            cylinder(d=G_HUB_D, h=G_HUB_L + 3);
        }
        translate([0,0,-20]) cylinder(d=G_BORE, h=60, $fn=48);
        // set screw near the top of the hub
        zc = G_HUB_L + 3 - 4;
        translate([0,0,zc]) rotate([0,90,0]) cylinder(d=SCREW_D, h=G_HUB_D, $fn=24);
        translate([G_BORE/2 + 1.2, -NUT_AF/2, zc - NUT_AF/2/cos(30)]) cube([NUT_T, NUT_AF, 40]);
    }
}

module motor_pinion() {
    difference() {
        union() {
            gear_teeth(ZP, ZG, P_BACKING);
            // hub on the back (toward the motor)
            bz = -P_BACKING - P_HUB_L + 0.01;
            translate([0,0,bz]) cylinder(d=P_HUB_D, h=P_HUB_L + 1);
        }
        translate([0,0,-40]) d_bore(P_BORE, P_FLAT, 80);
        // set screw onto the D-flat (+X), centred in the hub
        zc = -P_BACKING - P_HUB_L/2;
        translate([0,0,zc]) rotate([0,90,0]) cylinder(d=SCREW_D, h=P_HUB_D, $fn=24);
        // nut slot opens out the bottom of the hub (top when printed hub-up)
        translate([P_FLAT - P_BORE/2 + 1.0, -NUT_AF/2, zc - 40 + NUT_AF/2/cos(30)]) cube([NUT_T, NUT_AF, 40]);
    }
}

if (PART == "gear") tilt_gear();
else if (PART == "pinion") rotate([180,0,0]) motor_pinion();   // flipped for printing: hub up
else {
    color("silver") tilt_gear();
    color("steelblue")
        left(RG) up(RP) yrot(90) motor_pinion();   // phase verified: no tooth interference
}
