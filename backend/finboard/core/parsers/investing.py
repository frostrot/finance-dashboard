"""Investment messages: demat movements, MF allotments/redemptions, NPS, EPF, crypto exchanges, broker mails."""
import datetime as dt
import re

from .common import NUM, clean, cur_code, flat, money, parse_date
from .institutions import BANKS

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
    return mf_fields(text, received)


# ---------------------------------------------------------------- any fund house, field by field
# "Purchase transaction in Folio No. 123 in Scheme : EXAMPLE Index Fund-Dir Gr for date 28-Feb-2025 for amount of INR
#  14,999.25 at NAV of 15.09 is processed for number of units 993.973"
# "Your purchase request Dt 11/04/2025 for Rs. 15124.24 in scheme EXAMPLE Fund - Direct Plan is processed @ NAV of
#  Rs. 617.87 and 24.478 units are allotted in Folio: XXXX556"
MF_TXN = re.compile(r"\A(?=.*\bfolio\b)(?=.*(?:\bNAV\b|\bunits?\b))(?=.*\bscheme\b)", re.I | re.S)
_MF_FUND = r"\bscheme\s*:?\s*(.+?)(?=\s+(?:for|is processed|under|at NAV|has been)\b|\s*@|,|\.\s|$)"
_MF_AMT = r"(?:amount of|for|of)\s+(?:INR|Rs\.?|₹)\s?" + NUM
_MF_NAV = r"\bNAV of\s*(?:INR|Rs\.?|₹)?\s?" + NUM
_MF_UNITS = r"(?:number of units|units? of)\s*" + NUM + r"|" + NUM + r"\s*units?\b"
_MF_DATE = r"(?:\bDt\.?|\bdated|\bfor date|\bon)\s*(\d{1,2}[/-](?:\d{1,2}|[A-Za-z]{3})[/-]\d{2,4})"


def mf_fields(text, received):
    if not MF_TXN.search(text):
        return []
    fund, amt, date = re.search(_MF_FUND, text, re.I), re.search(_MF_AMT, text, re.I), re.search(_MF_DATE, text, re.I)
    if not (fund and amt):
        return []
    nav, units = re.search(_MF_NAV, text, re.I), re.search(_MF_UNITS, text, re.I)
    day = parse_date(date.group(1), received.date(), 400) if date else received.date()
    f = fund.group(1).strip(" .-")
    return [{"kind": "mf", "date": (day or received.date()).isoformat(), "fund": f, "amount": money(amt.group(1)),
             "units": money(units.group(1) or units.group(2)) if units else None, "nav": money(nav.group(1)) if nav else None,
             "type": "Sell" if re.search(r"redemption|redeem", text, re.I) else "Buy", "platform": "AMC SMS",
             "plan": "Direct" if re.search(r"direct|\bdir\b", f, re.I) else None}]


# a registrar's purchase/redemption confirmation in a sentence: "We have processed your purchase request for Rs. 5000.00 in
# Example Index Fund - Direct Growth. Accordingly 250.000 units have been allotted as per applicable NAV of 04/01/2026 for
# Rs. 20.0000 per unit"
RTA_PROCESSED = re.compile(r"processed your (?P<what>[\w -]{0,30}?(?:purchase|SIP|investment|redemption))\b[\w ]{0,20}? (?:for|of) (?:INR|Rs\.?|₹)\s?(?P<a>[\d,]+(?:\.\d+)?) "
                           r"(?:in|from) (?P<f>.{5,120}?)\. Accordingly,? (?P<u>[\d,]+(?:\.\d+)?) units have been \w+ .{0,40}?NAV (?:of|dated) "
                           r"(?P<d>\d\d[/-]\d\d[/-]\d{4}) (?:for|at|of|@) (?:INR|Rs\.?|₹)\s?(?P<n>[\d,]+(?:\.\d+)?)", re.I)


def rta_processed(text, received):
    return [{"kind": "mf", "date": dt.datetime.strptime(m.group("d").replace("-", "/"), "%d/%m/%Y").date().isoformat(), "fund": m.group("f").strip(),
             "amount": money(m.group("a")), "units": money(m.group("u")), "nav": money(m.group("n")),
             "type": "Sell" if re.search("redemption", m.group("what"), re.I) else "Buy", "platform": "RTA",
             "plan": "Direct" if re.search(r"\bdirect\b", m.group("f"), re.I) else None} for m in RTA_PROCESSED.finditer(text)]


def coin_v3(text, received):
    """Coin 3.0 (2026+) order mails. Purchases: 'Purchase confirmation Fund Amount EXAMPLE FLEXI CAP FUND - DIRECT PLAN GROWTH
    Folio no.: 12345678, NAV: 50.00 ₹10000.0 200.000'. Failed orders: 'Order failed Fund Remarks EXAMPLE FUND - DIRECT PLAN -
    GROWTH Payment not initiated from client end Order value: ₹5000.0000' (no units; any debit is refunded).
    Redemptions carry no folio: 'Redemption success Fund Amount EXAMPLE MID CAP FUND - DIRECT PLAN - GROWTH NAV: ₹100.00
    ₹10000.00 100.000 units'. 'Order placed' mails (STP/SWP triggers, 'Sell 10.000 units Monthly') are orders, not fills:
    the fills arrive later as allotment/redemption reports, so an order-only mail is noise."""
    out = []
    # sections: "Purchase confirmation" / "Allotment success" / "SIP ..." -> Buy, "Redemption ..." -> Sell; each lists fund rows
    # row: FUND Folio no.: N, NAV: [₹]X [Stamp Duty: ₹Y] ₹AMOUNT UNITS [units]
    body = text.split("Order failed", 1)[0]
    secs = [(m.start(), "Sell" if m.group(1) == "Redemption" else "Buy")
            for m in re.finditer(r"\b(Purchase|Allotment|SIP|Redemption)\b(?: confirmation| success| report)?", body)]
    for m in re.finditer(r"([A-Z][A-Z0-9 &\-]+?FUND[A-Z0-9 &\-]*?)(?: Folio no\.?: ?[\d/]+,)? NAV: ?₹? ?([\d,.]+)(?: Stamp Duty: ?₹? ?[\d,.]+)? ₹ ?([\d,.]+) ([\d,.]+)(?: units)?", body):
        typ = next((t for pos, t in reversed(secs) if pos < m.start()), "Buy")
        fund = re.sub(r"^(?:.*?\b(?:Fund Amount|units)\s+)", "", m.group(1)).strip()
        out.append({"kind": "mf", "date": received.date().isoformat(), "fund": fund, "nav": money(m.group(2)),
                    "amount": money(m.group(3)), "units": money(m.group(4)), "type": typ,
                    "platform": "Zerodha Coin", "plan": "Direct" if "DIRECT" in fund else None})
    failed = text.split("Order failed", 1)[1] if "Order failed" in text else ""
    for m in re.finditer(r"([A-Z][A-Z0-9 &\-]+?FUND[A-Z0-9 &\-]*?) ([A-Z][a-z][^₹]*?) Order value: ?₹ ?([\d,.]+)", failed):
        out.append({"kind": "mf_failed", "date": received.date().isoformat(), "fund": m.group(1).strip(" -"),
                    "reason": m.group(2).strip(), "amount": money(m.group(3)), "platform": "Zerodha Coin"})
    if not out and re.search(r"\bOrder placed\b", text):
        return [{"kind": "noise"}]
    return out


# labelled confirmation, any platform: "SCHEME NAME Example Flexi Cap Fund Direct Growth SIP AMOUNT ₹4999.75 UNITS ALLOCATED
# 123.456 NAV 40.50" (labels in capitals, values after them)
LABELLED_ALLOT = re.compile(r"SCHEME NAME\s+(?P<f>.+?)\s+(?P<sip>SIP\s+)?(?:ORDER\s+|INVESTMENT\s+|PURCHASE\s+)?AMOUNT\s+(?:₹|Rs\.?|INR)?\s?(?P<a>[\d,]+(?:\.\d+)?)"
                            r"\s+UNITS\s+(?:ALLOCATED|ALLOTTED)\s+(?P<u>[\d,]+(?:\.\d+)?)\s+NAV\s+(?:₹|Rs\.?)?\s?(?P<n>[\d,]+(?:\.\d+)?)")


def labelled_allotment(text, received, platform):
    out = []
    for m in LABELLED_ALLOT.finditer(text):
        f = m.group("f").strip()
        out.append({"kind": "mf", "date": received.date().isoformat(), "fund": f, "amount": money(m.group("a")),
                    "units": money(m.group("u")), "nav": money(m.group("n")), "type": "SIP" if m.group("sip") else "Buy",
                    "platform": platform, "plan": "Direct" if re.search(r"direct", f, re.I) else None})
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
    # coins moved in from another wallet or exchange: held from now on; no rupee amount, so priced at the day's close
    m = re.search(r"A deposit of ([\d.]+) (\w+) to Your WazirX account has been completed", text, re.I)
    if m and m.group(2).upper() != "INR":
        return [{"kind": "trade", "date": d, "asset_class": "Crypto", "asset_hint": m.group(2).upper(), "type": "Buy",
                 "units": money(m.group(1)), "price": None, "amount": None, "currency": "INR", "platform": "WazirX"}]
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

# US brokers name the company, not the ticker. Common names here; anything else: config "us_stock_tickers" {"Company Name": "TICKER"}
US_TICKERS = {
    "apple": "AAPL", "microsoft": "MSFT", "alphabet class a": "GOOGL", "alphabet class c": "GOOG", "alphabet": "GOOGL", "amazon.com": "AMZN",
    "amazon": "AMZN", "nvidia": "NVDA", "meta platforms": "META", "tesla": "TSLA", "advanced micro devices": "AMD", "netflix": "NFLX",
    "intel": "INTC", "broadcom": "AVGO", "qualcomm": "QCOM", "oracle": "ORCL", "salesforce": "CRM", "adobe": "ADBE", "cisco systems": "CSCO",
    "ibm": "IBM", "international business machines": "IBM", "uber technologies": "UBER", "airbnb": "ABNB", "paypal holdings": "PYPL",
    "walt disney": "DIS", "disney": "DIS", "coca-cola": "KO", "pepsico": "PEP", "johnson & johnson": "JNJ", "visa": "V", "mastercard": "MA",
    "jpmorgan chase": "JPM", "berkshire hathaway class b": "BRK-B", "berkshire hathaway": "BRK-B", "walmart": "WMT", "costco wholesale": "COST",
    "palantir technologies": "PLTR", "snowflake": "SNOW", "shopify": "SHOP", "spotify technology": "SPOT", "crowdstrike holdings": "CRWD",
    "taiwan semiconductor manufacturing": "TSM", "asml holding": "ASML", "micron technology": "MU", "arm holdings": "ARM", "aaon": "AAON",
    "vanguard s&p 500 etf": "VOO", "spdr s&p 500 etf trust": "SPY", "invesco qqq trust": "QQQ", "ishares core s&p 500 etf": "IVV",
}


def us_ticker(name):
    """'Amazon.com Inc.' -> 'AMZN'. Config "us_stock_tickers" wins; an unknown name is kept as is (and shows up as unpriced)."""
    from .institutions import _cfg_get
    def norm(s):                      # case, dots and commas don't matter: "Amazon.com Inc." == "amazon.com"
        s = re.sub(r"[.,]", "", s.lower())
        s = re.sub(r"\s+(?:inc|corp|corporation|co|ltd|plc|holdings?|company|limited)\b", "", s)
        return re.sub(r"\s+", " ", s).strip()
    key = norm(name)
    mine = {norm(k): v for k, v in (_cfg_get("us_stock_tickers") or {}).items()}
    base = {norm(k): v for k, v in US_TICKERS.items()}
    return mine.get(key) or base.get(key) or base.get(key.replace(" class a", "")) or name.strip().upper()


def indmoney_us_order(subject, text, received):
    """INDmoney Global: 'BUY order of Nvidia for $118 is successful' + 'Ticker: Nvidia Amount: $118 Price: $146.27 Shares: 0.804266'.
    Returns [] for orders that never happened (cancelled/failed) and None for anything that is not a US order mail."""
    m = re.match(r"\s*(BUY|SELL) order of (.+?)(?: for \$[\d,.]+)? is (successful|cancelled|failed|rejected)", subject, re.I)
    if not m and not re.search(r"^\s*(?:BUY|SELL) order of .+ is (?:cancelled|failed)", subject, re.I):
        return None
    if not m or m.group(3).lower() != "successful":
        return [{"kind": "noise"}]
    f = re.search(r"Ticker: (?P<n>.+?) Amount: \$(?P<amt>[\d,.]+) Price: \$(?P<px>[\d,.]+) Shares: (?P<sh>[\d.]+)", text)
    if not f:
        return []
    side = "Sell" if m.group(1).upper() == "SELL" else "Buy"
    return [{"kind": "trade", "date": received.date().isoformat(), "asset_class": "US Stocks", "asset_hint": us_ticker(f.group("n")),
             "type": side, "units": money(f.group("sh")), "price": money(f.group("px")), "amount": money(f.group("amt")),
             "currency": "USD", "platform": "INDmoney"}]


NEWSLETTER = re.compile(r"digest|highlights|newsletter|weekly|monthly recap|market (?:wrap|update|outlook)|webinar|& more\b", re.I)


def broker_generic(plat, subject, text, received):
    out = []
    if NEWSLETTER.search(subject or ""):          # market news mails narrate other people's trades ("FIIs sold 37 crore ...")
        return out
    d = (parse_date(text, received.date(), 30) or received.date()).isoformat()
    # the ticker must really be upper case: matching it case-insensitively turned prose ("sold ... in", "... year") into symbols
    for m in re.finditer(r"(?i)\b(bought|sold|buy order|sell order|purchased)\b[^.]{0,40}?" + NUM +
                         r"\s*(?:shares?|qty|units?|quantity)?\s*(?:of\s+)?(?-i:([A-Z][A-Z0-9&\-.]{1,20}))\b"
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


# ---------------------------------------------------------------- corporate actions, IPO allotments, gold bonds
_DMY = lambda d: dt.datetime.strptime(d, "%d/%m/%Y").date().isoformat()
_WHY = [(r"BONUS", "Bonus"), (r"ARRANGEMENT|DEMERGER", "Demerger"), (r"SPLIT|SUB-?DIVISION", "Split")]
_ROMAN = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]


def _event(name, typ, date, ratio=None, units=None, isin=None):
    """A corporate action as a 'trade' record whose type is Bonus / Split / Demerger: no money moves, so it carries no
    price; `ratio` is units after / units before when the message states it. resolve sizes it from the ledger."""
    return {"kind": "trade", "company": True, "date": date, "asset_class": "Stocks", "asset_hint": name.strip(" .,-"),
            "type": typ, "units": units, "price": None, "amount": None, "ratio": ratio, "isin": isin}


def corporate_action(subject, text, received):
    """Depository and broker notices of a bonus, split or demerger. None when the message is none of these."""
    m = re.search(r"CREDITED IN A/C \*?\S+\s+(?:([\d,]+(?:\.\d+)?)\s+)?SHARES OF (.+?) TOWARDS ([A-Z][A-Z -]+?) ON (\d\d/\d\d/\d{4})", text)
    if m:
        typ = next((t for p, t in _WHY if re.search(p, m.group(3))), None)
        return [_event(re.split(r"#", m.group(2))[0], typ, _DMY(m.group(4)), units=money(m.group(1)) if m.group(1) else None)] if typ else []
    m = re.search(r"STOCK SPLIT BY (.+?)\s+([\d,]+(?:\.\d+)?) SHARES DEBITED AND\s+([\d,]+(?:\.\d+)?)?\s*SHARES CREDITED.*? ON (\d\d/\d\d/\d{4})", text)
    if m:
        old, new = money(m.group(2)), money(m.group(3)) if m.group(3) else None
        return [_event(m.group(1), "Split", _DMY(m.group(4)), ratio=new / old if new and old else None)]
    m = re.search(r"(?i)\b([A-Z][\w&.\- ]{1,60}?) (?:recently )?announced a bonus issue (?:at|in) the ratio (\d+)\s*:\s*(\d+)", text)
    if m:
        rd = re.search(r"(?i)record date\s*(?:of|is|as)?\s*(\d{1,2}[- ][A-Za-z]{3,9}[- ]\d{2,4})", text)
        d = parse_date(rd.group(1)) if rd else None
        return [_event(m.group(1), "Bonus", (d or received.date()).isoformat(), ratio=1 + int(m.group(2)) / int(m.group(3)))]
    m = re.search(r"(?i)shares of (.+?) have undergone a stock split from a face value of (?:₹|Rs\.?|INR)\s?([\d.]+) to (?:₹|Rs\.?|INR)\s?([\d.]+)", text)
    if m:
        rd = re.search(r"(?i)record date\s*(\d{1,2} [A-Za-z]{3,9} \d{4})", text)
        d = parse_date(rd.group(1)) if rd else None
        return [_event(m.group(1), "Split", (d or received.date()).isoformat(), ratio=float(m.group(2)) / float(m.group(3)))]
    m = re.search(r"(?i)shares of (.+?)\s*\(([A-Z][A-Z0-9&]{1,15})\) have been credited.{0,200}?demerger", text)
    if m:
        rd = re.search(r"(?i)record date\s*\(?\s*([A-Za-z]{3,9} \d{1,2}, \d{4}|\d{1,2} [A-Za-z]{3,9} \d{4})", text)
        r = re.search(r"(?i)received (\d+) shares? of \S+ for every (\d+) shares?", text)
        d = parse_date(rd.group(1)) if rd else None
        return [_event(m.group(2), "Demerger", (d or received.date()).isoformat(), ratio=int(r.group(1)) / int(r.group(2)) if r else None)]
    if re.search(r"(?i)announced a Demerger Scheme", text):
        return [{"kind": "noise"}]       # announcement only; the credit is confirmed by the depository / listing notice
    return None


def ipo_allotment(subject, text, received):
    """Registrar's allotment advice: shares allotted at the offer price (none allotted: noise)."""
    co = re.search(r"(?i)^(.+?)\s*-\s*IPO\s*-\s*Allotment Advice", (subject or "").strip())
    m = re.search(r"(?i)Allotted at the Offer Price\s*\d?\.?\s*Offer Price per Equity Share\s*\(\s*Rs\.?\s*\)\s*\S+\s+\S+\s+"
                  r"([\d,]+(?:\.\d+)?)\s+(\d[\d,]*)\s+([\d,]+(?:\.\d+)?)", text)
    if not co or not m:
        return None
    n, px = money(m.group(2)), money(m.group(3))
    if not n:
        return [{"kind": "noise"}]
    return [{"kind": "trade", "company": True, "primary": True, "date": received.date().isoformat(), "asset_class": "Stocks",
             "asset_hint": co.group(1).strip(), "type": "Buy", "units": n, "price": px, "amount": n * px}]


def gold_bond_order(text, received):
    """'Your Sovereign Gold Bond order has been processed ... SGB222304 10 ₹ 55,610.00' (series code: SGB<yy><yy><nn>)."""
    if not re.search(r"(?i)Sovereign Gold Bond order has been processed", text):
        return None
    out = []
    for m in re.finditer(r"\bSGB(\d\d)(\d\d)(\d\d)\s+(\d+)\s+(?:₹|Rs\.?|INR)\s?([\d,]+(?:\.\d+)?)", text):
        y0, y1, ser = m.group(1), m.group(2), int(m.group(3))
        out.append({"kind": "trade", "company": True, "primary": True, "date": received.date().isoformat(), "asset_class": "Gold",
                    "asset_hint": f"SGB 20{y0}-{y1} Series {_ROMAN[ser] if ser < len(_ROMAN) else ser}",
                    "type": "Buy", "units": int(m.group(4)), "price": money(m.group(5)) / int(m.group(4)), "amount": money(m.group(5))})
    return out or None


def parse_invest(sender, subject, body, received):
    s = sender.lower()
    text = flat(body)
    for f in (lambda: corporate_action(subject, text, received), lambda: ipo_allotment(subject, text, received),
              lambda: gold_bond_order(text, received)):
        r = f()
        if r is not None:
            return r
    if RTA_PROCESSED.search(text):
        return rta_processed(text, received)
    if "cdslindia" in s and re.search(r"transactions in your demat", subject, re.I):
        return cdsl_demat(subject, text, received)
    if "coinmailer.zerodha" in s and re.search(r"allotment", subject, re.I):
        return coin_allotment(text, received)
    if "coinmailer.zerodha" in s and re.search(r"redemption", subject, re.I):
        return coin_redemption(text, received)
    if "noreply-coin@" in s and re.search(r"allotment|order report|redemption|order\(?s?\)? (?:placed|triggered)", subject, re.I):
        return coin_v3(text, received)
    if "zerodha" in s and re.search(r"SIP mandate order|SIP Auto step-up|SIP (?:created|registered)", text, re.I):
        return [{"kind": "noise"}]       # SIP set-up / schedule notice: no money moves; instalments arrive as allotments
    if ("kfintech" in s or "camsonline" in s) and re.search(r"confirm|transaction is successful|allot|switch", subject, re.I):
        return kfin_cams(subject, text, received)
    if "epfindia" in s or "epfo" in s:
        return epf(text, received)
    if "cra-alerts@nsdl" in s:
        return nps(text, received)
    if re.search(r"utimf|motilaloswal|amc|mutual ?fund|\bmf", s) or MF_TXN.search(text):
        return amc_sms(text, received)          # any fund house: known wordings first, then field extraction
    if re.search(r"\bTrade Confirmation\b.*\bClient Code\b", text, re.I):
        return [{"kind": "noise"}]              # exchange value summary: no instrument; trades come from contract notes
    if "wazirx" in s:
        return wazirx(subject, text, received)
    plat = next((v for k, v in PLATFORMS.items() if k in s), None)
    if plat == "INDmoney":
        us = indmoney_us_order(subject, text, received)
        if us is not None:
            return us
    if plat and LABELLED_ALLOT.search(text):
        return labelled_allotment(text, received, plat)
    if plat:
        # Groww / INDmoney MF confirmations look like RTA mails
        if re.search(r"units? (?:have been )?allot|SIP .*(?:processed|success)|NAV", text, re.I):
            r = kfin_cams(subject, text, received)
            for x in r:
                x["platform"] = plat
            return r
        return broker_generic(plat, subject, text, received)
    return []
