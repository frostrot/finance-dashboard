"""Institution names: which bank / broker a sender or document belongs to, and your own accounts (config)."""
import re

BANKS = {r"icici": "ICICI", r"axis(?!mf)": "Axis", r"idfc": "IDFC First", r"hdfc": "HDFC", r"\bsbi\b|sbicard|onlinesbi|state bank": "SBI",
         r"kotak": "Kotak", r"yes ?bank": "Yes", r"indusind": "IndusInd", r"\bbob\b|bank of baroda|bankofbaroda": "Bank of Baroda",
         r"\bpnb\b|punjab national": "PNB", r"canara": "Canara", r"union bank": "Union", r"federal": "Federal", r"\brbl\b": "RBL",
         r"\bau ?(small finance)?bank|aubank": "AU", r"\bsbm\b|sbmbank": "SBM", r"\bdcb\b": "DCB Niyo", r"standard chartered|\bsc\.com": "Standard Chartered",
         r"hsbc": "HSBC", r"citi": "Citi", r"american ?express|amex": "Amex", r"onecard|one card": "OneCard"}


# brokers / depository participants, as they appear in demat statements and contract notes
BROKERS = {r"zerodha": "Zerodha", r"groww|nextbillion": "Groww", r"upstox|rksv": "Upstox", r"angel": "Angel One", r"\bdhan\b|raise securities": "Dhan",
           r"icici securities|icicidirect": "ICICIdirect", r"hdfc securities": "HDFC Securities", r"kotak securities": "Kotak Securities",
           r"5 ?paisa": "5paisa", r"motilal": "Motilal Oswal", r"paytm money": "Paytm Money", r"indmoney|indstocks": "INDmoney",
           r"sharekhan": "Sharekhan", r"axis securities|axisdirect": "Axis Direct", r"sbicap|sbi securities": "SBI Securities", r"fyers": "Fyers",
           r"e\*trade|etrade|morgan stanley at work": "E*TRADE", r"binance": "Binance", r"wazirx": "WazirX",
           # "vested" alone is also how RSU mails say shares released, so only the app's own names and phrasings count
           r"vestedfinance|vested finance|vf securities|(?:confirmation|statement) vested\b|\bvested (?:transaction|trade|account) ": "Vested"}
MF_PLATFORM = {"Zerodha": "Zerodha Coin"}            # a broker's MF product name, when it has its own


def broker_name(*texts):
    hay = " ".join(t for t in texts if t).lower()
    return next((v for k, v in BROKERS.items() if re.search(k, hay)), None)


def detect_bank(*texts):
    """The bank named by the first text that names one: pass the most telling first (sender, then subject, then body),
    so a statement that mentions a transfer from another bank is still its own bank's."""
    for t in texts:
        hit = next((v for k, v in BANKS.items() if t and re.search(k, t.lower())), None)
        if hit:
            return hit
    return None


def _cfg_get(key, default=None):
    try:
        from ..config import load_config
        return load_config().get(key, default)
    except SystemExit:
        return default


def _primary():
    """Your own savings account per bank, from config.json "primary_accounts" (used when an SMS only names the other party)."""
    try:
        from ..config import load_config
        return load_config().get("primary_accounts", {})
    except SystemExit:
        return {}
