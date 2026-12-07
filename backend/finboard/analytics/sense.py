"""Sense checks: does the data make sense? Each check looks for a number a person would instantly distrust, and says
what is odd, how big it is, what probably explains it and what to do. Nothing here changes data: it only explains.

A check is {id, level, tab, title, why, evidence, hint}:
    level     alert (a headline number is probably wrong) | warn (worth a look) | info (context)
    tab       where the dashboard shows it: overview | cash | invest | health
    evidence  rows the reader can verify: [{label, value, sub}] with value in rupees where numeric
All thresholds are relative to the user's own history, never to a particular person, bank or amount.
"""
import datetime as dt
import statistics

UNNAMED_OUT = ("Other", "Wallets & UPI apps", "Paid to people")          # debits that name no merchant
UNNAMED_IN = ("Other income", "Received from people")                     # credits that name no sender


def _inr(v):
    a = abs(v)
    s = f"₹{a / 1e7:.2f} Cr" if a >= 1e7 else f"₹{a / 1e5:.2f}L" if a >= 1e5 else f"₹{a / 1e3:.1f}k" if a >= 1e3 else f"₹{a:.0f}"
    return ("−" if v < 0 else "") + s


def _month(m):
    return dt.date.fromisoformat(m + "-01").strftime("%B %Y")


def _rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args)]


def monthly_flows(con, months=14):
    """Every kind of money movement per month, including the ones the headline figures deliberately leave out, so the
    reader can see that a big outflow was moved/invested rather than spent."""
    since = (dt.date.today().replace(day=1) - dt.timedelta(days=31 * (months - 1))).isoformat()
    out = {}
    for r in con.execute("""SELECT substr(ts,1,7) m, kind, direction, COUNT(*) n, SUM(amount) amt FROM txns
                            WHERE ts>=? GROUP BY 1,2,3""", (since,)):
        d = out.setdefault(r["m"], {"month": r["m"]})
        key = {"spend": "spend", "income": "income", "investment": "invested", "redemption": "redeemed", "card_payment": "card_bills",
               "refund": "refunds"}.get(r["kind"])
        if r["kind"] == "transfer":
            key = "moved_out" if r["direction"] == "debit" else "moved_in"
        if key == "spend" and r["direction"] == "credit":
            continue
        if key:
            d[key] = d.get(key, 0) + (r["amt"] or 0)
            d[key + "_n"] = d.get(key + "_n", 0) + r["n"]
    return [out[m] for m in sorted(out)]


def run(con, cf, p, hl):
    checks = []
    today = dt.date.today()
    series = [r for r in cf.get("series", []) if r.get("income") or r.get("spend")]

    # 1. a month of spending far above the person's own normal ---------------------------------------------------------
    for r in series[-4:]:
        prior = [x["spend"] for x in series if x["month"] < r["month"]][-6:]
        if len(prior) < 3 or r["month"] == today.strftime("%Y-%m") and today.day < 10:
            continue
        base = statistics.median(prior)
        if base and r["spend"] > max(1.8 * base, base + 50000):
            big = _rows(con, """SELECT substr(ts,1,10) d, account, amount, COALESCE(NULLIF(merchant,''),'(no payee name)') m, category FROM txns
                                WHERE kind='spend' AND direction='debit' AND substr(ts,1,7)=? ORDER BY amount DESC LIMIT 5""", (r["month"],))
            nameless = con.execute("""SELECT COALESCE(SUM(amount),0) s FROM txns WHERE kind='spend' AND direction='debit' AND substr(ts,1,7)=? AND amount>=20000
                                      AND (merchant IS NULL OR merchant='')""", (r["month"],)).fetchone()["s"]
            topcat = _rows(con, """SELECT category, SUM(amount) s FROM txns WHERE kind='spend' AND substr(ts,1,7)=? GROUP BY 1 ORDER BY s DESC LIMIT 1""", (r["month"],))
            share = nameless / r["spend"] if r["spend"] else 0
            suspicious = share >= 0.25                                  # a quarter of the month is large payments naming nobody
            why = f"{_inr(r['spend'])} is {r['spend'] / base:.1f}× your usual {_inr(base)} a month. "
            why += (f"{_inr(nameless)} of it ({share:.0%}) is large payments that name no payee, which is how your own money moving between accounts or to a broker "
                    "usually looks, so this is probably not real spending." if suspicious else
                    f"It is mostly named merchants" + (f", led by {topcat[0]['category']} ({_inr(topcat[0]['s'])})" if topcat else "") + ", so it looks like real spending.")
            checks.append({"id": "spend_spike:" + r["month"], "level": "alert" if suspicious else "info", "tab": "overview" if suspicious else "cash",
                           "title": f"{_month(r['month'])} spending " + ("looks too high" if suspicious else "was well above normal"),
                           "why": why,
                           "evidence": [{"label": f"{x['d']} · {x['m']}", "value": x["amount"], "sub": f"{x['account']} · {x['category']}"} for x in big],
                           "hint": "If any of these is your own money moving, add a rule under category_rules in config.json (kind transfer or investment) and it is excluded everywhere." if suspicious else None})

    # 2. big debits that name nobody -----------------------------------------------------------------------------------
    since = (today - dt.timedelta(days=60)).isoformat()
    ph = ",".join("?" * len(UNNAMED_OUT))
    nameless = _rows(con, f"""SELECT substr(ts,1,10) d, account, amount, category FROM txns WHERE kind='spend' AND direction='debit'
                              AND amount>=25000 AND category IN ({ph}) AND (merchant IS NULL OR merchant='') AND ts>=? ORDER BY ts DESC LIMIT 6""", (*UNNAMED_OUT, since))
    if nameless:
        tot = sum(x["amount"] for x in nameless)
        checks.append({"id": "nameless_outflows", "level": "warn", "tab": "cash", "title": f"{len(nameless)} large payment(s) with no payee name",
                       "why": f"{_inr(tot)} left your accounts in the last 60 days and the bank did not say to whom. It is counted as spending.",
                       "evidence": [{"label": x["d"], "value": x["amount"], "sub": f"{x['account']} · {x['category']}"} for x in nameless],
                       "hint": "Check the bank app. If it was a transfer or an investment, a category rule fixes it for good."})

    # 2b. a big share of spending is UPI payments to individuals: the usual home of "my other account" -------------------
    since90b = (today - dt.timedelta(days=90)).isoformat()
    php = ",".join("?" * 2)
    people = _rows(con, f"""SELECT UPPER(COALESCE(NULLIF(merchant,''),'(no name)')) m, COUNT(*) n, SUM(amount) s FROM txns WHERE kind='spend' AND direction='debit'
                            AND category IN ({php}) AND ts>=? GROUP BY 1 ORDER BY s DESC LIMIT 5""", ("Wallets & UPI apps", "Paid to people", since90b))
    tot_people = con.execute(f"SELECT COALESCE(SUM(amount),0) s FROM txns WHERE kind='spend' AND direction='debit' AND category IN ({php}) AND ts>=?",
                             ("Wallets & UPI apps", "Paid to people", since90b)).fetchone()["s"]
    tot_all = con.execute("SELECT COALESCE(SUM(amount),0) s FROM txns WHERE kind='spend' AND direction='debit' AND ts>=?", (since90b,)).fetchone()["s"]
    if tot_people >= 50000 and tot_all and tot_people / tot_all >= 0.25:
        missing = [a["label"] for a in (hl.get("expected_accounts") or []) if not a.get("txns")]
        checks.append({"id": "person_payments", "level": "warn", "tab": "cash", "title": f"{tot_people / tot_all:.0%} of spending is UPI payments to individuals",
                       "why": f"{_inr(tot_people)} of {_inr(tot_all)} in the last 90 days went to {len(people)}+ payees by UPI. That is the usual home of money moved to "
                              "another account of your own, a family member or a landlord, none of which is everyday spending."
                              + (f" {missing[0]} is one of your accounts with no data at all, so transfers to it cannot be matched." if missing else ""),
                       "evidence": [{"label": x["m"].title(), "value": x["s"], "sub": f"{x['n']} payment{'s' if x['n'] > 1 else ''}"} for x in people],
                       "hint": "For anyone on this list who is you or family, add a rule to config.json: "
                               '{"kind": "transfer", "category": "Own accounts", "pattern": "NAME"} (or kind "spend" with a category like Family support).'})

    # 3. big credits that name nobody ----------------------------------------------------------------------------------
    since90 = (today - dt.timedelta(days=90)).isoformat()
    phi = ",".join("?" * len(UNNAMED_IN))
    mystery = _rows(con, f"""SELECT substr(ts,1,10) d, account, amount FROM txns WHERE kind='income' AND direction='credit' AND amount>=50000
                             AND category IN ({phi}) AND (merchant IS NULL OR merchant='') AND ts>=? ORDER BY ts DESC LIMIT 6""", (*UNNAMED_IN, since90))
    if mystery:
        checks.append({"id": "nameless_credits", "level": "warn", "tab": "cash", "title": f"{len(mystery)} large credit(s) with no sender name",
                       "why": f"{_inr(sum(x['amount'] for x in mystery))} arrived in the last 90 days and is counted as income, but nothing says where it came from. "
                              "It could be a bonus, a refund, a loan, or money from another account of yours.",
                       "evidence": [{"label": x["d"], "value": x["amount"], "sub": x["account"]} for x in mystery],
                       "hint": "If it is not income, mark it with a category_rules entry so your income and savings rate stay true."})

    # 4. a month you spent more than you earned ------------------------------------------------------------------------
    for r in series[-3:]:
        if r["income"] and r["spend"] > r["income"] and r["month"] != today.strftime("%Y-%m") and not any(c["id"] == "spend_spike:" + r["month"] for c in checks):
            checks.append({"id": "overspend:" + r["month"], "level": "warn", "tab": "cash", "title": f"{_month(r['month'])}: spent more than you earned",
                           "why": f"Spending {_inr(r['spend'])} against income {_inr(r['income'])}. That can be real, or a sign that a salary credit or a transfer is missing."})

    # 5. no salary lately ----------------------------------------------------------------------------------------------
    sal = _rows(con, "SELECT substr(ts,1,7) m, MAX(substr(ts,1,10)) last FROM txns WHERE category='Salary' AND direction='credit' GROUP BY 1 ORDER BY 1 DESC LIMIT 6")
    if len(sal) >= 3:
        last = dt.date.fromisoformat(sal[0]["last"])
        if (today - last).days > 40:
            checks.append({"id": "salary_missing", "level": "alert", "tab": "overview", "title": "No salary seen for over a month",
                           "why": f"The last salary credit read was on {last:%d %b %Y}, and the 3 months before had one every month.",
                           "hint": "Either it was not paid, or the alert for that account stopped arriving. Check the data-quality strip."})

    # 6. cash that cannot be right --------------------------------------------------------------------------------------
    for a in cf.get("accounts", []):
        if a["account_type"] == "bank" and not a.get("stale"):
            if a["balance"] < 0:
                checks.append({"id": "neg_cash:" + a["account"], "level": "alert", "tab": "overview", "title": f"{a['account']} shows a negative balance",
                               "why": f"The running balance is {_inr(a['balance'])}. A bank balance cannot be below zero, so a credit into this account is probably missing.",
                               "hint": "Load this account's statement for the missing period."})
            err = (a.get("anchor") or {}).get("error")
            if err and err > 10000:
                checks.append({"id": "drift:" + a["account"], "level": "warn", "tab": "cash", "title": f"{a['account']} balance may be off by {_inr(err)}",
                               "why": "Replaying the transactions between two of the bank's own balance readings does not land on the second one. Some transactions in between were not read."})

    # 7. money sent to investing vs purchases recorded ------------------------------------------------------------------
    sent = con.execute("SELECT COALESCE(SUM(amount),0) s FROM txns WHERE kind='investment' AND direction='debit' AND ts>=? AND account_type='bank'", (since,)).fetchone()["s"]
    bought = con.execute("SELECT COALESCE(SUM(amount),0) s FROM trades WHERE type IN ('Buy','SIP') AND date>=?", (since,)).fetchone()["s"]
    if sent > 50000 and bought < 0.6 * sent:
        checks.append({"id": "invest_gap", "level": "warn", "tab": "invest", "title": "Money sent to investing is not all accounted for",
                       "why": f"{_inr(sent)} left your bank accounts for investing in the last 60 days, but only {_inr(bought)} of purchases are on record. "
                              "The rest may be sitting as cash inside a broker account, or its purchases were never emailed.",
                       "hint": "A statement from the broker (or the CAS) closes this gap."})

    # 8. too much in one basket ------------------------------------------------------------------------------------------
    inv = p.get("investments") or 0
    for c in p.get("classes", []):
        if inv and c["value"] / inv > 0.5 and inv > 100000:
            checks.append({"id": "concentration:" + c["class"], "level": "info", "tab": "invest", "title": f"{c['class']} is {c['value'] / inv:.0%} of your investments",
                           "why": f"{_inr(c['value'])} of {_inr(inv)}. One holding this large dominates every return figure on the page."})

    # 9. savings rate that cannot be true --------------------------------------------------------------------------------
    rate = cf.get("savings_rate_12m")
    if rate is not None and (rate < -0.1 or rate > 0.85):
        checks.append({"id": "rate_odd", "level": "warn", "tab": "cash", "title": f"A {rate:.0%} savings rate over 12 months is unlikely",
                       "why": "Either income or spending is badly under- or over-counted, usually from transfers between accounts or a missing account."})

    # 10. possible duplicates ---------------------------------------------------------------------------------------------
    dup = _rows(con, """SELECT substr(a.ts,1,10) d, a.account, a.amount FROM txns a JOIN txns b ON a.account=b.account AND a.amount=b.amount AND a.direction=b.direction
                        AND a.id<b.id AND ABS(julianday(a.ts)-julianday(b.ts))<0.05 AND a.amount>=5000 WHERE a.ts>=? ORDER BY a.ts DESC LIMIT 5""", (since,))
    if dup:
        checks.append({"id": "dupes", "level": "info", "tab": "health", "title": f"{len(dup)} payment(s) look like duplicates",
                       "why": "Same account, same amount, within an hour. Usually one payment reported twice, occasionally two real ones.",
                       "evidence": [{"label": x["d"], "value": x["amount"], "sub": x["account"]} for x in dup]})

    order = {"alert": 0, "warn": 1, "info": 2}
    return sorted(checks, key=lambda c: order[c["level"]])
