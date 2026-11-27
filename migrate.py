#!/usr/bin/env python3
"""One-off: import pre-database captures into the Solasuv database.

Scans ~/solasuv/images/<egg_id>/<run_id>/*.jpg and records anything the
database doesn't already know about. Safe to run more than once.
"""
import os, re, sqlite3, sys
from datetime import datetime

DATA_DIR = os.path.expanduser("~/solasuv")
IMG_DIR  = os.path.join(DATA_DIR, "images")
DB_FILE  = os.path.join(DATA_DIR, "solasuv.db")

if not os.path.isdir(IMG_DIR):
    sys.exit(f"No image folder at {IMG_DIR}")
if not os.path.exists(DB_FILE):
    sys.exit("No database yet - start the app once first so it creates the tables.")

con = sqlite3.connect(DB_FILE)
con.row_factory = sqlite3.Row

def run_started(run_id):
    try:
        return datetime.strptime(run_id, "%Y%m%d_%H%M%S").isoformat(timespec="seconds")
    except ValueError:
        return run_id

def parse(fn):
    m = re.match(r"a(\d+)_(green|red|mixed)\.jpg$", fn, re.I)
    if m:
        return int(m.group(1)), m.group(2).lower()
    m = re.match(r"a(\d+)\.jpg$", fn, re.I)
    if m:
        return int(m.group(1)), "white"
    return None, None

eggs = runs = imgs = 0
for egg_id in sorted(os.listdir(IMG_DIR)):
    egg_path = os.path.join(IMG_DIR, egg_id)
    if not os.path.isdir(egg_path):
        continue
    if not con.execute("SELECT 1 FROM eggs WHERE egg_id=?", (egg_id,)).fetchone():
        con.execute("INSERT INTO eggs (egg_id,notes,created_at) VALUES (?,?,?)",
                    (egg_id, "imported from pre-database captures",
                     datetime.now().isoformat(timespec="seconds")))
        eggs += 1
    for run_id in sorted(os.listdir(egg_path)):
        run_path = os.path.join(egg_path, run_id)
        if not os.path.isdir(run_path):
            continue
        if not con.execute("SELECT 1 FROM runs WHERE run_id=?", (run_id,)).fetchone():
            con.execute("INSERT INTO runs (run_id,egg_id,started_at) VALUES (?,?,?)",
                        (run_id, egg_id, run_started(run_id)))
            runs += 1
        for fn in sorted(os.listdir(run_path)):
            if not fn.lower().endswith(".jpg"):
                continue
            angle, light = parse(fn)
            if angle is None:
                print(f"  skipped (odd filename): {egg_id}/{run_id}/{fn}")
                continue
            if con.execute("SELECT 1 FROM images WHERE run_id=? AND filename=?",
                           (run_id, fn)).fetchone():
                continue
            con.execute("""INSERT INTO images (run_id,egg_id,angle,light,filename,captured_at)
                           VALUES (?,?,?,?,?,?)""",
                        (run_id, egg_id, angle, light, fn, run_started(run_id)))
            imgs += 1

con.commit()
print(f"imported {eggs} eggs, {runs} runs, {imgs} images")
print("database now holds", con.execute("SELECT COUNT(*) c FROM eggs").fetchone()["c"], "eggs")
con.close()
