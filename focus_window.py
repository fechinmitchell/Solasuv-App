#!/usr/bin/env python3
"""Force autofocus to look only at the egg, then sweep finely around what it finds.

Lid open, room light on, egg in the holder:
    sudo systemctl stop solasuv
    python3 focus_window.py
    sudo systemctl start solasuv
"""
import os
from time import sleep

import numpy as np
from picamera2 import Picamera2
from libcamera import controls

OUT  = os.path.expanduser("~/solasuv/focus_window")
SIZE = (1536, 864)
os.makedirs(OUT, exist_ok=True)

picam2 = Picamera2()
picam2.configure(picam2.create_still_configuration(main={"size": SIZE}))
picam2.start()
sleep(2)

# AfWindows is in sensor coordinates. Take the middle third of the full array.
x, y, w, h = picam2.camera_properties["ScalerCropMaximum"]
win = (x + w // 3, y + h // 3, w // 3, h // 3)
print(f"sensor array {w}x{h}, focus window {win}\n")


def sharp(frame, frac=3):
    """Gradient variance of the centre 1/frac of the frame."""
    g = frame[:, :, 1].astype(np.float32)
    fh, fw = g.shape
    g = g[fh // frac:(frac - 1) * fh // frac, fw // frac:(frac - 1) * fw // frac]
    return float(np.diff(g, axis=1).var() + np.diff(g, axis=0).var())


print("=== autofocus, restricted to the centre window ===")
picam2.set_controls({
    "AfMode":     controls.AfModeEnum.Auto,
    "AfMetering": controls.AfMeteringEnum.Windows,
    "AfWindows":  [win],
    "AfRange":    controls.AfRangeEnum.Macro,
})
sleep(0.5)
ok = picam2.autofocus_cycle()
md = picam2.capture_metadata()
chosen = md.get("LensPosition")
picam2.capture_file(os.path.join(OUT, "windowed_af.jpg"))
dist = f"{100 / chosen:.1f} cm" if chosen else "n/a"
print(f"  success={ok}  LensPosition {chosen}  ({dist})\n")

print("=== fine sweep, centre third only ===")
results = []
lp = 4.0
while lp <= 16.0:
    picam2.set_controls({"AfMode": controls.AfModeEnum.Manual, "LensPosition": lp})
    sleep(0.8)
    score = sharp(picam2.capture_array())
    fn = os.path.join(OUT, f"fine_{lp:05.2f}.jpg")
    picam2.capture_file(fn)
    results.append((lp, score))
    print(f"  LensPosition {lp:5.2f}  ({100 / lp:5.1f} cm)  sharpness {score:9.1f}"
          f"  {os.path.getsize(fn) // 1024} KB")
    lp = round(lp + 0.5, 2)

picam2.stop()

best = max(results, key=lambda r: r[1])
print(f"\npeak: LensPosition {best[0]:.2f}  ({100 / best[0]:.1f} cm)  sharpness {best[1]:.1f}")
print(f"images in {OUT}")