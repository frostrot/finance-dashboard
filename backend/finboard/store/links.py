"""Explicit relationships between money movements (table `link`), so one query follows a rupee across accounts.

All rules are deterministic and one-to-one per kind (a row is consumed once), strongest key first:
  card_settlement     bank/wallet debit (card_payment) -> card credit (card_payment): same amount, credit 0..5 days later;
                      a debit whose text names the card's last4 or issuer wins ties
  own_transfer        debit in one own account -> credit in another own account: same network reference, else same
                      amount 0..3 days with one side classified as an own-account transfer, else both sides naming
                      nobody, same amount, nearest within -1..+2 days
  investment_funding  bank debit -> Buy/SIP trade: the trade was created from the debit, else a remittance (one day's,
                      summed) that paid for an overseas purchase, else amount within max(Rs 3, 1%) and trade date
                      -1..+7 days from the debit
  redemption_payout   bank credit -> Sell trade: amount within max(Rs 5, 2%), credit 0..7 days after the sale
  refund              credit (refund) -> earlier debit of the same merchant on the same account, within 90 days
"""
import datetime as dt

D = dt.date.fromisoformat


def _link(con, kind, txn_id, other=None, trade=None, amount_p=None, rule=None):
    con.execute("INSERT OR IGNORE INTO link(kind, txn_id, other_txn_id, trade_id, amount_p, rule) VALUES(?,?,?,?,?,?)",
                (kind, txn_id, other, trade, amount_p, rule))


def card_settlement(con):
    n = 0
    used = set()
    credits = con.execute("""SELECT t.id, t.date, t.amount_p, a.last4, i.name inst FROM txn t JOIN account a ON a.id=t.account_id
                             LEFT JOIN institution i ON i.id=a.institution_id
                             WHERE a.type='card' AND t.direction='credit' AND t.kind='card_payment' ORDER BY t.ts, t.id""").fetchall()
    for c in credits:
        cands = con.execute("""SELECT t.id, t.date, t.description, t.merchant_raw FROM txn t JOIN account a ON a.id=t.account_id
                               WHERE a.type IN ('bank','wallet') AND t.direction='debit' AND t.kind='card_payment' AND t.amount_p=?
                               AND julianday(?) - julianday(t.date) BETWEEN 0 AND 5 ORDER BY t.ts, t.id""", (c["amount_p"], c["date"])).fetchall()
        best = None
        for b in cands:
            if b["id"] in used:
                continue
            text = f"{b['description'] or ''} {b['merchant_raw'] or ''}".upper()
            named = bool((c["last4"] and c["last4"] in text) or (c["inst"] and c["inst"].split()[0].upper() in text))
            score = ((D(c["date"]) - D(b["date"])).days) - (10 if named else 0)
            if best is None or score < best[0]:
                best = (score, b["id"], named)
        if best:
            used.add(best[1])
            _link(con, "card_settlement", best[1], other=c["id"], amount_p=c["amount_p"], rule="amount+0..5d" + ("+named" if best[2] else ""))
            n += 1
    return n


def family_in(con):
    n = 0
    used = {r[0] for r in con.execute("SELECT txn_id FROM link UNION SELECT other_txn_id FROM link WHERE other_txn_id IS NOT NULL")}
    for d in con.execute("""SELECT t.id, t.date, t.amount_p, t.ref FROM txn t JOIN account a ON a.id=t.account_id
                            WHERE a.owner='family' AND t.direction='debit' ORDER BY t.ts, t.id""").fetchall():
        r = con.execute("""SELECT t.id FROM txn t JOIN account a ON a.id=t.account_id WHERE a.owner='self' AND t.direction='credit'
                           AND t.amount_p=? AND julianday(t.date) - julianday(?) BETWEEN 0 AND 3
                           ORDER BY (t.ref IS NOT NULL AND t.ref = ?) DESC, t.ts, t.id""", (d["amount_p"], d["date"], d["ref"])).fetchall()
        hit = next((x["id"] for x in r if x["id"] not in used), None)
        if hit:
            used.update((hit, d["id"]))
            _link(con, "family_transfer", d["id"], other=hit, amount_p=d["amount_p"], rule="family account -> my account, amount+0..3d")
            n += 1
    return n


def own_transfer(con):
    n = 0
    used = set(r[0] for r in con.execute("SELECT txn_id FROM link UNION SELECT other_txn_id FROM link WHERE other_txn_id IS NOT NULL"))
    debits = con.execute("""SELECT t.* FROM txn t JOIN account a ON a.id=t.account_id WHERE a.owner='self' AND a.type IN ('bank','wallet')
                            AND t.direction='debit' AND t.kind IN ('transfer','spend','investment','income') ORDER BY t.ts, t.id""").fetchall()
    for d in debits:
        if d["id"] in used:
            continue
        hit, rule = None, None
        if d["ref"]:
            r = con.execute("""SELECT t.id FROM txn t JOIN account a ON a.id=t.account_id WHERE a.owner='self' AND t.account_id<>?
                               AND t.direction='credit' AND t.ref=? AND t.amount_p=? ORDER BY t.id""", (d["account_id"], d["ref"], d["amount_p"])).fetchall()
            hit = next((x[0] for x in r if x[0] not in used), None)
            rule = "same reference"
        if not hit:
            r = con.execute("""SELECT t.id, t.kind FROM txn t JOIN account a ON a.id=t.account_id WHERE a.owner='self' AND a.type IN ('bank','wallet')
                               AND t.account_id<>? AND t.direction='credit' AND t.amount_p=? AND julianday(t.date) - julianday(?) BETWEEN 0 AND 3
                               ORDER BY t.ts, t.id""", (d["account_id"], d["amount_p"], d["date"])).fetchall()
            hit = next((x[0] for x in r if x[0] not in used and (d["kind"] == "transfer" or x[1] == "transfer")), None)
            rule = "amount+0..3d+transfer"
        if hit:
            used.update((d["id"], hit))
            _link(con, "own_transfer", d["id"], other=hit, amount_p=d["amount_p"], rule=rule)
            n += 1
    return n + own_transfer_unnamed(con, used)


UNNAMED_OUT = ("Other", "Wallets & UPI apps")      # debit categories that name no merchant and no person
UNNAMED_IN = ("Other income",)
# "Paid to people" / "Received from people" are left out on purpose: paying one friend and being paid the same amount by
# another the next day is a coincidence, not a transfer. Payments to yourself are caught by config "self_patterns".


def own_transfer_unnamed(con, used, min_p=100000, lo_days=-1, hi_days=2):
    """Money moved between two of your own bank accounts that neither bank labelled as a transfer: a debit naming nobody
    and a credit of exactly the same amount naming nobody, into ANOTHER own account, the credit -1..+2 days from the
    debit (some banks date a credit a day early). One-to-one, nearest in time first. Accounts config marks as family never
    take part (owner='self' only), and a salary, a shop or a person is never swallowed by a coincidence of amounts."""
    q = """SELECT t.id, t.ts, t.account_id, t.amount_p FROM txn t JOIN account a ON a.id=t.account_id
           LEFT JOIN category c ON c.id=t.category_id
           WHERE a.owner='self' AND a.type='bank' AND t.direction=? AND t.kind=? AND t.amount_p>=? AND c.name IN ({})"""
    outs = [r for r in con.execute(q.format(",".join("?" * len(UNNAMED_OUT))), ("debit", "spend", min_p, *UNNAMED_OUT)) if r["id"] not in used]
    ins = [r for r in con.execute(q.format(",".join("?" * len(UNNAMED_IN))), ("credit", "income", min_p, *UNNAMED_IN)) if r["id"] not in used]
    by_amt = {}
    for i in ins:
        by_amt.setdefault(i["amount_p"], []).append(i)
    pairs = []
    for o in outs:
        t0 = dt.datetime.fromisoformat(o["ts"])
        for i in by_amt.get(o["amount_p"], []):
            if i["account_id"] == o["account_id"]:
                continue
            ti = dt.datetime.fromisoformat(i["ts"])
            if lo_days <= (ti.date() - t0.date()).days <= hi_days:
                pairs.append((abs((ti - t0).total_seconds()), o["id"], i["id"], o["amount_p"]))
    n = 0
    for _, oid, iid, amt in sorted(pairs):
        if oid in used or iid in used:
            continue
        used.update((oid, iid))
        _link(con, "own_transfer", oid, other=iid, amount_p=amt, rule="unnamed debit -> unnamed credit, same amount, -1..+2d")
        n += 1
    return n


def investment_funding(con):
    n = 0
    for r in con.execute("""SELECT x.id txn_id, s.trade_id, t.type, x.direction, t.amount_p FROM trade_source s JOIN trade t ON t.id=s.trade_id
                            JOIN source so ON so.id=s.source_id JOIN txn x ON x.uid=so.txn_uid
                            WHERE so.kind='txn' AND s.role='created' ORDER BY t.date, s.trade_id""").fetchall():
        kind = "redemption_payout" if r["type"] == "Sell" else "investment_funding"
        _link(con, kind, r["txn_id"], trade=r["trade_id"], amount_p=r["amount_p"], rule="trade created from this txn")
        n += 1
    from .cash import fx_funding
    paid = {r["id"]: r["amount_p"] for r in con.execute("SELECT id, amount_p FROM txn WHERE direction='debit' AND kind='investment'")}
    remitted, funded = fx_funding(con), set()
    for txn, trade in remitted.items():
        if txn in paid and trade not in funded:          # a trade carries one link: its day's first remittance
            funded.add(trade)
            _link(con, "investment_funding", txn, trade=trade, amount_p=paid[txn], rule="remittance(s) of one day = overseas purchase")
            n += 1
    linked_txn = {r[0] for r in con.execute("SELECT txn_id FROM link WHERE kind IN ('investment_funding','redemption_payout')")} | set(remitted)
    linked_trade = {r[0] for r in con.execute("SELECT trade_id FROM link WHERE trade_id IS NOT NULL")}
    for direction, kind, types, lo, hi, tol in (("debit", "investment_funding", "('Buy','SIP')", -1, 7, (300, 0.01)),
                                                 ("credit", "redemption_payout", "('Sell')", 0, 7, (500, 0.02))):
        rows = con.execute("""SELECT t.id, t.date, t.amount_p FROM txn t JOIN account a ON a.id=t.account_id
                              WHERE a.type IN ('bank','wallet') AND t.direction=? AND t.kind=? ORDER BY t.ts, t.id""",
                           (direction, "investment" if direction == "debit" else "redemption")).fetchall()
        for t in rows:
            if t["id"] in linked_txn:
                continue
            sign = 1 if direction == "debit" else -1
            cands = con.execute(f"""SELECT id, date, amount_p FROM trade WHERE type IN {types} AND ABS(amount_p - ?) <= MAX(?, ? * ?)
                                    AND (julianday(date) - julianday(?)) * ? BETWEEN ? AND ?
                                    ORDER BY ABS(julianday(date) - julianday(?)), ABS(amount_p - ?), id""",
                                (t["amount_p"], tol[0], tol[1], t["amount_p"], t["date"], sign, lo if sign == 1 else -hi, hi if sign == 1 else lo,
                                 t["date"], t["amount_p"])).fetchall()
            hit = next((c for c in cands if c["id"] not in linked_trade), None)
            if hit:
                linked_trade.add(hit["id"])
                _link(con, kind, t["id"], trade=hit["id"], amount_p=t["amount_p"], rule=f"amount+date window")
                n += 1
    return n


def refunds(con):
    """Many refunds may point at one purchase (partial refunds), as long as their sum stays <= the purchase."""
    n = 0
    left = {}
    for c in con.execute("SELECT * FROM txn WHERE direction='credit' AND kind='refund' AND merchant_id IS NOT NULL ORDER BY ts, id").fetchall():
        cands = con.execute("""SELECT id, amount_p FROM txn WHERE account_id=? AND merchant_id=? AND direction='debit' AND kind='spend'
                               AND amount_p>=? AND julianday(?) - julianday(date) BETWEEN 0 AND 90
                               ORDER BY amount_p - ?, julianday(?) - julianday(date), id""",
                            (c["account_id"], c["merchant_id"], c["amount_p"], c["date"], c["amount_p"], c["date"])).fetchall()
        hit = next((x["id"] for x in cands if left.get(x["id"], x["amount_p"]) >= c["amount_p"]), None)
        if hit:
            left[hit] = left.get(hit, next(x["amount_p"] for x in cands if x["id"] == hit)) - c["amount_p"]
            _link(con, "refund", c["id"], other=hit, amount_p=c["amount_p"], rule="same merchant, sum <= purchase, 90d")
            n += 1
    return n


def family_transfers(con):
    """Money between my accounts and family accounts (config accounts.owners), both ways (C18):
      out: my debit -> family credit within 0..3 days; the debit counts as Family support spending
      in:  family debit -> my credit within 0..3 days; linked so analytics treats the credit as family money, not income
    Same network reference first, then same amount and the closest date."""
    n = family_in(con)
    used = {r[0] for r in con.execute("SELECT txn_id FROM link UNION SELECT other_txn_id FROM link WHERE other_txn_id IS NOT NULL")}
    fam = con.execute("""SELECT t.id, t.date, t.amount_p, t.ref FROM txn t JOIN account a ON a.id=t.account_id
                         WHERE a.owner='family' AND t.direction='credit' ORDER BY t.ts, t.id""").fetchall()
    for c in fam:
        r = con.execute("""SELECT t.id, t.ref FROM txn t JOIN account a ON a.id=t.account_id WHERE a.owner='self' AND t.direction='debit'
                           AND t.amount_p=? AND julianday(?) - julianday(t.date) BETWEEN 0 AND 3 ORDER BY (t.ref IS NOT ? AND t.ref = ?) DESC, t.ts, t.id""",
                        (c["amount_p"], c["date"], None, c["ref"])).fetchall()
        hit = next((x["id"] for x in r if x["id"] not in used), None)
        if hit:
            used.update((hit, c["id"]))
            _link(con, "family_transfer", hit, other=c["id"], amount_p=c["amount_p"], rule="amount+0..3d to a family account")
            from .entities import category
            con.execute("UPDATE txn SET kind='spend', category_id=? WHERE id=?", (category(con, "Family support", "spend"), hit))
            n += 1
    return n


def build(con):
    return {"card_settlement": card_settlement(con), "family_transfer": family_transfers(con), "own_transfer": own_transfer(con),
            "investment": investment_funding(con), "refund": refunds(con)}
