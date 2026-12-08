"""Documents (statements, CAS, tradebooks, passbooks, seed sheet): stored once with their parsed payload, then expanded
into facts. `expand_all` re-creates every document's facts during a rebuild, without the PDF or its password.

payload shapes (all JSON):
  bank_statement  {account, rows: [{date, desc, amount, direction, balance}]}             window = date_from..date_to
  card_statement  {account, rows: [{date, desc, amount, credit}], terms: {statement_date, due_date, min_due,
                   credit_limit}, total_due}
  bank_balance    {account, ts, balance}
  exchange / tradebook / cas_mf   {rows: [{asset, cls, date, side, units, price, amount?, trade_id?, platform?}],
                   assets: [...]}  (applied to trades by resolve: store/authority.py)
  cas_demat       {scope, as_of, rows: [{asset, isin, name, units, source, broker}]}
  epf_passbook    output of sources/epf_passbook.parse()
  nps_statement   {date, units: {scheme: units}, nav: {...}, value, contributed, pran?}
  ppf_statement   {date, value}
  rta_statement   {rows: [{date, asset, platform, direction, units, amount, nav}]}
  seed_sheet      {rows: [{row, date, asset_class, asset, type, units, price, amount}]}
"""
import datetime as dt
import json

from . import entities as E
from .entities import P

DOC_FACTS = ["txn_fact", "balance", "card_notice", "valuation", "epf_entry", "holding_snapshot", "evidence"]


def save(con, kind, doc_key, payload, date_from=None, date_to=None, account=None, platform=None, file_name=None,
         sha1=None, meta=None):
    """Store (or replace) a document and expand it into facts. Identical content under another key is stored once.
    Returns the document id."""
    meta = meta or {}
    body = json.dumps(payload, sort_keys=True, default=str)
    dup = con.execute("SELECT id FROM document WHERE kind=? AND payload=? AND doc_key<>?", (kind, body, doc_key)).fetchone()
    if dup:
        return dup[0]
    aid = E.account(con, account, "card" if kind == "card_statement" else "bank") if account else None
    con.execute("""INSERT INTO document(doc_key, kind, file_name, sha1, received, sender, subject, account_id, platform, date_from,
                   date_to, payload, added) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(doc_key) DO UPDATE SET kind=excluded.kind, payload=excluded.payload, date_from=excluded.date_from,
                   date_to=excluded.date_to, account_id=excluded.account_id, platform=excluded.platform""",
                (doc_key, kind, file_name or doc_key, sha1, meta.get("received"), meta.get("sender"), meta.get("subject"), aid,
                 platform, date_from, date_to, body, dt.datetime.now().isoformat(timespec="seconds")))
    did = con.execute("SELECT id FROM document WHERE doc_key=?", (doc_key,)).fetchone()[0]
    expand(con, did)
    return did


def forget(con, did):
    for t in DOC_FACTS:
        con.execute(f"DELETE FROM {t} WHERE document_id=?", (did,))


def expand(con, did):
    """Document payload -> fact rows (replacing the document's previous facts)."""
    d = con.execute("SELECT * FROM document WHERE id=?", (did,)).fetchone()
    forget(con, did)
    p = json.loads(d["payload"])
    k = d["kind"]
    if k == "bank_statement":
        aid = d["account_id"]
        from ..core import parsers
        for i, r in enumerate(p["rows"]):
            if P(r["amount"]) <= 0:
                continue
            con.execute("""INSERT INTO txn_fact(document_id, line, source, account_id, ts, direction, amount_p, merchant_raw, description,
                           ref, balance_after_p) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                        (did, i, "bank_statement", aid, f"{r['date']}T12:00:00", r["direction"], P(r["amount"]),
                         parsers.counterparty(r["desc"]) or r["desc"][:60], r["desc"][:300], parsers.txn_ref(r["desc"]), P(r["balance"])))
            # one closing anchor per day (the day's last line): statement lines carry no time of day, so intraday
            # anchors could not be ordered against the day's rows
            con.execute("INSERT OR REPLACE INTO balance(account_id, ts, balance_p, kind, document_id) VALUES(?,?,?,?,?)",
                        (aid, f"{r['date']}T23:59:59", P(r["balance"]), "statement", did))
    elif k == "card_statement":
        aid = d["account_id"]
        for i, r in enumerate(p.get("rows", [])):
            if P(r["amount"]) <= 0:
                continue
            con.execute("""INSERT INTO txn_fact(document_id, line, source, account_id, ts, direction, amount_p, merchant_raw, description)
                           VALUES(?,?,?,?,?,?,?,?,?)""",
                        (did, i, "card_statement", aid, f"{r['date']}T00:00:00", "credit" if r["credit"] else "debit", P(r["amount"]),
                         r.get("merchant") or r["desc"][:60], r["desc"][:300]))
        t = p.get("terms") or {}
        if p.get("total_due") is not None and (t.get("statement_date") or d["date_to"]):
            from .store import card_notice
            card_notice(con, aid, {**t, "amount": p["total_due"], "ts": t.get("statement_date") or d["date_to"]}, doc_id=did, notice="statement")
    elif k == "bank_balance":
        from .store import norm_ts
        con.execute("INSERT OR REPLACE INTO balance(account_id, ts, balance_p, kind, document_id) VALUES(?,?,?,?,?)",
                    (d["account_id"] or E.account(con, p["account"]), norm_ts(p["ts"]), P(p["balance"]), "statement", did))
    elif k == "epf_passbook":
        from .store import epf_instrument
        for r in p["rows"]:
            con.execute("""INSERT OR REPLACE INTO epf_entry(member, kind, date, due_month, wage_month, wages_p, ee_p, er_p, eps_p, para, document_id)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                        (r["member"], r["kind"], r["date"], r.get("due_month"), r.get("wage_month"), P(r.get("wages")), P(r["ee"]),
                         P(r["er"]), P(r["eps"]), r.get("para"), did))
        for b in p.get("balances", []):
            con.execute("""INSERT OR IGNORE INTO valuation(instrument_id, as_of, value_p, kind, document_id, detail) VALUES(?,?,?,?,?,?)""",
                        (epf_instrument(con), b["date"], P(b["balance"]), "passbook", did, json.dumps({"member": b["member"], "kind": b["kind"]})))
    elif k == "nps_statement":
        from .store import nps_instrument
        units = sum((p.get("units") or {}).values()) or None
        value = p.get("value")
        if value is None and p.get("nav"):
            value = sum(u * (p["nav"].get(s) or 0) for s, u in p["units"].items())
        con.execute("""INSERT OR IGNORE INTO valuation(instrument_id, as_of, units, value_p, contributed_p, kind, document_id, detail)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (nps_instrument(con, p.get("pran")), p["date"], units, P(value), P(p.get("contributed")), "statement", did,
                     json.dumps({"units": p.get("units"), "nav": p.get("nav")}, sort_keys=True)))
    elif k == "ppf_statement":
        r = con.execute("SELECT id FROM instrument WHERE asset_class='PPF' ORDER BY id LIMIT 1").fetchone()
        iid = r[0] if r else E.instrument(con, "Public Provident Fund", "PPF", "ppf", "")
        con.execute("INSERT OR IGNORE INTO valuation(instrument_id, as_of, value_p, kind, document_id) VALUES(?,?,?,?,?)",
                    (iid, p["date"], P(p["value"]), "statement", did))
    elif k == "rta_statement":
        for r in p["rows"]:
            con.execute("""INSERT INTO evidence(kind, date, asset_class, instrument_hint, platform, direction, units, amount_p, nav, document_id)
                           VALUES('mf',?,?,?,?,?,?,?,?,?)""",
                        (r["date"], "Mutual Funds", r["asset"], r.get("platform"), r["direction"], r["units"], P(r.get("amount")), r.get("nav"), did))
    elif k == "cas_demat":
        from ..core.parsers import broker_name
        named = {r.get("broker") or broker_name(r.get("source") or "") for r in p["rows"]} - {None}
        only = next(iter(named)) if len(named) == 1 else None    # a statement naming one participant: rows that lost
        for r in p["rows"]:                                       # the name (older imports) belong to it
            iid = None
            if r.get("asset"):
                iid = E.find_instrument(con, r["asset"], r.get("isin"))
            broker = r.get("broker") or broker_name(r.get("source") or "") or only     # older rows kept the DP name in `source`
            if p.get("investor"):                                 # another person's statement: their accounts
                from ..core import investors
                broker = investors.tag(broker, p["investor"])
            aid = E.platform_account(con, broker, "Stocks") if broker else None
            con.execute("""INSERT INTO holding_snapshot(document_id, account_id, instrument_id, instrument_hint, isin, as_of, units, scope)
                           VALUES(?,?,?,?,?,?,?,?)""",
                        (did, aid, iid, r.get("asset") or r.get("name"), r.get("isin"), p["as_of"], r["units"], p.get("scope", "depository")))
    # exchange, tradebook, cas_mf, seed_sheet: applied to the trade ledger by resolve (store/authority.py, store/invest.py)
    return did


def expand_all(con):
    for (did,) in con.execute("SELECT id FROM document ORDER BY id").fetchall():
        expand(con, did)


def manual_balance(con, account, amount, as_of=None, note="manual"):
    """scripts/set-balance.sh: a balance only the user knows."""
    aid = E.account(con, account)
    from .store import norm_ts
    ts = norm_ts(as_of or dt.datetime.now().isoformat(timespec="seconds"))
    cur = con.execute("INSERT INTO manual_entry(kind, account_id, as_of, amount_p, note, added) VALUES('balance',?,?,?,?,?)",
                      (aid, ts, P(amount), note, dt.datetime.now().isoformat(timespec="seconds")))
    apply_manual(con)
    return cur.lastrowid


def apply_manual(con):
    con.execute("DELETE FROM balance WHERE manual_entry_id IS NOT NULL")
    for m in con.execute("SELECT * FROM manual_entry WHERE kind='balance'").fetchall():
        con.execute("INSERT OR REPLACE INTO balance(account_id, ts, balance_p, kind, manual_entry_id) VALUES(?,?,?,?,?)",
                    (m["account_id"], m["as_of"], m["amount_p"], "manual", m["id"]))
