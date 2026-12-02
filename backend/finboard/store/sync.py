"""Resolve builds the new ledger in TEMP tables that shadow the real ones (same names, so every step's SQL is
unchanged), then `apply` upserts the difference into the real tables: rows whose uid vanished are deleted, changed
rows are updated in place, new rows are inserted. Unchanged rows are not touched, so the write is proportional to what
changed (C12, N7), and `changed_since` tells analytics the earliest date it must recompute."""
import re

from . import schema

PARENTS = {"txn": "id", "trade": "id", "card_cycle": "id"}
CHILDREN = {"txn_source": ("txn_id", "source_id", "role"), "trade_source": ("trade_id", "source_id", "role"),
            "card_cycle_source": ("cycle_id", "source_id")}
LINK_KEY = ("kind", "txn_id", "COALESCE(other_txn_id, 0)", "COALESCE(trade_id, 0)")


def _ddl():
    out = []
    for stmt in re.sub(r"--[^\n]*", "", schema.TABLES).split(";"):
        s = stmt.strip()
        m = re.search(r"CREATE TABLE IF NOT EXISTS (\w+) \(", s)
        if m and m.group(1) in schema.LEDGER:
            s = re.sub(r"\s+REFERENCES \w+\(\w+\)(?: ON DELETE (?:CASCADE|SET NULL))?", "", s)
            out.append(s.replace(f"CREATE TABLE IF NOT EXISTS {m.group(1)} (", f"CREATE TEMP TABLE {m.group(1)} ("))
            continue
        m = re.search(r"CREATE (UNIQUE )?INDEX IF NOT EXISTS (\w+) ON (\w+)\(", s)
        if m and m.group(3) in schema.LEDGER:
            out.append(s.replace(f"INDEX IF NOT EXISTS {m.group(2)}", f"INDEX temp.{m.group(2)}"))
    # the real tables cascade through foreign keys; the shadows do it with triggers
    out += ["""CREATE TEMP TRIGGER txn_gone AFTER DELETE ON txn BEGIN
                 DELETE FROM txn_source WHERE txn_id = old.id;
                 DELETE FROM link WHERE txn_id = old.id OR other_txn_id = old.id; END""",
            """CREATE TEMP TRIGGER trade_gone AFTER DELETE ON trade BEGIN
                 DELETE FROM trade_source WHERE trade_id = old.id; DELETE FROM link WHERE trade_id = old.id; END""",
            """CREATE TEMP TRIGGER cycle_gone AFTER DELETE ON card_cycle BEGIN
                 DELETE FROM card_cycle_source WHERE cycle_id = old.id; END"""]
    return out


def shadow(con):
    drop(con)
    for s in _ddl():
        con.execute(s)


def drop(con):
    for t in schema.LEDGER:
        con.execute(f"DROP TABLE IF EXISTS temp.{t}")


def _cols(con, t):
    return [r[1] for r in con.execute(f"PRAGMA main.table_xinfo({t})") if r[6] == 0]      # hidden=0: not generated


def apply(con):
    """Upsert temp.* into main.*; returns {table: {deleted, upserted, inserted}} and the earliest changed date."""
    stats = {}
    # earliest date whose ledger changed (inserted, updated or deleted txn/trade rows)
    dates = []
    for t, dcol in (("txn", "substr(ts,1,10)"), ("trade", "date")):
        cols = ", ".join(_cols(con, t))
        r = con.execute(f"""SELECT MIN(d) FROM (SELECT {dcol} d FROM (SELECT {cols} FROM temp.{t} EXCEPT SELECT {cols} FROM main.{t})
                            UNION ALL SELECT {dcol} FROM (SELECT {cols} FROM main.{t} EXCEPT SELECT {cols} FROM temp.{t}))""").fetchone()[0]
        if r:
            dates.append(r)
    # stale links and provenance first, then parents (their FKs cascade), then upserts, then new children and links
    key = ", ".join(LINK_KEY)
    n = con.execute(f"DELETE FROM main.link WHERE ({key}) NOT IN (SELECT {key} FROM temp.link)").rowcount
    stats["link"] = {"deleted": n}
    for t, k in CHILDREN.items():
        kk = ", ".join(k)
        stats[t] = {"deleted": con.execute(f"DELETE FROM main.{t} WHERE ({kk}) NOT IN (SELECT {kk} FROM temp.{t})").rowcount}
    for t, pk in PARENTS.items():
        cols = _cols(con, t)
        deleted = con.execute(f"DELETE FROM main.{t} WHERE {pk} NOT IN (SELECT {pk} FROM temp.{t})").rowcount
        if t == "txn":       # a reference moving between rows must not collide on the (account, ref, direction) index
            con.execute("""UPDATE main.txn SET ref = NULL WHERE ref IS NOT NULL AND id IN
                           (SELECT m.id FROM main.txn m JOIN temp.txn n ON n.id = m.id WHERE n.ref IS NOT m.ref)""")
        sets = ", ".join(f"{c}=excluded.{c}" for c in cols if c != pk)
        differ = " OR ".join(f"main.{t}.{c} IS NOT excluded.{c}" for c in cols if c != pk)
        before = con.total_changes
        con.execute(f"""INSERT INTO main.{t}({', '.join(cols)}) SELECT {', '.join(cols)} FROM temp.{t} WHERE true
                        ON CONFLICT({pk}) DO UPDATE SET {sets} WHERE {differ}""")
        stats[t] = {"deleted": deleted, "upserted": con.total_changes - before}
    for t, k in CHILDREN.items():
        cols = ", ".join(_cols(con, t))
        stats[t]["inserted"] = con.execute(f"INSERT OR IGNORE INTO main.{t}({cols}) SELECT {cols} FROM temp.{t}").rowcount
    lcols = [c for c in _cols(con, "link") if c != "id"]
    stats["link"]["inserted"] = con.execute(f"""INSERT INTO main.link({', '.join(lcols)}) SELECT {', '.join(lcols)} FROM temp.link n
                                                WHERE ({key}) NOT IN (SELECT {key} FROM main.link)""").rowcount
    stats["link"]["updated"] = con.execute(f"""UPDATE main.link SET amount_p = (SELECT n.amount_p FROM temp.link n WHERE
                                               (n.kind, n.txn_id, COALESCE(n.other_txn_id,0), COALESCE(n.trade_id,0)) =
                                               (main.link.kind, main.link.txn_id, COALESCE(main.link.other_txn_id,0), COALESCE(main.link.trade_id,0))),
                                               rule = (SELECT n.rule FROM temp.link n WHERE
                                               (n.kind, n.txn_id, COALESCE(n.other_txn_id,0), COALESCE(n.trade_id,0)) =
                                               (main.link.kind, main.link.txn_id, COALESCE(main.link.other_txn_id,0), COALESCE(main.link.trade_id,0)))
                                               WHERE EXISTS (SELECT 1 FROM temp.link n WHERE
                                               (n.kind, n.txn_id, COALESCE(n.other_txn_id,0), COALESCE(n.trade_id,0)) =
                                               (main.link.kind, main.link.txn_id, COALESCE(main.link.other_txn_id,0), COALESCE(main.link.trade_id,0))
                                               AND (n.amount_p IS NOT main.link.amount_p OR n.rule IS NOT main.link.rule))""").rowcount
    changed = sum(v for s in stats.values() for v in s.values())
    return stats, (min(dates) if dates else None), changed
