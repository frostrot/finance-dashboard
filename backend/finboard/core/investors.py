"""Whose money: one ledger can hold the investments of more than one person.

The person running finboard is investor None. Anyone else is declared in config only, on the mailbox their mail
arrives in: gmail.accounts[] = {"user": ..., "label": ..., "investor": "<display name>"}. Nothing in code names a
person.

Another investor's holdings live in their own accounts (account.investor; platform accounts are named
"<platform> (<investor>)"). Statements are authoritative only for the person they belong to, so one person's CAS,
depository statement or tradebook never corrects, removes or adjusts another person's trades. Trades with no account
belong to investor None.
"""
import re

from .config import load_config


def _boxes():
    g = load_config().get("gmail") or {}
    return [b for b in (g.get("accounts") or []) if isinstance(b, dict)]


def names():
    """Configured investor names (never includes the user)."""
    return sorted({b["investor"].strip() for b in _boxes() if (b.get("investor") or "").strip()})


def of_mailbox(label):
    """Mailbox label -> investor name, or None (the user's own mailbox, or an unknown one)."""
    if not label:
        return None
    return next(((b.get("investor") or "").strip() or None for b in _boxes() if b.get("label") == label), None)


def of_email(address):
    """An email address printed in a statement (a CAS lists the investor's registered email) -> investor name or None."""
    a = (address or "").strip().lower()
    if not a:
        return None
    return next(((b.get("investor") or "").strip() or None for b in _boxes() if (b.get("user") or "").lower() == a), None)


def split(platform):
    """'Groww (Jane)' -> ('Groww', 'Jane') when Jane is a configured investor; otherwise (platform, None)."""
    if not platform:
        return platform, None
    for n in names():
        suffix = f" ({n})"
        if platform.endswith(suffix):
            return platform[:-len(suffix)].strip() or None, n
    return platform, None


def tag(platform, investor):
    """Platform name as stored for this investor. The user's platforms are unchanged; another investor's get their
    name appended, and an unknown platform becomes 'Unknown (<investor>)' so the holding never lands on the user."""
    if not investor:
        return platform
    base, already = split(platform)
    if already == investor:
        return platform
    return f"{(base or 'Unknown').strip()} ({investor})"


def account_scope(investor, alias="a"):
    """SQL condition (on an account row `alias`, possibly NULL from a LEFT JOIN) selecting the investor's accounts."""
    if investor:
        return f"{alias}.investor = ?", (investor,)
    return f"{alias}.investor IS NULL", ()


def same(a, b):
    return (a or None) == (b or None)


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")


def of_pan(pan):
    """A PAN printed in a document -> investor name, or None. Each investor's PAN is kept in the secret store (core/secrets,
    service finboard-cas) as `id:<mailbox label>_pan` (or `id:<investor name, lower case>_pan`); the user's own is `pan`."""
    if not pan:
        return None
    from . import secrets
    for b in _boxes():
        inv = (b.get("investor") or "").strip()
        if not inv:
            continue
        for key in sorted({f"id:{b.get('label') or inv.lower()}_pan", f"id:{inv.lower()}_pan"}):
            v = secrets.get(secrets.CAS, key)
            if v and v.strip().upper() == pan.upper():
                return inv
    return None


def from_text(text):
    """The first configured investor whose mailbox address or PAN appears in a document's text, else None."""
    for m in _EMAIL.finditer(text or ""):
        inv = of_email(m.group(0))
        if inv:
            return inv
    for m in _PAN.finditer(text or ""):
        inv = of_pan(m.group(0))
        if inv:
            return inv
    return None
