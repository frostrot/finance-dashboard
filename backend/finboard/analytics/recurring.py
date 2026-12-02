"""Recurring money streams: subscriptions, bills, EMIs, rent, salary and other income.

Deterministic method (same input -> same output):
 1. Rows are grouped by direction + merchant (merchant_id; rows without one use a coarse identity from the label,
    taxonomy.merchant_key; rows whose narration names no merchant fall back to kind + a specific category, e.g.
    Salary) + account.
 2. Within a group, amounts are clustered (a row joins the first cluster whose median is within `tol`), so one biller
    charging two plans gives two streams. Clusters that follow each other in time (no overlap) are merged again: that
    is one stream whose price changed, not two streams.
 3. A cluster is a stream when it has >= 3 occurrences on distinct days whose median gap matches a cadence (weekly 7,
    monthly 30, bimonthly 61, quarterly 91, half-yearly 182, yearly 365) and >= 75% of gaps sit within that cadence's
    tolerance (a gap of 2-3 whole periods counts as regular: a missed alert, not a new rhythm).
 4. Status from the days since the last occurrence: active (<= period + grace), late (<= 2 x period), stopped (older;
    kept for 400 days so cancelled subscriptions remain visible).
 5. next = last + period; monthly_equiv = median of the last 6 amounts x 30.4375 / period; annual = 12 x monthly.
 6. Stream key = direction:merchant:account:cadence. It has no amount in it, so a price change keeps the key; only
    two streams that would otherwise share a key get an amount band suffix (largest stream keeps the plain key).
Habitual categories (food, groceries, fuel, wallets, cash by default) are skipped: they repeat but are not
commitments. NACH-only auto-debits are ordinary ledger rows, so the same detector sees them.
"""
import datetime as dt
import statistics
from collections import defaultdict

from .periods import D
from .taxonomy import merchant_key

GENERIC = {"Other", "Uncategorised", "Other income", "Received from people", "Paid to people", "Wallets & UPI apps", "Cash"}
CADENCES = [("weekly", 7, 2), ("monthly", 30.4375, 6), ("bimonthly", 61, 8), ("quarterly", 91, 12),
            ("half-yearly", 182, 18), ("yearly", 365, 25)]


def _cadence(gap):
    for name, days, tol in CADENCES:
        if abs(gap - days) <= tol:
            return name, days, tol
    return None


def _type(kind, category, group):
    if kind == "income":
        return "income"
    if kind == "investment":
        return "investment"
    if category == "EMI & Loans":
        return "emi"
    if category == "Insurance":
        return "insurance"
    if category == "Rent & Housing":
        return "rent"
    if group == "People & family":
        return "people"
    if group == "Lifestyle":
        return "subscription"
    return "bill"


def _cluster(rows, tol):
    clusters = []
    for t in sorted(rows, key=lambda x: (x["amount_p"], x["ts"])):
        for cl in clusters:
            med = statistics.median(x["amount_p"] for x in cl)
            if abs(t["amount_p"] - med) <= tol * med:
                cl.append(t)
                break
        else:
            clusters.append([t])
    # merge clusters that follow each other in time: a price change, not a second stream
    clusters.sort(key=lambda cl: min(x["ts"] for x in cl))
    merged = []
    for cl in clusters:
        if merged and len(cl) >= 1 and max(x["ts"] for x in merged[-1]) < min(x["ts"] for x in cl) and len(merged[-1]) >= 2:
            merged[-1] = merged[-1] + cl
        else:
            merged.append(cl)
    return merged


def _identity(t):
    if t.get("merchant_id") is not None:
        return f"m{t['merchant_id']}"
    k = merchant_key(t["merchant"])
    if k:
        return k
    if t["category"] not in GENERIC:
        return f"{t['kind']}:{t['category']}"          # e.g. salary credits whose narration names no employer
    return None


def detect(rows, settings, today=None, min_count=3):
    """rows: enriched ledger rows (frame.load). -> list of streams, largest monthly equivalent first."""
    today = today or dt.date.today()
    skip = set(settings.get("recurring_exclude_categories") or [])
    groups = defaultdict(list)
    for t in rows:
        if t["kind"] not in ("spend", "income", "investment") or t["amount_p"] < 2000 or t["category"] in skip:
            continue
        ident = _identity(t)
        if ident:
            groups[(t["direction"], ident, t.get("account_key") or "")].append(t)
    out = []
    for (direction, ident, acct), ts in sorted(groups.items()):
        tol = 0.25 if direction == "credit" else 0.15          # salaries vary more than subscriptions
        for cl in _cluster(ts, tol):
            byday = {}
            for t in sorted(cl, key=lambda x: (x["ts"], x["id"])):
                byday.setdefault(t["ts"][:10], t)               # one occurrence per day
            occ = list(byday.values())
            if len(occ) < min_count:
                continue
            days = [D(t["ts"][:10]) for t in occ]
            gaps = [(b - a).days for a, b in zip(days, days[1:])]
            recent = gaps[-6:]
            g = statistics.median(recent)
            cad = _cadence(g)
            if not cad:
                continue
            name, period, ctol = cad
            if sum(1 for x in recent if any(abs(x - k * period) <= ctol * k for k in (1, 2, 3))) < 0.75 * len(recent):
                continue
            since = (today - days[-1]).days
            grace = max(5, 0.25 * period)
            status = "active" if since <= period + grace else "late" if since <= 2 * period else "stopped"
            if status == "stopped" and since > 400:
                continue
            amt_p = round(statistics.median(t["amount_p"] for t in occ[-6:]))
            last = occ[-1]
            mon_p = amt_p * 30.4375 / period
            change_p = (last["amount_p"] - occ[-2]["amount_p"]) if len(occ) > 1 else 0
            out.append({"key": f"{direction}:{ident}:{acct}:{name}", "merchant": last["merchant"],
                        "merchant_id": last.get("merchant_id"), "direction": direction,
                        "type": _type(last["kind"], last["category"], last["group"]),
                        "category": {"key": last["category_key"], "label": last["category"]}, "category_id": last.get("category_id"),
                        "group": last["group"], "account": {"key": acct, "label": last["account"]},
                        "account_id": last.get("account_id"), "rail": last["rail"], "period": name, "period_days": period,
                        "amount": amt_p / 100, "amount_p": amt_p, "last_amount": last["amount_p"] / 100,
                        "last_amount_p": last["amount_p"], "amount_change": change_p / 100, "count": len(occ),
                        "first": days[0].isoformat(), "last": days[-1].isoformat(),
                        "next": (days[-1] + dt.timedelta(days=round(period))).isoformat(), "status": status,
                        "monthly_equiv": mon_p / 100, "annual": mon_p * 12 / 100,
                        "txn_uids": [t["uid"] for t in occ],
                        "filters": {"merchant": last["merchant_ref"], "account": acct or None, "direction": direction}})
    # an amount band only where two streams would share a key (largest keeps the plain key)
    by_key = defaultdict(list)
    for s in out:
        by_key[s["key"]].append(s)
    for k, ss in by_key.items():
        if len(ss) > 1:
            for s in sorted(ss, key=lambda s: -s["amount_p"])[1:]:
                s["key"] = f"{k}:~{round(s['amount_p'] / 10000) * 100}"
    out.sort(key=lambda s: (-s["monthly_equiv"], s["key"]))
    return out


def upcoming(streams, today=None, days=35):
    """Expected occurrences of active streams in the next `days` days (a deterministic cash-flow forecast)."""
    today = today or dt.date.today()
    out = []
    for s in streams:
        if s["status"] not in ("active", "late") or not s["next"]:
            continue
        nxt = D(s["next"])
        while nxt < today:
            nxt += dt.timedelta(days=round(s["period_days"]))
        while nxt <= today + dt.timedelta(days=days):
            out.append({"date": nxt.isoformat(), "merchant": s["merchant"], "amount": s["amount"],
                        "direction": s["direction"], "type": s["type"], "stream": s["key"]})
            nxt += dt.timedelta(days=round(s["period_days"]))
    out.sort(key=lambda x: (x["date"], x["stream"]))
    return out


def summary(streams):
    act = [s for s in streams if s["status"] in ("active", "late")]
    out_ = [s for s in act if s["direction"] == "debit"]
    by_type = defaultdict(float)
    for s in out_:
        by_type[s["type"]] += s["monthly_equiv"]
    return {"committed_monthly_out": sum(s["monthly_equiv"] for s in out_),
            "recurring_monthly_in": sum(s["monthly_equiv"] for s in act if s["direction"] == "credit"),
            "by_type": dict(by_type), "active": len(act),
            "stopped": sum(1 for s in streams if s["status"] == "stopped"),
            "price_changes": [s["key"] for s in out_ if abs(s["amount_change"]) > 0.05 * s["amount"]]}


def to_rows(streams, computed_at):
    """Streams as recurring_stream rows (+ member uids) for materialize.py."""
    return [{"stream_key": s["key"], "direction": s["direction"], "type": s["type"], "merchant_id": s["merchant_id"],
             "merchant_label": s["merchant"], "category_id": s["category_id"], "account_id": s["account_id"],
             "rail": s["rail"], "period": s["period"], "period_days": s["period_days"], "amount_p": s["amount_p"],
             "last_amount_p": s["last_amount_p"], "amount_change_p": round(s["amount_change"] * 100), "count": s["count"],
             "first_date": s["first"], "last_date": s["last"], "next_date": s["next"], "status": s["status"],
             "monthly_equiv_p": round(s["monthly_equiv"] * 100), "computed_at": computed_at, "txn_uids": s["txn_uids"]}
            for s in streams]


def from_rows(rows, ledger_rows):
    """Materialised rows back to the public stream shape; labels come from the ledger rows the caller loaded."""
    acct, cat = {}, {}
    for t in ledger_rows:
        acct[t.get("account_id")] = (t["account_key"], t["account"])
        cat[t.get("category_id")] = (t["category_key"], t["category"], t["group"])
    out = []
    for r in rows:
        ak, al = acct.get(r["account_id"], (None, None))
        ck, cl, grp = cat.get(r["category_id"], ("none", None, None))
        mon = r["monthly_equiv_p"] or 0
        out.append({"key": r["stream_key"], "merchant": r["merchant_label"], "merchant_id": r["merchant_id"],
                    "direction": r["direction"], "type": r["type"], "category": {"key": ck, "label": cl},
                    "category_id": r["category_id"], "group": grp, "account": {"key": ak, "label": al},
                    "account_id": r["account_id"], "rail": r["rail"], "period": r["period"], "period_days": r["period_days"],
                    "amount": r["amount_p"] / 100, "amount_p": r["amount_p"], "last_amount": r["last_amount_p"] / 100,
                    "last_amount_p": r["last_amount_p"], "amount_change": (r["amount_change_p"] or 0) / 100,
                    "count": r["count"], "first": r["first_date"], "last": r["last_date"], "next": r["next_date"],
                    "status": r["status"], "monthly_equiv": mon / 100, "annual": mon * 12 / 100, "txn_uids": r["txn_uids"],
                    "filters": {"merchant": str(r["merchant_id"]) if r["merchant_id"] is not None else "none",
                                "account": ak, "direction": r["direction"]}})
    out.sort(key=lambda s: (-s["monthly_equiv"], s["key"]))
    return out
