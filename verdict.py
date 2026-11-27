"""Model hook: turn one capture run into a verdict for the UI.

There is no trained model yet, so predict() returns None and the app falls
back to the human call. When a model exists, load it here (once, at import)
and return a dict like:

    {
        "status": "developing" | "clear" | "dead",   # same words as human calls
        "confidence": 0.87,                           # 0.0 - 1.0
        "day_estimate": 9,                            # optional, int or None
        "model": "logreg-2026-12",                    # short name shown in the UI
    }

Keep it fast (it runs on page loads, once per run, results are cached by
run_id in app.py) and keep model files out of git.
"""

STATUSES = ("developing", "clear", "dead")


def predict(run, images, run_dir):
    """run: dict row from `runs`. images: list of dict rows from `images`
    (light is green / red / mixed, angle 0..N). run_dir: folder with the JPEGs.
    Return a verdict dict as above, or None when there is no model."""
    return None


def available():
    """True once a real model is wired in. Drives the 'no model yet' copy."""
    return False
