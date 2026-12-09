"""Mask personal details in a captured message so its *format* can be shown, shared or turned into a parser.

What is kept: the wording, punctuation, sender and the shape of every number (each digit becomes 9, so "Rs.1,250.00
debited from A/c XX1234 on 09-12-26" becomes "Rs.9,999.99 debited from A/c XX9999 on 99-99-99"). That is exactly what
a parser needs. What goes: every digit (amounts, account/card/reference numbers, dates, phone numbers, Aadhaar),
email addresses, UPI ids, PANs, URL paths and queries, names after a salutation or a payee word ("Dear", "to", "from",
"Name:"), and any word from `private_words` (the person's own names and payees from config.json, see `config_words`).

Masking errs on the side of hiding: a merchant after "to" is masked too. It is a display aid, not a guarantee, so the
masked text is still the person's data and stays on their machine unless they choose to share it.
"""
import html
import re

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
VPA = re.compile(r"\b[A-Za-z0-9._-]{2,}@[A-Za-z][A-Za-z0-9]{1,}\b")
PAN = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
URL = re.compile(r"\b(https?://[^/\s?#]+)[^\s]*", re.I)
FIELD = re.compile(r"\b(name|customer name|account holder|nominee|dob|date of birth|aadhaa?r|pan|address|mobile|"
                   r"email|e-mail)(\s*[:\-]\s*)([^,;\n|]+)", re.I)
SALUTE = re.compile(r"\b(Dear|Hi|Hello|Mr\.?|Mrs\.?|Ms\.?|Shri|Smt\.?)(\s+)((?:[A-Z][A-Za-z.'-]*\s?){1,4})")
# a payee: two to five words in CAPITALS (UPI/NEFT style) or Title Case right after "to", "from", "by", "VPA", ...
# Institutions ("HDFC BANK", "Axis Bank") are kept: they are format, and the sender names them anyway.
PAYEE = re.compile(r"\b((?i:to|from|by|for|vpa|info[:\-]?|beneficiary|payee|remitter))([ \t]*\n?[ \t]*)"
                   r"((?:[A-Z][A-Z.'&-]*[ \t]){0,4}[A-Z][A-Z.'&-]+|(?:[A-Z][a-z'-]+[ \t]){1,3}[A-Z][a-z'-]+)(?='s\b|\b)")
_INSTITUTION = re.compile(r"\b(bank|card|account|a/c|ltd|limited|pvt|securities|mutual|fund|amc|insurance|finance|"
                          r"broking|capital|payments?|wallet|exchange|depository|nse|bse|cdsl|nsdl|cams|kfin\w*|epfo?|"
                          r"nps|upi|neft|imps|rtgs|customer|team|statement)\b", re.I)
_GENERIC = re.compile(r"(customer|sir|madam|investor|member|cardholder|card ?member|user|valued|client|subscriber|"
                      r"account ?holder|team|all)\b", re.I)
_word = r"[A-Za-z][A-Za-z.'-]*"


# banking vocabulary that may appear in a config pattern but is format, not a person
_VOCAB = {"neft", "imps", "upi", "rtgs", "ach", "nach", "ecs", "sal", "salary", "bank", "credit", "debit", "transfer",
          "card", "atm", "pos", "inr", "ref", "sip", "emi", "ltd", "pvt", "limited", "info", "payment", "account",
          "the", "and", "for", "from", "self", "own", "mutual", "fund", "india", "via", "bil", "onl"}


def config_words(cfg):
    """Literal words in config.json that may name people: self_patterns, category_rules patterns, investor names.
    Regex syntax and banking vocabulary are dropped; words of 3+ letters are kept."""
    texts = list(cfg.get("self_patterns") or [])
    texts += [r.get("pattern", "") for r in cfg.get("category_rules") or [] if isinstance(r, dict)]
    texts += [a.get("investor", "") for a in (cfg.get("gmail") or {}).get("accounts") or [] if isinstance(a, dict)]
    out = set()
    for t in texts:
        for w in re.findall(_word, re.sub(r"\\[A-Za-z]|[\^$()\[\]{}|*+?]", " ", str(t or ""))):
            w = w.strip(".'-")
            if len(w) >= 3 and w.lower() not in _VOCAB:
                out.add(w)
    return out


def _payee(m):
    """A name after a payee word, unless it is an institution. One capitalised word counts only on its own line
    ("To\nJANE"), since "to SWIGGY" inline is a merchant more often than a person."""
    name, sep = m.group(3), m.group(2)
    if _INSTITUTION.search(name) or (" " not in name.strip() and "\n" not in sep):
        return m.group(0)
    return f"{m.group(1)}{sep}<name>" + ("'" if name.endswith("'") else "")


def mask(text, private_words=()):
    """The text with personal details replaced by placeholders; see the module docstring."""
    if not text:
        return text or ""
    t = URL.sub(lambda m: m.group(1) + ("/…" if len(m.group(0)) > len(m.group(1)) else ""), str(text))
    t = EMAIL.sub("<email>", t)
    t = VPA.sub("<upi-id>", t)
    t = PAN.sub("<PAN>", t)
    t = FIELD.sub(lambda m: f"{m.group(1)}{m.group(2)}<{m.group(1).lower().replace(' ', '-')}>", t)
    t = SALUTE.sub(lambda m: m.group(0) if _GENERIC.match(m.group(3)) else
                   f"{m.group(1)}{m.group(2)}<name>" + (" " if m.group(3).endswith(" ") else ""), t)
    t = PAYEE.sub(_payee, t)
    for w in sorted(private_words, key=len, reverse=True):
        t = re.sub(rf"(?<![A-Za-z]){re.escape(w)}(?![A-Za-z])", "<name>", t, flags=re.I)
    t = re.sub(r"<name>(?:\s+<name>)+", "<name>", t)
    return re.sub(r"\d", "9", t)


def readable(body):
    """A message body as the text parsers see it: entities unescaped (also double-escaped HTML), head, comments,
    scripts and tags removed, blank lines collapsed."""
    t = str(body or "")
    for _ in range(6):
        u = html.unescape(t)
        if u == t:
            break
        t = u
    if "<" in t and re.search(r"<\s*(html|body|div|p|br|table|td)\b", t, re.I):
        from .parsers.common import clean
        t = re.sub(r"<head\b.*?</head>|<!--.*?-->|<!DOCTYPE[^>]*>", " ", t, flags=re.S | re.I)
        t = clean(t)
    t = "\n".join(ln.strip() for ln in t.splitlines())
    return re.sub(r"\n{2,}", "\n", t).strip()


def template(text, private_words=()):
    """A grouping key for messages of the same format: masked, whitespace collapsed, digit runs as one 9."""
    t = re.sub(r"\s+", " ", mask(text, private_words)).strip()
    return re.sub(r"9[9,.]*9|9", "9", t)
