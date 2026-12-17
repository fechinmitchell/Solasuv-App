"""The rig's light banks, dimmable 0-100 %, and the blends a sweep tests.

To add a light later (white, blue, infrared...): wire its driver's dim/enable
input to a free GPIO and add one line to LIGHTS. The candle page, the light
lab sliders, sweeps and the capture blend all pick it up from here.

Dimming is PWM on the driver's enable pin. 0 % and 100 % are plain off/on
(no PWM at all), so the standard green / red / mixed captures are exactly as
before. Anything in between pulses the LED PWM_HZ times a second; the camera
must then expose for a whole number of pulses or the picture gets stripes,
which is what `pwm_safe_exposure` is for.
"""
import itertools, json

# key, BCM pin, label, wavelength (nm), colour for the UI
LIGHTS = (
    {"key": "green", "pin": 27, "label": "Green", "nm": 530, "colour": "#3fae5a"},
    {"key": "red",   "pin": 17, "label": "Red",   "nm": 660, "colour": "#d9463b"},
)
KEYS = tuple(l["key"] for l in LIGHTS)
PWM_HZ = 1000                     # 1 ms pulses: exposures are rounded to whole ms
PWM_PERIOD_US = 1_000_000 // PWM_HZ


def clean_levels(raw):
    """{key: int 0-100} for every known light, from a dict or JSON string."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    raw = raw or {}
    out = {}
    for k in KEYS:
        try:
            v = int(round(float(raw.get(k, 0))))
        except (TypeError, ValueError):
            v = 0
        out[k] = max(0, min(100, v))
    return out


def describe(levels):
    """'10% red + 90% green', 'green only', 'all off'."""
    on = [(levels.get(k, 0), l["label"].lower()) for k, l in zip(KEYS, LIGHTS) if levels.get(k, 0)]
    if not on:
        return "all off"
    if len(on) == 1 and on[0][0] == 100:
        return f"{on[0][1]} only"
    return " + ".join(f"{v}% {name}" for v, name in on)


def blend_key(levels):
    """Stable text key for grouping shots of the same blend."""
    return json.dumps({k: levels.get(k, 0) for k in KEYS})


def needs_pwm(levels):
    return any(0 < levels.get(k, 0) < 100 for k in KEYS)


def pwm_safe_exposure(exposure_us, gain, max_gain=16.0):
    """Round an exposure to whole PWM pulses and move the difference into gain.

    Returns (exposure_us, gain). Never shorter than one pulse."""
    n = max(1, round(exposure_us / PWM_PERIOD_US))
    new = n * PWM_PERIOD_US
    g = max(1.0, min(max_gain, gain * exposure_us / new))
    return new, g


def sweep_plan(mode, step, keys=KEYS):
    """The blends a sweep captures, in order.

    mix:  levels add up to 100 % (100/0, 90/10 ... 0/100 for two lights)
    grid: every light independently 0..100 % in `step`s (all-off left out)
    solo: each light alone at every level (a brightness curve per light)
    """
    step = max(1, min(100, int(step)))
    vals = sorted(set(range(0, 101, step)) | {100})
    plan = []
    if mode == "grid":
        for combo in itertools.product(vals, repeat=len(keys)):
            if any(combo):
                plan.append(dict(zip(keys, combo)))
    elif mode == "solo":
        for k in keys:
            for v in vals:
                if v:
                    plan.append({kk: (v if kk == k else 0) for kk in keys})
    else:
        for combo in itertools.product(vals, repeat=len(keys)):
            if sum(combo) == 100:
                plan.append(dict(zip(keys, combo)))
        if not plan:                      # step doesn't divide 100 for this many lights
            plan = [{kk: (100 if kk == k else 0) for kk in keys} for k in keys]
        plan.sort(key=lambda d: [-d[k] for k in keys])
    return [clean_levels(p) for p in plan]


class Light:
    """One LED bank on a driver's enable pin, dimmable 0-100 %.

    Has on(), off() and value like a gpiozero LED, so existing code works."""

    def __init__(self, spec, device):
        self.spec = spec
        self.key = spec["key"]
        self.dev = device
        self.level = 0
        self.set(0)

    def set(self, pct):
        pct = max(0, min(100, int(round(pct))))
        pin = self.dev.pin
        if pct in (0, 100):
            if pin.frequency:
                pin.frequency = None
            pin.state = 1 if pct == 100 else 0
        else:
            if not pin.frequency:
                pin.frequency = PWM_HZ
            # lgpio truncates state*100 to a whole percent; +0.5 stops 0.29
            # landing on 28.
            pin.state = (pct + 0.5) / 100
        self.level = pct

    def on(self):
        self.set(100)

    def off(self):
        self.set(0)

    @property
    def value(self):
        return self.level / 100


class Lights:
    """All the rig's light banks."""

    def __init__(self, specs=LIGHTS):
        from gpiozero import OutputDevice
        self.by_key = {s["key"]: Light(s, OutputDevice(s["pin"])) for s in specs}

    def __getitem__(self, key):
        return self.by_key[key]

    def __iter__(self):
        return iter(self.by_key.values())

    def set(self, levels):
        levels = clean_levels(levels)
        for k, light in self.by_key.items():
            light.set(levels.get(k, 0))
        return levels

    def off(self):
        for light in self:
            light.off()

    def levels(self):
        return {k: l.level for k, l in self.by_key.items()}

    def close(self):
        for light in self:
            light.off()
            light.dev.close()
