"""Authoritative trade documents (store): exchange alerts, broker tradebooks, MF registrar CAS, applied to the trade
ledger in authority order (registrar last, so it has the final word on MF units).

    kind        window semantics
    exchange    corrects and adds per (instrument, day, side); never removes (the other exchange may hold the rest)
    tradebook   exact inside [date_from, date_to] for its instruments
    cas_mf      exact inside the statement period for every scheme listed (even schemes with no transactions)

Inside an exact window the ledger for an instrument is exactly the document: matched trades take its date, units and
price (trade_source role confirmed/corrected), missing ones are added, extra ones are removed. One-to-one matching:
same instrument and side, within 4 days, amount within 2% (min Rs 5) or units within 1%."""
import datetime as dt
import json

from . import entities as E
from .entities import P
from .invest import add, tsrc

ORDER = {"exchange": 0, "tradebook": 1, "cas_mf": 2}


def save(con, doc_key, kind, rows, date_from=None, date_to=None, assets=(), platform=None, meta=None, file_name=None, investor=None,
         holdings=None, extra=None):
    """rows: [{asset, cls, date, side: buy|sell, units, price, amount?, trade_id?, platform?, estimated?, note?}] with
    instruments resolved. investor: whose statement (None = the user); it is authoritative only for that person's trades
    (core/investors.py). holdings: {as_of, rows: [{asset, cls, units}]}, the balance the statement states on its platform
    (applied by invest.confirmed_balances). extra: further payload keys, e.g. a platform statement's `deposits`
    (cash.deposit_notices) and `purchases` without share counts (invest.depository)."""
    from .documents import save as save_doc
    if not rows and not assets and not holdings and not any((extra or {}).values()):
        return None
    dates = [r["date"] for r in rows] + ([holdings["as_of"]] if holdings else []) + \
        [x["date"] for v in (extra or {}).values() if isinstance(v, list) for x in v if isinstance(x, dict) and x.get("date")]
    lo = date_from or min(dates)
    hi = date_to or max(dates)
    allassets = sorted(set(assets) | {r["asset"] for r in rows})
    payload = {"rows": rows, "assets": allassets}
    if holdings:
        payload["holdings"] = holdings
    if investor:
        payload["investor"] = investor
    payload.update({k: v for k, v in (extra or {}).items() if v})     # facts beside the trades (deposits, unit-less buys)
    return save_doc(con, kind, doc_key, payload, lo, hi, platform=platform, meta=meta, file_name=file_name)


def _iid(con, name, cls):
    return E.instrument(con, name, cls or "Stocks")


def _inv(payload):
    return payload.get("investor") or None


def _tagged(p, inv):
    from ..core import investors
    return investors.tag(p, inv) if inv else p


def _platform(con, iid, row, doc, inv=None):
    from ..core import investors
    p = row.get("platform") or doc["platform"]
    if p:
        return _tagged(p, inv)
    cond, args = investors.account_scope(inv)
    r = con.execute(f"""SELECT a.name FROM trade t JOIN account a ON a.id=t.account_id WHERE t.instrument_id=? AND {cond}
                        ORDER BY t.date DESC, t.id DESC LIMIT 1""", (iid, *args)).fetchone()
    return r[0] if r else _tagged(None, inv)


def _apply_exact(con, doc, payload):
    from .invest import CLAIM, PRIMARY
    inv = _inv(payload)
    lo, hi = doc["date_from"], doc["date_to"]
    stats = {"confirmed": 0, "corrected": 0, "added": 0, "removed": 0}
    cls_of = {r["asset"]: r.get("cls") for r in payload["rows"]}
    by_asset = {a: [] for a in payload.get("assets") or []}
    for i, r in enumerate(payload["rows"]):
        by_asset.setdefault(r["asset"], []).append((i, r))
    primary = f"AND COALESCE(note, '') NOT LIKE '{PRIMARY}%'" if doc["kind"] == "tradebook" else ""
    for asset, trs in by_asset.items():
        x = E.find_instrument(con, asset)
        if not x and not trs:
            continue
        iid = x or _iid(con, asset, cls_of.get(asset))
        led = [dict(t) for t in con.execute(
            f"""SELECT id, date, type, units, price, amount_p, account_id FROM trade WHERE instrument_id=? AND type IN ('Buy','SIP','Sell')
                AND date BETWEEN date(?, '-4 day') AND date(?, '+4 day') AND {CLAIM} {primary} ORDER BY id""", (iid, lo, hi, inv or ""))]
        used = set()
        for i, r in sorted(trs, key=lambda x: (x[1]["date"], x[0])):
            amt = r.get("amount") or round(r["units"] * r["price"], 2)
            sell = r["side"] == "sell"
            best = None
            for t in led:
                if t["id"] in used or (t["type"] == "Sell") != sell:
                    continue
                gap = abs((dt.date.fromisoformat(t["date"]) - dt.date.fromisoformat(r["date"])).days)
                if gap > 4:
                    continue
                close = abs(t["amount_p"] / 100 - amt) <= max(0.02 * amt, 5) or abs(t["units"] - r["units"]) <= 0.01 * r["units"]
                if close and (best is None or gap < best[0]):
                    best = (gap, t)
            line = r.get("trade_id") or i
            if best:
                t = best[1]
                used.add(t["id"])
                exact = abs(t["units"] - r["units"]) < 0.0005 and t["date"] == r["date"]
                aid = E.platform_account(con, _tagged(r.get("platform") or doc["platform"], inv), r.get("cls")) \
                    if (r.get("platform") or doc["platform"]) else None
                if aid is None and inv and t["account_id"] is None:     # an unassigned trade this person's statement claims
                    aid = E.platform_account(con, _platform(con, iid, r, doc, inv), r.get("cls"))
                con.execute("UPDATE trade SET units=?, price=?, amount_p=?, date=?, account_id=COALESCE(?, account_id) WHERE id=?",
                            (r["units"], r["price"], P(amt), r["date"], aid, t["id"]))
                tsrc(con, t["id"], "confirmed" if exact else "corrected", document_id=doc["id"], line=line)
                stats["confirmed" if exact else "corrected"] += 1
            else:
                tid = add(con, iid, r["date"], "Sell" if sell else "Buy", r["units"], r["price"], P(amt), "document",
                          _platform(con, iid, r, doc, inv), document_id=doc["id"], line=line)
                used.add(tid)
                stats["added"] += 1
        # another person's statement removes only that person's own trades, never unassigned ones
        gone = [t["id"] for t in led if t["id"] not in used and lo <= t["date"] <= hi and not (inv and t["account_id"] is None)]
        con.executemany("DELETE FROM trade WHERE id=?", [(g,) for g in gone])
        stats["removed"] += len(gone)
    return stats


def _apply_exchange(con, doc, payload):
    """Per (instrument, day, side): ledger quantity equal -> reprice to the exchange's average price; ledger short ->
    add the difference; ledger long -> leave it (the rest may have filled on the other exchange)."""
    from .invest import CLAIM
    inv = _inv(payload)
    stats = {"matched": 0, "repriced": 0, "added": 0, "review": 0}
    moved = set()
    for i, r in enumerate(payload["rows"]):
        iid = _iid(con, r["asset"], r.get("cls"))
        typ = ("Sell",) if r["side"] == "sell" else ("Buy", "SIP")
        led = [dict(t) for t in con.execute(
            f"""SELECT * FROM trade WHERE instrument_id=? AND type IN ({','.join('?' * len(typ))})
                AND date BETWEEN date(?, '-1 day') AND date(?, '+1 day') AND {CLAIM} ORDER BY id""", (iid, *typ, r["date"], r["date"], inv or ""))]
        oq = sum(t["units"] for t in led)
        tol = max(1e-6, r.get("units_tol") or 0.0)         # a quantity printed rounded matches within its rounding
        plat = r.get("platform") or doc["platform"]
        # the confirmation names the broker: evidence for the platform. Another person's confirmation claims unassigned
        # trades only when they are exactly its quantity (otherwise some may be the user's)
        if plat or (inv and abs(oq - r["units"]) < tol):
            aid = E.platform_account(con, _tagged(plat, inv), r.get("cls"))
            for t in led:
                if t["account_id"] is None and (not inv or abs(oq - r["units"]) < tol):
                    con.execute("UPDATE trade SET account_id=? WHERE id=?", (aid, t["id"]))
        if abs(oq - r["units"]) < tol:
            if not r.get("estimated") and any(abs((t["price"] or 0) - r["price"]) > 0.005 * r["price"] for t in led):
                for t in led:
                    con.execute("UPDATE trade SET price=?, amount_p=? WHERE id=?", (r["price"], P(r["price"] * t["units"]), t["id"]))
                    tsrc(con, t["id"], "repriced", document_id=doc["id"], line=i)
                stats["repriced"] += 1
            else:
                for t in led:
                    tsrc(con, t["id"], "confirmed", document_id=doc["id"], line=i)
                stats["matched"] += 1
        elif oq < r["units"] - tol:
            missing = round(r["units"] - oq, 6)
            # a depository movement seen before this confirmation was added at its settlement date (trade day + 1..6
            # calendar days): it is this fill, not another one. Move it to the trade day at the exchange price.
            settled = next((dict(t) for t in con.execute(
                f"""SELECT * FROM trade WHERE instrument_id=? AND type IN ({','.join('?' * len(typ))}) AND origin='evidence'
                    AND date > date(?, '+1 day') AND date <= date(?, '+6 day') AND ABS(units - ?) < 1e-6 AND {CLAIM}
                    ORDER BY date, id""", (iid, *typ, r["date"], r["date"], missing, inv or ""))
                if t["id"] not in moved), None)
            if settled:
                moved.add(settled["id"])
                con.execute("UPDATE trade SET date=?, price=?, amount_p=? WHERE id=?",
                            (r["date"], r["price"], P(r["price"] * missing), settled["id"]))
                tsrc(con, settled["id"], "corrected", document_id=doc["id"], line=i)
                stats["settled"] = stats.get("settled", 0) + 1
                continue
            add(con, iid, r["date"], "Sell" if r["side"] == "sell" else "Buy", missing, r["price"], P(missing * r["price"]), "document",
                _platform(con, iid, r, doc, inv), estimated=int(bool(r.get("estimated"))), note=r.get("note"),
                document_id=doc["id"], line=i)
            stats["added"] += 1
        else:
            stats["review"] += 1
    return stats


def apply_all(con):
    out = {}
    docs = con.execute("SELECT * FROM document WHERE kind IN ('exchange','tradebook','cas_mf')").fetchall()
    payloads = {d["id"]: json.loads(d["payload"]) for d in docs}
    # a document that prints rounded quantities (units_tol) goes after the exact ones, so an exact confirmation of the
    # same fill sets the trade and the rounded one only confirms it
    approx = lambda d: any(r.get("units_tol") for r in payloads[d["id"]].get("rows", []))
    for doc in sorted(docs, key=lambda d: (ORDER[d["kind"]], approx(d), d["date_from"] or "", d["doc_key"])):
        p = payloads[doc["id"]]
        out[doc["doc_key"]] = _apply_exchange(con, doc, p) if doc["kind"] == "exchange" else _apply_exact(con, doc, p)
    return out
