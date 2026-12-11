"""Is this email about your money? Decided from sender *and* content, never from a fixed list of senders.

A new bank, card, broker or fintech partner must work on day one without a code change. So a mail counts as finance
when enough independent signals agree:

    sender     names a bank/broker (also when glued into the domain: "xyzbank.com", "abccards.in"), or carries
               finance words (bank, cards, securities, insurance, mutual fund, depository, tax ...)
    identifier a masked account / card / folio number ("XX1234", "**1234", "ending 1234", "A/c")
    amount     "INR 1,234.00", "Rs. 500", "₹ 99"
    terms      statement / alert / due / debit / credit / allotment wording, in the subject or the body

Known finance domains (organize.FINANCE_DOMAINS) and config "gmail.extra_senders" are a fast path, not the gate.
Config "gmail.ignore_senders" opts a sender out.
"""
import re

from .parsers.common import flat
from .parsers.institutions import BANKS, BROKERS

# split names glued to a finance word inside a domain: "dcbbank" -> "dcb bank", "sbicard" -> "sbi card"
_GLUE = re.compile(r"(bank|cards?|securities|broking|insurance|finserv|mutualfund)", re.I)
FIN_SENDER = re.compile(r"\b(bank|cards?|securities|broking|stock ?broking|mutual ?fund|mutualfund|amc|insurance|assurance|"
                        r"finserv|financial|cams\w*|kfin\w*|cdsl\w*|nsdl|depository|nps\w*|epfo?|pfm|incometax|"
                        r"credit ?cards?|wealth|demat)\b", re.I)
MASKED = re.compile(r"(?:\bX{2,}|\bx{2,}|\*{2,}|#)\s?-?\d{2,6}\b|\bending (?:with |in )?\*?\d{2,4}\b|\bA/[Cc]\b|\bAcct\b|"
                    r"\bfolio (?:no\.?|number)\b|\bPRAN\b|\bUAN\b|\bDP ?ID\b|\bclient (?:id|code)\b", re.I)
AMOUNT = re.compile(r"(?:\bINR|\bRs\.?|₹)\s?[\d,]+(?:\.\d+)?", re.I)
TERMS = re.compile(r"credit card|debit card|forex card|amount due|payment due|minimum (?:amount )?due|total (?:amount )?due|"
                   r"bill (?:is |has been )?generated|statement of account|account statement|card statement|e-?statement|"
                   r"consolidated account statement|\bCAS\b|contract note|debited|credited|available balance|avl\.? ?bal|"
                   r"transaction (?:alert|amount|of)|\bspent\b|units? allot|allotment|redemption|\bSIP\b|\bNAV\b|demat|"
                   r"\bNEFT\b|\bIMPS\b|\bRTGS\b|\bUPI\b|\bNACH\b|auto-?debit|mandate|\bEMI\b|premium (?:due|paid|receipt)|"
                   r"policy (?:no|number)|interest (?:credited|certificate)|fixed deposit|recurring deposit|dividend|"
                   r"refund (?:of|initiated|processed)|tax (?:deducted|credit)|form 16|26AS", re.I)
PROMO = re.compile(r"\boffer|save up to|\d+% off|\boff on\b|cashback|pre-?approved|lifetime free|apply now|upgrade awaits|"
                   r"webinar|newsletter|\bsale\b|exclusive|win |rewards? await|limited time|top picks|price drops", re.I)
# cheap subject/sender hint: only these get their body downloaded when the sender alone does not decide
MAYBE = re.compile(r"card|bank|bill|statement|payment|paid|\bpay\b|INR|\bRs\b|₹|account|a/c|\bdue\b|transaction|debit|credit|"
                   r"refund|invoice|receipt|policy|premium|loan|emi|\bsip\b|fund|demat|folio|tax|salary|wallet|upi|"
                   r"allot|trade|order|contract|deposit|withdraw|balance|nps|epf|pran|alert", re.I)


def sender_text(sender):
    """'DCB Bank <alerts@dcbbank.com>' -> 'dcb bank alerts dcb bank com'. Display name + domain, glued names split."""
    s = (sender or "").lower()
    m = re.search(r"([\w.+-]+)@([\w.-]+)", s)
    name = s.split("<")[0] if "<" in s else ""
    dom = (m.group(2) if m else s).replace(".", " ").replace("-", " ")
    dom = _GLUE.sub(r" \1 ", dom)
    return re.sub(r"\s+", " ", f"{name} {dom}").strip()


def sender_institution(sender):
    """Bank or broker named by the sender (display name or domain), or None."""
    hay = sender_text(sender)
    return next((v for k, v in {**BANKS, **BROKERS}.items() if re.search(k, hay)), None)


_PERSONAL_DOMAINS = re.compile(r"@(?:gmail|googlemail|yahoo|ymail|outlook|hotmail|live|msn|icloud|me|aol|proton|protonmail|"
                               r"rediffmail|zoho)\.", re.I)
_REPLY = re.compile(r"^\s*(?:re|fwd?|aw|tr)\s*:", re.I)
_BULK = re.compile(r"newsletter|digest|marketing|promo|offers?@|deals@|news@|nl@|mailer\d*\.|\bweekly\b", re.I)


def _human_or_bulk(sender, subject):
    return bool(_PERSONAL_DOMAINS.search(sender or "") or _REPLY.search(subject or "") or _BULK.search(sender or ""))


def _listed(sender, entries):
    s = (sender or "").lower()
    return any(e and e.lower() in s for e in entries or [])


def signals(sender, subject, body=""):
    text = (subject or "") + " \n " + flat(body or "")[:4000]
    return {
        "institution": bool(sender_institution(sender)),
        "fin_sender": bool(FIN_SENDER.search(sender_text(sender))),
        "identifier": bool(MASKED.search(text)),
        "amount": bool(AMOUNT.search(text)),
        "subject_terms": bool(TERMS.search(subject or "")),
        "body_terms": bool(TERMS.search(flat(body or "")[:4000])),
        "promo": bool(PROMO.search(subject or "")),
    }


def is_finance(sender, subject, body="", known=(), extra=(), ignore=()):
    """True when the mail is about money. `known`/`extra` are domain hints that decide on their own; `ignore` vetoes."""
    if _listed(sender, ignore):
        return False
    if _listed(sender, known) or _listed(sender, extra):
        return True
    s = signals(sender, subject, body)
    if s["institution"] or s["fin_sender"]:
        return True                      # mail from a bank/broker/insurer is kept (alerts, statements and its updates)
    if _human_or_bulk(sender, subject):
        return False                     # a conversation with a person, or a newsletter, is never auto-filed by content
    score = s["identifier"] + s["amount"] + s["subject_terms"] + s["body_terms"]
    if s["promo"] and not s["identifier"]:
        score -= 2                       # "Save up to Rs. 30,000 on flights" is not your money
    # unknown sender: needs two kinds of evidence, one of them specific (a masked number or finance wording)
    return score >= 2 and (s["identifier"] or s["subject_terms"] or s["body_terms"])


def decided_by_header(sender, subject, known=(), extra=(), ignore=()):
    """'yes' / 'no' from sender + subject alone, or 'body' when the body must be read to decide."""
    if _listed(sender, ignore):
        return "no"
    if is_finance(sender, subject, "", known, extra, ignore):
        return "yes"
    return "body" if MAYBE.search(subject or "") or MAYBE.search(sender_text(sender)) else "no"


# ---------------------------------------------------------------- SMS
# DLT business headers: 'AX-AXISBK-S', 'JD-ICICIT', 'VM-HDFCBK-T', or a bare 6-character code. Phone numbers and
# e-mail handles are people: their chats are never read for money content.
_DLT = re.compile(r"^(?:[A-Z]{2}-)?([A-Z0-9]{3,9})(?:-[A-Z])?$", re.I)
_SMS_OTP = re.compile(r"\bOTP\b|one[- ]time password|verification code|\bcode is\b|do not share", re.I)


def sms_header(handle):
    """'AX-AXISBK-S' -> 'AXISBK'; None for a person (phone number, e-mail address)."""
    h = (handle or "").strip()
    if not h or h.startswith("+") or "@" in h or re.fullmatch(r"\d{8,}", h):
        return None
    m = _DLT.match(h)
    return m.group(1).upper() if m else None


def sms_skip_reason(handle, body):
    """Why an SMS is not finance (None when it is): 'person', 'no text', 'otp', 'offer' or 'no finance wording'."""
    if not sms_header(handle):
        return "person"
    if not body:
        return "no text"
    if _SMS_OTP.search(body):
        return "otp"
    ident, amt, terms = bool(MASKED.search(body)), bool(AMOUNT.search(body)), bool(TERMS.search(body))
    if PROMO.search(body) and not ident:
        return "offer"
    return None if (terms and (ident or amt)) or (ident and amt) else "no finance wording"


def is_finance_sms(handle, body):
    """Business SMS about money, judged by content: an amount or masked account/card number plus finance wording,
    or both an amount and a masked number. OTPs and offers without an account reference are not."""
    return sms_skip_reason(handle, body) is None


def sender_header_words(header):
    """'DCBBNK' -> 'dcb bnk', 'ACMECRD' -> 'acme crd': split the institution name from a DLT bank/card suffix."""
    h = (header or "").lower()
    return re.sub(r"(bnk|bank|bk|crd|card|cards|fin|mf|amc|sec)$", r" \1", h)
