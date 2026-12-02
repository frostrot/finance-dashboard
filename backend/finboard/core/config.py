"""Paths and the user's local config. Everything personal lives in <repo>/config.json, <repo>/data and macOS Keychain."""
import json
import os
from pathlib import Path

# repo root: backend/finboard/core/config.py -> parents[3]; override with FINBOARD_HOME
ROOT = Path(os.environ.get("FINBOARD_HOME", Path(__file__).resolve().parents[3]))
CONFIG = ROOT / "config.json"
DATA = ROOT / "data"


def load_config():
    if not CONFIG.exists():
        raise SystemExit(f"{CONFIG} not found. Run scripts/setup.sh (it copies config.example.json).")
    return json.loads(CONFIG.read_text())


def institution_tz():
    """Time zone every captured timestamp is stored in (config "timezone"; Indian institutions' clock by default),
    so dates and month boundaries don't move when the Mac travels."""
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(load_config().get("timezone") or "Asia/Kolkata")
    except (SystemExit, Exception):
        return ZoneInfo("Asia/Kolkata")
