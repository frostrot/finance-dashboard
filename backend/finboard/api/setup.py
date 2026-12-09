"""First-run setup from the browser (no CLI, no LLM): status of every step and the writes that complete them.

Endpoints (server.py; writes need the JSON + same-Origin guard):
  GET  /api/setup                 SetupState: steps, Gmail, identity (presence only), SMS access, profile, statements,
                                  first sync progress
  POST /api/setup/gmail           {address, app_password, investor?, organize?}: IMAP login test (rate-limited), then Keychain +
                                  config; investor = whose investments arrive in an extra mailbox (blank = yours)
  POST /api/setup/identity        {pan?, name?, dob?, pran?}: validated, stored in the Keychain
  POST /api/setup/sms/check       live re-check of the server process's access to the Messages database
  POST /api/setup/profile         {self_names?, employer?, family_accounts?, fire_monthly_income?}: config rules
  POST /api/setup/statements      {key, requested}: remember that a statement was requested
  POST /api/setup/sync            start the first sync in the background (it takes the job lock itself)

Secrets: stored with `security -i`, the command written to its stdin, so they never appear in argv (ps), logs or
responses. Presence is checked without -w (the secret is never read back). config.json writes are atomic with a
backup (api/rules.write_config).
"""
import datetime as dt
import imaplib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

from ..core import config as core_config
from .rules import write_config

SECURITY = "/usr/bin/security"
GMAIL_SERVICE, IDENTITY_SERVICE = "finboard-gmail", "finboard-cas"
CHAT_DB = Path.home() / "Library" / "Messages" / "chat.db"
LOGIN_TESTS, LOGIN_WINDOW_S = 5, 600


class SetupError(ValueError):
    pass


class RateLimited(SetupError):
    pass


# ---------------------------------------------------------------- Keychain (replaceable in tests)
def _q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def keychain_has(service, account):
    """Presence only: no -w, so the secret is never read. Also accepts the pre-1.0 service names (finance-dashboard-*),
    which the readers still fall back to (sources/gmail.secret), so an older install isn't told to re-enter them."""
    for svc in (service, service.replace("finboard-", "finance-dashboard-", 1)):
        r = subprocess.run([SECURITY, "find-generic-password", "-s", svc, "-a", account],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            return True
    return False


def keychain_store(service, account, secret):
    """Store via `security -i` with the command on stdin: the secret is never an argument of any process."""
    if any(c in str(secret) for c in "\r\n\0") or any(c in str(account) for c in "\r\n\0"):
        raise SetupError("invalid characters")
    cmd = f"add-generic-password -U -s {_q(service)} -a {_q(account)} -T {SECURITY} -w {_q(secret)}\n"
    r = subprocess.run([SECURITY, "-i"], input=cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
                       timeout=20)
    if r.returncode != 0:
        raise SetupError("the Keychain refused the item (is the login keychain unlocked?)")


def imap_login(address, password):
    """-> (ok, error message without the secret)."""
    try:
        m = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=20)
        try:
            m.login(address, password)
        finally:
            try:
                m.logout()
            except Exception:
                pass
        return True, None
    except imaplib.IMAP4.error:
        return False, "Gmail rejected the address or app password (create one at myaccount.google.com/apppasswords)"
    except (OSError, socket.timeout):
        return False, "Could not reach Gmail (network?)"


def launch_sync(db_path):
    """Start the first sync as a background job (it holds the job lock itself). -> pid"""
    env = {**os.environ, "FINBOARD_DB": str(db_path)}
    p = subprocess.Popen([sys.executable, "-m", "finboard", "tick"], env=env, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
    return p.pid


_attempts = deque()
_attempts_lock = threading.Lock()


def _rate_limit(now=None):
    now = now or time.monotonic()
    with _attempts_lock:
        while _attempts and now - _attempts[0] > LOGIN_WINDOW_S:
            _attempts.popleft()
        if len(_attempts) >= LOGIN_TESTS:
            raise RateLimited(f"too many login attempts; try again in {int(LOGIN_WINDOW_S - (now - _attempts[0])) + 1} s")
        _attempts.append(now)


# ---------------------------------------------------------------- state helpers
def _cfg():
    return json.loads(core_config.CONFIG.read_text()) if core_config.CONFIG.exists() else {}


def _state(con, k, default=None):
    r = con.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    if not r:
        return default
    try:
        return json.loads(r[0])
    except (TypeError, ValueError):
        return r[0]


def _set_state(con, k, v):
    con.execute("INSERT INTO state(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (k, json.dumps(v)))
    con.commit()


STATEMENTS = [
    {"key": "cas_mf", "label": "Mutual fund statement (CAMS + KFintech CAS)",
     "why": "Makes every mutual fund unit exact, whichever app you bought through",
     "link": "https://www.camsonline.com/Investors/Statements/Consolidated-Account-Statement",
     "fields": [("Statement type", "Detailed (includes transaction listing)"), ("Period", "Specific: 01-01-1990 to today"),
                ("Folio listing", "Transacted and non-transacted (with zero-balance folios)"), ("Email", "{gmail}"),
                ("Password", "your PAN in capitals")], "kinds": {"cas_mf", "rta_statement"}},
    {"key": "cas_demat", "label": "Depository statement (NSDL / CDSL CAS)",
     "why": "Stocks, ETFs, bonds and demat funds across all your demat accounts",
     "link": "https://www.cdslindia.com/CAS/LoginCAS.aspx",
     "fields": [("Frequency", "Monthly (default for the email your broker registered)"), ("Email", "{gmail}")],
     "kinds": {"cas_demat"}},
    {"key": "bank_statement", "label": "Bank e-statements",
     "why": "Fills the transactions alerts miss and anchors your balances",
     "link": "", "fields": [("Where", "your bank's net banking: e-statements / statement subscription"),
                            ("Frequency", "Monthly, by email"), ("Email", "{gmail}")], "kinds": {"bank_statement"}},
    {"key": "card_statement", "label": "Credit card statements",
     "why": "Billed amounts, due dates and limits", "link": "",
     "fields": [("Where", "usually on by default; check the card's app"), ("Email", "{gmail}")], "kinds": {"card_statement"}},
]


def _documents(con):
    try:
        return {r[0] for r in con.execute("SELECT DISTINCT kind FROM v_documents")}
    except sqlite3.Error:
        return set()


def sms_state(con=None):
    """The SERVER process's own access to the Messages database (what the sync job will have, as the same Python)."""
    fda = False
    try:
        c = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True, timeout=2)
        c.execute("SELECT 1 FROM message LIMIT 1").fetchall()
        c.close()
        fda = True
    except sqlite3.Error:
        fda = False
    seen = False
    if con is not None:
        try:
            seen = bool(con.execute("SELECT 1 FROM v_sender_coverage WHERE channel='sms' AND messages > 0 LIMIT 1").fetchone())
        except sqlite3.Error:
            seen = False
    return {"forwarding_seen": seen, "full_disk_access": fda, "python_path": os.path.realpath(sys.executable),
            "last_checked": dt.datetime.now().isoformat(timespec="seconds")}


def _unpattern(p):
    return re.sub(r"\\(.)", r"\1", p.lstrip("^").rstrip("$"))


def profile_state(cfg):
    rules = cfg.get("category_rules") or []
    employer = next((_unpattern(r["pattern"]) for r in rules if r.get("category") == "Salary" and r.get("kind") == "income"), None)
    owners = ((cfg.get("accounts") or {}).get("owners") or {})
    fire = (((cfg.get("analytics") or {}).get("goals") or {}).get("fire") or {}).get("monthly_passive_income")
    return {"self_names": [_unpattern(p) for p in cfg.get("self_patterns") or [] if "YOUR NAME" not in p],
            "employer": employer, "family_accounts": sorted(k for k, v in owners.items() if v == "family" and not k.startswith("_")),
            "fire_monthly_income": fire}


def sync_state(con):
    s = _state(con, "setup_sync") or {"state": "idle"}
    out = {"state": s.get("state", "idle"), "phase": s.get("phase"), "progress": s.get("progress", 0.0),
           "messages": 0, "transactions": 0, "started_at": s.get("started_at"), "error": s.get("error")}
    try:
        out["messages"] = con.execute("SELECT COALESCE(SUM(messages), 0) FROM v_sender_coverage").fetchone()[0]
        out["transactions"] = con.execute("SELECT COUNT(*) FROM v_ledger").fetchone()[0]
    except sqlite3.Error:
        pass
    if out["state"] == "running" and out["started_at"]:
        jobs = ("live", "mail", "sms", "organize", "inbox", "resolve", "snapshot")
        done, failed = [], []
        for r in con.execute("SELECT job, finished, ok FROM runs WHERE finished >= ? ORDER BY id", (out["started_at"],)):
            if r[0] in jobs:
                (done if r[2] else failed).append(r[0])
        out["progress"] = round(len(set(done)) / len(jobs), 2)
        out["phase"] = done[-1] if done else "starting"
        if "snapshot" in done or "resolve" in done and "snapshot" in failed:
            out["state"], out["progress"] = "done", 1.0
        elif failed and not _alive(s.get("pid")):
            out["state"], out["error"] = "error", f"{failed[-1]} failed; see the Health page"
        elif not _alive(s.get("pid")) and not done:
            out["state"], out["error"] = "error", "the sync stopped before any job finished"
    return out


def _alive(pid):
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def setup_state(con):
    cfg = _cfg()
    g = cfg.get("gmail") or {}
    addresses = [a for a in [g.get("user")] + [x.get("user") for x in g.get("accounts") or [] if isinstance(x, dict)] if a]
    connected = bool(addresses) and all(keychain_has(GMAIL_SERVICE, a) for a in addresses)
    identity = {k: keychain_has(IDENTITY_SERVICE, k) for k in ("pan", "name", "dob", "pran")}
    sms = sms_state(con)
    prof = profile_state(cfg)
    docs = _documents(con)
    requested = _state(con, "setup_requested") or {}
    statements = [{"key": s["key"], "label": s["label"], "why": s["why"], "link": s["link"],
                   "fields": [{"label": l, "value": v.replace("{gmail}", addresses[0] if addresses else "your Gmail")}
                              for l, v in s["fields"]],
                   "requested": bool(requested.get(s["key"])), "received": bool(s["kinds"] & docs)} for s in STATEMENTS]
    sync = sync_state(con)
    try:
        rows = con.execute("SELECT COUNT(*) FROM v_ledger").fetchone()[0]
        trades = con.execute("SELECT COUNT(*) FROM v_trades").fetchone()[0]
    except sqlite3.Error:
        rows = trades = 0
    first_run = rows == 0 and trades == 0
    synced = sync["state"] == "done" or bool(_state(con, "gmail_last_sync")) or bool(_state(con, "sms_last_sync"))
    steps = [{"key": "welcome", "done": connected or not first_run, "optional": False},
             {"key": "gmail", "done": connected, "optional": False},
             {"key": "identity", "done": identity["pan"] and identity["name"] and identity["dob"], "optional": False},
             {"key": "sms", "done": sms["full_disk_access"] and sms["forwarding_seen"], "optional": True},
             {"key": "profile", "done": bool(prof["self_names"]), "optional": True},
             {"key": "statements", "done": any(s["received"] for s in statements), "optional": True},
             {"key": "sync", "done": synced, "optional": False}]
    return {"first_run": first_run, "demo": _state(con, "demo") in (1, "1"), "steps": steps,
            "gmail": {"connected": connected, "addresses": addresses, "last_error": _state(con, "setup_gmail_error")},
            "identity": identity, "sms": sms, "profile": prof, "statements": statements, "sync": sync}


# ---------------------------------------------------------------- writes
EMAIL = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,}$")
PAN = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")


def connect_gmail(con, body):
    address = str((body or {}).get("address") or "").strip()
    pw = re.sub(r"\s+", "", str((body or {}).get("app_password") or ""))
    if not EMAIL.match(address):
        raise SetupError("enter a valid Gmail address")
    if not re.fullmatch(r"[A-Za-z]{16}", pw):
        raise SetupError("an app password is 16 letters (Google shows it in 4 groups of 4)")
    _rate_limit()
    ok, err = imap_login(address, pw)
    if not ok:
        _set_state(con, "setup_gmail_error", err)
        return {"ok": False, "address": address, "error": err}
    keychain_store(GMAIL_SERVICE, address, pw)
    cfg = _cfg()
    g = cfg.setdefault("gmail", {})
    if not g.get("user") or g["user"] == address:
        g["user"] = address
    else:
        accts = g.setdefault("accounts", [])
        box = next((x for x in accts if isinstance(x, dict) and x.get("user") == address), None)
        if box is None:
            box = {"user": address, "label": address.split("@")[0]}
            accts.append(box)
        investor = str((body or {}).get("investor") or "").strip()[:40]     # whose investments arrive there (core/investors.py)
        if investor:
            box["investor"] = investor
        if (body or {}).get("organize") is not None:
            box["organize"] = bool(body["organize"])
    write_config(cfg)
    _set_state(con, "setup_gmail_error", None)
    return {"ok": True, "address": address, "error": None}


def _dob(s):
    s = s.strip()
    for fmt in ("%d%m%Y", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
        if not dt.date(1900, 1, 1) <= d <= dt.date.today():
            raise SetupError("date of birth is out of range")
        return d.strftime("%d%m%Y")
    raise SetupError("date of birth: use DD-MM-YYYY")


def store_identity(con, body):
    body = body or {}
    vals = {}
    if body.get("pan"):
        pan = str(body["pan"]).strip().upper()
        if not PAN.match(pan):
            raise SetupError("PAN is 5 letters, 4 digits and a letter")
        vals["pan"] = pan
    if body.get("name"):
        name = re.sub(r"\s+", " ", str(body["name"]).strip()).upper()
        if not re.fullmatch(r"[A-Z][A-Z .'-]{1,59}", name):
            raise SetupError("name: letters and spaces, as printed on your statements")
        vals["name"] = name
    if body.get("dob"):
        vals["dob"] = _dob(str(body["dob"]))
    if body.get("pran"):
        pran = re.sub(r"\s+", "", str(body["pran"]))
        if not re.fullmatch(r"\d{12}", pran):
            raise SetupError("PRAN is 12 digits")
        vals["pran"] = pran
    if not vals:
        raise SetupError("nothing to store")
    for k, v in vals.items():
        keychain_store(IDENTITY_SERVICE, k, v)
    return {"ok": True, "stored": sorted(vals), "error": None}


def save_profile(con, body):
    body = body or {}
    cfg = _cfg()
    if body.get("self_names") is not None:
        names = body["self_names"]
        if not isinstance(names, list) or len(names) > 5:
            raise SetupError("self_names: a list of up to 5 names")
        pats = []
        for n in names:
            n = re.sub(r"\s+", " ", str(n).strip()).upper()
            if not 2 <= len(n) <= 60:
                raise SetupError("each name: 2-60 characters")
            pats.append("^" + re.escape(n).replace("\\ ", " "))
        cfg["self_patterns"] = pats
    if body.get("employer") is not None:
        emp = re.sub(r"\s+", " ", str(body["employer"]).strip()).upper()
        rules = [r for r in cfg.get("category_rules") or [] if not (r.get("category") == "Salary" and r.get("kind") == "income")]
        if emp:
            if not 2 <= len(emp) <= 60:
                raise SetupError("employer: 2-60 characters")
            rules.insert(0, {"kind": "income", "category": "Salary", "pattern": re.escape(emp).replace("\\ ", " ")})
        cfg["category_rules"] = rules
    if body.get("family_accounts") is not None:
        fam = body["family_accounts"]
        if not isinstance(fam, list) or not all(isinstance(k, str) and re.fullmatch(r"[a-z_]+:[\w .&-]+:\w{2,8}", k) for k in fam):
            raise SetupError("family_accounts: account keys such as bank:example:1234")
        owners = cfg.setdefault("accounts", {}).setdefault("owners", {})
        for k in [k for k, v in owners.items() if v == "family" and not k.startswith("_")]:
            del owners[k]
        owners.update({k: "family" for k in fam})
    if body.get("fire_monthly_income") is not None:
        try:
            m = float(body["fire_monthly_income"])
        except (TypeError, ValueError):
            raise SetupError("fire_monthly_income must be a number")
        fire = cfg.setdefault("analytics", {}).setdefault("goals", {}).setdefault("fire", {})
        if m > 0:
            fire["monthly_passive_income"] = m
        else:
            fire.pop("monthly_passive_income", None)
    write_config(cfg)
    return {"ok": True}


def mark_statement(con, body):
    key = (body or {}).get("key")
    if key not in {s["key"] for s in STATEMENTS}:
        raise SetupError("unknown statement")
    req = _state(con, "setup_requested") or {}
    req[key] = bool((body or {}).get("requested", True))
    _set_state(con, "setup_requested", req)
    return {"ok": True}


def start_sync(con, db_path):
    s = sync_state(con)
    if s["state"] == "running":
        return {"ok": True}
    pid = launch_sync(db_path)
    _set_state(con, "setup_sync", {"state": "running", "phase": "starting", "progress": 0.0,
                                   "started_at": dt.datetime.now().isoformat(timespec="seconds"), "pid": pid})
    return {"ok": True}
