"""Earning / spending / saving analytics from bank + card transactions."""
from ...core.config import load_config
import datetime as dt
import json
import re
import statistics
from collections import defaultdict

from ...core.db import ROOT, connect


def cfg():
    return load_config()


def month(ts):
    return ts[:7]


def accounts(con):
    """Bank: latest balance seen in an alert. Card: last statement due + spends since - payments since."""
    out = []
    for r in con.execute("""SELECT b.account, b.balance, b.ts FROM account_balances b
                            JOIN (SELECT account, MAX(ts) ts FROM account_balances WHERE account_type='bank' GROUP BY account) m
                            ON b.account=m.account AND b.ts=m.ts"""):
        # newer alerts often omit the balance: roll the last known balance forward with every transaction since
        flow = con.execute("""SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN direction='credit' THEN amount ELSE -amount END),0) net,
                              MAX(ts) last FROM txns WHERE account=? AND ts>?""", (r["account"], r["ts"])).fetchone()
        last = max(r["ts"], flow["last"] or r["ts"])
        # how well does roll-forward reproduce known balances? (alerts don't cover every debit)
        anchors = con.execute("SELECT ts, balance FROM account_balances WHERE account=? AND source NOT IN ('statement','bank_statement') ORDER BY ts", (r["account"],)).fetchall()
        errs = []
        for a, b in zip(anchors, anchors[1:]):
            if (dt.date.fromisoformat(b["ts"][:10]) - dt.date.fromisoformat(a["ts"][:10])).days < 20:
                continue
            n = con.execute("""SELECT COALESCE(SUM(CASE WHEN direction='credit' THEN amount ELSE -amount END),0) FROM txns
                               WHERE account=? AND ts>? AND ts<=?""", (r["account"], a["ts"], b["ts"])).fetchone()[0]
            errs.append(abs(a["balance"] + n - b["balance"]))
        out.append({"account": r["account"], "account_type": "bank", "balance": r["balance"] + flow["net"], "ts": last,
                    "statement_to": (json.loads(con.execute("SELECT v FROM state WHERE k=?", (f"bank_statement:{r['account']}",)).fetchone()["v"])["to"]
                                     if con.execute("SELECT 1 FROM state WHERE k=?", (f"bank_statement:{r['account']}",)).fetchone() else None),
                    "anchor": {"ts": r["ts"], "balance": r["balance"], "txns_since": flow["n"],
                               "error": errs[-1] if errs else None},
                    "stale": (dt.date.today() - dt.date.fromisoformat(last[:10])).days > 30})
    cards = {r["account"] for r in con.execute("SELECT DISTINCT account FROM txns WHERE account_type='card'")}
    stmts = {r["account"]: (r["ts"], r["balance"]) for r in con.execute(
        """SELECT b.account, b.ts, b.balance FROM account_balances b
           JOIN (SELECT account, MAX(ts) ts FROM account_balances WHERE account_type='card_statement' GROUP BY account) m
           ON b.account=m.account AND b.ts=m.ts""")}
    for c in cards | set(stmts):
        # no statement seen yet: approximate the open cycle with the last 30 days
        since, due = stmts.get(c, ((dt.date.today() - dt.timedelta(days=30)).isoformat(), 0.0))
        r = con.execute("""SELECT COALESCE(SUM(CASE WHEN direction='debit' THEN amount ELSE -amount END),0) n,
                                  COALESCE(SUM(CASE WHEN direction='debit' THEN amount ELSE 0 END),0) spent,
                                  COALESCE(SUM(CASE WHEN direction='credit' THEN amount ELSE 0 END),0) paid
                           FROM txns WHERE account=? AND ts>?""", (c, since)).fetchone()
        billed = max(0.0, due - r["paid"])                       # what the issuer/CRED shows as due
        unbilled = max(0.0, r["spent"] - max(0.0, r["paid"] - due))
        last = con.execute("SELECT MAX(ts) t FROM txns WHERE account=?", (c,)).fetchone()["t"]
        ts = max(x for x in (last, since) if x)
        stale = (dt.date.today() - dt.date.fromisoformat(ts[:10])).days > 60
        out.append({"account": c, "account_type": "card", "balance": max(0.0, due + r["n"]), "ts": ts,
                    "statement_due": due if c in stmts else None, "billed": billed, "unbilled": unbilled,
                    "statement_date": since[:10] if c in stmts else None, "stale": stale})
    return out


def compute(con=None, months_back=None):
    con = con or connect()
    c = cfg()
    today = dt.date.today()
    first = con.execute("SELECT MIN(ts) t FROM txns").fetchone()["t"]
    start = (first[:7] + "-01") if first and not months_back else \
        (today.replace(day=1) - dt.timedelta(days=31 * (months_back or 18))).replace(day=1).isoformat()
    tx = [dict(r) for r in con.execute("SELECT * FROM txns WHERE ts>=? ORDER BY ts", (start,))]

    monthly = defaultdict(lambda: {"income": 0.0, "spend": 0.0, "invest_cash": 0.0, "refunds": 0.0})
    cat_month = defaultdict(lambda: defaultdict(float))
    acct_month = defaultdict(lambda: defaultdict(float))
    merchants = defaultdict(lambda: {"total": 0.0, "count": 0})
    for t in tx:
        m = month(t["ts"])
        k = t["kind"]
        if k == "income":
            monthly[m]["income"] += t["amount"]
        elif k == "spend":
            monthly[m]["spend"] += t["amount"]
            cat_month[m][t["category"]] += t["amount"]
            acct_month[m][t["account"]] += t["amount"]
        elif k == "refund":
            monthly[m]["refunds"] += t["amount"]
            monthly[m]["spend"] -= t["amount"]
        elif k == "investment" and t["direction"] == "debit":
            monthly[m]["invest_cash"] += t["amount"]

    # investments from the trade ledger (authoritative, includes SIPs debited by NACH that never alert)
    inv = defaultdict(float)
    for r in con.execute("""SELECT substr(date,1,7) m, SUM(CASE WHEN type IN ('Buy','SIP') THEN amount
                            WHEN type='Sell' THEN -amount ELSE 0 END) n FROM trades WHERE date>=? GROUP BY m""", (start,)):
        inv[r["m"]] = r["n"]

    series = []
    m = dt.date.fromisoformat(start)
    while m <= today:
        k = m.strftime("%Y-%m")
        x = monthly[k]
        sav = x["income"] - x["spend"]
        rate = sav / x["income"] if x["income"] >= 20000 else None        # months without a real paycheck: undefined
        series.append({"month": k, "income": x["income"], "spend": x["spend"], "savings": sav,
                       "savings_rate": max(-1.0, rate) if rate is not None else None, "invested": inv.get(k, 0.0)})
        m = (m.replace(day=28) + dt.timedelta(days=4)).replace(day=1)

    counts = {r["m"]: r["n"] for r in con.execute("SELECT substr(ts,1,7) m, COUNT(*) n FROM txns GROUP BY m")}
    dense = [x["month"] for x in series if counts.get(x["month"], 0) >= 15]
    cur = today.strftime("%Y-%m")
    if counts.get(cur, 0) < 5 and dense:
        cur = dense[-1]                       # no live alerts this month: show the latest month that has data
    ci = next((i for i, x in enumerate(series) if x["month"] == cur), len(series) - 1)
    m3 = [x["month"] for x in series[max(0, ci - 2):ci + 1]]                # top merchants: 3 months ending at cur
    for t in tx:
        if t["kind"] == "spend" and month(t["ts"]) in m3:
            mm = merchants[(t["merchant"] or "Unknown").upper()[:40]]
            mm["total"] += t["amount"]
            mm["count"] += 1
    prev3 = [x["month"] for x in series[max(0, ci - 3):ci]]
    budget = c.get("monthly_budget", {})
    cats = set(cat_month[cur]) | set(budget) | {k for p in prev3 for k in cat_month[p]}
    categories = []
    for k in cats:
        avg = sum(cat_month[p][k] for p in prev3) / max(1, len(prev3))
        categories.append({"category": k, "this_month": cat_month[cur][k], "avg_3m": avg, "budget": budget.get(k)})
    categories.sort(key=lambda x: -(x["this_month"] or x["avg_3m"]))

    # projected month-end spend: pace so far
    dim = ((today.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)).day
    spent = monthly[cur]["spend"]
    projected = spent / today.day * dim if (today.day and cur == today.strftime("%Y-%m")) else spent

    # recurring = a real billing rhythm, not "seen a few times": >=3 charges at regular monthly/quarterly/yearly intervals,
    # stable amount, still active, and not food/fuel/groceries/people/investments (those repeat but aren't commitments)
    skip_cats = {"Food & Dining", "Fuel", "Groceries", "Paid to people", "Family support", "Wallets & UPI apps", "Cash", "Other income"}
    STOP = {"PAY", "WWW", "COM", "CAS", "THE", "PVT", "LTD", "INDIA", "SERVICE", "SERVICES", "PRIVATE", "LIMITED", "TECHNOLOGI"}

    def mkey(m):
        toks = [t for t in re.findall(r"[A-Z]{3,}", (m or "").upper()) if t not in STOP]
        return toks[0] if toks else None

    by_m = defaultdict(list)
    for t in con.execute("SELECT ts, amount, merchant, category FROM txns WHERE kind='spend' AND amount>=20 ORDER BY ts"):
        k = mkey(t["merchant"])
        if k and t["category"] not in skip_cats:
            by_m[k].append(dict(t))
    recurring = []
    for mname, all_ts in by_m.items():
        # one merchant can carry several bills (CRED pays broadband AND a phone recharge): split by amount first
        clusters = []
        for t in sorted(all_ts, key=lambda x: x["amount"]):
            for cl in clusters:
                if abs(t["amount"] - statistics.median(x["amount"] for x in cl)) <= 0.15 * statistics.median(x["amount"] for x in cl):
                    cl.append(t)
                    break
            else:
                clusters.append([t])
        known = re.search(r"NETFLIX|SPOTIFY|APPLE|YOUTUBE|PRIME|HOTSTAR|EXCITEL|JIO|AIRTEL|GOOGLE|ICLOUD|CULT|LINKEDIN|MICROSOFT|ADOBE|NOTION|OPENAI|CLAUDE", mname)
        for ts_ in clusters:
            ts_.sort(key=lambda x: x["ts"])
            if len(ts_) < (2 if known else 3):
                continue
            days = [dt.date.fromisoformat(t["ts"][:10]) for t in ts_]
            gaps = [(b - a).days for a, b in zip(days, days[1:]) if (b - a).days > 3]
            if not gaps or len(gaps) < (1 if known else 2):
                continue
            recent = gaps[-4:]
            g = statistics.median(recent)
            period = "monthly" if 25 <= g <= 35 else "quarterly" if 75 <= g <= 100 else "yearly" if 340 <= g <= 390 else None
            if not period or sum(1 for x in recent if abs(x - g) <= max(7, 0.2 * g)) < 0.75 * len(recent):
                continue
            if (today - days[-1]).days > g * 1.6:
                continue
            med = statistics.median(t["amount"] for t in ts_[-4:])
            per_year = {"monthly": 12, "quarterly": 4, "yearly": 1}[period]
            recurring.append({"merchant": ts_[-1]["merchant"][:40], "amount": ts_[-1]["amount"], "months": len(ts_), "period": period,
                              "last": days[-1].isoformat(), "next": (days[-1] + dt.timedelta(days=round(g))).isoformat(),
                              "annual": med * per_year, "category": ts_[-1]["category"]})
    for m in json.loads((con.execute("SELECT v FROM state WHERE k='mandates'").fetchone() or {"v": "[]"})["v"]):
        if not any(mkey(r["merchant"]) == mkey(m["merchant"]) for r in recurring):
            recurring.append({"merchant": m["merchant"][:40], "amount": m["amount"], "months": 0, "period": "autopay",
                              "last": m["date"], "next": None, "annual": m["amount"] * 12, "category": "Subscription (mandate)"})
    recurring.sort(key=lambda x: -x["annual"])

    # anomalies: single spend > 3x category median and > 5k, last 30 days
    cat_vals = defaultdict(list)
    for t in tx:
        if t["kind"] == "spend":
            cat_vals[t["category"]].append(t["amount"])
    anomalies = []
    for t in tx:
        if t["kind"] == "spend" and t["ts"] >= (today - dt.timedelta(days=30)).isoformat():
            vals = cat_vals[t["category"]]
            if len(vals) >= 5 and t["amount"] > 5000 and t["amount"] > 3 * statistics.median(vals):
                anomalies.append({"ts": t["ts"][:10], "merchant": t["merchant"], "amount": t["amount"], "category": t["category"], "account": t["account"]})

    # anchor 12-month metrics on the last month with real coverage (>= 15 alerts), not on a stray late alert
    counts = {r["m"]: r["n"] for r in con.execute("SELECT substr(ts,1,7) m, COUNT(*) n FROM txns GROUP BY m")}
    for x in series:
        x["txn_count"] = counts.get(x["month"], 0)
    have = [i for i, x in enumerate(series) if x["txn_count"] >= 15]
    end = (have[-1] + 1) if have else len(series)
    accts = accounts(con)
    cash = sum(a["balance"] for a in accts if a["account_type"] == "bank")
    recent = [s for s in series[max(0, end - 4):end - 1] if s["spend"] > 0] if have else []
    avg_spend = sum(s["spend"] for s in recent) / len(recent) if recent else 0
    last_txn = con.execute("SELECT MAX(ts) t FROM txns").fetchone()["t"]
    # rolling 12 months up to now (not calendar months ending at the last "dense" month), so every new alert counts;
    # if alerts have stopped, end the window at the latest one instead of diluting it with empty days
    w_end = today if not last_txn or (today - dt.date.fromisoformat(last_txn[:10])).days <= 30 \
        else dt.date.fromisoformat(last_txn[:10])
    w_start = w_end - dt.timedelta(days=365)
    roll = con.execute("""SELECT COALESCE(SUM(CASE WHEN kind='income' THEN amount ELSE 0 END),0) inc,
                                 COALESCE(SUM(CASE WHEN kind='spend' THEN amount WHEN kind='refund' THEN -amount ELSE 0 END),0) sp
                          FROM txns WHERE ts>? AND ts<?""",
                       (w_start.isoformat(), (w_end + dt.timedelta(days=1)).isoformat())).fetchone()
    inc12, sp12 = roll["inc"], roll["sp"]
    window = f"{(w_start + dt.timedelta(days=1)).isoformat()} to {w_end.isoformat()}" if first else None
    cards = [a for a in accts if a["account_type"] == "card" and not a["stale"]]
    banks = [a for a in accts if a["account_type"] == "bank"]

    latest = [dict(r) for r in con.execute("SELECT ts,account,direction,amount,merchant,category,kind,currency,amount_orig FROM txns ORDER BY ts DESC LIMIT 25")]
    return {
        "series": series, "categories": categories, "accounts": accts,
        "this_month": {"month": cur, "spend": spent, "income": monthly[cur]["income"], "projected_spend": projected,
                       "budget_total": sum(budget.values()) if budget else None},
        "by_account": [{"account": k, "spend": v} for k, v in sorted(acct_month[cur].items(), key=lambda x: -x[1])],
        "top_merchants": sorted(({"merchant": k, **v} for k, v in merchants.items()), key=lambda x: -x["total"])[:12],
        "recurring": recurring[:15], "anomalies": anomalies[:10], "latest": latest,
        "cash": cash, "avg_monthly_spend": avg_spend,
        "runway_months": cash / avg_spend if avg_spend else None,
        "savings_rate_12m": (inc12 - sp12) / inc12 if inc12 else None,
        "income_12m": inc12, "spend_12m": sp12, "window_12m": window, "last_txn": last_txn,
        "live": {"cash_as_of": max((a["ts"] for a in banks if not a["stale"]), default=None),
                 "cash_stale": sum(a["balance"] for a in banks if a["stale"]),
                 "card_outstanding": sum(a["balance"] for a in cards),
                 "card_billed": sum(a["billed"] for a in cards), "card_unbilled": sum(a["unbilled"] for a in cards),
                 "card_as_of": max((a["ts"] for a in cards), default=None)},
        "stale": bool(last_txn) and (today - dt.date.fromisoformat(last_txn[:10])).days > 30,
        "txn_count": con.execute("SELECT COUNT(*) n FROM txns").fetchone()["n"],
    }
