"""Automatic intake of documents you download, recognised by CONTENT (never by file name).

Every tick: new/changed *.pdf, *.csv and *.xlsx files under the watch folders (config "watch_folders", default ~/Downloads,
up to 3 levels deep) are opened with your stored identifiers (core/secrets) and classified. Recognised financial documents
are copied into data/inbox (originals are never moved or deleted) and processed by the normal pipeline.
Unrecognised files are only remembered as "seen" so they are not re-read. Identical content is processed once,
whatever the file is called or however many times it is downloaded.
"""
import hashlib
import json
import logging
import re
import shutil
import time
from pathlib import Path

from ..core.config import ROOT

INBOX = ROOT / "data" / "inbox"
MAX_DEPTH = 3
MAX_MB = 25

# document signatures (first pages of text). Order matters: most specific first.
SIGNATURES = [
    # recognised but NOT ingested (tax documents mention balances/statements and must not be mistaken for them)
    ("tax_return", re.compile(r"INCOME TAX RETURN|FORM\s*NO\.?\s*16\b|Form 26AS|Annual Information Statement|Taxpayer Information Summary", re.I)),
    ("epf_passbook", re.compile(r"EPF Passbook.*Financial Year", re.S)),
    ("stock_plan", re.compile(r"Stock Plan \([A-Z][A-Z0-9.]{0,9}\).*Total Account Value", re.S)),
    ("us_trade_confirmation", re.compile(r"DriveWealth.*Confirmation|Confirmation.*DriveWealth|Alpaca.*\nSYMBOL: [A-Z]|"
                                                r"executed the following transactions.*Stock Symbol\s+Order type", re.S)),
    ("us_broker_ledger", re.compile(r"Date Time \(in UTC\)\s+Type\s+Amount\s+Currency\s+Account Balance", re.I)),
    ("cas", re.compile(r"Consolidated Account Statement|CAS\b.*Depository|NSDL e-?CAS|CAMS.*KFin", re.S | re.I)),
    ("nse_trades", re.compile(r"Trade No\s+Trade Time\s+Quantity|Trades executed", re.I)),
    ("contract_note", re.compile(r"Contract Note.*Trade Date.*IN[EF][A-Z0-9]{9}", re.S | re.I)),
    ("nps", re.compile(r"PRAN.*(Total Units|Transaction Statement)", re.S)),
    ("ppf", re.compile(r"Public Provident Fund", re.I)),
    ("card_statement", re.compile(r"credit card.*(statement|total amount due|payment due)", re.S | re.I)),
    ("bank_statement", re.compile(r"(opening balance|statement of account|statement for (the )?period).*(closing balance|balance)", re.S | re.I)),
    ("mf_statement", re.compile(r"(Account Statement|Capital Gains? Statement).*(Folio|NAV)", re.S | re.I)),
]
CSV_SIGNATURES = [("tradebook", re.compile(r"trade_date.*trade_type|trade_type.*trade_date", re.I)),
                  ("crypto_ledger", re.compile(r"User ID,\s*Time,\s*Account,\s*Operation,\s*Coin,\s*Change", re.I))]


def _cfg():
    from ..core.config import load_config
    return load_config()


def _sha(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def classify(path, passwords):
    """Return a document type, or None. Reads locally only."""
    if path.suffix.lower() == ".xlsx":
        from .order_history import load_xlsx
        try:
            return "order_history" if load_xlsx(path) else None
        except Exception:
            return None
    if path.suffix.lower() == ".csv":
        head = path.read_text(errors="ignore")[:2000]
        return next((k for k, rx in CSV_SIGNATURES if rx.search(head)), None)
    import pdfplumber
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    for pw in [""] + passwords:
        try:
            with pdfplumber.open(str(path), password=pw) as p:
                from .inbox import page_text
                text = "\n".join(page_text(pg) for pg in p.pages[:3])
            return next((k for k, rx in SIGNATURES if rx.search(text)), None)
        except Exception:
            continue
    return "locked"            # a protected PDF none of your passwords opens: worth reporting


def collect(con):
    from .inbox import _passwords
    INBOX.mkdir(parents=True, exist_ok=True)
    cfg = _cfg()
    folders = [Path(p).expanduser() for p in cfg.get("watch_folders", ["~/Downloads"])]
    st = json.loads((con.execute("SELECT v FROM state WHERE k='intake'").fetchone() or {"v": "{}"})["v"])
    seen, hashes = st.get("seen", {}), set(st.get("hashes", []))
    since = st.setdefault("since", time.time() - 180 * 86400)          # first run: last 6 months of downloads
    passwords, stats = None, {}
    for root in folders:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            try:
                if path.suffix.lower() not in (".pdf", ".csv", ".xlsx") or not path.is_file() or len(path.relative_to(root).parts) > MAX_DEPTH + 1:
                    continue
                s = path.stat()
                if s.st_mtime < since or s.st_size > MAX_MB * 1e6:
                    continue
                key = f"{path}:{int(s.st_mtime)}:{s.st_size}"
                if key in seen:
                    continue
                digest = _sha(path)
                if digest in hashes:
                    seen[key] = "duplicate"
                    stats["duplicate"] = stats.get("duplicate", 0) + 1
                    continue
                if passwords is None:
                    passwords = _passwords()
                kind = classify(path, passwords)
                seen[key] = kind or "ignored"
                if kind and kind not in ("locked", "tax_return"):
                    shutil.copy2(path, INBOX / f"{digest[:10]}_{re.sub(r'[^A-Za-z0-9._-]', '_', path.name)}")
                    hashes.add(digest)
                stats[kind or "ignored"] = stats.get(kind or "ignored", 0) + 1
            except (OSError, ValueError):
                continue
    st.update(seen=seen, hashes=sorted(hashes))
    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('intake',?)", (json.dumps(st),))
    con.commit()
    return stats
