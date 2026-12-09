"""Document inbox: where statement PDFs land (saved from Gmail, or copied from watch folders by intake.py), and how they
are opened (passwords from Keychain). Recognising and storing them is finboard/store/inbox.py.
"""
import datetime as dt
import hashlib
import json
import re

from ..core.config import ROOT
from .gmail import secret

INBOX = ROOT / "data" / "inbox"
DONE = ROOT / "data" / "processed"
FAILED = ROOT / "data" / "failed"
TYPE_MAP = {"PURCHASE": "Buy", "PURCHASE_SIP": "SIP", "SWITCH_IN": "Buy", "SWITCH_IN_MERGER": "Buy",
            "REDEMPTION": "Sell", "SWITCH_OUT": "Sell", "SWITCH_OUT_MERGER": "Sell", "DIVIDEND_REINVEST": "Buy"}


def save_attachment(fn, data, sender="", subject="", received=None, body="", mailbox=None):
    """A mail attachment (PDF, CSV or XLSX) into the inbox, with the mail's sender/subject/mailbox beside it."""
    INBOX.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha1(data).hexdigest()[:10]
    if any((d / f"{h}_{re.sub(r'[^A-Za-z0-9._-]', '_', fn)}").exists() for d in (DONE, FAILED)):
        return                                                     # already handled
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", fn)
    (INBOX / f"{h}_{safe}").write_bytes(data)
    (INBOX / f"{h}_{safe}.meta.json").write_text(json.dumps({"sender": sender, "subject": subject,
                                                            "received": received.isoformat() if received else None, "body": body,
                                                            "mailbox": mailbox}))


# Built-in password templates covering the rules Indian banks, RTAs, depositories and brokers print in their emails.
# Fields: {PAN} {pan} {N4} {n4} {Nn4} (first 4 letters of name: UPPER/lower/Capitalised) {DDMM} {DDMMYYYY} {YYYY}
# {PRAN}, and {ID} = every identifier you stored (customer IDs, CIFs, CRNs, client IDs...). Add your own in
# config.json "document_password_templates", referencing a specific identifier as {id:<name>}, or part of it as
# {id:<name>|first4} / {id:<name>|last4}.
DEFAULT_TEMPLATES = [
    "{PAN}", "{pan}", "{PRAN}",
    "{N4}{DDMM}", "{n4}{DDMM}", "{Nn4}{DDMM}", "{DDMM}", "{DDMMYYYY}",
    "{N4}{DDMMYYYY}", "{n4}{DDMMYYYY}", "{N4}{YYYY}", "{n4}{YYYY}", "{DDMM}{YY}",
    "{PAN}{DDMMYYYY}", "{pan}{DDMMYYYY}", "{PAN}{DDMM}",
    "{N4}{ID}", "{n4}{ID}", "{ID}", "{ID}{DDMM}", "{N4}{ID4}", "{n4}{ID4}",
]
CORE_FIELDS = {"pan", "name", "dob", "pran", "cas"}


def keychain_accounts():
    """Account names stored under the finboard-cas service (names only; secrets are never read here)."""
    import subprocess
    try:
        out = subprocess.run(["/usr/bin/security", "dump-keychain"], capture_output=True, text=True).stdout
    except FileNotFoundError:                                     # no Keychain (not macOS)
        return set()
    names, cur = set(), {}
    for line in out.splitlines():
        m = re.search(r'"(svce|acct)"<blob>="([^"]*)"', line)
        if m:
            cur[m.group(1)] = m.group(2)
            if "svce" in cur and "acct" in cur:
                if cur["svce"] in ("finboard-cas", "finance-dashboard-cas"):
                    names.add(cur["acct"])
                cur = {}
        elif line.startswith("keychain:") or line.startswith("class:"):
            cur = {}
    return names


def _passwords():
    """Candidate passwords for statement PDFs: built-in templates + config templates, filled from Keychain values.
    Works for any bank: store an identifier under any name (e.g. `id:hdfc_customer`) and it is tried automatically."""
    from ..core.config import load_config
    get = lambda a: secret("finboard-cas", a)
    pan, name, dob, pran, cas = (get(k) for k in ("pan", "name", "dob", "pran", "cas"))
    ids = {}
    for acct in keychain_accounts() - CORE_FIELDS:
        v = get(acct)
        if v:
            ids[acct.removeprefix("id:")] = v
    n4 = re.sub(r"[^A-Za-z]", "", name or "")[:4]
    base = {"PAN": pan, "pan": pan.lower() if pan else None, "PRAN": pran,
            "N4": n4.upper() or None, "n4": n4.lower() or None, "Nn4": n4.capitalize() or None,
            "DDMM": dob[:4] if dob else None, "DDMMYYYY": dob, "YYYY": dob[4:] if dob else None, "YY": dob[6:] if dob else None}
    templates = DEFAULT_TEMPLATES + list(load_config().get("document_password_templates", []))
    out = [cas] if cas else []
    for t in templates:
        fields = re.findall(r"\{([^}]+)\}", t)
        id_values = list(ids.values()) if any(f in ("ID", "ID4") for f in fields) else [None]
        for idv in id_values:
            vals = dict(base, ID=idv, ID4=idv[-4:] if idv else None, **{f"id:{k}": v for k, v in ids.items()})
            # {id:<name>|first4} / {id:<name>|last4}: part of a stored identifier
            get = lambda f: (lambda v, mod: v and (v[:int(mod[5:])] if mod.startswith("first") else
                                                   v[-int(mod[4:]):] if mod.startswith("last") else v))(
                vals.get(f.split("|")[0]), (f.split("|") + [""])[1])
            if all(get(f) for f in fields):
                out.append(re.sub(r"\{([^}]+)\}", lambda m: get(m.group(1)), t))
    seen = set()
    return [p for p in out if p and not (p in seen or seen.add(p))]

def _iso(d):
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return dt.datetime.strptime(str(d), fmt).date().isoformat()
        except ValueError:
            continue
    return str(d)
