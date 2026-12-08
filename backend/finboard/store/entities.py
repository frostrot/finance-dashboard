"""Dimension lookups: free text from a source -> stable integer ids (accounts, instruments, merchants, categories).

Everything is get-or-create on a natural key, so ids survive rebuilds. Personal facts (display names, who owns an
account, merchant aliases) come from config.json, never from code."""
import re

from ..core.config import load_config


def P(x):
    """Rupees -> integer paise (exact)."""
    return None if x is None else int(round(float(x) * 100))


def R(p):
    return None if p is None else p / 100.0


def cfg():
    return load_config()


# ---------------------------------------------------------------- institutions and accounts
def inst_slug(name):
    """Canonical institution spelling: 'IDFC FIRST Bank Ltd.' and 'IDFC First' -> 'idfc first'."""
    s = re.sub(r"[^a-z0-9& ]", " ", (name or "unknown").lower())
    s = re.sub(r"\b(bank|banking|ltd|limited|card|cards|credit|co|corp|the|of)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip() or "unknown"


def institution(con, name, kind="other"):
    """Institution id through institution_alias (keyed on the canonical slug), so spelling never splits it."""
    name = (name or "Unknown").strip()
    slug = inst_slug(name)
    r = con.execute("SELECT institution_id FROM institution_alias WHERE alias=?", (slug,)).fetchone()
    if r:
        return r[0]
    con.execute("INSERT OR IGNORE INTO institution(name, kind) VALUES(?,?)", (name, kind))
    iid = con.execute("SELECT id FROM institution WHERE name=?", (name,)).fetchone()[0]
    con.execute("INSERT OR IGNORE INTO institution_alias(alias, institution_id) VALUES(?,?)", (slug, iid))
    return iid


_LABEL = re.compile(r"^(?P<inst>.*?)\s+(?P<t>Bank|CC)\s+xx(?P<l4>\S+)$")


def _config_name(con, c, label, l4):
    """Display name from config accounts.names: by label, else by last4 only when no other account shares it."""
    names = (c.get("accounts") or {}).get("names") or {}
    if label in names:
        return names[label]
    if l4 and l4 in names:
        clash = con.execute("SELECT COUNT(DISTINCT institution_id) FROM account WHERE last4=? AND type IN ('bank','card')", (l4,)).fetchone()[0]
        if clash <= 1:
            return names[l4]
    return None


def account(con, label, type_hint=None):
    """Parser account label ('Axis Bank xx1234', 'IDFC First CC xx1234') -> account id. Identity: (type, canonical
    institution, last4). Two labels that config accounts.names gives the same display name are one account (e.g. two
    cards on one statement)."""
    label = (label or "Unknown").strip()
    r = con.execute("SELECT account_id FROM account_alias WHERE alias=?", (label,)).fetchone()
    if r:
        return r[0]
    c = cfg()
    m = _LABEL.match(label)
    if m:
        inst, typ, l4 = m["inst"], ("card" if m["t"] == "CC" else "bank"), m["l4"]
        iid = institution(con, inst, "bank")
        islug = con.execute("SELECT alias FROM institution_alias WHERE institution_id=? ORDER BY rowid LIMIT 1", (iid,)).fetchone()[0]
        key = f"{typ}:{islug}:{l4}"
    else:                                    # a display name from config, or a free label
        typ = type_hint or ("card" if re.search(r"\bCC\b|card", label, re.I) else "bank")
        key, iid, l4 = f"{typ}:{label.lower()}", None, None
    name = _config_name(con, c, label, l4) or label
    if name != label:                        # config says this label is an account we already know
        r = con.execute("SELECT account_id FROM account_alias WHERE alias=?", (name,)).fetchone()
        if r:
            con.execute("INSERT OR IGNORE INTO account_alias(alias, account_id) VALUES(?,?)", (label, r[0]))
            return r[0]
    con.execute("INSERT OR IGNORE INTO account(key, institution_id, type, name, last4, status) VALUES(?,?,?,?,?,'unconfirmed')",
                (key, iid, typ, name, l4))
    aid = con.execute("SELECT id FROM account WHERE key=?", (key,)).fetchone()[0]
    con.execute("INSERT OR IGNORE INTO account_alias(alias, account_id) VALUES(?,?)", (label, aid))
    if name != label:
        con.execute("INSERT OR IGNORE INTO account_alias(alias, account_id) VALUES(?,?)", (name, aid))
    return aid


PLATFORM_TYPE = {"Mutual Funds": "mf_platform", "Stocks": "broker", "US Stocks": "broker", "Unlisted": "broker",
                 "Gold": "broker", "Crypto": "crypto", "EPF": "epf", "NPS": "nps", "PPF": "ppf", "P2P Lending": "p2p"}
INST_KIND = {"mf_platform": "broker", "broker": "broker", "crypto": "crypto_exchange", "epf": "govt", "nps": "govt",
             "ppf": "bank", "p2p": "p2p"}


def platform_account(con, platform, asset_class=None):
    """Investment platform name ('Zerodha Coin', 'EPFO') -> account id (type from the asset class)."""
    if not platform:
        return None
    platform = platform.strip()
    r = con.execute("SELECT account_id FROM account_alias WHERE alias=?", ("platform:" + platform,)).fetchone()
    if r:
        return r[0]
    from ..core import investors
    typ = PLATFORM_TYPE.get(asset_class or "", "other")
    key = f"platform:{platform.lower()}"
    base, inv = investors.split(platform)                 # 'Groww (Jane)': Jane's holdings at Groww
    iid = institution(con, re.sub(r"\s*\(.*\)$", "", base or platform), INST_KIND.get(typ, "other"))
    con.execute("INSERT OR IGNORE INTO account(key, institution_id, type, name, status, investor) VALUES(?,?,?,?,'confirmed',?)",
                (key, iid, typ, platform, inv))
    aid = con.execute("SELECT id FROM account WHERE key=?", (key,)).fetchone()[0]
    con.execute("INSERT OR IGNORE INTO account_alias(alias, account_id) VALUES(?,?)", ("platform:" + platform, aid))
    return aid


def account_name(con, aid):
    r = con.execute("SELECT name FROM account WHERE id=?", (aid,)).fetchone()
    return r[0] if r else None


# ---------------------------------------------------------------- instruments
DEFAULT_PROVIDER = {"Stocks": "yahoo", "US Stocks": "yahoo_usd", "Crypto": "crypto", "Mutual Funds": "mfapi",
                    "Gold": "ibja", "PPF": "ppf", "EPF": "epf", "NPS": "cost", "P2P Lending": "cost", "Unlisted": "manual"}


def sub_class(asset_class, name):
    n = (name or "").lower()
    if asset_class == "Mutual Funds":
        if re.search(r"liquid|overnight|money market|gilt|debt|bond|duration|credit risk|banking & psu|corporate", n):
            return "debt"
        if re.search(r"gold|silver", n):
            return "gold"
        if re.search(r"nasdaq|s&p|us |u\.s\.|international|global|overseas|world", n):
            return "international"
        if re.search(r"hybrid|balanced|arbitrage|asset allocation|multi asset|equity savings", n):
            return "hybrid"
        return "equity"
    return {"Stocks": "equity", "Unlisted": "equity", "US Stocks": "international", "Crypto": "crypto", "Gold": "gold",
            "EPF": "retirement", "NPS": "retirement", "PPF": "retirement", "P2P Lending": "debt"}.get(asset_class, "other")


def is_liquid(name):
    pat = ((cfg().get("analytics") or {}).get("liquid_name_pattern")) or r"liquid|overnight|money market|arbitrage"
    return int(bool(re.search(pat, name or "", re.I)))


def find_instrument(con, name=None, isin=None):
    """Instrument id by ISIN, then by any name alias; None if unknown."""
    if isin:
        r = con.execute("SELECT id FROM instrument WHERE isin=?", (isin,)).fetchone() or \
            con.execute("SELECT instrument_id FROM instrument_alias WHERE alias=?", (isin,)).fetchone()
        if r:
            return r[0]
    if name:
        r = con.execute("SELECT instrument_id FROM instrument_alias WHERE alias=?", (name.strip(),)).fetchone()
        if r:
            return r[0]
    return None


def instrument(con, name, asset_class=None, provider=None, symbol=None, isin=None, amfi=None, currency=None):
    """Instrument name/ISIN -> id. Identity is `key` (ISIN when known, else amfi:<code>, else <class>:<name>); names
    are aliases. Existing rows only gain missing identifiers."""
    name = name.strip()
    iid = find_instrument(con, name, isin)
    if iid is None and amfi:
        r = con.execute("SELECT id FROM instrument WHERE amfi_code=?", (str(amfi),)).fetchone()
        iid = r[0] if r else None
    if iid is None:
        cls = asset_class or "Stocks"
        key = isin or (f"amfi:{amfi}" if amfi else f"{cls}:{name}")
        r = con.execute("SELECT id FROM instrument WHERE key=?", (key,)).fetchone()
        if r:
            iid = r[0]
        else:
            prov = provider or DEFAULT_PROVIDER.get(cls, "manual")
            sym = symbol if symbol is not None else (f"{name}.NS" if cls == "Stocks" else (name if cls in ("US Stocks", "Crypto") else None))
            cur = con.execute("""INSERT INTO instrument(key, name, asset_class, sub_class, isin, amfi_code, symbol, provider, currency, liquid)
                                 VALUES(?,?,?,?,?,?,?,?,?,?)""",
                              (key, name, cls, sub_class(cls, name), isin or None, str(amfi) if amfi else None, sym, prov, currency or "INR",
                               is_liquid(name) if cls == "Mutual Funds" else 0))
            iid = cur.lastrowid
    else:
        for col, v in (("amfi_code", amfi), ("symbol", symbol), ("provider", provider)):
            if v:
                con.execute(f"UPDATE instrument SET {col}=? WHERE id=? AND ({col} IS NULL OR {col}='')", (str(v), iid))
        if isin and not con.execute("SELECT 1 FROM instrument WHERE isin=?", (isin,)).fetchone():
            con.execute("UPDATE instrument SET isin=? WHERE id=? AND (isin IS NULL OR isin='')", (isin, iid))
    con.execute("INSERT OR IGNORE INTO instrument_alias(alias, instrument_id, kind) VALUES(?,?,'name')", (name, iid))
    if isin:
        con.execute("INSERT OR IGNORE INTO instrument_alias(alias, instrument_id, kind) VALUES(?,?,'isin')", (isin, iid))
    return iid


def instrument_row(con, iid):
    return con.execute("SELECT * FROM instrument WHERE id=?", (iid,)).fetchone()




# ---------------------------------------------------------------- merchants
_SUFFIX = re.compile(r"\b(PVT|PRIVATE|LTD|LIMITED|LLP|INDIA|IN|COM|CO|INC|TECHNOLOGIES|TECHNOLOGY|SERVICES|SERVICE|RETAIL|"
                     r"ONLINE|PAYMENTS?|SOLUTIONS|ENTERPRISES?)\b", re.I)


def merchant_key(raw):
    """Normalised alias key: upper-case words, no digits, refs, punctuation or company suffixes."""
    s = (raw or "").upper()
    s = re.sub(r"[\w.-]+@[\w]+", " ", s)                  # VPA handles
    s = re.sub(r"\b\w*\d\w*\b", " ", s)                    # refs, order numbers, terminal ids
    s = re.sub(r"[^A-Z& ]", " ", s)
    s = _SUFFIX.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def _merchant_row(con, key, name, vpa=None):
    con.execute("INSERT OR IGNORE INTO merchant(key, name, vpa) VALUES(?,?,?)", (key, name, vpa))
    return con.execute("SELECT id FROM merchant WHERE key=?", (key,)).fetchone()[0]


def merchant(con, raw, vpa=None):
    """Counterparty -> merchant id. Identity: a config merchant_aliases name, else the UPI handle (so two people with
    the same name stay distinct), else the normalised name. Raw spellings are recorded as aliases."""
    if not (raw and raw.strip()) and not vpa:
        return None
    raw = (raw or vpa).strip()
    key = merchant_key(raw) or raw.upper()[:60]
    for name, pats in ((cfg().get("merchant_aliases") or {}).items()):
        if name.startswith("_"):
            continue
        if any(re.search(p, raw, re.I) or re.search(p, key, re.I) for p in ([pats] if isinstance(pats, str) else pats)):
            mid = _merchant_row(con, f"name:{merchant_key(name) or name.upper()}", name)
            con.execute("INSERT OR IGNORE INTO merchant_alias(alias, merchant_id) VALUES(?,?)", (key, mid))
            return mid
    if vpa:
        return _merchant_row(con, f"vpa:{vpa.lower()}", " ".join(key.split(" ")[:4]).title() or vpa, vpa.lower())
    r = con.execute("SELECT merchant_id FROM merchant_alias WHERE alias=?", (key,)).fetchone()
    if r:
        return r[0]
    mid = _merchant_row(con, f"name:{key}", " ".join(key.split(" ")[:4]).title() or raw[:60])
    con.execute("INSERT OR IGNORE INTO merchant_alias(alias, merchant_id) VALUES(?,?)", (key, mid))
    return mid


VPA = re.compile(r"\b([\w.-]{2,}@[a-z][a-z0-9]{1,15})\b", re.I)


def vpa_of(*texts):
    for t in texts:
        m = VPA.search(t or "")
        if m and not re.search(r"\.(com|in|net|org)$", m.group(1), re.I):
            return m.group(1).lower()
    return None


# ---------------------------------------------------------------- categories
def category(con, name, kind):
    """Category name -> id (a category the defaults don't know lands in the kind's fallback group)."""
    if not name:
        return None
    r = con.execute("SELECT id FROM category WHERE name=? AND parent_id IS NOT NULL", (name,)).fetchone()
    if r:
        return r[0]
    from .schema import FALLBACK_GROUP
    g = con.execute("SELECT id FROM category WHERE name=? AND parent_id IS NULL", (FALLBACK_GROUP.get(kind, "Other spending"),)).fetchone()[0]
    con.execute("INSERT INTO category(name, parent_id, kind, essential, sort) VALUES(?,?,?,0,9999)", (name, g, kind))
    return con.execute("SELECT id FROM category WHERE name=? AND parent_id IS NOT NULL", (name,)).fetchone()[0]


def apply_category_config(con):
    """config.json analytics.spend_groups / income_groups (group -> [categories]) and essential_groups re-parent the
    tree on every resolve; user groups win over defaults."""
    a = cfg().get("analytics") or {}
    for key, kind in (("spend_groups", "spend"), ("income_groups", "income")):
        for group, cats in (a.get(key) or {}).items():
            if group.startswith("_"):
                continue
            con.execute("INSERT OR IGNORE INTO category(name, parent_id, kind, essential, sort) VALUES(?,?,?,0,5000)", (group, None, kind))
            gid = con.execute("SELECT id FROM category WHERE name=? AND parent_id IS NULL", (group,)).fetchone()[0]
            for c in cats:
                cid = category(con, c, kind)
                con.execute("UPDATE category SET parent_id=? WHERE id=?", (gid, cid))
    ess = a.get("essential_groups")
    if ess is not None:
        con.execute("UPDATE category SET essential=0 WHERE parent_id IS NULL")
        for g in ess:
            con.execute("UPDATE category SET essential=1 WHERE parent_id IS NULL AND name=?", (g,))


# ---------------------------------------------------------------- payment rail
def rail(account_type, *texts):
    if account_type == "card":
        return "card"
    t = " ".join(x or "" for x in texts).upper()
    for code, pat in (("nach", r"\bNACH\b|\bACH[- ]?D|\bECS\b|AUTOPAY|E-?MANDATE"), ("upi", r"\bUPI\b|\bVPA\b|@\w+"),
                      ("imps", r"\bIMPS\b|\bMMT\b|\bP2A\b"), ("neft", r"\bNEFT\b"), ("rtgs", r"\bRTGS\b"),
                      ("atm", r"\bATM\b|CASH WDL|\bCWDR\b|CASH WITHDRAWAL"), ("cheque", r"\bCHQ\b|CHEQUE|\bCLG\b")):
        if re.search(pat, t):
            return code
    return "other"
