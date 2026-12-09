"""
jog_steppers.py - keyboard control of the turret's pan and tilt steppers.

Board : BTT SKR Mini E3 V3.0 running the stock Marlin firmware, USB to the PC
Pan   : motor plugged into the XM port  (Marlin X axis)
Tilt  : motor plugged into the YM port  (Marlin Y axis)

Positions are in DEGREES OF THE TURRET (after the gearing), because the
script sets Marlin's steps-per-unit so that 1 "mm" = 1 degree.

Needs pyserial:   py -m pip install pyserial
Run:              py jog_steppers.py          (auto-finds the board)
                  py jog_steppers.py COM5     (or name the port)

KEYS
  A / D       pan left / right
  W / S       tilt up / down
  1..5        step size: 0.5, 1, 5, 15, 45 degrees
  [ / ]       slower / faster
  Z           set current position as zero
  C           go back to zero
  P           ask the board where it thinks it is (M114)
  H           read the hall sensors (M119)
  G           type any G-code line yourself
  SPACE       stop now (M410 quick-stop)
  Q           quit (motors are released)
"""

import sys
import time
import threading

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    sys.exit("pyserial is missing. Install it with:  py -m pip install pyserial")

try:
    import msvcrt  # Windows single-key input
except ImportError:
    sys.exit("This script uses Windows keyboard input (msvcrt). Run it on the PC.")

# ---------------- turret settings (edit these) ----------------
MICROSTEPS     = 16      # stock BTT firmware drives TMC2209s at 16 microsteps
MOTOR_STEPS    = 200     # 1.8 degree motor
PAN_RATIO      = 6.0     # 90T ring / 15T pinion
TILT_RATIO     = 3.0     # 45T bevel / 15T pinion
MOTOR_CURRENT  = 750     # mA RMS, motors are rated 1.0 A
PAN_INVERT     = False   # flip if A/D turn the wrong way
TILT_INVERT    = False   # flip if W/S tilt the wrong way
LIMIT_DEG      = 360     # refuse moves past +/- this from zero (no slip rings yet)
STEP_SIZES     = [0.5, 1, 5, 15, 45]
SPEEDS         = [10, 20, 40, 60, 90]   # deg/s
# --------------------------------------------------------------

PAN_STEPS_PER_DEG  = MOTOR_STEPS * MICROSTEPS * PAN_RATIO / 360.0   # 53.333
TILT_STEPS_PER_DEG = MOTOR_STEPS * MICROSTEPS * TILT_RATIO / 360.0  # 26.667


def find_port():
    ports = list(serial.tools.list_ports.comports())
    for p in ports:  # SKR Mini E3 V3 is an STM32 USB serial device (VID 0483)
        if p.vid == 0x0483:
            return p.device
    if len(ports) == 1:
        return ports[0].device
    print("Could not pick the board automatically. Ports found:")
    for p in ports:
        print(f"  {p.device}  {p.description}")
    sys.exit("Run again with the port, e.g.:  py jog_steppers.py COM5")


class Board:
    def __init__(self, port):
        self.ser = serial.Serial(port, 115200, timeout=0.1)
        self.lines = []
        self.ok = threading.Event()
        self.lock = threading.Lock()
        self.running = True
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        buf = b""
        while self.running:
            try:
                buf += self.ser.read(256)
            except serial.SerialException:
                print("\n!! Lost the USB connection to the board.")
                self.running = False
                return
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode(errors="replace").strip()
                if not line:
                    continue
                if line.startswith("ok"):
                    self.ok.set()
                elif line.startswith("echo:busy"):
                    pass
                else:
                    print("   board> " + line)
                    if "Error" in line or "Kill" in line or "MINTEMP" in line:
                        print("   !! The board reported an error. A MINTEMP or Kill message means Marlin halted; see src/turret/docs/MARLIN_SETUP.md.")

    def send(self, gcode, timeout=10.0):
        with self.lock:
            self.ok.clear()
            self.ser.write((gcode + "\n").encode())
            if not self.ok.wait(timeout):
                print(f"   (no 'ok' for: {gcode})")
                return False
            return True

    def close(self):
        self.running = False
        time.sleep(0.2)
        self.ser.close()


def main():
    port = sys.argv[1] if len(sys.argv) > 1 else find_port()
    print(f"Connecting to {port} ...")
    b = Board(port)
    time.sleep(2.5)  # let Marlin finish its boot messages

    if not b.send("M110 N0", timeout=5):
        sys.exit("The board is not answering. Is the firmware flashed and the right COM port chosen?")

    sx = -1 if PAN_INVERT else 1
    sy = -1 if TILT_INVERT else 1
    setup = [
        "M211 S0",                                                   # no soft travel limits
        f"M92 X{PAN_STEPS_PER_DEG:.4f} Y{TILT_STEPS_PER_DEG:.4f}",   # 1 unit = 1 turret degree
        "M203 X120 Y120",                                            # max speed deg/s
        "M201 X300 Y300",                                            # accel deg/s^2
        "M204 T300",
        f"M906 X{MOTOR_CURRENT} Y{MOTOR_CURRENT}",                   # driver current (needs 24 V on)
        "M84 S0",                                                    # don't time out and release motors
        "G92 X0 Y0",                                                 # here = zero
        "G91",                                                       # relative moves
        "M17 X Y",                                                   # energize motors
    ]
    for g in setup:
        b.send(g)

    pan = tilt = 0.0
    step_i, speed_i = 1, 1
    print(__doc__.split("KEYS")[1])
    print(f"Ready. step {STEP_SIZES[step_i]} deg, speed {SPEEDS[speed_i]} deg/s")

    def move(dpan, dtilt):
        nonlocal pan, tilt
        if abs(pan + dpan) > LIMIT_DEG or abs(tilt + dtilt) > LIMIT_DEG:
            print(f"   blocked: would pass +/-{LIMIT_DEG} deg from zero (cable wind-up)")
            return
        pan += dpan
        tilt += dtilt
        f = SPEEDS[speed_i] * 60  # Marlin F is units per minute
        b.send(f"G1 X{sx*dpan:.3f} Y{sy*dtilt:.3f} F{f}")
        print(f"   pan {pan:8.2f}   tilt {tilt:8.2f}")

    try:
        while b.running:
            if not msvcrt.kbhit():
                time.sleep(0.01)
                continue
            k = msvcrt.getwch().lower()
            step = STEP_SIZES[step_i]
            if k == "a":
                move(-step, 0)
            elif k == "d":
                move(step, 0)
            elif k == "w":
                move(0, step)
            elif k == "s":
                move(0, -step)
            elif k in "12345":
                step_i = int(k) - 1
                print(f"   step = {STEP_SIZES[step_i]} deg")
            elif k == "[":
                speed_i = max(0, speed_i - 1)
                print(f"   speed = {SPEEDS[speed_i]} deg/s")
            elif k == "]":
                speed_i = min(len(SPEEDS) - 1, speed_i + 1)
                print(f"   speed = {SPEEDS[speed_i]} deg/s")
            elif k == "z":
                b.send("M400")
                b.send("G92 X0 Y0")
                pan = tilt = 0.0
                print("   zero set here")
            elif k == "c":
                move(-pan, -tilt)
            elif k == "p":
                b.send("M114")
            elif k == "h":
                b.send("M119")
            elif k == "g":
                line = input("   G-code> ").strip()
                if line:
                    b.send(line, timeout=60)
            elif k == " ":
                b.send("M410")
                print("   STOP sent. Position is now uncertain: press Z once you've placed it.")
            elif k == "q":
                break
    finally:
        print("Releasing motors and closing.")
        try:
            b.send("M400", timeout=30)
            b.send("M18")
        except Exception:
            pass
        b.close()


if __name__ == "__main__":
    main()
