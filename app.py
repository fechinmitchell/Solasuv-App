#!/usr/bin/env python3
"""Solasuv App - single-file web control for the candling rig."""
import io, os, re, csv, threading
from time import sleep
from datetime import datetime
from flask import (Flask, Response, render_template_string, request,
                   redirect, url_for, send_from_directory, abort)
from picamera2 import Picamera2
from picamera2.encoders import JpegEncoder
from picamera2.outputs import FileOutput
from gpiozero import OutputDevice, LED

DATA_DIR    = os.path.expanduser("~/solasuv")
IMG_DIR     = os.path.join(DATA_DIR, "images")
CSV_FILE    = os.path.join(DATA_DIR, "captures.csv")
STEP_PINS   = [18, 23, 24, 25]
RED_PIN     = 17     # FemtoBuck RED CTRL   -> Pi pin 11
GREEN_PIN   = 27     # FemtoBuck GREEN CTRL -> Pi pin 13
LED_SETTLE  = 0.8    # seconds after lighting before the shot
RESOLUTION  = (1536, 864)
PORT        = 8000

os.makedirs(IMG_DIR, exist_ok=True)
if not os.path.exists(CSV_FILE):
    with open(CSV_FILE, "w", newline="") as f:
        csv.writer(f).writerow(
            ["capture_time","egg_id","run_id","angle","light","image_file","weight_g","notes"])

# ---------- lights ----------
red   = LED(RED_PIN)      # digital on/off - steady, no PWM jitter
green = LED(GREEN_PIN)
red.off(); green.off()

# ---------- turntable ----------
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

# ---------- camera ----------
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

def clean_id(s):
    s = re.sub(r"[^A-Za-z0-9_-]", "_", (s or "").strip())
    return s or "test"

def get_runs():
    runs = []
    if not os.path.isdir(IMG_DIR):
        return runs
    for egg_id in os.listdir(IMG_DIR):
        egg_path = os.path.join(IMG_DIR, egg_id)
        if not os.path.isdir(egg_path):
            continue
        for run_id in os.listdir(egg_path):
            run_path = os.path.join(egg_path, run_id)
            if not os.path.isdir(run_path):
                continue
            imgs = sorted(f for f in os.listdir(run_path) if f.lower().endswith(".jpg"))
            if imgs:
                runs.append({"egg_id": egg_id, "run_id": run_id,
                             "images": imgs, "mtime": os.path.getmtime(run_path)})
    runs.sort(key=lambda r: r["mtime"], reverse=True)
    return runs

def next_egg_id():
    ids = []
    if os.path.isdir(IMG_DIR):
        ids = [d for d in os.listdir(IMG_DIR) if os.path.isdir(os.path.join(IMG_DIR, d))]
    best, prefix, width = 0, "B1-", 3
    for eid in ids:
        m = re.search(r"(\d+)$", eid)
        if m and int(m.group(1)) >= best:
            best = int(m.group(1))
            prefix = eid[:m.start()]
            width = len(m.group(1))
    if best == 0:
        return "B1-001"
    return f"{prefix}{best + 1:0{width}d}"

CSS = """
<style>
*{box-sizing:border-box}
body{font-family:system-ui,Arial,sans-serif;margin:0;background:#f4f1ec;color:#222}
header{background:#1e1e1e;color:#fff;padding:14px 18px;display:flex;align-items:center;justify-content:space-between}
header .brand{font-size:20px;font-weight:600}
header nav a{color:#cfcfcf;text-decoration:none;margin-left:16px;font-size:15px}
.wrap{max-width:820px;margin:0 auto;padding:16px}
.card{background:#fff;border-radius:12px;padding:16px;margin-bottom:16px;box-shadow:0 1px 3px rgba(0,0,0,.1)}
h2{margin:0 0 10px;font-size:14px;color:#666;text-transform:uppercase;letter-spacing:.05em}
img.feed{width:100%;border-radius:8px;background:#000;display:block}
label{display:block;font-size:14px;margin:10px 0 4px;color:#444}
input,select{font-size:16px;padding:10px;border:1px solid #ccc;border-radius:8px;width:100%}
button{font-size:16px;font-weight:600;padding:14px;border:0;border-radius:10px;width:100%;margin-top:10px;cursor:pointer}
.primary{background:#2f7d32;color:#fff}
.ghost{background:#e6e2da;color:#333}
.onred{background:#c0392b;color:#fff}
.ongreen{background:#2f7d32;color:#fff}
.muted{color:#888;font-size:13px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:10px;margin-top:12px}
.grid img{width:100%;border-radius:8px;display:block;background:#000}
.grid figcaption{font-size:11px;color:#777;text-align:center;margin-top:3px}
.btnlink{display:inline-block;margin-top:14px;color:#2f7d32;text-decoration:none;font-weight:600}
.runlist{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px;margin-top:12px}
.runcard{display:block;text-decoration:none;color:inherit;border:1px solid #eee;border-radius:10px;overflow:hidden;background:#fafafa}
.runcard img{width:100%;height:130px;object-fit:cover;display:block;background:#000}
.runmeta{padding:8px 10px;display:flex;flex-direction:column;gap:2px}
</style>
"""

HEAD = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Solasuv App</title>""" + CSS + """</head><body>
<header><span class="brand">Solasuv App</span>
<nav><a href="/">Home</a><a href="/runs">All runs</a></nav></header>
<div class="wrap">"""

FOOT = "</div></body></html>"

INDEX = HEAD + """
<div class="card"><h2>Live view</h2><img class="feed" src="/stream"></div>

<div class="card"><h2>Lights</h2>
 <form method="post" action="/led/red">
  <button class="{{ 'onred' if red_on else 'ghost' }}" type="submit">Red {{ 'ON - tap to turn off' if red_on else 'off' }}</button>
 </form>
 <form method="post" action="/led/green">
  <button class="{{ 'ongreen' if green_on else 'ghost' }}" type="submit">Green {{ 'ON - tap to turn off' if green_on else 'off' }}</button>
 </form>
 <div class="muted">For framing only. Capture handles the lights itself.</div>
</div>

<div class="card"><h2>Capture an egg</h2>
 <form method="post" action="/capture">
  <label>Egg ID</label>
  <input name="egg_id" value="{{ suggested }}" required>
  <label>Angles (a green + red pair is taken at each)</label>
  <select name="angles"><option>1</option><option>3</option><option selected>4</option><option>6</option></select>
  <button class="primary" type="submit">Capture</button>
  <div class="muted">Green shot then red shot at every angle. Takes a few seconds.</div>
 </form></div>

<div class="card"><h2>Test hardware</h2>
 <form method="post" action="/spin"><button class="ghost" type="submit">Spin one full turn</button></form>
 <form method="post" action="/selftest"><button class="primary" type="submit">Run full test (lights + motor)</button></form>
 <div class="muted">Green lights while it turns a quarter, then red, then it returns and blinks. No photos saved.</div>
</div>

{% if latest %}
<div class="card"><h2>Latest run - {{ latest.egg_id }}</h2>
 <div class="muted">{{ latest.run_id }}</div>
 <div class="grid">
 {% for im in latest.images %}
  <figure style="margin:0">
   <a href="/img/{{ latest.egg_id }}/{{ latest.run_id }}/{{ im }}" target="_blank"><img src="/img/{{ latest.egg_id }}/{{ latest.run_id }}/{{ im }}"></a>
   <figcaption>{{ im }}</figcaption>
  </figure>
 {% endfor %}
 </div>
 <a class="btnlink" href="/runs">View all {{ total }} runs</a>
</div>
{% else %}
<div class="card"><p class="muted">No captures yet - take your first one above.</p></div>
{% endif %}
""" + FOOT

RUNS = HEAD + """
<div class="card"><h2>All runs ({{ runs|length }})</h2>
 {% if not runs %}<p class="muted">Nothing captured yet.</p>{% endif %}
 <div class="runlist">
 {% for r in runs %}
  <a class="runcard" href="/run/{{ r.egg_id }}/{{ r.run_id }}">
   <img src="/img/{{ r.egg_id }}/{{ r.run_id }}/{{ r.images[0] }}">
   <div class="runmeta"><strong>{{ r.egg_id }}</strong><span class="muted">{{ r.run_id }}</span><span class="muted">{{ r.images|length }} photos</span></div>
  </a>
 {% endfor %}
 </div>
</div>
""" + FOOT

RUN = HEAD + """
<div class="card"><h2>{{ egg_id }}</h2>
 <div class="muted">Run {{ run_id }} - {{ images|length }} photos</div>
 <div class="grid">
 {% for im in images %}
  <figure style="margin:0">
   <a href="/img/{{ egg_id }}/{{ run_id }}/{{ im }}" target="_blank"><img src="/img/{{ egg_id }}/{{ run_id }}/{{ im }}"></a>
   <figcaption>{{ im }}</figcaption>
  </figure>
 {% endfor %}
 </div>
 <a class="btnlink" href="/runs">Back to all runs</a>
</div>
""" + FOOT

app = Flask(__name__)

def gen_frames():
    while True:
        with stream_out.condition:
            stream_out.condition.wait()
            frame = stream_out.frame
        yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + frame + b'\r\n')

@app.route("/")
def index():
    runs = get_runs()
    return render_template_string(INDEX, latest=runs[0] if runs else None,
                                  total=len(runs), suggested=next_egg_id(),
                                  red_on=red.value > 0, green_on=green.value > 0)

@app.route("/stream")
def stream():
    return Response(gen_frames(), mimetype="multipart/x-mixed-replace; boundary=frame")

@app.route("/runs")
def runs_page():
    return render_template_string(RUNS, runs=get_runs())

@app.route("/run/<egg_id>/<run_id>")
def run_page(egg_id, run_id):
    run_path = os.path.join(IMG_DIR, egg_id, run_id)
    if not os.path.isdir(run_path):
        abort(404)
    imgs = sorted(f for f in os.listdir(run_path) if f.lower().endswith(".jpg"))
    return render_template_string(RUN, egg_id=egg_id, run_id=run_id, images=imgs)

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
    egg_id = clean_id(request.form.get("egg_id"))
    angles = int(request.form.get("angles") or 4)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = os.path.join(IMG_DIR, egg_id, run_id)
    os.makedirs(run_dir, exist_ok=True)
    with hw_lock:
        red.off(); green.off()
        gap = STEPS_PER_REV // angles
        try:
            for a in range(angles):
                for colour, led in (("green", green), ("red", red)):
                    led.on()
                    sleep(LED_SETTLE)
                    fname = f"a{a}_{colour}.jpg"
                    picam2.capture_file(os.path.join(run_dir, fname))
                    led.off()
                    with open(CSV_FILE, "a", newline="") as f:
                        csv.writer(f).writerow(
                            [datetime.now().strftime("%Y%m%d_%H%M%S"), egg_id, run_id,
                             a, colour, f"{egg_id}/{run_id}/{fname}", "", ""])
                if a < angles - 1:
                    rotate(gap, 1)
            if angles > 1:
                rotate(gap * (angles - 1), -1)
        finally:
            red.off(); green.off()
    return redirect(url_for("index"))

@app.route("/selftest", methods=["POST"])
def selftest():
    quarter = STEPS_PER_REV // 4
    with hw_lock:
        try:
            for led in (green, red):
                led.on()
                rotate(quarter, 1)
                led.off()
            rotate(quarter * 2, -1)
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

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, threaded=True)
