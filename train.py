#!/usr/bin/env python3
"""Train simple models on the green/red candling images.

Each capture run becomes one row of plain numbers (brightness, spread,
dark/blown fractions, edge strength, red-to-green ratio) from the centre of
the green and red shots, averaged over the angles. Two simple models are
trained, logistic regression and a random forest, and each is scored only on
clutches it never trained on (leave one clutch out). A clutch is the egg's
batch, or its set date if no batch was entered.

Labels (--target):
  swipe    (default) your swipes from /review: developing vs not developing.
           "Can't tell" swipes are left out.
  outcome  the verified outcome: hatched vs infertile / quitter /
           dead-in-shell. Contaminated eggs are left out. Every run of an egg
           gets that egg's outcome.

The final models are fitted on everything and saved to ~/solasuv/models/
(never inside the repo). Nothing in the database is changed.

    python3 train.py                 # swipe labels
    python3 train.py --target outcome
    python3 train.py --no-day        # don't let the model see the incubation day

Needs: sudo apt install python3-sklearn python3-numpy python3-pil
"""
import argparse, json, os, pickle, sqlite3, sys
from datetime import datetime

import numpy as np
from PIL import Image

DATA_DIR  = os.path.expanduser("~/solasuv")
IMG_DIR   = os.path.join(DATA_DIR, "images")
DB_FILE   = os.path.join(DATA_DIR, "solasuv.db")
MODEL_DIR = os.path.join(DATA_DIR, "models")
THUMB     = (384, 216)   # JPEG draft size: fast decode, plenty for these stats
CROP      = (0.30, 0.20) # trim this fraction from each side (x, y) to keep the egg
LIGHTS    = ("green", "red")
OUTCOME_POS = ("hatched",)
OUTCOME_NEG = ("infertile", "quitter", "dead-in-shell")

PER_LIGHT = ("mean", "std", "p10", "p50", "p90", "dark", "blown", "edge")


def image_stats(path):
    im = Image.open(path)
    im.draft("L", THUMB)
    a = np.asarray(im.convert("L"), dtype=np.float32)
    h, w = a.shape
    cx, cy = int(w * CROP[0]), int(h * CROP[1])
    a = a[cy:h - cy, cx:w - cx]
    p10, p50, p90 = np.percentile(a, (10, 50, 90))
    edge = np.abs(np.diff(a, axis=0)).mean() + np.abs(np.diff(a, axis=1)).mean()
    return [a.mean(), a.std(), p10, p50, p90,
            (a < 40).mean(), (a > 250).mean(), edge]


def run_features(con, run):
    """One feature vector for a run, or None if it lacks green + red shots."""
    by_light = {l: [] for l in LIGHTS}
    for im in con.execute("SELECT light, filename FROM images WHERE run_id=?", (run["run_id"],)):
        if im["light"] in by_light:
            p = os.path.join(IMG_DIR, run["egg_id"], run["run_id"], im["filename"])
            if os.path.exists(p):
                by_light[im["light"]].append(image_stats(p))
    if not all(by_light.values()):
        return None
    feats = []
    for l in LIGHTS:
        s = np.array(by_light[l])
        feats += list(s.mean(axis=0))
        feats.append(s[:, 0].std())          # how much brightness changes as it turns
    g, r = np.array(by_light["green"]), np.array(by_light["red"])
    feats.append(r[:, 0].mean() / max(g[:, 0].mean(), 1.0))  # red / green brightness
    return feats


def feature_names(with_day):
    names = []
    for l in LIGHTS:
        names += [f"{l}_{n}" for n in PER_LIGHT] + [f"{l}_mean_spread"]
    names.append("red_green_ratio")
    if with_day:
        names.append("incubation_day")
    return names


def load_rows(con, target):
    if target == "swipe":
        return con.execute("""
            SELECT r.run_id, r.egg_id, r.incubation_day, e.batch, e.set_date,
                   (SELECT s.label FROM swipe_labels s WHERE s.run_id = r.run_id
                    AND s.undone_at IS NULL ORDER BY s.id DESC LIMIT 1) AS label
            FROM runs r JOIN eggs e ON e.egg_id = r.egg_id""").fetchall(), \
            {"developing": 1, "not_developing": 0}
    return con.execute("""
        SELECT r.run_id, r.egg_id, r.incubation_day, e.batch, e.set_date, o.outcome AS label
        FROM runs r JOIN eggs e ON e.egg_id = r.egg_id
        JOIN outcomes o ON o.egg_id = r.egg_id""").fetchall(), \
        {**{k: 1 for k in OUTCOME_POS}, **{k: 0 for k in OUTCOME_NEG}}


def models():
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.impute import SimpleImputer
    return {
        "logreg": make_pipeline(SimpleImputer(), StandardScaler(),
                                LogisticRegression(max_iter=2000, class_weight="balanced")),
        "forest": make_pipeline(SimpleImputer(),
                                RandomForestClassifier(n_estimators=300, min_samples_leaf=2,
                                                       class_weight="balanced", random_state=0)),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", choices=("swipe", "outcome"), default="swipe")
    ap.add_argument("--no-day", action="store_true", help="leave the incubation day out")
    args = ap.parse_args()
    with_day = not args.no_day

    if not os.path.exists(DB_FILE):
        sys.exit(f"No database at {DB_FILE}")
    con = sqlite3.connect(f"file:{DB_FILE}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows, label_map = load_rows(con, args.target)
    except sqlite3.OperationalError as e:
        sys.exit(f"{e}. Start the app once (or run migrate.py) so the tables exist.")

    X, y, groups, ids = [], [], [], []
    for r in rows:
        if r["label"] not in label_map:
            continue
        f = run_features(con, r)
        if f is None:
            continue
        if with_day:
            f.append(np.nan if r["incubation_day"] is None else r["incubation_day"])
        X.append(f); y.append(label_map[r["label"]])
        groups.append(r["batch"] or r["set_date"] or "unknown"); ids.append(r["run_id"])
    con.close()

    X, y, groups = np.array(X, dtype=float), np.array(y), np.array(groups)
    clutches = sorted(set(groups))
    pos_name = "developing" if args.target == "swipe" else "hatched"
    print(f"{len(y)} labelled runs ({int(y.sum())} {pos_name}, {int(len(y) - y.sum())} not) "
          f"from {len(clutches)} clutch(es): {', '.join(clutches)}")
    if len(y) < 10 or len(set(y)) < 2:
        more = "Swipe some more on /review." if args.target == "swipe" else "Record more outcomes."
        sys.exit(f"Need at least 10 labelled runs with both kinds of label. {more}")
    if len(clutches) < 2:
        sys.exit("Need at least two clutches: every score is on a clutch the model "
                 "never trained on, so one clutch can't be tested fairly yet.")

    from sklearn.metrics import balanced_accuracy_score, confusion_matrix
    from sklearn.base import clone
    report = {"target": args.target, "trained_at": datetime.now().isoformat(timespec="seconds"),
              "features": feature_names(with_day), "n_runs": int(len(y)),
              "clutches": clutches, "held_out": {}}

    for name, make in models().items():
        print(f"\n{name}: leave one clutch out")
        all_true, all_pred = [], []
        for c in clutches:
            test = groups == c
            train = ~test
            if len(set(y[train])) < 2:
                print(f"  {c:>12}: skipped, training clutches have only one kind of label")
                continue
            m = clone(make); m.fit(X[train], y[train])
            pred = m.predict(X[test])
            all_true += list(y[test]); all_pred += list(pred)
            acc = (pred == y[test]).mean()
            base = max(y[train].mean(), 1 - y[train].mean())
            print(f"  {c:>12}: {test.sum():4d} runs  accuracy {acc:5.1%}  "
                  f"(always guessing the common label: {base:5.1%})")
        if not all_true:
            continue
        all_true, all_pred = np.array(all_true), np.array(all_pred)
        bal = balanced_accuracy_score(all_true, all_pred)
        tn, fp, fn, tp = confusion_matrix(all_true, all_pred, labels=[0, 1]).ravel()
        print(f"  overall on unseen clutches: accuracy {(all_true == all_pred).mean():.1%}, "
              f"balanced {bal:.1%}")
        print(f"  not-developing eggs caught: {tn}/{tn + fp}   "
              f"good eggs wrongly flagged: {fn}/{fn + tp}")
        report["held_out"][name] = {"accuracy": float((all_true == all_pred).mean()),
                                    "balanced_accuracy": float(bal),
                                    "confusion": {"tn": int(tn), "fp": int(fp),
                                                  "fn": int(fn), "tp": int(tp)}}

    os.makedirs(MODEL_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for name, m in models().items():
        m.fit(X, y)
        path = os.path.join(MODEL_DIR, f"{args.target}_{name}_{stamp}.pkl")
        with open(path, "wb") as fh:
            pickle.dump({"model": m, "features": report["features"], "target": args.target,
                         "positive": pos_name, "with_day": with_day}, fh)
        print(f"\nsaved {path}")
    with open(os.path.join(MODEL_DIR, f"{args.target}_report_{stamp}.json"), "w") as fh:
        json.dump(report, fh, indent=2)


if __name__ == "__main__":
    main()
