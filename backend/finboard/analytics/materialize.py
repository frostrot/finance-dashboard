"""Analytics-owned derived tables (RULINGS C24): valuation and statistics computed once per resolve, read by the API.

  networth_daily    one row per calendar day from the first trade: invested value (units x that day's price,
                    split-corrected; EPF/NPS/PPF by their valuation rule), FIFO cost, cumulative net contributions
                    (Buy + SIP - Sell to that day), cash and card outstanding where a
                    snapshot or today's live position exists, total = value + cash - cards (NULL before cash is known)
  recurring_stream  detected recurring streams (recurring.detect), keyed by the stable stream key

The schema owns the DDL; this module writes rows through store.py only. `run(con)` is called by v3 resolve inside its
transaction (no commit here), and is idempotent: the same ledger gives byte-identical tables.
"""
import datetime as dt

from . import frame, portfolio, recurring, store
from .periods import add_months
from .taxonomy import Taxonomy, settings as load_settings

P = lambda x: None if x is None else int(round(x * 100))


def networth_rows(con, today=None, since=None):
    """Daily rows from the first trade (or from `since`, a date or ISO string) to today."""
    today = today or dt.date.today()
    trades = portfolio.load_trades(con)
    if not trades:
        return []
    start = dt.date.fromisoformat(trades[0]["date"])
    if since:
        start = max(start, dt.date.fromisoformat(str(since)[:10]))
    days = [start + dt.timedelta(days=i) for i in range((today - start).days + 1)]
    hist = portfolio.history(con, dates=days)
    p = portfolio.compute(con, today=today)
    snaps = store.snapshots(con)
    net = {}
    for t in trades:
        if t["type"] in ("Buy", "SIP"):
            net[t["date"]] = net.get(t["date"], 0) + t["amount_p"]
        elif t["type"] == "Sell":
            net[t["date"]] = net.get(t["date"], 0) - t["amount_p"]
    cum = sum(v for d, v in net.items() if d < start.isoformat())     # contributions before the window
    out = []
    for h in hist:
        cum += net.get(h["date"], 0)
        s = snaps.get(h["date"])
        cash, cards = (s.get("cash"), s.get("card_due")) if s else (None, None)
        value, cost, classes = h["value"], h["invested"], h["classes"]
        if h["date"] == today.isoformat():                  # today: the live engine (identical valuation rules)
            value, cost, cash, cards = p["investments"], p["invested"], p["cash"], p["card_due"]
            classes = {c["class"]: c["value"] for c in p["classes"]}
        out.append({"date": h["date"], "invested_value_p": P(value), "cost_p": P(cost), "contributions_p": cum, "cash_p": P(cash),
                     "card_outstanding_p": P(cards),
                     "total_p": P(value + cash - (cards or 0)) if cash is not None else None,
                     "by_class": {k: P(v) for k, v in sorted(classes.items())}})
    return out


def recurring_rows(con, today=None):
    today = today or dt.date.today()
    s = load_settings()
    rows = frame.load(con, Taxonomy(s), add_months(today, -25), today)
    return recurring.to_rows(recurring.detect(rows, s, today), today.isoformat())


def run(con, today=None, since=None):
    """Recompute the derived tables. `since` (RULINGS N7: the earliest date resolve changed, state
    ledger_changed_since) limits networth_daily to rows from that date forward; None recomputes everything. The result
    is identical either way (tested). Recurring streams are always recomputed (cheap). Returns row counts."""
    nw = networth_rows(con, today, since)
    rec = recurring_rows(con, today)
    store.write_networth_daily(con, nw, since)
    store.write_recurring(con, rec)
    return {"networth_daily": len(nw), "recurring_stream": len(rec)}


def snapshot(con, today=None):
    """The v3 `snapshot` job: today's valuation as seen today (prices and balances of the day are not reproducible
    later), then the derived tables, so networth_daily picks up today's cash."""
    portfolio.snapshot(con)
    out = run(con, today)
    con.commit()
    return out
