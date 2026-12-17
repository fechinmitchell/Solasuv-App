"""Fake candling pictures for tests: a backlit egg with veins and an embryo.

Rough physics, enough to check the scoring behaves: red light gets through
the egg well but shows blood vessels faintly; green light is absorbed more
by the contents but vessels show strongly (haemoglobin absorbs green).
"""
import numpy as np

H, W = 864, 1536


def egg_scene(seed=0, h=H, w=W, veins=True, embryo=True, axes=(300, 230), centre=None):
    """Per-pixel transmission for red and green light, and the egg mask."""
    rng = np.random.default_rng(seed)
    cy, cx = centre or (h / 2, w / 2)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    a, b = axes[0] * w / W, axes[1] * h / H
    r2 = ((xx - cx) / a) ** 2 + ((yy - cy) / b) ** 2
    egg = r2 <= 1
    t_red = np.where(egg, 0.85 - 0.25 * r2, 0).astype(np.float32)
    t_green = np.where(egg, 0.40 - 0.15 * r2, 0).astype(np.float32)
    vein = np.zeros((h, w), np.float32)
    if veins:                         # random wandering lines, 2-4 px wide
        for _ in range(60):
            y, x = cy + rng.uniform(-0.8, 0.8) * b, cx + rng.uniform(-0.8, 0.8) * a
            ang = rng.uniform(0, 2 * np.pi)
            width = rng.uniform(1.0, 2.2) * w / W
            for _ in range(int(160 * w / W)):
                ang += rng.normal(0, 0.15)
                y, x = y + np.sin(ang), x + np.cos(ang)
                y0, y1 = int(max(0, y - width)), int(min(h, y + width + 1))
                x0, x1 = int(max(0, x - width)), int(min(w, x + width + 1))
                vein[y0:y1, x0:x1] = 1
    vein *= egg
    dense = np.zeros((h, w), np.float32)
    if embryo:
        ey, ex = cy + 0.2 * b, cx - 0.15 * a
        dense = np.exp(-(((xx - ex) / (0.25 * a)) ** 2 + ((yy - ey) / (0.25 * b)) ** 2)) * egg
    t_red = t_red * (1 - 0.12 * vein) * (1 - 0.5 * dense)
    t_green = t_green * (1 - 0.55 * vein) * (1 - 0.8 * dense)
    return {"red": t_red, "green": t_green, "egg": egg, "centre": (cx, cy), "axes": (a, b)}


def render(scene, levels, exposure=1.0, gain=1.0, read_noise=1.2, seed=1,
           banding=0.0, band_period=48, ambient=2.0):
    """Camera picture (uint8 RGB) for light levels {'red': 0-100, 'green': 0-100}.

    exposure*gain scales brightness; noise grows with gain. banding adds the
    stripes a PWM-dimmed LED makes on a rolling shutter.
    """
    rng = np.random.default_rng(seed)
    lr, lg = levels.get("red", 0) / 100, levels.get("green", 0) / 100
    k = 255 * exposure * gain
    r = k * (lr * scene["red"] + 0.03 * lg * scene["green"])
    g = k * (lg * scene["green"] + 0.05 * lr * scene["red"])
    bl = 0.15 * g + 0.05 * r
    img = np.stack([r, g, bl], axis=2) + ambient
    if banding:
        rows = 1 + banding * np.sin(2 * np.pi * np.arange(img.shape[0]) / band_period)
        img = img * rows[:, None, None]
    shot = rng.poisson(np.maximum(img, 0) / max(gain, 0.1)) * max(gain, 0.1)
    img = shot + rng.normal(0, read_noise * gain, img.shape)
    return np.clip(np.round(img), 0, 255).astype(np.uint8)


def auto_expose(scene, levels, target=110.0, max_exposure=40.0):
    """What an auto-exposure aiming the egg's brightest channel at `target` picks."""
    probe = render(scene, levels, exposure=1.0, gain=1.0, read_noise=0, ambient=0)
    level = float(probe.max(axis=2)[scene["egg"]].mean()) or 0.01
    e = min(max_exposure, target / level)
    gain = 1.0
    if e >= max_exposure * 0.999 and level * e < target:
        gain = min(16.0, target / (level * e))
    return e, gain
