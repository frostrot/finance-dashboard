"""Sense checks (ported from PR #2): numbers a person would instantly distrust, each explained in one line and linked to
the rows behind it. They feed the Overview's "Needs attention" list (summary.attention) and change no data.

All thresholds are relative to the user's own history or to plain impossibilities (a negative bank balance), never to a
particular person, bank or amount. Rows are frame.load rows (kinds already adjusted: own transfers are 'transfer').
"""
import datetime as dt
import re
import statistics

UNNAMED = ("Other", "Wallets & UPI apps", "Paid to people", "Uncategorised")      # spend that names no merchant
UNNAMED_IN = ("Other income", "Received from people")
PEOPLE = ("Wallets & UPI apps", "Paid to people")


def _inr(v):
    a = abs(v)
    s = f"₹{a / 1e7:.2f} Cr" if a >= 1e7 else f"₹{a / 1e5:.2f}L" if a >= 1e5 else f"₹{a / 1e3:.1f}k" if a >= 1e3 else f"₹{a:.0f}"
    return ("−" if v < 0 else "") + s


def rupees(v):
    """Whole rupees with Indian digit groups: −₹1,85,982."""
    s = str(round(abs(v)))
    head, tail = s[:-3], s[-3:]
    head = re.sub(r"(?<=\d)(?=(?:\d\d)+$)", ",", head)
    return ("−" if round(v) < 0 else "") + "₹" + (f"{head},{tail}" if head else tail)


def _nameless(t):
    return t.get("merchant") in (None, "", "Unknown")


def _month(m):
    return dt.date.fromisoformat(m + "-01").strftime("%B %Y")


def checks(rows, series, accts=(), today=None):
    today = today or dt.date.today()
    cur = today.strftime("%Y-%m")
    out = []
    spend = [t for t in rows if t["kind"] == "spend" and t["direction"] == "debit"]

    # 1. a month of spending far above the person's own normal, and whether nameless payments explain it
    done = [s for s in series if s["month"] != cur and s.get("status") != "missing" and (s["spend"] or s["income"])]
    for s in done[-3:]:
        prior = [x["spend"] for x in done if x["month"] < s["month"]][-6:]
        if len(prior) < 3:
            continue
        base = statistics.median(prior)
        if not base or s["spend"] <= max(1.8 * base, base + 50000):
            continue
        month_rows = [t for t in spend if t["ts"][:7] == s["month"]]
        nameless = sum(t["amount"] for t in month_rows if t["amount"] >= 20000 and _nameless(t) and t["category"] in UNNAMED)
        share = nameless / s["spend"] if s["spend"] else 0
        if share >= 0.25:
            out.append({"level": "warning", "kind": "spend_spike",
                        "text": f"{_month(s['month'])} spending looks too high: {_inr(s['spend'])} vs your usual {_inr(base)}, and "
                                f"{_inr(nameless)} of it is large payments naming no payee (often your own money moving)",
                        "amount": nameless, "link": {"page": "cashflow", "month": s["month"]}})
        else:
            out.append({"level": "info", "kind": "spend_spike",
                        "text": f"{_month(s['month'])} spending was {s['spend'] / base:.1f}× your usual {_inr(base)}, mostly named merchants",
                        "amount": s["spend"], "link": {"page": "cashflow", "month": s["month"]}})

    # 2. big debits in the last 60 days that name nobody (counted as spending)
    since60 = (today - dt.timedelta(days=60)).isoformat()
    big_out = [t for t in spend if t["ts"][:10] >= since60 and t["amount"] >= 25000 and _nameless(t) and t["category"] in UNNAMED]
    if big_out:
        top = max(big_out, key=lambda t: t["amount"])
        out.append({"level": "warning", "kind": "nameless_outflows",
                    "text": f"{len(big_out)} large payment(s) in 60 days name no payee ({_inr(sum(t['amount'] for t in big_out))}); "
                            "if any was a transfer or an investment, a category rule fixes it everywhere",
                    "amount": sum(t["amount"] for t in big_out), "link": {"page": "activity", "txn": top["id"]}})

    # 3. a big share of spending is UPI payments to individuals: the usual home of "my other account", family or rent
    since90 = (today - dt.timedelta(days=90)).isoformat()
    recent = [t for t in spend if t["ts"][:10] >= since90]
    to_people = [t for t in recent if t["category"] in PEOPLE]
    tot, tot_people = sum(t["amount"] for t in recent), sum(t["amount"] for t in to_people)
    if tot_people >= 50000 and tot and tot_people / tot >= 0.25:
        out.append({"level": "info", "kind": "person_payments",
                    "text": f"{tot_people / tot:.0%} of spending in 90 days went to individuals by UPI ({_inr(tot_people)}); "
                            "anyone on that list who is you or family deserves a rule",
                    "amount": tot_people, "link": {"page": "cashflow", "category": to_people[0]["category_key"]}})

    # 4. big credits in the last 90 days that name nobody (counted as income)
    mystery = [t for t in rows if t["kind"] == "income" and t["direction"] == "credit" and t["ts"][:10] >= since90
               and t["amount"] >= 50000 and _nameless(t) and t["category"] in UNNAMED_IN]
    if mystery:
        top = max(mystery, key=lambda t: t["amount"])
        out.append({"level": "warning", "kind": "nameless_credits",
                    "text": f"{len(mystery)} large credit(s) in 90 days name no sender ({_inr(sum(t['amount'] for t in mystery))}) "
                            "and are counted as income; a bonus, a refund, a loan or your own money?",
                    "amount": sum(t["amount"] for t in mystery), "link": {"page": "activity", "txn": top["id"]}})

    # 5. a bank balance below zero cannot be right: a credit is missing
    for a in accts:
        if a.get("account_type") == "bank" and not a.get("stale") and a["balance"] < -1:
            out.append({"level": "serious", "kind": "negative_balance",
                        "text": f"{a['account']} shows {_inr(a['balance'])}; a bank balance cannot be negative, so a credit is missing",
                        "amount": a["balance"], "link": {"page": "accounts", "account": a["account_key"]}})

    # 6. a 12-month savings rate that cannot be true
    last12 = [s for s in done if s["income"] or s["spend"]][-12:]
    inc, sp = sum(s["income"] for s in last12), sum(s["spend"] for s in last12)
    if len(last12) >= 6 and inc > 0:
        rate = (inc - sp) / inc
        if rate < -0.1 or rate > 0.85:
            out.append({"level": "warning", "kind": "savings_rate_odd",
                        "text": f"A {rate:.0%} savings rate over {len(last12)} months is unlikely: income or spending is badly "
                                "under- or over-counted (a missing account, or transfers counted as income or spend)",
                        "link": {"page": "cashflow"}})

    # 7. likely duplicates: same account, amount and direction within ~an hour (60 days). Several instalments of one size
    # (SIPs), card bills and own transfers repeat by design, and two rows with different balances after them both happened
    seen, dupes = {}, []
    for t in sorted((t for t in rows if t["ts"][:10] >= since60 and t["amount"] >= 5000 and t["kind"] in ("spend", "income")
                     and not t.get("linked_trade_id")), key=lambda t: t["ts"]):
        k = (t["account_key"], t["direction"], t["amount"])
        prev = seen.get(k)
        both = prev and None not in (prev.get("balance_after_p"), t.get("balance_after_p"))
        if prev and not (both and prev["balance_after_p"] != t["balance_after_p"]) and (dt.datetime.fromisoformat(t["ts"]) - dt.datetime.fromisoformat(prev["ts"])).total_seconds() <= 3600:
            dupes.append(t)
        seen[k] = t
    if dupes:
        out.append({"level": "info", "kind": "duplicates",
                    "text": f"{len(dupes)} payment(s) look like duplicates (same account and amount within an hour)",
                    "amount": sum(t["amount"] for t in dupes), "link": {"page": "activity", "txn": dupes[0]["id"]}})
    return out
