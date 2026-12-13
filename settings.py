"""Rig settings kept with the data, never in git: lens position, PIN, session key.

Stored as JSON in ~/solasuv/settings.json (readable only by the solasuv user).
Missing file = defaults: no saved focus, no PIN.
"""
import json, os, secrets, tempfile

FILE = os.path.expanduser("~/solasuv/settings.json")


def load():
    try:
        with open(FILE) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save(**changes):
    """Merge changes in and write atomically. A value of None removes the key."""
    s = load()
    for k, v in changes.items():
        if v is None:
            s.pop(k, None)
        else:
            s[k] = v
    os.makedirs(os.path.dirname(FILE), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(FILE), prefix=".settings.")
    with os.fdopen(fd, "w") as fh:
        json.dump(s, fh, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, FILE)
    return s


def secret_key():
    """Flask session key, made once so phones stay unlocked across restarts."""
    key = load().get("secret_key")
    if not key:
        key = secrets.token_hex(32)
        save(secret_key=key)
    return key
