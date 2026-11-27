#!/usr/bin/env python3
"""Solasuv App - candling rig control + dataset capture."""
import io, os, re, csv, sqlite3, threading
from contextlib import contextmanager
from time import sleep
from datetime import datetime, date
from flask import (Flask, Response, render_template_string, request,
                   redirect, url_for, send_from_directory, abort, make_response)
from picamera2 import Picamera2
from picamera2.encoders import JpegEncoder
from picamera2.outputs import FileOutput
from gpiozero import OutputDevice, LED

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

red   = LED(RED_PIN)
green = LED(GREEN_PIN)
red.off(); green.off()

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

CSS = """
<style>
*{box-sizing:border-box}
body{font-family:system-ui,Arial,sans-serif;margin:0;background:#f4f1ec;color:#222}
header{background:#1e1e1e;color:#fff;padding:14px 18px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
header .brand{font-size:19px;font-weight:600}
header nav a{color:#cfcfcf;text-decoration:none;margin-left:14px;font-size:14px}
header nav a:hover{color:#fff}
.wrap{max-width:860px;margin:0 auto;padding:16px}
.card{background:#fff;border-radius:12px;padding:16px;margin-bottom:16px;box-shadow:0 1px 3px rgba(0,0,0,.1)}
h2{margin:0 0 10px;font-size:13px;color:#666;text-transform:uppercase;letter-spacing:.05em}
img.feed{width:100%;border-radius:8px;background:#000;display:block}
label{display:block;font-size:13px;margin:10px 0 4px;color:#444}
input,select,textarea{font-size:16px;padding:10px;border:1px solid #ccc;border-radius:8px;width:100%;font-family:inherit}
button{font-size:16px;font-weight:600;padding:13px;border:0;border-radius:10px;width:100%;margin-top:10px;cursor:pointer}
.primary{background:#2f7d32;color:#fff}.ghost{background:#e6e2da;color:#333}
.onred{background:#c0392b;color:#fff}.ongreen{background:#2f7d32;color:#fff}
.muted{color:#888;font-size:13px}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:10px;margin-top:12px}
.grid img{width:100%;border-radius:8px;display:block;background:#000}
.grid figcaption{font-size:11px;color:#777;text-align:center;margin-top:3px}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:8px 6px;border-bottom:1px solid #eee}
th{font-size:12px;color:#888;text-transform:uppercase;letter-spacing:.04em}
a.rowlink{color:#2f7d32;text-decoration:none;font-weight:600}
.pill{display:inline-block;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600}
.p-hatched{background:#dff0d8;color:#2f7d32}
.p-pending{background:#eee;color:#888}
.p-dead{background:#fbe3e0;color:#c0392b}
.btnlink{display:inline-block;margin-top:14px;color:#2f7d32;text-decoration:none;font-weight:600}
</style>
"""
HEAD = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Solasuv</title>""" + CSS + """</head><body>
<header><span class="brand">Solasuv</span>
<nav><a href="/">Capture</a><a href="/eggs">Eggs</a><a href="/egg/new">+ New egg</a><a href="/export.csv">Export</a></nav>
</header><div class="wrap">"""
FOOT = "</div></body></html>"

INDEX = HEAD + """
<div class="card"><h2>Live view</h2><img class="feed" src="/stream"></div>

<div class="card"><h2>Lights</h2>
 <form method="post" action="/led/red">
  <button class="{{ 'onred' if red_on else 'ghost' }}">Red {{ 'ON - tap off' if red_on else 'off' }}</button></form>
 <form method="post" action="/led/green">
  <button class="{{ 'ongreen' if green_on else 'ghost' }}">Green {{ 'ON - tap off' if green_on else 'off' }}</button></form>
 <div class="muted">Framing only. Capture drives the lights itself.</div>
</div>

<div class="card"><h2>Capture an egg</h2>
 <form method="post" action="/capture">
  <label>Egg ID</label>
  <input name="egg_id" list="eggids" value="{{ suggested }}" required>
  <datalist id="eggids">{% for e in eggs %}<option value="{{ e.egg_id }}">{% endfor %}</datalist>
  <div class="row">
   <div><label>Angles</label>
    <select name="angles"><option>1</option><option>3</option><option selected>4</option><option>6</option></select></div>
   <div><label>Weight now (g, optional)</label><input name="weight_g" type="number" step="0.1"></div>
  </div>
  <label>Your call on this egg</label>
  <select name="human_call">{% for c in calls %}<option value="{{ c }}">{{ c or '- not sure yet -' }}</option>{% endfor %}</select>
  <button class="primary">Capture</button>
  <div class="muted">Green, red, then both lights together at every angle. Incubation day is worked out from the set date.</div>
 </form></div>

<div class="card"><h2>Test hardware</h2>
 <form method="post" action="/spin"><button class="ghost">Spin one full turn</button></form>
 <form method="post" action="/selftest"><button class="ghost">Full test (lights + motor)</button></form>
</div>

{% if latest %}
<div class="card"><h2>Last run - {{ latest.egg_id }}</h2>
 <div class="muted">{{ latest.started_at }}{% if latest.incubation_day is not none %} - day {{ latest.incubation_day }}{% endif %}</div>
 <div class="grid">
 {% for im in latest_images %}
  <figure style="margin:0">
   <a href="/img/{{ im.egg_id }}/{{ im.run_id }}/{{ im.filename }}" target="_blank">
    <img src="/img/{{ im.egg_id }}/{{ im.run_id }}/{{ im.filename }}"></a>
   <figcaption>{{ im.light }} - angle {{ im.angle }}</figcaption>
  </figure>
 {% endfor %}
 </div>
 <a class="btnlink" href="/egg/{{ latest.egg_id }}">Open {{ latest.egg_id }}</a>
</div>
{% endif %}
""" + FOOT

NEWEGG = HEAD + """
<div class="card"><h2>Register an egg</h2>
<form method="post">
 <div class="row">
  <div><label>Egg ID</label><input name="egg_id" value="{{ suggested }}" required></div>
  <div><label>Batch</label><input name="batch" value="{{ batch }}"></div>
 </div>
 <div class="row">
  <div><label>Breed</label><input name="breed" value="{{ breed }}"></div>
  <div><label>Source / hen</label><input name="source" value="{{ source }}"></div>
 </div>
 <div class="row">
  <div><label>Set date (into incubator)</label><input name="set_date" type="date" value="{{ today }}"></div>
  <div><label>Fresh weight (g)</label><input name="fresh_weight_g" type="number" step="0.1"></div>
 </div>
 <label>Shell colour</label>
 <select name="shell_colour"><option>white</option><option selected>brown</option><option>tinted</option><option>other</option></select>
 <label>Notes</label><textarea name="notes" rows="2"></textarea>
 <button class="primary">Save egg</button>
 <div class="muted">Write the same ID on the shell in soft pencil, both ends.</div>
</form></div>
""" + FOOT

EGGS = HEAD + """
<div class="card"><h2>Eggs ({{ eggs|length }})</h2>
{% if not eggs %}<p class="muted">No eggs yet. Register one to start.</p>{% endif %}
<table><tr><th>Egg</th><th>Breed</th><th>Day</th><th>Runs</th><th>Outcome</th></tr>
{% for e in eggs %}
<tr>
 <td><a class="rowlink" href="/egg/{{ e.egg_id }}">{{ e.egg_id }}</a></td>
 <td>{{ e.breed or '-' }}</td>
 <td>{{ e.day if e.day is not none else '-' }}</td>
 <td>{{ e.nruns }}</td>
 <td>{% if e.outcome %}<span class="pill {{ 'p-hatched' if e.outcome=='hatched' else 'p-dead' }}">{{ e.outcome }}</span>
     {% else %}<span class="pill p-pending">pending</span>{% endif %}</td>
</tr>
{% endfor %}
</table></div>
""" + FOOT

EGG = HEAD + """
<div class="card"><h2>{{ egg.egg_id }}</h2>
 <table>
  <tr><th>Breed</th><td>{{ egg.breed or '-' }}</td><th>Batch</th><td>{{ egg.batch or '-' }}</td></tr>
  <tr><th>Source</th><td>{{ egg.source or '-' }}</td><th>Shell</th><td>{{ egg.shell_colour or '-' }}</td></tr>
  <tr><th>Set</th><td>{{ egg.set_date or '-' }}</td><th>Day</th><td>{{ day if day is not none else '-' }}</td></tr>
  <tr><th>Fresh wt</th><td>{{ egg.fresh_weight_g or '-' }} g</td><th>Runs</th><td>{{ runs|length }}</td></tr>
 </table>
 {% if egg.notes %}<div class="muted" style="margin-top:8px">{{ egg.notes }}</div>{% endif %}
</div>

<div class="card"><h2>Outcome at hatch</h2>
<form method="post" action="/outcome/{{ egg.egg_id }}">
 <label>What happened</label>
 <select name="outcome">
  <option value="">- not yet known -</option>
  {% for o in outcomes %}<option value="{{ o }}" {{ 'selected' if outcome and outcome.outcome==o else '' }}>{{ o }}</option>{% endfor %}
 </select>
 <div class="row">
  <div><label>Hatch date</label><input name="hatch_date" type="date" value="{{ outcome.hatch_date if outcome else '' }}"></div>
  <div><label>Sex (if known)</label>
   <select name="sex"><option value="">-</option>
    <option {{ 'selected' if outcome and outcome.sex=='female' else '' }}>female</option>
    <option {{ 'selected' if outcome and outcome.sex=='male' else '' }}>male</option></select></div>
 </div>
 <label><input type="checkbox" name="breakout_confirmed" value="1" style="width:auto"
   {{ 'checked' if outcome and outcome.breakout_confirmed else '' }}> Confirmed by break-out</label>
 <label>Notes</label><textarea name="notes" rows="2">{{ outcome.notes if outcome else '' }}</textarea>
 <button class="primary">Save outcome</button>
 <div class="muted">Break-out is the only way to tell truly infertile from a very early death.</div>
</form></div>

{% for r in runs %}
<div class="card"><h2>Run {{ r.started_at }}{% if r.incubation_day is not none %} - day {{ r.incubation_day }}{% endif %}</h2>
 <div class="muted">Your call: {{ r.human_call or 'none' }}{% if r.weight_g %} - {{ r.weight_g }} g{% endif %}</div>
 <div class="grid">
 {% for im in r.images %}
  <figure style="margin:0">
   <a href="/img/{{ egg.egg_id }}/{{ r.run_id }}/{{ im.filename }}" target="_blank">
    <img src="/img/{{ egg.egg_id }}/{{ r.run_id }}/{{ im.filename }}"></a>
   <figcaption>{{ im.light }} - angle {{ im.angle }}</figcaption>
  </figure>
 {% endfor %}
 </div>
</div>
{% endfor %}
""" + FOOT

app = Flask(__name__)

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
    with db() as con:
        eggs = con.execute("SELECT egg_id FROM eggs ORDER BY egg_id").fetchall()
        latest = con.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
        imgs = []
        if latest:
            imgs = con.execute(
                "SELECT * FROM images WHERE run_id=? ORDER BY angle, light",
                (latest["run_id"],)).fetchall()
    return render_template_string(INDEX, eggs=eggs, latest=latest, latest_images=imgs,
                                  suggested=next_egg_id(), calls=CALLS,
                                  red_on=red.value > 0, green_on=green.value > 0)

@app.route("/egg/new", methods=["GET", "POST"])
def egg_new():
    if request.method == "POST":
        f = request.form
        eid = clean_id(f.get("egg_id"))
        with db() as con:
            con.execute("""INSERT OR REPLACE INTO eggs
                (egg_id,batch,breed,source,set_date,fresh_weight_g,shell_colour,notes,created_at)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (eid, f.get("batch"), f.get("breed"), f.get("source"), f.get("set_date"),
                 f.get("fresh_weight_g") or None, f.get("shell_colour"), f.get("notes"),
                 datetime.now().isoformat(timespec="seconds")))
        return redirect(url_for("egg_page", egg_id=eid))
    with db() as con:
        last = con.execute("SELECT batch,breed,source FROM eggs ORDER BY created_at DESC LIMIT 1").fetchone()
    return render_template_string(NEWEGG, suggested=next_egg_id(), today=date.today().isoformat(),
                                  batch=last["batch"] if last else "B1",
                                  breed=last["breed"] if last else "",
                                  source=last["source"] if last else "")

@app.route("/eggs")
def eggs_page():
    rows = []
    with db() as con:
        for e in con.execute("SELECT * FROM eggs ORDER BY egg_id"):
            d = dict(e)
            d["day"] = incubation_day(e["set_date"])
            d["nruns"] = con.execute("SELECT COUNT(*) c FROM runs WHERE egg_id=?",
                                     (e["egg_id"],)).fetchone()["c"]
            o = con.execute("SELECT outcome FROM outcomes WHERE egg_id=?",
                            (e["egg_id"],)).fetchone()
            d["outcome"] = o["outcome"] if o else None
            rows.append(d)
    return render_template_string(EGGS, eggs=rows)

@app.route("/egg/<egg_id>")
def egg_page(egg_id):
    with db() as con:
        egg = con.execute("SELECT * FROM eggs WHERE egg_id=?", (egg_id,)).fetchone()
        if not egg:
            abort(404)
        outcome = con.execute("SELECT * FROM outcomes WHERE egg_id=?", (egg_id,)).fetchone()
        runs = []
        for r in con.execute("SELECT * FROM runs WHERE egg_id=? ORDER BY started_at DESC", (egg_id,)):
            d = dict(r)
            d["images"] = con.execute(
                "SELECT * FROM images WHERE run_id=? ORDER BY angle, light",
                (r["run_id"],)).fetchall()
            runs.append(d)
    return render_template_string(EGG, egg=egg, runs=runs, outcome=outcome,
                                  outcomes=OUTCOMES, day=incubation_day(egg["set_date"]))

@app.route("/outcome/<egg_id>", methods=["POST"])
def outcome_save(egg_id):
    f = request.form
    with db() as con:
        con.execute("""INSERT OR REPLACE INTO outcomes
            (egg_id,outcome,hatch_date,sex,breakout_confirmed,notes,recorded_at)
            VALUES (?,?,?,?,?,?,?)""",
            (egg_id, f.get("outcome") or None, f.get("hatch_date") or None,
             f.get("sex") or None, 1 if f.get("breakout_confirmed") else 0,
             f.get("notes"), datetime.now().isoformat(timespec="seconds")))
    return redirect(url_for("egg_page", egg_id=egg_id))

@app.route("/img/<egg_id>/<run_id>/<fn>")
def img(egg_id, run_id, fn):
    return send_from_directory(os.path.join(IMG_DIR, egg_id, run_id), fn)

@app.route("/led/<colour>", methods=["POST"])
def led_toggle(colour):
    led = red if colour == "red" else green
    led.off() if led.value > 0 else led.on()
    return redirect(url_for("index"))

@app.route("/capture", methods=["POST"])
def capture():
    f = request.form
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

    with hw_lock:
        red.off(); green.off()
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
                if a < angles - 1:
                    rotate(gap, 1)
            if angles > 1:
                rotate(gap * (angles - 1), -1)
        finally:
            red.off(); green.off()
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
    return redirect(url_for("index"))

@app.route("/spin", methods=["POST"])
def spin():
    with hw_lock:
        rotate(STEPS_PER_REV, 1)
    return redirect(url_for("index"))

@app.route("/export.csv")
def export_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["egg_id","batch","breed","source","shell_colour","set_date","fresh_weight_g",
                "run_id","captured_at","incubation_day","human_call","run_weight_g",
                "angle","light","image_file",
                "outcome","hatch_date","sex","breakout_confirmed",
                "exposure_us","analogue_gain"])
    with db() as con:
        rows = con.execute("""
            SELECT e.egg_id,e.batch,e.breed,e.source,e.shell_colour,e.set_date,e.fresh_weight_g,
                   r.run_id,r.started_at,r.incubation_day,r.human_call,r.weight_g,
                   i.angle,i.light,i.filename,
                   o.outcome,o.hatch_date,o.sex,o.breakout_confirmed,
                   i.exposure_us,i.analogue_gain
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

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, threaded=True)
