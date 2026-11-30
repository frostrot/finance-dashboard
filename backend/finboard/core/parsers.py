"""Email -> structured records.

Bank/card parsing extracts fields independently (amount+direction, account, date, counterparty, balance) because
banks reword alerts every year or two; the field patterns below cover every Axis/ICICI/IDFC variant seen 2019-2026.
Investment parsers are per-source (CDSL demat, Zerodha Coin, KFintech/CAMS, NPS, generic broker mails).
Each parser returns a list of dicts, or [] -> the 'unparsed' queue on the dashboard."""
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


# ---------------------------------------------------------------- bank account alerts (field extraction)
_AMT_DIR = [
    r"(?:INR|Rs\.?)\s?" + NUM + r"\s+(?:has been |was |is )?(debited|credited)",
    r"(?:is|has been|was)\s+(debited|credited)\s+(?:with|by|for)\s+(?:INR|Rs\.?)\s?" + NUM,
    r"\b(debited|credited)\s+(?:with|by|for)\s+(?:INR|Rs\.?)\s?" + NUM,
    r"^(Debit|Credit) INR " + NUM + r" Axis Bank A/c",                     # Axis SMS (2025+)
    # generic wordings used by most other Indian banks
    r"\b(debited|credited)\s+(?:with\s+|by\s+|for\s+)?(?:INR|Rs\.?|₹)\s?" + NUM,        # "A/C X1234 Debited INR 500.00"
    r"\b(Sent|Received|Paid|Withdrawn|Deposited)\s+(?:INR|Rs\.?|₹)\s?" + NUM,           # "Sent Rs.500.00 from ... AC X1234"
    r"(?:INR|Rs\.?|₹)\s?" + NUM + r"\s+(?:has been |was )?(sent|received|paid|withdrawn|deposited|transferred)\b",
]
_DEBIT_WORDS = ("debited", "debit", "sent", "paid", "withdrawn", "transferred")
_INFO = [
    r"Info\s?[:\-]\s?(.+?)(?:\.\s(?:Avl|Avbl|Available|For any|Call|To check|Please|Should|If|Chk)|\sUse your|\sIf you|\sCall\s|\sChk Bal|\.?\s*$)",
    r"\bIST (?:at|by|for) (.+?)(?:\.\s(?:Avl|Avbl|Available|For|Call|To check|Please|Should)|\sIf you|\.?\s*$)",
    r"\d{2}:\d{2}:\d{2} (?:at|by) (.+?)(?:\.\s(?:Avl|Avbl|Available|For|Call|Please|Should)|\.?\s*$)",
    r"towards (.+?)(?:\.\s|\sNew Bal|$)",
    r";\s*(.+?) credited",
    r"\d\d:\d\d:\d\d,? ((?:UPI|NEFT|IMPS|RTGS|ACH)[/-]\S+(?: \S+)*?)(?= Not you| Not You| WhatsApp| Avl| Call|\.|$)",
    r"\d\d-\d\d-\d\d \d\d:\d\d:\d\d (.+?)(?= WhatsApp| Not You| Avl|$)",      # Axis SMS (2025+)
    r"IST ((?:UPI|NEFT|IMPS|IFT|ACH|RTGS|MMT)[/-].+?)(?= - Axis| Not| Chk|\. |$)",
    # generic: "... to VPA name@bank on ...", "-Transferred to MR X.", "from ACME LTD on 05-01-26"
    r"\b(?:to|from)\s+(?:VPA\s+)?([\w.@&' -]{3,40}?)(?=\s+on\s+\d|\s*\(|\s+Ref|\s+UPI|\.\s|\.$|$)",
    r"Ref:\s?(.+?)\s?\.\s?View bal",
    r"debited from A/c no\.? XX\d+ on \+?(.+?) \d\d-\d\d-\d{4}",                 # debit card
]
_BAL = r"(?:Avbl\.? Bal|Avl\.? Bal|Avail\.? Bal|A/c bal|Available balance|New Bal|Closing Balance)[:\-.]?\s*(?:is\s)?(?:INR|Rs\.?|₹)\s?" + NUM


BOILER = re.compile(r"\s(?:Use your Debit|If you haven|If not done|For any concerns|Please SMS|To immediately|Always open|"
                    r"Should you wish|Call \d|Call us|In case you|Regards|To check your)", re.I)


def trim_core(s):
    """Transaction sentence only: bank footers mention 'insurance', 'bill desk' etc. and would poison categories."""
    return BOILER.split(s or "", 1)[0][:300]


def bank_alert(bank, subject, text, received):
    if re.search(r"declined|failed|OTP|one time password|login|security question|beneficiary", subject + text[:200], re.I):
        return []
    amt = direction = None
    for i, p in enumerate(_AMT_DIR):
        m = re.search(p, text, re.I)
        if m:
            a, d = (m.group(1), m.group(2)) if (i == 0 or i == len(_AMT_DIR) - 1) else (m.group(2), m.group(1))
            amt, direction = money(a), "debit" if d.lower() in _DEBIT_WORDS else "credit"
            break
    if amt is None:
        return []
    acct = re.search(r"(?:a/c|acct|\bac)(?:ount)?(?: no\.?)?\s*(?:[X*x]+|\.\.+)?\s?(\d{3,})", text, re.I)
    when = parse_date(text[m.start():], received.date()) or received.date()
    info = None
    for p in _INFO:
        mm = re.search(p, text[m.start():], re.I)
        if mm:
            info = mm.group(1)
            break
    bal = re.search(_BAL, text, re.I)
    tm = re.search(r"(\d{2}):(\d{2}):(\d{2})", text[m.start():m.start() + 120])
    ts = dt.datetime.combine(when, dt.time(*map(int, tm.groups())) if tm else received.time())
    core = trim_core(text[m.start(): m.start() + 400])
    return [{"kind": "txn", "ts": ts.isoformat(), "account": f"{bank} Bank xx{acct.group(1)[-4:] if acct else '????'}",
             "account_type": "bank", "direction": direction, "amount": amt, "currency": "INR",
             "merchant": counterparty(info), "info": info, "balance_after": money(bal.group(1)) if bal else None,
             "core": core, "raw": text[:700]}]


# ---------------------------------------------------------------- credit cards
_CARD_SPEND = [
    # Axis SMS (late 2026): "Spent INR 1000.5 using Axis Bank Credit Card no. XX1234 on 01-01-26 10:00:00 IST at SHOP NAME."
    r"Spent (?P<cur>[A-Z]{3}) (?P<amt>[\d,.]+) using .*?Card no\.? XX(?P<l4>\d{4}) on (?P<d>\d\d-\d\d-\d\d) (?P<t>[\d:]{8}) IST at (?P<m>.+?)\.(?= Avl| |$)",
    # ICICI SMS: "Rs 12,345.67 spent on ICICI Bank Card XX1234 on 01-Jan-26 at MERCHANT. Avl Lmt"
    r"(?P<cur>Rs\.?|INR|[A-Z]{3}) ?(?P<amt>[\d,.]+) spent on ICICI Bank Card XX(?P<l4>\d{4}) on (?P<d>\d\d-\w{3}-\d\d) at (?P<m>.+?)\. Avl",
    # Axis SMS (2025+): "Spent Card no. XX1234 INR 250 01-01-26 10:00:00 FOOD APP Avl Lmt INR ..."
    r"Spent Card no\.? XX(?P<l4>\d{4}) (?P<cur>[A-Z]{3}) (?P<amt>[\d,.]+) (?P<d>\d\d-\d\d-\d\d) (?P<t>[\d:]{8}) (?P<m>.+?)(?= Avl| SMS BLOCK|$)",
    # Axis SMS: "Spent INR 500 Axis Bank Card no. XX1234 01-01-26 10:00:00 IST FOOD APP Avl Limit: INR 50000"
    r"Spent (?P<cur>[A-Z]{3}|Rs\.?) ?(?P<amt>[\d,.]+) Axis Bank Card no\.? XX(?P<l4>\d{4}) (?P<d>\d\d-\d\d-\d\d),? (?P<t>[\d:]{8})(?: IST)? (?P<m>.+?)(?= Avl| Not you|\.|$)",
    # ICICI SMS: "INR 500.00 spent using ICICI Bank Card XX1234 on 01-Jan-26 on SHOP NAME. Avl Limit: INR ..."
    r"(?P<cur>[A-Z]{3}|Rs\.?) ?(?P<amt>[\d,.]+) spent using ICICI Bank Card XX(?P<l4>\d{4}) on (?P<d>\d\d-[A-Za-z]{3}-\d\d) on (?P<m>.+?)\. Avl",
    # Axis: "using your (credit )?card no. XX1234 for INR 500.00 at SHOP NAME on 01-01-2026 10:00:00"
    r"[Cc]ard no\.? XX(?P<l4>\d{4}) for (?P<cur>[A-Z]{3}|Rs\.?) (?P<amt>[\d,.]+) at (?P<m>.+?) on (?P<d>[\d-]+)(?: (?P<t>[\d:]+))?",
    # IDFC: "INR 100.00 spent on your IDFC FIRST Bank Credit Card ending XX1234 at SHOP NAME on 01-JAN-2026 at 10:00 AM"
    r"(?P<cur>[A-Z]{3}|Rs\.?) (?P<amt>[\d,.]+) spent on your .*?Card ending (?:with )?XX(?P<l4>\d{4})\.? at (?P<m>.+?) on (?P<d>\d{1,2}[- ][A-Za-z]{3}[- ]\d{4})",
    # ICICI: "Credit Card XX1234 has been used for a transaction of USD 40.00 on Jan 01, 2026 at 10:00:00. Info: SHOP NAME."
    r"Card XX(?P<l4>\d{4}) has been used for a transaction of (?P<cur>[A-Z]{3}) (?P<amt>[\d,.]+) on (?P<d>[A-Za-z]{3} \d{1,2}, \d{4})(?: at (?P<t>[\d:]+))?\. Info: (?P<m>.+?)\. The",
]
_CARD_SPEND += [
    # generic issuer wordings, amount first: "Rs.500.00 spent on HDFC Bank Card x1234 at AMAZON on 2026-01-05:10:00:00",
    # "INR 500.00 spent on your SBI Credit Card ending 1234 at AMAZON on 05/01/26", "... used at MERCHANT on DATE"
    r"(?P<cur>Rs\.?|INR|₹|[A-Z]{3}) ?(?P<amt>[\d,]+(?:\.\d+)?) (?:was |has been )?(?:spent|used|debited)(?: on| using| at| via| from)?(?: your)? .{0,40}?Card\s*(?:ending(?: with)?|no\.?|x+|X+|\*+)\s?[xX*]*(?P<l4>\d{4}) (?:at|on|towards) (?P<m>.+?) on (?P<d>[\w/:,-]+(?: \d{1,2},? \d{4})?)",
    # card + date before merchant: "INR 500.00 spent on Kotak Credit Card x1234 on 05-Jan-2026 at AMAZON"
    r"(?P<cur>Rs\.?|INR|₹|[A-Z]{3}) ?(?P<amt>[\d,]+(?:\.\d+)?) (?:was |has been )?(?:spent|used|debited)(?: on| using| at| via| from)?(?: your)? .{0,40}?Card\s*(?:ending(?: with)?|no\.?|x+|X+|\*+)\s?[xX*]*(?P<l4>\d{4}) on (?P<d>[\w/:-]+) at (?P<m>.+?)(?:\.\s|\. |\.$| Avl|$)",
]
_CARD_PAY = [
    r"(?:Rs|INR)\.? ?(?P<amt>[\d,.]+) (?:has been )?credited to .*?Credit Card (?:no\.? )?XX(?P<l4>\d{4})(?: on (?P<d>[\w-]+))?",
    r"payment of INR (?P<amt>[\d,.]+) towards your .*?Card XX(?P<l4>\d{4})(?: on (?P<d>\d{1,2} \w{3},? \d{4}))?",
    r"Payment of (?:Rs\.?|INR) ?(?P<amt>[\d,.]+) (?:was |has been )?received (?:on|towards) your .*?Card (?:ending (?:with )?|no\.? )?XX(?P<l4>\d{4})(?: (?:through [\w ]+ )?on (?P<d>[\w ,-]+?\d{2,4}))?",
    r"(?:payment|amount) of (?:Rs\.?|INR) ?(?P<amt>[\d,.]+) .*?credited to your .*?Card (?:ending|no\.?|XX) ?XX?(?P<l4>\d{4})",
]
_CARD_REFUND = r"(?:refund|reversal|credit|transaction) of ?(?:INR|Rs\.?) ?(?P<amt>[\d,.]+) (?:on your |.*?)Card (?:ending (?:with )?|no\.? )XX(?P<l4>\d{4})(?=.*(?:reversed|refund|credited))"


def card_alert(bank, subject, text, received):
    if re.search(r"declined|OTP|one time password|blocking|delivery|approved|application|dispatched", subject, re.I):
        return []
    for p in _CARD_SPEND:
        m = re.search(p, text)
        if m:
            g = m.groupdict()
            when = parse_date(g["d"], received.date(), 400) or received.date()
            t = dt.time(*map(int, g["t"].split(":")[:3])) if g.get("t") and g["t"].count(":") == 2 else received.time()
            return [{"kind": "txn", "ts": dt.datetime.combine(when, t).isoformat(), "account": f"{bank} CC xx{g['l4']}",
                     "account_type": "card", "direction": "debit", "amount": money(g["amt"]), "currency": cur_code(g["cur"]),
                     "merchant": g["m"].strip()[:60], "core": m.group(0), "raw": text[:700]}]
    for p in _CARD_PAY:
        m = re.search(p, text, re.I)
        if m:
            g = m.groupdict()
            when = parse_date(g.get("d") or "", received.date(), 60) or received.date()
            cb = re.search(r"cash ?back|last month spends|reward", text, re.I)
            return [{"kind": "txn", "ts": dt.datetime.combine(when, received.time()).isoformat(), "account": f"{bank} CC xx{g['l4']}",
                     "account_type": "card", "direction": "credit", "amount": money(g["amt"]), "currency": "INR",
                     "merchant": "Cashback" if cb else "Card payment",
                     "core": "cashback refund" if cb else "credit card payment received", "raw": text[:700]}]
    m = re.search(_CARD_REFUND, text, re.I)
    if m:
        return [{"kind": "txn", "ts": received.isoformat(), "account": f"{bank} CC xx{m.group('l4')}", "account_type": "card",
                 "direction": "credit", "amount": money(m.group("amt")), "currency": "INR", "merchant": "Refund",
                 "core": "refund", "raw": text[:700]}]
    return []


def card_statement(bank, subject, text, received):
    l4 = re.search(r"(?:XX+|ending (?:with )?X*)(\d{2,4})\b", subject + " " + text)
    pats = [
        r"Total Amount Due\s*(?:₹|Rs\.?|INR)\s?" + NUM,                                    # ICICI
        r"Payment Due Date \(DD-MM-YYYY\)\s*" + NUM + r"\s*(Dr|Cr)?",                       # Axis table
        r"Total Amount Due Rewards Earned Payment Due Date [\d/-]+ ₹?\s?" + NUM,            # IDFC table (old)
        r"Total Amount Due\s+" + NUM,                                                       # IDFC summary (new)
    ]
    for p in pats:
        m = re.search(p, text)
        if m:
            amt = money(m.group(1))
            if m.lastindex and m.lastindex >= 2 and m.group(2) == "Cr":
                amt = -amt
            return [{"kind": "card_statement", "bank": bank, "last4": l4.group(1) if l4 else "????",
                     "amount": amt, "ts": received.isoformat()}]
    return []


# sender/subject/statement text -> bank label (labels are what config.json "primary_accounts" keys refer to)
BANKS = {r"icici": "ICICI", r"axis(?!mf)": "Axis", r"idfc": "IDFC First", r"hdfc": "HDFC", r"\bsbi\b|sbicard|onlinesbi|state bank": "SBI",
         r"kotak": "Kotak", r"yes ?bank": "Yes", r"indusind": "IndusInd", r"\bbob\b|bank of baroda|bankofbaroda": "Bank of Baroda",
         r"\bpnb\b|punjab national": "PNB", r"canara": "Canara", r"union bank": "Union", r"federal": "Federal", r"\brbl\b": "RBL",
         r"\bau ?(small finance)?bank|aubank": "AU", r"\bsbm\b|sbmbank": "SBM", r"\bdcb\b": "DCB Niyo", r"standard chartered|\bsc\.com": "Standard Chartered",
         r"hsbc": "HSBC", r"citi": "Citi", r"american ?express|amex": "Amex", r"onecard|one card": "OneCard"}


# brokers / depository participants, as they appear in demat statements and contract notes
BROKERS = {r"zerodha": "Zerodha", r"groww|nextbillion": "Groww", r"upstox|rksv": "Upstox", r"angel": "Angel One", r"\bdhan\b|raise securities": "Dhan",
           r"icici securities|icicidirect": "ICICIdirect", r"hdfc securities": "HDFC Securities", r"kotak securities": "Kotak Securities",
           r"5 ?paisa": "5paisa", r"motilal": "Motilal Oswal", r"paytm money": "Paytm Money", r"indmoney|indstocks": "INDmoney",
           r"sharekhan": "Sharekhan", r"axis securities|axisdirect": "Axis Direct", r"sbicap|sbi securities": "SBI Securities", r"fyers": "Fyers"}
MF_PLATFORM = {"Zerodha": "Zerodha Coin"}            # a broker's MF product name, when it has its own


def broker_name(*texts):
    hay = " ".join(t for t in texts if t).lower()
    return next((v for k, v in BROKERS.items() if re.search(k, hay)), None)


def detect_bank(*texts):
    hay = " ".join(t for t in texts if t).lower()
    return next((v for k, v in BANKS.items() if re.search(k, hay)), None)


def _primary():
    """Your own savings account per bank, from config.json "primary_accounts" (used when an SMS only names the other party)."""
    try:
        from .config import load_config
        return load_config().get("primary_accounts", {})
    except SystemExit:
        return {}

_SMS_STATEMENT = [
    r"Card XX(?P<l4>\d{4}) bill due by .*?Total (?:Due|Amt): INR (?P<amt>[\d,.]+)",
    r"Card XX(?P<l4>\d{4}) is here .*?Total Due: INR (?P<amt>[\d,.]+)",
    r"Card XX(?P<l4>\d{4}) Statement is sent .*?Total of Rs (?P<amt>[\d,.]+)",
    r"Statement for your Axis Bank Credit Card XX(?P<l4>\d{4}) of INR (?P<amt>[\d,.]+) has been generated",
    r"Statement generated for .*?Credit Card no\. \*+(?P<l4>\d{4})\. Total amt\. due INR (?P<amt>[\d,.]+)",
]
SMS_NOISE = re.compile(r"fund transfer limit|e-?mandate|NACH debit towards .* (?:successfully processed|has been received|has been returned)|One-Time Password|\bOTP\b|"
                       r"declined|reported your Fund bal|credited to beneficiary|earned a total cash ?back|"
                       r"Pay Total Amount Due|is overdue|is due on|Pay min due|bill of INR .* is overdue|Fee Reversed|IGST Reversal|will be debited|is due on|"
                       r"mandate|registered successfully|e-?mandate|auto ?debit .* scheduled", re.I)


def parse_alert(sender, subject, body, received):
    bank = next((v for k, v in BANKS.items() if re.search(k, sender.lower())), None)
    if not bank:
        return []
    text = flat(body)
    if not subject:                                   # SMS
        for p in _SMS_STATEMENT:
            m = re.search(p, text, re.I)
            if m:
                return [{"kind": "card_statement", "bank": bank, "last4": m.group("l4"), "amount": money(m.group("amt")),
                         "ts": received.isoformat()}]
        m = re.search(r"AutoPay activation successful\. Txn amt: INR ([\d,.]+) Merchant: (.+?) Axis Bank Card no\.?:? XX(\d{4})", text, re.I)
        if m:
            return [{"kind": "mandate", "merchant": m.group(2).strip(), "amount": money(m.group(1)), "card": m.group(3),
                     "date": received.date().isoformat()}]
        m = re.search(r"NACH debit towards (.+?) for INR ([\d,.]+) .*?(successfully processed|has been received|has been returned) in A/c (?:no\.? )?XX(\d+)", text, re.I) \
            or re.search(r"NACH debit towards (.+?) for INR ([\d,.]+) .*?(has been returned)", text, re.I)
        if m:
            acct = m.group(4) if m.lastindex >= 4 else _primary().get(bank, "????")
            return [{"kind": "nach", "date": received.date().isoformat(), "account": f"{bank} Bank xx{acct[-4:]}",
                     "amount": money(m.group(2)), "merchant": m.group(1).strip()[:60], "returned": "returned" in m.group(3)}]
        m = re.search(r"Your NEFT txn with ref\. no\. \S+ for INR ([\d,.]+) is credited to beneficiary (.+?)(?:, A/c no\. XX\d+)? on (\d\d-\d\d-\d\d) at ([\d:]{8})", text, re.I)
        if m:          # outgoing NEFT: often the ONLY record of the debit
            when = dt.datetime.strptime(f"{m.group(3)} {m.group(4)}", "%d-%m-%y %H:%M:%S")
            # the 'A/c no.' in this SMS is the BENEFICIARY's account; the payer is always your own account at this bank
            return [{"kind": "txn", "ts": when.isoformat(), "account": f"{bank} Bank xx{_primary().get(bank, '????')}",
                     "account_type": "bank", "direction": "debit", "amount": money(m.group(1)), "currency": "INR",
                     "merchant": m.group(2).strip()[:60], "core": f"NEFT to {m.group(2)}", "raw": text[:400], "confirmation": True}]
        if SMS_NOISE.search(text):
            return [{"kind": "noise"}]
    if re.search(r"statement", subject, re.I) and re.search(r"card", subject + text[:300], re.I):
        return card_statement(bank, subject, text, received)
    if re.search(r"card", subject, re.I) or re.search(r"credit card|card no\.? XX|card ending|Bank Card", text[:400], re.I):
        out = card_alert(bank, subject, text, received)
        if out:
            return out
    return bank_alert(bank, subject, text, received)


# ---------------------------------------------------------------- investments
def cdsl_demat(subject, text, received):
    """'1 EXAMPLE LIMITED#NEW EQUITY SHARES ... INE000A01010 10.000 Debit 01/01/2026 10:00:00' (one row per line item)."""
    acct = re.search(r"Demat account ending with \*?(\d+)", text)
    out = []
    for m in re.finditer(r"(?:^|\s)\d{1,3} (?P<name>.+?) (?P<isin>INE[A-Z0-9]{9}) (?P<qty>[\d,]+(?:\.\d+)?) (?P<dir>Debit|Credit) (?P<d>\d\d/\d\d/\d{4})", text):
        out.append({"kind": "demat", "isin": m.group("isin"), "name": m.group("name").strip(), "units": money(m.group("qty")),
                    "direction": m.group("dir").lower(), "date": dt.datetime.strptime(m.group("d"), "%d/%m/%Y").date().isoformat(),
                    "demat": acct.group(1)[-4:] if acct else None})
    return out


def coin_allotment(text, received):
    """Layouts seen: 'Amount Units' (2020), 'Amount NAV Units' (mid-2020), 'Amount Stamp Duty NAV Units' (2020-07+)."""
    out = []
    for m in re.finditer(r"(\d{4}-\d\d-\d\d) (.+?) ([\d/]{4,}) Rs\. ([\d,.]+)((?: Rs\. [\d,.]+)?(?: [\d,.]+){1,2})(?= \d{4}-\d\d-\d\d| ©|$)", text):
        amount = money(m.group(4))
        nums = [money(x) for x in re.sub(r"Rs\. [\d,.]+", "", m.group(5)).split()]
        nav, units = (nums[0], nums[1]) if len(nums) == 2 else (None, nums[0])
        nav = nav or (amount / units if units else None)
        out.append({"kind": "mf", "date": m.group(1), "fund": m.group(2).strip(), "units": units, "amount": amount,
                    "nav": nav, "type": "Buy", "platform": "Zerodha Coin", "plan": "Direct" if "DIRECT" in m.group(2).upper() else None})
    return out


def coin_redemption(text, received):
    out = []
    body = text.split("Exit Load STT", 1)[-1]
    for m in re.finditer(r"([A-Z][\w &\-]+?Fund[\w &\-]*?) T\d ([\d.]+) ([\d.]+) Rs\. ([\d,.]+)", body):
        out.append({"kind": "mf", "date": received.date().isoformat(), "fund": m.group(1).strip(), "units": money(m.group(2)),
                    "nav": money(m.group(3)), "amount": money(m.group(4)), "type": "Sell", "platform": "Zerodha Coin",
                    "plan": "Direct" if "direct" in m.group(1).lower() else None})
    return out


def amc_sms(text, received):
    """UTI: 'thank you for your investment IN UTI Nifty 50 Index Fund Direct Plan Growth of Rs.17499.13 on 09/03/26'
    Motilal: 'Your purchase request dated 09/03/2026 in scheme Motilal Oswal ... - Direct Growth under the Folio No x for Rs. 4999.75 is processed'"""
    pats = [r"investment IN (?P<f>.+?) of Rs\.? ?(?P<a>[\d,.]+) on (?P<d>\d\d/\d\d/\d{2,4})",
            r"purchase request dated (?P<d>\d\d/\d\d/\d{4}) in scheme (?P<f>.+?) under the Folio No \S+ for Rs\.? ?(?P<a>[\d,.]+) is processed"]
    for p in pats:
        m = re.search(p, text, re.I)
        if m:
            d = m.group("d")
            d = dt.datetime.strptime(d, "%d/%m/%Y" if len(d) == 10 else "%d/%m/%y").date().isoformat()
            return [{"kind": "mf", "date": d, "fund": m.group("f").strip(), "amount": money(m.group("a")), "units": None, "nav": None,
                     "type": "Buy", "platform": "AMC SMS", "plan": "Direct" if "direct" in m.group("f").lower() else None}]
    if re.search(r"received your subscription|Units will be allotted", text, re.I):
        return [{"kind": "noise"}]
    return []


def coin_v3(text, received):
    """Coin 3.0 (2026+): 'Purchase confirmation Fund Amount PARAG PARIKH FLEXI CAP FUND - DIRECT PLAN GROWTH Folio no.: 17441577, NAV: 93.01 ₹19999.0 215.026'"""
    out = []
    for m in re.finditer(r"(Purchase|Redemption|SIP)[^.]*? (?:Fund Amount )?([A-Z][A-Z0-9 &\-]+?FUND[A-Z0-9 &\-]*?) Folio no\.?: ?[\d/]+, NAV: ?([\d,.]+) ₹([\d,.]+) ([\d,.]+)", text):
        out.append({"kind": "mf", "date": received.date().isoformat(), "fund": m.group(2).strip(), "nav": money(m.group(3)),
                    "amount": money(m.group(4)), "units": money(m.group(5)), "type": "Sell" if m.group(1) == "Redemption" else "Buy",
                    "platform": "Zerodha Coin", "plan": "Direct" if "DIRECT" in m.group(2) else None})
    return out


def wazirx(subject, text, received):
    """Exchange order mails. A pair trade (e.g. DOGE/USDT) moves TWO assets: the base is bought/sold and the quote
    asset is spent/received. Both legs are recorded; INR value comes from the quote amount at that day's rate."""
    d = received.date().isoformat()
    m = re.search(r"Your (Buy|Sell) order for (\w+)/(\w+) has been executed.*?Volume ([\d.]+) \w+ Average Price ([\d.]+) \w+(?: Trade value ([\d.]+))?", text)
    if m:
        side, base, quote = m.group(1), m.group(2).upper(), m.group(3).upper()
        units, px = money(m.group(4)), money(m.group(5))
        value = money(m.group(6)) if m.group(6) else units * px
        cur = "INR" if quote == "INR" else "USD" if quote in ("USDT", "USDC", "BUSD") else quote
        out = [{"kind": "trade", "date": d, "asset_class": "Crypto", "asset_hint": base, "type": side, "units": units,
                "price": px, "amount": value, "currency": cur, "platform": "WazirX"}]
        if quote != "INR":           # the quote asset is an asset too: it was spent (buy) or received (sell)
            out.append({"kind": "trade", "date": d, "asset_class": "Crypto", "asset_hint": quote,
                        "type": "Sell" if side == "Buy" else "Buy", "units": value, "price": None, "amount": None,
                        "currency": "INR", "platform": "WazirX", "leg_of": base})
        return out
    m = re.search(r"Success! (Buy|Sell) of ([\d.]+) (\w+) complete", subject)
    if m:
        px = re.search(r"Matched Price ([\d.]+) INR", text)
        got = re.search(r"You (?:Received|Paid) ([\d.]+) INR", text)
        units = money(m.group(2))
        price = money(px.group(1)) if px else None
        return [{"kind": "trade", "date": d, "asset_class": "Crypto", "asset_hint": m.group(3).upper(), "type": m.group(1),
                 "units": units, "price": price, "amount": money(got.group(1)) if got else (units * price if price else None),
                 "currency": "INR", "platform": "WazirX"}]
    return []


def kfin_cams(subject, text, received):
    out = []
    # KFin (Axis MF etc.): "SIP investment in Example Flexi Cap Fund ... Plan : Regular ... SIP Amount (Rs) : 5000.00 SIP Date : 01/01/2026"
    m = re.search(r"investment in (.+?) has been processed.*?Plan\s*:\s*(\w+).*?Amount \(Rs\)\s*:\s*([\d,.]+).*?Date\s*:\s*(\d\d/\d\d/\d{4})", text, re.I)
    if m:
        out.append({"kind": "mf", "date": dt.datetime.strptime(m.group(4), "%d/%m/%Y").date().isoformat(), "fund": m.group(1).strip(),
                    "plan": m.group(2), "amount": money(m.group(3)), "units": None, "nav": None, "type": "SIP", "platform": "KFintech"})
        return out
    # KFin switch: from A to B, amount, switch-out / switch-in dates -> Sell A + Buy B (units derived from NAV)
    m = re.search(r"switch your investment from (.+?) - (Regular|Direct)\b.*? to (.+?) - (Regular|Direct)\b.*?Amount \(Rs\):?\s*([\d,.]+).*?Switch-out date:\s*(\d\d/\d\d/\d{4}).*?Switch-in date:\s*(\d\d/\d\d/\d{4})", text, re.I)
    if m:
        f = lambda x: dt.datetime.strptime(x, "%d/%m/%Y").date().isoformat()
        amt = money(m.group(5))
        return [{"kind": "mf", "date": f(m.group(6)), "fund": m.group(1).strip(), "plan": m.group(2), "amount": amt, "units": None,
                 "nav": None, "type": "Sell", "platform": "KFintech (switch out)"},
                {"kind": "mf", "date": f(m.group(7)), "fund": m.group(3).strip(), "plan": m.group(4), "amount": amt, "units": None,
                 "nav": None, "type": "Buy", "platform": "KFintech (switch in)"}]
    # KFin lump sum: "Scheme : Example Mid Cap Fund Plan : Regular ... Amount (Rs) : 10000.00 Transaction date : 01/01/2026"
    m = re.search(r"Scheme\s*:\s*(.+?)\s+Plan\s*:\s*(\w+).*?Amount \(Rs\)\s*:\s*([\d,.]+)\s+Transaction date\s*:\s*(\d\d/\d\d/\d{4})", text, re.I)
    if m:
        return [{"kind": "mf", "date": dt.datetime.strptime(m.group(4), "%d/%m/%Y").date().isoformat(), "fund": m.group(1).strip(),
                 "plan": m.group(2), "amount": money(m.group(3)), "units": None, "nav": None,
                 "type": "Sell" if re.search(r"redemption|redeem", text[:400], re.I) else "Buy", "platform": "KFintech"}]
    # Generic RTA confirmation with units + NAV
    m = re.search(r"(?:Purchase|Redemption|SIP).*?(?:in|of|Scheme\s*:)\s*([A-Z][\w &\-]+?Fund[\w \-]*?)\s.*?Amount[^\d]{0,15}([\d,.]+).*?NAV[^\d]{0,15}([\d,.]+).*?Units[^\d]{0,15}([\d,.]+)", text, re.I)
    if m:
        out.append({"kind": "mf", "date": (parse_date(text, received.date(), 30) or received.date()).isoformat(), "fund": m.group(1).strip(),
                    "amount": money(m.group(2)), "nav": money(m.group(3)), "units": money(m.group(4)),
                    "type": "Sell" if re.search("redemption", subject + text[:300], re.I) else "Buy", "platform": "RTA",
                    "plan": "Direct" if re.search(r"direct", m.group(0), re.I) else None})
    return out


def nps(text, received):
    # official valuation (quarterly SMS): "Investment value in Tier I (PRAN XX1234) as on 31.03.2026 is Rs 1,00,000.00"
    m = re.search(r"Investment value in Tier I \(PRAN ?XX(\d+)\) as on (\d\d\.\d\d\.\d{2,4}) is Rs\.? ?([\d,.]+)", text)
    if m:
        d = m.group(2)
        d = dt.datetime.strptime(d, "%d.%m.%Y" if len(d) == 10 else "%d.%m.%y").date().isoformat()
        return [{"kind": "nps_value", "pran": m.group(1), "date": d, "value": money(m.group(3))}]
    # contribution SMS: "PRAN XX1234: Units for (JAN-2026) contribution of Rs.5,000.00 credited with NAV of 10/02/26"
    m = re.search(r"PRAN XX(\d+): Units for (?:\((\w{3}-\d{4})\)|(\w+)) contribution of Rs\.? ?([\d,.]+) credited with NAV of (\d\d/\d\d/\d\d)", text)
    if m:
        return [{"kind": "nps", "pran": m.group(1), "amount": money(m.group(4)),
                 "date": dt.datetime.strptime(m.group(5), "%d/%m/%y").date().isoformat(), "note": m.group(2) or m.group(3)}]
    # email: "credited for TIER1 in your PRAN XX1234 against Rs. 500.00 as Voluntary contribution on 01/01/2026"
    m = re.search(r"PRAN XX(\d+) against Rs\.? ?([\d,.]+) (?:as (\w+)(?: contribution)?|for ([A-Z]{3}-\d{4})) on (\d\d/\d\d/\d{4})", text)
    if not m:
        return []
    return [{"kind": "nps", "pran": m.group(1), "amount": money(m.group(2)),
             "date": dt.datetime.strptime(m.group(5), "%d/%m/%Y").date().isoformat(),
             "note": m.group(3) or m.group(4)}]


def epf(text, received):
    """EPFO SMS. Passbook update: balance per member ID (one ID per employer) + the month's contribution.
    Interest: annual credit + closing balance."""
    m = re.search(r"passbook balance against (\S+) is Rs\.? ?([\d,]+)/?-?\.? Contribution of Rs\.? ?([\d,]+)/?-? for due month (\w{3}-\d{2})", text)
    if m:
        member = re.sub(r"[^A-Za-z0-9*]", "", m.group(1))
        return [{"kind": "epf", "member": member[:5] + "…" + member[-4:], "date": received.date().isoformat(),
                 "balance": money(m.group(2)), "contribution": money(m.group(3)), "month": m.group(4)}]
    m = re.search(r"PF interest of ([\d,]+) for (\d{4}-\d{2}) credited.*?CB on (\d{2}[A-Z]{3}\d{4}) is ([\d,]+)", text, re.I)
    if m:
        cb_date = dt.datetime.strptime(m.group(3).title(), "%d%b%Y").date().isoformat()
        return [{"kind": "epf_interest", "date": received.date().isoformat(), "interest": money(m.group(1)), "fy": m.group(2),
                 "closing_balance": money(m.group(4)), "closing_date": cb_date}]
    return [{"kind": "noise"}] if re.search(r"OTP|password|linked by establishment|claim|youtube|eKYC|database", text, re.I) else []


PLATFORMS = {"groww": "Groww", "zerodha": "Zerodha", "indmoney": "INDmoney", "etrade": "E-Trade",
             "morganstanley": "E-Trade", "precize": "Precize", "coindcx": "CoinDCX", "wazirx": "WazirX",
             "binance": "Binance", "vested": "Vested"}
CRYPTO = {"BTC", "ETH", "USDT", "SOL", "MATIC", "XRP", "DOGE", "ADA", "BNB", "DOT", "AVAX", "LINK", "SHIB"}


def broker_generic(plat, subject, text, received):
    out = []
    d = (parse_date(text, received.date(), 30) or received.date()).isoformat()
    for m in re.finditer(r"(?i)\b(bought|sold|buy order|sell order|purchased)\b[^.]{0,40}?" + NUM +
                         r"\s*(?:shares?|qty|units?|quantity)?\s*(?:of\s+)?([A-Z][A-Z0-9&\-.]{1,20})"
                         r"[^.]{0,40}?(?:at|@|price)[^\d₹$]{0,10}(₹|Rs\.?|INR|\$|USD)?\s?" + NUM, text):
        side, units, sym, cur, px = m.group(1).lower(), money(m.group(2)), m.group(3).upper(), m.group(4) or "INR", money(m.group(5))
        cls = "Crypto" if sym in CRYPTO or plat in ("CoinDCX", "WazirX", "Binance") else \
              "US Stocks" if cur_code(cur) == "USD" else "Unlisted" if plat == "Precize" else "Stocks"
        out.append({"kind": "trade", "date": d, "asset_class": cls, "asset_hint": sym, "type": "Sell" if side.startswith("s") else "Buy",
                    "units": units, "price": px, "amount": units * px, "currency": cur_code(cur), "platform": plat})
    rsu = re.search(r"(?i)" + NUM + r"\s*shares?(?: of ([A-Z]{1,6}))?[^.]{0,30}(?:released|deposited|vested)", text)
    if not out and rsu and plat == "E-Trade":
        fmv = re.search(r"(?i)(?:FMV|fair market value|release price)[^\d$]{0,15}\$?\s?" + NUM, text)
        out.append({"kind": "trade", "date": d, "asset_class": "US Stocks", "asset_hint": rsu.group(2) or "QCOM", "type": "Buy",
                    "units": money(rsu.group(1)), "price": money(fmv.group(1)) if fmv else None, "amount": None,
                    "currency": "USD", "platform": plat})
    return out


def parse_invest(sender, subject, body, received):
    s = sender.lower()
    text = flat(body)
    if "cdslindia" in s and re.search(r"transactions in your demat", subject, re.I):
        return cdsl_demat(subject, text, received)
    if "coinmailer.zerodha" in s and re.search(r"allotment", subject, re.I):
        return coin_allotment(text, received)
    if "coinmailer.zerodha" in s and re.search(r"redemption", subject, re.I):
        return coin_redemption(text, received)
    if "noreply-coin@" in s and re.search(r"allotment", subject, re.I):
        return coin_v3(text, received)
    if ("kfintech" in s or "camsonline" in s) and re.search(r"confirm|transaction is successful|allot|switch", subject, re.I):
        return kfin_cams(subject, text, received)
    if "epfindia" in s or "epfo" in s:
        return epf(text, received)
    if "cra-alerts@nsdl" in s:
        return nps(text, received)
    if re.search(r"utimf|motilaloswal|amc", s):
        return amc_sms(text, received)
    if "wazirx" in s:
        return wazirx(subject, text, received)
    plat = next((v for k, v in PLATFORMS.items() if k in s), None)
    if plat:
        # Groww / INDmoney MF confirmations look like RTA mails
        if re.search(r"units? (?:have been )?allot|SIP .*(?:processed|success)|NAV", text, re.I):
            r = kfin_cams(subject, text, received)
            for x in r:
                x["platform"] = plat
            return r
        return broker_generic(plat, subject, text, received)
    return []


# ---------------------------------------------------------------- categorisation (merchant + transaction sentence only)
RULES = [
    ("card_payment", "Card Payments", r"credit card (?:bill|payment)|card payment|cc ?(?:bill|payment)|\bCRED\b|CRED ?Club|credclub|BBPS|ccpay|autopay.*card|payment received"),
    ("investment", "Investments", r"^BSE \||/BSE\b|axis .*(?:fund|oppo|opp\b)|/OGGP|/MCGP|/MCRG|IPPF|PPF|liquiloan|ndx p2p|lenden|groww|zerodha|indian ?cle|indian clearing|\bICCL\b|nse clearing|bse ?ltd|mutual fund|\bmf\b|coindcx|wazirx|binance|indmoney|vested|precize|\bPPF\b|\bnps\b|kfin|cams|bse star|nach.*fund|nextbillion|billionbrains"),
    ("income", "Salary", r"salary|sal cr|payroll|\bSAL-"),
    ("income", "Interest & Dividends", r"\bint\.? ?(?:pd|paid|cr)|interest|dividend|DIV\d|INTERIMDIV|FINALDIV|ACH-CR|\bdiv\b"),
    ("refund", "Refunds", r"refund|reversal|cashback|chargeback"),
    ("spend", "Food & Dining", r"swiggy|zomato|eatsure|domino|pizza|mcdonald|kfc|starbucks|cafe|restaurant|burger|chaayos|haldiram|bakery|dhaba|biryani"),
    ("spend", "Groceries", r"blinkit|zepto|bigbasket|instamart|dmart|grofers|jiomart|nature'?s basket|more retail|grocery|super ?market|kirana|milk|dairy"),
    ("spend", "Shopping", r"amazon|flipkar|myntra|ajio|nykaa|meesho|tata ?cliq|croma|reliance digital|decathlon|ikea|uniqlo|h&m|zara|lenskart|duty free|ultrahuman|apple"),
    ("spend", "Travel", r"uber|\bola\b|rapido|irctc|indian ra|makemytrip|goibibo|indigo|air ?india|vistara|akasa|cleartrip|yatra|airbnb|booking\.com|agoda|fastag|metro|redbus|ixigo"),
    ("spend", "Fuel", r"petrol|fuel|hpcl|bpcl|indian ?oil|iocl|\bshell\b|hp pay|filling"),
    ("spend", "Bills & Utilities", r"dreamplug|excitel|electricity|bescom|tata power|adani elec|water bill|\bgas\b|broadband|airtel|\bjio\b|vodafone|act fibernet|recharge|\bdth\b|tata play|billdesk"),
    ("spend", "Rent & Housing", r"\brent\b|nobroker|housing|maintenance|society|landlord"),
    ("spend", "Entertainment", r"netflix|prime video|hotstar|spotify|youtube|bookmyshow|\bpvr\b|inox|google play|steam|playstation|sony ?liv|zee5"),
    ("spend", "Health", r"pharm|apollo|medplus|1mg|netmeds|practo|hospital|clinic|diagnostic|cult\.?fit|\bgym\b"),
    ("spend", "Insurance", r"insurance|\blic\b|policybazaar|acko|hdfc ergo|icici lombard|star health"),
    ("spend", "Education", r"udemy|coursera|school|college|tuition|course|institute|univer|iiit"),
    ("spend", "EMI & Loans", r"\bemi\b|\bloan\b|bajaj fin|PRINCIPAL AMOUNT AMORTI|INTEREST AMOUNT AMORTI|amortization|EMI ?CONV"),
    ("spend", "Fees & Charges", r"charges|annual fee|\bfee\b|gst on|penalty"),
    ("spend", "Cash", r"ATM withdrawal|\bATM\b|cash withdrawal|\bcwdr\b"),
    ("spend", "Wallets & UPI apps", r"paytm|phonepe|mobikwik|slice|amazon pay|google ?pay|bharatpe|cashfree|atom tech|razorpay|payu|billdesk"),
]


def categorize(direction, merchant, core, extra_rules=(), self_patterns=()):
    hay = f"{merchant or ''} | {core or ''}"
    for p in self_patterns:
        if re.search(p, merchant or "", re.I):
            return "transfer", "Own accounts"
    for kind, cat, pat in list(extra_rules) + RULES:
        if re.search(pat, hay, re.I):
            if kind in ("income", "refund") and direction == "debit":
                continue
            if kind == "card_payment":
                return "card_payment", "Card Payments"
            if kind == "investment":
                return ("investment", cat or "Investments") if direction == "debit" else ("redemption", "Investment redemptions")
            if kind == "spend" and direction == "credit":
                return "refund", "Refunds"
            return kind, cat
    if re.search(r"P2A|IMPS|NEFT|RTGS", core or ""):
        return ("income", "Received from people") if direction == "credit" else ("spend", "Paid to people")
    return ("income", "Other income") if direction == "credit" else ("spend", "Other")
