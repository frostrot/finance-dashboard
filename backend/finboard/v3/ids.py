"""Deterministic ledger identity and the unified provenance key (C12, C13).

uid  = first 13 hex digits of sha1(the row's strongest key); id = the same digits as an integer (52 bits, safe in
JavaScript). A row keeps its uid while its key is unchanged, so links, provenance and URLs survive every resolve.
source = one row per provenance key (raw:<ref>, doc:<doc_key>#<line>, manual:<id>, txn:<uid>, config:<rule>)."""
import hashlib

_seq = {}


def reset():
    """Start of a resolve: sequence numbers for identical keys restart (same input -> same uids)."""
    _seq.clear()


def uid(*parts):
    """Deterministic uid; identical keys within one resolve get #1, #2 ... in processing order."""
    base = "\x1f".join("" if p is None else str(p) for p in parts)
    n = _seq.get(base, 0)
    _seq[base] = n + 1
    if n:
        base += f"\x1f#{n}"
    return hashlib.sha1(base.encode()).hexdigest()[:13]


def as_int(u):
    return int(u, 16)


def raw_ref(con, raw_id):
    r = con.execute("SELECT ref FROM raw_message WHERE id=?", (raw_id,)).fetchone()
    return r[0] if r else None


def doc_key(con, doc_id):
    r = con.execute("SELECT doc_key FROM document WHERE id=?", (doc_id,)).fetchone()
    return r[0] if r else None


def source(con, raw_message_id=None, document_id=None, line=None, manual_entry_id=None, txn_uid=None, rule=None):
    """Get-or-create the provenance source row for exactly one origin; returns (source_id, key)."""
    if raw_message_id is not None:
        key, kind = f"raw:{raw_ref(con, raw_message_id)}", "raw_message"
    elif document_id is not None:
        key, kind = f"doc:{doc_key(con, document_id)}" + ("" if line is None else f"#{line}"), "document"
    elif manual_entry_id is not None:
        key, kind = f"manual:{manual_entry_id}", "manual_entry"
    elif txn_uid is not None:
        key, kind = f"txn:{txn_uid}", "txn"
    else:
        key, kind = f"config:{rule or 'unknown'}", "config"
    r = con.execute("SELECT id FROM source WHERE key=?", (key,)).fetchone()
    if r:
        return r[0], key
    cur = con.execute("""INSERT INTO source(key, kind, raw_message_id, document_id, line, manual_entry_id, txn_uid, rule)
                         VALUES(?,?,?,?,?,?,?,?)""", (key, kind, raw_message_id, document_id, None if line is None else str(line),
                                                     manual_entry_id, txn_uid, rule))
    return cur.lastrowid, key
