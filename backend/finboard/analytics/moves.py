"""What moved net worth since the last daily snapshot (the "last 24 hours" view).

The baseline is the valuation as seen on the latest earlier day (`snapshot`, kept because it cannot be reproduced).
Today's valuation minus that baseline is split into buckets that add up to the whole change:

  market      units the baseline already held, times the price change since that day
  new_trades  trades dated after the baseline day, at today's price
  back_dated  trades dated on or before the baseline day whose evidence reached finboard after it (a statement
              import or correction): they were not in the baseline even though their date is old
  cash        bank balances up, card dues down
  other       whatever the ledger cannot attribute: dated valuations (EPF, NPS, PPF), unpriced holdings, units that
              changed with no trade to show for it (a trade corrected or removed). Shown as such, never folded into the
              market move.

The snapshot records each priced holding's units and price as seen ("holdings"), so the baseline is exact; an older
snapshot without them falls back to ledger units and that day's price, and says so in `note`.

Per-holding rows exist only for priced holdings; a price missing on either day leaves that row's market move unknown
(None) and its change in `other`."""
import datetime as dt
from collections import defaultdict

from . import store
from .portfolio import VALUED, PriceBook

EPS = 0.5          # rupees: below this a move is noise


def compute(con, p, today):
    snaps = store.snapshots(con)
    prior = sorted(d for d in snaps if d < today.isoformat())
    if not prior:
        return {"available": False, "base_date": None, "base_net_worth": None, "net_worth": p["net_worth"], "change": None,
                "buckets": None, "classes": [], "rows": [], "gainers": [], "losers": [],
                "note": "No earlier daily snapshot yet. The comparison starts after the first full day."}
    base_date = prior[-1]
    b = snaps[base_date]
    after = (dt.date.fromisoformat(base_date) + dt.timedelta(days=1)).isoformat()

    new_u, back_u, names, cls_of = defaultdict(float), defaultdict(float), {}, {}
    for t in store.trade_arrivals(con):
        k = t["instrument_key"]
        names[k], cls_of[k] = t["instrument"], t["asset_class"]
        if t["date"] > base_date:
            new_u[k] += t["signed_units"] or 0
        elif t["stored"] and t["stored"][:10] >= after:
            back_u[k] += t["signed_units"] or 0

    pb = PriceBook(con)
    held = {h["key"]: h for h in p["holdings"]}
    seen = b.get("holdings")                   # {key: [units, price]} as seen at the baseline (absent in older snapshots)
    rows = []
    for k in set(held) | set(new_u) | set(back_u) | set(seen or {}):
        h = held.get(k)
        cls = h["class"] if h else cls_of.get(k)
        if cls in VALUED:
            continue
        u1 = h["units"] if h else 0.0
        px1 = h["price"] if h else pb.latest(k)[0]
        if px1 is None:                        # valued at cost: no price to split a move by
            continue
        if seen is not None:
            u0, px0 = seen.get(k, [0.0, None])
        else:                                  # older baseline: units from the ledger, price from the price history
            u0, px0 = u1 - new_u[k] - back_u[k], pb.on(k, base_date)
        if abs(u0) < 1e-6:
            u0 = 0.0
        if px0 is None and u0:
            continue                           # a held unit with no baseline price: its move is unknown (in `other`)
        r = {"instrument": {"key": k, "label": h["asset"] if h else names.get(k, k)}, "class": cls,
             "platform": h["platform"] if h else None,
             "units_then": u0, "units_now": u1, "price_then": px0, "price_now": px1,
             "value_then": None if px0 is None else u0 * px0, "value_now": u1 * px1,
             "market": u0 * (px1 - px0) if u0 else 0.0, "new_trades": new_u[k] * px1, "back_dated": back_u[k] * px1}
        r["other"] = (u1 - u0 - new_u[k] - back_u[k]) * px1     # units changed with no trade to show for it
        if abs(r["other"]) < EPS:
            r["other"] = 0.0
        r["change"] = r["market"] + r["new_trades"] + r["back_dated"] + r["other"]
        if abs(r["change"]) >= EPS or abs(u1 - u0) > 1e-6:
            rows.append(r)

    now_cls = {c["class"]: c["value"] for c in p["classes"]}
    then_cls = b.get("classes") or {}
    by_cls = defaultdict(lambda: {"market": 0.0, "new_trades": 0.0, "back_dated": 0.0})
    for r in rows:
        for f in ("market", "new_trades", "back_dated"):
            by_cls[r["class"]][f] += r[f]
    classes = []
    for c in sorted(set(now_cls) | set(then_cls)):
        v1, v0 = now_cls.get(c, 0.0), then_cls.get(c, 0.0)
        e = by_cls[c]
        x = {"class": c, "value_then": v0, "value_now": v1, "change": v1 - v0, **e}
        x["other"] = x["change"] - e["market"] - e["new_trades"] - e["back_dated"]
        if abs(x["change"]) >= EPS or abs(x["other"]) >= EPS or v1 or v0:
            classes.append(x)
    classes.sort(key=lambda x: -abs(x["change"]))

    cash = (p["cash"] - (b.get("cash") or 0.0)) - (p["card_due"] - (b.get("card_due") or 0.0))
    total = p["net_worth"] - b["net_worth"]
    buckets = {f: sum(x[f] for x in classes) for f in ("market", "new_trades", "back_dated", "other")}
    buckets["cash"] = cash
    buckets["other"] += total - sum(buckets.values())      # anything the snapshot's parts do not add up to
    rows.sort(key=lambda r: -abs(r["change"]))
    by_market = sorted((r for r in rows if abs(r["market"]) >= EPS), key=lambda r: -r["market"])
    return {"available": True, "base_date": base_date, "base_net_worth": b["net_worth"], "net_worth": p["net_worth"],
            "change": total, "buckets": buckets, "classes": classes, "rows": rows,
            "gainers": [r for r in by_market if r["market"] > 0][:5],
            "losers": [r for r in reversed(by_market) if r["market"] < 0][:5],
            "note": None if seen is not None else
            "This baseline did not record its own prices, so market moves use the price history for that day."}
