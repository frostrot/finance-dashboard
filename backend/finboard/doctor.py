"""finboard doctor: check that this machine can run finboard, and say how to fix what can't.

    python -m finboard doctor [--json]

Read-only and safe to run at any time, by a person or an LLM helping with setup. It never shows a secret: Keychain
items are checked for presence only (no -w); off macOS the .env secrets file is checked for its permissions and which
names it holds (core/secrets). Exit status 1 when any check FAILs (warnings don't fail).
Each check has a status (ok | warn | fail | skip), a one-line detail and, unless ok, the fix.
"""
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path

from .core import config as core_config, secrets

GMAIL_SERVICE, IDENTITY_SERVICE = secrets.GMAIL, secrets.CAS
SERVICES = ("com.finboard.server", "com.finboard.tick", "com.finboard.watch", "com.finboard.nightly")
PY_DEPS = ("flask", "requests", "openpyxl", "pdfplumber", "casparser", "pydantic")
# config keys that older versions used and that now do harm or nothing
RETIRED_KEYS = {"default_platform": "platforms come from statements now; a default fills in wrong brokers",
                "platforms": "ignored: where a holding is kept comes from its documents (unknown until one says)",
                "importer": "the seed spreadsheet importer was removed"}
MIN_NODE = (20, 19)      # Vite 7
IS_MAC = sys.platform == "darwin"
CODE_ROOT = Path(__file__).resolve().parents[2]     # backend/finboard/doctor.py -> repo


def _check(name, status, detail, fix=""):
    return {"name": name, "status": status, "detail": detail, "fix": "" if status == "ok" else fix}


def _run(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


def check_platform():
    if IS_MAC:
        return _check("platform", "ok", f"macOS {platform.mac_ver()[0]}")
    return _check("platform", "warn", f"{platform.system()}: parsing and analytics work, but services (launchd) "
                  "and SMS need macOS; secrets come from environment variables or a 0600 .env (core/secrets)", "Run on a Mac for the full app.")


def check_python(root):
    v = sys.version_info
    venv = (CODE_ROOT / ".venv").resolve()      # the venv sits with the code, even when FINBOARD_HOME points elsewhere
    in_venv = Path(sys.prefix).resolve() == venv
    if v < (3, 11):
        return _check("python", "fail", f"Python {v.major}.{v.minor} (need 3.11+)",
                      "brew install uv, then scripts/setup.sh (uv fetches a suitable Python).")
    if not in_venv:
        return _check("python", "warn", f"Python {v.major}.{v.minor}, not the project venv ({sys.prefix})",
                      f"Run checks with {venv}/bin/python -m finboard doctor (scripts/setup.sh creates it).")
    return _check("python", "ok", f"Python {v.major}.{v.minor}.{v.micro} in .venv")


def check_python_deps():
    import importlib.util
    missing = [m for m in PY_DEPS if importlib.util.find_spec(m) is None]
    if missing:
        return _check("python packages", "fail", "missing: " + ", ".join(missing),
                      "Re-run scripts/setup.sh (installs backend[dev] into .venv).")
    return _check("python packages", "ok", ", ".join(PY_DEPS))


def check_node():
    node = shutil.which("node")
    if not node:
        return _check("node", "fail", "node not found (needed to build the dashboard UI)",
                      "Install Node 20.19+ (22 recommended): brew install node, or nvm/fnm.")
    code, out = _run([node, "--version"])
    if code != 0:
        first = next((ln for ln in out.splitlines() if ln.strip()), "no output")
        return _check("node", "fail", f"{node} does not start: {first[:160]}",
                      "The Node install is broken (often a missing Homebrew library). Try: brew update && "
                      "brew upgrade && brew reinstall node; or install Node with nvm/fnm.")
    ver = out.strip().lstrip("v")
    try:
        have = tuple(int(x) for x in ver.split(".")[:2])
    except ValueError:
        have = (0, 0)
    if have < MIN_NODE:
        return _check("node", "fail", f"Node {ver} (need 20.19+)", "Upgrade Node: brew upgrade node, or nvm install 22.")
    if not shutil.which("npm"):
        return _check("node", "fail", f"Node {ver}, but npm not found", "Reinstall Node (npm ships with it).")
    return _check("node", "ok", f"Node {ver}")


def check_ui(root):
    index = root / "frontend" / "dist" / "index.html"
    if index.exists():
        return _check("dashboard UI", "ok", "frontend/dist built")
    return _check("dashboard UI", "fail", "frontend/dist/index.html missing (the dashboard shows 'UI not built')",
                  "cd frontend && npm ci && npm run build")


def check_config(root):
    path = root / "config.json"
    if not path.exists():
        return _check("config.json", "fail", "missing", "scripts/setup.sh (copies config.example.json).")
    try:
        raw = json.loads(path.read_text())
    except (ValueError, OSError) as e:
        return _check("config.json", "fail", f"not valid JSON: {e}",
                      "Fix the syntax (a backup is in config.json.bak* if the dashboard wrote it).")
    cfg = core_config.strip_comments(raw)
    notes = []
    for k, why in RETIRED_KEYS.items():
        if cfg.get(k):
            notes.append(f"retired key '{k}' ({why})")
    if not (cfg.get("gmail") or {}).get("user"):
        notes.append("gmail.user is empty")
    if notes:
        return _check("config.json", "warn", "; ".join(notes),
                      "Connect Gmail in the dashboard's setup page (or edit config.json); delete retired keys.")
    return _check("config.json", "ok", "valid")


def _mailboxes(root):
    try:
        cfg = core_config.strip_comments(json.loads((root / "config.json").read_text()))
    except (ValueError, OSError):
        return []
    g = cfg.get("gmail") or {}
    return [u for u in [g.get("user")] + [a.get("user") for a in g.get("accounts") or []] if u]


def secret_has(service, account):
    """Presence only (core/secrets.has: no -w on the Keychain; accepts the pre-1.0 service names)."""
    return secrets.has(service, account)


def check_keychain(root):
    """Secrets: the Keychain on macOS, environment variables / a 0600 .env file elsewhere (core/secrets)."""
    out = []
    where = secrets.where()
    if secrets.backend() == "file":
        problem = secrets.file_problem()
        out.append(_check("secret store", "fail" if problem else "ok", problem or f"environment + {where}",
                          f"chmod 600 {where}" if problem else ""))
        how_mail = f"USER: python -m finboard secret set gmail <address> (writes {where}). Never paste it into chat."
        how_id = "USER: python -m finboard secret set cas pan|name|dob, or the dashboard setup page → Identity."
    else:
        how_mail = "USER: scripts/add-mailbox.sh, or the dashboard setup page. Never paste it into chat."
        how_id = "USER: dashboard setup page → Identity, or README step 3 (security add-generic-password ...)."
    boxes = _mailboxes(root)
    if not boxes:
        out.append(_check("gmail password", "warn", "no mailbox configured",
                          "Dashboard setup page → Connect Gmail, or scripts/add-mailbox.sh (USER: needs an app password)."))
    for b in boxes:
        masked = b[:2] + "…@" + b.split("@")[-1] if "@" in b else "mailbox"
        if secret_has(GMAIL_SERVICE, b):
            out.append(_check("gmail password", "ok", f"{masked} stored"))
        else:
            out.append(_check("gmail password", "fail", f"{masked}: no app password in {where}", how_mail))
    missing = [a for a in ("pan", "name", "dob") if not secret_has(IDENTITY_SERVICE, a)]
    if missing:
        out.append(_check("statement identity", "warn", "not stored: " + ", ".join(missing) +
                          " (protected statements can't be opened)", how_id))
    else:
        out.append(_check("statement identity", "ok", "PAN, name and date of birth stored"))
    return out


def check_sms():
    if not IS_MAC:
        return _check("sms access", "skip", "macOS only")
    chat = Path.home() / "Library" / "Messages" / "chat.db"
    try:
        c = sqlite3.connect(f"file:{chat}?mode=ro", uri=True, timeout=2)
        c.execute("SELECT 1 FROM message LIMIT 1").fetchall()
        c.close()
        return _check("sms access", "ok", "Messages database readable by this Python")
    except sqlite3.Error:
        return _check("sms access", "warn", "this Python can't read ~/Library/Messages/chat.db (SMS is optional)",
                      f"USER: System Settings → Privacy & Security → Full Disk Access → + → {os.path.realpath(sys.executable)}"
                      " (a terminal without Full Disk Access also reports this; the dashboard's setup page checks the"
                      " service itself).")


def check_database():
    from .store import pipeline, schema
    path = pipeline.db_path()
    if not path.exists():
        return _check("database", "warn", f"{path} not created yet",
                      "It is created by the first sync: scripts/install-services.sh, or python -m finboard tick.")
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        ver = con.execute("PRAGMA user_version").fetchone()[0]
        con.close()
    except sqlite3.Error as e:
        return _check("database", "fail", f"{path}: {e}", "Restore from data/backups/ or rebuild: python -m finboard rebuild")
    want = getattr(schema, "VERSION", None)
    if want is not None and ver != want:
        return _check("database", "warn", f"schema {ver}, code expects {want}",
                      "The next sync upgrades it; back up data/finboard.db first.")
    return _check("database", "ok", f"{path.name}, schema {ver}")


def check_services():
    if not IS_MAC:
        return _check("services", "skip", "macOS only")
    code, out = _run(["launchctl", "list"])
    if code != 0:
        return _check("services", "warn", "launchctl list failed", "")
    missing = [s for s in SERVICES if s not in out]
    if missing:
        return _check("services", "warn", "not loaded: " + ", ".join(missing), "scripts/install-services.sh")
    return _check("services", "ok", "server, tick, watch and nightly loaded")


def check_server():
    port = int(os.environ.get("FIN_PORT", 8765))
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            body = json.loads(r.read().decode() or "{}")
        if body.get("ok"):
            return _check("server", "ok", f"http://127.0.0.1:{port} healthy")
        return _check("server", "fail", f"{url} answered {body}", "Check logs/server.log; then scripts/install-services.sh")
    except Exception as e:  # noqa: BLE001 - any failure means "not reachable"
        return _check("server", "warn", f"not reachable on port {port} ({type(e).__name__})",
                      "scripts/install-services.sh (or run it in the foreground: .venv/bin/python -m finboard.api.server)")


def run(root=None):
    root = Path(root or core_config.ROOT)
    checks = [check_platform(), check_python(root), check_python_deps(), check_node(), check_ui(root),
              check_config(root), *check_keychain(root), check_sms(), check_database(), check_services(),
              check_server()]
    return {"ok": not any(c["status"] == "fail" for c in checks), "root": str(root), "checks": checks}


MARK = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL", "skip": "skip"}


def render(result):
    lines = [f"finboard doctor ({result['root']})"]
    for c in result["checks"]:
        lines.append(f"  {MARK[c['status']]}  {c['name']:<20} {c['detail']}")
        if c["fix"]:
            lines.append(f"        {'':<20} fix: {c['fix']}")
    fails = sum(c["status"] == "fail" for c in result["checks"])
    warns = sum(c["status"] == "warn" for c in result["checks"])
    lines.append("READY" if not fails and not warns else f"{fails} failing, {warns} warning")
    return "\n".join(lines)


def main(args=()):
    result = run()
    print(json.dumps(result, indent=1) if "--json" in args else render(result))
    return 0 if result["ok"] else 1
