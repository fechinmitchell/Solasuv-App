#!/usr/bin/env python3
"""Small pretrained CNN on the green/red candling images, scored next to train.py.

Each angle of a run becomes one colour picture: red channel = the red (660 nm)
shot, green channel = the green (530 nm) shot, blue = their average. It is
cropped to the egg (same crop as train.py) and fed to MobileNetV3-Small,
pretrained on ImageNet.

Two ways to use the network (--mode):
  embed     (default) the network is frozen and only describes each picture
            as 576 numbers; a logistic regression is trained on those,
            averaged over the angles. Fast, and the safer choice while there
            are only a few hundred eggs.
  finetune  the last blocks of the network are retrained on your eggs. Needs
            more eggs and takes much longer on the Pi (tens of minutes per
            clutch).

Every score is on clutches the model never trained on (leave one clutch out,
clutch = batch, else set date), and the logistic regression and random forest
from train.py are scored on exactly the same runs and folds, so the numbers sit
side by side.

It refuses to run with too little data (see MIN_* below). --force runs it
anyway for a dry run, prints the scores with a warning, and saves no model.
A saved model is marked "deployable" in its report only if every gate passes,
and even then nothing is switched on: verdict.py is wired by hand, after
Fechín has read the report.

    python3 train_cnn.py --check            # is torch installed, how fast is the Pi
    python3 train_cnn.py                    # swipe labels, frozen network
    python3 train_cnn.py --target outcome
    python3 train_cnn.py --mode finetune
    python3 train_cnn.py --force            # dry run on too little data, saves nothing

Needs torch + torchvision on top of train.py's packages. On the Pi:
    python3 -m venv --system-site-packages ~/solasuv-ml
    ~/solasuv-ml/bin/pip install torch torchvision
    ~/solasuv-ml/bin/python train_cnn.py --check
The first run downloads the pretrained weights (about 10 MB) to ~/.cache/torch.
"""
import argparse, json, os, pickle, sqlite3, sys, time
from collections import defaultdict
from datetime import datetime

import numpy as np
from PIL import Image

import train as base   # same paths, labels, crop and baseline features

# Data gates. Below MIN_* the script stops (unless --force, which saves nothing).
MIN_EGGS          = 300   # distinct labelled eggs
MIN_CLUTCHES      = 3     # so each held-out score is on a real unseen clutch
MIN_EGGS_PER_SIDE = 30    # eggs with each kind of label
# Deploy gate on held-out clutches: at most this share of good eggs may be
# wrongly put on the take-out list, at the cut-off the report picks.
MAX_GOOD_FLAGGED  = 0.02

SIZE    = 224
ARCH    = "mobilenet_v3_small"
MEAN    = np.array([0.485, 0.456, 0.406], dtype=np.float32)[:, None, None]
STD     = np.array([0.229, 0.224, 0.225], dtype=np.float32)[:, None, None]


# ---------- images ----------

def load_gray(path):
    im = Image.open(path)
    im.draft("L", base.THUMB)
    im = im.convert("L")
    w, h = im.size
    cx, cy = int(w * base.CROP[0]), int(h * base.CROP[1])
    return np.asarray(im.crop((cx, cy, w - cx, h - cy)).resize((SIZE, SIZE), Image.BILINEAR))


def angle_pictures(con, run):
    """List of uint8 (3, SIZE, SIZE) arrays, one per angle that has both shots."""
    by_angle = defaultdict(dict)
    for im in con.execute("SELECT angle, light, filename FROM images WHERE run_id=?",
                          (run["run_id"],)):
        if im["light"] in base.LIGHTS:
            p = os.path.join(base.IMG_DIR, run["egg_id"], run["run_id"], im["filename"])
            if os.path.exists(p):
                by_angle[im["angle"]][im["light"]] = p
    pics = []
    for angle in sorted(by_angle):
        shots = by_angle[angle]
        if "green" in shots and "red" in shots:
            pics.append(pair_picture(shots["green"], shots["red"]))
    return pics


def pair_picture(green_path, red_path):
    g, r = load_gray(green_path), load_gray(red_path)
    b = ((g.astype(np.uint16) + r) // 2).astype(np.uint8)
    return np.stack([r, g, b])


def to_tensor(pics):
    import torch
    x = np.stack(pics).astype(np.float32) / 255.0
    return torch.from_numpy((x - MEAN) / STD)


# ---------- network ----------

def backbone(pretrained=True):
    import torch, torchvision
    torch.set_num_threads(os.cpu_count() or 4)
    torch.manual_seed(0)   # only matters for the random-weights test mode
    weights = torchvision.models.MobileNet_V3_Small_Weights.DEFAULT if pretrained else None
    net = torchvision.models.mobilenet_v3_small(weights=weights)
    net.classifier = torch.nn.Identity()   # 576 numbers per picture
    return net.eval()


def embed(net, pics, batch=16):
    import torch
    out = []
    with torch.no_grad():
        for i in range(0, len(pics), batch):
            out.append(net(to_tensor(pics[i:i + batch])).numpy())
    return np.concatenate(out)


def head():
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    return make_pipeline(StandardScaler(),
                         LogisticRegression(C=0.05, max_iter=5000, class_weight="balanced"))


class FineTuner:
    """MobileNetV3-Small with its last blocks retrained. Predicts per angle,
    a run's score is the mean over its angles."""
    TRAIN_BLOCKS = 3
    EPOCHS = 8

    def __init__(self, pretrained=True, seed=0):
        self.pretrained, self.seed = pretrained, seed

    def fit(self, runs_pics, y):
        import torch
        torch.manual_seed(self.seed)
        net = backbone(self.pretrained)
        net.classifier = torch.nn.Sequential(torch.nn.Dropout(0.3), torch.nn.Linear(576, 1))
        for p in net.features[:-self.TRAIN_BLOCKS].parameters():
            p.requires_grad = False
        X = [p for pics in runs_pics for p in pics]
        Y = np.array([lab for pics, lab in zip(runs_pics, y) for _ in pics], dtype=np.float32)
        pos = max(Y.mean(), 1e-3)
        loss_fn = torch.nn.BCEWithLogitsLoss(pos_weight=torch.tensor((1 - pos) / pos))
        opt = torch.optim.AdamW([p for p in net.parameters() if p.requires_grad],
                                lr=3e-4, weight_decay=1e-3)
        rng = np.random.default_rng(self.seed)
        for _ in range(self.EPOCHS):
            net.train()
            for p in net.features[:-self.TRAIN_BLOCKS].modules():
                if isinstance(p, torch.nn.BatchNorm2d):
                    p.eval()   # keep the frozen part's statistics
            order = rng.permutation(len(X))
            for i in range(0, len(order), 16):
                idx = order[i:i + 16]
                xb = to_tensor([augment(X[j], rng) for j in idx])
                loss = loss_fn(net(xb).squeeze(1), torch.from_numpy(Y[idx]))
                opt.zero_grad(); loss.backward(); opt.step()
        self.net = net.eval()
        return self

    def prob_runs(self, runs_pics):
        import torch
        out = []
        with torch.no_grad():
            for pics in runs_pics:
                out.append(torch.sigmoid(self.net(to_tensor(pics))).mean().item())
        return np.array(out)


def augment(pic, rng):
    """Flips, a quarter turn, and small brightness changes. The egg's position
    and the LED brightness drift a little between runs; this teaches the
    network not to care."""
    p = pic
    if rng.random() < 0.5:
        p = p[:, :, ::-1]
    if rng.random() < 0.5:
        p = p[:, ::-1, :]
    if rng.random() < 0.5:
        p = np.rot90(p, axes=(1, 2))
    gain = rng.uniform(0.85, 1.15)
    return np.clip(p.astype(np.float32) * gain, 0, 255).astype(np.uint8)


# ---------- scoring ----------

def score(y, prob_good):
    """Numbers that matter for a take-out list. y: 1 = good (developing /
    hatched). A run is flagged for take-out when prob_good is low."""
    from sklearn.metrics import balanced_accuracy_score, roc_auc_score
    y, prob_good = np.asarray(y), np.asarray(prob_good)
    pred = (prob_good >= 0.5).astype(int)
    good, bad = prob_good[y == 1], prob_good[y == 0]
    # Strict cut-off: flag only below the point where MAX_GOOD_FLAGGED of good
    # eggs sit. Picked on these same held-out scores, so slightly optimistic.
    k = int(np.floor(MAX_GOOD_FLAGGED * len(good)))
    cut = float(np.sort(good)[k]) if len(good) else 0.0
    return {
        "accuracy": float((pred == y).mean()),
        "balanced_accuracy": float(balanced_accuracy_score(y, pred)),
        "auc": float(roc_auc_score(y, prob_good)) if len(set(y)) == 2 else None,
        "bad_caught_at_0.5": f"{int((bad < 0.5).sum())}/{len(bad)}",
        "good_flagged_at_0.5": f"{int((good < 0.5).sum())}/{len(good)}",
        "strict_cutoff": cut,
        "bad_caught_at_strict": float((bad < cut).mean()) if len(bad) else None,
        "good_flagged_at_strict": float((good < cut).mean()) if len(good) else None,
    }


def leave_one_clutch_out(groups, y, fit_predict):
    """fit_predict(train_mask, test_mask) -> prob_good for the test runs.
    Returns out-of-fold probabilities (nan where a fold was skipped)."""
    prob = np.full(len(y), np.nan)
    for c in sorted(set(groups)):
        test = groups == c
        train = ~test
        if len(set(y[train])) < 2:
            print(f"    {c}: skipped, training clutches have only one kind of label")
            continue
        prob[test] = fit_predict(train, test)
    return prob


def print_row(name, s):
    auc = "  n/a" if s["auc"] is None else f"{s['auc']:.2f}"
    strict = ("n/a" if s["bad_caught_at_strict"] is None
              else f"{s['bad_caught_at_strict']:.0%} bad caught, "
                   f"{s['good_flagged_at_strict']:.0%} good flagged")
    print(f"  {name:<14} balanced {s['balanced_accuracy']:5.1%}  AUC {auc}  "
          f"bad caught {s['bad_caught_at_0.5']:>7}  good flagged {s['good_flagged_at_0.5']:>7}"
          f"  | strict cut-off: {strict}")


# ---------- checks ----------

def check(pretrained):
    try:
        import torch, torchvision
    except ImportError:
        sys.exit("torch is not installed. See the top of this file for the Pi install.")
    print(f"torch {torch.__version__}, torchvision {torchvision.__version__}, "
          f"{os.cpu_count()} CPU threads")
    t = time.time()
    net = backbone(pretrained)
    print(f"loaded {ARCH} ({'pretrained' if pretrained else 'random weights'}) "
          f"in {time.time() - t:.1f}s")
    pics = [np.random.randint(0, 255, (3, SIZE, SIZE), dtype=np.uint8) for _ in range(8)]
    embed(net, pics)   # warm up
    t = time.time()
    embed(net, pics)
    print(f"one 8-angle run: {1000 * (time.time() - t):.0f} ms on this machine")


def predict_run(bundle, pics, incubation_day=None):
    """For verdict.py later: probability that this run's egg is good, from a
    saved embed-mode bundle (see main) and angle_pictures() for the run.
    Not called by the app yet."""
    net = bundle.get("_net") or backbone(pretrained=True)
    bundle["_net"] = net
    day = bundle["day_fill"] if incubation_day is None else incubation_day
    x = np.append(embed(net, pics).mean(0), day)[None, :]
    return float(bundle["head"].predict_proba(x)[0, 1])


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", choices=("swipe", "outcome"), default="swipe")
    ap.add_argument("--mode", choices=("embed", "finetune"), default="embed")
    ap.add_argument("--force", action="store_true",
                    help="run below the data gates as a dry run; saves no model")
    ap.add_argument("--check", action="store_true", help="test the torch install and speed")
    ap.add_argument("--no-pretrained", action="store_true", help=argparse.SUPPRESS)  # offline tests
    args = ap.parse_args()
    pretrained = not args.no_pretrained

    if args.check:
        return check(pretrained)
    try:
        import torch  # noqa: F401
    except ImportError:
        sys.exit("torch is not installed. Run with --check for the install steps.")

    if not os.path.exists(base.DB_FILE):
        sys.exit(f"No database at {base.DB_FILE}")
    con = sqlite3.connect(f"file:{base.DB_FILE}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows, label_map = base.load_rows(con, args.target)
    except sqlite3.OperationalError as e:
        sys.exit(f"{e}. Start the app once (or run migrate.py) so the tables exist.")

    keep = []
    for r in rows:
        if r["label"] in label_map:
            keep.append(r)
    print(f"Reading images for {len(keep)} labelled runs ...")
    runs_pics, feats, y, groups, eggs = [], [], [], [], []
    for r in keep:
        pics = angle_pictures(con, r)
        f = base.run_features(con, r)
        if not pics or f is None:
            continue
        f.append(np.nan if r["incubation_day"] is None else r["incubation_day"])
        runs_pics.append(pics); feats.append(f)
        y.append(label_map[r["label"]])
        groups.append(r["batch"] or r["set_date"] or "unknown"); eggs.append(r["egg_id"])
    con.close()

    y, groups, eggs = np.array(y), np.array(groups), np.array(eggs)
    X_base = np.array(feats, dtype=float)
    clutches = sorted(set(groups))
    egg_label = {e: l for e, l in zip(eggs, y)}   # per-egg count (last run's label)
    n_eggs, n_good = len(egg_label), sum(egg_label.values())
    pos_name = "developing" if args.target == "swipe" else "hatched"
    print(f"{len(y)} runs from {n_eggs} eggs ({n_good} {pos_name}, {n_eggs - n_good} not) "
          f"in {len(clutches)} clutch(es)")

    if len(y) < 10 or len(set(y)) < 2 or len(clutches) < 2:
        sys.exit("Not enough to test at all: need 10+ labelled runs, both kinds of label "
                 "and at least two clutches.")
    short = []
    if n_eggs < MIN_EGGS:
        short.append(f"{MIN_EGGS - n_eggs} more labelled eggs (have {n_eggs}, need {MIN_EGGS})")
    if len(clutches) < MIN_CLUTCHES:
        short.append(f"{MIN_CLUTCHES - len(clutches)} more clutch(es)")
    if min(n_good, n_eggs - n_good) < MIN_EGGS_PER_SIDE:
        short.append(f"at least {MIN_EGGS_PER_SIDE} eggs of each kind "
                     f"(have {n_good} {pos_name}, {n_eggs - n_good} not)")
    if short and not args.force:
        sys.exit("Too little data for a fair neural-net score. Still need: "
                 + "; ".join(short) + ".\nUse train.py for now, or --force for a dry run "
                 "(scores will be unreliable and no model is saved).")
    if short:
        print("DRY RUN (--force): " + "; ".join(short) + ". Scores below are NOT reliable.")

    from sklearn.base import clone
    from sklearn.impute import SimpleImputer
    results = {}

    print("\nBaselines (train.py features), leave one clutch out")
    for name, make in base.models().items():
        def fp(train, test, make=make):
            m = clone(make).fit(X_base[train], y[train])
            return m.predict_proba(X_base[test])[:, 1]
        results[name] = leave_one_clutch_out(groups, y, fp)

    print(f"\nCNN ({ARCH}, {args.mode}), leave one clutch out")
    t0 = time.time()
    if args.mode == "embed":
        net = backbone(pretrained)
        E = np.array([embed(net, pics).mean(0) for pics in runs_pics])
        imp = SimpleImputer().fit(X_base[:, -1:])
        E = np.hstack([E, imp.transform(X_base[:, -1:])])

        def fp(train, test):
            return clone(head()).fit(E[train], y[train]).predict_proba(E[test])[:, 1]
    else:
        def fp(train, test):
            ft = FineTuner(pretrained).fit([runs_pics[i] for i in np.where(train)[0]], y[train])
            return ft.prob_runs([runs_pics[i] for i in np.where(test)[0]])
    results["cnn_" + args.mode] = leave_one_clutch_out(groups, y, fp)
    print(f"    took {time.time() - t0:.0f}s")

    print("\nHeld-out scores (only clutches each model never saw)")
    report = {"target": args.target, "mode": args.mode, "arch": ARCH,
              "trained_at": datetime.now().isoformat(timespec="seconds"),
              "n_runs": int(len(y)), "n_eggs": n_eggs, "clutches": clutches,
              "dry_run": bool(short), "missing_data": short, "held_out": {}}
    for name, prob in results.items():
        ok = ~np.isnan(prob)
        if ok.sum() == 0 or len(set(y[ok])) < 2:
            continue
        s = score(y[ok], prob[ok])
        report["held_out"][name] = s
        print_row(name, s)

    cnn = report["held_out"].get("cnn_" + args.mode)
    best_base = max((report["held_out"][k]["balanced_accuracy"]
                     for k in ("logreg", "forest") if k in report["held_out"]), default=0)
    gates = {
        "enough_data": not short,
        "beats_baseline": bool(cnn and cnn["balanced_accuracy"] > best_base),
        "few_good_eggs_flagged": bool(cnn and cnn["good_flagged_at_strict"] is not None
                                      and cnn["good_flagged_at_strict"] <= MAX_GOOD_FLAGGED),
    }
    report["gates"] = gates
    report["deployable"] = all(gates.values())
    print("\nGates: " + ", ".join(f"{k} {'yes' if v else 'NO'}" for k, v in gates.items()))
    print("Deployable: " + ("yes, pending Fechín's sign-off; verdict.py is not changed"
                            if report["deployable"] else "no"))

    if short:
        print("\nDry run: no model or report saved.")
        return
    os.makedirs(base.MODEL_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = os.path.join(base.MODEL_DIR, f"cnn_{args.mode}_{args.target}_{stamp}")
    if args.mode == "embed":
        with open(stem + ".pkl", "wb") as fh:
            pickle.dump({"head": clone(head()).fit(E, y), "arch": ARCH, "size": SIZE,
                         "day_fill": float(imp.statistics_[0]),
                         "target": args.target, "positive": pos_name,
                         "deployable": report["deployable"]}, fh)
    else:
        import torch
        torch.save(FineTuner(pretrained).fit(runs_pics, y).net.state_dict(), stem + ".pt")
    with open(stem + "_report.json", "w") as fh:
        json.dump(report, fh, indent=2)
    print(f"\nsaved {stem}.* and {stem}_report.json")


if __name__ == "__main__":
    main()
