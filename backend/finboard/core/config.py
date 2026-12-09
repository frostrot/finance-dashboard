"""Paths and the user's local config. Everything personal lives in <repo>/config.json, <repo>/data and macOS Keychain."""
import json
import os
from pathlib import Path

# repo root: backend/finboard/core/config.py -> parents[3]; override with FINBOARD_HOME. FINBOARD_CONFIG names another
# config file (the demo profile, `python -m finboard demo`) without moving the data folder or the UI build.
ROOT = Path(os.environ.get("FINBOARD_HOME", Path(__file__).resolve().parents[3]))
CONFIG = Path(os.environ.get("FINBOARD_CONFIG") or ROOT / "config.json")
DATA = ROOT / "data"


def load_config():
    if not CONFIG.exists():
        raise SystemExit(f"{CONFIG} not found. Run scripts/setup.sh (it copies config.example.json).")
    return strip_comments(json.loads(CONFIG.read_text()))


def strip_comments(v):
    """Drop every key starting with '_' (documentation such as "_comment"), at any depth, so code never reads a
    comment as data (e.g. as an asset class in target_allocation)."""
    if isinstance(v, dict):
        return {k: strip_comments(x) for k, x in v.items() if not (isinstance(k, str) and k.startswith("_"))}
    if isinstance(v, list):
        return [strip_comments(x) for x in v if not (isinstance(x, dict) and set(x) <= {k for k in x if str(k).startswith("_")})]
    return v


def institution_tz():
    """Time zone every captured timestamp is stored in (config "timezone"; Indian institutions' clock by default),
    so dates and month boundaries don't move when the Mac travels."""
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(load_config().get("timezone") or "Asia/Kolkata")
    except (SystemExit, Exception):
        return ZoneInfo("Asia/Kolkata")
