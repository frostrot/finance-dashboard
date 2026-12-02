"""Card billing cycles from card notices (the statement mail, SMS or PDF, and the reminders about it).

One cycle per (card, due date). The statement email, the "statement sent" SMS and every "bill due by" reminder of
one bill carry the same due date, so they become one cycle with all of them as provenance.
  - A notice without a due date falls back to its statement date (printed, else the date it arrived). It joins the
    cycle of the same card whose due date falls 10..35 days after that, or an undated cycle within 10 days, and
    otherwise starts its own.
  - statement_date = the printed statement date if any notice has one, else the earliest arrival among the
    cycle's statement notices. Reminders never set it.
  - total / minimum / limit come from the latest statement notice. A reminder only fills gaps: its total (which may
    already show a partial payment) never overrides a statement's.
"""
import datetime as dt

from . import ids

D = dt.date.fromisoformat


def build(con):
    notices = [dict(r) for r in con.execute("SELECT * FROM card_notice ORDER BY account_id, received, id")]
    cycles = []                                  # dicts: account_id, due, notices[]
    by_due = {}
    for n in [x for x in notices if x["due_date"]]:
        k = (n["account_id"], n["due_date"])
        if k not in by_due:
            by_due[k] = {"account_id": n["account_id"], "due": n["due_date"], "notices": []}
            cycles.append(by_due[k])
        by_due[k]["notices"].append(n)
    for n in [x for x in notices if not x["due_date"]]:
        sd = D(n["statement_date"] or n["received"])
        home = None
        best = None
        for c in cycles:
            if c["account_id"] != n["account_id"]:
                continue
            if c["due"]:
                gap = (D(c["due"]) - sd).days
                if 10 <= gap <= 35 and (best is None or gap < best):
                    home, best = c, gap
        if not home:
            for c in cycles:
                if c["account_id"] == n["account_id"] and not c["due"]:
                    anchor = D(min(x["statement_date"] or x["received"] for x in c["notices"]))
                    if abs((anchor - sd).days) <= 10:
                        home = c
                        break
        if not home:
            home = {"account_id": n["account_id"], "due": None, "notices": []}
            cycles.append(home)
        home["notices"].append(n)
    akey = {r[0]: r[1] for r in con.execute("SELECT id, key FROM account")}
    for c in cycles:
        ns = c["notices"]
        stm = sorted([x for x in ns if x["notice"] == "statement"], key=lambda x: (x["received"], x["id"]))
        rem = sorted([x for x in ns if x["notice"] == "reminder"], key=lambda x: (x["received"], x["id"]))
        printed = sorted({x["statement_date"] for x in ns if x["statement_date"]})
        sdate = printed[0] if printed else (stm[0]["received"] if stm else None)
        vals = {}
        for col in ("total_due_p", "min_due_p", "credit_limit_p"):
            v = next((x[col] for x in reversed(stm) if x[col] is not None), None)
            if v is None:
                v = next((x[col] for x in reversed(rem) if x[col] is not None), None)
            vals[col] = v
        u = ids.uid("card_cycle", akey[c["account_id"]], c["due"] or f"stmt:{sdate or min(x['received'] for x in ns)}")
        cid = ids.as_int(u)
        con.execute("""INSERT INTO card_cycle(id, uid, account_id, statement_date, due_date, total_due_p, min_due_p, credit_limit_p, notices)
                       VALUES(?,?,?,?,?,?,?,?,?)""", (cid, u, c["account_id"], sdate, c["due"], vals["total_due_p"], vals["min_due_p"],
                                                     vals["credit_limit_p"], len(ns)))
        for x in ns:
            sid, _ = ids.source(con, x["raw_message_id"], x["document_id"])
            con.execute("INSERT OR IGNORE INTO card_cycle_source(cycle_id, source_id, role) VALUES(?,?,?)", (cid, sid, x["notice"]))
    return {"notices": len(notices), "cycles": len(cycles), "without_due_date": sum(1 for c in cycles if not c["due"])}
