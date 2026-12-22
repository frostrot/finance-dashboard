"""Dimensions shared by every analytic: category groups, payment rails, merchant keys and analytics settings.

Nothing here is about one person. Defaults describe the built-in categories (core/parsers/categories.py); a user can
regroup them, add their own categories and tune thresholds in config.json under "analytics" (see config.example.json).
"""
import re

from ..core.config import load_config

# Spending: group -> categories. Order is the display order. Categories a user invents in category_rules and doesn't
# place in a group land in OTHER_SPEND.
SPEND_GROUPS = {
    "Essentials": ["Rent & Housing", "Groceries", "Bills & Utilities", "Health", "Insurance", "Education", "Fuel",
                   "EMI & Loans"],
    "Lifestyle": ["Food & Dining", "Shopping", "Travel", "Entertainment"],
    "People & family": ["Paid to people", "Family support"],
    "Fees & charges": ["Taxes", "Fees & Charges"],
    "Unclassified": ["Other", "Uncategorised", "Wallets & UPI apps", "Cash"],
}
OTHER_SPEND = "Other spending"
INCOME_GROUPS = {
    "Earned": ["Salary"],
    "Investment income": ["Interest & Dividends"],
    "From people": ["Received from people"],
    "Other income": ["Other income", "Tax refunds"],
}
OTHER_INCOME = "Other income"
# kinds that are neither income nor spending: shown in the ledger, never in income/spend totals
KIND_GROUPS = {"refund": "Refunds", "investment": "Investments", "redemption": "Redemptions",
               "card_payment": "Card payments", "transfer": "Own transfers",
               "received_back": "Received back",            # money from people netted against spending
               "family_in": "Family support received"}     # inbound from a family account: neither income nor netted
PEOPLE_CATEGORIES = {"Received from people"}
# categories whose spend is not attributable to a real merchant category (the "review queue")
UNCLASSIFIED = {"Other", "Uncategorised", "Wallets & UPI apps", "Paid to people"}


DEFAULTS = {
    "essential_groups": ["Essentials"],
    "payroll_classes": ["EPF"],            # contributions deducted from salary: not paid from the bank, not "invested from cash"
    "liquid_name_pattern": r"liquid|overnight|money market|arbitrage",   # MF holdings counted as emergency money
    "liquid_classes": [],                  # whole asset classes counted as liquid (e.g. a sweep FD class)
    "emergency_fund_months": 6,
    "burn_months": 6,                      # complete months averaged for burn
    "rebalance_band": 0.05,                # +-5 percentage points before an allocation is "off target"
    "card_due_days": 20,                   # statement date -> payment due date, when the statement doesn't say
    "closed_accounts": [],                 # account keys to leave out of every total (closed accounts)
    "people_credits": "income",            # "income" | "net_against_spend": money received from people
    "goals": {},                           # e.g. {"fire": {"monthly_passive_income": 100000}} (see analytics/goals.py)
    "recurring_exclude_categories": ["Food & Dining", "Groceries", "Fuel", "Wallets & UPI apps", "Cash"],
    "complete_month_ratio": 0.5,           # a month with < this x the median monthly row count is "sparse"
}


def settings():
    """Analytics settings: built-in defaults overlaid with config.json "analytics" (unknown keys ignored)."""
    c = load_config()
    user = {k: v for k, v in (c.get("analytics") or {}).items() if not k.startswith("_")}
    out = {**DEFAULTS, **{k: v for k, v in user.items() if k in DEFAULTS}}
    out["spend_groups"] = _merge_groups(SPEND_GROUPS, user.get("spend_groups"))
    out["income_groups"] = _merge_groups(INCOME_GROUPS, user.get("income_groups"))
    out["target_allocation"] = {k: v for k, v in (c.get("target_allocation") or {}).items() if not k.startswith("_")}
    out["monthly_budget"] = {k: v for k, v in (c.get("monthly_budget") or {}).items() if not k.startswith("_")}
    return out


def _merge_groups(base, user):
    """User groups win: a category the user places in a group is removed from its default group."""
    if not user:
        return {g: list(cs) for g, cs in base.items()}
    placed = {c for cs in user.values() for c in cs}
    out = {g: [c for c in cs if c not in placed] for g, cs in base.items()}
    for g, cs in user.items():
        if g.startswith("_"):
            continue
        out[g] = list(dict.fromkeys(out.get(g, []) + list(cs)))
    return {g: cs for g, cs in out.items() if cs}


class Taxonomy:
    def __init__(self, s=None):
        s = s or settings()
        self.s = s
        self.spend = {c: g for g, cs in s["spend_groups"].items() for c in cs}
        self.income = {c: g for g, cs in s["income_groups"].items() for c in cs}
        self.spend_order = list(s["spend_groups"]) + [OTHER_SPEND, "Refunds"]
        self.income_order = list(s["income_groups"])

    def group(self, kind, category, stored=None):
        """The stored parent (schema category tree, already re-parented by config) wins; the defaults here cover rows
        without one."""
        cat = category or "Uncategorised"
        if stored and kind in ("spend", "income"):
            return stored
        if kind == "spend":
            return self.spend.get(cat, OTHER_SPEND)
        if kind == "income":
            return self.income.get(cat, OTHER_INCOME)
        return KIND_GROUPS.get(kind, "Other")

    def describe(self):
        return {"spend": [{"group": g, "categories": cs, "essential": g in self.s["essential_groups"]}
                          for g, cs in self.s["spend_groups"].items()],
                "income": [{"group": g, "categories": cs} for g, cs in self.s["income_groups"].items()],
                "other_kinds": [{"kind": k, "group": g} for k, g in KIND_GROUPS.items()],
                "fallback": {"spend": OTHER_SPEND, "income": OTHER_INCOME}}


# ---------------------------------------------------------------- payment rail (how the money moved)
# v_ledger.rail codes -> display labels
RAIL_LABELS = {"card": "Card", "upi": "UPI", "nach": "NACH / autopay", "imps": "IMPS", "neft": "NEFT", "rtgs": "RTGS",
               "atm": "ATM / cash", "cheque": "Cheque", "other": "Other bank"}
RAILS = tuple(RAIL_LABELS.values())


# ---------------------------------------------------------------- merchant identity
def merchant_label(m):
    """The label the v1 ledger uses (upper case, 40 chars), so drill-downs filter /api/txns?merchant= exactly."""
    m = (m or "").strip()
    return (m or "Unknown").upper()[:40]


_STOP = {"PAY", "PAYMENT", "PAYMENTS", "WWW", "COM", "IN", "CO", "THE", "PVT", "LTD", "LIMITED", "PRIVATE", "INDIA",
         "SERVICE", "SERVICES", "TECHNOLOGIES", "TECHNOLOGY", "TECHNOLOGI", "RETAIL", "ONLINE", "UPI", "BIL", "INF",
         "BILLDESK", "RAZORPAY", "PAYU", "CASHFREE",
         # payment-rail words name how money moved, not who received it
         "NEFT", "IMPS", "RTGS", "NACH", "ACH", "ECS", "MMT", "TRF", "TRANSFER", "CREDIT", "DEBIT", "UNKNOWN"}


def merchant_key(m):
    """A coarse identity for recurring detection: 'NETFLIX.COM 123', 'Netflix Entertainment' -> 'NETFLIX'."""
    toks = [t for t in re.findall(r"[A-Z]{3,}", (m or "").upper()) if t not in _STOP]
    return " ".join(toks[:2]) if toks else None


def rule_pattern(label):
    """A config.json category_rules pattern that matches this merchant label (anchored, regex-escaped)."""
    core = re.sub(r"\s+\d[\d\s]*$", "", label.strip())        # drop trailing reference numbers
    return "^" + re.escape(core[:30]).replace("\\ ", " ")
