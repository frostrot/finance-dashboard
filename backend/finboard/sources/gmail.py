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
    out = {}
    for box in mailboxes():
        try:
            out[box["label"]] = sync_mailbox(con, box)
        except Exception as e:                       # one broken mailbox must not stop the others
            out[box["label"]] = f"error: {e}"
    from ..core import reconcile
    from ..core.ingest import recategorize
    out["reconcile"] = reconcile.run(con)
    from ..core.ingest import dedupe_statements
    out["deduped"] = dedupe_statements(con)
    from .statements import reapply_bank_statements
    reapply_bank_statements(con)
    from . import tradebook
    tradebook.reapply_all(con)
    from ..core.ingest import infer_sip_trades
    infer_sip_trades(con)
    from ..core.ingest import epf_trades
    epf_trades(con)
    from ..core.ingest import apply_confirmed_balances
    apply_confirmed_balances(con)
    out["recategorized"] = recategorize(con)
    from ..core.ingest import bank_investments
    out["bank_investments"] = bank_investments(con)
    set_state(con, "gmail_last_sync", dt.datetime.now().isoformat(timespec="seconds"))
    con.commit()
    return out


def sync_mailbox(con, box):
    user, label = box["user"], box["label"]
    pw = secret(KEYCHAIN_SERVICE, user)
    if not pw:
        return "no app password in Keychain"
    lookback = cfg()["gmail"].get("lookback_days_first_run")       # null = everything ever
    M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=120)
    M.login(user, pw)
    M.select('"[Gmail]/All Mail"', readonly=True)       # readonly: never marks mail as read
    uidv = M.response("UIDVALIDITY")[1][0].decode()
    k_uid, k_v = f"gmail_last_uid:{user}", f"gmail_uidvalidity:{user}"
    last = int(get_state(con, k_uid, 0) or 0)
    if get_state(con, k_v) != uidv:
        last = 0
    from .organize import FINANCE_DOMAINS
    doms = list(dict.fromkeys(DOMAINS + FINANCE_DOMAINS))
    q = f'{{from:({" OR ".join(doms)}) label:Finance}}'         # OR: known senders, plus anything you file under Finance
    if last == 0 and lookback:
        q += " after:" + (dt.date.today() - dt.timedelta(days=lookback)).strftime("%Y/%m/%d")
    if last == 0:
        typ, data = M.uid("SEARCH", "X-GM-RAW", f'"{q}"')
    else:
        typ, data = M.uid("SEARCH", None, f"UID {last + 1}:*", "X-GM-RAW", f'"{q}"')
    uids = sorted(int(u) for u in data[0].split() if int(u) > last)

    stats = {"seen": 0}
    maxuid = last
    for chunk in (uids[i:i + 50] for i in range(0, len(uids), 50)):
        typ, msgs = M.uid("FETCH", ",".join(map(str, chunk)), "(UID BODY.PEEK[])")
        for item in msgs:
            if not isinstance(item, tuple):
                continue
            uid = int(re.search(rb"UID (\d+)", item[0]).group(1))
            msg = email.message_from_bytes(item[1])
            sender = _hdr(msg.get("From")).lower()
            subject = _hdr(msg.get("Subject"))
            mid = msg.get("Message-ID") or f"{user}:uid:{uid}"
            try:
                received = email.utils.parsedate_to_datetime(msg.get("Date")).astimezone().replace(tzinfo=None)
            except Exception:
                received = dt.datetime.now()
            body, pdfs = _body(msg)
            stats["seen"] += 1
            recs = []
            try:
                if pdfs and PDF_SUBJECT.search(subject) and (any(s in sender for s in CAS_SENDERS) or parsers.detect_bank(sender)
                                                            or parsers.broker_name(sender)):
                    from .inbox import save_pdf
                    for fn, data_ in pdfs:
                        save_pdf(fn, data_, sender=sender, subject=subject, received=received, body=parsers.flat(body)[:800])
                    stats["pdfs"] = stats.get("pdfs", 0) + len(pdfs)
                recs = parsers.parse_alert(sender, subject, body, received) or \
                    parsers.parse_invest(sender, subject, body, received)
                if not recs and pdfs and PDF_SUBJECT.search(subject):
                    recs = ["pdf"]
                for r in recs:
                    if isinstance(r, dict):
                        k = store(con, r, source="gmail", source_ref=mid, mailbox=label)
                        stats[k] = stats.get(k, 0) + 1
            except Exception as e:
                recs = []
                subject = f"[parser error: {e}] {subject}"
            recognised = "cdslindia" in sender and "demat" in subject.lower()       # MF-only demat movements
            if not recs and not recognised and is_transactional(sender, subject) and not re.search(r"\bOTP\b", body[:3000]):
                con.execute("INSERT OR IGNORE INTO unparsed(source_ref,received,sender,subject,snippet,reason,mailbox) VALUES(?,?,?,?,?,?,?)",
                            (mid, received.isoformat(), sender[:120], subject[:200], parsers.flat(body)[:500], "no parser matched", label))
                stats["unparsed"] = stats.get("unparsed", 0) + 1
            maxuid = max(maxuid, uid)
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
    """Re-run the current parsers over past mail matching a Gmail search (e.g. "from:wazirx.com"), in every mailbox.
    Rows previously derived from those messages are deleted first, so this is safe to repeat after a parser fix."""
    stats = {"messages": 0, "replaced_rows": 0, "new_rows": 0}
    for box in mailboxes():
        pw = secret(KEYCHAIN_SERVICE, box["user"])
        if not pw:
            continue
        M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=120)
        M.login(box["user"], pw)
        M.select('"[Gmail]/All Mail"', readonly=True)
        typ, data = M.uid("SEARCH", "X-GM-RAW", '"%s"' % query.replace('"', '\\"'))
        for uid in data[0].split():
            typ, m = M.uid("FETCH", uid, "(BODY.PEEK[])")
            msg = email.message_from_bytes(m[0][1])
            mid = msg.get("Message-ID") or f"{box['user']}:uid:{int(uid)}"
            for tbl in ("trades", "txns", "evidence"):
                stats["replaced_rows"] += con.execute(f"DELETE FROM {tbl} WHERE source_ref=?", (mid,)).rowcount
            try:
                received = email.utils.parsedate_to_datetime(msg.get("Date")).astimezone().replace(tzinfo=None)
            except Exception:
                received = dt.datetime.now()
            body, _ = _body(msg)
            sender, subject = _hdr(msg.get("From")).lower(), _hdr(msg.get("Subject"))
            for r in parsers.parse_alert(sender, subject, body, received) or parsers.parse_invest(sender, subject, body, received):
                if store(con, r, source="gmail", source_ref=mid, mailbox=box["label"]) in ("trades", "txns", "evidence"):
                    stats["new_rows"] += 1
            stats["messages"] += 1
        M.logout()
    con.commit()
    from ..core.ingest import apply_confirmed_balances
    stats["confirmed_balance_adjustments"] = apply_confirmed_balances(con)
    return stats
