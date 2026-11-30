"""EPFO member passbook PDFs (download from the EPFO member portal: one file per member ID per financial year,
named like ABCDE00000000000001234_2026.pdf). Authoritative for EPF: every monthly contribution (employee + employer
+ pension share), opening/closing balances, and transfers between member IDs when you change employers.

Money moves between member IDs on transfer, so EPF is modelled as ONE asset per UAN: invested = all contributions
ever credited; value = latest authoritative balance. A "DR Claim" that reappears as a transfer-in on a later member ID
is a transfer (ignored); one that doesn't is a withdrawal."""
import datetime as dt
import re

NUM = lambda s: int(s.replace(",", "")) if s and s not in ("N/A", "-") else 0
CONT = re.compile(r"^(\w{3}-\d{4}) (\d{2}-\d{2}-\d{4}) CR Cont\. for Due-Month (\d{6}) ([\d,]+) ([\d,]+) ([\d,]+) ([\d,]+) ([\d,]+)\s*$", re.M)
# layout B: "Apr-2026 01-04-2026 CR 2,14,988 0 25,799 25,799 0" then "202604" on the next line
CONT_B = re.compile(r"^\w{3}-\d{4} (\d{2}-\d{2}-\d{4}) CR ([\d,]+) ([\d,]+) ([\d,]+) ([\d,]+) ([\d,]+)\s*\n(?:Cont\. for the Due-Month\s*\n)?(?:(\S+)\s*\n)?(\d{6})\s*$", re.M)
CLAIM = re.compile(r"^(\w{3}-\d{4}) (\d{2}-\d{2}-\d{4}) DR Claim Against (PARA [\w()]+) ([\d,]+) ([\d,]+) ([\d,]+) ([\d,]+) ([\d,]+)\s*$", re.M)


def is_passbook(text):
    return "EPF Passbook" in text and "Financial Year" in text


def parse(text, fname):
    member = re.search(r"([A-Z]{5}\d{17})", fname) or re.search(r"([A-Z]{5}\d{17})", text)
    mid = member.group(1) if member else "UNKNOWN"
    key = mid[:5] + "…" + mid[-4:]                               # same masked form the SMS parser uses
    fy = re.search(r"Financial Year - (\d{4})-(\d{4})", text)
    ob = re.search(r"OB Int\. Updated upto (\d{2}/\d{2}/\d{4}) ([\d,]+) ([\d,]+) ([\d,]+)", text)
    close = re.search(r"Closing Balance as on (\d{2}/\d{2}/\d{4}) ([\d,]+|N/A) ([\d,]+|N/A) ([\d,]+|N/A)", text)
    printed = re.search(r"Printed On : (\d{2}-\d{2}-\d{4})", text)
    d = lambda s: dt.datetime.strptime(s.replace("/", "-"), "%d-%m-%Y").date().isoformat()
    rows = []
    for m in CONT.finditer(text):                          # layout A (downloaded PDF): "...Due-Month 042026 ..."
        rows.append({"kind": "contribution", "member": key, "date": d(m.group(2)), "wage_month": m.group(1), "due_month": m.group(3),
                     "wages": NUM(m.group(4)), "ee": NUM(m.group(6)), "er": NUM(m.group(7)), "eps": NUM(m.group(8))})
    for m in CONT_B.finditer(text):                        # layout B (portal print view): due month YYYYMM on next line
        ym = m.group(8)
        rows.append({"kind": "contribution", "member": key, "date": d(m.group(1)), "wage_month": None, "due_month": ym[4:] + ym[:4],
                     "wages": NUM(m.group(2)), "ee": NUM(m.group(4)), "er": NUM(m.group(5)), "eps": NUM(m.group(6))})
    for m in CLAIM.finditer(text):
        rows.append({"kind": "claim", "member": key, "date": d(m.group(2)), "para": m.group(3),
                     "ee": NUM(m.group(6)), "er": NUM(m.group(7)), "eps": NUM(m.group(8))})
    balances = []
    if ob:
        balances.append({"member": key, "date": d(ob.group(1)), "balance": NUM(ob.group(2)) + NUM(ob.group(3)), "kind": "opening"})
    if close and printed:
        last = max([r["date"] for r in rows if r["kind"] == "contribution"] or [d(printed.group(1))])
        balances.append({"member": key, "date": min(last, d(printed.group(1))), "balance": NUM(close.group(2)) + NUM(close.group(3)),
                         "kind": "closing", "fy_end": d(close.group(1))})
    return {"member": key, "fy": fy.group(0) if fy else None, "rows": rows, "balances": balances,
            "transfer_in": "TRANSFER IN" in text}


def store(con, parsed, fname):
    con.execute("""CREATE TABLE IF NOT EXISTS epf_passbook (member TEXT, kind TEXT, date TEXT, due_month TEXT, wage_month TEXT,
                   wages REAL, ee REAL, er REAL, eps REAL, para TEXT, source TEXT,
                   PRIMARY KEY (member, kind, date, due_month, ee, er))""")
    for r in parsed["rows"]:
        con.execute("INSERT OR REPLACE INTO epf_passbook VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (r["member"], r["kind"], r["date"], r.get("due_month"), r.get("wage_month"), r.get("wages"),
                     r["ee"], r["er"], r["eps"], r.get("para"), fname))
    for b in parsed["balances"]:
        con.execute("INSERT OR REPLACE INTO epf(source_ref,date,member,balance,contribution,month) VALUES(?,?,?,?,?,?)",
                    (f"passbook:{fname}:{b['kind']}", b["date"], b["member"], b["balance"], None, f"passbook-{b['kind']}"))
    con.commit()
    return {"member": parsed["member"], "fy": parsed["fy"], "contributions": sum(1 for r in parsed["rows"] if r["kind"] == "contribution"),
            "claims": sum(1 for r in parsed["rows"] if r["kind"] == "claim")}
