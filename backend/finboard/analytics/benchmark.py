"""Would a plain index fund have done better? Every rupee put in and taken out, on the same dates, replayed into one
Nifty 50 index fund (its published NAV: dividends reinvested, costs deducted), per market-priced asset class.

The NAV history is fetched by the price job (store/prices.benchmark) and kept in `fx` as pair BENCH:<AMFI code>. Without
it there is no comparison: nothing is assumed about what an index "usually" returns.
"""
import bisect
import datetime as dt

from . import store

CLASSES = ("Mutual Funds", "Stocks", "US Stocks", "Gold", "Crypto")      # priced by a market; EPF/PPF/NPS/deals are not


def compute(con, trades, classes, today, xirr):
    """{name, as_of, rows: [{class, value, xirr, benchmark_value, benchmark_xirr}], total} or None. `classes` are
    portfolio.compute's class rows; `xirr` its solver (the same one for both sides)."""
    name, series = store.benchmark(con)
    if not series:
        return None
    dates, navs = [d for d, _ in series], [v for _, v in series]

    def nav(day):                                   # an order on a holiday gets the next published NAV
        return navs[min(bisect.bisect_left(dates, day), len(navs) - 1)]
    value = {c["class"]: c["value"] for c in classes}
    rows, all_flows, all_units = [], [], 0.0
    for cls in CLASSES:
        flows = [(t["date"], -t["amount"] if t["type"] in ("Buy", "SIP") else t["amount"]) for t in trades
                 if t["asset_class"] == cls and t["type"] in ("Buy", "SIP", "Sell")]
        if not flows or value.get(cls, 0) < 1 or flows[0][0] < dates[0]:
            continue
        units = sum(-a / nav(d) for d, a in flows)
        dated = [(dt.date.fromisoformat(d), a) for d, a in flows]
        rows.append(_row(cls, value[cls], units * navs[-1], dated, today, xirr))
        all_flows += dated
        all_units += units
    if not rows:
        return None
    return {"name": name, "as_of": dates[-1], "rows": rows,
            "total": _row("All of these", sum(r["value"] for r in rows), all_units * navs[-1], all_flows, today, xirr)}


def _row(label, value, bench, flows, today, xirr):
    ok = bench > 0                                  # more was taken out than the index would have held: no fair end value
    return {"class": label, "value": value, "xirr": xirr(flows + [(today, value)]), "benchmark_value": bench if ok else None,
            "benchmark_xirr": xirr(flows + [(today, bench)]) if ok else None, "since": min(d for d, _ in flows).isoformat()}
