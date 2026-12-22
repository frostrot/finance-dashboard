"""Trade ledger, recomputed from facts every resolve (precedence: docs/ARCHITECTURE.md). Every trade comes from a
message, a document or a bank transaction; there is no hand-kept trade log.

  1. trade alerts                          (broker / crypto mails with a price, NPS contributions)
  2. evidence                              (CDSL demat movements, MF allotments, RTA statements): match, correct, add
  3. authoritative documents               (exchange alerts, tradebooks, MF registrar CAS, crypto ledgers, stock-plan
                                            pages, order histories: store/authority.py)
  4. depository holdings                   (every security corrected to the latest CDSL/NSDL statement)
  -- cash classification runs here (cash.classify needs these trades) --
  5. SIP inference from bank debits, 6. EPF, 7. confirmed balances (config, and balances statements state),
  8. bank-only investments (config), 9. PPF deposits from bank debits
  10. platform from evidence: the trade's document, then the depository statement; otherwise unknown (never config)

Every trade carries trade_source rows (which document line / message / evidence / txn made or changed it)."""
import datetime as dt
import itertools
import json
import math
import re

from . import entities as E
from . import ids
from .entities import P
from .market import SymbolMap, _norm_name, price_on, resolve_mf, split_events
from .store import CORPORATE

D = dt.date.fromisoformat


def _source(con, raw_message_id=None, document_id=None, manual_entry_id=None, txn_id=None, line=None, rule=None):
    txn_uid = con.execute("SELECT uid FROM txn WHERE id=?", (txn_id,)).fetchone()[0] if txn_id is not None else None
    if raw_message_id is None and document_id is None and manual_entry_id is None and txn_uid is None and rule is None:
        rule = "derived"
    return ids.source(con, raw_message_id, document_id, line, manual_entry_id, txn_uid, rule)


# a trade query restricted to one investor's accounts (core/investors.py); bind investors.key(inv)
INV = "COALESCE((SELECT x.investor FROM account x WHERE x.id = account_id), '') = ?"
# ... or a trade nobody has claimed yet (no account, e.g. an order mail that names no broker): another investor's evidence that matches it
# one-to-one makes it theirs instead of adding a duplicate (claim()). For the user ('') this is the same as INV.
CLAIM = f"(account_id IS NULL OR {INV})"
# note prefix of a trade bought from the issuer: a broker's tradebook lists exchange orders only, so it never removes one
PRIMARY = "primary market: "


def claim(con, trade_ids, platform):
    """Unassigned trades matched by another investor's evidence or statement move to that investor's account."""
    from ..core import investors
    if not investors.split(platform)[1]:
        return
    aid = E.platform_account(con, platform, None)
    for t in trade_ids:
        con.execute("UPDATE trade SET account_id=? WHERE id=? AND account_id IS NULL", (aid, t))


def ev_investor(ev):
    """Whose evidence: the investor tagged on its platform when it came from their mailbox, else the user (None)."""
    from ..core import investors
    return investors.split(ev["platform"] if "platform" in ev.keys() else None)[1]


# names parsers give as `platform` that are registrars or message channels, not where a holding is kept
NOT_A_PLATFORM = re.compile(r"^(kfintech|kfin|cams|rta|amc sms|camsonline)\b", re.I)


def add(con, iid, date, typ, units, price, amount_p, origin, platform=None, estimated=0, note=None, role="created", **source):
    """New trade. uid = hash(origin, creating source key, instrument key, type): corrections by later documents
    (units, price, date) keep it."""
    cls, ikey = con.execute("SELECT asset_class, key FROM instrument WHERE id=?", (iid,)).fetchone()
    if platform and NOT_A_PLATFORM.search(platform):
        from ..core import investors
        inv = investors.split(platform)[1]
        platform = investors.tag(None, inv) if inv else None    # another person's holding stays theirs
    aid = E.platform_account(con, platform, cls) if platform else None
    sid, skey = _source(con, **source)
    u = ids.uid("trade", origin, skey, ikey, typ)
    tid = ids.as_int(u)
    con.execute("""INSERT INTO trade(id, uid, account_id, instrument_id, date, type, units, price, amount_p, origin, estimated, note)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (tid, u, aid, iid, date, typ, units, price, int(round(amount_p or 0)), origin, estimated, note))
    con.execute("INSERT OR IGNORE INTO trade_source(trade_id, source_id, role) VALUES(?,?,?)", (tid, sid, role))
    return tid


def tsrc(con, tid, role, **source):
    sid, _ = _source(con, **source)
    con.execute("INSERT OR IGNORE INTO trade_source(trade_id, source_id, role) VALUES(?,?,?)", (tid, sid, role))


def ev_src(ev):
    return {"raw_message_id": ev["raw_message_id"], "document_id": ev["document_id"]}


def held(con, iid, date=None, investor=None, scoped=False):
    """Units of an instrument held (by everyone, or with scoped=True by one investor: None = the user)."""
    q = "SELECT COALESCE(SUM(CASE WHEN type='Sell' THEN -units WHEN type='Interest' THEN 0 ELSE units END),0) FROM trade WHERE instrument_id=?"
    args = [iid]
    if date:
        q += " AND date<=?"
        args.append(date)
    if scoped:
        q += f" AND {INV}"
        args.append(investor or "")
    return con.execute(q, args).fetchone()[0]


# depository snapshot rows with the investor of the statement they came from ('' = the user)
SNAP_INV = "COALESCE((SELECT json_extract(d.payload, '$.investor') FROM document d WHERE d.id = holding_snapshot.document_id), '')"


# ---------------------------------------------------------------- 1. trade alerts
def name_instrument(con, hint, cls, box):
    """A company or series name as written in a message -> instrument id (alias, any case; then the exchange's company
    list for shares). None when nothing matches. `box` caches the SymbolMap across calls."""
    iid = E.find_instrument(con, hint) or (con.execute("SELECT instrument_id FROM instrument_alias WHERE alias=? COLLATE NOCASE",
                                                       (hint.strip(),)).fetchone() or [None])[0]
    if iid or cls != "Stocks":
        return iid
    if not box:
        box.append(SymbolMap(con))
    sym = box[0].resolve(None, hint)
    if sym:
        # a share held since before it listed is already known under its ISIN (or symbol), not under the new symbol
        isin = next((i for i, x in box[0].by_isin.items() if x == sym), None)
        known = E.find_instrument(con, sym, isin) or (con.execute(
            "SELECT id FROM instrument WHERE symbol IN (?, ?) ORDER BY id LIMIT 1", (sym, f"{sym}.NS")).fetchone() or [None])[0]
        return known or E.instrument(con, sym, "Stocks")
    # not (or not yet) listed: the company name as a depository statement wrote it
    want = _norm_name(hint)
    for name, asset in con.execute("""SELECT DISTINCT json_extract(j.value, '$.name'), json_extract(j.value, '$.asset') FROM document d,
                                      json_each(d.payload, '$.rows') j WHERE d.kind='cas_demat' AND json_extract(j.value, '$.name') IS NOT NULL"""):
        got = _norm_name(name)
        if want and len(want & got) / len(want | got) >= 0.6:
            return E.find_instrument(con, asset)
    return None


def _step(x):
    """One unit in the last decimal place a figure is written to: 26.57 -> 0.01, 0.00051283 -> 0.00000001."""
    t = f"{x:.10f}".rstrip("0")
    return 10 ** -(len(t.split(".")[1]) if "." in t else 0) if t.split(".")[-1] else 1


def same_units(a, b):
    """Two reports of one trade: the same figure, rounded or cut to the coarser report's precision. Two fills of one
    order (16.03 and 15.97) or a small deposit next to an order are different figures, however close."""
    if a is None or b is None:
        return False
    return abs(a - b) <= max(_step(a), _step(b)) + 1e-9


def alert_trades(con):
    n = 0
    box = []
    for ev in con.execute("SELECT * FROM evidence WHERE kind IN ('trade','nps') ORDER BY date, id").fetchall():
        if ev["kind"] == "trade" and ev["direction"] in CORPORATE:      # sized and applied by the depository step
            iid = name_instrument(con, ev["instrument_hint"], ev["asset_class"], box)
            con.execute("UPDATE evidence SET status=?, note=?, instrument_id=? WHERE id=?",
                        ("announced" if iid else "unresolved", None if iid else "company name matches no listed security", iid, ev["id"]))
            continue
        hint = ev["instrument_hint"]
        iid = (name_instrument(con, hint, ev["asset_class"], box) if " " in hint.strip() else None) or E.instrument(con, hint, ev["asset_class"])
        units, price, amount_p = ev["units"], ev["nav"], ev["amount_p"]
        inv = ev_investor(ev)
        if ev["kind"] == "trade":
            if price is None and not amount_p:
                price = price_on(con, iid, ev["date"])
                amount_p = P(price * units) if price else 0
            dup = next((r for r in con.execute(f"""SELECT id, units FROM trade WHERE instrument_id=? AND type=?
                                  AND ABS(julianday(date)-julianday(?))<=4 AND id NOT IN (SELECT ts.trade_id FROM trade_source ts
                                  JOIN source so ON so.id=ts.source_id WHERE so.raw_message_id = ?) AND {CLAIM}""",
                                  (iid, ev["direction"], ev["date"], ev["raw_message_id"], inv or "")) if same_units(r[1], units)), None)
        else:
            dup = con.execute("""SELECT t.id FROM trade t JOIN trade_source s ON s.trade_id=t.id JOIN source so ON so.id=s.source_id
                                 WHERE so.raw_message_id=? AND t.instrument_id=?
                                 AND t.units=? AND t.amount_p=?""", (ev["raw_message_id"], iid, units, amount_p)).fetchone()
        if dup:
            tsrc(con, dup[0], "matched", **ev_src(ev))
            claim(con, [dup[0]], ev["platform"])
            con.execute("UPDATE evidence SET status='duplicate', instrument_id=? WHERE id=?", (iid, ev["id"]))
            continue
        add(con, iid, ev["date"], ev["direction"], units, price, amount_p or 0, "alert", ev["platform"], **ev_src(ev),
            note=PRIMARY + "bought from the issuer (IPO allotment, bond subscription), not on an exchange" if ev["plan"] == "primary" else None)
        con.execute("UPDATE evidence SET status='added', instrument_id=? WHERE id=?", (iid, ev["id"]))
        n += 1
    return n


# ---------------------------------------------------------------- 2. evidence (demat movements, MF allotments)
def evidence(con):
    stats = {}
    con.execute("UPDATE evidence SET status=NULL, note=NULL WHERE kind IN ('demat','mf')")
    pending = [dict(r) for r in con.execute("SELECT * FROM evidence WHERE kind IN ('demat','mf') ORDER BY date, id")]
    used = set()

    def mark(ev, status, ids=(), note=None, iid=None, role="matched"):
        con.execute("UPDATE evidence SET status=?, note=?, instrument_id=COALESCE(?, instrument_id) WHERE id=?", (status, note, iid, ev["id"]))
        for t in ids:
            tsrc(con, t, role, **ev_src(ev))
        claim(con, ids, ev.get("platform"))
        used.update(ids)
        stats[status] = stats.get(status, 0) + 1

    def add_ev(ev, iid, typ, units, price, amount, note):
        tid = add(con, iid, ev["date"], typ, units, price, P(amount), "evidence", ev.get("platform"), **ev_src(ev))
        used.add(tid)
        con.execute("UPDATE evidence SET status='added', note=?, instrument_id=? WHERE id=?", (note, iid, ev["id"]))
        stats["added"] = stats.get("added", 0) + 1

    demat = [e for e in pending if e["kind"] == "demat"]
    used_rows = set()                                          # trade-document rows already matched to a demat move
    smap = SymbolMap(con) if demat else None
    for ev in demat:
        name = smap.resolve(ev["isin"], ev["instrument_hint"])
        ev["iid"] = None
        if name:
            ev["iid"] = E.find_instrument(con, name) or E.instrument(con, name, "Stocks", isin=ev["isin"])
    for a in demat:                                            # moves between own demat accounts
        if a.get("_done") or not a["iid"]:
            continue
        for b in demat:
            if b is a or b.get("_done") or b["iid"] != a["iid"] or b["demat"] == a["demat"] or ev_investor(a) != ev_investor(b):
                continue
            if a["direction"] != b["direction"] and abs(a["units"] - b["units"]) < 1e-6 and abs((D(a["date"]) - D(b["date"])).days) <= 7:
                for x in (a, b):
                    mark(x, "transfer", note="moved between own demat accounts", iid=x["iid"])
                a["_done"] = b["_done"] = True
                break
    by_day = {}
    for ev in demat:
        if not ev.get("_done") and ev["iid"]:
            by_day.setdefault((ev["iid"], ev["date"], ev["demat"] or "", ev_investor(ev) or ""), []).append(ev)
    for (iid, date, _, inv), evs in sorted(by_day.items(), key=lambda x: (x[0][1], x[0][0], x[0][2], x[0][3])):
        isins = {e["isin"] for e in evs}
        net = sum(e["units"] if e["direction"] == "credit" else -e["units"] for e in evs)
        lo, hi = (D(date) - dt.timedelta(days=10)).isoformat(), (D(date) + dt.timedelta(days=10)).isoformat()
        ca = [r[0] for r in con.execute(f"SELECT id FROM trade WHERE instrument_id=? AND type IN ('Split','Bonus') AND date BETWEEN ? AND ? AND {INV}",
                                        (iid, lo, hi, inv))]
        near_split = any(abs((s - D(date)).days) <= 10 for s in split_events(con, iid))
        w0, w1 = (D(date) - dt.timedelta(days=6)).isoformat(), (D(date) + dt.timedelta(days=2)).isoformat()
        has_trades = con.execute(f"SELECT 1 FROM trade WHERE instrument_id=? AND type IN ('Buy','SIP','Sell') AND date BETWEEN ? AND ? AND {INV}",
                                 (iid, w0, w1, inv)).fetchone() or _doc_trades_between(con, iid, w0, w1)
        if len(isins) > 1 or ca or (near_split and not has_trades and all(e["direction"] == "credit" for e in evs)):
            if ca:
                for e in evs:
                    mark(e, "corporate", ca, "split/bonus already in ledger", iid)
            elif net > 0:
                typ = "Bonus" if len(isins) == 1 else "Split"
                tid = add(con, iid, date, typ, net, 0, 0, "evidence", evs[0]["platform"] if inv else None, **ev_src(evs[0]))
                for e in evs:
                    mark(e, "corporate", [tid], f"recorded {typ.lower()} of {net:g} at nil cost", iid)
            else:
                for e in evs:
                    mark(e, "corporate", note="ISIN change, no net units", iid=iid)
            continue
        if abs(net) < 1e-6 and {e["direction"] for e in evs} == {"credit", "debit"}:
            for e in evs:                      # out and back in on one day (a re-credit, lock-in release): no holding change
                mark(e, "transfer", note="debited and credited back the same day in one demat: no change in holding", iid=iid)
            continue
        for ev in evs:
            typ = "Buy" if ev["direction"] == "credit" else "Sell"
            cands = [dict(r) for r in con.execute(
                f"SELECT * FROM trade WHERE instrument_id=? AND date BETWEEN ? AND ? AND type IN ('Buy','Sell','SIP') AND {CLAIM} ORDER BY date DESC, id",
                (iid, w0, w1, inv)) if r["id"] not in used]
            same = [t for t in cands if (t["type"] == "Sell") == (typ == "Sell")]
            opp = [t for t in cands if (t["type"] == "Sell") != (typ == "Sell")]
            if same and opp:
                n = sum(t["units"] for t in same) - sum(t["units"] for t in opp)
                if abs(n - ev["units"]) < 1e-6:
                    mark(ev, "matched", [t["id"] for t in same + opp], "net of intraday trades", iid)
                else:
                    mark(ev, "review", note=f"intraday window: ledger net {n:g} vs demat {ev['units']:g}", iid=iid)
                continue
            if same:
                got, ids = 0.0, []
                for t in same:
                    got += t["units"]
                    ids.append(t["id"])
                    if got >= ev["units"] - 1e-6:
                        break
                if abs(got - ev["units"]) < 1e-6:
                    mark(ev, "matched", ids, iid=iid)
                elif len(same) == 1:
                    t = same[0]
                    px = t["price"] or (t["amount_p"] / 100 / t["units"] if t["units"] else 0)
                    con.execute("UPDATE trade SET units=?, amount_p=? WHERE id=?", (ev["units"], P(ev["units"] * px), t["id"]))
                    mark(ev, "adjusted", [t["id"]], f"units {t['units']:g} -> {ev['units']:g} (depository)", iid, role="corrected")
                else:
                    mark(ev, "review", note=f"ledger {got:g} vs demat {ev['units']:g} across {len(same)} trades", iid=iid)
                continue
            # a broker tradebook or exchange alert may state the trade although resolve applies it after this step (and
            # a settlement debit can fall the day after the document's last date): match against its rows, never add twice
            rows = [r for r in _doc_rows(con, iid, w0, w1) if _row_key(r) not in used_rows
                    and (r.get("side") == "sell") == (typ == "Sell")]
            if rows:
                got, keys = 0.0, []
                for r in sorted(rows, key=lambda r: r.get("date") or "", reverse=True):
                    got += r.get("units") or 0
                    keys.append(_row_key(r))
                    if got >= ev["units"] - 1e-6:
                        break
                if abs(got - ev["units"]) < 1e-6:
                    used_rows.update(keys)
                    mark(ev, "matched", note=f"stated by a trade document ({len(keys)} row(s))", iid=iid)
                else:
                    mark(ev, "review", note=f"trade documents {got:g} vs demat {ev['units']:g}", iid=iid)
                continue
            px = price_on(con, iid, date)
            if px is None:
                mark(ev, "review", note="no ledger trade and no market price to add one", iid=iid)
                continue
            add_ev(ev, iid, typ, ev["units"], px, ev["units"] * px, f"priced at close {px:,.2f}")
    for ev in demat:
        if not ev["iid"]:
            mark(ev, "unresolved", note=f"no NSE symbol for {ev['isin']}")
    _window_pass(con)

    seen_mf = []
    for ev in [e for e in pending if e["kind"] == "mf"]:
        iid = resolve_mf(con, ev["instrument_hint"], plan=ev["plan"])
        amount = ev["amount_p"] / 100 if ev["amount_p"] else None
        # one-to-one: an allotment seen in one message absorbs at most one line from each other message, so a mail
        # listing two identical orders against one SMS keeps the second order
        rm = ev["raw_message_id"] or ("row", ev["id"])      # rows not from a message each count as their own source
        inv = ev_investor(ev) or ""
        twin = next((x for x in seen_mf if x[0] == iid and x[6] == inv and rm != x[4] and rm not in x[5] and abs((D(x[1]) - D(ev["date"])).days) <= 5 and
                     ((ev["units"] and x[2] and abs(x[2] - ev["units"]) <= 0.005 * ev["units"]) or
                      (amount and x[3] and abs(x[3] - amount) <= 1))), None)
        if twin:
            twin[5].add(rm)
            mark(ev, "duplicate", note="same allotment already seen in another message", iid=iid)
            continue
        seen_mf.append((iid, ev["date"], ev["units"], amount, rm, set(), inv))
        typ = "Sell" if ev["direction"] == "Sell" else "Buy"
        units, nav = ev["units"], ev["nav"]
        if not units and amount:
            nav = nav or price_on(con, iid, ev["date"])
            units = round(amount / nav, 3) if nav else None
        if not units:
            mark(ev, "review", note="no units and no NAV to derive them", iid=iid)
            continue
        w0, w1 = (D(ev["date"]) - dt.timedelta(days=5)).isoformat(), (D(ev["date"]) + dt.timedelta(days=5)).isoformat()
        cands = [dict(r) for r in con.execute(
            f"SELECT * FROM trade WHERE instrument_id=? AND date BETWEEN ? AND ? AND type IN (?, 'SIP', 'Buy') AND {CLAIM} "
            "ORDER BY ABS(julianday(date)-julianday(?)), id",
            (iid, w0, w1, typ, inv, ev["date"])) if r["id"] not in used and ((r["type"] == "Sell") == (typ == "Sell"))]
        hit = next((t for t in cands if abs(t["units"] - units) <= max(0.002, 0.005 * units)), None) or \
            next((t for t in cands if amount and abs(t["amount_p"] / 100 - amount) <= max(2, 0.01 * amount)), None)
        if hit:
            if abs(hit["units"] - units) > max(0.002, 0.005 * units) and ev["units"]:
                con.execute("UPDATE trade SET units=?, price=? WHERE id=?", (units, hit["amount_p"] / 100 / units, hit["id"]))
                mark(ev, "adjusted", [hit["id"]], f"units {hit['units']:g} -> {units:g} ({ev['platform']})", iid, role="corrected")
            else:
                mark(ev, "matched", [hit["id"]], iid=iid)
            continue
        add_ev(ev, iid, "SIP" if ev["direction"] == "SIP" else typ, units, nav or (amount / units), amount or units * (nav or 0), "no ledger trade")
    return stats


def _window_pass(con):
    """Short-term trades make per-day windows disagree although the books are right: re-check 'review' demat items as
    clusters; if demat net == ledger net over the cluster's span, it is consistent."""
    rows = [dict(r) for r in con.execute("SELECT * FROM evidence WHERE kind='demat' AND status='review' ORDER BY instrument_id, date, id")]
    clusters, cur = [], []
    for r in rows:
        if cur and (r["instrument_id"] != cur[-1]["instrument_id"] or ev_investor(r) != ev_investor(cur[-1])
                    or (D(r["date"]) - D(cur[-1]["date"])).days > 10):
            clusters.append(cur)
            cur = []
        cur.append(r)
    if cur:
        clusters.append(cur)
    for cl in clusters:
        ev_net = sum(r["units"] if r["direction"] == "credit" else -r["units"] for r in cl)
        lo, hi = (D(cl[0]["date"]) - dt.timedelta(days=6)).isoformat(), (D(cl[-1]["date"]) + dt.timedelta(days=2)).isoformat()
        led = con.execute(f"""SELECT COALESCE(SUM(CASE WHEN type='Sell' THEN -units ELSE units END),0) FROM trade
                              WHERE instrument_id=? AND date BETWEEN ? AND ? AND type IN ('Buy','Sell','SIP') AND {INV}""",
                          (cl[0]["instrument_id"], lo, hi, ev_investor(cl[0]) or "")).fetchone()[0]
        if abs(led - ev_net) < 1e-6:
            for r in cl:
                con.execute("UPDATE evidence SET status='matched', note=? WHERE id=?", (f"consistent over {lo}..{hi}", r["id"]))


# ---------------------------------------------------------------- 4. depository holdings
def snapshot_instruments(con):
    """Statement holdings whose instrument was first seen after the statement was stored get their id now. An ISIN a
    statement prints beside a holding it names identifies that instrument for every other statement too (one security,
    one ISIN), however differently another statement words its name."""
    seen = {}
    for isin, iid in con.execute("""SELECT DISTINCT isin, instrument_id FROM holding_snapshot
                                    WHERE isin IS NOT NULL AND isin <> '' AND instrument_id IS NOT NULL"""):
        seen.setdefault(isin, set()).add(iid)
    for isin, iids in seen.items():
        if len(iids) == 1 and E.find_instrument(con, None, isin) is None:
            con.execute("INSERT OR IGNORE INTO instrument_alias(alias, instrument_id, kind) VALUES (?, ?, 'isin')",
                        (isin, next(iter(iids))))
    for h in con.execute("SELECT id, instrument_hint, isin FROM holding_snapshot WHERE instrument_id IS NULL").fetchall():
        iid = E.find_instrument(con, h["instrument_hint"], h["isin"])
        if iid:
            con.execute("UPDATE holding_snapshot SET instrument_id=? WHERE id=?", (iid, h["id"]))


def depository(con):
    """The depository statement is complete for its PAN: a stock whose ledger units differ at the statement date is
    corrected with one labelled adjustment at the statement-date close (exit/entry date unknown). Each person's latest
    statement is complete only for that person's holdings (core/investors.py)."""
    snapshot_instruments(con)
    claim_by_statement(con)
    n = 0
    for (inv,) in con.execute(f"SELECT DISTINCT {SNAP_INV} FROM holding_snapshot WHERE scope='depository'").fetchall():
        n += _depository_for(con, inv)
    return n


def claim_by_statement(con):
    """Unassigned trades (e.g. order mails that name no platform) in an instrument that the user's own statements
    never list belong to the one other person whose statement does list it, when they fit inside that statement: their
    units, together with what that person already holds, are at most the holding it shows on the first date after them."""
    from ..core import investors
    mine = {r[0] for r in con.execute(f"SELECT DISTINCT instrument_id FROM holding_snapshot WHERE instrument_id IS NOT NULL AND {SNAP_INV} = ''")}
    theirs = {}
    for iid, inv in con.execute(f"SELECT DISTINCT instrument_id, {SNAP_INV} FROM holding_snapshot WHERE instrument_id IS NOT NULL AND {SNAP_INV} != ''"):
        theirs.setdefault(iid, set()).add(inv)
    n = 0
    for iid, invs in theirs.items():
        if iid in mine or len(invs) != 1:
            continue
        inv = next(iter(invs))
        free = con.execute("SELECT id, date FROM trade WHERE instrument_id=? AND account_id IS NULL ORDER BY date", (iid,)).fetchall()
        if not free:
            continue
        last = free[-1]["date"]
        snap = con.execute("""SELECT as_of, SUM(units), MAX(account_id) FROM v_holding_statement WHERE instrument_id=? AND investor = ?
                               AND as_of >= ? GROUP BY as_of ORDER BY as_of LIMIT 1""", (iid, inv, last)).fetchone()
        if not snap:
            continue
        total = held(con, iid, snap[0], inv, scoped=True) + sum(
            (-1 if t["type"] == "Sell" else 1) * t["units"] for t in con.execute(
                "SELECT type, units FROM trade WHERE instrument_id=? AND account_id IS NULL AND date<=?", (iid, snap[0])))
        if total > snap[1] + 1e-3:
            continue
        aid = snap[2] or E.platform_account(con, investors.tag(None, inv), None)
        for t in free:
            con.execute("UPDATE trade SET account_id=? WHERE id=?", (aid, t["id"]))
            n += 1
    return n


def _depository_for(con, inv):
    from ..core import investors
    latest = con.execute(f"SELECT MAX(as_of) FROM holding_snapshot WHERE scope='depository' AND {SNAP_INV} = ?", (inv,)).fetchone()[0]
    if not latest:
        return 0
    # an earlier statement still proves a bonus, split or demerger credit that the latest one no longer shows (the shares
    # may have been sold since): explain each earlier statement's surplus with corporate actions only, never with an
    # unexplained adjustment (those follow the latest statement alone, below)
    n_earlier = 0
    for d, iid, units_d, acct, doc_d in con.execute(
            """SELECT as_of, instrument_id, SUM(units), MAX(account_id), MAX(document_id) FROM v_holding_statement
               WHERE scope='depository' AND investor = ? AND as_of < ? GROUP BY as_of, instrument_id ORDER BY as_of""",
            (inv, latest)).fetchall():
        if units_d > held(con, iid, d, inv or None, scoped=True) + 1e-6:
            n_earlier += corporate_actions(con, iid, d, units_d, inv, doc_d, acct)
    snap = {}
    brokers = {}
    stated_by = {}                     # the statement whose figure an adjustment applies (its source)
    for r in con.execute("""SELECT instrument_id, account_id, units, document_id FROM v_holding_statement WHERE scope='depository'
                             AND as_of=? AND investor = ? ORDER BY document_id""", (latest, inv)):
        snap[r[0]] = snap.get(r[0], 0) + r[2]
        stated_by[r[0]] = r[3]
        if r[1]:
            brokers[r[0]] = r[1]
    ever_broker = {r[0] for r in con.execute(f"""SELECT DISTINCT instrument_id FROM holding_snapshot WHERE account_id IS NOT NULL
                                                 AND instrument_id IS NOT NULL AND {SNAP_INV} = ?""", (inv,))}
    # statement rows we could not match to an instrument: a holding missing from `snap` may be one of them
    unresolved = {r[0] or "" for r in con.execute(f"""SELECT isin FROM holding_snapshot WHERE scope='depository' AND as_of=?
                                                      AND instrument_id IS NULL AND {SNAP_INV} = ?""", (latest, inv))}
    n = n_earlier
    # every security the depository holds is complete in its statement: listed shares, and whatever else this person's
    # statements have ever listed (bonds such as SGBs, unlisted shares, ETFs); funds follow the rule below
    stocks = [r[0] for r in con.execute(f"""SELECT id FROM instrument WHERE asset_class='Stocks' UNION
                                            SELECT DISTINCT h.instrument_id FROM holding_snapshot h JOIN instrument i ON i.id=h.instrument_id
                                            WHERE h.scope='depository' AND i.asset_class <> 'Mutual Funds' AND {SNAP_INV.replace('holding_snapshot.', 'h.')} = ?""",
                                         (inv,))]
    # funds held in demat: the registrar CAS has the final word on them, so the depository completes them only for a
    # person who has no registrar statement at all
    if not con.execute("SELECT 1 FROM document WHERE kind='cas_mf' AND COALESCE(json_extract(payload, '$.investor'), '') = ?",
                       (inv,)).fetchone():
        stocks += [r[0] for r in con.execute(f"""SELECT DISTINCT instrument_id FROM holding_snapshot WHERE scope='depository'
                                                    AND instrument_id IS NOT NULL AND {SNAP_INV} = ?""", (inv,)) if r[0] not in stocks]
    doc = con.execute(f"SELECT document_id FROM holding_snapshot WHERE scope='depository' AND as_of=? AND {SNAP_INV} = ? LIMIT 1",
                      (latest, inv)).fetchone()[0]
    for iid in stocks:
        units = held(con, iid, latest, inv or None, scoped=True)
        if iid in snap and snap[iid] > units + 1e-6:
            n += corporate_actions(con, iid, latest, snap[iid], inv, doc, brokers.get(iid))
            units = held(con, iid, latest, inv or None, scoped=True)
        if iid in snap:
            target = snap[iid]
        elif units > 1e-6 and (iid in ever_broker or not con.execute(f"SELECT 1 FROM trade WHERE instrument_id=? AND date>? AND {INV}",
                                                                      (iid, latest, inv)).fetchone()):
            if unresolved and _maybe_listed(con, iid, unresolved):
                continue                       # the statement may list it under a name we could not match: unknown
            target = 0.0
        else:
            continue
        diff = units - target
        if abs(diff) < 1e-6:
            continue
        if diff < 0:                           # shares the ledger cannot explain: bought where no trade record reached us?
            added = platform_purchases(con, iid, latest, inv, -diff, brokers.get(iid))
            n += added
            if added:
                continue
        px = price_on(con, iid, latest) or 0
        tid = add(con, iid, latest, "Sell" if diff > 0 else "Buy", abs(diff), px, P(abs(diff) * px), "cas_adjust",
                  investors.tag(None, inv) if inv else None,
                  note=f"depository {target:g} vs ledger {units:g} on {latest}; exit/entry date unknown",
                  document_id=stated_by.get(iid, doc))
        broker = brokers.get(iid) or con.execute(       # gone since: the broker that last held it
            f"""SELECT account_id FROM holding_snapshot WHERE scope='depository' AND instrument_id=? AND account_id IS NOT NULL
                AND {SNAP_INV} = ? ORDER BY as_of DESC LIMIT 1""", (iid, inv)).fetchone()
        if broker:
            con.execute("UPDATE trade SET account_id=? WHERE id=?", (broker if isinstance(broker, int) else broker[0], tid))
        n += 1
    return n


def _purchases(con, inv):
    """Purchases that a platform's statement records without share counts (private equity: the company and the amount
    paid), for one person: [{doc, platform, date, security, amount}]."""
    from ..core import investors
    out = []
    for did, plat, payload in con.execute("""SELECT id, platform, payload FROM document WHERE kind='tradebook'
                                              AND json_extract(payload, '$.purchases') IS NOT NULL ORDER BY id"""):
        p = json.loads(payload)
        if (p.get("investor") or "") != (inv or ""):
            continue
        out += [{**x, "doc": did, "platform": plat} for x in p["purchases"] if x.get("amount")]
    return out


def names_instrument(con, iid, security):
    """Does a platform's name for a company ('Example Stays (Brand Rooms)') name this instrument? Its exchange symbol
    found by company name in the exchange's equity list, or the instrument's name as a whole word of it."""
    from .market import SymbolMap
    inst = con.execute("SELECT name, symbol FROM instrument WHERE id=?", (iid,)).fetchone()
    own = {inst["name"].upper(), (inst["symbol"] or "").upper().removesuffix(".NS")} | \
          {r[0].upper() for r in con.execute("SELECT alias FROM instrument_alias WHERE instrument_id=?", (iid,))}
    own.discard("")
    parts = [security] + [x.strip() for x in re.split(r"[()]", security) if x.strip()]
    smap = SymbolMap(con)
    if any((smap.resolve(None, x) or "").upper() in own for x in parts):
        return True
    return any(len(n) >= 3 and re.search(rf"(?<![A-Z0-9]){re.escape(n)}(?![A-Z0-9])", security.upper()) for n in own)


def platform_purchases(con, iid, as_of, inv, units, account_id):
    """The depository holds `units` of a share that no trade explains, and a platform's statement records buying that
    company (amounts and dates, no share counts, e.g. private equity bought before an IPO): those purchases are the
    trades, at their real dates and amounts, and the depository statement supplies the share count, split over them in
    proportion to the amount paid. Returns the number of trades added (0: no such purchase, an adjustment follows)."""
    from ..core import investors
    buys = [x for x in _purchases(con, inv) if x["date"] <= as_of and names_instrument(con, iid, x["security"])]
    total = sum(x["amount"] for x in buys)
    if not buys or total <= 0:
        return 0
    n = 0
    # a bonus allotted after the purchase (a corporate-action message and the demat credit of the new shares) is part of
    # what the depository holds: those shares come at nil cost, the rest were bought
    first = min(x["date"] for x in buys)
    for a in con.execute("""SELECT * FROM evidence WHERE kind='trade' AND direction='Bonus' AND instrument_id=? AND date>? AND date<=?
                            ORDER BY date""", (iid, first, as_of)).fetchall():
        if (ev_investor(a) or "") != (inv or ""):
            continue
        lo, hi = (D(a["date"]) - dt.timedelta(days=10)).isoformat(), (D(a["date"]) + dt.timedelta(days=10)).isoformat()
        c = next((r for r in con.execute("""SELECT * FROM evidence WHERE kind='demat' AND direction='credit' AND instrument_id=?
                                            AND date BETWEEN ? AND ? AND units > 0 AND status NOT IN ('added','matched','corporate','transfer')
                                            ORDER BY date""", (iid, lo, hi)) if (ev_investor(r) or "") == (inv or "")), None)
        if not c or c["units"] >= units:
            continue
        tid = add(con, iid, a["date"], "Bonus", c["units"], 0, 0, "evidence", investors.tag(None, inv) if inv else None, **ev_src(a),
                  note=f"bonus of {c['units']:g} shares at nil cost (corporate-action message and demat credit)")
        if account_id:
            con.execute("UPDATE trade SET account_id=? WHERE id=?", (account_id, tid))
        for e in (a, c):
            con.execute("UPDATE evidence SET status='corporate', note=? WHERE id=?", (f"recorded bonus of {c['units']:g}", e["id"]))
        units -= c["units"]
        n += 1
    whole = abs(units - round(units)) < 1e-6
    left = units
    for k, x in enumerate(buys):
        u = left if k == len(buys) - 1 else units * x["amount"] / total
        if whole and k < len(buys) - 1:
            u = float(round(u))
        left -= u
        tid = add(con, iid, x["date"], "Buy", u, x["amount"] / u, P(x["amount"]), "document",
                  investors.tag(x["platform"], inv) if inv else x["platform"],
                  note=f"{x['platform']} purchase of {x['security']}; shares from the depository statement of {as_of}",
                  document_id=x["doc"])
        if account_id:
            con.execute("UPDATE trade SET account_id=? WHERE id=?", (account_id, tid))
    return n + len(buys)


def _maybe_listed(con, iid, unresolved):
    """Could an unmatched statement row (by ISIN; '' = a row with none) be this instrument?"""
    isins = {r[0] for r in con.execute("""SELECT isin FROM instrument WHERE id=? AND isin IS NOT NULL
                                          UNION SELECT alias FROM instrument_alias WHERE instrument_id=? AND kind='isin'
                                          UNION SELECT isin FROM holding_snapshot WHERE instrument_id=? AND isin IS NOT NULL""",
                                       (iid, iid, iid)) if r[0]}
    return "" in unresolved or not isins or bool(isins & unresolved)


def _nice_ratio(r):
    """An overnight price ratio -> the corporate-action ratio it reflects (units after / before: 1 + a/b for a bonus
    of a:b, or a split factor), or None when it is no clean ratio. Small denominators first."""
    if r < 1.3:
        return None
    for b in range(1, 11):
        a = round((r - 1) * b)
        if a >= 1 and abs((1 + a / b) / r - 1) < 0.07:
            return 1 + a / b
    return None


def _simulate(trades, actions):
    """Units after replaying trades [(date, signed units)] with corporate actions [(date, ratio)] applied to what was
    held before each action's date (fractional entitlements are paid out in cash). Returns (units, credits)."""
    ev = sorted([(d, 1, x) for d, x in trades] + [(d, 0, q) for d, q in actions])
    units, credits = 0.0, []
    for d, is_trade, x in ev:
        if is_trade:
            units += x
        else:
            c = math.floor(units * (x - 1) + 1e-6) if units > 0 else 0
            credits.append(c)
            units += c
    return units, credits


def corporate_actions(con, iid, as_of, target, inv, doc_id, account_id):
    """The statement holds more units than the ledger: explain the gap with bonuses, splits and demergers before any
    unexplained adjustment. A bonus or split shows twice, in the unadjusted price (an overnight fall by a clean ratio) and
    in the units; it is accepted only when replaying the ledger with it lands exactly on the statement. Its type comes
    from a corporate-action message, else from the ISIN (a split changes the face value and with it the ISIN; a bonus
    keeps it). A demerger credit (message only) is the new company's shares at nil cost."""
    rows = con.execute(f"SELECT date, type, units FROM trade WHERE instrument_id=? AND date<=? AND {INV} ORDER BY date",
                       (iid, as_of, inv)).fetchall()
    trades = [(r["date"], -r["units"] if r["type"] == "Sell" else 0 if r["type"] == "Interest" else r["units"]) for r in rows]
    ann = [dict(r) for r in con.execute("""SELECT * FROM evidence WHERE kind='trade' AND direction IN ('Bonus','Split','Demerger')
                                           AND instrument_id=? AND date<=? ORDER BY date, id""", (iid, as_of))
           if (ev_investor(r) or "") == inv]
    cands = []
    if trades:
        prev = None
        for d, p in con.execute("SELECT date, price FROM price WHERE instrument_id=? AND date>? AND date<=? ORDER BY date",
                                (iid, trades[0][0], as_of)):
            q = _nice_ratio(prev / p) if prev and p and p > 0 else None
            if q:
                cands.append({"date": d, "q": q, "why": f"price fell {prev / p:.2f}x overnight"})
            prev = p
    for a in ann:
        if a["direction"] == "Demerger":
            continue
        near = min((c for c in cands if abs((D(c["date"]) - D(a["date"])).days) <= 10), default=None,
                   key=lambda c: abs((D(c["date"]) - D(a["date"])).days))
        if near:
            near.setdefault("ann", a)
            near["q"] = a["nav"] or near["q"]                 # a stated ratio beats the price's
        elif a["nav"]:
            cands.append({"date": a["date"], "q": a["nav"], "why": "stated ratio", "ann": a})
    cands.sort(key=lambda c: c["date"])
    n, chosen = 0, None
    for k in range(1, min(len(cands), 4) + 1):
        for combo in itertools.combinations(cands, k):
            units, credits = _simulate(trades, [(c["date"], c["q"]) for c in combo])
            if abs(units - target) < 1e-6:
                chosen = list(zip(combo, credits))
                break
        if chosen:
            break
    from ..core import investors
    tag = investors.tag(None, inv) if inv else None
    snap_isin = (con.execute("SELECT isin FROM holding_snapshot WHERE instrument_id=? AND as_of=? AND isin IS NOT NULL LIMIT 1",
                             (iid, as_of)).fetchone() or [None])[0]
    for c, credit in chosen or []:
        if credit <= 0:
            continue
        a = c.get("ann")
        typ, basis = (a["direction"], "named by a corporate-action message") if a else (None, None)
        before = _isins_before(con, iid, c["date"]) if not typ and snap_isin else set()
        if before:
            typ, basis = ("Split", "ISIN changed") if before - {snap_isin} else ("Bonus", "ISIN unchanged")
        typ, basis = typ or "Split", basis or "bonus or split not stated; treated as a split"
        note = (f"{typ.lower()} {c['q']:g}x ({c['why']}; {basis}): {credit:g} units at nil cost; "
                f"the replayed ledger then matches the depository statement of {as_of}")
        src = ev_src(a) if a else {"raw_message_id": None, "document_id": doc_id}
        tid = add(con, iid, c["date"], typ, credit, 0, 0, "evidence" if a else "cas_adjust", tag, note=note, **src)
        if account_id:
            con.execute("UPDATE trade SET account_id=? WHERE id=?", (account_id, tid))
        if a:
            con.execute("UPDATE evidence SET status='corporate', note=? WHERE id=?", (f"recorded {typ.lower()} of {credit:g}", a["id"]))
        n += 1
    gap = target - held(con, iid, as_of, inv or None, scoped=True)
    for a in ann:
        if gap > 1e-6 and a["direction"] == "Demerger" and (a["units"] is None or abs(a["units"] - gap) < 1e-6):
            tid = add(con, iid, a["date"], "Bonus", gap, 0, 0, "evidence", tag, **ev_src(a),
                      note=f"demerger: {gap:g} shares of the new company at nil cost (the parent keeps its full cost until the cost "
                           f"split is known); units from the depository statement of {as_of}")
            if account_id:
                con.execute("UPDATE trade SET account_id=? WHERE id=?", (account_id, tid))
            con.execute("UPDATE evidence SET status='corporate', note=? WHERE id=?", (f"recorded demerger credit of {gap:g}", a["id"]))
            n += 1
            gap = 0
    return n


def _doc_rows(con, iid, lo, hi):
    """Rows of authoritative documents (exchange alerts, tradebooks) for an instrument dated lo..hi. Evidence is matched
    before documents are applied, so it looks at them directly."""
    names = {r[0] for r in con.execute("SELECT alias FROM instrument_alias WHERE instrument_id=?", (iid,))} | \
        {E.instrument_row(con, iid)["name"]}
    for (payload,) in con.execute("""SELECT payload FROM document WHERE kind IN ('exchange','tradebook')
                                     AND COALESCE(date_from, '') <= ? AND COALESCE(date_to, '9') >= ?""", (hi, lo)):
        for r in json.loads(payload).get("rows", []):
            if lo <= (r.get("date") or "") <= hi and r.get("asset") in names:
                yield r


def _row_key(r):
    return (r.get("date"), r.get("side"), r.get("units"), r.get("price"), r.get("trade_id"), r.get("asset"))


def _doc_trades_between(con, iid, lo, hi):
    return next(_doc_rows(con, iid, lo, hi), None) is not None


def _isins_before(con, iid, date):
    """ISINs this instrument carried before a date: in demat movements and in authoritative documents' rows."""
    out = {r[0] for r in con.execute("SELECT isin FROM evidence WHERE instrument_id=? AND date<? AND isin IS NOT NULL", (iid, date))}
    prev = (dt.date.fromisoformat(date) - dt.timedelta(days=1)).isoformat()
    return out | {r["isin"] for r in _doc_rows(con, iid, "0000-00-00", prev) if r.get("isin")}


def infer_sip(con):
    """Auto-debits to MF collectors after a fund's last recorded purchase are attributed to the running SIP whose amount
    they match (unique match only); otherwise they wait in an 'awaiting statement' pool at cost. Each inferred trade is
    created from (and linked to) its bank debit."""
    from .cash import MF_COLLECTORS
    from ..core import parsers
    funds = {}
    for (iid,) in con.execute("SELECT DISTINCT t.instrument_id FROM trade t JOIN instrument i ON i.id=t.instrument_id WHERE i.asset_class='Mutual Funds' ORDER BY 1").fetchall():
        t = con.execute(f"""SELECT date, amount_p FROM trade WHERE instrument_id=? AND type IN ('SIP','Buy') AND origin NOT IN ('inferred','pending')
                            AND {INV} ORDER BY date DESC, id DESC LIMIT 8""", (iid, "")).fetchall()
        if len(t) < 3:
            continue
        buckets = {}
        for x in t:
            k = next((b for b in buckets if abs(b - x["amount_p"]) <= 300), x["amount_p"])
            buckets.setdefault(k, []).append(x["date"])
        amt, dates = max(buckets.items(), key=lambda kv: len(kv[1]))
        recent = (dt.date.today() - D(max(dates))).days <= 180
        if len(dates) >= 3 and held(con, iid, investor=None, scoped=True) > 0.001 and recent:
            funds[iid] = {"amount_p": amt, "last": max(dates)}
    # debits up to the user's latest fund record (registrar statement or tradebook end, or a recorded purchase) are
    # already accounted for by those records; only later debits can be purchases nobody has stated yet
    since = max(con.execute("""SELECT MAX(date_to) FROM document WHERE kind IN ('cas_mf','tradebook')
                               AND COALESCE(json_extract(payload, '$.investor'), '') = ''""").fetchone()[0] or "0000",
                con.execute(f"""SELECT MAX(t.date) FROM trade t JOIN instrument i ON i.id=t.instrument_id
                                WHERE i.asset_class='Mutual Funds' AND t.origin NOT IN ('inferred','pending') AND {INV}""",
                            ("",)).fetchone()[0] or "0000")
    rx = re.compile(MF_COLLECTORS, re.I)
    # the user's own debits only: another investor's fills come from their own mails and statements (core/investors.py)
    flows = [r for r in con.execute("""SELECT id, ts, amount_p, direction, merchant_raw FROM txn WHERE kind IN ('investment','redemption')
                                       AND substr(ts,1,10) > ? AND account_id NOT IN (SELECT id FROM account WHERE investor IS NOT NULL)
                                       ORDER BY ts, id""", (since,)) if rx.search(r["merchant_raw"] or "")]
    fund_plat = {}
    for r in con.execute("""SELECT t.instrument_id, a.name FROM trade t JOIN account a ON a.id=t.account_id JOIN instrument i ON i.id=t.instrument_id
                            WHERE i.asset_class='Mutual Funds' ORDER BY t.date, t.id"""):
        fund_plat[r[0]] = r[1]

    def plat(merchant, iid=None):
        b = parsers.broker_name(merchant or "")
        return parsers.MF_PLATFORM.get(b, b) if b else fund_plat.get(iid)        # evidence only: the payee, or the fund's platform
    failed = [dict(r) for r in con.execute("SELECT date, amount_p FROM mf_failed ORDER BY id")]
    from .cash import deposit_notices
    deposits = deposit_notices(con)        # money put into a broker's trading wallet: not a fund purchase
    used_dep = set()

    def is_deposit(day, amount_p):
        for k, (amt, first, last) in enumerate(deposits):
            d = D(day)
            gap = 0 if first <= d <= last else min(abs((d - first).days), abs((d - last).days))
            if k not in used_dep and gap <= 3 and abs(amt - amount_p) <= 0.01 * amt:
                used_dep.add(k)
                return True
        return False
    used_f, explained, pool, added = set(), set(), [], 0

    def is_failed(day, amount_p):
        for k, f in enumerate(failed):
            gap = (D(day) - D(f["date"])).days
            if k not in used_f and abs((f["amount_p"] or 0) - amount_p) <= 100 and -6 <= gap <= 8:
                used_f.add(k)
                return True
        return False
    for d in flows:
        day = d["ts"][:10]
        if is_failed(day, d["amount_p"]) or (d["direction"] == "debit" and is_deposit(day, d["amount_p"])):
            continue
        ex = ",".join(map(str, explained)) or "0"
        if d["direction"] == "credit":
            hit = con.execute(f"""SELECT t.id FROM trade t JOIN instrument i ON i.id=t.instrument_id WHERE i.asset_class='Mutual Funds' AND t.type='Sell'
                                  AND t.origin<>'pending' AND ABS(t.amount_p - ?) <= MAX(0.02 * ?, 500) AND julianday(?) - julianday(t.date) BETWEEN 0 AND 6
                                  AND t.id NOT IN ({ex}) ORDER BY ABS(t.amount_p - ?), t.id LIMIT 1""", (d["amount_p"], d["amount_p"], day, d["amount_p"])).fetchone()
            if hit:
                explained.add(hit[0])
            elif d["amount_p"] >= 100000:
                pool.append((day, -d["amount_p"], d["id"], d["merchant_raw"]))
            continue
        hit = con.execute(f"""SELECT t.id FROM trade t JOIN instrument i ON i.id=t.instrument_id WHERE i.asset_class='Mutual Funds' AND t.type IN ('SIP','Buy')
                              AND ABS(t.amount_p - ?) <= 300 AND ABS(julianday(t.date) - julianday(?)) <= 3 AND t.origin NOT IN ('inferred','pending')
                              AND t.id NOT IN ({ex}) ORDER BY ABS(julianday(t.date) - julianday(?)), t.id LIMIT 1""", (d["amount_p"], day, day)).fetchone()
        if hit:
            explained.add(hit[0])
            continue
        match = [i for i, f in funds.items() if abs(f["amount_p"] - d["amount_p"]) <= 300 and day > f["last"]]
        if len(match) == 1:
            iid = match[0]
            alloc = (D(day) + dt.timedelta(days=1)).isoformat()
            nav = price_on(con, iid, alloc) or price_on(con, iid, day)
            if nav:
                add(con, iid, alloc, "SIP", round(d["amount_p"] / 100 * 0.99995 / nav, 3), nav, d["amount_p"], "inferred",
                    plat(d["merchant_raw"], iid), txn_id=d["id"])
                added += 1
                continue
        pool.append((day, d["amount_p"], d["id"], d["merchant_raw"]))
    if pool:
        pid = E.instrument(con, "MF flows awaiting statement", "Mutual Funds", "cost", "")
        for day, amt, tid, mer in pool:
            add(con, pid, day, "Buy" if amt > 0 else "Sell", abs(amt) / 100, 1.0, abs(amt), "pending", plat(mer), txn_id=tid)
    return {"sip_inferred": added, "unattributed": len(pool), "net_pending": round(sum(p[1] for p in pool) / 100, 2)}


# ---------------------------------------------------------------- 6. EPF
def epf(con):
    """EPF is ONE instrument per UAN: passbook contributions (best) > EPFO SMS months > estimates (one contribution per
    salary month after the last real data, flagged estimated=1). A claim with no later member id is a withdrawal."""
    from .store import epf_instrument
    iid = epf_instrument(con)
    pb = [dict(r) for r in con.execute("SELECT * FROM epf_entry WHERE kind IN ('contribution','claim') ORDER BY date, id")]
    covered = set()
    for r in pb:
        if r["kind"] == "contribution" and (r["ee_p"] or 0) + (r["er_p"] or 0) > 0:
            amt = r["ee_p"] + r["er_p"]
            add(con, iid, r["date"], "Buy", amt / 100, 1.0, amt, "epf", "EPFO", document_id=r["document_id"], line=f"{r['member']}:{r['due_month']}")
            covered.add(r["due_month"])
        elif r["kind"] == "claim":
            later = any(x["member"] != r["member"] and x["kind"] == "contribution" and x["date"] > r["date"] for x in pb)
            if not later:
                amt = (r["ee_p"] or 0) + (r["er_p"] or 0)
                add(con, iid, r["date"], "Sell", amt / 100, 1.0, amt, "epf", "EPFO", document_id=r["document_id"], line=f"{r['member']}:claim")
    sms = [dict(r) for r in con.execute("SELECT * FROM epf_entry WHERE kind='sms' ORDER BY date, id")]

    def mon(m):
        try:
            return dt.datetime.strptime(m, "%b-%y").strftime("%m%Y")
        except (TypeError, ValueError):
            return m
    if not pb and sms and sms[0]["balance_p"]:
        first = sms[0]
        add(con, iid, first["date"], "Buy", first["balance_p"] / 100, 1.0, first["balance_p"], "epf", "EPFO",
            note="opening balance (first EPFO SMS)", raw_message_id=first["raw_message_id"])
        covered.add(mon(first["due_month"]))
    for r in sms:
        if r["ee_p"] and mon(r["due_month"]) not in covered:
            add(con, iid, r["date"], "Buy", r["ee_p"] / 100, 1.0, r["ee_p"], "epf", "EPFO", raw_message_id=r["raw_message_id"])
            covered.add(mon(r["due_month"]))
    last_real = max([r["date"] for r in pb if r["kind"] == "contribution"] + [r["date"] for r in sms] or ["0000"])
    last_amt = next(((r["ee_p"] or 0) + (r["er_p"] or 0) for r in reversed(pb) if r["kind"] == "contribution"), None) or (sms[-1]["ee_p"] if sms else None)
    n = 0
    if last_amt:
        for (mth,) in con.execute("""SELECT DISTINCT substr(t.ts,1,7) FROM txn t JOIN category c ON c.id=t.category_id
                                     WHERE c.name='Salary' AND t.direction='credit' AND substr(t.ts,1,10) > ? ORDER BY 1""", (last_real,)).fetchall():
            y, m = map(int, mth.split("-"))
            due = dt.date(y + (m == 12), m % 12 + 1, 15)
            if due <= dt.date.today():
                add(con, iid, due.isoformat(), "Buy", last_amt / 100, 1.0, last_amt, "epf", "EPFO", estimated=1,
                    note=f"estimated from the {mth} salary credit", rule=f"epf_estimate:{mth}")
                n += 1
    return {"passbook_rows": len(pb), "sms_rows": len(sms), "estimated": n}


# ---------------------------------------------------------------- 7. confirmed balances (config and statements)


def stated_balances(con):
    """Balances that statements state on their platform (document payload `holdings`), as confirmed_balances facts."""
    from ..core import investors
    out = []
    for d in con.execute("SELECT id, platform, payload FROM document WHERE json_extract(payload, '$.holdings') IS NOT NULL ORDER BY id"):
        p = json.loads(d["payload"])
        h = p["holdings"]
        plat = investors.tag(d["platform"], p.get("investor")) if p.get("investor") else d["platform"]
        for r in h["rows"]:
            out.append({"platform": plat, "asset": r["asset"], "cls": r.get("cls"), "units": r["units"], "as_of": h["as_of"],
                        "document_id": d["id"], "note": "balance stated by the statement"})
    return out


def confirmed_balances(con):
    """config.json confirmed_balances: {"platform": "X", "asset": "*" | name, "units": n, "as_of": date, "note": ...},
    and the balances statements state (stated_balances). The platform's ledger is reconciled to the fact with one
    labelled adjustment per instrument."""
    c = E.cfg()
    out = []
    for fact in c.get("confirmed_balances", []) + stated_balances(con):
        plat, as_of = fact["platform"], fact["as_of"]
        rows = con.execute("""SELECT t.instrument_id, i.name, i.asset_class, t.type, t.units, a.name acct FROM trade t
                              JOIN instrument i ON i.id=t.instrument_id LEFT JOIN account a ON a.id=t.account_id WHERE t.date<=? ORDER BY t.id""", (as_of,)).fetchall()
        rows = [r for r in rows if r["acct"] == plat]
        names = sorted({r["name"] for r in rows}) if fact.get("asset", "*") == "*" else [fact["asset"]]
        for n in names:
            h = sum(-r["units"] if r["type"] == "Sell" else (0 if r["type"] == "Interest" else r["units"]) for r in rows if r["name"] == n)
            target = 0.0 if fact.get("asset", "*") == "*" else float(fact.get("units", 0))
            diff = round(target - h, 8)
            if abs(diff) < 1e-9:
                continue
            cls = next((r["asset_class"] for r in rows if r["name"] == n), fact.get("cls") or "Crypto")
            iid = E.instrument(con, n, cls)
            px = price_on(con, iid, as_of) or 0
            src = {"document_id": fact["document_id"]} if fact.get("document_id") else {"rule": f"confirmed_balances:{plat}:{as_of}"}
            what = "statement" if fact.get("document_id") else "config"
            add(con, iid, as_of, "Buy" if diff > 0 else "Sell", abs(diff), px, P(abs(diff) * px), "assert", plat,
                note=f"confirmed balance ({what}): {fact.get('note', '')}; entry/exit date unknown"[:200], **src)
            out.append((plat, n, diff))
    return out


# ---------------------------------------------------------------- 8. bank-only investments (config), 9. PPF deposits
def bank_rules(con):
    """config.json bank_investments: investments only visible as bank flows (e.g. P2P lending): debits -> Buy,
    credits -> Sell, at cost (1 unit = Rs 1). Each trade is created from its txn."""
    n = 0
    for rule in E.cfg().get("bank_investments", []):
        iid = E.instrument(con, rule["asset"], rule["class"], "cost", "")
        h = held(con, iid)
        rx = re.compile(rule["pattern"], re.I)
        for t in con.execute("SELECT * FROM txn ORDER BY ts, id").fetchall():
            if not (rx.search(t["merchant_raw"] or "") or rx.search(t["description"] or "")):
                continue
            amt = t["amount_p"] / 100
            typ, units = ("Buy", amt) if t["direction"] == "debit" else ("Sell", min(amt, max(h, 0)))
            h += units if typ == "Buy" else -units
            add(con, iid, t["ts"][:10], typ, units, amt / units if units else 1, t["amount_p"], "bank_rule", rule.get("platform", rule["asset"]), txn_id=t["id"])
            n += 1
    return n


PPF_REF = re.compile(r"PPF[-/]?\d{5,}", re.I)      # a PPF account number in the payment reference (any bank's wording)


def ppf_deposits(con):
    """Deposits into a PPF account, from the bank debits that name a PPF account number (the statement gives only the
    balance on its date; portfolio adds deposits after it). Created from the txn, at cost."""
    iid = None
    n = 0
    r = con.execute("""SELECT platform FROM document WHERE kind='ppf_statement' AND coalesce(platform,'')<>''
                       ORDER BY date_to DESC, id DESC LIMIT 1""").fetchone()
    plat = r[0] if r else None            # the bank whose statement shows the account; otherwise unknown
    for t in con.execute("SELECT * FROM txn WHERE direction='debit' ORDER BY ts, id").fetchall():
        if not (PPF_REF.search(t["merchant_raw"] or "") or PPF_REF.search(t["description"] or "")):
            continue
        if iid is None:
            r = con.execute("SELECT id FROM instrument WHERE asset_class='PPF' ORDER BY id LIMIT 1").fetchone()
            iid = r[0] if r else E.instrument(con, "Public Provident Fund", "PPF", "ppf", "")
        if con.execute("SELECT 1 FROM trade WHERE instrument_id=? AND date=? AND amount_p=? AND type='Buy'",
                       (iid, t["ts"][:10], t["amount_p"])).fetchone():
            continue
        add(con, iid, t["ts"][:10], "Buy", 1.0, t["amount_p"] / 100, t["amount_p"], "bank_rule", plat, txn_id=t["id"])
        n += 1
    if plat and iid is not None:          # deposits stored before a statement named the bank take it now
        con.execute("UPDATE trade SET account_id=? WHERE instrument_id=? AND origin='bank_rule' AND account_id IS NULL",
                    (E.platform_account(con, plat, "PPF"), iid))
    return n


# ---------------------------------------------------------------- 10. platform from evidence
def platform_evidence(con):
    """Where a trade's holding is kept, from evidence only (never from a default):
      1. the trade's own document or message (tradebook, contract note, broker mail): already on the trade
      2. the depository statement: an instrument held at exactly one depository participant takes that broker; one
         held at several is allocated per broker by the statement's units (platform_allocation, used by v_holdings); a listed share with no statement row
         (bought after the latest one) takes the broker when every depository statement names exactly one demat
      3. otherwise unknown (account NULL; the API shows "Unknown"), filled in by a later statement on a re-run.
    Config never names a platform: a guess there outranked the documents and showed holdings at the wrong broker."""
    stats = {"document": con.execute("SELECT COUNT(*) FROM trade WHERE account_id IS NOT NULL").fetchone()[0],
             "depository": 0, "depository_split": 0, "unknown": 0}
    con.execute("DELETE FROM platform_allocation")
    brokers = {}
    for r in con.execute("""SELECT instrument_id, account_id, as_of, SUM(units) units FROM v_holding_statement
                            WHERE scope='depository' AND account_id IS NOT NULL
                            GROUP BY instrument_id, account_id, as_of ORDER BY as_of"""):
        brokers.setdefault(r["instrument_id"], {}).setdefault(r["account_id"], []).append((r["as_of"], r["units"]))
    owner_of = {r[0]: r[1] or "" for r in con.execute("SELECT id, investor FROM account")}      # account -> investor ('' = user)
    for iid, by_all in brokers.items():                   # split per person: one person's brokers share that person's units
        for inv in {owner_of.get(a, "") for a in by_all}:
            by = {a: v for a, v in by_all.items() if owner_of.get(a, "") == inv}
            if len(by) > 1:
                latest = max(d for v in by.values() for d, _ in v)
                for aid, v in by.items():
                    u = sum(units for d, units in v if d == latest)
                    if u > 0:
                        con.execute("INSERT INTO platform_allocation(instrument_id, account_id, as_of, units) VALUES(?,?,?,?)",
                                    (iid, aid, latest, u))
    demat = [r[0] for r in con.execute("""SELECT DISTINCT h.account_id FROM holding_snapshot h JOIN instrument i ON i.id=h.instrument_id
                                          JOIN account a ON a.id=h.account_id
                                          WHERE h.scope='depository' AND h.account_id IS NOT NULL AND i.asset_class='Stocks'
                                          AND a.investor IS NULL""")]
    stats["depository_only_demat"] = 0
    for r in con.execute("""SELECT t.id, t.instrument_id, i.name, i.asset_class FROM trade t JOIN instrument i ON i.id=t.instrument_id
                            WHERE t.account_id IS NULL ORDER BY t.id""").fetchall():
        # a trade with no account is the user's: only the user's own brokers can hold it
        by = {a: v for a, v in brokers.get(r["instrument_id"], {}).items() if not owner_of.get(a)}
        if len(by) == 1:
            aid = next(iter(by))
            if r["asset_class"] == "Mutual Funds":       # a broker's MF product has its own name (parsers.MF_PLATFORM)
                from ..core.parsers import MF_PLATFORM
                name = con.execute("SELECT name FROM account WHERE id=?", (aid,)).fetchone()[0]
                if name in MF_PLATFORM:
                    aid = E.platform_account(con, MF_PLATFORM[name], "Mutual Funds")
            con.execute("UPDATE trade SET account_id=? WHERE id=?", (aid, r["id"]))
            stats["depository"] += 1
        elif len(by) > 1:
            stats["depository_split"] += 1
        elif r["asset_class"] == "Stocks" and len(demat) == 1:
            # listed Indian shares can only be held in a demat account; when every depository statement names one
            # broker, a share bought after the latest statement is held there too
            con.execute("UPDATE trade SET account_id=? WHERE id=?", (demat[0], r["id"]))
            stats["depository_only_demat"] += 1
        else:
            stats["unknown"] += 1
    return stats
