"""Headline metrics (each with its formula and inputs, so every number is traceable), attention items and the
categorisation review queue."""
import datetime as dt
import re
import statistics
from collections import defaultdict

from . import cashflow
from .periods import add_months, month_end
from .taxonomy import UNCLASSIFIED, rule_pattern


def metric(id_, label, value, unit, formula, inputs=None, window=None, status=None):
    return {"id": id_, "label": label, "value": value, "unit": unit, "formula": formula, "inputs": inputs or {},
            "window": window, "status": status}


def liquid_assets(p, accts, settings):
    """Bank cash + liquid/overnight-type fund holdings + configured liquid classes - card dues. Stale balances count
    (with their as-of dates surfaced in attention), never silently dropped (RULINGS C9)."""
    rx = re.compile(settings.get("liquid_name_pattern") or r"(?!)", re.I)
    classes = set(settings.get("liquid_classes") or [])
    cash = sum(a["balance"] for a in accts if a["account_type"] == "bank")
    funds = sum(h["value"] for h in p["holdings"] if h["class"] in classes or
                (h["class"] == "Mutual Funds" and rx.search(h["asset"])))
    cards = sum(a["balance"] for a in accts if a["account_type"] == "card")
    stale = [a["account_key"] for a in accts if a["stale"]]
    return {"cash": cash, "liquid_funds": funds, "card_outstanding": cards, "value": cash + funds - cards,
            "stale_accounts": stale}


def headline(series, p, accts, settings, streams_summary, rows, today=None):
    """series: cashflow.monthly over (at least) the last 13 months ending today."""
    today = today or dt.date.today()
    n = int(settings.get("burn_months", 6))
    burn, burn_n = cashflow.burn(series, n, "spend")
    ess, _ = cashflow.burn(series, n, "essential_spend")
    sav, _ = cashflow.burn(series, n, "savings")
    complete = [s for s in series if s["status"] == "complete"]
    last = complete[-1] if complete else None
    y = complete[-12:]
    yt = cashflow.window_totals(y) if y else None
    liq = liquid_assets(p, accts, settings)
    target_m = settings.get("emergency_fund_months", 6)
    spend_rows = [t for t in rows if t["kind"] == "spend" and t["direction"] == "debit"]
    tot = sum(t["amount_p"] for t in spend_rows) / 100
    uncl = sum(t["amount_p"] for t in spend_rows if t["category"] in UNCLASSIFIED) / 100
    win = lambda xs: f"{xs[0]['month']} to {xs[-1]['month']}" if xs else None
    cover = liq["value"] / ess if ess else None
    out = [
        metric("net_worth", "Net worth", p["net_worth"], "inr", "investments + bank cash - card outstanding",
               {"investments": p["investments"], "cash": p["cash"], "card_outstanding": p["card_due"]}),
        metric("savings_rate_month", "Savings rate (last complete month)", last["savings_rate"] if last else None, "ratio",
               "(income - net spend) / income", {"income": last["income"], "spend": last["spend"]} if last else {},
               last["month"] if last else None),
        metric("savings_rate_12m", "Savings rate (12 complete months)", yt["savings_rate"] if yt else None, "ratio",
               "sum(income - net spend) / sum(income)", {"income": yt["income"], "spend": yt["spend"]} if yt else {},
               win(y)),
        metric("burn", "Monthly burn", burn, "inr", f"mean net spend of the last {n} complete months",
               {"months": burn_n}, win(complete[-n:])),
        metric("essential_burn", "Essential monthly spend", ess, "inr",
               f"mean spend in essential groups ({', '.join(settings['essential_groups'])}) over {n} complete months",
               {}, win(complete[-n:])),
        metric("liquid_assets", "Liquid money", liq["value"], "inr", "bank balances + liquid funds - card dues", liq),
        metric("runway_months", "Runway", liq["value"] / burn if burn else None, "months", "liquid money / monthly burn",
               {"liquid": liq["value"], "burn": burn}),
        metric("emergency_cover", "Emergency fund cover", cover, "months", "liquid money / essential monthly spend",
               {"target_months": target_m}, status=None if cover is None else "good" if cover >= target_m else
               "warning" if cover >= target_m / 2 else "critical"),
        metric("investable_surplus", "Investable surplus", sav, "inr", f"mean (income - net spend) of {n} complete months",
               {}, win(complete[-n:])),
        metric("invested_share_12m", "Share of savings invested", (yt["net_invested"] / yt["savings"])
               if yt and yt["savings"] > 0 else None, "ratio", "net invested from cash / savings (12 complete months)",
               {"net_invested": yt["net_invested"], "savings": yt["savings"]} if yt else {}, win(y)),
        metric("committed_monthly", "Committed monthly outflow", streams_summary["committed_monthly_out"], "inr",
               "sum of monthly equivalents of active recurring debits (bills, subscriptions, EMIs, rent-like payments)"),
        metric("card_outstanding", "Card outstanding", liq["card_outstanding"], "inr", "billed + unbilled on every open card"),
        metric("categorised_share", "Spend with a real category", (1 - uncl / tot) if tot else None, "ratio",
               f"1 - spend in ({', '.join(sorted(UNCLASSIFIED))}) / all spend, in the selected period",
               {"unclassified": uncl, "spend": tot}),
        metric("xirr", "Portfolio XIRR", p["xirr"], "ratio", "money-weighted annual return of all investment cash flows"),
    ]
    return out


def this_month(series, today=None):
    today = today or dt.date.today()
    cur = series[-1] if series else None
    if not cur:
        return None
    dim = month_end(today).day
    complete = [s for s in series if s["status"] == "complete"][-3:]
    avg = sum(s["spend"] for s in complete) / len(complete) if complete else None
    return {"month": cur["month"], "spend": cur["spend"], "income": cur["income"], "invested": cur["invested"],
            "projected_spend": cur["spend"] / today.day * dim if today.day else cur["spend"],
            "avg_spend": avg, "avg_basis": f"your usual: average of the last {len(complete)} complete months" if complete else None,
            "days_elapsed": today.day, "days_in_month": dim}


def movers(rows, today=None, n=3):
    """Categories moving most this month vs their mean over the previous 3 months (same days-in-month pace)."""
    today = today or dt.date.today()
    cur = today.strftime("%Y-%m")
    prev = [add_months(today.replace(day=1), -i).strftime("%Y-%m") for i in (1, 2, 3)]
    a = defaultdict(int)
    b = defaultdict(int)
    label = {}
    for t in rows:
        if t["kind"] != "spend" or t["direction"] != "debit":
            continue
        label[t["category_key"]] = t["category"]
        if t["month"] == cur:
            a[t["category_key"]] += t["amount_p"]
        elif t["month"] in prev and int(t["ts"][8:10]) <= today.day:
            b[t["category_key"]] += t["amount_p"]
    d = [{"category": {"key": k, "label": label[k]}, "this_month": a.get(k, 0) / 100, "avg_to_date": b.get(k, 0) / 300,
          "delta": (a.get(k, 0) - b.get(k, 0) / 3) / 100, "filters": {"category": k, "month": cur}} for k in set(a) | set(b)]
    d.sort(key=lambda x: (-abs(x["delta"]), x["category"]["key"]))
    return d[:n]


def unusual(rows, today=None, days=30):
    """Single spends in the last `days` days above 3x their category median and above the 95th percentile of all spends."""
    today = today or dt.date.today()
    sp = [t for t in rows if t["kind"] == "spend" and t["direction"] == "debit"]
    if len(sp) < 20:
        return []
    amounts = sorted(t["amount"] for t in sp)
    p95 = amounts[int(0.95 * (len(amounts) - 1))]
    by = defaultdict(list)
    for t in sp:
        by[t["category"]].append(t["amount"])
    since = (today - dt.timedelta(days=days)).isoformat()
    out = [t for t in sp if t["ts"][:10] >= since and len(by[t["category"]]) >= 5 and t["amount"] > p95
           and t["amount"] > 3 * statistics.median(by[t["category"]])]
    return [{"id": t["id"], "ts": t["ts"], "merchant": {"key": t["merchant_ref"], "label": t["merchant"]},
             "amount": t["amount"], "category": {"key": t["category_key"], "label": t["category"]},
             "account": {"key": t["account_key"], "label": t["account"]},
             "times_median": t["amount"] / statistics.median(by[t["category"]])}
            for t in sorted(out, key=lambda t: (-t["amount"], t["id"]))[:10]]


def attention(p, alloc, liab, sips_, streams, series, unusual_, metrics, accts=(), today=None, rows=()):
    """Exceptions worth a look, most serious first. Each item links to the filtered view behind it."""
    today = today or dt.date.today()
    out = []
    for c in liab["cards"]:
        if c["billed"] > 0 and c["days_to_due"] is not None and c["days_to_due"] <= 7:
            out.append({"level": "serious" if c["days_to_due"] < 0 else "warning", "kind": "card_due",
                        "text": f"{c['account']}: bill due {'(estimated) ' if c['due_date_estimated'] else ''}{c['due_date']}",
                        "amount": c["billed"], "link": {"page": "accounts", "account": c["account_key"]}})
    for a in accts:
        if a["stale"] and abs(a["balance"]) >= 1:       # a closed (zero) account is hidden, so no alert
            out.append({"level": "warning", "kind": "stale_balance",
                        "text": f"{a['account']}: balance last updated {a['as_of'][:10]}; still counted in totals",
                        "amount": a["balance"], "link": {"page": "accounts", "account": a["account_key"]}})
    for r in alloc["rows"]:
        if r["off_target"]:
            out.append({"level": "warning", "kind": "allocation", "text": f"{r['class']} is {r['drift']:+.0%} off target",
                        "amount": r["rebalance_amount"], "link": {"page": "investments", "class": r["class"]}})
    for s in sips_["rows"]:
        if s["status"] == "paused":
            out.append({"level": "warning", "kind": "sip", "text": f"SIP in {s['label']} has no instalment since {s['last']}",
                        "link": {"page": "investments", "instrument": s["key"]}})
    for s in streams:
        if s["status"] == "late" and s["direction"] == "credit" and s["type"] == "income":
            out.append({"level": "warning", "kind": "income_late", "text": f"Expected income from {s['merchant']} is late",
                        "link": {"page": "activity", **s["filters"]}})
        elif s["direction"] == "debit" and s["status"] in ("active", "late") and abs(s["amount_change"]) > 0.05 * s["amount"] \
                and s["type"] in ("subscription", "bill"):
            out.append({"level": "info", "kind": "price_change", "text": f"{s['merchant']} changed by {s['amount_change']:+,.0f}",
                        "link": {"page": "activity", **s["filters"]}})
    for t in unusual_:
        out.append({"level": "info", "kind": "unusual", "text": f"Unusual {t['category']['label']} spend at {t['merchant']['label']}",
                    "amount": t["amount"], "link": {"page": "activity", "txn": t["id"]}})
    m = {x["id"]: x for x in metrics}
    if m["emergency_cover"]["status"] in ("warning", "critical"):
        out.append({"level": m["emergency_cover"]["status"], "kind": "emergency_fund",
                    "text": "Liquid money covers fewer months of essentials than your target", "link": {"page": "overview"}})
    cs = m["categorised_share"]["value"]
    if cs is not None and cs < 0.7:
        out.append({"level": "info", "kind": "categorise", "text": f"Only {cs:.0%} of spending has a real category",
                    "link": {"page": "cashflow", "review": "uncategorised"}})
    for s in [s for s in series if s["status"] in ("missing", "gaps")][-3:]:
        who = ", ".join(g["label"] for g in s["gaps"]) or "every account"
        out.append({"level": "info", "kind": "data_gap", "text": f"{s['month']}: no data from {who}",
                    "link": {"page": "health", "month": s["month"]}})
    for h in p["holdings"]:
        if h["stale"]:
            out.append({"level": "info", "kind": "stale_price", "text": f"Price for {h['asset']} is older than 5 days",
                        "link": {"page": "investments", "instrument": h["key"]}})
    from . import sense                          # numbers that do not add up (PR #2 sense checks)
    try:
        out += sense.checks(rows, series, accts, today)
    except Exception as e:                       # a broken check must never take the Overview down
        out.append({"level": "info", "kind": "sense_failed", "text": f"Sense checks could not run: {type(e).__name__}", "link": {"page": "health"}})
    rank = {"critical": 0, "serious": 1, "warning": 2, "info": 3}
    out.sort(key=lambda x: rank[x["level"]])
    return out


def setup(feeds, document_kinds):
    """First run (no accounts and no trades): the steps that make data arrive, instead of exceptions about data that
    can't exist yet. Each item explains itself and links to the Health page."""
    out = []
    if not (feeds.get("mail") or {}).get("at"):
        out.append({"level": "info", "kind": "setup_mail", "text": "Connect Gmail: bank, card and broker emails are the "
                    "main source. Set gmail.user in config.json and run scripts/add-mailbox.sh (README step 3)",
                    "link": {"page": "health", "section": "feeds"}})
    if not (feeds.get("sms") or {}).get("at"):
        out.append({"level": "info", "kind": "setup_sms", "text": "Enable SMS: turn on Text Message Forwarding to this "
                    "Mac and give the app's Python Full Disk Access (README step 6)",
                    "link": {"page": "health", "section": "feeds"}})
    if not ({"cas_mf", "cas_demat"} & set(document_kinds)):
        out.append({"level": "info", "kind": "setup_cas", "text": "Request your consolidated account statement (CAMS + "
                    "KFintech, detailed, since 1990): it makes every mutual fund and demat holding exact (README step 7)",
                    "link": {"page": "health", "section": "documents"}})
    if "bank_statement" not in set(document_kinds):
        out.append({"level": "info", "kind": "setup_bank_statement", "text": "Subscribe to monthly bank e-statements by "
                    "email: they fill the transactions alerts miss and anchor your balances (README step 7)",
                    "link": {"page": "health", "section": "documents"}})
    return out


def uncategorised(rows, top=25):
    """Merchants/payees behind spend without a real category, biggest first, with a config rule to fix each."""
    sp = [t for t in rows if t["kind"] == "spend" and t["direction"] == "debit"]
    tot = sum(t["amount_p"] for t in sp)
    by = {}
    for t in sp:
        if t["category"] not in UNCLASSIFIED:
            continue
        b = by.setdefault(t["merchant_ref"], {"merchant": {"key": t["merchant_ref"], "label": t["merchant"]},
                                             "category": {"key": t["category_key"], "label": t["category"]},
                                             "amount_p": 0, "count": 0, "months": set(), "rails": set(), "last": t["ts"][:10]})
        b["amount_p"] += t["amount_p"]
        b["count"] += 1
        b["months"].add(t["month"])
        b["rails"].add(t["rail"])
        b["last"] = max(b["last"], t["ts"][:10])
    out = sorted(by.values(), key=lambda b: (-b["amount_p"], b["merchant"]["key"]))
    uncl = sum(b["amount_p"] for b in out)
    rows_out, cum = [], 0
    for b in out[:top]:
        cum += b["amount_p"]
        rows_out.append({"merchant": b["merchant"], "category": b["category"], "amount": b["amount_p"] / 100,
                         "count": b["count"], "months": len(b["months"]), "rails": sorted(b["rails"]), "last": b["last"],
                         "share_of_spend": b["amount_p"] / tot if tot else None,
                         "cumulative_share_of_unclassified": cum / uncl if uncl else None,
                         "suggested_rule": {"kind": "spend", "category": "<choose>", "pattern": rule_pattern(b["merchant"]["label"])},
                         "filters": {"merchant": b["merchant"]["key"], "kind": "spend"}})
    return {"spend": tot / 100, "unclassified": uncl / 100, "categorised_share": (1 - uncl / tot) if tot else None,
            "merchants": len(out), "rows": rows_out,
            "how_to_fix": "add the suggested rule (with a real category) to config.json category_rules; it re-applies "
                          "to your whole history on the next pipeline run"}
