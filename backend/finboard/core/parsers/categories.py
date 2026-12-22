"""Spending categories from the merchant + the transaction sentence only (never bank footers)."""
import re

# ---------------------------------------------------------------- categorisation (merchant + transaction sentence only)
RULES = [
    ("card_payment", "Card Payments", r"credit card (?:bill|payment)|card payment|cc ?(?:bill|payment)|\bCRED\b|CRED ?Club|credclub|BBPS|ccpay|autopay.*card|payment received"),
    ("investment", "Investments", r"^BSE \||/BSE\b|axis .*(?:fund|oppo|opp\b)|/OGGP|/MCGP|/MCRG|IPPF|PPF|liquiloan|ndx p2p|lenden|groww|zerodha|indian ?cle|indian clearing|\bICCL\b|nse clearing|bse ?ltd|mutual fund|\bmf\b|coindcx|wazirx|binance|indmoney|indstocks|razorpay tpv|\btpv transaction|vested|precize|\bPPF\b|\bnps\b|kfin|cams|bse star|nach.*fund|nextbillion|billionbrains"),
    ("income", "Salary", r"salary|sal cr|payroll|\bSAL-"),
    ("income", "Interest & Dividends", r"\bint\.? ?(?:pd|paid|cr)|interest|dividend|DIV\d|INTERIMDIV|FINALDIV|ACH-CR|\bdiv\b"),
    ("refund", "Refunds", r"refund|reversal|cashback|chargeback"),
    ("spend", "Food & Dining", r"swiggy|zomato|eatsure|bundl tech|domino|pizza|mcdonald|kfc|starbucks|cafe|restaurant|burger|chaayos|haldiram|bakery|dhaba|biryani|"
                              r"chole|bhature|lunch home|\bbrew(?:ery|ing|pub)|\bsweets\b|\bchai|samosa|kitchen|eatery|canteen|\bbar (?:and|&)|liquor|liquidz|magicpin"),
    ("spend", "Groceries", r"blinkit|zepto|bigbasket|instamart|dmart|grofers|jiomart|nature'?s basket|more retail|grocery|super ?market|kirana|milk|dairy"),
    ("spend", "Shopping", r"amazon|flipkar|myntra|ajio|nykaa|meesho|tata ?cliq|croma|reliance digital|decathlon|ikea|uniqlo|h&m|zara|lenskart|duty free|dufry|ultrahuman|apple|westside|skechers|sephora|snitch|many?avar|\bcloth|\bappare|\btailor|delhivery|blue ?dart"),
    ("spend", "Travel", r"uber|\bola\b|rapido|irctc|indian ra|makemytrip|goibibo|indigo|air ?india|vistara|akasa|cleartrip|yatra|airbnb|booking\.com|agoda|fastag|metro|redbus|ixigo|\bibibo|zoomcar"),
    ("spend", "Fuel", r"petrol|fuel|hpcl|bpcl|indian ?oil|iocl|\bshell\b|hp pay|filling"),
    ("spend", "Bills & Utilities", r"dreamplug|excitel|electricity|bescom|tata power|adani elec|water bill|\bgas\b|broadband|airtel|\bjio\b|vodafone|act fibernet|reliance ?jio|recharge|\bdth\b|tata play|billdesk|gpay utilit|parivahan"),
    ("spend", "Rent & Housing", r"\brent\b|nobroker|housing|maintenance|society|landlord"),
    ("spend", "Entertainment", r"netflix|prime video|hotstar|spotify|youtube|bookmyshow|\bpvr\b|inox|google play|steam|playstation|sony ?liv|zee5"),
    ("spend", "Health", r"pharm|apollo|medplus|1mg|netmeds|practo|hospital|\bhospi\b|\bclini|diagnostic|dental|dermat|cult\.?fit|cure ?fit|\bgym\b"),
    ("spend", "Insurance", r"insurance|\blic\b|policybazaar|acko|hdfc ergo|icici lombard|star health"),
    ("spend", "Education", r"udemy|coursera|school|college|tuition|course|institute|univer|iiit"),
    ("spend", "EMI & Loans", r"\bemi\b|\bloan\b|bajaj fin|PRINCIPAL AMOUNT AMORTI|INTEREST AMOUNT AMORTI|amortization|EMI ?CONV|<\d{1,2}/\d{1,2}>"),
    ("spend", "Taxes", r"\bcbdt\b|income ?tax|direct tax|advance tax|self assessment tax|\btin ?2"),
    ("spend", "Fees & Charges", r"charges|\bchrgs?\b|annual fee|\bfee\b|\b[cis]gst\b|gst on|penalty"),
    ("spend", "Cash", r"ATM withdrawal|\bATM\b|cash withdrawal|\bcwdr\b"),
    ("spend", "Wallets & UPI apps", r"paytm|phonepe|mobikwik|slice|amazon pay|google ?pay|bharatpe|cashfree|atom tech|razorpay|payu|billdesk"),
]


def categorize(direction, merchant, core, extra_rules=(), self_patterns=(), account_type=None, label=None):
    """(kind, category). account_type ('bank'/'card'/...) enforces the kind matrix: on a card account a debit is a
    purchase, never a card payment, even when it was paid "via" a payments app (UPI on credit card, CRED Pay). `label` is the cleaned merchant name the dashboard
    shows: the user's own rules (extra_rules, self_patterns) match it as well as the bank's raw text."""
    hay = f"{merchant or ''} | {core or ''}"
    on_card_debit = account_type == "card" and direction == "debit"
    for p in self_patterns:
        if re.search(p, merchant or "", re.I) or (label and re.search(p, label, re.I)):
            return "transfer", "Own accounts"
    own = len(extra_rules)
    for i, (kind, cat, pat) in enumerate(list(extra_rules) + RULES):
        if re.search(pat, hay, re.I) or (i < own and label and re.search(pat, label, re.I)):
            if kind in ("income", "refund") and direction == "debit":
                continue
            if kind == "card_payment":
                if on_card_debit:
                    continue                    # "Paid via CRED" on the card itself is a purchase: keep looking
                return "card_payment", "Card Payments"
            if kind == "investment":
                return ("investment", cat or "Investments") if direction == "debit" else ("redemption", "Investment redemptions")
            if kind == "spend" and direction == "credit":
                return "refund", "Refunds"
            return kind, cat
    if re.search(r"P2A|IMPS|NEFT|RTGS", core or ""):
        return ("income", "Received from people") if direction == "credit" else ("spend", "Paid to people")
    return ("income", "Other income") if direction == "credit" else ("spend", "Other")
