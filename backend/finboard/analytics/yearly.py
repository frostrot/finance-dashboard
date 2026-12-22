"""Investments year by year (calendar or Indian financial year), from the materialised networth_daily (C24).

For each period: value at the start (the day before it; 0 before the first trade), money added (purchases less
sales, the change in cumulative net contributions), growth = end value - start value - money added, and growth % on
the average money at work: growth / (start value + money added / 2) (the simple Dietz approximation: money added
during the year counts for half of it). Investments only: cash balances are not recorded historically."""
import datetime as dt

from . import store

NOTE = ("Investments only (cash is not recorded for past years). Growth = end value − start value − money added; "
        "growth % = growth ÷ (start value + half the money added), because money added during the year was "
        "invested for about half of it on average.")


def _periods(first, last, basis):
    """(label, start, end) covering first..last."""
    if basis == "fy":
        y = first.year if first.month >= 4 else first.year - 1
        while dt.date(y, 4, 1) <= last:
            yield f"FY {y}-{str(y + 1)[2:]}", dt.date(y, 4, 1), dt.date(y + 1, 3, 31)
            y += 1
    else:
        for y in range(first.year, last.year + 1):
            yield str(y), dt.date(y, 1, 1), dt.date(y, 12, 31)


def compute(con, basis="calendar"):
    rows = [r for r in store.networth_daily(con) if r["invested_value_p"] is not None]
    if not rows:
        return {"basis": basis, "rows": [], "note": NOTE}
    by_date = {r["date"]: r for r in rows}
    dates = sorted(by_date)
    first, last = dt.date.fromisoformat(dates[0]), dt.date.fromisoformat(dates[-1])

    def at(day):
        """The latest row on or before `day`, or None before the data starts."""
        iso = day.isoformat()
        lo, hi = 0, len(dates)
        while lo < hi:
            mid = (lo + hi) // 2
            if dates[mid] <= iso:
                lo = mid + 1
            else:
                hi = mid
        return by_date[dates[lo - 1]] if lo else None

    out = []
    for label, start, end in _periods(first, last, basis):
        partial = end > last
        a, b = at(start - dt.timedelta(days=1)), at(min(end, last))
        v0 = (a["invested_value_p"] if a else 0) / 100
        c0 = (a["contributions_p"] or 0) / 100 if a else 0.0
        v1, c1 = b["invested_value_p"] / 100, (b["contributions_p"] or 0) / 100
        added = c1 - c0
        growth = v1 - v0 - added
        base = v0 + added / 2
        out.append({"label": label, "start": max(start, first).isoformat(), "end": b["date"], "partial": partial,
                    "start_value": v0, "money_added": added, "growth": growth,
                    # the first year starts from nothing: a % on a few weeks of a small, growing base means nothing
                    "growth_pct": growth / base if base > 0 and v0 > 0 else None, "end_value": v1,
                    "classes": {k: v / 100 for k, v in (b["by_class"] or {}).items() if v}})
    return {"basis": basis, "rows": out, "note": NOTE}
