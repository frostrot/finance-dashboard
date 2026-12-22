"""Card billing cycles from card notices (the statement mail, SMS or PDF, and the reminders about it).

One cycle per (card, due date). The statement email, the "statement sent" SMS and every "bill due by" reminder of
one bill carry the same due date, so they become one cycle with all of them as provenance.
  - A notice without a due date falls back to its statement date (printed, else the date it arrived). It joins the
    cycle of the same card whose due date falls 10..35 days after that, or an undated cycle within 10 days, and
    otherwise starts its own.
  - statement_date = the printed statement date if any notice has one, else the card's usual statement day on or
    before the earliest statement notice's arrival (or due date minus the card's usual gap), else that arrival date.
    Reminders never set it.
  - total / minimum / limit come from the latest statement notice. A reminder only fills gaps: its total (which may
    already show a partial payment) never overrides a statement's.
  - A limit notice ("credit limit ... is revised to INR X") names no bill: it gives the limit of every later cycle whose
    statements don't print one, and never starts a cycle.
  - A revised notice (the card restating what is still due on the bill after a payment, refund or EMI change:
    "Remaining Amount of INR X is due by ...", "Revised total due Rs X") never sets the total; the latest one is the
    cycle's revised_due_p / revised_at (its full send time), and analytics settles billed dues from it. Without a due date
    it belongs to the card's latest cycle that started on or before it; it never starts a cycle.
"""
import datetime as dt

from . import ids

D = dt.date.fromisoformat


def _habits(cycles):
    """Per card, from cycles whose statement date is printed: the usual statement day of month and the usual gap
    from statement to due date (issuers keep both fixed)."""
    from collections import Counter
    out = {}
    for c in cycles:
        for x in c["notices"]:
            if x["statement_date"]:
                h = out.setdefault(c["account_id"], {"day": Counter(), "gap": Counter()})
                h["day"][int(x["statement_date"][8:10])] += 1
                if x["due_date"]:
                    h["gap"][(D(x["due_date"]) - D(x["statement_date"])).days] += 1
    return {k: {"day": v["day"].most_common(1)[0][0] if v["day"] else None,
                "gap": v["gap"].most_common(1)[0][0] if v["gap"] else None} for k, v in out.items()}


def _estimate(h, received, due):
    """Statement date when none is printed: the card's usual statement day on or before the day the notice arrived
    (at most 7 days earlier), else due date minus the card's usual gap, else the arrival date."""
    r = D(received)
    if h and h["day"]:
        for back in range(0, 8):
            d = r - dt.timedelta(days=back)
            if d.day == h["day"]:
                return d.isoformat()
    if h and h["gap"] and due:
        d = D(due) - dt.timedelta(days=h["gap"])
        if dt.timedelta(0) <= r - d <= dt.timedelta(days=10):
            return d.isoformat()
    return received


def build(con):
    notices = [dict(r) for r in con.execute("""SELECT n.*, COALESCE(r.received, n.received || 'T23:59:59') sent FROM card_notice n
                                                LEFT JOIN raw_message r ON r.id = n.raw_message_id ORDER BY n.account_id, n.received, n.id""")]
    limits = [x for x in notices if not x["due_date"] and x["total_due_p"] is None and x["credit_limit_p"] is not None and not x["statement_date"]
              and x["notice"] == "reminder"]                      # "your credit limit is now X": about the card, no bill
    notices = [x for x in notices if x not in limits]
    revised = [x for x in notices if x.get("revised") and not x["due_date"]]
    notices = [x for x in notices if not (x.get("revised") and not x["due_date"])]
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
    for n in revised:                            # undated restatement: the card's latest cycle that started before it
        own = [(min([x["statement_date"] or x["received"] for x in c["notices"] if x["notice"] == "statement"] or
                    [(D(c["due"]) - dt.timedelta(days=20)).isoformat() if c["due"] else "9999"]), c)
               for c in cycles if c["account_id"] == n["account_id"]]
        own = [(a, c) for a, c in own if a <= n["received"]]
        if own:
            max(own, key=lambda x: x[0])[1]["notices"].append(n)
    akey = {r[0]: r[1] for r in con.execute("SELECT id, key FROM account")}
    habit = _habits(cycles)
    begins = lambda c: (D(c["due"]) - dt.timedelta(days=20)).isoformat() if c["due"] else min(x["statement_date"] or x["received"] for x in c["notices"])
    order = sorted(cycles, key=lambda c: (c["account_id"], begins(c)))
    until = {id(a): begins(b) for a, b in zip(order, order[1:]) if a["account_id"] == b["account_id"]}     # when the next bill starts
    for c in cycles:
        ns = c["notices"]
        stm = sorted([x for x in ns if x["notice"] == "statement"], key=lambda x: (x["received"], x["id"]))
        rem = sorted([x for x in ns if x["notice"] == "reminder" and not x.get("revised")], key=lambda x: (x["received"], x["id"]))
        rv = sorted([x for x in ns if x.get("revised") and x["total_due_p"] is not None], key=lambda x: (x["sent"], x["id"]))
        printed = sorted({x["statement_date"] for x in ns if x["statement_date"]})
        sdate = printed[0] if printed else (_estimate(habit.get(c["account_id"]), stm[0]["received"], c["due"]) if stm else None)
        vals = {}
        for col in ("total_due_p", "min_due_p", "credit_limit_p"):
            v = next((x[col] for x in reversed(stm) if x[col] is not None), None)
            if v is None:
                v = next((x[col] for x in reversed(rem) if x[col] is not None), None)
            vals[col] = v
        if vals["credit_limit_p"] is None:              # no statement prints it: the latest change announced before the next one
            vals["credit_limit_p"] = next((x["credit_limit_p"] for x in reversed(limits) if x["account_id"] == c["account_id"]
                                           and x["received"] < until.get(id(c), "9999")), None)
        u = ids.uid("card_cycle", akey[c["account_id"]], c["due"] or f"stmt:{sdate or min(x['received'] for x in ns)}")
        cid = ids.as_int(u)
        con.execute("""INSERT INTO card_cycle(id, uid, account_id, statement_date, due_date, total_due_p, min_due_p, credit_limit_p, notices,
                                              revised_due_p, revised_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (cid, u, c["account_id"], sdate, c["due"], vals["total_due_p"], vals["min_due_p"],
                                                         vals["credit_limit_p"], len(ns), rv[-1]["total_due_p"] if rv else None,
                                                         rv[-1]["sent"] if rv else None))
        for x in ns:
            sid, _ = ids.source(con, x["raw_message_id"], x["document_id"])
            con.execute("INSERT OR IGNORE INTO card_cycle_source(cycle_id, source_id, role) VALUES(?,?,?)", (cid, sid, x["notice"]))
    return {"notices": len(notices), "cycles": len(cycles), "without_due_date": sum(1 for c in cycles if not c["due"])}
