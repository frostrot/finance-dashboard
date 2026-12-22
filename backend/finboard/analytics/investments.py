"""Investment and net-worth views on top of the valuation engine (portfolio.py).

Net worth tree:  Net worth -> asset class -> platform -> instrument -> (lots via holding())
                 Cash -> bank account;  Credit cards (negative) -> card
XIRR, one definition at every node (RULINGS C8): the money-weighted annual return of all dated cash flows of every
instrument ever held under the node (buys negative, sells positive, including positions since sold) plus the node's
current value as an inflow today. A parent's XIRR is therefore the XIRR of the union of its children's flows; sold
positions appear as their own child ("Closed positions") so the union is visible. `xirr_reliable` is false when the
node's first flow is under a year old (an annualised figure over months swings wildly).
"""
import datetime as dt
import statistics
from collections import defaultdict

from . import portfolio
from .periods import D, add_months, month_end

XIRR_BASIS = "all flows of every instrument ever held under this node + current value"
CLOSED_EPS = 1.0          # rupees: a value within this of zero, with no open position, is "closed" (hidden by default)


def is_closed(value, held=False):
    return not held and abs(value or 0) <= CLOSED_EPS


class Book:
    """Per-position flows and attribution (class, platform) for every position ever held. A position is an instrument,
    or, for an instrument held through several accounts (portfolio.multi_account), one account's share of it:
    keys are (instrument key, account key or None)."""

    def __init__(self, con, p, c=None):
        self.trades = portfolio.load_trades(con)
        multi = portfolio.multi_account(self.trades)
        self.flows = portfolio.position_flows(self.trades, multi)
        self.cls = {t["asset"]: t["asset_class"] for t in self.trades}
        self.names = {t["asset"]: t["name"] for t in self.trades}
        acct_label = {t["platform_key"]: t["platform"] for t in self.trades if t.get("platform_key")}
        plat = portfolio.platforms_for(con, self.trades, c or portfolio.cfg())
        self.inst = {h["key"]: h for h in p["holdings"]}           # instrument rows (all accounts summed)
        held = {}
        for h in p["holdings"]:
            if h.get("positions"):
                for x in h["positions"]:
                    held[(h["key"], x["platform_key"])] = x
            else:
                held[(h["key"], None)] = h
        self.held = held
        self.platform = {}
        for k in self.flows.keys() | held.keys():
            a, acct = k
            if k in held:
                self.platform[k] = (held[k]["platform"], held[k].get("platform_key"))
            elif acct:
                self.platform[k] = (acct_label.get(acct, acct), acct)
            else:
                self.platform[k] = portfolio.platform_of(plat, a)

    def keys(self):
        return self.flows.keys() | self.held.keys()

    def class_of(self, k):
        return self.cls.get(k[0]) or self.held[k]["class"]

    def node(self, keys, today):
        """Aggregate a set of positions: invested, value, gain, XIRR on the uniform basis. `count` is instruments."""
        hs = [self.held[k] for k in keys if k in self.held]
        inv = sum(h["invested"] for h in hs)
        val = sum(h["value"] for h in hs)
        fl = [f for k in keys for f in self.flows.get(k, [])]
        first = min((d for d, _ in fl), default=None)
        return {"invested": inv, "value": val, "gain": val - inv, "gain_pct": (val - inv) / inv if inv else None,
                "xirr": portfolio.xirr(fl + [(today, val)]), "xirr_basis": XIRR_BASIS, "annualised": True,
                "xirr_reliable": bool(first and (today - first).days >= 365),
                "day_change": sum(h["day_change"] for h in hs), "st_gain": sum(h["st_gain"] for h in hs),
                "lt_gain": sum(h["lt_gain"] for h in hs), "count": len({k[0] for k in keys if k in self.held}),
                "first_flow": first.isoformat() if first else None}


def returns(con, p, group_by="class", today=None, include_closed=False):
    """Invested / value / gain / XIRR per asset class, platform or instrument. Rows with nothing open (value within
    Rs 1 and no held instrument) are hidden unless include_closed; their flows still count in the total XIRR."""
    today = today or dt.date.today()
    if group_by not in ("class", "platform", "instrument"):
        raise ValueError("group_by must be class, platform or instrument")
    b = Book(con, p)
    total = p["investments"]
    groups = defaultdict(set)
    for k in b.keys():
        if group_by == "class":
            groups[(b.class_of(k), b.class_of(k))].add(k)
        elif group_by == "platform":
            pl, pk = b.platform[k]
            groups[(pk or pl, pl)].add(k)
        else:
            groups[(k[0], b.names.get(k[0], k[0]))].add(k)
    rows = []
    for (key, label), keys in groups.items():
        r = {"key": key, "label": label, **b.node(keys, today)}
        r["share"] = r["value"] / total if total else None
        if group_by == "instrument":
            h = b.inst.get(key)
            pl = (h["platform"], h["platform_key"]) if h else b.platform[min(keys, key=lambda k: k[1] or "")]
            r.update({"class": b.cls.get(key), "platform": {"key": pl[1], "label": pl[0]},
                      "held": h is not None, "units": h["units"] if h else 0, "price": h["price"] if h else None,
                      "price_date": h["price_date"] if h else None, "avg_cost": h["avg_cost"] if h else None,
                      "held_days": h["held_days"] if h else None, "stale": h["stale"] if h else False})
        rows.append(r)
    if group_by == "instrument":
        rows = [r for r in rows if r["held"]]
    open_ = lambda r: not is_closed(r["value"], held=r["count"] > 0)
    hidden = 0 if include_closed else sum(1 for r in rows if not open_(r))
    if not include_closed:
        rows = [r for r in rows if open_(r)]
    rows.sort(key=lambda r: (-r["value"], r["key"]))
    allx = b.node(b.keys(), today)
    return {"group_by": group_by, "rows": rows, "hidden_closed": hidden,
            "total": {"invested": p["invested"], "value": total, "gain": p["gain"], "gain_pct": p["gain_pct"],
                      "xirr": allx["xirr"], "xirr_basis": XIRR_BASIS, "xirr_reliable": allx["xirr_reliable"],
                      "day_change": p["day_change"]}}


def _class_values(hist, days, today):
    if not hist:
        return {}
    target = (today - dt.timedelta(days=days)).isoformat()
    past = [h for h in hist if h["date"] <= target]
    return past[-1].get("classes", {}) if past else {}


def networth_tree(con, p, accts, settings, hist=None, today=None, include_closed=False):
    """Hidden unless include_closed (counted in `hidden_closed`): platforms with nothing open, the "Closed positions"
    children, and cash/card accounts with a zero balance. Their flows still count in every parent's XIRR."""
    hidden = 0
    today = today or dt.date.today()
    b = Book(con, p)
    nw = p["net_worth"]
    tgt = settings.get("target_allocation", {})
    alloc_total = sum(a["value"] for a in p["allocation"]) or 1
    m30, y1 = _class_values(hist, 30, today), _class_values(hist, 365, today)

    def leaf(k):
        h, a = b.held[k], k[0]
        return {"id": f"{h['class']}/{b.platform[k][1] or b.platform[k][0]}/{a}", "level": "instrument", "key": a,
                "label": h["asset"], **b.node({k}, today), "units": h["units"], "price": h["price"],
                "price_date": h["price_date"], "stale": h["stale"], "share_total": h["value"] / nw if nw else None,
                "drill": {"instrument": a}}

    by_cls = defaultdict(set)
    for k in b.keys():
        by_cls[b.class_of(k)].add(k)
    kids = []
    for cls, keys in by_cls.items():
        r = b.node(keys, today)
        if r["value"] == 0 and not any(k in b.held for k in keys):
            continue                                    # a class with nothing left; its flows show in the total
        plats = defaultdict(set)
        for k in keys:
            plats[b.platform[k]].add(k)
        pk = []
        for (pl, pkey), pkeys in plats.items():
            pr = b.node(pkeys, today)
            if not include_closed and is_closed(pr["value"], held=pr["count"] > 0):
                hidden += 1
                continue
            held = sorted((k for k in pkeys if k in b.held), key=lambda k: -b.held[k]["value"])
            closed = pkeys - set(held)
            ch = [leaf(k) for k in held]
            if closed and not include_closed:
                hidden += 1
            elif closed:
                cr = b.node(closed, today)
                ch.append({"id": f"{cls}/{pkey or pl}/closed", "level": "instrument", "key": "closed",
                           "label": f"Closed positions ({len({k[0] for k in closed})})", **cr, "closed": True,
                           "drill": {"class": cls, "platform": pkey or pl, "closed": True}})
            pk.append({"id": f"{cls}/{pkey or pl}", "level": "platform", "key": pkey or pl, "label": pl, **pr,
                       "share": pr["value"] / r["value"] if r["value"] else None, "share_total": pr["value"] / nw if nw else None,
                       "drill": {"class": cls, "platform": pkey or pl}, "children": ch})
        pk.sort(key=lambda x: (-x["value"], x["key"]))
        pct = r["value"] / alloc_total
        kids.append({"id": cls, "level": "class", "key": cls, "label": cls, **r,
                     "share_total": r["value"] / nw if nw else None, "allocation_pct": pct, "target": tgt.get(cls),
                     "drift": (pct - tgt[cls]) if cls in tgt else None,
                     "change_30d": (r["value"] - m30[cls]) if cls in m30 else None,
                     "change_1y": (r["value"] - y1[cls]) if cls in y1 else None,
                     "drill": {"class": cls}, "children": pk})
    kids.sort(key=lambda x: (-x["value"], x["key"]))
    banks = [a for a in accts if a["account_type"] == "bank"]
    cash = sum(a["balance"] for a in banks)
    shown_banks = banks if include_closed else [a for a in banks if not is_closed(a["balance"])]
    hidden += len(banks) - len(shown_banks)
    if banks:
        kids.append({"id": "cash", "level": "class", "key": "Cash", "label": "Cash", "value": cash,
                     "share_total": cash / nw if nw else None, "allocation_pct": cash / alloc_total, "target": tgt.get("Cash"),
                     "drift": (cash / alloc_total - tgt["Cash"]) if "Cash" in tgt else None, "drill": {"account_type": "bank"},
                     "stale_accounts": sum(1 for a in banks if a["stale"]),
                     "children": [{"id": f"cash/{a['account_key']}", "level": "account", "key": a["account_key"],
                                   "label": a["account"], "value": a["balance"], "as_of": a["as_of"], "stale": a["stale"],
                                   "drill": {"account": a["account_key"]}} for a in shown_banks]})
    cards = [a for a in accts if a["account_type"] == "card"]
    owed = sum(a["balance"] for a in cards)
    shown_cards = cards if include_closed else [a for a in cards if not is_closed(a["balance"])]
    hidden += len(cards) - len(shown_cards)
    if shown_cards:
        kids.append({"id": "cards", "level": "liability", "key": "cards", "label": "Credit cards", "value": -owed,
                     "liability": True, "share_total": -owed / nw if nw else None, "drill": {"account_type": "card"},
                     "children": [{"id": f"cards/{a['account_key']}", "level": "account", "key": a["account_key"],
                                   "label": a["account"], "value": -a["balance"], "billed": a["billed"],
                                   "unbilled": a["unbilled"], "as_of": a["as_of"], "stale": a["stale"], "liability": True,
                                   "drill": {"account": a["account_key"]}} for a in shown_cards]})
    allx = b.node(b.keys(), today)
    return {"id": "total", "level": "total", "key": "total", "label": "Net worth", "value": nw,
            "assets": p["investments"] + cash, "liabilities": owed, "investments": p["investments"], "cash": cash,
            "invested": p["invested"], "gain": p["gain"], "xirr": allx["xirr"], "xirr_basis": XIRR_BASIS,
            "xirr_reliable": allx["xirr_reliable"], "day_change": p["day_change"], "asof": p["asof"],
            "hidden_closed": hidden, "children": kids}


def allocation(p, settings):
    """Current vs target allocation, drift in percentage points and the trade that would restore each target."""
    band = settings.get("rebalance_band", 0.05)
    total = sum(a["value"] for a in p["allocation"])
    invested = p["investments"] > 0                      # no drift before anything is invested (day zero)
    has_targets = any(a.get("target") is not None for a in p["allocation"])   # targets only when configured
    rows = []
    for a in sorted(p["allocation"], key=lambda a: (-a["value"], a["class"])):
        t = a.get("target")
        drift = (a["pct"] - t) if t is not None and invested else None
        rows.append({"class": a["class"], "value": a["value"], "pct": a["pct"], "target": t, "drift": drift,
                     "off_target": drift is not None and abs(drift) > band,
                     "rebalance_amount": (t * total - a["value"]) if t is not None and invested else None})
    tsum = sum(r["target"] for r in rows if r["target"] is not None)
    return {"total": total, "band": band, "rows": rows, "targets_sum": tsum, "has_targets": has_targets,
            "untargeted": [r["class"] for r in rows if r["target"] is None and r["value"] > 0],
            "max_drift": max((abs(r["drift"]) for r in rows if r["drift"] is not None), default=None)}


def holding(con, p, key, today=None):
    """One instrument (by instrument key): holding row, open FIFO lots with long/short-term status, realised lots,
    trades and price history."""
    today = today or dt.date.today()
    h = next((x for x in p["holdings"] if x["key"] == key), None)
    trades = [t for t in portfolio.load_trades(con) if t["asset"] == key]
    if not trades and not h:
        return None
    lots, realized, _, _, _, cls_of = portfolio.replay(trades)
    acct_label = {t["platform_key"]: t["platform"] for t in trades if t.get("platform_key")}
    cls = cls_of.get(key) or (h or {}).get("class")
    name = trades[0]["name"] if trades else h["asset"]
    lt_days = portfolio.tax_rule(name, cls)[0]
    px = (h or {}).get("price")
    out_lots = []
    for l in lots.get(key, []):
        if l.units <= 1e-9:
            continue
        held = (today - l.date).days
        val = l.units * px if px is not None else None
        out_lots.append({"date": l.date.isoformat(), "units": l.units, "cost": l.cost,
                         "platform": acct_label.get(l.acct, l.acct) if l.acct else None,
                         "cost_per_unit": l.cost / l.units if l.units else None, "value": val,
                         "gain": (val - l.cost) if val is not None else None, "held_days": held,
                         "term": ("long" if held > lt_days else "short") if lt_days else None,
                         "days_to_long_term": (max(0, lt_days - held + 1) if held <= lt_days else 0) if lt_days else None})
    real = [{"sell_date": sd.isoformat(), "buy_date": bd.isoformat(), "units": u, "cost": c, "proceeds": pr,
             "gain": pr - c, "term": "long" if lt_days is not None and (sd - bd).days > lt_days else "short"}
            for sd, _, _, bd, u, c, pr, _ in realized]
    from .frame import price_series, trades as trade_rows
    return {"key": key, "label": name, "class": cls, "holding": h, "lots": out_lots, "realized": real,
            "long_term_after_days": lt_days, "trades": trade_rows(con, instrument=key), "prices": price_series(con, key)}


def sips(con, today=None):
    """SIP discipline per instrument from SIP trades: typical amount, months hit/missed, step-up, status."""
    today = today or dt.date.today()
    by = defaultdict(list)
    buys = defaultdict(list)
    for t in portfolio.load_trades(con):
        # payroll deductions (EPF) recur too, but nobody can pause or step them up: not a SIP
        if t["type"] in ("SIP", "Buy") and t["asset_class"] != "EPF" and (t["amount_p"] or 0) > 0:     # nil-cost credits (interest, rewards) are no instalment
            buys[t["asset"]].append(t)
    for a, ts in buys.items():
        # statements and order mails say "Buy", not "SIP": an instalment is a SIP-typed trade, or a buy whose amount
        # (within 5%) recurs in at least 3 different months of the same instrument. One-off lump sums are not.
        recurring = [t for t in ts if t["type"] == "SIP" or len({u["date"][:7] for u in ts
                     if abs(u["amount_p"] - t["amount_p"]) <= 0.05 * t["amount_p"]}) >= 3]
        if recurring:
            by[a] = sorted(recurring, key=lambda t: t["date"])
    rows = []
    cur = today.replace(day=1)
    last12 = [add_months(cur, -i).strftime("%Y-%m") for i in range(12, 0, -1)]       # 12 complete months
    for a, ts in by.items():
        months = defaultdict(int)
        for t in ts:
            months[t["date"][:7]] += t["amount_p"]
        first, last = D(ts[0]["date"]), D(ts[-1]["date"])
        since = (today - last).days
        status = "active" if since <= 40 else "paused" if since <= 100 else "stopped"
        window = [m for m in last12 if m >= first.strftime("%Y-%m")]
        if status == "stopped":
            window = [m for m in window if m <= last.strftime("%Y-%m")]
        hit = [m for m in window if months.get(m)]
        amts = [months[m] for m in sorted(months)]
        recent = statistics.median(amts[-3:])
        year_ago = [months[m] for m in sorted(months) if m <= add_months(cur, -12).strftime("%Y-%m")][-3:]
        rows.append({"key": a, "label": ts[0]["name"], "class": ts[0]["asset_class"],
                     "platform": {"key": ts[-1]["platform_key"], "label": ts[-1]["platform"]}, "status": status,
                     "first": first.isoformat(), "last": last.isoformat(), "count": len(ts),
                     "monthly_amount": recent / 100, "total": sum(t["amount_p"] for t in ts) / 100,
                     "months_expected_12m": len(window), "months_hit_12m": len(hit),
                     "consistency_12m": len(hit) / len(window) if window else None,
                     "missed_months_12m": [m for m in window if not months.get(m)],
                     "step_up": (recent / statistics.median(year_ago) - 1) if year_ago else None,
                     "calendar_12m": [{"month": m, "amount": months.get(m, 0) / 100} for m in last12]})
    rows.sort(key=lambda r: (r["status"] != "active", -r["monthly_amount"], r["key"]))
    act = [r for r in rows if r["status"] == "active"]
    exp = sum(r["months_expected_12m"] for r in act)
    return {"rows": rows, "active": len(act), "monthly_commitment": sum(r["monthly_amount"] for r in act),
            "consistency_12m": (sum(r["months_hit_12m"] for r in act) / exp) if exp else None}


def contributions(con, p, start, end, today=None, series=None):
    """Month by month: net contribution, market gain and value. market_gain = (value_end - value_start) - net_flow.
    Values are the engine's valuation at each month end (today for the current month), read from the materialised
    networth_daily series when given (`series`: date -> row), else computed."""
    today = today or dt.date.today()
    trades = portfolio.load_trades(con)
    if not trades:
        return {"rows": [], "total": {"net_contribution": 0.0, "market_gain": 0.0}}
    m = start.replace(day=1)
    ends = [month_end(add_months(m, -1))]
    while m <= end:
        ends.append(min(month_end(m), today))
        m = add_months(m, 1)
    if series:
        def at(d):
            past = [r for k, r in series.items() if k <= d.isoformat()]
            return max(past, key=lambda r: r["date"]) if past else None
        hist = {}
        for e in ends:
            r = at(e)
            hist[e.isoformat()] = {"value": r["invested_value_p"] / 100, "invested": r["cost_p"] / 100} if r else None
    else:
        hist = {h["date"]: h for h in portfolio.history(con, dates=ends)}
    flow = defaultdict(lambda: {"in": 0, "out": 0})
    for t in trades:
        if t["type"] in ("Buy", "SIP"):
            flow[t["date"][:7]]["in"] += t["amount_p"]
        elif t["type"] == "Sell":
            flow[t["date"][:7]]["out"] += t["amount_p"]
    cum = sum(f["in"] - f["out"] for k, f in flow.items() if k < start.strftime("%Y-%m"))
    rows = []
    prev = (hist.get(ends[0].isoformat()) or {"value": 0.0})["value"]
    for e in ends[1:]:
        k = e.strftime("%Y-%m")
        f = flow.get(k, {"in": 0, "out": 0})
        net = f["in"] - f["out"]
        cum += net
        h = hist.get(e.isoformat()) or {"value": 0.0, "invested": 0.0}      # absent = nothing held yet
        v = h["value"]
        rows.append({"month": k, "contributed": f["in"] / 100, "withdrawn": f["out"] / 100, "net_contribution": net / 100,
                     "cumulative_contribution": cum / 100, "value": v, "cost_basis": h["invested"],
                     "market_gain": v - prev - net / 100, "unrealised_gain": v - h["invested"]})
        prev = v
    return {"rows": rows, "total": {"net_contribution": sum(r["net_contribution"] for r in rows),
                                    "market_gain": sum(r["market_gain"] for r in rows)}}


def tax(p, today=None):
    """Realised gains by FY, unrealised long/short-term split, and per person: tax if sold today, exemption headroom and
    what can be harvested; then the holdings to harvest, to offset gains with, and about to turn long-term."""
    today = today or dt.date.today()
    harvest, losses, soon = [], [], []
    for h, x in portfolio.by_position(p["holdings"]):
        ref = {"key": h["key"], "label": h["asset"], "class": h["class"], "investor": x.get("investor")}
        if portfolio.tax_rule(h["asset"], h["class"])[3] and x["lt_gain"] > 0:
            harvest.append({**ref, "lt_gain": x["lt_gain"], "platform": x["platform"]})
        if x["gain"] < 0 and portfolio.can_offset(h["class"]):
            losses.append({**ref, "loss": x["gain"], "st_gain": x["st_gain"], "lt_gain": x["lt_gain"]})
        if x.get("lt_soon_days") is not None:
            soon.append({**ref, "days": x["lt_soon_days"], "st_gain": x["lt_soon_gain"]})
    harvest.sort(key=lambda x: -x["lt_gain"])
    losses.sort(key=lambda x: x["loss"])
    s = today.year if today.month >= 4 else today.year - 1
    return {"fy": f"FY{s % 100:02d}-{(s + 1) % 100:02d}", "realized": p["realized"], "tax_if_sold_today": p["tax_if_sold_today"],
            "by_investor": p["tax_by_investor"], "ltcg_exemption_left": p["ltcg_exemption_left"], "unrealised": {"st": sum(h["st_gain"] for h in p["holdings"]),
                                                        "lt": sum(h["lt_gain"] for h in p["holdings"])},
            "harvestable_ltcg": sum(x["harvestable"] for x in p["tax_by_investor"]), "harvest_candidates": harvest[:10], "loss_candidates": losses[:10],
            "turning_long_term": sorted(soon, key=lambda x: x["days"])}
