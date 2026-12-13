#!/usr/bin/env python3
"""Back up the database (and, to a USB stick, the images).

- The database is copied with SQLite's online backup, so it is safe while the
  app is running, then checked with PRAGMA integrity_check before it is kept.
- Copies go to ~/solasuv/backups/ (newest KEEP kept). That protects against a
  bad write or a mistake, not against the SD card dying.
- For that, plug in a USB stick with a top-level folder named `solasuv-backup`.
  Any mounted drive under /media or /mnt with that folder gets the database
  copies too, plus every image that isn't on it yet. Images are only ever
  added there, never deleted.

The app runs this once a day by itself. By hand:
    python3 backup.py
"""
import os, shutil, sqlite3, sys, tempfile
from datetime import datetime

DATA_DIR   = os.path.expanduser("~/solasuv")
DB_FILE    = os.path.join(DATA_DIR, "solasuv.db")
IMG_DIR    = os.path.join(DATA_DIR, "images")
LOCAL_DIR  = os.path.join(DATA_DIR, "backups")
USB_ROOTS  = ("/media", "/mnt")
USB_MARKER = "solasuv-backup"
KEEP       = 14
PREFIX     = "solasuv_"


def usb_targets():
    """Folders named solasuv-backup at the top of a mounted drive."""
    found = []
    for root in USB_ROOTS:
        # /media/<user>/<drive> (desktop automount) or /media/<drive>, /mnt/<drive>
        for depth1 in sorted(os.listdir(root)) if os.path.isdir(root) else []:
            p1 = os.path.join(root, depth1)
            for cand in (p1, *[os.path.join(p1, d) for d in safe_listdir(p1)]):
                t = os.path.join(cand, USB_MARKER)
                if os.path.isdir(t) and os.access(t, os.W_OK) and t not in found:
                    found.append(t)
    return found


def safe_listdir(p):
    try:
        return sorted(os.listdir(p)) if os.path.isdir(p) else []
    except OSError:
        return []


def snapshot(dest_path):
    """Consistent copy of the live database at dest_path, integrity-checked."""
    src = sqlite3.connect(f"file:{DB_FILE}?mode=ro", uri=True, timeout=30)
    dst = sqlite3.connect(dest_path)
    try:
        src.backup(dst)
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        dst.close(); src.close()
    if ok != "ok":
        os.remove(dest_path)
        raise RuntimeError(f"backup failed integrity check: {ok}")
    return dest_path


def backup_db(folder):
    os.makedirs(folder, exist_ok=True)
    name = f"{PREFIX}{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".partial_", suffix=".db")
    os.close(fd)
    try:
        snapshot(tmp)
        final = os.path.join(folder, name)
        os.replace(tmp, final)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    old = sorted(f for f in os.listdir(folder) if f.startswith(PREFIX) and f.endswith(".db"))
    for f in old[:-KEEP]:
        os.remove(os.path.join(folder, f))
    return final


def copy_new_images(dest_root):
    """Copy images missing from dest_root/images. Never deletes or overwrites."""
    n = 0
    dest = os.path.join(dest_root, "images")
    for dirpath, _, files in os.walk(IMG_DIR):
        rel = os.path.relpath(dirpath, IMG_DIR)
        for f in files:
            target = os.path.join(dest, rel, f)
            if not os.path.exists(target):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(os.path.join(dirpath, f), target + ".partial")
                os.replace(target + ".partial", target)
                n += 1
    return n


def latest(folder=LOCAL_DIR):
    """(path, datetime) of the newest local backup, or (None, None)."""
    try:
        files = sorted(f for f in os.listdir(folder) if f.startswith(PREFIX) and f.endswith(".db"))
    except OSError:
        files = []
    if not files:
        return None, None
    stamp = files[-1][len(PREFIX):-3]
    try:
        return os.path.join(folder, files[-1]), datetime.strptime(stamp, "%Y%m%d_%H%M%S")
    except ValueError:
        return os.path.join(folder, files[-1]), None


def run():
    """Do a full backup. Returns lines describing what happened."""
    if not os.path.exists(DB_FILE):
        return ["No database yet, nothing to back up."]
    lines = [f"database -> {backup_db(LOCAL_DIR)}"]
    usbs = usb_targets()
    if not usbs:
        lines.append(f"no USB stick with a '{USB_MARKER}' folder found; local copy only")
    for t in usbs:
        try:
            lines.append(f"database -> {backup_db(t)}")
            lines.append(f"{copy_new_images(t)} new image(s) -> {t}/images")
        except OSError as e:
            lines.append(f"USB backup to {t} failed: {e}")
    return lines


if __name__ == "__main__":
    try:
        print("\n".join(run()))
    except Exception as e:
        sys.exit(f"Backup failed: {e}")
