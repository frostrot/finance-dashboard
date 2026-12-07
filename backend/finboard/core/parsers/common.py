"""Shared field extraction: amounts, dates, counterparties, network references."""
import datetime as dt
import re

NUM = r"([\d,]+(?:\.\d+)?)"
CUR = r"(INR|Rs\.?|₹|USD|\$|[A-Z]{3})"


def money(s):
    return float(str(s).replace(",", "").rstrip("."))


def clean(text):
    text = re.sub(r"<(script|style).*?</\1>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>|</p>|</tr>|</div>|</td>", " \n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&#8377;", "₹").replace("&rsquo;", "'")
            .replace("&lt;", "<").replace("&gt;", ">").replace(" ", " ").replace("&copy;", "©"))
    return re.sub(r"[ \t]+", " ", text)


def flat(text):
    return re.sub(r"\s+", " ", clean(text)).strip()


def cur_code(c):
    c = c.upper().rstrip(".")
    return "INR" if c in ("INR", "RS", "₹") else "USD" if c in ("USD", "$") else c


# ---------------------------------------------------------------- dates
MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE_PATS = [
    (r"(\d{1,2})[-/ ]?([A-Za-z]{3})[a-z]*[-/ ,]*(\d{4}|\d{2})\b", "dmy_txt"),  # 26Aug19, 07-DEC-2023, 11 JUL 2026
    (r"([A-Za-z]{3})[a-z]* (\d{1,2}),? (\d{4})", "mdy_txt"),                  # Nov 29, 2026
    (r"(\d{4})-(\d{2})-(\d{2})", "ymd"),
    (r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})\b", "dmy"),                 # 29-11-2026, 29/11/26
]


def parse_date(s, near=None, window=45):
    for pat, kind in _DATE_PATS:
        for m in re.finditer(pat, s):
            try:
                g = m.groups()
                if kind == "dmy_txt":
                    d, mo, y = int(g[0]), MON[g[1][:3].lower()], int(g[2])
                elif kind == "mdy_txt":
                    mo, d, y = MON[g[0][:3].lower()], int(g[1]), int(g[2])
                elif kind == "dmy":
                    d, mo, y = int(g[0]), int(g[1]), int(g[2])
                else:
                    y, mo, d = int(g[0]), int(g[1]), int(g[2])
                y += 2000 if y < 100 else 0
                out = dt.date(y, mo, d)
                if near is None or abs((out - near).days) <= window:
                    return out
            except (KeyError, ValueError):
                continue
    return None


# ---------------------------------------------------------------- counterparty cleanup
CHANNEL = {"UPI", "NEFT", "IMPS", "RTGS", "MMT", "INF", "IFT", "P2A", "P2M", "MB", "IB", "MOB", "BIL", "BRN", "ONL", "PCD"}


def counterparty(info):
    """'UPI/P2M/533412/Swiggy Limi/ICICI Ban' -> 'Swiggy Limi'; 'NEFT/MB/AXMB0000000/Jane Doe/THE DE' -> 'Jane Doe'."""
    if not info:
        return None
    s = info.strip(" .-:")
    m = re.match(r"(?i)ACH[- ](?:DR|CR)[- ](.+)", s)
    if m:
        return m.group(1).strip()[:60]
    if re.match(r"(?i)ATM", s):
        return "ATM withdrawal"
    if "/" in s and re.match(r"(?i)(UPI|IMPS|NEFT|RTGS|MMT|INF|IFT|BIL|BRN)\b", s):
        parts = [p.strip() for p in s.split("/") if p.strip()]
        for p in parts:
            if p.upper() in CHANNEL or re.search(r"\d{5,}", p) or re.fullmatch(r"(?i)AX\w*MB\w*", p):
                continue
            return re.sub(r"\s+", " ", p)[:60]
    return re.sub(r"\s+", " ", s)[:60]



BOILER = re.compile(r"\s(?:Use your Debit|If you haven|If not done|For any concerns|Please SMS|To immediately|Always open|"
                    r"Should you wish|Call \d|Call us|In case you|Regards|To check your|This is an? (?:auto|system)[- ]?generated|"
                    r"If you are not the intended|Always You First|Team [A-Z]+ ?[A-Z]* Bank|(?:please )?contact our)", re.I)


_RRN = [   # UPI / IMPS: 12-digit RRN assigned by NPCI, identical in the alert, the statement and the UPI app receipt
    r"\b(?:UPI|IMPS)[/ -](?:[A-Z0-9]{2,4}[/ -])?(\d{12})\b",                     # UPI/P2M/600000000001/..., IMPS/P2A/...
    r"\bUPI(?:\s*(?:Ref(?:erence)?|txn|transaction)?\.?\s*(?:No|ID|Id)?\.?)?\s*[:#-]?\s*(\d{12})\b",  # UPI Ref No 6000.., UPI:6000..
    r"\b(?:RRN|IMPS Ref(?:erence)?(?: No)?\.?|Ref(?:erence)? No\.?)\s*[:#-]?\s*(\d{12})\b",
]
_UTR = r"\b(?:NEFT|RTGS)[/ -](?:[A-Z]{2}[/ -])?([A-Z]{4}[A-Z0-9]{8,18})\b"   # NEFT/RTGS UTR: bank code + digits


def txn_ref(text):
    """The payment network's reference for a bank transaction (UPI/IMPS RRN or NEFT/RTGS UTR), or None.
    It is the only identifier that every source of the same transfer shares, so it is the primary merge key."""
    if not text:
        return None
    for p in _RRN:
        m = re.search(p, text, re.I)
        if m:
            return m.group(1)
    m = re.search(_UTR, text)
    if m and sum(ch.isdigit() for ch in m.group(1)) >= 6:
        return m.group(1).upper()
    return None


def trim_core(s):
    """Transaction sentence only: bank footers mention 'insurance', 'bill desk' etc. and would poison categories."""
    return BOILER.split(s or "", 1)[0][:300]
