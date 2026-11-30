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
