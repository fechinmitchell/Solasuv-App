#!/usr/bin/env python3
"""Focus sweep — find the lens position that gives the sharpest image of the egg.

Stop the app first, or the camera is already in use:
    sudo systemctl stop solasuv
    python3 focus_sweep.py
    sudo systemctl start solasuv
"""
import os
from time import sleep

import numpy as np
from picamera2 import Picamera2
from libcamera import controls
from gpiozero import LED

OUT        = os.path.expanduser("~/solasuv/focus")
RED_PIN    = 17
GREEN_PIN  = 27
LIGHT      = "green"      # green shows veins sharpest; set to "red" to compare
RESOLUTION = (1536, 864)

# 0.0 (infinity) to 12.0 dioptres in half steps. 1/dioptres = metres.
POSITIONS = [round(x * 0.5, 2) for x in range(0, 25)]

os.makedirs(OUT, exist_ok=True)

led   = LED(GREEN_PIN if LIGHT == "green" else RED_PIN)
other = LED(RED_PIN if LIGHT == "green" else GREEN_PIN)
other.off()

picam2 = Picamera2()
picam2.configure(picam2.create_still_configuration(main={"size": RESOLUTION}))
picam2.start()
sleep(2)


def sharpness(frame):
    """Variance of the centre crop's gradients. Higher = sharper."""
    g = frame[:, :, 1].astype(np.float32)        # green channel
    h, w = g.shape
    g = g[h // 4:3 * h // 4, w // 4:3 * w // 4]  # centre, where the egg is
    return float(np.diff(g, axis=1).var() + np.diff(g, axis=0).var())


results = []
try:
    picam2.set_controls({"AfMode": controls.AfModeEnum.Manual})
    led.on()
    sleep(1.0)

    for lp in POSITIONS:
        picam2.set_controls({"LensPosition": lp})
        sleep(0.6)
        score = sharpness(picam2.capture_array())
        fn = os.path.join(OUT, f"lp_{lp:05.2f}.jpg")
        picam2.capture_file(fn)
        results.append((lp, score))
        dist = f"{100 / lp:.0f} cm" if lp > 0 else "infinity"
        print(f"  LensPosition {lp:5.2f}  ({dist:>9})  sharpness {score:10.1f}")
finally:
    led.off()
    other.off()
    picam2.stop()

results.sort(key=lambda r: r[1], reverse=True)
print("\nsharpest five:")
for lp, score in results[:5]:
    dist = f"{100 / lp:.0f} cm" if lp > 0 else "infinity"
    print(f"  LensPosition {lp:5.2f}  ({dist:>9})  sharpness {score:10.1f}")

print(f"\nimages in {OUT} — check by eye before trusting the number")