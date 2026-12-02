"""Storage schema v3 (docs/SCHEMA.md): sources -> facts -> ledger, integer keys, paise, provenance and link rows.

A database is v3 when `PRAGMA user_version` is 3 (`schema.VERSION`). v2 code never imports this package; the v2
entry points delegate here only for a v3 database (see `is_v3`)."""


def is_v3(con) -> bool:
    try:
        return con.execute("PRAGMA user_version").fetchone()[0] == 3
    except Exception:
        return False
