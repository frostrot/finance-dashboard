"""Monthly cash flow: income, spending, savings, investing, and how complete each month's data is.

Definitions (docs/DATA_PLAN.md section 4). All sums are integer paise; rupees are produced at the end.
  income        = sum of credits with kind 'income'
  gross_spend   = sum of debits with kind 'spend'
  refunds       = sum of credits with kind 'refund'
  received_back = money from people netted against spending (settings people_credits = "net_against_spend")
  family_in     = inbound transfers from family accounts: reported, neither income nor netted
  spend         = gross_spend - refunds - received_back       (net spend; what the month cost)
  essential     = gross spend in the essential groups (refunds are not attributed to a group)
  savings       = income - spend
  savings_rate  = savings / income                            (None when the month has no real income: income below
                                                              MIN_INCOME_SHARE of the median income of months with income)
  invested      = Buy + SIP amounts from the trade ledger, excluding payroll classes (EPF by default)
  redeemed      = Sell amounts from the trade ledger, excluding payroll classes
  net_invested  = invested - redeemed
  payroll_invested = Buy amounts in payroll classes (deducted from salary, never seen as bank income)
  unallocated   = savings - net_invested                      (what stayed as cash, or came out of it if negative)
Kinds card_payment, transfer, investment (bank side) and redemption never enter income or spend; internal movements
(v_ledger.internal) are relabelled transfer by frame.load.

Month status (RULINGS C7), from per-account coverage (v_month_coverage):
  partial   the current month
  before_data  before the ledger's first row (a new install): nothing to flag
  missing   no account has a row
  gaps      a regular source account (see completeness) has no row and no statement covering it; `gaps` lists them
  complete  otherwise
Only complete months feed averages, burn and comparisons-vs-average.
"""
import datetime as dt
from collections import defaultdict

from . import store
from .periods import month_keys

MIN_INCOME_SHARE = 0.25          # a month earning under a quarter of the usual has no meaningful savings rate

FIELDS = ("income", "gross_spend", "refunds", "received_back", "family_in", "essential", "invested", "redeemed",
          "payroll_invested")


def investing_by_month(con, settings, start=None, include_family=False):
    payroll = set(settings.get("payroll_classes") or [])
    out = defaultdict(lambda: {"invested": 0, "redeemed": 0, "payroll_invested": 0})
    for t in store.trades(con, include_family=include_family):
        if start and t["date"] < str(start)[:10]:
            continue
        m = out[t["date"][:7]]
        if t["asset_class"] in payroll:
            if t["type"] in ("Buy", "SIP"):
                m["payroll_invested"] += t["amount_p"]
        elif t["type"] in ("Buy", "SIP"):
            m["invested"] += t["amount_p"]
        elif t["type"] == "Sell":
            m["redeemed"] += t["amount_p"]
    return out


def completeness(con, keys, today, include_family=False):
    """month -> {"status", "gaps": [{key, label}]} from per-account coverage (v_month_coverage).

    An account is expected to report in every month from its first month up to the current month when it is a
    regular source: rows in >= 60 % of the months of its span, over a span of >= 6 months. Sporadic accounts (a wallet
    used twice a year) never create gaps; a regular source that goes silent, also at the end of the ledger, does.
    A month covered by a statement is not a gap."""
    allowed = store.included_account_keys(con, include_family)
    acct = defaultdict(dict)
    label, covered = {}, defaultdict(set)
    for c in store.month_coverage(con):
        if c["account_key"] not in allowed:
            continue
        acct[c["account_key"]][c["month"]] = c["rows"]
        label[c["account_key"]] = c["account"]
        if c["statement_covered"]:
            covered[c["account_key"]].add(c["month"])
    cur = today.strftime("%Y-%m")
    first = min((m for months in acct.values() for m in months), default=None)   # the ledger's first month
    rows_by = defaultdict(int)
    gaps = defaultdict(list)
    for k, months in acct.items():
        for m, n in months.items():
            rows_by[m] += n
        span = sorted(months)
        regular = len(span) >= 6 and sum(1 for m in span if months[m] > 0) >= 0.6 * len(span)
        if not regular:
            continue
        for m in keys:
            if span[0] <= m < cur and not months.get(m) and m not in covered[k]:
                gaps[m].append({"key": k, "label": label[k]})
    out = {}
    for k in keys:
        if k == cur:
            st = "partial"
        elif first is None or k < first:
            st = "before_data"                       # before any account's first row: nothing is missing yet
        else:
            st = "missing" if rows_by.get(k, 0) == 0 else "gaps" if gaps.get(k) else "complete"
        out[k] = {"status": st, "gaps": gaps.get(k, [])}
    return out


def monthly(con, rows, settings, start, end, today=None, include_family=False):
    """One row per calendar month in [start, end] from enriched ledger rows (frame.load) and the trade ledger."""
    today = today or dt.date.today()
    essential = set(settings.get("essential_groups") or [])
    keys = month_keys(start, end)
    acc = {k: dict.fromkeys(FIELDS, 0) | {"txn_count": 0} for k in keys}
    for t in rows:
        m = acc.get(t["month"])
        if m is None:
            continue
        m["txn_count"] += 1
        k, a = t["kind"], t["amount_p"]
        if k == "income" and t["direction"] == "credit":
            m["income"] += a
        elif k == "spend" and t["direction"] == "debit":
            m["gross_spend"] += a
            if t["group"] in essential:
                m["essential"] += a
        elif k == "refund" and t["direction"] == "credit":
            m["refunds"] += a
        elif k == "received_back" and t["direction"] == "credit":
            m["received_back"] += a
        elif k == "family_in" and t["direction"] == "credit":
            m["family_in"] += a
    inv = investing_by_month(con, settings, start, include_family)
    status = completeness(con, keys, today, include_family)
    paid = sorted(acc[k]["income"] for k in keys if acc[k]["income"] > 0)
    floor = paid[len(paid) // 2] * MIN_INCOME_SHARE if paid else 0
    out = []
    for k in keys:
        m = acc[k]
        m.update(inv.get(k, {}))
        spend = m["gross_spend"] - m["refunds"] - m["received_back"]
        sav = m["income"] - spend
        net_inv = m["invested"] - m["redeemed"]
        R = lambda p: p / 100
        out.append({"month": k, "income": R(m["income"]), "gross_spend": R(m["gross_spend"]), "refunds": R(m["refunds"]),
                    "received_back": R(m["received_back"]), "family_in": R(m["family_in"]),
                    "spend": R(spend), "essential_spend": R(m["essential"]), "savings": R(sav),
                    "savings_rate": sav / m["income"] if m["income"] > 0 and m["income"] >= floor else None,
                    "invested": R(m["invested"]), "redeemed": R(m["redeemed"]), "net_invested": R(net_inv),
                    "payroll_invested": R(m["payroll_invested"]), "unallocated": R(sav - net_inv),
                    "txn_count": m["txn_count"], "status": status[k]["status"], "gaps": status[k]["gaps"]})
    return out


def split(rows, by, start, end, top=8):
    """Month x key matrix of gross spend for stacked charts. Keys beyond `top` fold into 'others'.
    -> {"keys": [{key, label}], "rows": [{"month", "values": {key: rupees}}]}"""
    from .frame import KEY, LABEL
    keys = month_keys(start, end)
    mat = defaultdict(lambda: defaultdict(int))
    tot = defaultdict(int)
    labels = {}
    for t in rows:
        if t["kind"] != "spend" or t["direction"] != "debit" or t["month"] not in keys:
            continue
        k = str(t[KEY[by]])
        labels[k] = t[LABEL[by]]
        mat[t["month"]][k] += t["amount_p"]
        tot[k] += t["amount_p"]
    ranked = [k for k, _ in sorted(tot.items(), key=lambda x: (-x[1], x[0]))]
    keep, rest = ranked[:top], set(ranked[top:])
    out = []
    for m in keys:
        v = {k: mat[m].get(k, 0) / 100 for k in keep}
        if rest:
            v["others"] = sum(p for k, p in mat[m].items() if k in rest) / 100
        out.append({"month": m, "values": v})
    return {"keys": [{"key": k, "label": labels[k]} for k in keep] + ([{"key": "others", "label": f"{len(rest)} others"}] if rest else []),
            "rows": out}


def burn(series, n=6, field="spend"):
    """Mean of `field` over the last n complete months in `series`. -> (value, months used)"""
    good = [s[field] for s in series if s["status"] == "complete"][-n:]
    return (sum(good) / len(good), len(good)) if good else (None, 0)


def window_totals(series):
    sums = {f: round(sum(s[f] for s in series) * 100) for f in
            ("income", "spend", "refunds", "received_back", "family_in", "invested", "redeemed", "net_invested",
             "payroll_invested", "essential_spend", "unallocated")}
    inc, sp = sums["income"], sums["spend"]
    out = {k: v / 100 for k, v in sums.items()}
    out.update({"savings": (inc - sp) / 100, "savings_rate": (inc - sp) / inc if inc > 0 else None,
                "months": len(series), "complete_months": sum(1 for s in series if s["status"] == "complete")})
    return out
