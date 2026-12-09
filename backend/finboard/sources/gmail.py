"""Gmail over IMAP (app password in macOS Keychain). Incremental by UID; every message processed exactly once."""
from ..core.config import load_config
import datetime as dt
import email
import email.utils
import imaplib
import json
import re
import subprocess
from email.header import decode_header, make_header

from ..core import parsers
from ..core.config import ROOT
from ..store.pipeline import get_state, set_state

KEYCHAIN_SERVICE = "finboard-gmail"
DOMAINS = ["bank.in", "axisbankmail", "nse.co.in", "bseindia.in", "bseindia.com", "cdslstatement.com", "sbmbank.co.in",
           "quant.in", "motilaloswal.com", "icicipruamc.com", "axismf.com", "linkintime.co.in", "etradefinancial.com",
           "paytmbank.com", "utimf.com", "mfcentral.com",
           "icicibank.com", "axisbank.com", "idfcfirstbank.com", "idfcbank.com",
           "groww.in", "zerodha.com", "zerodha.net", "camsonline.com", "kfintech.com", "nsdl.co.in",
           "cdslindia.co.in", "cdslindia.com", "indmoney.com", "etrade.com", "morganstanley.com",
           "precize.in", "coindcx.com", "wazirx.com", "binance.com", "vestedfinance.com"]
MAX_ATTACH_MAIL = 30_000_000     # bytes: a mail carrying statement attachments is downloaded up to this size
PDF_SUBJECT = re.compile(r"statement|\bCAS\b|trades executed|contract note|trade confirmation|holding|NPS|e-?statement|account summary", re.I)


def cfg():
    return load_config()


def secret(service, account):
    """Read a secret from macOS Keychain. Falls back to the pre-1.0 service names (finance-dashboard-*).
    None when it is not stored, or on a system without a Keychain (Linux: parsing and analytics still work)."""
    for svc in (service, service.replace("finboard-", "finance-dashboard-", 1)):
        try:
            r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", svc, "-a", account, "-w"],
                               capture_output=True, text=True)
        except FileNotFoundError:
            return None
        if r.returncode == 0:
            return r.stdout.strip()
    return None


def _hdr(v):
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:
        return v or ""


DOC_EXT = (".pdf", ".csv", ".xlsx")          # the attachment types the inbox can read (intake.classify decides by content)
_DOC_IN_STRUCTURE = re.compile(rb'\.(?:pdf|csv|xlsx)"', re.I)


def _body(msg):
    """(text, attachments): attachments are (file name, bytes) for PDF, CSV and XLSX files."""
    plain, html, files = [], [], []
    for part in msg.walk():
        ct = part.get_content_type()
        fn = part.get_filename()
        if fn and not part.is_multipart():
            data = part.get_payload(decode=True) or b""
            name = _hdr(fn)
            if name.lower().endswith(".pdf") or data[:5] == b"%PDF-":      # some senders attach PDFs without the extension
                files.append((name if name.lower().endswith(".pdf") else name + ".pdf", data))
                continue
            if name.lower().endswith(DOC_EXT):
                files.append((name, data))
                continue
        if part.get_content_maintype() == "multipart":
            continue
        try:
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            text = payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
        except Exception:
            continue
        (plain if ct == "text/plain" else html if ct == "text/html" else []).append(text)
    return ("\n".join(plain) if plain else "\n".join(html)), files


def recognised(files):
    """[(name, bytes, kind)] for the attachments the watch-folder intake would import (by content, never by name)."""
    import tempfile
    from pathlib import Path
    from . import intake
    from .inbox import _passwords
    out, pws = [], None
    with tempfile.TemporaryDirectory() as d:
        for i, (fn, data) in enumerate(files):
            if len(data) > intake.MAX_MB * 1e6:
                continue
            path = Path(d) / f"{i}{Path(fn).suffix.lower()}"
            path.write_bytes(data)
            if pws is None and path.suffix == ".pdf":
                pws = _passwords()
            kind = intake.classify(path, pws or [])
            if kind and kind not in ("locked", "tax_return"):
                out.append((fn, data, kind))
    return out


def mailboxes():
    g = cfg()["gmail"]
    boxes = list(g.get("accounts") or [])
    if g.get("user") and not any(b["user"] == g["user"] for b in boxes):
        boxes.insert(0, {"user": g["user"], "label": "me"})
    return boxes


def run(con):
    """Capture + process new mail in every mailbox. Derived steps run once per cycle in pipeline.resolve()."""
    out = {}
    for box in mailboxes():
        try:
            out[box["label"]] = sync_mailbox(con, box)
        except Exception as e:                       # one broken mailbox must not stop the others
            out[box["label"]] = f"error: {e}"
    set_state(con, "gmail_last_sync", dt.datetime.now().isoformat(timespec="seconds"))
    con.commit()
    return out


def hints():
    """(known domains, config extra_senders, config ignore_senders) for core.mailclass."""
    from .organize import FINANCE_DOMAINS
    g = cfg().get("gmail", {})
    return list(dict.fromkeys(DOMAINS + FINANCE_DOMAINS)), g.get("extra_senders") or [], g.get("ignore_senders") or []


# Server-side prefilter for big historical scans only (first run, rescan). Content words, not senders: the local
# classifier makes the decision. Incremental runs look at every new message.
_WIDE_WORDS = ['"credit card"', '"debit card"', '"amount due"', '"payment due"', "debited", "credited", '"a/c"', "statement",
               "INR", '"Rs"', "folio", "demat", '"contract note"', "transaction", "allotment", "premium", "EMI", "bill",
               "NEFT", "IMPS", "UPI", "NACH", "SIP", "dividend", "label:Finance"]


def candidate_uids(M, last=0, since=None):
    """UIDs worth classifying. Incremental (last>0, no since): every new message. Historical: wide content prefilter."""
    if last and not since:
        typ, data = M.uid("SEARCH", None, f"UID {last + 1}:*")
    else:
        known, extra, _ = hints()
        q = "{" + " ".join(_WIDE_WORDS + [f"from:{d}" for d in known + extra]) + "}"
        if since:
            q += " after:" + since.strftime("%Y/%m/%d")
        typ, data = gm_search(M, q)
    return sorted(int(u) for u in data[0].split() if int(u) > last)


def gm_search(M, query):
    """Gmail search syntax over IMAP, sent as a literal so quotes and non-ASCII in the query are safe."""
    M.literal = query.encode()
    return M.uid("SEARCH", "CHARSET", "UTF-8", "X-GM-RAW")


def classify_uids(M, uids, max_body=3_000_000):
    """{uid: (sender, subject, date header)} for the money-related messages among `uids`.
    Sender + subject decide first; the body is downloaded only for undecided messages with a money-ish hint."""
    from ..core import mailclass
    known, extra, ignore = hints()
    out = {}
    for chunk in (uids[i:i + 200] for i in range(0, len(uids), 200)):
        typ, msgs = M.uid("FETCH", ",".join(map(str, chunk)), "(UID RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
        with_docs = _uids_with_documents(M, chunk)
        need_body = {}
        for item in msgs:
            if not isinstance(item, tuple):
                continue
            uid = int(re.search(rb"UID (\d+)", item[0]).group(1))
            size = int((re.search(rb"RFC822\.SIZE (\d+)", item[0]) or [0, b"0"])[1])
            h = email.message_from_bytes(item[1])
            row = (_hdr(h.get("From")).lower(), _hdr(h.get("Subject")), h.get("Date"))
            verdict = mailclass.decided_by_header(row[0], row[1], known, extra, ignore)
            # a statement or order history attached by anyone (a forward from a person, an empty body) is still evidence
            has_doc = uid in with_docs and not mailclass._listed(row[0], ignore)
            if verdict == "yes":
                out[uid] = row
            elif (verdict == "body" and size <= max_body) or (has_doc and size <= MAX_ATTACH_MAIL):
                need_body[uid] = row
        for uid, msg in _fetch(M, sorted(need_body)):
            body, files = _body(msg)
            if mailclass.is_finance(need_body[uid][0], need_body[uid][1], body, known, extra, ignore) or \
                    (files and recognised(files)):
                out[uid] = need_body[uid]
    return out


def _uids_with_documents(M, uids):
    """UIDs whose MIME structure names a .pdf/.csv/.xlsx attachment (structure only, nothing is downloaded)."""
    typ, data = M.uid("FETCH", ",".join(map(str, uids)), "(UID BODYSTRUCTURE)")
    blob = b"".join(b"".join(x) if isinstance(x, tuple) else (x or b"") for x in data or [])
    marks = list(re.finditer(rb"\(UID (\d+)", blob))
    return {int(m.group(1)) for m, nxt in zip(marks, marks[1:] + [None])
            if _DOC_IN_STRUCTURE.search(blob[m.start():nxt.start() if nxt else len(blob)])}


def _fetch(M, uids):
    """Yield (uid, message) for the given UIDs, 50 at a time."""
    for chunk in (uids[i:i + 50] for i in range(0, len(uids), 50)):
        typ, msgs = M.uid("FETCH", ",".join(map(str, chunk)), "(UID BODY.PEEK[])")
        for item in msgs:
            if isinstance(item, tuple):
                yield int(re.search(rb"UID (\d+)", item[0]).group(1)), email.message_from_bytes(item[1])


def _fields(msg, user, uid):
    mid = msg.get("Message-ID") or f"{user}:uid:{uid}"
    try:
        from ..core.config import institution_tz
        received = email.utils.parsedate_to_datetime(msg.get("Date")).astimezone(institution_tz()).replace(tzinfo=None, microsecond=0)
    except Exception:
        received = dt.datetime.now()
    body, files = _body(msg)
    return mid, received, _hdr(msg.get("From")).lower(), _hdr(msg.get("Subject")), body, files


def sync_mailbox(con, box):
    user, label = box["user"], box["label"]
    pw = secret(KEYCHAIN_SERVICE, user)
    if not pw:
        return "no app password in Keychain"
    M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=120)
    M.login(user, pw)
    M.select('"[Gmail]/All Mail"', readonly=True)       # readonly: never marks mail as read
    uidv = M.response("UIDVALIDITY")[1][0].decode()
    k_uid, k_v = f"gmail_last_uid:{user}", f"gmail_uidvalidity:{user}"
    last = int(get_state(con, k_uid, 0) or 0)
    if get_state(con, k_v) != uidv:
        last = 0
    since = None
    if last == 0 and cfg()["gmail"].get("lookback_days_first_run"):          # null = everything ever
        since = dt.date.today() - dt.timedelta(days=cfg()["gmail"]["lookback_days_first_run"])
    uids = candidate_uids(M, 0, since) if since else candidate_uids(M, last)
    stats = _ingest(con, M, user, label, sorted(classify_uids(M, uids)))
    # every UID up to here has been classified (kept or deliberately skipped), so the cursor moves past all of them
    if uids:
        set_state(con, k_uid, max(uids))
    set_state(con, k_v, uidv)
    con.commit()
    # anything labelled Finance by you, a Gmail filter or the organizer that is not captured yet (cheap: headers only)
    swept = sweep_labelled(con, M, user, label)
    if swept.get("seen"):
        stats["label_sweep"] = swept
    M.logout()
    return stats


def _ingest(con, M, user, label, uids):
    """Download, capture and process the given UIDs. Capture is keyed by Message-ID, so repeats are free."""
    from ..store.store import capture, process
    stats = {"seen": 0}
    for uid, msg in _fetch(M, uids):
        mid, received, sender, subject, body, files = _fields(msg, user, uid)
        stats["seen"] += 1
        if files:
            from .inbox import save_attachment           # documents go to the inbox, recognised there by content
            # PDFs under a statement subject are kept even when no password opens them yet (retried later);
            # anything else only when its content is recognised
            keep = [(fn, d_) for fn, d_ in files if fn.lower().endswith(".pdf")] if PDF_SUBJECT.search(subject) else []
            keep += [(fn, d_) for fn, d_, _k in recognised([f for f in files if f not in keep])]
            for fn, data_ in keep:
                save_attachment(fn, data_, sender=sender, subject=subject, received=received, body=parsers.flat(body)[:800], mailbox=label)
            if keep:
                stats["attachments"] = stats.get("attachments", 0) + len(keep)
        if capture(con, mid, "email", received, sender, subject, body, label):
            for k, v in process(con, mid, "email", received, sender, subject, body, label).items():
                stats[k] = stats.get(k, 0) + v
        if stats["seen"] % 50 == 0:
            con.commit()
    con.commit()
    return stats


def sweep_labelled(con, M, user, label, days=14):
    since = (dt.date.today() - dt.timedelta(days=days)).strftime("%Y/%m/%d")
    typ, data = M.uid("SEARCH", "X-GM-RAW", f'"label:Finance after:{since}"')
    uids = [int(u) for u in data[0].split()]
    missing = []
    for chunk in (uids[i:i + 200] for i in range(0, len(uids), 200)):
        typ, msgs = M.uid("FETCH", ",".join(map(str, chunk)), "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        for item in msgs:
            if isinstance(item, tuple):
                uid = int(re.search(rb"UID (\d+)", item[0]).group(1))
                mid = email.message_from_bytes(item[1]).get("Message-ID") or f"{user}:uid:{uid}"
                if not con.execute("SELECT 1 FROM raw_message WHERE ref=?", (mid,)).fetchone():
                    missing.append(uid)
    return _ingest(con, M, user, label, missing) if missing else {}


def rescan(con, days):
    """Re-classify the last `days` of mail in every mailbox: capture what was missed (cursor untouched)."""
    since = dt.date.today() - dt.timedelta(days=int(days))
    out = {}
    for box in mailboxes():
        pw = secret(KEYCHAIN_SERVICE, box["user"])
        if not pw:
            out[box["label"]] = "no app password in Keychain"
            continue
        M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=120)
        M.login(box["user"], pw)
        M.select('"[Gmail]/All Mail"', readonly=True)
        hits = classify_uids(M, candidate_uids(M, 0, since))
        out[box["label"]] = _ingest(con, M, box["user"], box["label"], sorted(hits))
        M.logout()
    return out


NOISE = re.compile(r"OTP|one time password|password|login|newsletter|offer|webinar|kyc|e-voting|voting|annual report|"
                   r"agm|general meeting|notice|masterclass|digest|weekly|quotient|survey|feedback|reward|cashback on|"
                   r"promo|voucher|claim|invite|welcome|delivery|dispatched|application|nominee|tariff|downtime|scam|"
                   r"update|reminder|due|declined|disclosure|happy|birthday|congratulat|verify|ipo|nfo|trial|"
                   r"margin statement|retention|weekly equity|tds|form 1[56]|capital gain statement|charges identified|"
                   r"maintenance|important|track your|emi|limit|blocking|unblocking|security|payment success|sip orders|"
                   r"order placement|contract note|account statement|transaction with holding|transaction statement|"
                   r"processing of|seller matched|have you received|signed in|commission|potential savings|set your sip|"
                   r"settle with one|beneficiary|auto ?pay|sip has been stopped|statement for|dividend credit intimation|payment failed|"
                   r"proof upload|global statement|deposits are back|salary account|share \$|trade \w+ and", re.I)


MARKETING = re.compile(r"mailer\d*\.binance|mgmailer|mailersp|emailers?\.|communications|insights@|updates@|nl@|team@|"
                       r"support@|newsletter|marketing|promo|digital@|agentrank", re.I)


MONEY = re.compile(r"debit|credit|transaction|spent|payment|paid|received|refund|allot|order|executed|SIP|redemption|"
                   r"switch|demat|contribution|deposit|withdraw|purchase|alert|notification", re.I)


def is_transactional(sender, subject):
    """Only queue as 'not understood' mails that look like they carry money movement."""
    return bool(MONEY.search(subject)) and not NOISE.search(subject) and not MARKETING.search(sender)


def reparse(con, query):
    """Re-run today's parsers over captured mail. query: 'from:<text>' and/or 'subject:<text>' (substring match)."""
    from ..store.pipeline import replay
    frm = re.search(r"from:(\S+)", query)
    subj = re.search(r'subject:(?:"([^"]+)"|(\S+))', query)
    return replay(con, sender_like=frm.group(1) if frm else None,
                  subject_like=(subj.group(1) or subj.group(2)) if subj else None, channel="email")
