#!/usr/bin/env python3
"""Solasuv App - candling rig control + dataset capture."""
import io, os, re, csv, sys, glob, json, sqlite3, subprocess, tempfile, threading
from contextlib import contextmanager
from time import sleep
from datetime import datetime, date, timedelta
from flask import (Flask, Response, render_template, request, session, send_file,
                   redirect, url_for, send_from_directory, abort, make_response)
from werkzeug.security import generate_password_hash, check_password_hash
from picamera2 import Picamera2
from picamera2.encoders import JpegEncoder
from picamera2.outputs import FileOutput
from libcamera import controls
from gpiozero import OutputDevice
import verdict
import migrate
import settings
import backup
import lights as lightdefs
import blendlab

DATA_DIR    = os.path.expanduser("~/solasuv")
IMG_DIR     = os.path.join(DATA_DIR, "images")
DB_FILE     = os.path.join(DATA_DIR, "solasuv.db")
STEP_PINS   = [18, 23, 24, 25]
RED_PIN     = 17
GREEN_PIN   = 27
LED_SETTLE  = 0.8
RESOLUTION  = (1536, 864)
PORT        = 8000

OUTCOMES = ["hatched", "dead-in-shell", "quitter", "infertile", "contaminated"]
CALLS    = ["", "developing", "clear", "dead", "unsure"]

os.makedirs(IMG_DIR, exist_ok=True)

@contextmanager
def db():
    con = sqlite3.connect(DB_FILE, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS eggs (
            egg_id TEXT PRIMARY KEY, batch TEXT, breed TEXT, source TEXT,
            set_date TEXT, fresh_weight_g REAL, shell_colour TEXT,
            notes TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY, egg_id TEXT, started_at TEXT,
            incubation_day INTEGER, human_call TEXT, weight_g REAL, notes TEXT);
        CREATE TABLE IF NOT EXISTS images (
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, egg_id TEXT,
            angle INTEGER, light TEXT, filename TEXT, captured_at TEXT);
        CREATE TABLE IF NOT EXISTS outcomes (
            egg_id TEXT PRIMARY KEY, outcome TEXT, hatch_date TEXT, sex TEXT,
            breakout_confirmed INTEGER, notes TEXT, recorded_at TEXT);
        """)
        # Additive migrations: only ever ADD columns, never drop or rewrite rows.
        have = {r["name"] for r in con.execute("PRAGMA table_info(images)")}
        for col, typ in (("exposure_us", "INTEGER"), ("analogue_gain", "REAL")):
            if col not in have:
                con.execute(f"ALTER TABLE images ADD COLUMN {col} {typ}")
        if "levels" not in have:      # light levels (JSON) of a 'blend' shot
            con.execute("ALTER TABLE images ADD COLUMN levels TEXT")
        migrate.add_label_tables(con)
        blendlab.add_lab_tables(con)
init_db()

def clean_id(s):
    s = re.sub(r"[^A-Za-z0-9_-]", "_", (s or "").strip())
    return s or "test"

def next_egg_id():
    with db() as con:
        ids = [r["egg_id"] for r in con.execute("SELECT egg_id FROM eggs")]
    best, prefix, width = 0, "B1-", 3
    for eid in ids:
        m = re.search(r"(\d+)$", eid)
        if m and int(m.group(1)) >= best:
            best, prefix, width = int(m.group(1)), eid[:m.start()], len(m.group(1))
    return "B1-001" if best == 0 else f"{prefix}{best + 1:0{width}d}"

def incubation_day(set_date):
    if not set_date:
        return None
    try:
        return (date.today() - date.fromisoformat(set_date)).days
    except ValueError:
        return None

# Light banks, dimmable 0-100 % (lights.py; add new lights there).
# red / green keep the on()/off()/value of the gpiozero LEDs they replace.
bank  = lightdefs.Lights()
red   = bank["red"]
green = bank["green"]
assert (red.spec["pin"], green.spec["pin"]) == (RED_PIN, GREEN_PIN)

# Lighting modes captured at every angle. Order is fixed so runs stay comparable.
# Filenames are a<angle>_<mode>.jpg and the mode is stored in images.light.
LIGHT_MODES = (("green", (green,)), ("red", (red,)), ("mixed", (green, red)))

pins = [OutputDevice(p) for p in STEP_PINS]
SEQ = [[1,0,0,0],[1,1,0,0],[0,1,0,0],[0,1,1,0],
       [0,0,1,0],[0,0,1,1],[0,0,0,1],[1,0,0,1]]
STEPS_PER_REV = 4096

def rotate(steps, direction=1):
    order = SEQ if direction > 0 else SEQ[::-1]
    for i in range(steps):
        for pin, val in zip(pins, order[i % 8]):
            pin.value = val
        sleep(0.002)
    for pin in pins:
        pin.off()

picam2 = Picamera2()
picam2.configure(picam2.create_video_configuration(main={"size": RESOLUTION}))

class StreamingOutput(io.BufferedIOBase):
    def __init__(self):
        self.frame = None
        self.condition = threading.Condition()
    def write(self, buf):
        with self.condition:
            self.frame = buf
            self.condition.notify_all()

stream_out = StreamingOutput()
picam2.start_recording(JpegEncoder(), FileOutput(stream_out))
hw_lock = threading.Lock()

# Light lab: blend sweeps scored by visibility.py (see blendlab.py).
lab = blendlab.Lab(picam2, bank, hw_lock, db, DATA_DIR, rotate, STEPS_PER_REV,
                   led_settle=LED_SETTLE)

# ---------------------------------------------------------------- focus
# The lens position is saved in ~/solasuv/settings.json (set from /settings or
# the candle page) and applied every time the app starts, so captures use it.
HAS_AF = "LensPosition" in picam2.camera_controls

def apply_focus(pos=None):
    pos = settings.load().get("lens_position") if pos is None else pos
    if HAS_AF and pos is not None:
        picam2.set_controls({"AfMode": controls.AfModeEnum.Manual, "LensPosition": float(pos)})
    return pos

def autofocus_on_egg():
    """Autofocus on the centre third with the green LED on; returns the position."""
    x, y, w, h = picam2.camera_properties["ScalerCropMaximum"]
    picam2.set_controls({"AfMode": controls.AfModeEnum.Auto,
                         "AfMetering": controls.AfMeteringEnum.Windows,
                         "AfWindows": [(x + w // 3, y + h // 3, w // 3, h // 3)],
                         "AfRange": controls.AfRangeEnum.Macro})
    sleep(0.5)
    ok = picam2.autofocus_cycle()
    pos = picam2.capture_metadata().get("LensPosition")
    return pos if ok else None

apply_focus()

# ---------------------------------------------------------------- clock
# Incubation day and run IDs come from the Pi's clock. Without internet and
# without an RTC battery it can be wrong after a power cut, so capture refuses
# when the clock is clearly behind the newest record.
def clock_problem():
    now = datetime.now()
    if now.year < 2025:
        return f"The Pi's clock says {now:%d %b %Y}, which can't be right."
    with db() as con:
        latest = max((r[0] for r in con.execute("""
            SELECT MAX(started_at) FROM runs UNION ALL SELECT MAX(created_at) FROM eggs
            UNION ALL SELECT MAX(created_at) FROM swipe_labels""") if r[0]), default=None)
    if latest and now.isoformat(timespec="seconds") < latest[:19]:
        return (f"The Pi's clock says {now:%d %b %Y %H:%M}, earlier than the last record "
                f"({latest[:16].replace('T', ' ')}).")
    return None

def ntp_synced():
    try:
        out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        return out == "yes" if out else None
    except (OSError, subprocess.SubprocessError):
        return None

# ---------------------------------------------------------------- backups
# A background thread backs the database up once a day (see backup.py).
BACKUP_EVERY = timedelta(hours=20)
backup_state = {"last_result": None, "error": None}

def backup_loop():
    while True:
        try:
            _, when = backup.latest()
            if when is None or datetime.now() - when > BACKUP_EVERY:
                backup_state["last_result"] = backup.run()
                backup_state["error"] = None
        except Exception as e:
            backup_state["error"] = str(e)
            app.logger.exception("backup failed")
        sleep(3600)

# ---------------------------------------------------------------- PIN
# With a PIN set, anyone on the Wi-Fi can look, but changing anything
# (any POST) and downloading data needs the PIN once per phone.
PIN_FREE   = {"login", "static"}
PIN_GUARDS = {"export_csv", "backup_download"}
login_fails = {"n": 0, "until": datetime.min}

def pin_hash():
    return settings.load().get("pin_hash")

def unlocked():
    h = pin_hash()
    return not h or session.get("pin") == h[-16:]

# ---------------------------------------------------------------- UI helpers
# Templates live in templates/, styles in static/. No build step.

INCUBATION_DAYS = 21           # chicken; per-breed lengths can come later
CANDLE_DAYS     = (7, 14, 18)  # usual checks; leave closed after lockdown (18)
REMOVE_CALLS    = ("clear", "dead")
LIGHT_ORDER     = {"green": 0, "red": 1, "mixed": 2, "blend": 3, "white": 4}

# status key -> (label, tone). Tone picks the colour in app.css.
STATUS = {
    "hatched":    ("Hatched", "good"),
    "removed":    ("Removed", "muted"),
    "developing": ("Developing", "good"),
    "clear":      ("Clear", "bad"),
    "dead":       ("Dead", "bad"),
    "unsure":     ("Check again", "warn"),
    "uncalled":   ("Needs a call", "warn"),
    "new":        ("Not candled", "muted"),
}

app = Flask(__name__)
app.secret_key = settings.secret_key()
lab.log = app.logger
app.config.update(SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=timedelta(days=365))
_verdicts = {}

@app.before_request
def require_pin():
    if request.endpoint in PIN_FREE or unlocked():
        return None
    if request.method == "POST" or request.endpoint in PIN_GUARDS:
        if request.is_json:
            return {"error": "locked", "login": url_for("login")}, 401
        back = request.referrer or request.full_path
        return redirect(url_for("login", next=back))
    return None

def run_verdict(con, run):
    """Model verdict for a run, cached by run_id. None until a model exists."""
    rid = run["run_id"]
    if rid not in _verdicts:
        imgs = [dict(i) for i in con.execute(
            "SELECT * FROM images WHERE run_id=? ORDER BY angle, light", (rid,))]
        try:
            v = verdict.predict(dict(run), imgs,
                                os.path.join(IMG_DIR, run["egg_id"], rid))
        except Exception:
            app.logger.exception("verdict failed for run %s", rid)
            v = None
        _verdicts[rid] = v
    return _verdicts[rid]

def days_since(iso):
    try:
        return (date.today() - date.fromisoformat((iso or "")[:10])).days
    except ValueError:
        return None

def next_step(d):
    day = d["day"]
    if not d["active"]:
        return None
    if d["remove"]:
        return "Take it out and break it open to confirm"
    if d["status"] == "uncalled":
        return "Look at the latest images and make a call"
    if day is None:
        return "Add a set date to track the day"
    if day >= INCUBATION_DAYS:
        return "Due to hatch: record the outcome"
    if day >= 18:
        return "Lockdown: leave the incubator closed"
    if day in CANDLE_DAYS and d["last_days_ago"] != 0:
        return f"Candle today (day {day} check)"
    upcoming = [c for c in CANDLE_DAYS if c > day]
    if upcoming:
        n = upcoming[0] - day
        return f"Next candle on day {upcoming[0]} ({'tomorrow' if n == 1 else f'in {n} days'})"
    return None

def egg_summary(con, e):
    d = dict(e)
    d["day"] = incubation_day(e["set_date"])
    o = con.execute("SELECT * FROM outcomes WHERE egg_id=?", (e["egg_id"],)).fetchone()
    oc = o["outcome"] if o else None
    d["outcome"] = oc
    last = con.execute("SELECT * FROM runs WHERE egg_id=? ORDER BY started_at DESC LIMIT 1",
                       (e["egg_id"],)).fetchone()
    d["nruns"] = con.execute("SELECT COUNT(*) c FROM runs WHERE egg_id=?",
                             (e["egg_id"],)).fetchone()["c"]
    d["last_run"] = dict(last) if last else None
    d["verdict"] = run_verdict(con, last) if last else None
    d["last_days_ago"] = days_since(last["started_at"]) if last else None
    if oc == "hatched":
        key = "hatched"
    elif oc:
        key = "removed"
    elif not last:
        key = "new"
    else:
        call = last["human_call"] or (d["verdict"] or {}).get("status")
        key = call if call in STATUS else "uncalled"
    d["status"] = key
    d["status_label"], d["tone"] = STATUS[key]
    if key == "removed":
        d["status_label"] = oc.replace("-", " ").capitalize()
    d["active"] = not oc
    d["remove"] = d["active"] and key in REMOVE_CALLS
    d["progress"] = (min(100, max(0, round(100 * d["day"] / INCUBATION_DAYS)))
                     if d["day"] is not None else 0)
    d["next_step"] = next_step(d)
    return d

def group_by_angle(images):
    """[(angle, [images in light order])] so each angle is one row of shots."""
    rows = {}
    for im in images:
        rows.setdefault(im["angle"], []).append(dict(im))
    return [(a, sorted(ims, key=lambda i: LIGHT_ORDER.get(i["light"], 9)))
            for a, ims in sorted(rows.items(), key=lambda kv: (kv[0] is None, kv[0] or 0))]

@app.context_processor
def ui_globals():
    return {"incubation_days": INCUBATION_DAYS, "nav": request.endpoint,
            "clock_warning": clock_problem(), "locked": not unlocked(),
            "pin_set": bool(pin_hash())}

def gen_frames():
    while True:
        with stream_out.condition:
            stream_out.condition.wait()
            frame = stream_out.frame
        yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + frame + b'\r\n')

@app.route("/stream")
def stream():
    return Response(gen_frames(), mimetype="multipart/x-mixed-replace; boundary=frame")

@app.route("/")
def index():
    show = request.args.get("show", "active")
    with db() as con:
        eggs = [egg_summary(con, e) for e in con.execute("SELECT * FROM eggs ORDER BY egg_id")]
        n_review = to_review(con)
    stats = {
        "active":  sum(e["active"] for e in eggs),
        "remove":  sum(e["remove"] for e in eggs),
        "hatched": sum(e["status"] == "hatched" for e in eggs),
        "removed": sum(e["status"] == "removed" for e in eggs),
        "review":  n_review,
    }
    flagged = [e for e in eggs if e["remove"]]
    if show == "finished":
        listed = [e for e in eggs if not e["active"]]
    elif show == "all":
        listed = eggs
    else:
        show = "active"
        listed = [e for e in eggs if e["active"] and not e["remove"]]
    listed.sort(key=lambda e: (e["day"] is None, -(e["day"] or 0), e["egg_id"]))
    return render_template("home.html", eggs=listed, flagged=flagged, stats=stats,
                           show=show, total=len(eggs), has_model=verdict.available())

@app.route("/eggs")
def eggs_page():
    return redirect(url_for("index", show="all"))

@app.route("/candle")
def candle():
    with db() as con:
        eggs = [egg_summary(con, e) for e in con.execute("SELECT * FROM eggs ORDER BY egg_id")]
    active = [e for e in eggs if e["active"]]
    chosen = request.args.get("egg") or (active[0]["egg_id"] if active else next_egg_id())
    return render_template("candle.html", eggs=active, chosen=chosen, calls=CALLS,
                           red_on=red.value > 0, green_on=green.value > 0,
                           blend=capture_blend(), describe=lightdefs.describe,
                           lab_running=lab.state.get("running"), has_af=HAS_AF, lens=settings.load().get("lens_position"),
                           now=datetime.now(), msg=request.args.get("msg"))

@app.route("/egg/new", methods=["GET", "POST"])
def egg_new():
    if request.method == "POST":
        f = request.form
        eid = clean_id(f.get("egg_id"))
        vals = (f.get("batch") or None, f.get("breed") or None, f.get("source") or None,
                f.get("set_date") or None, f.get("fresh_weight_g") or None,
                f.get("shell_colour") or None, f.get("notes") or None)
        with db() as con:
            exists = con.execute("SELECT 1 FROM eggs WHERE egg_id=?", (eid,)).fetchone()
            if exists:
                # Never overwrite labels: only fill fields that are still blank.
                con.execute("""UPDATE eggs SET
                    batch=COALESCE(batch,?), breed=COALESCE(breed,?), source=COALESCE(source,?),
                    set_date=COALESCE(set_date,?), fresh_weight_g=COALESCE(fresh_weight_g,?),
                    shell_colour=COALESCE(shell_colour,?), notes=COALESCE(notes,?)
                    WHERE egg_id=?""", vals + (eid,))
            else:
                con.execute("""INSERT INTO eggs
                    (egg_id,batch,breed,source,set_date,fresh_weight_g,shell_colour,notes,created_at)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                    (eid,) + vals + (datetime.now().isoformat(timespec="seconds"),))
        if exists:
            return redirect(url_for("egg_page", egg_id=eid, msg="existing"))
        if f.get("then") == "another":
            return redirect(url_for("egg_new", added=eid))
        return redirect(url_for("egg_page", egg_id=eid))
    with db() as con:
        last = con.execute("SELECT * FROM eggs ORDER BY created_at DESC LIMIT 1").fetchone()
    return render_template("egg_new.html",
                           suggested=clean_id(request.args["id"]) if request.args.get("id") else next_egg_id(),
                           added=request.args.get("added"),
                           set_date=(last["set_date"] if last and last["set_date"]
                                     else date.today().isoformat()),
                           batch=last["batch"] if last and last["batch"] else "B1",
                           breed=last["breed"] if last and last["breed"] else "",
                           source=last["source"] if last and last["source"] else "",
                           shell=last["shell_colour"] if last and last["shell_colour"] else "brown")

@app.route("/egg/<egg_id>")
def egg_page(egg_id):
    with db() as con:
        egg = con.execute("SELECT * FROM eggs WHERE egg_id=?", (egg_id,)).fetchone()
        if not egg:
            abort(404)
        summary = egg_summary(con, egg)
        outcome = con.execute("SELECT * FROM outcomes WHERE egg_id=?", (egg_id,)).fetchone()
        runs = []
        for r in con.execute("SELECT * FROM runs WHERE egg_id=? ORDER BY started_at DESC", (egg_id,)):
            d = dict(r)
            imgs = con.execute("SELECT * FROM images WHERE run_id=? ORDER BY angle, light",
                               (r["run_id"],)).fetchall()
            d["angles"] = group_by_angle(imgs)
            d["nimages"] = len(imgs)
            d["verdict"] = run_verdict(con, r)
            sw = con.execute("""SELECT label FROM swipe_labels WHERE run_id=?
                                AND undone_at IS NULL ORDER BY id DESC LIMIT 1""",
                             (r["run_id"],)).fetchone()
            d["swipe"] = sw["label"] if sw else None
            runs.append(d)
    return render_template("egg.html", egg=summary, runs=runs, outcome=outcome,
                           outcomes=OUTCOMES, calls=[c for c in CALLS if c],
                           has_model=verdict.available(), msg=request.args.get("msg"))

@app.route("/run/<run_id>/call", methods=["POST"])
def run_call(run_id):
    call = request.form.get("human_call")
    with db() as con:
        run = con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if not run:
            abort(404)
        # A call is a label: set it once, never overwrite it.
        if call in CALLS and call and not run["human_call"]:
            con.execute("UPDATE runs SET human_call=? WHERE run_id=? AND human_call IS NULL",
                        (call, run_id))
    return redirect(url_for("egg_page", egg_id=run["egg_id"]))

@app.route("/outcome/<egg_id>", methods=["POST"])
def outcome_save(egg_id):
    """Record an outcome. An outcome is a label: once a field is set it is
    never overwritten. Saving again only fills blank fields, ticks
    'confirmed' if it wasn't, and appends new notes."""
    f = request.form
    outcome = f.get("outcome") if f.get("outcome") in OUTCOMES else None
    vals = (outcome, f.get("hatch_date") or None,
            f.get("sex") if f.get("sex") in ("female", "male") else None)
    confirmed = 1 if f.get("breakout_confirmed") else 0
    notes = (f.get("notes") or "").strip() or None
    now = datetime.now().isoformat(timespec="seconds")
    with db() as con:
        if not con.execute("SELECT 1 FROM eggs WHERE egg_id=?", (egg_id,)).fetchone():
            abort(404)
        cur = con.execute("SELECT * FROM outcomes WHERE egg_id=?", (egg_id,)).fetchone()
        if not cur:
            if any(vals) or confirmed or notes:
                con.execute("""INSERT INTO outcomes
                    (egg_id,outcome,hatch_date,sex,breakout_confirmed,notes,recorded_at)
                    VALUES (?,?,?,?,?,?,?)""", (egg_id,) + vals + (confirmed, notes, now))
        else:
            old_notes = cur["notes"] or ""
            if notes and notes not in old_notes:
                notes = f"{old_notes}\n{notes}" if old_notes else notes
            else:
                notes = cur["notes"]
            con.execute("""UPDATE outcomes SET
                outcome=COALESCE(outcome,?), hatch_date=COALESCE(hatch_date,?),
                sex=COALESCE(sex,?), breakout_confirmed=MAX(COALESCE(breakout_confirmed,0),?),
                notes=?, recorded_at=COALESCE(recorded_at,?) WHERE egg_id=?""",
                vals + (confirmed, notes, now, egg_id))
    return redirect(url_for("egg_page", egg_id=egg_id))

# ---------------------------------------------------------------- swipe review
# One card per capture run. Right = developing, left = not developing,
# skip = unsure. Every swipe is a new swipe_labels row; undo only stamps
# undone_at. Nothing here touches runs.human_call or outcomes.

UNLABELLED = """
        FROM runs r
        WHERE EXISTS (SELECT 1 FROM images i WHERE i.run_id = r.run_id
                      AND i.light IN ('green','red','white'))
          AND NOT EXISTS (SELECT 1 FROM swipe_labels s WHERE s.run_id = r.run_id
                          AND s.undone_at IS NULL)"""

def review_queue(con, limit=100):
    runs = con.execute("SELECT r.run_id, r.egg_id, r.started_at, r.incubation_day"
                       + UNLABELLED + " ORDER BY r.started_at DESC LIMIT ?", (limit,)).fetchall()
    cards = []
    for r in runs:
        angles = {}
        for im in con.execute("SELECT angle, light, filename FROM images WHERE run_id=?",
                              (r["run_id"],)):
            angles.setdefault(im["angle"] or 0, {})[im["light"]] = \
                f"/img/{r['egg_id']}/{r['run_id']}/{im['filename']}"
        cards.append({"run_id": r["run_id"], "egg_id": r["egg_id"],
                      "day": r["incubation_day"], "when": (r["started_at"] or "")[:16].replace("T", " "),
                      "angles": [angles[a] for a in sorted(angles)]})
    return cards

def label_counts(con):
    rows = con.execute("""SELECT label, COUNT(*) c FROM swipe_labels
                          WHERE undone_at IS NULL GROUP BY label""").fetchall()
    counts = {k: 0 for k in migrate.SWIPE_LABELS}
    counts.update({r["label"]: r["c"] for r in rows})
    return counts

@app.route("/review")
def review():
    with db() as con:
        cards = review_queue(con)
        counts = label_counts(con)
        remaining = to_review(con)
    return render_template("review.html", cards=cards, counts=counts, remaining=remaining)

def to_review(con):
    return con.execute("SELECT COUNT(*) c" + UNLABELLED).fetchone()["c"]

# ---------------------------------------------------------------- training
# Runs train.py in a subprocess so the phone can kick it off. Output of the
# last run is kept next to the models (outside the repo).
MODEL_DIR  = os.path.join(DATA_DIR, "models")
TRAIN_LOG  = os.path.join(MODEL_DIR, "last_train.txt")
train_lock = threading.Lock()

def train_readiness(con):
    swipes = con.execute("""
        SELECT s.label, COALESCE(e.batch, e.set_date, 'unknown') clutch FROM swipe_labels s
        JOIN eggs e ON e.egg_id = s.egg_id
        WHERE s.undone_at IS NULL AND s.label != 'unsure'
          AND s.id = (SELECT MAX(id) FROM swipe_labels t WHERE t.run_id = s.run_id
                      AND t.undone_at IS NULL)""").fetchall()
    outs = con.execute("""
        SELECT o.outcome, COALESCE(e.batch, e.set_date, 'unknown') clutch FROM outcomes o
        JOIN eggs e ON e.egg_id = o.egg_id
        WHERE o.outcome IN ('hatched','infertile','quitter','dead-in-shell')""").fetchall()
    def summary(rows, pos):
        p = sum(r[0] in pos for r in rows)
        clutches = sorted({r["clutch"] for r in rows})
        n = len(rows)
        ready = n >= 10 and 0 < p < n and len(clutches) >= 2
        return {"n": n, "pos": p, "neg": n - p, "clutches": clutches, "ready": ready}
    return {"swipe": summary(swipes, ("developing",)),
            "outcome": summary(outs, ("hatched",))}

def last_report():
    reports = sorted(glob.glob(os.path.join(MODEL_DIR, "*_report_*.json")))
    if not reports:
        return None
    try:
        with open(reports[-1]) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None

@app.route("/train", methods=["GET", "POST"])
def train_page():
    ran = False
    if request.method == "POST":
        target = "outcome" if request.form.get("target") == "outcome" else "swipe"
        cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "train.py"),
               "--target", target]
        if request.form.get("no_day"):
            cmd.append("--no-day")
        if not train_lock.acquire(blocking=False):
            return redirect(url_for("train_page", msg="busy"))
        try:
            os.makedirs(MODEL_DIR, exist_ok=True)
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
                out = p.stdout + (("\n" + p.stderr) if p.stderr else "")
            except subprocess.TimeoutExpired:
                out = "Training took longer than 30 minutes and was stopped."
            with open(TRAIN_LOG, "w") as fh:
                fh.write(f"{datetime.now().isoformat(timespec='seconds')}  {target}\n\n{out}")
        finally:
            train_lock.release()
        ran = True
    log = None
    if os.path.exists(TRAIN_LOG):
        with open(TRAIN_LOG) as fh:
            log = fh.read()
    with db() as con:
        ready = train_readiness(con)
        remaining = to_review(con)
    return render_template("train.html", ready=ready, log=log, ran=ran, report=last_report(),
                           remaining=remaining, msg=request.args.get("msg"))

@app.route("/review/label", methods=["POST"])
def review_label():
    f = request.get_json(silent=True) or request.form
    label, run_id = f.get("label"), f.get("run_id")
    if label not in migrate.SWIPE_LABELS:
        abort(400)
    with db() as con:
        run = con.execute("SELECT egg_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if not run:
            abort(404)
        cur = con.execute("""INSERT INTO swipe_labels (run_id, egg_id, label, created_at)
                             VALUES (?,?,?,?)""",
                          (run_id, run["egg_id"], label,
                           datetime.now().isoformat(timespec="seconds")))
        return {"id": cur.lastrowid, "counts": label_counts(con)}

@app.route("/review/undo", methods=["POST"])
def review_undo():
    f = request.get_json(silent=True) or request.form
    with db() as con:
        con.execute("UPDATE swipe_labels SET undone_at=? WHERE id=? AND undone_at IS NULL",
                    (datetime.now().isoformat(timespec="seconds"), f.get("id")))
        return {"counts": label_counts(con)}

@app.route("/img/<egg_id>/<run_id>/<fn>")
def img(egg_id, run_id, fn):
    return send_from_directory(os.path.join(IMG_DIR, egg_id, run_id), fn)

@app.route("/led/<colour>", methods=["POST"])
def led_toggle(colour):
    led = red if colour == "red" else green
    led.off() if led.value > 0 else led.on()
    return redirect(url_for("candle", egg=request.form.get("egg") or None))

@app.route("/capture", methods=["POST"])
def capture():
    f = request.form
    if clock_problem():
        return redirect(url_for("candle", egg=f.get("egg_id") or None, msg="clock"))
    if lab.state.get("running"):
        return redirect(url_for("candle", egg=f.get("egg_id") or None, msg="lab_busy"))
    egg_id = clean_id(f.get("egg_id"))
    angles = int(f.get("angles") or 4)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = os.path.join(IMG_DIR, egg_id, run_id)
    os.makedirs(run_dir, exist_ok=True)

    with db() as con:
        egg = con.execute("SELECT * FROM eggs WHERE egg_id=?", (egg_id,)).fetchone()
        if not egg:
            con.execute("INSERT INTO eggs (egg_id,created_at) VALUES (?,?)",
                        (egg_id, datetime.now().isoformat(timespec="seconds")))
            set_date = None
        else:
            set_date = egg["set_date"]
        con.execute("""INSERT INTO runs
            (run_id,egg_id,started_at,incubation_day,human_call,weight_g)
            VALUES (?,?,?,?,?,?)""",
            (run_id, egg_id, datetime.now().isoformat(timespec="seconds"),
             incubation_day(set_date), f.get("human_call") or None,
             f.get("weight_g") or None))

    blend = capture_blend()
    with hw_lock:
        bank.off()
        lab.camera_auto()          # undo anything the light lab left set
        gap = STEPS_PER_REV // angles
        try:
            for a in range(angles):
                for mode, leds in LIGHT_MODES:
                    for led in leds:
                        led.on()
                    sleep(LED_SETTLE)
                    fname = f"a{a}_{mode}.jpg"
                    req = picam2.capture_request()
                    try:
                        req.save("main", os.path.join(run_dir, fname))
                        meta = req.get_metadata()
                    finally:
                        req.release()
                    red.off(); green.off()
                    with db() as con:
                        con.execute("""INSERT INTO images
                            (run_id,egg_id,angle,light,filename,captured_at,
                             exposure_us,analogue_gain)
                            VALUES (?,?,?,?,?,?,?,?)""",
                            (run_id, egg_id, a, mode, fname,
                             datetime.now().isoformat(timespec="seconds"),
                             meta.get("ExposureTime"), meta.get("AnalogueGain")))
                if blend:
                    # The saved blend from the light lab, after the three
                    # standard shots so those stay comparable with old runs.
                    fname = f"a{a}_blend.jpg"
                    info = lab.shoot(blend, os.path.join(run_dir, fname))
                    bank.off()
                    lab.camera_auto()
                    with db() as con:
                        con.execute("""INSERT INTO images
                            (run_id,egg_id,angle,light,filename,captured_at,
                             exposure_us,analogue_gain,levels)
                            VALUES (?,?,?,?,?,?,?,?,?)""",
                            (run_id, egg_id, a, "blend", fname,
                             datetime.now().isoformat(timespec="seconds"),
                             info["exposure_us"], info["analogue_gain"], json.dumps(blend)))
                if a < angles - 1:
                    rotate(gap, 1)
            if angles > 1:
                rotate(gap * (angles - 1), -1)
        finally:
            bank.off()
            lab.camera_auto()
    return redirect(url_for("egg_page", egg_id=egg_id))

@app.route("/selftest", methods=["POST"])
def selftest():
    q = STEPS_PER_REV // 4
    with hw_lock:
        try:
            for led in (green, red):
                led.on(); rotate(q, 1); led.off()
            rotate(q * 2, -1)
            for _ in range(3):
                green.on(); sleep(0.25); green.off(); sleep(0.25)
        finally:
            red.off(); green.off()
    return redirect(url_for("candle"))

@app.route("/spin", methods=["POST"])
def spin():
    with hw_lock:
        rotate(STEPS_PER_REV, 1)
    return redirect(url_for("candle"))

@app.route("/export.csv")
def export_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["egg_id","batch","breed","source","shell_colour","set_date","fresh_weight_g",
                "run_id","captured_at","incubation_day","human_call","run_weight_g",
                "angle","light","image_file",
                "outcome","hatch_date","sex","breakout_confirmed",
                "exposure_us","analogue_gain","swipe_label","light_levels"])
    with db() as con:
        rows = con.execute("""
            SELECT e.egg_id,e.batch,e.breed,e.source,e.shell_colour,e.set_date,e.fresh_weight_g,
                   r.run_id,r.started_at,r.incubation_day,r.human_call,r.weight_g,
                   i.angle,i.light,i.filename,
                   o.outcome,o.hatch_date,o.sex,o.breakout_confirmed,
                   i.exposure_us,i.analogue_gain,
                   (SELECT s.label FROM swipe_labels s WHERE s.run_id = r.run_id
                    AND s.undone_at IS NULL ORDER BY s.id DESC LIMIT 1) AS swipe_label,
                   i.levels
            FROM eggs e
            LEFT JOIN runs r     ON r.egg_id = e.egg_id
            LEFT JOIN images i   ON i.run_id = r.run_id
            LEFT JOIN outcomes o ON o.egg_id = e.egg_id
            ORDER BY e.egg_id, r.started_at, i.angle, i.light""").fetchall()
        for r in rows:
            row = list(r)
            if r["filename"]:
                row[14] = f"{r['egg_id']}/{r['run_id']}/{r['filename']}"
            w.writerow(row)
    resp = make_response(buf.getvalue())
    resp.headers["Content-Type"] = "text/csv"
    resp.headers["Content-Disposition"] = \
        f'attachment; filename=solasuv_{date.today().isoformat()}.csv'
    return resp

# ---------------------------------------------------------------- light lab
# Dim each light 0-100 %, try blends live, and run sweeps that capture every
# blend and score how much of the egg each one shows (blendlab.py,
# visibility.py). Results are kept apart from the egg labels.
LAB_DIR = os.path.join(DATA_DIR, "blends")

def capture_blend():
    """The blend saved from the light lab for captures, or None."""
    b = settings.load().get("capture_blend")
    if not b:
        return None
    b = lightdefs.clean_levels(b)
    return b if any(b.values()) else None

@app.route("/lab")
def lab_page():
    with db() as con:
        tests = [dict(t) for t in con.execute("""
            SELECT t.*, (SELECT COUNT(*) FROM blend_shots s WHERE s.test_id=t.id) shots
            FROM blend_tests t ORDER BY t.id DESC LIMIT 30""")]
        for t in tests:
            best = blendlab.summarise(con.execute(
                "SELECT * FROM blend_shots WHERE test_id=?", (t["id"],)).fetchall())["blends"]
            t["best"] = best[0] if best else None
        eggs = [egg_summary(con, e) for e in con.execute("SELECT * FROM eggs ORDER BY egg_id")]
    return render_template("lab.html", lights=lightdefs.LIGHTS, levels=bank.levels(),
                           tests=tests, eggs=[e for e in eggs if e["active"]],
                           egg=request.args.get("egg"), blend=capture_blend(),
                           describe=lightdefs.describe, status=lab.status(),
                           pwm_hz=lightdefs.PWM_HZ, msg=request.args.get("msg"))

@app.route("/lab/lights", methods=["POST"])
def lab_lights():
    """Set light levels for the live view. JSON {levels: {green: 0-100, ...}}."""
    f = request.get_json(silent=True) or {}
    if not hw_lock.acquire(blocking=False):
        return {"error": "busy", "levels": bank.levels()}, 409
    try:
        levels = bank.set(f.get("levels"))
        lab.camera_fixed_colour() if any(levels.values()) else lab.camera_auto()
    finally:
        hw_lock.release()
    return {"levels": levels, "label": lightdefs.describe(levels)}

@app.route("/lab/start", methods=["POST"])
def lab_start():
    f = request.form
    try:
        test_id, err = lab.start(mode=f.get("mode", "mix"), step=int(f.get("step") or 10),
                                 angles=int(f.get("angles") or 1),
                                 repeats=int(f.get("repeats") or 1),
                                 egg_id=clean_id(f["egg_id"]) if f.get("egg_id") else None,
                                 note=(f.get("note") or "").strip() or None,
                                 levels=f.get("levels"))
    except ValueError:
        test_id, err = None, "Those settings don't make sense."
    if err:
        return redirect(url_for("lab_page", msg=err))
    return redirect(url_for("lab_test", test_id=test_id))

@app.route("/lab/status")
def lab_status():
    return lab.status()

@app.route("/lab/cancel", methods=["POST"])
def lab_cancel():
    lab.cancel()
    return redirect(request.referrer or url_for("lab_page"))

@app.route("/lab/test/<int:test_id>")
def lab_test(test_id):
    with db() as con:
        test = con.execute("SELECT * FROM blend_tests WHERE id=?", (test_id,)).fetchone()
        if not test:
            abort(404)
        shots = con.execute("SELECT * FROM blend_shots WHERE test_id=? ORDER BY seq",
                            (test_id,)).fetchall()
        summary = blendlab.summarise(shots)
    keys = lightdefs.KEYS
    grid = None
    if test["mode"] == "grid" and len(keys) == 2:
        vals = sorted({b["levels"][keys[0]] for b in summary["blends"]}
                      | {b["levels"][keys[1]] for b in summary["blends"]})
        cell = {(b["levels"][keys[0]], b["levels"][keys[1]]): b for b in summary["blends"]}
        grid = {"rows": keys[0], "cols": keys[1], "vals": vals, "cell": cell}
    return render_template("lab_test.html", test=dict(test), s=summary, grid=grid,
                           lights=lightdefs.LIGHTS, keys=keys, blend=capture_blend(),
                           status=lab.status(), describe=lightdefs.describe,
                           pwm_hz=lightdefs.PWM_HZ, msg=request.args.get("msg"))

@app.route("/lab/img/<int:test_id>/<fn>")
def lab_img(test_id, fn):
    return send_from_directory(os.path.join(LAB_DIR, str(test_id)), fn)

@app.route("/lab/use", methods=["POST"])
def lab_use():
    """Save a blend as the extra 'blend' shot in every capture (or clear it)."""
    levels = lightdefs.clean_levels(request.form.get("levels"))
    if request.form.get("clear") or not any(levels.values()):
        settings.save(capture_blend=None)
        msg = "blend_cleared"
    else:
        settings.save(capture_blend=levels)
        msg = "blend_saved"
    back = request.form.get("back") or url_for("lab_page")
    return redirect(safe_next(back) + ("&" if "?" in back else "?") + "msg=" + msg)

# ---------------------------------------------------------------- settings
def safe_next(url):
    return url if url and url.startswith("/") and not url.startswith("//") else \
        (url if url and url.startswith(request.host_url) else url_for("index"))

@app.route("/login", methods=["GET", "POST"])
def login():
    nxt = request.values.get("next") or url_for("index")
    err = None
    if request.method == "POST":
        if datetime.now() < login_fails["until"]:
            err = "Too many wrong tries. Wait five minutes."
        elif pin_hash() and check_password_hash(pin_hash(), request.form.get("pin", "")):
            login_fails["n"] = 0
            session.permanent = True
            session["pin"] = pin_hash()[-16:]
            return redirect(safe_next(nxt))
        else:
            sleep(1)
            login_fails["n"] += 1
            if login_fails["n"] >= 10:
                login_fails.update(n=0, until=datetime.now() + timedelta(minutes=5))
            err = "Wrong PIN."
    return render_template("login.html", next=nxt, err=err)

@app.route("/settings")
def settings_page():
    path, when = backup.latest()
    return render_template("settings.html", s=settings.load(), has_af=HAS_AF,
                           now=datetime.now(), ntp=ntp_synced(),
                           backup_when=when, backup_state=backup_state,
                           usbs=backup.usb_targets(), msg=request.args.get("msg"))

@app.route("/settings/pin", methods=["POST"])
def settings_pin():
    f = request.form
    if f.get("remove"):
        settings.save(pin_hash=None)
        session.pop("pin", None)
        return redirect(url_for("settings_page", msg="pin_removed"))
    pin = (f.get("pin") or "").strip()
    if not re.fullmatch(r"\d{4,8}", pin) or pin != (f.get("pin2") or "").strip():
        return redirect(url_for("settings_page", msg="pin_bad"))
    h = generate_password_hash(pin)
    settings.save(pin_hash=h)
    session.permanent = True
    session["pin"] = h[-16:]
    return redirect(url_for("settings_page", msg="pin_set"))

@app.route("/lock", methods=["POST"])
def lock():
    session.pop("pin", None)
    return redirect(url_for("index"))

@app.route("/focus", methods=["POST"])
def focus():
    back = request.form.get("back") or url_for("settings_page")
    if not HAS_AF:
        return redirect(back)
    if request.form.get("auto"):
        with hw_lock:
            red.off(); green.on()
            sleep(LED_SETTLE)
            try:
                pos = autofocus_on_egg()
            finally:
                green.off()
        if pos is None:
            apply_focus()      # put the saved position back
            return redirect(safe_next(back) + ("&" if "?" in back else "?") + "msg=af_failed")
    else:
        try:
            pos = float(request.form.get("lens_position", ""))
        except ValueError:
            return redirect(url_for("settings_page", msg="focus_bad"))
        if not 0 <= pos <= 32:
            return redirect(url_for("settings_page", msg="focus_bad"))
    pos = round(float(pos), 2)
    settings.save(lens_position=pos)
    apply_focus(pos)
    return redirect(safe_next(back) + ("&" if "?" in back else "?") + "msg=focus_saved")

@app.route("/clock", methods=["POST"])
def set_clock():
    """Set the Pi's clock from the phone's. Needs passwordless sudo for date."""
    try:
        epoch = int(request.form["epoch_ms"]) // 1000
    except (KeyError, ValueError):
        abort(400)
    if abs(epoch - datetime.now().timestamp()) < 60:
        return redirect(url_for("settings_page", msg="clock_same"))
    r = subprocess.run(["sudo", "-n", "date", "-s", f"@{epoch}"], capture_output=True, text=True)
    if r.returncode != 0:
        app.logger.warning("date -s failed: %s", r.stderr)
        return redirect(url_for("settings_page", msg="clock_failed"))
    subprocess.run(["sudo", "-n", "hwclock", "--systohc"], capture_output=True)  # Pi 5 RTC
    return redirect(url_for("settings_page", msg="clock_set"))

@app.route("/backup", methods=["POST"])
def backup_now():
    try:
        backup_state["last_result"] = backup.run()
        backup_state["error"] = None
        msg = "backup_done"
    except Exception as e:
        backup_state["error"] = str(e)
        msg = "backup_failed"
    return redirect(url_for("settings_page", msg=msg))

@app.route("/backup.db")
def backup_download():
    """A fresh, checked copy of the database, for keeping on a laptop."""
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    backup.snapshot(tmp)
    resp = send_file(tmp, as_attachment=True,
                     download_name=f"solasuv_{datetime.now():%Y%m%d_%H%M}.db")
    resp.call_on_close(lambda: os.path.exists(tmp) and os.remove(tmp))
    return resp

if __name__ == "__main__":
    threading.Thread(target=backup_loop, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
