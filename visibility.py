#!/usr/bin/env python3
"""How much of the inside of an egg a candling picture shows.

score(image) finds the egg, then splits its inside into small squares and asks,
for each square: is there enough light in at least one colour channel (not
black, not blown out), and does that channel show structure (veins, embryo
edges, air cell line) clearly above the camera's own noise? The headline,
`visible_pct`, is the share of the egg's inside where the answer is yes.

Every number is relative to the picture itself, so shots taken with different
exposures, gains and light blends can be compared on the same egg.

Benchmark on a developing egg (about day 5 to 12). A clear egg has little
inside to see, so it scores low under any light; use `exposed_pct` (how much
of the egg the light gets through) to compare lights on such an egg.

numpy + Pillow only; scipy is used when present to drop stray bright spots.

    python3 visibility.py PHOTO.jpg [...]        # score single shots
    python3 visibility.py ~/solasuv/images       # average per light over all captures
    python3 visibility.py PHOTO.jpg --map out/   # also save a picture of what counts as visible
"""
import os, sys, json, argparse
import numpy as np
from PIL import Image

WORK_WIDTH   = 768    # pictures are scored at this width so results don't depend on resolution
CLIP         = 250    # a channel at or above this is blown out
DARK         = 16     # a channel below this is too dark to trust (8-bit JPEG)
CELL         = 24     # square size (pixels at WORK_WIDTH)
INNER        = 0.85   # score the inside of the egg, not the glowing rim
CELL_OK_FRAC = 0.8    # share of a square's pixels that must be properly exposed
SNR_MIN      = 3.0    # structure must be this many times the camera noise
CONTRAST_MIN = 0.01   # and at least 1 % of the local brightness
FINE, COARSE = 1, 6   # box-blur radii of the detail band-pass (veins are a few pixels wide)
NOISE_FLOOR  = 0.5    # 8-bit JPEG: never assume less noise than this
CELL_CLIP    = 0.2    # a square with more blown-out pixels than this is lost
BANDING_WARN = 1.5    # stripe strength (% of brightness) worth a warning

VERSION = 2           # bump when the scoring changes, so old and new results aren't mixed


# ------------------------------------------------------------------ basics
def load(src):
    """RGB uint8 array at WORK_WIDTH from a path, PIL image or array."""
    im = src if isinstance(src, Image.Image) else (
        Image.fromarray(src) if isinstance(src, np.ndarray) else Image.open(src))
    im = im.convert("RGB")
    if im.width != WORK_WIDTH:
        h = max(1, round(im.height * WORK_WIDTH / im.width))
        im = im.resize((WORK_WIDTH, h), Image.BOX)
    return np.asarray(im)


def box_blur(a, r, axes=(0, 1)):
    """Three box passes of radius r (close to a Gaussian), edges padded."""
    a = np.asarray(a, dtype=np.float32)
    if r < 1:
        return a
    k = 2 * r + 1
    for _ in range(3):
        for axis in axes:
            pad = [(0, 0), (0, 0)]
            pad[axis] = (r + 1, r)
            c = np.cumsum(np.pad(a, pad, mode="edge"), axis=axis, dtype=np.float64)
            hi = np.take(c, range(k, c.shape[axis]), axis=axis)
            lo = np.take(c, range(0, c.shape[axis] - k), axis=axis)
            a = ((hi - lo) / k).astype(np.float32)
    return a


def band_pass(ch):
    return box_blur(ch, FINE) - box_blur(ch, COARSE)


_dog_gain = None
def dog_gain():
    """How much the band-pass scales pure noise of sigma 1 (measured once)."""
    global _dog_gain
    if _dog_gain is None:
        n = np.random.default_rng(0).standard_normal((256, 256)).astype(np.float32)
        _dog_gain = float(band_pass(n)[16:-16, 16:-16].std())
    return _dog_gain


def otsu(values):
    hist = np.bincount(np.clip(values, 0, 255).astype(np.uint8).ravel(), minlength=256)
    p = hist / max(hist.sum(), 1)
    w = np.cumsum(p)
    mu = np.cumsum(p * np.arange(256))
    with np.errstate(divide="ignore", invalid="ignore"):
        between = (mu[-1] * w - mu) ** 2 / (w * (1 - w))
    between[~np.isfinite(between)] = -1
    return int(np.argmax(between))


def noise_sigma(ch, mask):
    """Camera noise (sigma, 8-bit levels) from a Laplacian, on pixels inside mask."""
    c = ch.astype(np.float32)
    lap = (c[:-2, :-2] - 2 * c[:-2, 1:-1] + c[:-2, 2:]
           - 2 * c[1:-1, :-2] + 4 * c[1:-1, 1:-1] - 2 * c[1:-1, 2:]
           + c[2:, :-2] - 2 * c[2:, 1:-1] + c[2:, 2:])
    m = mask[1:-1, 1:-1]
    if m.sum() < 100:
        return NOISE_FLOOR
    # The kernel's weights square-sum to 36, so pure noise of sigma s gives
    # 6s here. The median ignores the few pixels on real edges (veins).
    return max(NOISE_FLOOR, float(np.median(np.abs(lap[m]))) / (0.6745 * 6))


# ------------------------------------------------------------------ the egg
def find_egg(img):
    """Locate the lit egg. Returns (info, inner mask)."""
    h, w = img.shape[:2]
    bright = box_blur(img.max(axis=2), 4)
    bg = float(np.percentile(bright, 5))
    top = float(np.percentile(bright, 99.5))
    t = max(bg + 6, bg + 0.15 * (top - bg), min(otsu(bright), bg + 0.5 * (top - bg)))
    mask = bright > t
    try:                                    # keep the biggest blob only
        from scipy import ndimage
        lab, n = ndimage.label(mask)
        if n > 1:
            sizes = np.bincount(lab.ravel())
            sizes[0] = 0
            mask = lab == sizes.argmax()
    except ImportError:
        pass
    # Fill each row between its first and last lit pixel: a dark embryo inside
    # the egg is still egg.
    rows = np.where(mask.any(axis=1))[0]
    filled = np.zeros_like(mask)
    for y in rows:
        xs = np.where(mask[y])[0]
        filled[y, xs[0]:xs[-1] + 1] = True
    area = filled.mean()
    inside = bright[filled].mean() if filled.any() else 0
    outside = bright[~filled].mean() if (~filled).any() else 0
    found = 0.02 < area < 0.9 and inside > 1.5 * outside + 5
    if found:
        ys, xs = np.nonzero(filled)
        cy, cx = ys.mean(), xs.mean()
        cov = np.cov(np.vstack([xs - cx, ys - cy]))
        evals, evecs = np.linalg.eigh(cov)
        a, b = 2 * np.sqrt(np.maximum(evals[::-1], 1))      # semi-axes of a filled ellipse
        theta = float(np.arctan2(evecs[1, 1], evecs[0, 1]))
    else:                                   # fall back to the centre of the frame
        cy, cx, a, b, theta = h / 2, w / 2, w / 6, h / 6, 0.0
    yy, xx = np.mgrid[0:h, 0:w]
    dx, dy = xx - cx, yy - cy
    u = (dx * np.cos(theta) + dy * np.sin(theta)) / (a * INNER)
    v = (-dx * np.sin(theta) + dy * np.cos(theta)) / (b * INNER)
    inner = (u * u + v * v) <= 1
    info = {"egg_found": bool(found), "egg_area_pct": round(100 * float(area), 1),
            "egg_centre": [round(float(cx)), round(float(cy))],
            "egg_axes": [round(float(a)), round(float(b))]}
    return info, inner


# ------------------------------------------------------------------ scoring
def score(src, noise_frame=None, keep_cells=False):
    """Score one picture. Returns a dict of plain numbers (see module doc).

    noise_frame: a second picture of the same scene taken straight after.
    Their difference is pure camera noise after the ISP's denoising and the
    JPEG, measured at the same scale as the detail, which is the honest
    yardstick. Without it, noise is estimated from the single picture, which
    reads low on JPEGs, so clarity reads high; compare like with like."""
    img = load(src)
    h, w = img.shape[:2]
    diff = None
    if noise_frame is not None:
        other = load(noise_frame)
        if other.shape == img.shape:
            diff = (img.astype(np.float32) - other.astype(np.float32)) / np.sqrt(2)
    info, inner = find_egg(img)
    n_in = int(inner.sum())
    mx = img.max(axis=2)
    clipped = (mx >= CLIP) & inner
    dark = (mx < DARK) & inner

    chans = []
    for c in range(3):
        ch = img[:, :, c].astype(np.float32)
        ok = (img[:, :, c] >= DARK) & (img[:, :, c] < CLIP)
        if (ok & inner).sum() < 0.01 * max(n_in, 1):
            continue                         # this light colour isn't in the picture
        chans.append({
            "c": c, "ok": ok, "detail": band_pass(ch), "mean": box_blur(ch, COARSE),
            "noise": noise_sigma(img[:, :, c], ok & inner) * dog_gain(),
            "noise_bp": None if diff is None else band_pass(diff[:, :, c]), "cell_noise": []})

    cells = []                               # (y, x, visible, best snr, best contrast)
    for y in range(0, h - CELL + 1, CELL):
        for x in range(0, w - CELL + 1, CELL):
            sl = (slice(y, y + CELL), slice(x, x + CELL))
            m = inner[sl]
            if m.mean() < 0.75:
                continue
            best_snr, best_con, vis = 0.0, 0.0, False
            if (clipped[sl] & m).sum() > CELL_CLIP * m.sum():
                cells.append((y, x, False, 0.0, 0.0))
                continue
            for ch in chans:
                if (ch["ok"][sl] & m).sum() < CELL_OK_FRAC * m.sum():
                    continue
                d = float(ch["detail"][sl][m].std())
                mean = float(ch["mean"][sl][m].mean())
                if ch["noise_bp"] is not None:
                    n = max(float(ch["noise_bp"][sl][m].std()), NOISE_FLOOR * dog_gain())
                    ch["cell_noise"].append(n)
                else:
                    n = ch["noise"]
                d = float(np.sqrt(max(0.0, d * d - n * n)))   # structure left once noise is taken out
                snr = d / n
                con = d / max(mean, 1.0)
                if snr >= SNR_MIN and con >= CONTRAST_MIN:
                    vis = True
                if snr > best_snr:
                    best_snr, best_con = snr, con
            cells.append((y, x, vis, best_snr, best_con))

    visible = [c for c in cells if c[2]]
    pct = lambda n, d: round(100.0 * n / d, 1) if d else 0.0
    res = dict(info)
    res.update({
        "visible_pct": pct(len(visible), len(cells)),
        "exposed_pct": pct(n_in - int(clipped.sum()) - int(dark.sum()), n_in),
        "clipped_pct": pct(int(clipped.sum()), n_in),
        "dark_pct": pct(int(dark.sum()), n_in),
        "clarity": round(float(np.median([c[3] for c in visible])), 2) if visible else 0.0,
        "contrast_pct": round(100 * float(np.median([c[4] for c in visible])), 2) if visible else 0.0,
        "banding_pct": banding(img, inner),
        "noise": {"RGB"[ch["c"]]: round((float(np.median(ch["cell_noise"])) if ch["cell_noise"]
                                         else ch["noise"]) / dog_gain(), 2) for ch in chans},
        "noise_method": "two frames" if diff is not None else "single frame",
        "cells": len(cells),
        "version": VERSION,
    })
    res["warnings"] = warnings(res)
    if keep_cells:
        res["_cells"] = cells
    return res


def banding(img, inner):
    """Horizontal stripes (LED PWM beating with the rolling shutter), as % of
    brightness. A stripe shifts a whole row, so each row's median ripple is
    taken; columns are measured the same way and their (texture) ripple is
    taken away, which leaves roughly the stripe amplitude (sd). ~0.5-0.9 on a
    clean egg; 1.5 or more means visible stripes."""
    s = img.astype(np.float32).sum(axis=2) + 1
    def ripple(axis):
        r = s / box_blur(s, 10, axes=(axis,)) - 1
        lines = r if axis == 0 else r.T
        m = inner if axis == 0 else inner.T
        meds = [np.median(line[k]) for line, k in zip(lines, m) if k.sum() >= 20]
        return float(np.std(meds)) if len(meds) >= 30 else 0.0
    rows, cols = ripple(0), ripple(1)
    return round(100 * float(np.sqrt(max(0.0, rows ** 2 - cols ** 2))), 2)


def warnings(r):
    out = []
    if not r["egg_found"]:
        out.append("No egg found: scored the centre of the frame instead.")
    if r["clipped_pct"] > 10:
        out.append(f"{r['clipped_pct']}% of the egg is blown out.")
    if r["dark_pct"] > 30:
        out.append(f"{r['dark_pct']}% of the egg is black.")
    if r["banding_pct"] >= BANDING_WARN:
        out.append("Stripes across the picture: dimmed lights are flickering against the camera.")
    return out


def rank_key(r):
    """Sort best first: most of the egg visible, then clearest detail."""
    return (-(r.get("visible_pct") or 0), -(r.get("clarity") or 0))


# ------------------------------------------------------------------ picture of the result
def visibility_map(src, res):
    """The picture with visible squares tinted green and the rest red."""
    img = load(src).astype(np.float32)
    out = img * 0.75
    for y, x, vis, _, _ in res["_cells"]:
        tint = np.array([40, 200, 90] if vis else [220, 60, 50], dtype=np.float32)
        blk = out[y:y + CELL, x:x + CELL]
        blk[:] = blk * 0.65 + tint * 0.35
        blk[0, :] = blk[:, 0] = tint * 0.6
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


# ------------------------------------------------------------------ command line
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="+", help="JPEG files or folders of captures")
    ap.add_argument("--map", metavar="DIR", help="save a visibility map per picture here")
    ap.add_argument("--json", action="store_true", help="print one JSON line per picture")
    a = ap.parse_args(argv)
    files = []
    for p in a.paths:
        p = os.path.expanduser(p)
        if os.path.isdir(p):
            for root, _, names in os.walk(p):
                files += [os.path.join(root, n) for n in sorted(names)
                          if n.lower().endswith((".jpg", ".jpeg", ".png")) and "_map" not in n]
        else:
            files.append(p)
    if not files:
        sys.exit("No pictures found.")
    by_light = {}
    if not a.json:
        print(f"{'picture':48} {'visible':>8} {'exposed':>8} {'clipped':>8} {'dark':>6} {'clarity':>8} {'bands':>6}")
    for f in files:
        r = score(f, keep_cells=bool(a.map))
        stem = os.path.splitext(os.path.basename(f))[0]
        light = stem.split("_", 1)[1] if "_" in stem else "?"
        by_light.setdefault(light, []).append(r)
        if a.map:
            os.makedirs(a.map, exist_ok=True)
            visibility_map(f, r).save(os.path.join(a.map, stem + "_map.jpg"), quality=85)
            r.pop("_cells")
        if a.json:
            print(json.dumps({"file": f, **r}))
        else:
            name = f if len(f) <= 48 else "…" + f[-47:]
            print(f"{name:48} {r['visible_pct']:7.1f}% {r['exposed_pct']:7.1f}% {r['clipped_pct']:7.1f}%"
                  f" {r['dark_pct']:5.1f}% {r['clarity']:8.1f} {r['banding_pct']:5.1f}%"
                  + ("  (no egg found)" if not r["egg_found"] else ""))
    if len(files) > 1 and not a.json:
        print("\nAverage per light:")
        for light, rs in sorted(by_light.items(), key=lambda kv: -np.mean([r["visible_pct"] for r in kv[1]])):
            print(f"  {light:10} {np.mean([r['visible_pct'] for r in rs]):5.1f}% visible  "
                  f"{np.mean([r['exposed_pct'] for r in rs]):5.1f}% exposed  "
                  f"clarity {np.mean([r['clarity'] for r in rs]):5.1f}  ({len(rs)} pictures)")


if __name__ == "__main__":
    main()
