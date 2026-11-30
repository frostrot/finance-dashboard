"""Authoritative trade documents: one mechanism for every document that states trades as fact.

    kind        source of the document                         window semantics
    exchange    NSE/BSE trade alert (any broker)               corrects and adds; never removes (one exchange can't see
                                                                fills on the other)
    tradebook   broker trade export (CSV)                      exact: inside [from, to], for its instruments
    cas_mf      CAMS/KFintech consolidated statement            exact: inside its statement period, for every scheme it
                (MF registrar of record, any broker or app)     lists (including schemes with no transactions)

Documents are stored once (table trade_documents) and re-applied by pipeline.resolve() in the order above, so the
registrar's statement has the final word on mutual-fund units. Inside an exact window, the ledger for an instrument is
exactly the document: matched trades take its date/units/price, missing ones are added, extra ones are removed.
Matching is one-to-one: same instrument, same side, within 4 days, amount within 2% or units within 1%.
"""
import datetime as dt
import json

ORDER = {"exchange": 0, "tradebook": 1, "cas_mf": 2}
TAG = {"exchange": "nse", "tradebook": "tradebook", "cas_mf": "cas"}

SCHEMA = """CREATE TABLE IF NOT EXISTS trade_documents (
    doc_id TEXT PRIMARY KEY, kind TEXT NOT NULL, date_from TEXT NOT NULL, date_to TEXT NOT NULL,
    platform TEXT, assets TEXT, rows TEXT NOT NULL, added TEXT NOT NULL
)"""


def save(con, doc_id, kind, rows, date_from=None, date_to=None, assets=(), platform=None):
    """rows: [{asset, cls, date, side: buy|sell, units, price, amount?, trade_id?, platform?}] with assets resolved."""
    con.execute(SCHEMA)
    if not rows and not assets:
        return
    lo = date_from or min(r["date"] for r in rows)
    hi = date_to or max(r["date"] for r in rows)
    allassets = sorted(set(assets) | {r["asset"] for r in rows})
    body = json.dumps(rows, sort_keys=True)
    for d in con.execute("SELECT doc_id, rows FROM trade_documents WHERE kind=? AND date_from=? AND date_to=? AND doc_id<>?",
                         (kind, lo, hi, doc_id)).fetchall():
        if json.dumps(json.loads(d["rows"]), sort_keys=True) == body:
            return                                     # the same document under another name: identity is content
    con.execute("INSERT OR REPLACE INTO trade_documents VALUES(?,?,?,?,?,?,?,?)",
                (doc_id, kind, lo, hi, platform, json.dumps(allassets), json.dumps(rows), dt.datetime.now().isoformat(timespec="seconds")))
    con.commit()


def _platform(con, asset, row, doc):
    if row.get("platform") or doc["platform"]:
        return row.get("platform") or doc["platform"]
    r = con.execute("SELECT platform FROM trades WHERE asset=? AND platform IS NOT NULL AND platform<>'' ORDER BY date DESC LIMIT 1",
                    (asset,)).fetchone()
    return r["platform"] if r else None


def _apply_exact(con, doc, rows):
    tag, lo, hi = TAG[doc["kind"]], doc["date_from"], doc["date_to"]
    stats = {"confirmed": 0, "corrected": 0, "added": 0, "removed": 0}
    by_asset = {a: [] for a in json.loads(doc["assets"] or "[]")}
    for r in rows:
        by_asset.setdefault(r["asset"], []).append(r)
    for asset, trs in by_asset.items():
        led = [dict(x) for x in con.execute(
            """SELECT id, date, type, units, price, amount, source FROM trades WHERE asset=? AND type IN ('Buy','SIP','Sell')
               AND date BETWEEN date(?, '-4 day') AND date(?, '+4 day')""", (asset, lo, hi))]
        used = set()
        for i, r in enumerate(sorted(trs, key=lambda x: x["date"])):
            amt = r.get("amount") or round(r["units"] * r["price"], 2)
            sell = r["side"] == "sell"
            best = None
            for t in led:
                if t["id"] in used or (t["type"] == "Sell") != sell:
                    continue
                gap = abs((dt.date.fromisoformat(t["date"]) - dt.date.fromisoformat(r["date"])).days)
                if gap > 4:
                    continue
                close = abs(t["amount"] - amt) <= max(0.02 * amt, 5) or abs(t["units"] - r["units"]) <= 0.01 * r["units"]
                if close and (best is None or gap < best[0]):
                    best = (gap, t)
            ref = f"{doc['doc_id']}#{r.get('trade_id') or i}"
            if best:
                t = best[1]
                used.add(t["id"])
                exact = abs(t["units"] - r["units"]) < 0.0005 and t["date"] == r["date"]
                con.execute(f"""UPDATE trades SET units=?, price=?, amount=?, date=?, platform=COALESCE(?, platform),
                                source=CASE WHEN source LIKE '%+{tag}' OR source='{tag}' THEN source ELSE source||'+{tag}' END WHERE id=?""",
                            (r["units"], r["price"], amt, r["date"], r.get("platform") or doc["platform"], t["id"]))
                stats["confirmed" if exact else "corrected"] += 1
            else:
                x = con.execute("SELECT id FROM trades WHERE source=? AND source_ref=?", (tag, ref)).fetchone()
                if x:
                    used.add(x["id"])
                    stats["confirmed"] += 1
                    continue
                cur = con.execute("INSERT INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox)"
                                  " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                  (r["date"], r["cls"], asset, "Sell" if sell else "Buy", r["units"], r["price"], amt,
                                   _platform(con, asset, r, doc), tag, ref, "document"))
                used.add(cur.lastrowid)
                stats["added"] += 1
        gone = [t["id"] for t in led if t["id"] not in used and lo <= t["date"] <= hi]
        con.executemany("DELETE FROM trades WHERE id=?", [(x,) for x in gone])
        stats["removed"] += len(gone)
    return stats


def _apply_exchange(con, doc, rows):
    """Per (instrument, day, side): ledger quantity equal -> reprice to the exchange's average price; ledger short ->
    add the difference; ledger long -> leave it (the rest may have filled on another exchange) and flag for review."""
    stats = {"matched": 0, "repriced": 0, "added": 0, "review": 0}
    for i, r in enumerate(rows):
        typ = ("Sell",) if r["side"] == "sell" else ("Buy", "SIP")
        led = [dict(x) for x in con.execute(
            f"""SELECT * FROM trades WHERE asset=? AND type IN ({','.join('?' * len(typ))}) AND date BETWEEN date(?, '-1 day') AND date(?, '+1 day')""",
            (r["asset"], *typ, r["date"], r["date"]))]
        ref = f"{doc['doc_id']}#{i}"
        mine = [t for t in led if t["source"] == "nse" and t["source_ref"] == ref]
        others = [t for t in led if t not in mine]
        oq = sum(t["units"] for t in others)
        if abs(oq - r["units"]) < 1e-6:
            con.executemany("DELETE FROM trades WHERE id=?", [(t["id"],) for t in mine])
            if any(abs(t["price"] - r["price"]) > 0.005 * r["price"] for t in others):
                for t in others:
                    con.execute("UPDATE trades SET price=?, amount=?, source=CASE WHEN source LIKE '%+nse' THEN source ELSE source||'+nse' END WHERE id=?",
                                (r["price"], r["price"] * t["units"], t["id"]))
                stats["repriced"] += 1
            else:
                stats["matched"] += 1
        elif oq < r["units"]:
            missing = round(r["units"] - oq, 6)
            if mine:
                con.execute("UPDATE trades SET units=?, amount=? WHERE id=?", (missing, missing * r["price"], mine[0]["id"]))
            else:
                con.execute("INSERT INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox)"
                            " VALUES(?,?,?,?,?,?,?,?,?,?,?)", (r["date"], r["cls"], r["asset"], "Sell" if r["side"] == "sell" else "Buy",
                                                               missing, r["price"], missing * r["price"],
                                                               _platform(con, r["asset"], r, doc), "nse", ref, "document"))
            stats["added"] += 1
        else:
            con.executemany("DELETE FROM trades WHERE id=?", [(t["id"],) for t in mine])
            stats["review"] += 1
    return stats


def apply_all(con):
    """Re-apply every stored document, in authority order. Idempotent."""
    con.execute(SCHEMA)
    _migrate_tradebooks(con)
    out = {}
    docs = con.execute("SELECT * FROM trade_documents").fetchall()
    for doc in sorted(docs, key=lambda d: (ORDER[d["kind"]], d["date_from"], d["doc_id"])):
        rows = json.loads(doc["rows"])
        st = _apply_exchange(con, doc, rows) if doc["kind"] == "exchange" else _apply_exact(con, doc, rows)
        out[doc["doc_id"]] = st
    con.commit()
    return out


def _migrate_tradebooks(con):
    """Tradebooks stored by v1 (state 'tradebook:<file>') become documents."""
    from ..sources.tradebook import rows_to_doc
    for k, v in con.execute("SELECT k, v FROM state WHERE k LIKE 'tradebook:%'").fetchall():
        fname = k.split(":", 1)[1]
        save(con, fname, "tradebook", rows_to_doc(con, json.loads(v)))
        con.execute("DELETE FROM state WHERE k=?", (k,))
    con.commit()
