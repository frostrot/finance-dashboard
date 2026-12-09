"""Gmail housekeeping: every money-related mail gets the 'Finance' label (+ a type sub-label) and leaves the inbox.
Nothing is deleted. OTP / login mails stay in the inbox for 2 days, then are archived too.
Runs every tick for mailboxes with "organize": true (labels are Gmail's own, so this is fully reversible)."""
import datetime as dt
import email
import email.utils
import imaplib
import json
import re

from ..core.config import ROOT
from ..store.pipeline import get_state, set_state
from ..core import secrets
from .gmail import _hdr, candidate_uids, classify_uids, mailboxes

# Fast path only: mail from these is finance without reading it. Anything else is judged by content (core.mailclass),
# so a bank or fintech that is not listed here is still caught. Per-user additions: config gmail.extra_senders.
FINANCE_DOMAINS = [
    "bank.in", "axisbankmail", "nse.co.in", "bseindia.in", "bseindia.com", "cdslstatement.com", "nsdl.com", "sbmbank.co.in",
    "quant.in", "motilaloswal.com", "icicipruamc.com", "axismf.com", "linkintime.co.in", "etradefinancial.com", "paytmbank.com",
    "utimf.com", "yesbank.email", "maxlifeinsurance", "axismaxlife", "experian", "cibil.com", "royalsundaram.in", "quicko.com",
    "insight.gov.in", "proxyvote.com", "jioblackrock", "nps", "protean",
    # banks & cards
    "icicibank.com", "axisbank.com", "idfcfirstbank.com", "idfcbank.com", "hdfcbank.com", "hdfcbank.net", "sbi.co.in",
    "sbicard.com", "kotak.com", "yesbank.in", "indusind.com", "aubank.in", "federalbank.co.in", "rblbank.com", "americanexpress.com",
    "sc.com", "hsbc.co.in", "citibank.co.in", "dcbbank.com", "bankofbaroda.co.in", "pnb.co.in", "canarabank.com", "unionbankofindia.co.in",
    "onecard.app", "slice.it", "sliceit.com", "jupiter.money", "fi.money",
    # payments
    "cred.club", "paytm.com", "phonepe.com", "amazonpay.in", "billdesk.com", "razorpay.com", "npci.org.in",
    # investing
    "groww.in", "zerodha.com", "zerodha.net", "upstox.com", "angelone.in", "dhan.co", "indmoney.com", "vestedfinance.com",
    "etrade.com", "morganstanley.com", "shareworks.com", "fidelity.com", "precize.in", "camsonline.com", "kfintech.com",
    "mfcentral.com", "nsdl.co.in", "cdslindia.co.in", "cdslindia.com", "nseindia.com", "bseindia.com", "smallcase.com",
    "coindcx.com", "wazirx.com", "binance.com", "liquiloans.com", "lendenclub.com", "goldenpi.com", "wintwealth.com",
    "jiobl.com", "jioblackrock.com", "amfiindia.com", "protean-tech.in", "npscra.nsdl.co.in",
    # tax, insurance, retirement
    "incometax.gov.in", "epfindia.gov.in", "licindia.in", "policybazaar.com", "acko.com", "hdfcergo.com",
    "icicilombard.com", "starhealth.in", "nivabupa.com", "careinsurance.com", "digitinsurance.com",
]

# Bills, insurance, receipts: (sender domain, subject filter or None = everything from that sender)
BILLS = [
    ("tataskyhelp.com", None), ("tata-sky.in", None), ("tataplay.com", None), ("billdesk.in", None), ("sbigeneral.in", None),
    ("libertyinsurance.in", None), ("bhartiaxa.com", None), ("shriramtravelinsurance.in", None), ("licindia.in", None),
    ("jio.com", r"payment|bill|invoice|receipt"), ("airtel.in", r"payment|bill|invoice|receipt"),
    ("irctc.co.in", r"refund|payment"), ("swiggy.in", r"refund|payment"), ("zomato.com", r"refund|payment"),
    ("amazon.in", r"refund|payment|invoice"), ("flipkart.com", r"refund|invoice"), ("1mg.com", r"invoice|refund"),
    ("uber.com", r"receipt|refund"), ("olacabs.com", r"invoice|receipt"), ("makemytrip.com", r"refund|invoice|payment"),
    ("bescom", None), ("tatapower", r"bill|payment"), ("excitel", r"bill|payment|invoice"),
]

SECURITY = re.compile(r"OTP|one[- ]time password|verification code|login|log-in|signed in|new device|password|authori[sz]e|security alert", re.I)
STATEMENT = re.compile(r"statement|bill (?:is |has been )?generated|\bCAS\b|contract note|capital gain|holding|portfolio summary|annual|e-?statement|form 16|26AS|AIS", re.I)
TRANSACTION = re.compile(r"debit|credit|transaction|spent|payment|paid|received|refund|allot|order|executed|SIP|redemption|"
                         r"switch|demat|contribution|notification from axis|alert|deposit|withdraw|purchase|premium|EMI|bill", re.I)


def classify(subject):
    if SECURITY.search(subject):
        return "Security"
    if STATEMENT.search(subject):
        return "Statements"
    if TRANSACTION.search(subject):
        return "Transactions"
    return "Updates"


def _q(label):
    return '"' + label.replace('"', '') + '"'


def organize_box(con, box):
    user = box["user"]
    pw = secrets.get(secrets.GMAIL, user)
    if not pw:
        return "no app password"
    M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=120)
    M.login(user, pw)
    for lab in ("Finance", "Finance/Transactions", "Finance/Statements", "Finance/Security", "Finance/Updates", "Finance/Bills and Insurance"):
        M.create(_q(lab))                       # no-op error if it exists
    M.select('"[Gmail]/All Mail"')              # read-write: we only add/remove labels
    k = f"organize_last_uid:{user}"
    last = int(get_state(con, k, 0) or 0)
    stats = label_uids(con, M, user, candidate_uids(M, last), cursor=k)
    stats.update(_bills(con, M, user))
    M.logout()
    return stats


def label_uids(con, M, user, uids, cursor=None):
    """Classify `uids` by content (core.mailclass), label the money-related ones and archive them."""
    stats = {"labelled": 0, "archived": 0, "kept_in_inbox": 0}
    now = dt.datetime.now(dt.timezone.utc)
    pending_security = json.loads(get_state(con, f"organize_security:{user}", "[]"))
    for chunk in (uids[i:i + 200] for i in range(0, len(uids), 200)):
        hits = classify_uids(M, chunk)
        groups = {}
        for uid, (sender, subject, date) in hits.items():
            if any(d in sender for d, _ in BILLS):
                continue                         # bills/receipts senders get their own label in _bills()
            kind = classify(subject)
            try:
                age = now - email.utils.parsedate_to_datetime(date)
            except Exception:
                age = dt.timedelta(days=99)
            archive = kind != "Security" or age > dt.timedelta(days=2)
            if kind == "Security" and not archive:
                pending_security.append(uid)
                stats["kept_in_inbox"] += 1
            groups.setdefault((kind, archive), []).append(uid)
        for (kind, archive), ids in groups.items():
            s = ",".join(map(str, ids))
            M.uid("STORE", s, "+X-GM-LABELS", f"(Finance {_q('Finance/' + kind)})")
            stats["labelled"] += len(ids)
            if archive:
                M.uid("STORE", s, "-X-GM-LABELS", "(\\Inbox)")
                stats["archived"] += len(ids)
        if cursor:
            set_state(con, cursor, max(chunk))
        con.commit()
    # archive OTP/login mails once they are 2 days old
    if pending_security:
        old = [u for u in pending_security]
        typ, msgs = M.uid("FETCH", ",".join(map(str, old)), "(UID BODY.PEEK[HEADER.FIELDS (DATE)])")
        still = []
        for item in msgs:
            if isinstance(item, tuple):
                uid = int(re.search(rb"UID (\d+)", item[0]).group(1))
                try:
                    age = now - email.utils.parsedate_to_datetime(email.message_from_bytes(item[1]).get("Date"))
                except Exception:
                    age = dt.timedelta(days=99)
                if age > dt.timedelta(days=2):
                    M.uid("STORE", str(uid), "-X-GM-LABELS", "(\\Inbox)")
                    stats["archived"] += 1
                else:
                    still.append(uid)
        pending_security = still
    set_state(con, f"organize_security:{user}", json.dumps(pending_security))
    con.commit()
    return stats


def _bills(con, M, user):
    """Bills, insurance, receipts from non-bank senders (BILLS rules)."""
    stats = {}
    kb = f"organize_bills_uid:{user}"
    lastb = int(get_state(con, kb, 0) or 0)
    qb = "from:(" + " OR ".join(d for d, _ in BILLS) + ")"
    typ, data = M.uid("SEARCH", None, f"UID {lastb + 1}:*", "X-GM-RAW", f'"{qb}"')
    ub = sorted(int(u) for u in data[0].split() if int(u) > lastb)
    for chunk in (ub[i:i + 200] for i in range(0, len(ub), 200)):
        typ, msgs = M.uid("FETCH", ",".join(map(str, chunk)), "(UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
        hit = []
        for item in msgs:
            if not isinstance(item, tuple):
                continue
            msg = email.message_from_bytes(item[1])
            frm, subj = _hdr(msg.get("From")).lower(), _hdr(msg.get("Subject"))
            rule = next(((d, rx) for d, rx in BILLS if d in frm), None)
            if rule and (rule[1] is None or re.search(rule[1], subj, re.I)) and not SECURITY.search(subj):
                hit.append(int(re.search(rb"UID (\d+)", item[0]).group(1)))
        if hit:
            ids = ",".join(map(str, hit))
            M.uid("STORE", ids, "+X-GM-LABELS", f"(Finance {_q('Finance/Bills and Insurance')})")
            M.uid("STORE", ids, "-X-GM-LABELS", "(\\Inbox)")
            stats["bills"] = stats.get("bills", 0) + len(hit)
        set_state(con, kb, max(chunk))
        con.commit()
    return stats


def rescan(con, days):
    """Label money-related mail from the last `days` that was missed (cursor untouched). Never deletes anything."""
    since = dt.date.today() - dt.timedelta(days=int(days))
    out = {}
    for box in mailboxes():
        if not box.get("organize", box.get("label") == "me"):
            continue
        pw = secrets.get(secrets.GMAIL, box["user"])
        if not pw:
            out[box["label"]] = "no app password"
            continue
        M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=120)
        M.login(box["user"], pw)
        M.select('"[Gmail]/All Mail"')
        typ, data = M.uid("SEARCH", "X-GM-RAW", f'"-label:Finance after:{since.strftime('%Y/%m/%d')}"')
        out[box["label"]] = label_uids(con, M, box["user"], sorted(int(u) for u in data[0].split()))
        M.logout()
    return out


def run(con):
    out = {}
    for box in mailboxes():
        if box.get("organize", box.get("label") == "me"):
            try:
                out[box["label"]] = organize_box(con, box)
            except Exception as e:
                out[box["label"]] = f"error: {e}"
    return out


def filters_xml(path):
    """Gmail Settings > Filters > Import: routes mail instantly instead of within 5 minutes."""
    ents = []
    frm = " OR ".join(FINANCE_DOMAINS)
    ents.append(("from:(" + frm + ")", "-{OTP \"verification code\" \"one time password\"}", "Finance", True))
    xml = ["<?xml version='1.0' encoding='UTF-8'?>",
           "<feed xmlns='http://www.w3.org/2005/Atom' xmlns:apps='http://schemas.google.com/apps/2006'>",
           "<title>Mail Filters</title>"]
    for frm_q, neg, label, archive in ents:
        xml += ["<entry><category term='filter'></category><title>Mail Filter</title><content></content>",
                f"<apps:property name='hasTheWord' value='{frm_q}'/>",
                f"<apps:property name='doesNotHaveTheWord' value='{neg.replace(chr(34), '&quot;')}'/>",
                f"<apps:property name='label' value='{label}'/>",
                f"<apps:property name='shouldArchive' value='{str(archive).lower()}'/>",
                "<apps:property name='sizeOperator' value='s_sl'/><apps:property name='sizeUnit' value='s_smb'/>",
                "</entry>"]
    xml.append("</feed>")
    path.write_text("\n".join(xml))
    return path
