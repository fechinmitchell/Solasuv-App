"""End-to-end run of the light lab against a fake camera and mock GPIO.

Run by test_lab_app.py in a fresh process (own HOME, own pins), once for each
libcamera exposure API. Exits non-zero on the first failed check.
"""
import os, sys, json, time, tempfile, sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["HOME"] = tempfile.mkdtemp(prefix="solasuv-test-")
os.environ["GPIOZERO_PIN_FACTORY"] = "mock"
os.environ["GPIOZERO_MOCK_PIN_CLASS"] = "mockpwmpin"
sys.path[:0] = [os.path.join(HERE, "stubs"), HERE, os.path.dirname(HERE)]

import picamera2          # noqa: E402  (the fake)
import app                # noqa: E402
import lights as L        # noqa: E402
import visibility         # noqa: E402

picamera2.Picamera2.levels_hook = staticmethod(app.bank.levels)
app.LED_SETTLE = 0
app.lab.led_settle = 0
turns = []
app.rotate = app.lab.rotate = lambda steps, direction=1: turns.append(steps * direction)
c = app.app.test_client()
DB = app.DB_FILE


def check(cond, what):
    if not cond:
        print("FAIL:", what)
        sys.exit(1)
    print("ok  ", what)


def wait_done(timeout=300):
    t0 = time.time()
    while app.lab.state.get("running"):
        if time.time() - t0 > timeout:
            check(False, "light test finishes in time")
        time.sleep(0.2)


def q(sql, *a):
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        return con.execute(sql, a).fetchall()
    finally:
        con.close()


print("libcamera API:", "new (ExposureTimeMode)" if app.lab.new_ae else "old (AeEnable)")

# --- pages
check(c.get("/lab").status_code == 200, "light lab page loads")
check(b"Light lab" in c.get("/candle").data, "candle page links to the light lab")

# --- live sliders
r = c.post("/lab/lights", json={"levels": {"green": 90, "red": 10}})
check(r.status_code == 200 and r.json["levels"] == {"green": 90, "red": 10}, "sliders set levels")
check(app.bank["red"].dev.pin.frequency == L.PWM_HZ, "dimmed light is PWM")
check(app.bank["green"].dev.pin.frequency == L.PWM_HZ and int(app.bank["green"].dev.pin.state * 100) == 90,
      "green duty is 90 %")
check(app.picam2.ctrl["awb"] is False, "white balance held fixed while blending live")
c.post("/lab/lights", json={"levels": {}})
check(app.bank.levels() == {"green": 0, "red": 0} and app.picam2.ctrl["awb"] is True,
      "all off puts the camera back to auto")

# --- an automatic mix sweep: 5 blends x 2 shots x 2 angles + drift checks
r = c.post("/lab/start", data={"mode": "mix", "step": 25, "angles": 2, "repeats": 2,
                               "egg_id": "T-001", "note": "test"})
check(r.status_code == 302 and "/lab/test/" in r.location, "sweep starts and redirects to results")
test_id = int(r.location.rstrip("/").split("/")[-1])
busy = c.post("/lab/lights", json={"levels": {"green": 50}})
check(busy.status_code == 409 or not app.lab.state.get("running"), "sliders refuse while a test runs")
cap = c.post("/capture", data={"egg_id": "T-001"})
check(not app.lab.state.get("running") or "lab_busy" in cap.location, "capture refuses while a test runs")
check(b"Running" in c.get(f"/lab/test/{test_id}").data or not app.lab.state.get("running"),
      "results page shows progress while running")
wait_done()
shots = q("SELECT * FROM blend_shots WHERE test_id=?", test_id)
test = q("SELECT * FROM blend_tests WHERE id=?", test_id)[0]
check(test["status"] == "done", f"test finished ({test['status']} {test['error']})")
check(len(shots) == 2 * (5 * 2 + 1) == test["planned"], f"all {test['planned']} pictures taken")
check(sum(s["drift"] for s in shots) == 2, "one drift check per angle")
check(all(os.path.exists(os.path.join(app.LAB_DIR, str(test_id), s[k]))
          for s in shots for k in ("filename", "map_filename")), "pictures and maps saved")
partial = [s for s in shots if L.needs_pwm(json.loads(s["levels"]))]
check(partial and all(s["exposure_us"] % L.PWM_PERIOD_US == 0 for s in partial),
      "dimmed blends exposed for whole PWM pulses")
check(max(s["banding_pct"] for s in shots) < visibility.BANDING_WARN, "no stripes in any shot")
check(all(s["egg_found"] for s in shots), "egg found in every shot")
check(sum(turns) == 0 and len(turns) == 2, "egg turned once and back")
check(app.bank.levels() == {"green": 0, "red": 0}, "lights off after the test")
check(app.picam2.ctrl["auto_exp"] and app.picam2.ctrl["awb"], "camera back to auto after the test")
check(app.hw_lock.acquire(blocking=False), "hardware lock released")
app.hw_lock.release()

import blendlab           # noqa: E402
summary = blendlab.summarise(shots)
best = summary["blends"][0]
check(best["levels"]["green"] >= 50, f"best blend is green-heavy on the fake egg ({best['label']}, {best['visible_pct']}%)")
worst = summary["blends"][-1]
check(best["visible_pct"] > worst["visible_pct"] + 20, f"sweep separates blends ({worst['label']} {worst['visible_pct']}%)")
check(all(b["spread"] is not None and b["spread"] <= 10 for b in summary["blends"]), "repeat shots agree")
check(all(abs(d["change"]) <= 5 for d in summary["drift"]), "drift check is steady")
page = c.get(f"/lab/test/{test_id}").data.decode()
check("Best blend" in page and best["label"] in page and "Visible % by blend" in page, "results page ranks blends")
check(f"#{test_id}" in c.get("/lab").data.decode(), "test listed on the lab page")

# --- the PWM fix matters: the same dimmed blend with a half-pulse exposure stripes
app.bank.set({"green": 50, "red": 50})
app.lab._lock_exposure(1500, 4.0)
req = app.picam2.capture_request()
path = os.path.join(os.environ["HOME"], "stripe.jpg")
req.save("main", path)
check(visibility.score(path)["banding_pct"] >= visibility.BANDING_WARN,
      "without whole-pulse exposure the stripes show and are caught")
app.bank.off()
app.lab.camera_auto()

# --- grid sweep and its heatmap, single shot, cancel
r = c.post("/lab/start", data={"mode": "grid", "step": 50, "angles": 1, "repeats": 1})
wait_done()
grid_id = int(r.location.split("/")[-1])
check(len(q("SELECT id FROM blend_shots WHERE test_id=?", grid_id)) == 9, "grid sweep: 8 blends + drift")
check('class="heat"' in c.get(f"/lab/test/{grid_id}").data.decode(), "grid shows a heatmap")
r = c.post("/lab/start", data={"mode": "single", "levels": json.dumps({"green": 80, "red": 20})})
wait_done()
one = int(r.location.split("/")[-1])
check(len(q("SELECT id FROM blend_shots WHERE test_id=?", one)) == 1, "score this blend now: one picture")
r = c.post("/lab/start", data={"mode": "single", "levels": "{}"})
check("/lab?" in r.location, "refuses a blend with every light off")
r = c.post("/lab/start", data={"mode": "grid", "step": 5, "angles": 4, "repeats": 3})
check("/lab?" in r.location and not app.lab.state.get("running"), "refuses a sweep that's too big")
r = c.post("/lab/start", data={"mode": "mix", "step": 5, "angles": 1, "repeats": 1})
app.lab.cancel()
wait_done()
cid = int(r.location.split("/")[-1])
check(q("SELECT status FROM blend_tests WHERE id=?", cid)[0]["status"] == "cancelled", "a test can be stopped")
check(app.bank.levels() == {"green": 0, "red": 0}, "lights off after stopping")

# --- use the best blend in captures
c.post("/egg/new", data={"egg_id": "T-001", "set_date": "2026-12-10", "batch": "B9"})
c.post("/run/x/call")   # 404 is fine; just make sure nothing explodes on odd input
r = c.post("/lab/use", data={"levels": json.dumps(best["levels"]), "back": f"/lab/test/{test_id}"})
check("blend_saved" in r.location, "blend saved for captures")
r = c.post("/capture", data={"egg_id": "T-001", "angles": 2})
check(r.status_code == 302 and "/egg/T-001" in r.location, "capture runs")
imgs = q("SELECT light, levels, exposure_us FROM images ORDER BY id")
lights_taken = [i["light"] for i in imgs]
check(lights_taken == ["green", "red", "mixed", "blend"] * 2, f"capture takes green, red, mixed + blend ({lights_taken})")
blend_rows = [i for i in imgs if i["light"] == "blend"]
check(all(json.loads(i["levels"]) == best["levels"] for i in blend_rows), "blend shot records its levels")
check(app.picam2.ctrl["auto_exp"] and app.picam2.ctrl["awb"], "camera back to auto after capture")
check(b"blend" in c.get("/egg/T-001").data, "egg page shows the blend shot")
csv = c.get("/export.csv").data.decode().splitlines()
check(csv[0].endswith("light_levels") and any('"{""green""' in l for l in csv[1:]), "CSV has light levels")
c.post("/lab/use", data={"clear": "1"})
c.post("/capture", data={"egg_id": "T-001", "angles": 1})
check(q("SELECT COUNT(*) n FROM images WHERE light='blend'")[0]["n"] == 2, "clearing the blend stops the extra shot")
check(q("SELECT COUNT(*) n FROM eggs")[0]["n"] == 1 and q("SELECT batch FROM eggs")[0]["batch"] == "B9",
      "egg labels untouched")
print("ALL OK")
