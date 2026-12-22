"""Bank account and credit card alerts (email and SMS). Field-based: amount + direction, account, date, counterparty,
balance are extracted independently, because banks reword alerts every year or two."""
import datetime as dt
import re

from .common import BOILER, NUM, clean, counterparty, cur_code, flat, money, parse_date, trim_core
from .institutions import BANKS, _primary, detect_bank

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
_BAL = (r"(?:(?:Avbl|Avl|Avail(?:able)?|New|Closing|Current|Ledger)\.? ?Bal(?:ance)?|A/c bal)\.?\s*(?:is\s*)?[:\-]?\s*(?:INR|Rs\.?|₹)\s?" + NUM)
# "New balance is INR 85,163.22CR", "New Bal :INR 35,163.22.", "Avl Bal: INR 10,570.41", "Available balance: Rs 1,200.00"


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
    acct = re.search(r"(?:a/c|acct|\bac(?:c?ount)?)(?: no\.?| number)?\s*(?:[X*x]+|\.\.+)?\s?(\d{3,})", text, re.I)
    when = parse_date(text[m.start():], received.date()) or received.date()
    info = None
    body = BOILER.split(text[m.start():], 1)[0]       # footers ("...delete it from your computer system") are not counterparties
    for p in _INFO:
        mm = re.search(p, body, re.I)
        if mm:
            info = mm.group(1)
            break
    bal = re.search(_BAL, text, re.I)
    # time of day: HH:MM:SS, or HH:MM when the bank omits seconds ("on 27/11/2026 00:07"). Falling back to the mail's arrival
    # time put the email copy of an alert hours away from its SMS copy, so the two were never recognised as one transaction
    tm = re.search(r"(?<![\d:])(\d{2}):(\d{2})(?::(\d{2}))?(?![\d:])(?: ?([AP])\.?M\b)?", text[m.start():m.start() + 120], re.I)
    ts = dt.datetime.combine(when, clock(*tm.groups()) if tm else received.time())
    core = trim_core(text[m.start(): m.start() + 400])
    # an alert that names no account is about your own account at that bank (config "primary_accounts"), when there is one
    return [{"kind": "txn", "ts": ts.isoformat(), "account": f"{bank} Bank xx{acct.group(1)[-4:] if acct else _primary().get(bank, '????')}",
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
_CARD_SPEND += [
    # Axis email (2021-23): "Rs.357.00 was spent on your Axis Bank Credit Card xx1234 on 05-Jan-26 11:28:47 AM at SHOP NAME. Your available"
    # (12-hour clock: the time is left to the mail's receive time rather than misread as 24-hour)
    r"(?P<cur>Rs\.?|INR) ?(?P<amt>[\d,]+(?:\.\d+)?) was spent on your [\w ]*?Card [xX]{2}(?P<l4>\d{4}) on (?P<d>\d\d-[A-Za-z]{3}-\d\d) [\d:]{8} ?(?:AM|PM)? at (?P<m>.+?)\. Your",
]
_CARD_SPEND += [
    # "Spent INR 1,234.00 on your Acme Credit Card 1234. SHOP NAME CITY IN at 15-03-2026 22:01:01 Avl. Limit INR ...":
    # the card number printed bare, merchant before the date
    r"Spent (?P<cur>Rs\.?|INR|₹|[A-Z]{3}) ?(?P<amt>[\d,]+(?:\.\d+)?) on your [\w ]{0,40}?Card (?:no\.? |ending (?:with |in )?)?"
    r"(?:XX|x+|\*+)?(?P<l4>\d{4})\.? (?P<m>.+?) at (?P<d>\d\d-\d\d-\d{4}) (?P<t>\d\d:\d\d:\d\d)",
]
_CARD_PAY = [
    r"(?:Rs|INR)\.? ?(?P<amt>[\d,.]+) (?:has been )?credited to .*?Credit Card (?:no\.? )?XX(?P<l4>\d{4})(?: on (?P<d>[\w-]+))?",
    r"payment of INR (?P<amt>[\d,.]+) towards your .*?Card XX(?P<l4>\d{4})(?: on (?P<d>\d{1,2} \w{3},? \d{4}))?",
    r"Payment of (?:Rs\.?|INR) ?(?P<amt>[\d,.]+) (?:was |has been )?received (?:on|towards) your .*?Card (?:ending (?:with )?|no\.? )?XX(?P<l4>\d{4})(?: (?:through [\w ]+ )?on (?P<d>[\w ,-]+?\d{2,4}))?",
    r"(?:payment|amount) of (?:Rs\.?|INR) ?(?P<amt>[\d,.]+) .*?credited to your .*?Card (?:ending|no\.?|XX) ?XX?(?P<l4>\d{4})",
]
# "EXAMPLE TRAVEL WEB refund of Rs 4,100.00 credited to ICICI Bank Credit Card XX1234 on 24-NOV-26": a merchant refund,
# not a bill payment, although it is "credited to" the card
_CARD_REFUND_CREDITED = (r"(?:(?P<m>[A-Za-z][\w &.*'-]{1,40}?) )?refund of (?:INR|Rs\.?|₹) ?(?P<amt>[\d,]+(?:\.\d+)?) (?:has been |is )?"
                         r"credited to .*?Card (?:no\.? |ending (?:with )?)?(?:XX|x+|\*+)(?P<l4>\d{4})")
# "Txn reversal of INR 240.51 at SHOP NAME was successful. Card no. XX1234": the merchant gave the money back
_CARD_REVERSAL = (r"(?:Txn |Transaction )?reversal of (?:INR|Rs\.?|₹) ?(?P<amt>[\d,]+(?:\.\d+)?) at (?P<m>.+?) (?:was|is|has been) "
                  r"successful\.?\s*Card (?:no\.? |ending (?:with )?)?(?:XX|x+|\*+)(?P<l4>\d{4})")
_CARD_REFUND = r"(?:refund|reversal|credit|transaction) of ?(?:INR|Rs\.?) ?(?P<amt>[\d,.]+) (?:on your |.*?)Card (?:ending (?:with )?|no\.? )XX(?P<l4>\d{4})(?=.*(?:reversed|refund|credited))"


def clock(hh, mm, ss=None, half=None):
    """A printed time of day; `half` is the A or P of AM/PM ("04:51 PM" is 16:51)."""
    h = int(hh)
    if half and h <= 12:
        h = h % 12 + (12 if half.upper() == "P" else 0)
    return dt.time(h, int(mm), int(ss or 0))


def twelve_hour(stamp, received):
    """A time printed without AM/PM may be on a 12-hour clock ('at 10:15:03' for a 22:15 charge). Alerts are sent
    within minutes, so when the morning reading would make the alert 11+ hours late and the evening one is not in the
    future, the evening one is meant."""
    if stamp.hour < 12:
        pm = stamp + dt.timedelta(hours=12)
        if received - stamp >= dt.timedelta(hours=11) and pm <= received + dt.timedelta(minutes=15):
            return pm
    return stamp


def card_alert(bank, subject, text, received):
    if re.search(r"declined|OTP|one time password|blocking|delivery|approved|application|dispatched", subject, re.I):
        return []
    for p in _CARD_SPEND:
        m = re.search(p, text)
        if m:
            g = m.groupdict()
            when = parse_date(g["d"], received.date(), 400) or received.date()
            t = dt.time(*map(int, g["t"].split(":")[:3])) if g.get("t") and g["t"].count(":") == 2 else received.time()
            stamp = dt.datetime.combine(when, t)
            if g.get("t") and not re.match(r"\s*[AP]\.?M", text[m.end("t"):m.end("t") + 4], re.I):
                stamp = twelve_hour(stamp, received)
            return [{"kind": "txn", "ts": stamp.isoformat(), "account": f"{bank} CC xx{g['l4']}",
                     "account_type": "card", "direction": "debit", "amount": money(g["amt"]), "currency": cur_code(g["cur"]),
                     "merchant": g["m"].strip()[:60], "core": m.group(0), "raw": text[:700]}]
    m = re.search(_CARD_REFUND_CREDITED, text, re.I) or re.search(_CARD_REVERSAL, text, re.I)
    if m:
        return [{"kind": "txn", "ts": received.isoformat(), "account": f"{bank} CC xx{m.group('l4')}", "account_type": "card",
                 "direction": "credit", "amount": money(m.group("amt")), "currency": "INR",
                 "merchant": (m.group("m") or "Refund").strip()[:60], "core": "refund", "raw": text[:700]}]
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


# ---------------------------------------------------------------- statement terms, any issuer (labelled fields)
_CUR = r"(?:₹|Rs\.?|INR)\s?"
_D = r"(\d{1,2}[-/ ](?:\d{1,2}|[A-Za-z]{3,9})[-/ ,]+\d{2,4}|[A-Za-z]{3,9} \d{1,2},? \d{4})"


_SUMMARY_COLS = [("total", r"Total (?:Payment|Amount) Due"), ("min_due", r"Minimum (?:Payment|Amount) Due"),
                 ("period", r"Statement Period"), ("due_date", r"Payment Due Date"),
                 ("statement_date", r"Statement (?:Generation )?Date")]
_SUMMARY_VAL = re.compile(r"(?P<period>" + _D + r"\s*-\s*" + _D + r")|(?P<date>" + _D + r")|"
                          r"(?:₹|`|r(?=\d)|Rs\.?\s?|INR\s?)?(?P<amt>[\d,]+\.\d\d)\s*(?P<side>Dr|Cr|DR|CR)?")


def summary_row(text, received):
    """A statement's summary table: one line of column labels (Total Payment Due, Minimum Payment Due, Statement
    Period, Payment Due Date, ...) in any order, and the next line holding their values in that order. Read by
    position, so a worked example elsewhere in the terms ('Total Amount Due 8159.89') is never taken for the bill."""
    lines = text.splitlines()
    for i, ln in enumerate(lines[:-1]):
        if not (re.search(_SUMMARY_COLS[0][1], ln, re.I) and re.search(_SUMMARY_COLS[1][1], ln, re.I)):
            continue
        cols = sorted((m.start(), k) for k, rx in _SUMMARY_COLS for m in [re.search(rx, ln, re.I)] if m)
        vals = []
        for m in _SUMMARY_VAL.finditer(lines[i + 1]):
            if m.group("period"):
                vals.append(("period", m.group("period")))
            elif m.group("date"):
                vals.append(("date", m.group("date")))
            elif m.group("amt"):
                a = money(m.group("amt"))
                vals.append(("amt", -a if (m.group("side") or "").lower() == "cr" else a))
        if len(vals) < len(cols):
            continue
        out = {}
        for (_, k), (kind, v) in zip(cols, vals):
            want = "amt" if k in ("total", "min_due") else "period" if k == "period" else "date"
            if kind != want:
                return {}                                       # columns and values out of step: trust nothing
            if kind == "amt":
                out[k] = v
            elif kind == "period":
                d = parse_date(re.split(r"\s*-\s*", v)[-1], received.date(), 120)
                if d:
                    out.setdefault("statement_date", d.isoformat())
            else:
                d = parse_date(v, received.date(), 120)
                if d:
                    out[k] = d.isoformat()
        return out
    return {}


_LIMIT_COLS = re.compile(r"(?P<limit>(?:Total )?Credit Limit)|(?P<other>Available Credit(?: Limit)?|(?:Available )?Cash (?:Credit )?Limit|Available Cash|Available Limit)", re.I)
_LIMIT_VAL = r"(?:₹|`|Rs\.?\s?|INR\s?|r(?=\d))?([\d,]+\.\d\d)"


def credit_limit_row(text):
    """The credit limit from a limits table: a line of labels (Credit Limit, Available Credit, Cash Limit, ...) and,
    within the next three lines, their amounts in the same order. Other text may share the amounts' line. The available
    credit is never taken for the limit: the amounts must agree with their labels (limit >= everything beside it)."""
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        cols = [m.lastgroup for m in _LIMIT_COLS.finditer(ln)]
        if "limit" not in cols or len(cols) < 2:
            continue
        for nxt in lines[i + 1:i + 4]:
            m = re.search(r"(?<![\d,.])" + _LIMIT_VAL + (r"\s+" + _LIMIT_VAL) * (len(cols) - 1), nxt)
            if m:
                vals = [money(v) for v in m.groups()]
                limit = vals[cols.index("limit")]
                return limit if limit and limit == max(vals) else None
    return None


def statement_terms(text, received):
    """Due date, minimum due, credit limit and statement date from a card statement mail/SMS, by label, any bank."""
    def amt(label):
        # the label's first appearance, and the amount right after it (same line, or the next line when the value is
        # set under its label). A later appearance is a worked example in the terms, not this bill.
        first = re.search(r"(?:" + label + r")", text, re.I)
        if not first:
            return None
        rest = "\n".join(text[first.end():].split("\n")[:2])
        m = re.match(r"\s*(?:is|:|-)?\s*" + r"(?:" + _CUR + r"|`)?" + NUM, rest) or \
            re.match(r"[^\d\n]*\n\s*(?:" + _CUR + r"|`)?" + NUM, rest)
        return money(m.group(1)) if m else None

    def day(label):
        m = re.search(r"(?:" + label + r")\s*(?:\(DD-MM-YYYY\))?\s*(?:is|:|-|by|on)?\s*" + _D, text, re.I)
        d = parse_date(m.group(1), received.date(), 120) if m else None
        return d.isoformat() if d else None
    def period_end():
        """A statement period 'from - to' ends on the statement date (used when the labelled date is laid out apart)."""
        m = re.search(r"Statement Period\b[^\d]{0,40}?" + _D + r"\s*(?:-|to)\s*" + _D, text, re.I) or \
            re.search(r"^\s*" + _D + r"\s+-\s+" + _D + r"\s*$", text, re.M)
        d = parse_date(m.group(2), received.date(), 120) if m else None
        return d.isoformat() if d else None

    limit = credit_limit_row(text) or amt(r"(?<!Available )(?:Total )?Credit Limit")
    row = summary_row(text, received)
    if row.get("due_date") or row.get("min_due") is not None:
        return {k: v for k, v in {"min_due": row.get("min_due"), "due_date": row.get("due_date"),
                                  "credit_limit": limit,
                                  "statement_date": row.get("statement_date") or day(r"Statement Date|Bill(?:ing)? Date")
                                  or period_end()}.items() if v is not None}
    # table layout: a header row of labels, then one row of values
    # "Total Amount Due INR  Minimum Amount Due (INR)  Payment Due Date (DD-MM-YYYY)  5,000.05 Dr  156 Dr  30/11/2026"
    g = r"(?:₹|`|r(?=\d))?"                    # a rupee sign some PDF fonts extract as 'r' or '`'
    tbl = re.search(r"Total Amount Due[^\d]{0,40}?Minimum Amount Due[^\d]{0,40}?Payment Due Date[^\d]{0,20}?"
                    r"(?:\(DD-MM-YYYY\))?\s*" + g + NUM + r"\s*(?:Dr|Cr)?\s*" + g + NUM +
                    r"\s*(?:Dr|Cr)?\s*(\d{1,2}[-/](?:\d{1,2}|[A-Za-z]{3})[-/]\d{4})", text, re.I)
    if tbl:
        d = parse_date(tbl.group(3), received.date(), 120)
        return {k: v for k, v in {"min_due": money(tbl.group(2)), "due_date": d.isoformat() if d else None,
                                  "credit_limit": limit,
                                  "statement_date": day(r"Statement Date|Bill(?:ing)? Date") or period_end()}.items() if v is not None}
    return {k: v for k, v in {
        "due_date": day(r"(?:Payment )?Due (?:Date|by)|Pay(?:ment)? by|due on"),
        "min_due": amt(r"Min(?:imum)?\.? (?:Amount |Amt\.? )?Due"),
        "credit_limit": limit,
        "statement_date": day(r"Statement Date|Bill(?:ing)? Date|(?:Bill|Statement) generated on"),
    }.items() if v is not None}


_REMINDER = re.compile(r"bill (?:is )?due by|is due (?:on|by)|due (?:in|tomorrow|today)|reminder|overdue|pay (?:your bill )?(?:now|by)", re.I)
_ISSUED = re.compile(r"statement|e-?statement|bill (?:is |has been )?generated|is here|bill for .{0,40}generated", re.I)


def notice_kind(subject, text):
    """'statement' when the message issues the bill, 'reminder' when it only reminds about one already issued.
    Both carry the same cycle (card + due date); storage merges them into one cycle keyed on the due date."""
    head = f"{subject} {text[:400]}"
    return "reminder" if _REMINDER.search(head) and not _ISSUED.search(head) else "statement"


def card_statement(bank, subject, text, received):
    l4 = re.search(r"(?:\bXX+|\bxx+|\*{2,}|ending (?:with |in )?[X*]*)\s?(\d{2,4})\b", subject + " " + text)
    pats = [
        # generic labelled field, any bank: "Total Amount due: INR 1,234.00", "Total Amount Due : ₹ 99", "Total Due Rs 5"
        r"(?i:Total (?:Amount )?Due|Total Amt\.? Due|Total Outstanding)\s*:?\s*(?:₹|Rs\.?|INR)\s?" + NUM + r"\s*(Dr|Cr)?",
        r"(?i:Total Amount Due)\s*(?:₹|`|Rs\.?|INR)\s?" + NUM,                              # ICICI (` = ₹ glyph)
        r"Payment Due Date \(DD-MM-YYYY\)\s*" + NUM + r"\s*(Dr|Cr)?",                       # Axis table
        r"Total Amount Due Rewards Earned Payment Due Date [\d/-]+ ₹?\s?" + NUM,            # IDFC table (old)
        r"Total Amount Due\s+" + NUM,                                                       # IDFC summary (new)
        r"(?i:Total Amount Due)\s*=\s*(?:₹|`|r)?" + NUM + r"\s*(DR|CR|Dr|Cr)?",              # IDFC summary (2025+)
    ]
    row = summary_row(text, received)
    if row.get("total") is not None:
        return [{"kind": "card_statement", "bank": bank, "last4": l4.group(1) if l4 else "????", "amount": row["total"],
                 "ts": received.isoformat(), "notice": notice_kind(subject, text), **statement_terms(text, received)}]
    for p in pats:
        m = re.search(p, text)
        if m:
            amt = money(m.group(1))
            if m.lastindex and m.lastindex >= 2 and (m.group(2) or "").lower() == "cr":
                amt = -amt
            return [{"kind": "card_statement", "bank": bank, "last4": l4.group(1) if l4 else "????",
                     "amount": amt, "ts": received.isoformat(), "notice": notice_kind(subject, text),
                     **statement_terms(text, received)}]
    return []


# sender/subject/statement text -> bank label (labels are what config.json "primary_accounts" keys refer to)


_SMS_STATEMENT = [
    r"Card XX(?P<l4>\d{4}) bill due by .*?Total (?:Due|Amt): INR (?P<amt>[\d,.]+)",
    r"Card XX(?P<l4>\d{4}) is here\b.*?Total Due: INR (?P<amt>[\d,.]+)",
    r"Card XX(?P<l4>\d{4}) Statement is sent .*?Total of Rs (?P<amt>[\d,.]+)",
    r"Statement for your Axis Bank Credit Card XX(?P<l4>\d{4}) of INR (?P<amt>[\d,.]+) has been generated",
    r"Statement generated for .*?Credit Card no\. \*+(?P<l4>\d{4})\. Total amt\. due INR (?P<amt>[\d,.]+)",
]
SMS_NOISE = re.compile(r"fund transfer limit|e-?mandate|NACH debit towards .* (?:successfully processed|has been received|has been returned)|One-Time Password|\bOTP\b|"
                       r"declined|reported your Fund bal|credited to beneficiary|earned a total cash ?back|"
                       r"Pay Total Amount Due|is overdue|is due on|Pay min due|bill of INR .* is overdue|will be debited|is due on|"
                       r"mandate|registered successfully|e-?mandate|auto ?debit .* scheduled", re.I)


# ---------------------------------------------------------------- labelled-field (table) alerts, any bank
# "Amount Credited: INR 6000.00  Account Number: XX1234  Date & Time: 30-11-26, 19:17:17 IST  Transaction Info: UPI/P2A/..."
# "Transaction Amount: INR5986.1  Merchant Name: SHOP  Axis Bank Credit Card No. XX1234  Date & Time: 30-11-2026, 10:09:38 IST"
_LBL_AMT = re.compile(r"\b(?:Transaction\s+)?Amount\s*(Credited|Debited|Spent|Paid|Received|Refunded)?\s*:\s*(?:INR|Rs\.?|₹)\s?" + NUM, re.I)
_LBL_NEXT = r"(?=\s+(?:[A-Z][A-Za-z&*/.' ]{2,30}\s*:|Feel free|Call us|If this|Always open|Regards|To block|Not you)|\s*$)"


def labelled_alert(bank, subject, text, received):
    m = _LBL_AMT.search(text)
    if not m:
        return []
    amt = money(m.group(2))
    card = re.search(r"Credit Card(?: No\.?| Number)?\s*:?\s*(?:XX|x+|\*+)\s?(\d{4})", text, re.I)
    acct = re.search(r"(?:Account Number|Account No\.?|A/c(?: No\.?)?)\s*:\s*(?:XX|x+|\*+)?\s?(\d{3,})", text, re.I)
    word = f"{m.group(1) or ''} {subject}".lower()
    if re.search(r"credit(?:ed)?\b|received|refund", m.group(1) or "", re.I) or (not m.group(1) and re.search(r"credited|received|refund", word) and not card):
        direction = "credit"
    elif m.group(1) or card or re.search(r"debited|spent|paid", word):
        direction = "debit"
    else:
        return []
    when_m = re.search(r"Date\s*(?:&|and)?\s*Time\s*:\s*(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})[, ]+(\d{2}:\d{2}:\d{2})", text, re.I)
    day = parse_date(when_m.group(1), received.date(), 400) if when_m else None
    ts = dt.datetime.combine(day or received.date(), dt.time(*map(int, when_m.group(2).split(":"))) if when_m else received.time())
    info = re.search(r"(?:Transaction Info|Merchant Name|Remarks|Description|Narration)\s*:\s*(.+?)" + _LBL_NEXT, text)
    seg = text[m.start(): m.start() + 600]
    if card:
        return [{"kind": "txn", "ts": ts.isoformat(), "account": f"{bank} CC xx{card.group(1)}", "account_type": "card",
                 "direction": direction, "amount": amt, "currency": "INR",
                 "merchant": (re.sub(r"\s+(?:[A-Z]\w* )?Bank (?:Credit )?Card No\.?.*$", "", info.group(1)).strip() if info else "Card transaction")[:60],
                 "core": seg, "raw": seg}]
    if not acct:
        return []
    return [{"kind": "txn", "ts": ts.isoformat(), "account": f"{bank} Bank xx{acct.group(1)[-4:]}", "account_type": "bank",
             "direction": direction, "amount": amt, "currency": "INR",
             "merchant": counterparty(info.group(1)) if info else None, "info": info.group(1) if info else None,
             "core": trim_core(seg), "raw": seg}]


# ---------------------------------------------------------------- card bill paid through any app (CRED, PhonePe, issuer app ...)
# "Your credit card payment was successful ... Axis Bank •••• 1234 ... amount paid ₹7,774.05 ... UTR No.: ABC123..."
# Often the only same-day record of a card payment (many issuers send nothing until the next statement).
_PAID = re.compile(r"(?:credit )?card (?:bill )?payment (?:of .{0,40})?(?:was |is |has been )?(?:successful|received|completed)|"
                   r"payment (?:of .{0,40})?towards (?:your )?.{0,40}credit card.{0,20}?(?:was |is |has been )?(?:successful|received)", re.I)
_PAID_CARD = re.compile(r"(.{0,40}?)\s?(?:•+|\*{2,}|X{2,}|x{2,}|ending (?:with |in )?)\s?-?(\d{4})\b")


def card_bill_paid(sender, subject, text, received):
    if not _PAID.search(subject + " " + text[:300]):
        return []
    amt = re.search(r"(?:amount paid|paid|payment of|amount)\s*:?\s*(?:₹|Rs\.?|INR)\s?" + NUM, text, re.I)
    card = next((m for m in _PAID_CARD.finditer(text) if detect_bank(m.group(1))), None)
    if not (amt and card):
        return []
    bank = detect_bank(card.group(1))
    utr = re.search(r"\b(?:UTR|RRN|Reference|Ref)(?: No\.?| Number)?\s*:?\s*([A-Z0-9]{10,})", text, re.I)
    app = re.sub(r"\s*<.*", "", sender).strip().title() or "app"
    return [{"kind": "txn", "ts": received.isoformat(), "account": f"{bank} CC xx{card.group(2)}", "account_type": "card",
             "direction": "credit", "amount": money(amt.group(1)), "currency": "INR",
             "merchant": f"Card payment via {app}"[:60], "ref": utr.group(1) if utr else None,
             "core": f"Card payment via {app}", "raw": text[:400]}]


def upi_receipt(bank, text, received):
    """Field-style UPI mail (e.g. Standard Chartered): '... Payee Name: JANE DOE Currency: INR Amount: 800.00 Remarks: NA
    Transaction Date: 05/01/2026 20:42:19 Transaction Status: COMPLETED Transaction Type: DR'. It never names your
    account, so it books to your primary account at that bank. Failed payments are noise."""
    m = re.search(r"Payee Name: (?P<m>.+?) Currency: (?P<cur>[A-Z]{3}) Amount: (?P<amt>[\d,]+(?:\.\d+)?)(?: Remarks: (?P<rem>.*?))? "
                  r"Transaction Date: (?P<d>\d\d/\d\d/\d{4}) (?P<t>\d\d:\d\d:\d\d) Transaction Status: (?P<st>\w+) Transaction Type: (?P<dir>DR|CR)\b", text)
    if not m:
        return []
    if m.group("st").upper() != "COMPLETED":
        return [{"kind": "noise"}]
    ts = dt.datetime.strptime(f"{m.group('d')} {m.group('t')}", "%d/%m/%Y %H:%M:%S")
    ref = re.search(r"UPI Ref\.? No\.? ?: ?(\d{12})", text)
    return [{"kind": "txn", "ts": ts.isoformat(), "account": f"{bank} Bank xx{_primary().get(bank, '????')}", "account_type": "bank",
             "direction": "debit" if m.group("dir") == "DR" else "credit", "amount": money(m.group("amt")), "currency": m.group("cur"),
             "merchant": m.group("m").strip()[:60], "info": m.group("rem"), "core": m.group(0)[:300], "raw": text[:700]}]


def alert_digest(bank, text):
    """Mail listing one or more account alerts (e.g. Standard Chartered). Each line item is a transaction:
    'Your a/c XX1234 is debited on 05/01/2026 by INR 1,190.00 towards Purchase. Avl Bal : INR 10,570.41.'
    'there is an NEFT credit of INR 35,440.00 in your account 123xxxx1234 on 05/01/2026.Available Balance:INR 1,17,719.48'"""
    out = []
    for m in re.finditer(r"a/c (?:no\.? )?[xX*]+(?P<l4>\d{3,4}) is (?P<dir>debited|credited) on (?P<d>\d\d/\d\d/\d{4}) by (?:INR|Rs\.?) ?(?P<amt>[\d,]+(?:\.\d+)?)"
                         r" (?:towards|for|from|to) (?P<m>.+?)\.\s*(?:Avl\.? Bal ?: ?(?:INR|Rs\.?) ?(?P<bal>[\d,]+(?:\.\d+)?))?", text, re.I):
        d = dt.datetime.strptime(m.group("d"), "%d/%m/%Y")
        out.append({"kind": "txn", "ts": d.isoformat(), "account": f"{bank} Bank xx{m.group('l4')}", "account_type": "bank",
                    "direction": "debit" if m.group("dir").lower() == "debited" else "credit", "amount": money(m.group("amt")),
                    "currency": "INR", "merchant": m.group("m").strip()[:60], "info": m.group("m"),
                    "balance_after": money(m.group("bal")) if m.group("bal") else None, "core": m.group(0)[:300], "raw": text[:700]})
    for m in re.finditer(r"there (?:is|has been) an? (?P<ch>[A-Z]{3,5}) (?P<dir>credit|debit) of (?:INR|Rs\.?) ?(?P<amt>[\d,]+(?:\.\d+)?) "
                         r"(?:in|to|from) your (?:a/c|account) (?:no\.? )?[\dxX*]*?(?P<l4>\d{4}) on (?P<d>\d\d/\d\d/\d{4})"
                         r"\.?\s*(?:Available Balance ?: ?(?:INR|Rs\.?) ?(?P<bal>[\d,]+(?:\.\d+)?))?", text, re.I):
        d = dt.datetime.strptime(m.group("d"), "%d/%m/%Y")
        out.append({"kind": "txn", "ts": d.isoformat(), "account": f"{bank} Bank xx{m.group('l4')}", "account_type": "bank",
                    "direction": m.group("dir").lower(), "amount": money(m.group("amt")), "currency": "INR",
                    "merchant": f"{m.group('ch').upper()} {m.group('dir').lower()}", "info": None,
                    "balance_after": money(m.group("bal")) if m.group("bal") else None, "core": m.group(0)[:300], "raw": text[:700]})
    return out


# Messages about card money that move none themselves (any issuer):
#   EMI conversion / foreclosure restates a purchase already booked ("Txn of INR 9,000.00 has been converted to EMIs",
#   "EMI conversion successful ... Transaction Amount: INR 9,000.00", "EMI of Rs.9000.00 ... is foreclosed");
#   a service request for a reversal is a promise, not a credit ("SR#123 for charge reversal of Rs.500.00 ... is raised").
_NO_MONEY = re.compile(r"converted (?:in)?to EMIs?\b|EMI conversion (?:is |was |has been )?successful|EMI (?:has been |is )?foreclosed|"
                       r"\bEMI Foreclosed\b|\b(?:SR|service request)\s?(?:#|no\.?)?\s?\d+\b.{0,120}?\bis raised\b", re.I)
# The card's own figure for what is still owed on an issued bill, after a payment, refund or EMI change:
#   "Remaining Amount of INR 1500.5 is due by 04/12/2026" (IDFC), "Revised total due Rs 0, minimum due Rs .00" (ICICI)
_REVISED_DUE = re.compile(r"(?:Remaining|Revised|Balance) (?:total )?(?:Amount |Amt\.? )?(?:due|payable|outstanding)?\s*(?:of|is|:)?\s*"
                          r"(?:INR|Rs\.?|₹)\s?" + NUM + r"(?:\s+is)?(?:\s+(?:due|payable))?(?:\s+(?:by|on)\s+(\d{1,2}[-/]\d{1,2}[-/]\d{2,4}))?", re.I)


# "Credit limit on your Acme Credit Card XX1234 is revised to INR 300000.00 effective 01-01-2026": done, not an offer
_LIMIT_CHANGED = re.compile(r"credit limit (?:on|of|for) your [\w .&-]{0,60}?Card (?:no\.? |ending (?:with |in )?)?(?:X+|x+|\*+)?(?P<l4>\d{4}) (?:is|has been|was) "
                            r"(?:now )?(?:revised|increased|enhanced|reduced|decreased|changed|set|updated) to (?:INR|Rs\.?|₹)\s?" + NUM, re.I)


def limit_change(bank, text, received):
    m = _LIMIT_CHANGED.search(text)
    return [{"kind": "card_statement", "bank": bank, "last4": m.group("l4"), "amount": None, "credit_limit": money(m.group(2)),
             "ts": received.isoformat(), "notice": "reminder"}] if m else []


def revised_due(bank, text, received):
    """A card notice that restates the amount still due on the current bill ('reminder' with `revised`): billed dues
    are then that figure minus what reached the card after it, rather than the printed total."""
    m = _REVISED_DUE.search(text)
    card = re.search(r"Card (?:no\.? |ending (?:with |in )?)?(?:XX|x{2,}|\*+)\s?(\d{4})\b", text, re.I)
    if not (m and card and re.search(r"due|payable|outstanding", m.group(0), re.I)):
        return []
    due = parse_date(m.group(2), received.date(), 60) if m.group(2) else None
    return [{"kind": "card_statement", "bank": bank, "last4": card.group(1), "amount": money(m.group(1)), "ts": received.isoformat(),
             "notice": "reminder", "revised": True, **({"due_date": due.isoformat()} if due else {})}]


def parse_alert(sender, subject, body, received):
    from ..mailclass import sender_text                    # "alerts@xyzbank.com" -> "xyz bank": glued names still match
    bank = next((v for k, v in BANKS.items() if re.search(k, sender.lower()) or re.search(k, sender_text(sender))), None)
    if not bank:
        return card_bill_paid(sender, subject or "", flat(body), received) if subject else []
    text = flat(body)
    if _NO_MONEY.search(f"{subject} {text}"):
        return [{"kind": "noise"}]
    limit = limit_change(bank, text, received)
    if limit:
        return limit
    rev = revised_due(bank, text, received)
    if rev:                                           # may come with the credit that caused it (a refund, a payment)
        return card_alert(bank, subject or "", text, received) + rev
    if not subject:                                   # SMS
        for p in _SMS_STATEMENT:
            m = re.search(p, text, re.I)
            if m:
                return [{"kind": "card_statement", "bank": bank, "last4": m.group("l4"), "amount": money(m.group("amt")),
                         "ts": received.isoformat(), "notice": notice_kind("", text), **statement_terms(text, received)}]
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
        # a fee / GST reversal is money back on the card ("Fee Reversed! Annual Fee waiver of Rs.499.00 on your X Credit
        # Card is reversed on 03-12-2026"), not a reminder: book it as a card credit
        m = re.search(r"(?:Fee|GST|IGST|Charge|Interest)[^.!]*?(?:Reversed|Reversal|waiver)[^.]*?(?:of|:)\s*(?:INR|Rs\.?|₹)\s?" + NUM +
                      r".*?(?:Credit Card|Card)(?:\s*(?:no\.?\s*)?(?:XX|x+|\*+)\s?(\d{4}))?", text, re.I)
        if m and re.search(r"revers", text, re.I):
            return [{"kind": "txn", "ts": received.isoformat(), "account": f"{bank} CC xx{m.group(2) or '????'}",
                     "account_type": "card", "direction": "credit", "amount": money(m.group(1)), "currency": "INR",
                     "merchant": "Fee reversal", "core": "fee reversal", "raw": text[:300]}]
        if SMS_NOISE.search(text):
            return [{"kind": "noise"}]
    out = upi_receipt(bank, text, received) or alert_digest(bank, text)
    if out:
        return out
    if _LBL_AMT.search(text):                               # table layout: fields are labelled, read them by label
        out = labelled_alert(bank, subject, text, received)
        if out:
            return out
    if (re.search(r"statement|bill (?:is |has been )?generated", subject, re.I) or re.search(r"bill .{0,60}has been generated", text[:400], re.I)) \
            and re.search(r"card", subject + text[:300], re.I):
        return card_statement(bank, subject, text, received)
    if re.search(r"card", subject, re.I) or re.search(r"credit card|card no\.? XX|card ending|Bank Card", text[:400], re.I):
        out = card_alert(bank, subject, text, received)
        if out:
            return out
    return bank_alert(bank, subject, text, received)
