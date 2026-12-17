"""Light lab: take pictures under different light blends and score how much of
the egg each one shows (visibility.py).

A sweep runs in a background thread holding the rig's hardware lock. For each
angle it shoots every blend in the plan (lights.sweep_plan), then the first
blend again as a drift check (did the egg move or the LEDs warm up?), then
turns the egg. Each shot:

  1. sets the light levels and switches white balance off (fixed colour gains),
     so a blend shows as the colour it really is, not neutralised;
  2. lets auto exposure settle on that blend;
  3. locks the exposure, rounded to whole PWM pulses when a light is dimmed
     (no stripes), and takes the picture;
  4. scores it and saves a visibility map next to it.

Results live in two tables (blend_tests, blend_shots) separate from the egg
labels, and pictures in ~/solasuv/blends/<test_id>/.
"""
import os, json, threading, traceback
from datetime import datetime
from time import sleep, monotonic

import lights as lightdefs
import visibility

FIXED_COLOUR_GAINS = (1.0, 1.0)   # raw sensor colour: red light reads as red, green as green
AE_TIMEOUT_S = 4.0
MAX_SHOTS = 400
MODES = ("mix", "grid", "solo", "single")
DRIFT_WARN = 5.0                  # points of visible % between the first and last shot of a blend
CLEAN_SPREAD = 5.0                # repeat shots closer than this agree


def add_lab_tables(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS blend_tests (
        id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, finished_at TEXT,
        egg_id TEXT, mode TEXT, step INTEGER, angles INTEGER, repeats INTEGER,
        planned INTEGER, status TEXT, note TEXT, error TEXT);
    CREATE TABLE IF NOT EXISTS blend_shots (
        id INTEGER PRIMARY KEY AUTOINCREMENT, test_id INTEGER, seq INTEGER,
        angle INTEGER, rep INTEGER, drift INTEGER DEFAULT 0, levels TEXT,
        filename TEXT, map_filename TEXT, captured_at TEXT,
        exposure_us INTEGER, analogue_gain REAL, ae_exposure_us INTEGER, ae_gain REAL,
        visible_pct REAL, exposed_pct REAL, clipped_pct REAL, dark_pct REAL,
        clarity REAL, contrast_pct REAL, banding_pct REAL, egg_found INTEGER,
        metrics TEXT);
    """)


class Lab:
    def __init__(self, picam2, bank, hw_lock, db, data_dir, rotate, steps_per_rev,
                 led_settle=0.8, log=None):
        self.cam, self.bank, self.hw_lock, self.db = picam2, bank, hw_lock, db
        self.dir = os.path.join(data_dir, "blends")
        self.rotate, self.steps_per_rev, self.led_settle = rotate, steps_per_rev, led_settle
        self.log = log
        self.state = {"running": False}
        self._cancel = threading.Event()
        self._thread = None
        cc = getattr(picam2, "camera_controls", {}) or {}
        self.new_ae = "ExposureTimeMode" in cc     # libcamera 0.5+: Auto/Manual modes

    # ------------------------------------------------------------ camera
    def camera_auto(self):
        """Back to normal: auto exposure and auto white balance."""
        c = {"AwbEnable": True}
        if self.new_ae:
            c.update(ExposureTimeMode=0, AnalogueGainMode=0)
        else:
            c.update(AeEnable=True, ExposureTime=0, AnalogueGain=0)
        self.cam.set_controls(c)

    def camera_fixed_colour(self):
        """Auto exposure, but white balance fixed so blends keep their colour."""
        c = {"AwbEnable": False, "ColourGains": FIXED_COLOUR_GAINS}
        if self.new_ae:
            c.update(ExposureTimeMode=0, AnalogueGainMode=0)
        else:
            c.update(AeEnable=True, ExposureTime=0, AnalogueGain=0)
        self.cam.set_controls(c)

    def _lock_exposure(self, exposure_us, gain):
        c = {"ExposureTime": int(exposure_us), "AnalogueGain": float(gain)}
        if self.new_ae:
            c.update(ExposureTimeMode=1, AnalogueGainMode=1)
        else:
            c["AeEnable"] = False
        self.cam.set_controls(c)

    def _settle_ae(self):
        """Wait until exposure x gain stops changing (or AE says it's locked)."""
        hist, t0, meta = [], monotonic(), {}
        while monotonic() - t0 < AE_TIMEOUT_S:
            meta = self.cam.capture_metadata()
            if meta.get("AeLocked") or meta.get("AeState") == 2:
                return meta, True
            hist.append((meta.get("ExposureTime") or 0) * (meta.get("AnalogueGain") or 1))
            if len(hist) >= 4:
                last = hist[-4:]
                if max(last) - min(last) <= 0.03 * max(max(last), 1):
                    return meta, True
        return meta, False

    def shoot(self, levels, path, noise_path=None):
        """One picture under `levels`. Caller holds the hardware lock and calls
        camera_auto() when done. Returns the exposure details.

        With noise_path, a second frame is saved straight after: the
        difference between the two is the camera noise visibility.py needs."""
        levels = self.bank.set(levels)
        self.camera_fixed_colour()
        sleep(self.led_settle)
        meta, settled = self._settle_ae()
        ae_exp = int(meta.get("ExposureTime") or 10000)
        ae_gain = float(meta.get("AnalogueGain") or 1.0)
        if lightdefs.needs_pwm(levels):
            exp, gain = lightdefs.pwm_safe_exposure(ae_exp, ae_gain)
        else:
            exp, gain = ae_exp, ae_gain
        self._lock_exposure(exp, gain)
        for _ in range(20):                        # controls take a few frames to apply
            m = self.cam.capture_metadata()
            if abs((m.get("ExposureTime") or 0) - exp) <= max(0.03 * exp, 60):
                break
        req = self.cam.capture_request()
        try:
            req.save("main", path)
            meta = req.get_metadata()
        finally:
            req.release()
        if noise_path:
            req = self.cam.capture_request()
            try:
                req.save("main", noise_path)
            finally:
                req.release()
        return {"levels": levels, "exposure_us": meta.get("ExposureTime"),
                "analogue_gain": meta.get("AnalogueGain"),
                "ae_exposure_us": ae_exp, "ae_gain": ae_gain, "ae_settled": settled,
                "colour_gains": list(FIXED_COLOUR_GAINS)}

    # ------------------------------------------------------------ sweeps
    def plan(self, mode, step, levels=None):
        if mode == "single":
            return [lightdefs.clean_levels(levels)]
        return lightdefs.sweep_plan(mode, step)

    def start(self, mode="mix", step=10, angles=1, repeats=1, egg_id=None, note=None,
              levels=None):
        """Start a sweep in the background. Returns (test_id, None) or (None, why)."""
        if self.state.get("running"):
            return None, "A light test is already running."
        mode = mode if mode in MODES else "mix"
        angles = max(1, min(8, int(angles)))
        repeats = max(1, min(5, int(repeats)))
        plan = self.plan(mode, step, levels)
        if not plan or not any(any(p.values()) for p in plan):
            return None, "Nothing to test: every light is at 0 %."
        drift = mode != "single"
        planned = angles * (len(plan) * repeats + (1 if drift else 0))
        if planned > MAX_SHOTS:
            return None, f"That would be {planned} pictures; keep it under {MAX_SHOTS}."
        if not self.hw_lock.acquire(blocking=False):
            return None, "The rig is busy (capture, spin or focus). Try again in a moment."
        try:
            with self.db() as con:
                cur = con.execute("""INSERT INTO blend_tests
                    (started_at, egg_id, mode, step, angles, repeats, planned, status, note)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                    (now(), egg_id or None, mode, int(step), angles, repeats, planned,
                     "running", note or None))
                test_id = cur.lastrowid
            self._cancel.clear()
            self.state = {"running": True, "test_id": test_id, "done": 0, "total": planned,
                          "current": None, "last": None, "started": monotonic()}
            self._thread = threading.Thread(
                target=self._run, args=(test_id, plan, angles, repeats, drift), daemon=True)
            self._thread.start()
        except Exception:
            self.hw_lock.release()
            raise
        return test_id, None

    def cancel(self):
        self._cancel.set()

    def status(self):
        s = dict(self.state)
        if s.get("running") and s.get("done"):
            per = (monotonic() - s["started"]) / s["done"]
            s["eta_s"] = round(per * (s["total"] - s["done"]))
        s.pop("started", None)
        return s

    def _run(self, test_id, plan, angles, repeats, drift):
        out_dir = os.path.join(self.dir, str(test_id))
        os.makedirs(out_dir, exist_ok=True)
        status, error, seq = "done", None, 0
        gap = self.steps_per_rev // angles
        turned = 0
        try:
            self.bank.off()
            for a in range(angles):
                shots = [(rep, lv, 0) for rep in range(repeats) for lv in plan]
                if drift:
                    shots.append((repeats, plan[0], 1))
                for rep, levels, is_drift in shots:
                    if self._cancel.is_set():
                        raise Cancelled()
                    self.state["current"] = lightdefs.describe(levels)
                    fname = f"s{seq:03d}_a{a}.jpg"
                    path = os.path.join(out_dir, fname)
                    npath = os.path.join(out_dir, f"s{seq:03d}_a{a}_noise.jpg")
                    info = self.shoot(levels, path, npath)
                    self.bank.off()
                    res = visibility.score(path, noise_frame=npath, keep_cells=True)
                    os.remove(npath)           # only needed for the noise measurement
                    mname = f"s{seq:03d}_a{a}_map.jpg"
                    visibility.visibility_map(path, res).save(os.path.join(out_dir, mname), quality=85)
                    res.pop("_cells", None)
                    res.update(ae_settled=info["ae_settled"], colour_gains=info["colour_gains"])
                    with self.db() as con:
                        con.execute("""INSERT INTO blend_shots
                            (test_id, seq, angle, rep, drift, levels, filename, map_filename,
                             captured_at, exposure_us, analogue_gain, ae_exposure_us, ae_gain,
                             visible_pct, exposed_pct, clipped_pct, dark_pct, clarity,
                             contrast_pct, banding_pct, egg_found, metrics)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (test_id, seq, a, rep, is_drift, json.dumps(levels), fname, mname,
                             now(), info["exposure_us"], info["analogue_gain"],
                             info["ae_exposure_us"], info["ae_gain"],
                             res["visible_pct"], res["exposed_pct"], res["clipped_pct"],
                             res["dark_pct"], res["clarity"], res["contrast_pct"],
                             res["banding_pct"], int(res["egg_found"]), json.dumps(res)))
                    seq += 1
                    self.state["done"] = seq
                    self.state["last"] = {"levels": lightdefs.describe(levels),
                                          "visible_pct": res["visible_pct"]}
                if a < angles - 1:
                    self.rotate(gap, 1)
                    turned += gap
        except Cancelled:
            status = "cancelled"
        except Exception as e:
            status, error = "failed", f"{type(e).__name__}: {e}"
            if self.log:
                self.log.error("light test %s failed\n%s", test_id, traceback.format_exc())
        finally:
            try:
                self.bank.off()
                self.camera_auto()
                if turned:
                    self.rotate(turned, -1)
            finally:
                self.hw_lock.release()
                with self.db() as con:
                    con.execute("UPDATE blend_tests SET status=?, error=?, finished_at=? WHERE id=?",
                                (status, error, now(), test_id))
                self.state = {"running": False, "test_id": test_id, "finished": status,
                              "error": error}


class Cancelled(Exception):
    pass


def now():
    return datetime.now().isoformat(timespec="seconds")


# ------------------------------------------------------------ results
def summarise(shots):
    """Group a test's shots by blend and rank them. `shots` are sqlite rows/dicts.

    Returns {"blends": [...best first], "drift": [...], "warnings": [...]}."""
    groups = {}
    for s in shots:
        if s["drift"]:
            continue
        levels = lightdefs.clean_levels(s["levels"])
        g = groups.setdefault(lightdefs.blend_key(levels), {"levels": levels, "shots": []})
        g["shots"].append(dict(s))
    blends = []
    for g in groups.values():
        ss = g["shots"]
        mean = lambda k: round(sum((x[k] or 0) for x in ss) / len(ss), 1)
        by_angle = {}
        for x in ss:
            by_angle.setdefault(x["angle"], []).append(x["visible_pct"] or 0)
        spread = max((max(v) - min(v) for v in by_angle.values() if len(v) > 1), default=None)
        blends.append({
            "levels": g["levels"], "label": lightdefs.describe(g["levels"]),
            "n": len(ss), "visible_pct": mean("visible_pct"), "clarity": mean("clarity"),
            "exposed_pct": mean("exposed_pct"), "clipped_pct": mean("clipped_pct"),
            "dark_pct": mean("dark_pct"), "contrast_pct": mean("contrast_pct"),
            "banding_pct": round(max((x["banding_pct"] or 0) for x in ss), 2),
            "egg_found": all(x["egg_found"] for x in ss),
            "spread": None if spread is None else round(spread, 1),
            "exposure_ms": round(sum((x["exposure_us"] or 0) for x in ss) / len(ss) / 1000, 1),
            "gain": round(sum((x["analogue_gain"] or 0) for x in ss) / len(ss), 2),
            "shots": sorted(ss, key=lambda x: (x["angle"], x["rep"])),
            "order": [g["levels"][k] for k in lightdefs.KEYS],   # plan order for charts
        })
    # Best first: most of the egg visible; within 2 points, the clearer picture.
    blends.sort(key=lambda b: (-round(b["visible_pct"] / 2), -b["clarity"], -b["visible_pct"]))
    for i, b in enumerate(blends):
        b["rank"] = i + 1

    drift = []
    for s in shots:
        if not s["drift"]:
            continue
        first = next((x for x in shots if not x["drift"] and x["angle"] == s["angle"]
                      and x["levels"] == s["levels"] and x["rep"] == 0), None)
        if first:
            drift.append({"angle": s["angle"], "first": first["visible_pct"],
                          "last": s["visible_pct"],
                          "change": round((s["visible_pct"] or 0) - (first["visible_pct"] or 0), 1)})

    warns = []
    if any(abs(d["change"]) > DRIFT_WARN for d in drift):
        warns.append("The same blend scored differently at the start and the end of the test: "
                     "the egg may have moved or the LEDs warmed up. Run it again before trusting small differences.")
    if any(b["spread"] is not None and b["spread"] > CLEAN_SPREAD for b in blends):
        warns.append("Repeat shots of the same blend disagree by more than 5 points: treat gaps smaller than that as a tie.")
    if any(b["banding_pct"] >= visibility.BANDING_WARN for b in blends):
        warns.append("Some dimmed blends show stripes (LED flicker against the camera). Their scores are lower than they should be.")
    if blends and not all(b["egg_found"] for b in blends):
        warns.append("The egg wasn't found in some pictures, so the centre of the frame was scored instead.")
    if len(blends) > 1 and blends[0]["visible_pct"] < 5:
        warns.append("Almost nothing is visible under any blend. Is this a clear (infertile) egg? "
                     "Use a developing egg (about day 5 to 12) to compare lights; 'light gets through' still compares them.")
    return {"blends": blends, "drift": drift, "warnings": warns}
