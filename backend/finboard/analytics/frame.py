"""Ledger rows enriched with stable dimension references, one filter grammar for every endpoint, and the ledger query.

Dimensions (RULINGS C27): every value has a stable `key` (used in filters and URLs) and a display `label`.
  dimension     key                                   label
  account       account.key  (e.g. card:example:1234)  account display name
  group         category group id ("g<id>"), or "g:<name>" for a config-only group
  category      category id, or "none"                 category name
  merchant      merchant id, or "none"                 merchant display name
  rail          rail code (card, upi, nach, ...)       "UPI", "NACH / autopay", ...
  month         YYYY-MM                                YYYY-MM
  kind, account_type                                   the value itself

Money is integer paise (`amount_p`) in every sum (C10); rupees appear only in API output.
Filters (exact key match unless noted): month, from, to (inclusive), account, account_type, kind, direction, group,
category, merchant, rail, q (substring of merchant/category/account label), min, max (rupees).
"""
import datetime as dt

from . import store
from .taxonomy import PEOPLE_CATEGORIES, RAIL_LABELS, Taxonomy

FILTERS = ("month", "from", "to", "account", "account_type", "kind", "direction", "group", "category", "merchant",
           "rail", "q", "min", "max")
DIMENSIONS = ("month", "group", "category", "merchant", "account", "rail", "kind", "account_type")
KEY = {"account": "account_key", "group": "group_key", "category": "category_key", "merchant": "merchant_ref",
       "rail": "rail_code", "month": "month", "kind": "kind", "account_type": "account_type", "direction": "direction"}
LABEL = {"account": "account", "group": "group", "category": "category", "merchant": "merchant", "rail": "rail",
         "month": "month", "kind": "kind", "account_type": "account_type", "direction": "direction"}
SORTS = {"ts": "ts", "amount": "amount_p", "merchant": "merchant", "category": "category", "account": "account"}


def load(con, tax=None, start=None, end=None, include_family=False):
    """Enriched ledger rows in [start, end] (dates or ISO strings), oldest first.

    Kind adjustments (one place, so every metric agrees):
      internal movements (v_ledger.internal: card settlements, own-account transfers) -> 'transfer', never income/spend
      an inbound credit linked to a family account (link family_transfer) -> 'family_in': neither income nor netted
      money received from people, when settings people_credits = "net_against_spend" -> 'received_back': a credit
        that nets against spending (shown as a negative "Received back" line), not income"""
    tax = tax or Taxonomy()
    net_people = tax.s.get("people_credits") == "net_against_spend"
    out = []
    for t in store.txns(con, start, end, include_family):
        t["kind"] = t.get("kind") or "other"
        if t.get("internal") and t["kind"] in ("spend", "income", "refund"):
            t["kind"] = "transfer"
        if t["direction"] == "credit" and t.get("link_kind") == "family_transfer":
            t["kind"] = "family_in"
        elif (net_people and t["kind"] == "income" and t["direction"] == "credit"
              and (t.get("category") in PEOPLE_CATEGORIES or t.get("category_group") == "From people")):
            t["kind"] = "received_back"
        t["category"] = t.get("category") or "Uncategorised"
        t["category_key"] = str(t["category_id"]) if t.get("category_id") is not None else "none"
        t["group"] = tax.group(t["kind"], t["category"], t.get("category_group") if t["kind"] in ("spend", "income") else None)
        t["group_key"] = (f"g{t['category_group_id']}" if t.get("category_group_id") is not None and t["group"] == t.get("category_group")
                          else f"g:{t['group']}")
        t["merchant"] = t.get("merchant") or "Unknown"
        t["merchant_ref"] = str(t["merchant_id"]) if t.get("merchant_id") is not None else "none"
        t["month"] = t.get("month") or t["ts"][:7]
        t["rail_code"] = (t.get("rail") or "other").lower()
        t["rail"] = RAIL_LABELS.get(t["rail_code"], "Other bank")
        t["amount"] = t["amount_p"] / 100
        out.append(t)
    return out


def clean_filters(f):
    f = {k: str(v) for k, v in (f or {}).items() if k in FILTERS and v not in (None, "")}
    for k in ("min", "max"):
        if k in f:
            try:
                f[k] = round(float(f[k]) * 100)            # rupees in, paise inside
            except (TypeError, ValueError):
                raise ValueError(f"`{k}` must be a number")
    for k in ("from", "to"):
        if k in f:
            try:
                dt.date.fromisoformat(f[k][:10])
            except ValueError:
                raise ValueError(f"`{k}` must be YYYY-MM-DD")
    return f


def match(t, f, skip=None):
    for k in ("month", "account", "account_type", "kind", "direction", "group", "category", "merchant", "rail"):
        if k != skip and k in f and str(t[KEY[k]]) != f[k]:
            return False
    if "from" in f and t["ts"][:10] < f["from"][:10]:
        return False
    if "to" in f and t["ts"][:10] > f["to"][:10]:
        return False
    if "q" in f:
        q = f["q"].lower()
        if not any(q in (t[k] or "").lower() for k in ("merchant", "category", "account")):
            return False
    if "min" in f and t["amount_p"] < f["min"]:
        return False
    if "max" in f and t["amount_p"] > f["max"]:
        return False
    return True


def apply(rows, f, skip=None):
    return [t for t in rows if match(t, f, skip)]


def dim(t, d):
    """{key, label} of one dimension value of a row."""
    return {"key": str(t[KEY[d]]), "label": t[LABEL[d]]}


def public(t):
    """One ledger row as the API returns it: every dimension as {key, label}."""
    return {"id": t["id"], "uid": t.get("uid"), "ts": t["ts"], "amount": t["amount_p"] / 100, "amount_p": t["amount_p"],
            "direction": t["direction"], "kind": t["kind"], "currency": t.get("currency"), "amount_orig": t.get("amount_orig"),
            "account": dim(t, "account"), "account_type": t["account_type"], "group": dim(t, "group"),
            "category": dim(t, "category"), "merchant": dim(t, "merchant"), "rail": dim(t, "rail"),
            "origin": t.get("origin"), "internal": bool(t.get("internal")), "link_kind": t.get("link_kind"),
            "linked_txn_id": t.get("linked_txn_id"), "linked_trade_id": t.get("linked_trade_id"),
            "refunded": (t.get("refunded_p") or 0) / 100}


def query(con, filters=None, limit=100, offset=0, sort="ts", desc=True, facets=True, tax=None, include_family=False):
    """Ledger list: matching rows (paged), totals, and cross-filter facets (each facet ignores its own filter)."""
    f = clean_filters(filters)
    if sort not in SORTS:
        raise ValueError(f"`sort` must be one of {', '.join(SORTS)}")
    try:
        limit, offset = max(1, min(int(limit), 1000)), max(0, int(offset))
    except (TypeError, ValueError):
        raise ValueError("`limit` and `offset` must be integers")
    rows = load(con, tax, f.get("from"), f.get("to"), include_family)
    hit = apply(rows, f)
    col = SORTS[sort]
    hit.sort(key=lambda t: (t[col] if t[col] is not None else "", t["id"]), reverse=desc)
    debit = sum(t["amount_p"] for t in hit if t["direction"] == "debit")
    credit = sum(t["amount_p"] for t in hit if t["direction"] == "credit")
    out = {"rows": [public(t) for t in hit[offset:offset + limit]], "total": len(hit),
           "debit": debit / 100, "credit": credit / 100, "filters": f, "limit": limit, "offset": offset}
    if facets:
        out["facets"] = {}
        for d in DIMENSIONS:
            agg = {}
            for t in apply(rows, f, skip=d):
                k = str(t[KEY[d]])
                a = agg.setdefault(k, {"key": k, "label": t[LABEL[d]], "n": 0, "debit_p": 0, "credit_p": 0})
                a["n"] += 1
                a["debit_p" if t["direction"] == "debit" else "credit_p"] += t["amount_p"]
            vals = list(agg.values())
            if d == "month":
                vals.sort(key=lambda a: a["key"])
            else:
                vals.sort(key=lambda a: (-a["debit_p"], -a["n"], a["key"]))
                vals = vals[:40] if d == "merchant" else vals
            out["facets"][d] = [{"key": a["key"], "label": a["label"], "n": a["n"], "debit": a["debit_p"] / 100,
                                 "credit": a["credit_p"] / 100} for a in vals]
    return out


def trades(con, instrument=None, asset_class=None, platform=None, limit=500):
    return [{"id": t["id"], "uid": t["uid"], "date": t["date"], "type": t["type"], "units": t["units"], "price": t["price"],
             "amount": t["amount"], "instrument": {"key": t["instrument_key"], "label": t["instrument"]},
             "asset_class": t["asset_class"], "platform": {"key": t["platform_key"], "label": t["platform"]},
             "origin": t["origin"], "estimated": bool(t["estimated"]), "funded_by_txn_id": t["funded_by_txn_id"]}
            for t in store.trades(con, instrument, asset_class, platform, limit)]


def price_series(con, instrument_key, since=None):
    return store.prices(con, instrument_key, since or (dt.date.today() - dt.timedelta(days=3 * 365)).isoformat())
