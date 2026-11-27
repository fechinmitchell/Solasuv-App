#!/usr/bin/env python3
"""Is the lens actually moving? Reads back what the camera reports, not what we asked for.

Run with the lid open and the room light on, egg in the holder:
    sudo systemctl stop solasuv
    python3 focus_diag.py
    sudo systemctl start solasuv
"""
import os
from time import sleep

import numpy as np
from picamera2 import Picamera2
from libcamera import controls

OUT = os.path.expanduser("~/solasuv/focus_diag")
os.makedirs(OUT, exist_ok=True)

picam2 = Picamera2()

print("=== focus controls this camera advertises ===")
found = False
for name, spec in sorted(picam2.camera_controls.items()):
    if "Af" in name or "Lens" in name:
        print(f"  {name}: {spec}")
        found = True
if not found:
    print("  NONE — this camera has no controllable lens")
print()

picam2.configure(picam2.create_still_configuration(main={"size": (1536, 864)}))
picam2.start()
sleep(2)


def sharp(frame):
    g = frame[:, :, 1].astype(np.float32)
    h, w = g.shape
    g = g[h // 4:3 * h // 4, w // 4:3 * w // 4]
    return float(np.diff(g, axis=1).var() + np.diff(g, axis=0).var())


print("=== manual: what we asked for vs what came back ===")
for lp in (0.0, 2.0, 5.0, 7.0, 9.0, 11.0):
    # both controls in ONE call; set separately they are ignored on some builds
    picam2.set_controls({"AfMode": controls.AfModeEnum.Manual, "LensPosition": lp})
    sleep(1.0)
    md = picam2.capture_metadata()
    arr = picam2.capture_array()
    fn = os.path.join(OUT, f"manual_{lp:05.2f}.jpg")
    picam2.capture_file(fn)
    print(f"  asked {lp:5.2f}   reported {md.get('LensPosition', 'ABSENT')}"
          f"   sharpness {sharp(arr):10.1f}   {os.path.getsize(fn) // 1024} KB")

print()
print("=== autofocus: let the camera decide ===")
try:
    picam2.set_controls({"AfMode": controls.AfModeEnum.Auto})
    sleep(0.5)
    ok = picam2.autofocus_cycle()
    md = picam2.capture_metadata()
    arr = picam2.capture_array()
    fn = os.path.join(OUT, "autofocus.jpg")
    picam2.capture_file(fn)
    print(f"  success={ok}   LensPosition {md.get('LensPosition', 'ABSENT')}"
          f"   sharpness {sharp(arr):10.1f}   {os.path.getsize(fn) // 1024} KB")
except Exception as exc:
    print(f"  autofocus unavailable: {exc}")

picam2.stop()
print(f"\nimages in {OUT}")