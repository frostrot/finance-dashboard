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
from ..core.db import ROOT, get_state, set_state
from ..core.ingest import store

KEYCHAIN_SERVICE = "finboard-gmail"
DOMAINS = ["bank.in", "axisbankmail", "nse.co.in", "bseindia.in", "bseindia.com", "cdslstatement.com", "sbmbank.co.in",
           "quant.in", "motilaloswal.com", "icicipruamc.com", "axismf.com", "linkintime.co.in", "etradefinancial.com",
           "paytmbank.com", "utimf.com", "mfcentral.com",
           "icicibank.com", "axisbank.com", "idfcfirstbank.com", "idfcbank.com",
           "groww.in", "zerodha.com", "zerodha.net", "camsonline.com", "kfintech.com", "nsdl.co.in",
           "cdslindia.co.in", "cdslindia.com", "indmoney.com", "etrade.com", "morganstanley.com",
           "precize.in", "coindcx.com", "wazirx.com", "binance.com", "vestedfinance.com"]
CAS_SENDERS = ("camsonline", "kfintech", "nsdl", "cdslindia", "cdslstatement", "nse.co.in", "bank.in", "axisbank",
               "icicibank", "idfcfirstbank", "sbmbank", "kotak", "etradefinancial")
PDF_SUBJECT = re.compile(r"statement|\bCAS\b|trades executed|contract note|holding|NPS|e-?statement|account summary", re.I)


def cfg():
    return load_config()


def secret(service, account):
    """Read a secret from macOS Keychain. Falls back to the pre-1.0 service names (finance-dashboard-*)."""
    for svc in (service, service.replace("finboard-", "finance-dashboard-", 1)):
        r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", svc, "-a", account, "-w"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return r.stdout.strip()
    return None


def _hdr(v):
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:
        return v or ""


def _body(msg):
    plain, html, pdfs = [], [], []
    for part in msg.walk():
        ct = part.get_content_type()
        fn = part.get_filename()
        if fn and fn.lower().endswith(".pdf"):
            pdfs.append((_hdr(fn), part.get_payload(decode=True)))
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
    return ("\n".join(plain) if plain else "\n".join(html)), pdfs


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


def _query(con, M, user, last):
    lookback = cfg()["gmail"].get("lookback_days_first_run")       # null = everything ever
    from .organize import FINANCE_DOMAINS
    doms = list(dict.fromkeys(DOMAINS + FINANCE_DOMAINS))
    q = f'{{from:({" OR ".join(doms)}) label:Finance}}'         # OR: known senders, plus anything you file under Finance
    if last == 0 and lookback:
        q += " after:" + (dt.date.today() - dt.timedelta(days=lookback)).strftime("%Y/%m/%d")
    if last == 0:
        typ, data = M.uid("SEARCH", "X-GM-RAW", f'"{q}"')
    else:
        typ, data = M.uid("SEARCH", None, f"UID {last + 1}:*", "X-GM-RAW", f'"{q}"')
    return sorted(int(u) for u in data[0].split() if int(u) > last)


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
        received = email.utils.parsedate_to_datetime(msg.get("Date")).astimezone().replace(tzinfo=None)
    except Exception:
        received = dt.datetime.now()
    body, pdfs = _body(msg)
    return mid, received, _hdr(msg.get("From")).lower(), _hdr(msg.get("Subject")), body, pdfs


def sync_mailbox(con, box):
    user, label = box["user"], box["label"]
    pw = secret(KEYCHAIN_SERVICE, user)
    if not pw:
        return "no app password in Keychain"
    from ..pipeline import capture, process
    M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=120)
    M.login(user, pw)
    M.select('"[Gmail]/All Mail"', readonly=True)       # readonly: never marks mail as read
    uidv = M.response("UIDVALIDITY")[1][0].decode()
    k_uid, k_v = f"gmail_last_uid:{user}", f"gmail_uidvalidity:{user}"
    last = int(get_state(con, k_uid, 0) or 0)
    if get_state(con, k_v) != uidv:
        last = 0
    if not get_state(con, f"raw_backfilled:{user}") and last:       # one-time: capture mail processed before capture existed
        for uid, msg in _fetch(M, _query(con, M, user, 0)):
            mid, received, sender, subject, body, _ = _fields(msg, user, uid)
            if uid <= last:
                capture(con, mid, "email", received, sender, subject, body, label)
        set_state(con, f"raw_backfilled:{user}", dt.datetime.now().isoformat(timespec="seconds"))
        con.commit()
    stats = {"seen": 0}
    maxuid = last
    for uid, msg in _fetch(M, _query(con, M, user, last)):
        mid, received, sender, subject, body, pdfs = _fields(msg, user, uid)
        stats["seen"] += 1
        if pdfs and PDF_SUBJECT.search(subject) and (any(s in sender for s in CAS_SENDERS) or parsers.detect_bank(sender)
                                                    or parsers.broker_name(sender)):
            from .inbox import save_pdf                  # documents go to the inbox, recognised there by content
            for fn, data_ in pdfs:
                save_pdf(fn, data_, sender=sender, subject=subject, received=received, body=parsers.flat(body)[:800])
            stats["pdfs"] = stats.get("pdfs", 0) + len(pdfs)
        if capture(con, mid, "email", received, sender, subject, body, label):
            for k, v in process(con, mid, "email", received, sender, subject, body, label).items():
                stats[k] = stats.get(k, 0) + v
        maxuid = max(maxuid, uid)
        if stats["seen"] % 50 == 0:
            set_state(con, k_uid, maxuid)
            con.commit()
    set_state(con, k_uid, maxuid)
    set_state(con, k_v, uidv)
    con.commit()
    M.logout()
    return stats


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
    from ..pipeline import replay
    frm = re.search(r"from:(\S+)", query)
    subj = re.search(r'subject:(?:"([^"]+)"|(\S+))', query)
    return replay(con, sender_like=frm.group(1) if frm else None,
                  subject_like=(subj.group(1) or subj.group(2)) if subj else None, channel="email")
