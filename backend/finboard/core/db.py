"""SQLite storage. One file, WAL mode so the dashboard can read while the pipeline writes."""
import sqlite3
from pathlib import Path

from .config import ROOT, DATA
import os
DB_PATH = Path(os.environ.get("FINBOARD_DB") or os.environ.get("FIN_DB") or DATA / "finance.db")

SCHEMA = """
-- Investment ledger: every buy/sell/SIP/bonus/split/interest, from any source.
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,             -- YYYY-MM-DD
    asset_class TEXT NOT NULL,      -- Mutual Funds | Stocks | US Stocks | Crypto | Gold | PPF | Unlisted
    asset TEXT NOT NULL,            -- canonical asset name (key into assets)
    type TEXT NOT NULL,             -- Buy | Sell | SIP | Bonus | Split | Interest
    units REAL NOT NULL,
    price REAL,
    amount REAL NOT NULL,           -- INR
    platform TEXT,                  -- Groww | Zerodha | INDmoney | E-Trade | Precize | CoinDCX ...
    source TEXT NOT NULL,           -- seed_xlsx | gmail:<parser> | cas | manual
    source_ref TEXT,                -- email Message-ID / file name, for dedupe + audit
    UNIQUE(source, source_ref, asset, type, units, amount)
);

-- How to price each asset.
CREATE TABLE IF NOT EXISTS assets (
    asset TEXT PRIMARY KEY,
    asset_class TEXT NOT NULL,
    provider TEXT,                  -- yahoo | yahoo_usd | mfapi | coingecko | ibja | ppf | manual
    symbol TEXT,                    -- provider-specific id
    currency TEXT DEFAULT 'INR'
);

CREATE TABLE IF NOT EXISTS prices (
    asset TEXT NOT NULL,
    date TEXT NOT NULL,
    price REAL NOT NULL,            -- INR per unit
    PRIMARY KEY (asset, date)
);

CREATE TABLE IF NOT EXISTS fx (
    pair TEXT NOT NULL, date TEXT NOT NULL, rate REAL NOT NULL,
    PRIMARY KEY (pair, date)
);

-- Cash-flow side: bank + card transactions.
CREATE TABLE IF NOT EXISTS txns (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,               -- ISO datetime
    account TEXT NOT NULL,          -- e.g. "ICICI Bank xx1234", "Axis CC xx9876"
    account_type TEXT NOT NULL,     -- bank | card
    direction TEXT NOT NULL,        -- debit | credit
    amount REAL NOT NULL,
    merchant TEXT,
    category TEXT,
    kind TEXT,                      -- spend | income | transfer | investment | card_payment | refund
    balance_after REAL,
    raw TEXT,
    source TEXT NOT NULL,
    source_ref TEXT,
    UNIQUE(source_ref, amount, direction)
);

CREATE TABLE IF NOT EXISTS account_balances (
    account TEXT NOT NULL, ts TEXT NOT NULL, balance REAL NOT NULL,
    account_type TEXT NOT NULL, source TEXT,
    PRIMARY KEY (account, ts)
);

-- Daily net-worth snapshots (ground truth going forward).
CREATE TABLE IF NOT EXISTS snapshots (
    date TEXT PRIMARY KEY,
    json TEXT NOT NULL
);

-- Emails we looked at but could not parse: shown on the dashboard so nothing is silently lost.
CREATE TABLE IF NOT EXISTS unparsed (
    source_ref TEXT PRIMARY KEY,
    received TEXT, sender TEXT, subject TEXT, snippet TEXT, reason TEXT
);

CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT);

-- statement rows that no SMS/email alert reported: shows which alert formats the parsers still miss
CREATE TABLE IF NOT EXISTS missed (
    source_ref TEXT PRIMARY KEY, account TEXT, date TEXT, direction TEXT, amount REAL, particulars TEXT
);

-- EPFO passbook updates (per member ID) and annual interest credits
CREATE TABLE IF NOT EXISTS epf (
    source_ref TEXT PRIMARY KEY, date TEXT, member TEXT, balance REAL, contribution REAL, month TEXT,
    interest REAL, fy TEXT
);

-- NACH auto-debit confirmations: used to fill in auto-debits that never got an itemised debit alert
CREATE TABLE IF NOT EXISTS nach (
    source_ref TEXT PRIMARY KEY, date TEXT, account TEXT, amount REAL, merchant TEXT, returned INTEGER DEFAULT 0
);

-- Facts extracted from email (demat movements, MF allotments). Reconciled against `trades`; email wins on disparity.
CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,             -- demat | mf
    date TEXT NOT NULL,
    asset_hint TEXT, isin TEXT, plan TEXT, platform TEXT, demat TEXT,
    direction TEXT,                 -- credit/debit (demat) or Buy/SIP/Sell (mf)
    units REAL, amount REAL, nav REAL,
    mailbox TEXT, source_ref TEXT,
    asset TEXT,                     -- resolved canonical asset
    status TEXT,                    -- NULL pending | matched | adjusted | added | corporate | transfer | review | unresolved
    trade_ids TEXT, note TEXT,
    UNIQUE(source_ref, kind, isin, asset_hint, units, date, direction)
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, job TEXT, started TEXT, finished TEXT, ok INTEGER, detail TEXT
);
"""


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    import re as _re
    con.create_function("REGEXP", 2, lambda p, s: 1 if s and _re.search(p, s, _re.I) else 0)
    con.executescript(SCHEMA)
    for tbl, col, typ in (("trades", "mailbox", "TEXT"), ("txns", "mailbox", "TEXT"), ("txns", "currency", "TEXT"),
                          ("txns", "amount_orig", "REAL"), ("unparsed", "mailbox", "TEXT"), ("txns", "ref", "TEXT")):
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({tbl})")}
        if col not in cols:
            con.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {typ}")
    con.execute("CREATE INDEX IF NOT EXISTS txns_ref ON txns(account, ref)")
    return con


def get_state(con, k, default=None):
    r = con.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def set_state(con, k, v):
    con.execute("INSERT INTO state(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))
