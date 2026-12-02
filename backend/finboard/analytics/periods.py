"""Reporting periods and their comparison windows.

`period` grammar (all inclusive date ranges):
  this_month | last_month | 3m | 6m | 12m | 24m   N calendar months ending with the current month
  ytd | fy | last_fy                              calendar year to date; Indian financial year (Apr-Mar)
  all                                             from the first transaction
  YYYY-MM | YYYY | FY25-26                        one month, calendar year, financial year
  explicit from=YYYY-MM-DD&to=YYYY-MM-DD          overrides period

A period that contains today is `partial`. Comparisons are like-for-like: `prev` shifts the whole window back by its
own length in months (a partial window compares to the same days), `yoy` shifts it back 12 months, `avg` is the mean
per month of the 6 complete months before the window, scaled to the window's month count.
"""
import calendar
import datetime as dt
import re

D = dt.date.fromisoformat


def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def month_start(d):
    return d.replace(day=1)


def month_end(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def fy_start(d):
    return dt.date(d.year if d.month >= 4 else d.year - 1, 4, 1)


def fy_label(d):
    s = fy_start(d).year
    return f"FY{s % 100:02d}-{(s + 1) % 100:02d}"


def months_between(a, b):
    """Calendar months touched by [a, b], e.g. Jan 15 - Mar 2 -> 3."""
    return (b.year - a.year) * 12 + b.month - a.month + 1


def month_keys(a, b):
    out, m = [], month_start(a)
    while m <= b:
        out.append(m.strftime("%Y-%m"))
        m = add_months(m, 1)
    return out


class Period:
    def __init__(self, start, end, label, today):
        self.start, self.end, self.label = start, min(end, today) if start <= today else end, label
        self.today = today
        self.partial = start <= today <= end
        self.months = months_between(self.start, self.end)

    def shifted(self, months, label):
        s = add_months(self.start, -months)
        e = add_months(self.end, -months)
        if self.end == month_end(self.end) and not self.partial:
            e = month_end(e)
        return Period(s, e, label, self.today)

    def compare(self, mode):
        if mode == "prev":
            return self.shifted(self.months, "previous period")
        if mode == "yoy":
            return self.shifted(12, "same period last year")
        return None

    def contains(self, iso):
        return self.start.isoformat() <= iso[:10] <= self.end.isoformat()

    def to_json(self):
        return {"from": self.start.isoformat(), "to": self.end.isoformat(), "label": self.label,
                "months": self.months, "partial": self.partial}


def resolve(period=None, start=None, end=None, today=None, first=None):
    """-> Period. `first` is the earliest data date (for `all`). Raises ValueError on bad input."""
    today = today or dt.date.today()
    if start or end:
        s = D(start[:10]) if start else (first or dt.date(2000, 1, 1))
        e = D(end[:10]) if end else today
        if e < s:
            raise ValueError("`to` is before `from`")
        return Period(s, e, f"{s} to {e}", today)
    p = (period or "12m").strip()
    cur = month_start(today)
    if p == "this_month":
        return Period(cur, month_end(today), today.strftime("%b %Y"), today)
    if p == "last_month":
        s = add_months(cur, -1)
        return Period(s, month_end(s), s.strftime("%b %Y"), today)
    m = re.fullmatch(r"(\d{1,3})m", p)
    if m:
        n = int(m.group(1))
        if not 1 <= n <= 240:
            raise ValueError("months must be 1-240")
        return Period(add_months(cur, -(n - 1)), month_end(today), f"last {n} months", today)
    if p == "ytd":
        return Period(dt.date(today.year, 1, 1), today, f"{today.year} to date", today)
    if p == "fy":
        s = fy_start(today)
        return Period(s, dt.date(s.year + 1, 3, 31), fy_label(today), today)
    if p == "last_fy":
        s = dt.date(fy_start(today).year - 1, 4, 1)
        return Period(s, dt.date(s.year + 1, 3, 31), fy_label(s), today)
    if p == "all":
        s = month_start(first) if first else dt.date(2000, 1, 1)
        return Period(s, today, "all time", today)
    m = re.fullmatch(r"(\d{4})-(\d{2})", p)
    if m:
        s = dt.date(int(m.group(1)), int(m.group(2)), 1)
        return Period(s, month_end(s), s.strftime("%b %Y"), today)
    m = re.fullmatch(r"\d{4}", p)
    if m:
        y = int(p)
        return Period(dt.date(y, 1, 1), dt.date(y, 12, 31), p, today)
    m = re.fullmatch(r"FY(\d{2})-(\d{2})", p, re.I)
    if m:
        s = dt.date(2000 + int(m.group(1)), 4, 1)
        return Period(s, dt.date(s.year + 1, 3, 31), f"FY{m.group(1)}-{m.group(2)}", today)
    raise ValueError(f"unknown period {p!r}")
