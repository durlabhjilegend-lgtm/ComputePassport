import os

from compute_passport import ROOT


def setting(name):
    """Read process overrides or a fresh local .env without logging its contents."""
    if name in os.environ:
        return os.environ[name].strip()
    path = ROOT / ".env"
    if not path.is_file():
        return ""
    from dotenv import dotenv_values

    return (dotenv_values(path, interpolate=False).get(name) or "").strip()
