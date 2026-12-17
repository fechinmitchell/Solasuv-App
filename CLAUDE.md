# Solasuv App

Raspberry Pi 5 egg candler. Green (530 nm) and red (660 nm) LED banks light each
egg, a stepper turns it, and picamera2 captures a green + red image pair at each
angle. Every egg is logged by ID in SQLite and its verified hatch outcome is
added later. Main goal: clear infertile and dead eggs early. Sexing is a side
experiment.

## Project rules

- Code must run on the Pi (ARM64, Raspberry Pi OS Bookworm, system Python 3).
- Never commit images, CSVs, model files or secrets.
- Never drop or overwrite egg labels (eggs, runs, outcomes tables).
- Simple models first (logistic regression / random forest) before any neural
  net, and always test on a clutch the model never trained on.
- Small commits, pushed straight to `main`, no Co-Authored-By lines.

## Files

| File | What it does |
|---|---|
| `app.py` | The rig. Flask web app on port 8000: live MJPEG camera feed, LED toggles, egg registry, capture runs, hatch outcomes, CSV export, settings (focus, clock, backups, PIN). Drives the LEDs and stepper through gpiozero and the camera through picamera2. Creates the SQLite schema on start. |
| `verdict.py` | Model hook. `predict(run, images, run_dir)` returns `None` until a model exists, then a dict with `status` (developing/clear/dead), `confidence`, `day_estimate`, `model`. app.py calls it per run and caches by run_id. `available()` switches the "no model yet" copy. |
| `templates/`, `static/` | Jinja templates and plain CSS/JS for the web UI. No build step. `static/manifest.json` + `icon.svg` let phones add it to the home screen. |
| `train.py` | Trains logistic regression and a random forest on per-run green/red image stats (centre-crop brightness, spread, dark/blown fractions, edge strength, red/green ratio, optional incubation day). `--target swipe` (default, swipe labels) or `--target outcome` (hatched vs infertile/quitter/dead-in-shell). Scores leave-one-clutch-out only (clutch = batch, else set date); refuses with fewer than 2 clutches. Saves `.pkl` models and a JSON report to `~/solasuv/models/`. Opens the DB read-only. Not wired into verdict.py yet. |
| `train_cnn.py` | Small pretrained CNN (MobileNetV3-Small, torchvision) on the same labels. Each angle's green + red shots become one RGB picture (R=red, G=green, B=mean), centre-cropped like train.py. `--mode embed` (default: frozen network, logistic regression on the averaged embeddings + incubation day) or `--mode finetune` (retrains the last 3 blocks). Scores leave-one-clutch-out next to train.py's logreg/forest on the same runs and folds, and reports bad eggs caught at a cut-off that flags at most 2% of good eggs. Refuses below 300 labelled eggs, 3 clutches or 30 eggs per side; `--force` is a dry run that saves nothing. Report marks `deployable` only if the data gates pass, it beats the baseline and the 2% gate holds. `--check` tests the torch install and speed. Saves to `~/solasuv/models/`. Not wired into verdict.py (`predict_run()` is there for when it is). |
| `settings.py` | Rig settings kept with the data in `~/solasuv/settings.json` (mode 600, never in git): `lens_position`, `pin_hash`, Flask `secret_key`. `load()`, `save(**changes)` (atomic; `None` removes a key), `secret_key()`. |
| `backup.py` | Database backup with SQLite's online backup API + `PRAGMA integrity_check`, to `~/solasuv/backups/` (keeps 14). Also to any mounted drive under `/media` or `/mnt` that has a top-level `solasuv-backup` folder, plus copies images missing there (add only, never deletes). app.py runs it in a background thread when the newest backup is over 20 h old; `python3 backup.py` by hand. Standard library only. |
| `migrate.py` | Holds `add_label_tables()` (the `swipe_labels` table; app.py calls it on start) and a one-off, re-runnable import of captures made before the database existed. Walks `~/solasuv/images/<egg_id>/<run_id>/*.jpg` and adds any missing eggs, runs and images. Filenames `aN_green.jpg` / `aN_red.jpg` are parsed; legacy `aN.jpg` is recorded with light `white`. Only creates and inserts, never updates. Needs the DB to exist (start the app once first). |
| `focus_sweep.py` | Coarse manual focus sweep, LensPosition 0.0 to 12.0 dioptres in 0.5 steps, with the green (or red) LED on. Scores sharpness as gradient variance of the centre crop and prints the top five. Saves frames to `~/solasuv/focus/`. |
| `focus_check.py` | Reads the `~/solasuv/focus/` frames and prints brightness stats (mean, min, max, % blown >250, % dark <5) for the centre crop, to tell under- from over-exposure. No camera needed. |
| `focus_diag.py` | Checks whether the lens actually moves. Lists the camera's Af/Lens controls, sets several manual positions and prints asked vs reported LensPosition and sharpness, then runs one autofocus cycle. Saves to `~/solasuv/focus_diag/`. Room light, no LEDs. |
| `focus_window.py` | Autofocus restricted to the centre third of the sensor (AfMetering Windows, AfRange Macro), then a fine manual sweep from 4.0 to 16.0 dioptres. Prints the peak. Saves to `~/solasuv/focus_window/`. Room light, no LEDs. |
| `lights.py` | The light banks. `LIGHTS` lists each one (key, BCM pin, label, nm, UI colour); add a row to add a light and the sliders, sweeps and capture blend pick it up. `Lights`/`Light` dim 0-100 % (whole percent): 0 and 100 are plain off/on with no PWM, anything between is PWM at `PWM_HZ` (1000) on the driver's enable pin. `sweep_plan(mode, step)` (mix = levels adding to 100, grid = every combination, solo = each light alone), `pwm_safe_exposure()` rounds an exposure to whole PWM pulses (else rolling-shutter stripes). |
| `visibility.py` | "How much of the inside of the egg can you see". Finds the lit egg, takes its inside (85 % of the fitted ellipse), cuts it into 24 px squares at 768 px width; a square is visible when one colour channel is neither too dark (<16) nor blown (>=250, or >20 % blown in the square) and shows band-pass structure >= 3x the camera noise and >= 1 % of local brightness. Noise comes from the difference of two back-to-back frames (`noise_frame=`); a single JPEG underrates noise, so single-frame clarity reads high. Returns `visible_pct` (headline), `exposed_pct` ("light gets through"), `clipped_pct`, `dark_pct`, `clarity` (median detail/noise), `banding_pct` (PWM stripes, warn >= 1.5), egg position, warnings. `visibility_map()` tints squares green/red. CLI: `python3 visibility.py <files or folders> [--map DIR]` averages per light. numpy + Pillow (scipy optional). Thresholds were tuned on synthetic eggs; check against real captures. |
| `blendlab.py` | Light lab. `Lab.shoot(levels, path, noise_path)`: set levels, fix white balance (ColourGains 1.0/1.0), let AE settle, lock exposure (rounded to whole PWM pulses when dimmed), capture (+ a second frame for noise). Handles both libcamera exposure APIs (`ExposureTimeMode` on 0.5+, else `AeEnable` + `ExposureTime=0` to go back to auto). `Lab.start()` runs a sweep in a background thread holding `hw_lock`: per angle every blend x repeats, then the first blend again as a drift check, then turns the egg (back to start at the end). Scores each shot, saves picture + map, deletes the noise frame. Max 400 pictures. `summarise()` ranks blends (visible %, ties within 2 points by clarity) and warns on drift > 5, repeat gap > 5, stripes, no egg, nothing visible (clear egg). |
| `tests/` | `python3 -m unittest discover -s tests` (about a minute; needs flask, gpiozero, numpy, Pillow; runs on the Pi too). `test_visibility.py` scores synthetic eggs (`synth_egg.py`: red passes the egg, green shows veins), `test_lights.py` checks PWM on gpiozero mock pins, `test_lab_app.py` runs `lab_flow.py` (the whole light lab and capture through Flask) against fake `picamera2`/`libcamera` in `tests/stubs/` for both libcamera APIs. |
| `deploy.sh` | Run on the dev machine. rsyncs the repo (minus `.git` and `deploy.sh`) to `solasuv@solasuv.local:~/solasuv-app/`, restarts the `solasuv` service, then checks port 8000 and prints the last 30 journal lines on failure. |
| `solasuv.service` | systemd unit. Runs `/usr/bin/python3 /home/solasuv/solasuv-app/app.py` as user `solasuv`, restart on failure after 5 s. |

## Hardware

All pin numbers are BCM (gpiozero default).

| Part | GPIO | Notes |
|---|---|---|
| Red LED bank (660 nm) | 17 | `lights.LIGHTS` (dimmable, PWM 1 kHz) in app.py; `LED(17)` in focus_sweep.py |
| Green LED bank (530 nm) | 27 | `lights.LIGHTS` (dimmable, PWM 1 kHz) in app.py; `LED(27)` in focus_sweep.py |
| Stepper IN1-IN4 | 18, 23, 24, 25 | 4-wire half-step sequence, 4096 steps/rev, 2 ms per step (28BYJ-48 style via a driver board). Coils are switched off after each move. |
| Camera | CSI | picamera2. Needs an autofocus module (focus scripts use `AfMode`, `LensPosition`, `autofocus_cycle`). |

Capture sequence (`/capture`): all lights off, then for each angle: green on,
wait `LED_SETTLE` (0.8 s), capture, off; red the same way; then mixed (both on).
If a blend is saved from the light lab (`capture_blend` in settings.json), each
angle also gets `a<N>_blend.jpg` (light `blend`, levels JSON in `images.levels`),
taken last so the three standard shots stay comparable with older runs. Then
rotate `4096 // angles` steps; after the last angle, rotate back to the start.
Resolution 1536x864. All hardware use is serialised by `hw_lock`.

## Data and config paths

Constants are at the top of each script; no env vars. Settings changed from the
web UI (focus, PIN) live in `~/solasuv/settings.json` via `settings.py`.

| Path | Used by |
|---|---|
| `~/solasuv/solasuv.db` | SQLite DB (app.py, migrate.py) |
| `~/solasuv/images/<egg_id>/<run_id>/a<angle>_<green\|red>.jpg` | Capture images. `run_id` is `YYYYMMDD_HHMMSS`. |
| `~/solasuv/blends/<test_id>/s<seq>_a<angle>.jpg` and `..._map.jpg` | Light lab pictures and visibility maps (blendlab.py) |
| `~/solasuv/focus/`, `~/solasuv/focus_diag/`, `~/solasuv/focus_window/` | Focus tool output |
| `~/solasuv/settings.json` | Lens position, PIN hash, session key (settings.py) |
| `~/solasuv/backups/solasuv_<YYYYMMDD_HHMMSS>.db` | Daily DB backups (backup.py) |
| `/home/solasuv/solasuv-app/` | Deployed code (service WorkingDirectory) |

`~` is the `solasuv` user's home on the Pi (hostname `solasuv.local`).

### Database tables (created by `init_db()` in app.py)

- `eggs` (egg_id PK, batch, breed, source, set_date, fresh_weight_g, shell_colour, notes, created_at)
- `runs` (run_id PK, egg_id, started_at, incubation_day, human_call, weight_g, notes)
- `images` (id PK, run_id, egg_id, angle, light, filename, captured_at)
- `outcomes` (egg_id PK, outcome, hatch_date, sex, breakout_confirmed, notes, recorded_at)
- `swipe_labels` (id PK, run_id, egg_id, label, created_at, undone_at), created by
  `migrate.add_label_tables()`. Labels from `/review`: developing, not_developing,
  unsure. Append-only; undo sets `undone_at`. The current label for a run is its
  newest row with `undone_at` NULL. Separate from `runs.human_call` and `outcomes`.
- `blend_tests` (id PK, started_at, finished_at, egg_id, mode, step, angles, repeats,
  planned, status, note, error) and `blend_shots` (test_id, seq, angle, rep, drift,
  levels JSON, filename, map_filename, exposure/gain used and AE's pick, visible_pct,
  exposed_pct, clipped_pct, dark_pct, clarity, contrast_pct, banding_pct, egg_found,
  metrics JSON), created by `blendlab.add_lab_tables()`. Light lab only, not labels.
- `images.levels` (TEXT, JSON) is set only on `blend` shots.

Outcomes: hatched, dead-in-shell, quitter, infertile, contaminated.
Human calls: developing, clear, dead, unsure (or blank).
Incubation day is computed from `set_date` at capture time.
Egg status in the UI: outcome if recorded, else the latest run's human call,
else the model verdict. Clear or dead with no outcome puts the egg in the
"to take out" list. `INCUBATION_DAYS` (21) and `CANDLE_DAYS` (7, 14, 18) are
constants in app.py. `/egg/new` on an existing ID only fills blank fields.

## Web routes (app.py)

`/` egg dashboard (day ring, status, "to take out" list, filters) ·
`/candle` live view + big capture button + rig tools · `/stream` MJPEG ·
`/eggs` redirects to `/?show=all` · `/egg/new` add eggs (`?id=` prefills) ·
`/egg/<id>` latest result card, verdict slot, your call, remove prompt,
earlier runs, your swipe, outcome form · `POST /run/<run_id>/call` sets a blank human
call (never overwrites) · `POST /outcome/<id>` only fills blank outcome fields and
appends notes (never overwrites) · `POST /capture` ·
`POST /led/<red|green>` toggle ·
`POST /spin` one full turn · `POST /selftest` LEDs + motor ·
`/review` swipe screen (one card per unlabelled run, green + red side by side,
tap to change angle, right = developing, left = not developing, skip = unsure,
undo; JS in `static/review.js`; loads 100 at a time) · `POST /review/label` ·
`POST /review/undo` · `/train` label readiness, last held-out scores, Train
buttons that run train.py in a subprocess (one at a time, output kept in
`~/solasuv/models/last_train.txt`) ·
`/settings` focus (autofocus on the centre third with green on, or type a
position), Pi clock (set from the phone's time via `sudo -n date -s`), backups
(back up now, download DB, CSV), PIN · `/login` · `POST /lock` ·
`POST /focus` · `POST /clock` · `POST /backup` · `/backup.db` fresh checked DB copy ·
`/img/<egg>/<run>/<file>` · `/export.csv` one row per image joined to egg, run,
outcome and current swipe label (last column `light_levels`) ·
`/lab` light lab: live feed, a slider per light (JSON `POST /lab/lights`,
409 while the rig is busy; fixed white balance while any light is on, auto
again when all off), presets, "keep total at 100 %", score this blend now,
use this blend in captures, automatic test form (JS in `static/lab.js`) ·
`POST /lab/start` · `/lab/status` JSON progress · `POST /lab/cancel` ·
`/lab/test/<id>` best blend + map, bar chart (or heatmap for grid), ranked
table, drift check · `/lab/img/<id>/<file>` · `POST /lab/use` save/clear the
capture blend. Capture refuses while a light test runs.

Rig safety in app.py: the saved `lens_position` is applied (AfMode Manual) at
start and after every focus change. `clock_problem()` flags a clock before 2025
or earlier than the newest runs/eggs/swipe record; capture refuses then and every
page shows a "use this phone's time" banner. With a PIN set, every POST plus
`/export.csv` and `/backup.db` need an unlocked session (one year, SameSite=Lax;
changing the PIN locks other phones); JSON posts get 401. 10 wrong PINs lock
login for 5 minutes. No PIN = open, as before.

## Dependencies

On the Pi, from apt (system Python, no venv; picamera2 and libcamera are not
reliably pip-installable):

```
sudo apt install python3-picamera2 python3-flask python3-gpiozero python3-numpy python3-pil python3-sklearn
```

- app.py: flask, picamera2, gpiozero
- focus_sweep.py: picamera2, libcamera, gpiozero, numpy
- focus_diag.py, focus_window.py: picamera2, libcamera, numpy
- focus_check.py: numpy, Pillow
- migrate.py, backup.py, settings.py: standard library only
- lights.py: gpiozero (only for `Lights`); visibility.py: numpy, Pillow (scipy if present);
  blendlab.py: both
- train.py: numpy, Pillow, scikit-learn
- train_cnn.py: train.py's packages plus torch + torchvision, which are not in apt for
  Bookworm: `python3 -m venv --system-site-packages ~/solasuv-ml` then
  `~/solasuv-ml/bin/pip install torch torchvision` (PyPI has aarch64 cp311 wheels).
  The first run downloads the pretrained weights to `~/.cache/torch` (needs internet once).
- deploy.sh (dev machine): bash, rsync, ssh, mDNS for `solasuv.local`

## Run commands

```
# deploy from dev machine
./deploy.sh                       # then open http://solasuv.local:8000

# install the service (once, on the Pi)
sudo cp solasuv.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now solasuv
sudo journalctl -u solasuv -f

# run by hand on the Pi
python3 app.py

# focus tools: the app holds the camera and GPIO, so stop it first
sudo systemctl stop solasuv
python3 focus_sweep.py            # or focus_diag.py / focus_window.py
python3 focus_check.py            # no need to stop the app for this one
sudo systemctl start solasuv

# import pre-database captures (safe to repeat)
python3 migrate.py

# train on swipe labels or outcomes (no need to stop the app)
python3 train.py                  # or --target outcome, --no-day
~/solasuv-ml/bin/python train_cnn.py --check   # torch install + speed
~/solasuv-ml/bin/python train_cnn.py           # or --target outcome, --mode finetune, --force

# visibility score of existing captures, averaged per light (no need to stop the app)
python3 visibility.py ~/solasuv/images          # --map DIR saves where it can see

# tests (fake camera, mock GPIO; fine on the Pi or a laptop)
python3 -m unittest discover -s tests
```

## What breaks off the Pi

- `app.py` will not even import: picamera2 (and libcamera) and gpiozero are imported and the
  camera, LEDs and stepper are all opened at module load. To work on it
  elsewhere you would need to stub `picamera2` and set
  `GPIOZERO_PIN_FACTORY=mock`.
- `focus_sweep.py`, `focus_diag.py`, `focus_window.py` need picamera2 +
  libcamera and a real autofocus camera; focus_sweep also needs GPIO.
- `solasuv.service` assumes systemd, a `solasuv` user, code in
  `/home/solasuv/solasuv-app` and `/usr/bin/python3` with the apt packages.
- `deploy.sh` assumes SSH to `solasuv@solasuv.local` and passwordless sudo for
  `systemctl` / `journalctl`. Setting the clock from the web UI needs passwordless
  sudo for `date` (and `hwclock`, optional) for the `solasuv` user.
- The daily backup thread only starts when app.py is run as a script (as the
  service does).
- Portable: `migrate.py`, `train.py`, `train_cnn.py`, `visibility.py` and `focus_check.py` (they only need the
  `~/solasuv/...` folders to exist).
- No hardcoded `/home/pi` paths anywhere; data paths use `~`.

## Known gaps

- Plain HTTP on 0.0.0.0:8000: the PIN keeps people on the Wi-Fi from changing
  things, not from watching traffic. Keep the rig on a private network.
- Tested off the Pi with a stubbed camera only; autofocus and `date -s` need a
  check on the real rig.
- Light lab, untested on the rig: PWM dimming through the LED drivers (the
  driver's PWM input should take 1 kHz; lgpio software PWM has some jitter),
  locking exposure via picamera2 controls, and whether the visibility
  thresholds match what a person sees on real eggs (check with the maps).
  A sweep's stripes column is the check for PWM flicker.
