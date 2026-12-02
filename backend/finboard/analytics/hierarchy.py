"""Hierarchical roll-ups with comparisons: Spending -> group -> category -> merchant, Income -> group -> category ->
payer, or any level order the caller picks (account, rail, month, account_type).

Every node carries the same fields, so one UI component (a tree table) renders any level:
  id            path of keys joined by "/" (stable: keys are ids, never display names)
  level         the dimension at this depth ("total" at the root)
  key, label    stable key of the value (filters, URLs) and its display name
  value_p       signed integer paise in the period (spend tree: spend positive, refunds negative); value = rupees
  count         rows behind the value
  share         value / parent value;  share_total: value / root value
  compare       {"prev"|"yoy"|"avg": {"value", "delta", "delta_pct"}} for the modes requested
  budget        monthly budget x period months (category level, summed into groups), when configured
  filters       the /api/txns filters that list exactly the rows behind this node (drill-down)
  children      the next level: top N by |value|, the rest folded into one node with others=true
Sums are integers, so every parent equals the sum of its children exactly.
"""
import calendar
import datetime as dt
from collections import defaultdict

from .frame import KEY, LABEL


def month_equiv(period):
    """Calendar months covered: each touched month counts days covered / days in that month (a full month = 1.0)."""
    total, d = 0.0, period.start
    while d <= period.end:
        dim = calendar.monthrange(d.year, d.month)[1]
        last = min(period.end, d.replace(day=dim))
        total += ((last - d).days + 1) / dim
        d = last + dt.timedelta(days=1)
    return total


def _sums(rows, levels, value_fn, labels):
    """path tuple of keys (any prefix) -> [paise, count]; fills labels[(level, key)]."""
    out = defaultdict(lambda: [0, 0])
    for t in rows:
        v = value_fn(t)
        if v is None:
            continue
        path = ()
        out[path][0] += v
        out[path][1] += 1
        for lv in levels:
            k = str(t[KEY[lv]])
            labels.setdefault((lv, k), t[LABEL[lv]])
            path = path + (k,)
            out[path][0] += v
            out[path][1] += 1
    return out


def _cmp(cur_p, other_p):
    if other_p is None:
        return None
    d = cur_p - other_p
    return {"value": other_p / 100, "delta": d / 100, "delta_pct": (d / abs(other_p)) if other_p else None}


def build(rows, levels, value_fn, base_filters=None, compare=None, top=8, budget=None):
    """rows: enriched ledger rows restricted to the period. compare: {mode: (rows, scale)}; a node's comparison value is
    its paise over those rows x scale (scale turns a multi-month baseline into a per-period average).
    budget: {(level, key): rupees} for the period."""
    labels = {}
    cur = _sums(rows, levels, value_fn, labels)
    cmps = {m: (_sums(r, levels, value_fn, labels), s) for m, (r, s) in (compare or {}).items()}
    budget = budget or {}
    root_p = cur[()][0]

    def filters_for(path):
        return {**(base_filters or {}), **{levels[i]: k for i, k in enumerate(path)}}

    def common(path, v, n, parent_p, lv, key, label):
        out = {"id": "/".join(path) or "total", "level": lv, "key": key, "label": label, "value_p": v, "value": v / 100,
               "count": n, "share": (v / parent_p) if parent_p else None, "share_total": (v / root_p) if root_p else None,
               "filters": filters_for(path)}
        return out

    def node(path, parent_p):
        v, n = cur.get(path, (0, 0))
        lv = levels[len(path) - 1] if path else "total"
        out = common(path, v, n, parent_p, lv, path[-1] if path else "total", labels.get((lv, path[-1])) if path else "Total")
        if cmps:
            out["compare"] = {m: _cmp(v, round(s.get(path, (0, 0))[0] * sc)) for m, (s, sc) in cmps.items()}
        b = _budget(path, lv)
        if b is not None:
            out["budget"] = b
            out["budget_used"] = (v / 100) / b if b else None
        if len(path) < len(levels):
            out["children"] = children(path, v)
        return out

    def _budget(path, lv):
        if not path or not budget:
            return None
        if (lv, path[-1]) in budget:
            return budget[(lv, path[-1])]
        if len(path) < len(levels):                # roll budgets of the next level up (categories into their group)
            nxt = levels[len(path)]
            kids = {p[-1] for p in cur if len(p) == len(path) + 1 and p[:-1] == path}
            vals = [budget[(nxt, k)] for k in kids if (nxt, k) in budget]
            return sum(vals) if vals else None
        return None

    def children(path, parent_p):
        depth = len(path)
        keys = {p[depth] for p in cur if len(p) == depth + 1 and p[:depth] == path}
        for s, _ in cmps.values():          # things that stopped still show (value 0, comparison > 0)
            keys |= {p[depth] for p in s if len(p) == depth + 1 and p[:depth] == path}
        lv = levels[depth]
        val = lambda k: cur.get(path + (k,), (0, 0))[0]
        ks = sorted(keys) if lv == "month" else sorted(keys, key=lambda k: (-abs(val(k)), k))
        if lv == "month" or len(ks) <= top:
            return [node(path + (k,), parent_p) for k in ks]
        kept = [node(path + (k,), parent_p) for k in ks[:top]]
        rest = ks[top:]
        rv = sum(val(k) for k in rest)
        other = common(path + ("others",), rv, sum(cur.get(path + (k,), (0, 0))[1] for k in rest), parent_p, lv,
                       "others", f"{len(rest)} others")
        other["others"] = True
        other["filters"] = filters_for(path)          # the parent's rows; the UI excludes the kept keys
        other["excluded_keys"] = ks[:top]
        if cmps:
            other["compare"] = {m: _cmp(rv, round(sum(s.get(path + (k,), (0, 0))[0] for k in rest) * sc))
                                for m, (s, sc) in cmps.items()}
        return kept + [other]

    return node((), None)


# ---------------------------------------------------------------- value functions (integer paise)
def spend_value(t):
    """Net spend: spend debits positive; refunds and money received back from people negative (root = net spend)."""
    if t["kind"] == "spend" and t["direction"] == "debit":
        return t["amount_p"]
    if t["kind"] in ("refund", "received_back") and t["direction"] == "credit":
        return -t["amount_p"]
    return None


def income_value(t):
    return t["amount_p"] if (t["kind"] == "income" and t["direction"] == "credit") else None


SPEND_LEVELS = ("group", "category", "merchant")
INCOME_LEVELS = ("group", "category", "merchant")
ALLOWED_LEVELS = ("group", "category", "merchant", "account", "account_type", "rail", "month")
