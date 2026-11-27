#!/usr/bin/env python3
"""Report brightness of each focus-sweep frame, so we can tell dark from blown out."""
import glob
import os

import numpy as np
from PIL import Image

FOCUS = os.path.expanduser("~/solasuv/focus")

files = sorted(glob.glob(os.path.join(FOCUS, "*.jpg")))
if not files:
    raise SystemExit(f"no images in {FOCUS}")

print(f"{'file':<14} {'mean':>6} {'min':>5} {'max':>5} {'blown %':>8} {'dark %':>7}")
for f in files:
    a = np.asarray(Image.open(f).convert("L"), dtype=np.float32)
    h, w = a.shape
    c = a[h // 4:3 * h // 4, w // 4:3 * w // 4]       # same centre crop as the sweep
    print(f"{os.path.basename(f):<14} {c.mean():>6.1f} {c.min():>5.0f} "
          f"{c.max():>5.0f} {(c > 250).mean() * 100:>8.2f} {(c < 5).mean() * 100:>7.2f}")

a = np.asarray(Image.open(files[0]).convert("L"), dtype=np.float32)
print(f"\nwhole frame mean, first image: {a.mean():.1f}")