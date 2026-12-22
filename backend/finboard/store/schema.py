"""DDL: tables, indexes, views and the default category tree. The contract is docs/SCHEMA.md.

Layers (rebuild keeps S, D and C; replays sources into F; resolve recomputes L inside one transaction):
  S sources     raw_message, document, manual_entry, state, runs, snapshot
  D dimensions  institution, account, account_alias, instrument, instrument_alias, category, merchant, merchant_alias,
                source (unified provenance key: a message, a document line, a manual entry, a txn, a config rule)
  F facts       txn_fact, evidence, nach, balance, card_cycle, valuation, epf_entry, holding_snapshot, mandate,
                mf_failed, unparsed
  L ledger      txn, trade, txn_source, trade_source, link
  A analytics   networth_daily (the schema defines it; analytics writes it)
  C cache       price, fx, split_event
Money: INTEGER paise in *_p columns, in tables and views alike (convert to rupees once, at the API boundary).
Ledger ids are deterministic (`uid` = hash of the row's strongest key; `id` = the same hash as a 52-bit integer), so
unchanged rows keep their id across resolves and rebuilds.
"""
VERSION = 3

FACTS = ["txn_fact", "evidence", "nach", "balance", "card_notice", "valuation", "epf_entry", "holding_snapshot",
         "mandate", "mf_failed", "unparsed"]
LEDGER = ["link", "txn_source", "trade_source", "card_cycle_source", "card_cycle", "txn", "trade"]


def _ts(c):
    return (f"CHECK (length({c}) = 19 AND {c} GLOB "
            "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]')")


def _d(c):
    return f"CHECK ({c} IS NULL OR (length({c}) = 10 AND {c} GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'))"


TABLES = f"""
-- ============================================================ S: sources (never deleted by rebuild)
CREATE TABLE IF NOT EXISTS raw_message (
    id INTEGER PRIMARY KEY,
    ref TEXT NOT NULL UNIQUE,              -- opaque: email Message-ID; SMS sms:<Messages guid> (older rows: sms:<rowid>)
    channel TEXT NOT NULL CHECK (channel IN ('email','sms')),
    mailbox TEXT, received TEXT NOT NULL {_ts('received')}, sender TEXT, subject TEXT, body TEXT NOT NULL,
    captured TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS raw_message_sender ON raw_message(sender);
CREATE INDEX IF NOT EXISTS raw_message_received ON raw_message(received);

CREATE TABLE IF NOT EXISTS document (
    id INTEGER PRIMARY KEY,
    doc_key TEXT NOT NULL UNIQUE,          -- file name / content hash: identity of the document
    kind TEXT NOT NULL CHECK (kind IN ('bank_statement','card_statement','cas_mf','cas_demat','exchange','tradebook',
                                       'epf_passbook','nps_statement','ppf_statement','rta_statement','bank_balance')),
    file_name TEXT, sha1 TEXT, received TEXT, sender TEXT, subject TEXT,
    account_id INTEGER REFERENCES account(id),
    platform TEXT, date_from TEXT {_d('date_from')}, date_to TEXT {_d('date_to')},
    payload TEXT NOT NULL,                 -- parsed content (JSON): rebuild never needs the PDF or its password
    added TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS document_kind ON document(kind, date_to);

CREATE TABLE IF NOT EXISTS manual_entry (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('balance','trade','valuation')),
    account_id INTEGER REFERENCES account(id), instrument_id INTEGER REFERENCES instrument(id),
    as_of TEXT NOT NULL {_ts('as_of')}, amount_p INTEGER, units REAL, note TEXT, added TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT);   -- sync cursors and ledger_version only
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, job TEXT, started TEXT, finished TEXT, ok INTEGER, detail TEXT);
-- the valuation as seen on that day (that day's prices and balances): not reproducible later, so kept
CREATE TABLE IF NOT EXISTS snapshot (date TEXT PRIMARY KEY {_d('date')}, json TEXT NOT NULL);

-- ============================================================ D: dimensions (stable ids, upserted by natural key)
CREATE TABLE IF NOT EXISTS institution (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'other'     -- bank broker amc rta exchange govt wallet crypto_exchange p2p other
);
CREATE TABLE IF NOT EXISTS institution_alias (   -- canonical slug ('idfc first') and any spelling -> institution
    alias TEXT PRIMARY KEY, institution_id INTEGER NOT NULL REFERENCES institution(id)
);
CREATE TABLE IF NOT EXISTS account (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,              -- bank:axis:1234, card:idfc first:1234, platform:zerodha coin
    institution_id INTEGER REFERENCES institution(id),
    type TEXT NOT NULL CHECK (type IN ('bank','card','wallet','demat','broker','mf_platform','epf','nps','ppf','crypto','p2p','loan','other')),
    name TEXT NOT NULL, last4 TEXT,
    owner TEXT NOT NULL DEFAULT 'self' CHECK (owner IN ('self','family')),   -- config accounts.owners
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed','unconfirmed')),  -- seen only in a few alerts: unconfirmed
    included INTEGER NOT NULL DEFAULT 1,   -- counts in totals: confirmed, and self (or family when config household=true)
    currency TEXT NOT NULL DEFAULT 'INR', opened TEXT, closed TEXT,
    investor TEXT                          -- whose holdings: NULL = the user; another person's name (core/investors.py)
);
CREATE INDEX IF NOT EXISTS account_type ON account(type);
CREATE TABLE IF NOT EXISTS account_alias (alias TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES account(id));

CREATE TABLE IF NOT EXISTS instrument (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,              -- ISIN when known at creation, else amfi:<code>, else <asset class>:<name>
    name TEXT NOT NULL,                    -- display name (identity is the key; names resolve via instrument_alias)
    asset_class TEXT NOT NULL,             -- Mutual Funds, Stocks, US Stocks, Crypto, Gold, PPF, EPF, NPS, P2P Lending, Unlisted
    sub_class TEXT,                        -- equity debt hybrid gold international crypto retirement other
    isin TEXT, amfi_code TEXT, symbol TEXT,
    provider TEXT,                         -- mfapi yahoo yahoo_usd crypto ibja ppf epf cost manual
    currency TEXT NOT NULL DEFAULT 'INR',
    liquid INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS instrument_isin ON instrument(isin) WHERE isin IS NOT NULL AND isin <> '';
CREATE INDEX IF NOT EXISTS instrument_amfi ON instrument(amfi_code);
CREATE TABLE IF NOT EXISTS instrument_alias (
    alias TEXT PRIMARY KEY, instrument_id INTEGER NOT NULL REFERENCES instrument(id),
    kind TEXT NOT NULL DEFAULT 'name'      -- isin amfi symbol name
);

CREATE TABLE IF NOT EXISTS category (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    parent_id INTEGER REFERENCES category(id),   -- NULL = a group; groups and categories are separate namespaces
    kind TEXT NOT NULL CHECK (kind IN ('spend','income','refund','investment','redemption','card_payment','transfer')),
    essential INTEGER NOT NULL DEFAULT 0, sort INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS category_parent_name ON category(COALESCE(parent_id, 0), name);
CREATE TABLE IF NOT EXISTS merchant (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,              -- vpa:<handle> for UPI payees (people stay distinct), else name:<normalised name>
    name TEXT NOT NULL,                    -- display name
    kind TEXT NOT NULL DEFAULT 'merchant' CHECK (kind IN ('merchant','person','self','employer','institution')),
    category_id INTEGER REFERENCES category(id), vpa TEXT
);
CREATE TABLE IF NOT EXISTS merchant_alias (alias TEXT PRIMARY KEY, merchant_id INTEGER NOT NULL REFERENCES merchant(id));

-- unified provenance key: every txn_source / trade_source row points at exactly one of these (no nullable FKs)
CREATE TABLE IF NOT EXISTS source (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,              -- raw:<ref> | doc:<doc_key>#<line> | manual:<id> | txn:<uid> | config:<rule>
    kind TEXT NOT NULL CHECK (kind IN ('raw_message','document','manual_entry','txn','config')),
    raw_message_id INTEGER REFERENCES raw_message(id), document_id INTEGER REFERENCES document(id), line TEXT,
    manual_entry_id INTEGER REFERENCES manual_entry(id), txn_uid TEXT, rule TEXT
);

-- ============================================================ F: facts (rebuilt by replaying sources)
-- every observation of a cash movement: an alert (raw_message) or a statement line (document + line)
CREATE TABLE IF NOT EXISTS txn_fact (
    id INTEGER PRIMARY KEY,
    raw_message_id INTEGER REFERENCES raw_message(id), document_id INTEGER REFERENCES document(id), line INTEGER,
    source TEXT NOT NULL CHECK (source IN ('sms','email','card_statement','bank_statement')),
    account_id INTEGER NOT NULL REFERENCES account(id),
    ts TEXT NOT NULL {_ts('ts')}, direction TEXT NOT NULL CHECK (direction IN ('debit','credit')),
    amount_p INTEGER NOT NULL CHECK (amount_p > 0), currency TEXT NOT NULL DEFAULT 'INR', amount_orig REAL,
    merchant_raw TEXT, description TEXT, ref TEXT, balance_after_p INTEGER,
    confirmation INTEGER NOT NULL DEFAULT 0,  -- a 'credited to beneficiary' style confirmation, never a movement of its own
    CHECK ((raw_message_id IS NULL) <> (document_id IS NULL))
);
CREATE INDEX IF NOT EXISTS txn_fact_raw ON txn_fact(raw_message_id);
CREATE INDEX IF NOT EXISTS txn_fact_doc ON txn_fact(document_id);

CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('demat','mf','trade','nps')),   -- trade: broker/exchange mail with a price, or a corporate action (direction Bonus/Split/Demerger, nav = ratio)
    date TEXT NOT NULL {_d('date')}, asset_class TEXT,
    instrument_hint TEXT, isin TEXT, plan TEXT, platform TEXT, demat TEXT,
    direction TEXT,                        -- credit/debit (demat) or Buy/SIP/Sell
    units REAL, amount_p INTEGER, nav REAL, currency TEXT, amount_orig REAL,
    raw_message_id INTEGER REFERENCES raw_message(id), document_id INTEGER REFERENCES document(id),
    instrument_id INTEGER REFERENCES instrument(id),
    status TEXT, note TEXT,                -- set by resolve: matched adjusted added corporate transfer duplicate review unresolved
    CHECK ((raw_message_id IS NULL) <> (document_id IS NULL))
);
CREATE INDEX IF NOT EXISTS evidence_raw ON evidence(raw_message_id);
CREATE INDEX IF NOT EXISTS evidence_status ON evidence(status);

CREATE TABLE IF NOT EXISTS nach (
    id INTEGER PRIMARY KEY, raw_message_id INTEGER NOT NULL REFERENCES raw_message(id),
    date TEXT NOT NULL {_d('date')}, account_id INTEGER NOT NULL REFERENCES account(id), amount_p INTEGER NOT NULL,
    merchant_raw TEXT, returned INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS nach_acct ON nach(account_id, date);

CREATE TABLE IF NOT EXISTS balance (
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES account(id), ts TEXT NOT NULL {_ts('ts')},
    balance_p INTEGER NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('alert','statement','manual')),
    raw_message_id INTEGER REFERENCES raw_message(id), document_id INTEGER REFERENCES document(id),
    manual_entry_id INTEGER REFERENCES manual_entry(id),
    UNIQUE (account_id, ts, kind)
);

-- every card statement notice: the statement mail/SMS/PDF itself, or a reminder about it (one cycle has several)
CREATE TABLE IF NOT EXISTS card_notice (
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES account(id),
    raw_message_id INTEGER REFERENCES raw_message(id), document_id INTEGER REFERENCES document(id),
    received TEXT NOT NULL {_d('received')},           -- date the notice arrived
    notice TEXT NOT NULL CHECK (notice IN ('statement','reminder')),
    statement_date TEXT {_d('statement_date')},         -- as printed, if printed
    due_date TEXT {_d('due_date')}, total_due_p INTEGER, min_due_p INTEGER, credit_limit_p INTEGER,
    revised INTEGER,                                    -- 1: the card restates what is still due on the bill (a reminder)
    CHECK ((raw_message_id IS NULL) <> (document_id IS NULL))
);
CREATE INDEX IF NOT EXISTS card_notice_acct ON card_notice(account_id, received);

CREATE TABLE IF NOT EXISTS valuation (
    id INTEGER PRIMARY KEY, instrument_id INTEGER NOT NULL REFERENCES instrument(id), account_id INTEGER REFERENCES account(id),
    as_of TEXT NOT NULL {_d('as_of')}, units REAL, value_p INTEGER, contributed_p INTEGER,
    kind TEXT NOT NULL CHECK (kind IN ('passbook','sms','statement','interest','manual')),
    raw_message_id INTEGER REFERENCES raw_message(id), document_id INTEGER REFERENCES document(id),
    detail TEXT NOT NULL DEFAULT '',       -- JSON (e.g. NPS units per scheme, EPF member)
    UNIQUE (instrument_id, as_of, kind, detail)
);

CREATE TABLE IF NOT EXISTS epf_entry (
    id INTEGER PRIMARY KEY, member TEXT NOT NULL,                 -- masked member id
    kind TEXT NOT NULL CHECK (kind IN ('contribution','claim','sms','interest')),
    date TEXT NOT NULL {_d('date')}, due_month TEXT, wage_month TEXT,
    wages_p INTEGER, ee_p INTEGER, er_p INTEGER, eps_p INTEGER, balance_p INTEGER, interest_p INTEGER, para TEXT, fy TEXT,
    raw_message_id INTEGER REFERENCES raw_message(id), document_id INTEGER REFERENCES document(id),
    UNIQUE (member, kind, date, due_month, ee_p, er_p)
);

CREATE TABLE IF NOT EXISTS holding_snapshot (
    id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES document(id),
    account_id INTEGER REFERENCES account(id), instrument_id INTEGER REFERENCES instrument(id),
    instrument_hint TEXT, isin TEXT, as_of TEXT NOT NULL {_d('as_of')}, units REAL NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('depository','registrar'))
);
CREATE INDEX IF NOT EXISTS holding_snapshot_asof ON holding_snapshot(as_of);

CREATE TABLE IF NOT EXISTS mandate (
    id INTEGER PRIMARY KEY, raw_message_id INTEGER NOT NULL REFERENCES raw_message(id),
    account_id INTEGER REFERENCES account(id), merchant_id INTEGER REFERENCES merchant(id),
    amount_p INTEGER, date TEXT {_d('date')}
);
CREATE TABLE IF NOT EXISTS mf_failed (
    id INTEGER PRIMARY KEY, raw_message_id INTEGER NOT NULL REFERENCES raw_message(id),
    date TEXT NOT NULL {_d('date')}, fund TEXT, amount_p INTEGER, reason TEXT, platform TEXT
);
CREATE TABLE IF NOT EXISTS unparsed (raw_message_id INTEGER PRIMARY KEY REFERENCES raw_message(id), reason TEXT);

-- ============================================================ L: ledger (recomputed by resolve; ids deterministic)
CREATE TABLE IF NOT EXISTS txn (
    id INTEGER PRIMARY KEY,                -- = uid as a 52-bit integer (JavaScript-safe)
    uid TEXT NOT NULL UNIQUE,              -- hash(account key, primary source key, direction, amount at first sight)
    account_id INTEGER NOT NULL REFERENCES account(id),
    ts TEXT NOT NULL {_ts('ts')}, date TEXT GENERATED ALWAYS AS (substr(ts, 1, 10)) VIRTUAL,
    direction TEXT NOT NULL CHECK (direction IN ('debit','credit')),
    amount_p INTEGER NOT NULL CHECK (amount_p > 0), currency TEXT NOT NULL DEFAULT 'INR', amount_orig REAL,
    merchant_id INTEGER REFERENCES merchant(id), merchant_raw TEXT,
    category_id INTEGER REFERENCES category(id),
    kind TEXT CHECK (kind IN ('spend','income','refund','investment','redemption','card_payment','transfer')),
    rail TEXT CHECK (rail IN ('card','upi','nach','imps','neft','rtgs','atm','cheque','other')),
    ref TEXT, counterparty TEXT, balance_after_p INTEGER, description TEXT,
    origin TEXT NOT NULL CHECK (origin IN ('alert','statement','card_statement','nach_fill'))
);
CREATE UNIQUE INDEX IF NOT EXISTS txn_acct_ref ON txn(account_id, ref, direction) WHERE ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS txn_acct_date ON txn(account_id, ts);
CREATE INDEX IF NOT EXISTS txn_ts ON txn(ts);
CREATE INDEX IF NOT EXISTS txn_merchant ON txn(merchant_id);
CREATE INDEX IF NOT EXISTS txn_category ON txn(category_id);
CREATE INDEX IF NOT EXISTS txn_kind ON txn(kind, ts);

CREATE TABLE IF NOT EXISTS txn_source (
    txn_id INTEGER NOT NULL REFERENCES txn(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES source(id),
    role TEXT NOT NULL CHECK (role IN ('primary','duplicate','confirmed','amount','confirmation','nach')),
    PRIMARY KEY (txn_id, source_id, role)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS txn_source_src ON txn_source(source_id);

CREATE TABLE IF NOT EXISTS trade (
    id INTEGER PRIMARY KEY,                -- = uid as a 52-bit integer
    uid TEXT NOT NULL UNIQUE,              -- hash(origin, creating source key, instrument key, type, sequence)
    account_id INTEGER REFERENCES account(id),                    -- platform account (broker, MF platform, EPFO...)
    instrument_id INTEGER NOT NULL REFERENCES instrument(id),
    date TEXT NOT NULL {_d('date')},
    type TEXT NOT NULL CHECK (type IN ('Buy','SIP','Sell','Bonus','Split','Interest')),
    units REAL NOT NULL, price REAL, amount_p INTEGER NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('document','evidence','alert','inferred','pending','assert','epf','bank_rule','cas_adjust','manual')),
    estimated INTEGER NOT NULL DEFAULT 0,  -- 1 = an estimate (e.g. EPF contribution inferred from a salary credit)
    note TEXT
);
CREATE INDEX IF NOT EXISTS trade_inst_date ON trade(instrument_id, date);
CREATE INDEX IF NOT EXISTS trade_acct ON trade(account_id);
CREATE INDEX IF NOT EXISTS trade_date ON trade(date);

CREATE TABLE IF NOT EXISTS trade_source (
    trade_id INTEGER NOT NULL REFERENCES trade(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES source(id),
    role TEXT NOT NULL CHECK (role IN ('created','confirmed','corrected','repriced','matched')),
    PRIMARY KEY (trade_id, source_id, role)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS trade_source_src ON trade_source(source_id);

-- one row per billing cycle, merged from its notices by resolve (identity: card + due date)
CREATE TABLE IF NOT EXISTS card_cycle (
    id INTEGER PRIMARY KEY,                -- = uid as a 52-bit integer
    uid TEXT UNIQUE,                       -- hash(account key, due date) or hash(account key, 'stmt', statement date); always set by resolve
    account_id INTEGER NOT NULL REFERENCES account(id),
    statement_date TEXT {_d('statement_date')},  -- printed date, else earliest statement notice; NULL if only reminders seen
    due_date TEXT {_d('due_date')},
    total_due_p INTEGER, min_due_p INTEGER, credit_limit_p INTEGER,
    notices INTEGER NOT NULL DEFAULT 0,
    revised_due_p INTEGER,                 -- the card's latest restatement of what is still due on this bill ...
    revised_at TEXT                        -- ... and when it was sent: credits after it settle it
);
CREATE UNIQUE INDEX IF NOT EXISTS card_cycle_due ON card_cycle(account_id, due_date) WHERE due_date IS NOT NULL;
CREATE TABLE IF NOT EXISTS card_cycle_source (
    cycle_id INTEGER NOT NULL REFERENCES card_cycle(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES source(id),
    role TEXT NOT NULL CHECK (role IN ('statement','reminder')),
    PRIMARY KEY (cycle_id, source_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS link (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('card_settlement','own_transfer','family_transfer','investment_funding','redemption_payout','refund')),
    txn_id INTEGER NOT NULL REFERENCES txn(id) ON DELETE CASCADE,
    other_txn_id INTEGER REFERENCES txn(id) ON DELETE CASCADE,
    trade_id INTEGER REFERENCES trade(id) ON DELETE CASCADE,
    amount_p INTEGER, rule TEXT,
    CHECK ((other_txn_id IS NULL) <> (trade_id IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS link_one_txn ON link(kind, txn_id);
CREATE UNIQUE INDEX IF NOT EXISTS link_one_other ON link(kind, other_txn_id) WHERE other_txn_id IS NOT NULL AND kind <> 'refund';
CREATE UNIQUE INDEX IF NOT EXISTS link_one_trade ON link(kind, trade_id) WHERE trade_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS link_other ON link(other_txn_id);
CREATE INDEX IF NOT EXISTS link_trade ON link(trade_id);

-- ============================================================ A: analytics-owned derived tables (written by analytics)
CREATE TABLE IF NOT EXISTS networth_daily (
    date TEXT PRIMARY KEY {_d('date')}, invested_value_p INTEGER, cost_p INTEGER, contributions_p INTEGER, cash_p INTEGER,
    card_outstanding_p INTEGER,
    total_p INTEGER, by_class TEXT          -- JSON {{asset_class: paise}}
);

-- recurring payment streams detected by analytics (analytics/recurring.py via materialize; one owner per metric)
CREATE TABLE IF NOT EXISTS recurring_stream (
    stream_key TEXT PRIMARY KEY,           -- deterministic identity and API id (no surrogate integer id)
    direction TEXT CHECK (direction IN ('debit','credit')),
    type TEXT,                             -- income rent emi insurance subscription bill people investment
    merchant_id INTEGER REFERENCES merchant(id), merchant_label TEXT,
    category_id INTEGER REFERENCES category(id), account_id INTEGER REFERENCES account(id), rail TEXT,
    period TEXT,                           -- weekly monthly bimonthly quarterly half-yearly yearly
    period_days REAL, amount_p INTEGER, last_amount_p INTEGER, amount_change_p INTEGER, count INTEGER,
    first_date TEXT, last_date TEXT, next_date TEXT,
    status TEXT CHECK (status IN ('active','late','stopped')),
    monthly_equiv_p INTEGER, computed_at TEXT
);
CREATE TABLE IF NOT EXISTS recurring_member (
    stream_key TEXT NOT NULL REFERENCES recurring_stream(stream_key) ON DELETE CASCADE,
    txn_uid TEXT NOT NULL,
    PRIMARY KEY (stream_key, txn_uid)
) WITHOUT ROWID;

-- ============================================================ C: market data cache (kept, re-fetchable)
CREATE TABLE IF NOT EXISTS price (
    instrument_id INTEGER NOT NULL REFERENCES instrument(id), date TEXT NOT NULL, price REAL NOT NULL,
    PRIMARY KEY (instrument_id, date)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS fx (pair TEXT NOT NULL, date TEXT NOT NULL, rate REAL NOT NULL, PRIMARY KEY (pair, date)) WITHOUT ROWID;
-- an instrument held at several depository participants: its units per broker per the latest statement (derived by
-- resolve); v_holdings splits the ledger position by these shares
CREATE TABLE IF NOT EXISTS platform_allocation (
    instrument_id INTEGER NOT NULL REFERENCES instrument(id), account_id INTEGER NOT NULL REFERENCES account(id),
    as_of TEXT NOT NULL, units REAL NOT NULL, PRIMARY KEY (instrument_id, account_id)
);
-- feed-to-fill calibration (derived by resolve): where every fill in a stretch differs from the feed by the same factor
-- (a corporate action the feed does not undo: bonus, rights, demerger), the feed is scaled by it inside that stretch
CREATE TABLE IF NOT EXISTS price_factor (
    instrument_id INTEGER NOT NULL REFERENCES instrument(id), date_from TEXT NOT NULL, date_to TEXT NOT NULL,
    factor REAL NOT NULL, fills INTEGER NOT NULL, PRIMARY KEY (instrument_id, date_from)
);
CREATE TABLE IF NOT EXISTS split_event (
    instrument_id INTEGER NOT NULL REFERENCES instrument(id), date TEXT NOT NULL, checked TEXT,
    PRIMARY KEY (instrument_id, date)
);
"""

# (account type, direction) -> allowed kinds (C25). Resolve normalises the unambiguous case (a card debit is spend
# unless it is an investment) and v_kind_violations lists anything else for the Health page.
KIND_MATRIX = {
    ("card", "debit"): ("spend", "investment"),
    ("card", "credit"): ("refund", "card_payment", "income"),
    ("bank", "debit"): ("spend", "investment", "card_payment", "transfer"),
    ("bank", "credit"): ("income", "refund", "redemption", "transfer"),
    ("wallet", "debit"): ("spend", "investment", "card_payment", "transfer"),
    ("wallet", "credit"): ("income", "refund", "redemption", "transfer"),
}
_MATRIX = " UNION ALL ".join(f"SELECT '{t}' t, '{d}' d, '{k}' k" for (t, d), ks in KIND_MATRIX.items() for k in ks)

VIEWS = f"""
DROP VIEW IF EXISTS raw_messages;

DROP VIEW IF EXISTS v_links;
CREATE VIEW v_links AS
SELECT l.id, l.kind, l.txn_id, t.uid txn_uid, a.name txn_account, t.date txn_date, l.other_txn_id, o.uid other_txn_uid,
       b.name other_account, o.date other_date, l.trade_id, tr.uid trade_uid, i.name instrument, l.amount_p, l.rule
FROM link l JOIN txn t ON t.id = l.txn_id JOIN account a ON a.id = t.account_id
LEFT JOIN txn o ON o.id = l.other_txn_id LEFT JOIN account b ON b.id = o.account_id
LEFT JOIN trade tr ON tr.id = l.trade_id LEFT JOIN instrument i ON i.id = tr.instrument_id;

DROP VIEW IF EXISTS v_ledger;
CREATE VIEW v_ledger AS
WITH lk AS (
    SELECT txn_id tid, kind, other_txn_id oid, trade_id FROM link
    UNION ALL SELECT other_txn_id, kind, txn_id, NULL FROM link WHERE other_txn_id IS NOT NULL AND kind <> 'refund'
), lk1 AS (SELECT tid, MIN(kind) kind, MIN(oid) oid, MIN(trade_id) trade_id FROM lk GROUP BY tid),
rf AS (SELECT other_txn_id tid, SUM(amount_p) refunded_p FROM link WHERE kind = 'refund' GROUP BY other_txn_id)
SELECT t.id, t.uid, t.ts, t.date, substr(t.ts, 1, 7) month,
       t.account_id, a.key account_key, a.name account, a.type account_type, a.owner, a.status account_status, a.included, ins.name institution,
       t.direction, t.amount_p, (CASE t.direction WHEN 'credit' THEN 1 ELSE -1 END) * t.amount_p signed_amount_p,
       t.currency, t.amount_orig, t.kind,
       t.category_id, c.name category, g.id category_group_id, g.name category_group, COALESCE(g.essential, 0) essential,
       t.merchant_id, m.key merchant_key, m.name merchant, m.kind merchant_kind, t.merchant_raw,
       t.rail, t.ref, t.counterparty, t.balance_after_p, t.description, t.origin,
       lk1.kind link_kind, lk1.oid linked_txn_id, lk1.trade_id linked_trade_id, COALESCE(rf.refunded_p, 0) refunded_p,
       CASE WHEN t.kind IN ('card_payment','transfer') OR lk1.kind IN ('card_settlement','own_transfer') THEN 1 ELSE 0 END internal,
       (SELECT COUNT(*) FROM txn_source s WHERE s.txn_id = t.id) sources,
       -- the statement date of the card statement that bills this row: its cycle, whatever its own date says
       (SELECT MIN(d.date_to) FROM txn_source x JOIN source s ON s.id = x.source_id JOIN document d ON d.id = s.document_id
        WHERE x.txn_id = t.id AND d.kind = 'card_statement' AND json_extract(d.payload, '$.total_due') IS NOT NULL) billed_on
FROM txn t JOIN account a ON a.id = t.account_id LEFT JOIN institution ins ON ins.id = a.institution_id
LEFT JOIN category c ON c.id = t.category_id LEFT JOIN category g ON g.id = c.parent_id
LEFT JOIN merchant m ON m.id = t.merchant_id LEFT JOIN lk1 ON lk1.tid = t.id LEFT JOIN rf ON rf.tid = t.id;

DROP VIEW IF EXISTS v_spending;
CREATE VIEW v_spending AS
SELECT id, uid, date, month, account_id, account, category_group_id, category_group, category_id, category, merchant_id, merchant,
       CASE WHEN kind = 'refund' THEN -amount_p ELSE amount_p END amount_p, rail, essential
FROM v_ledger WHERE kind IN ('spend','refund') AND internal = 0 AND included = 1;

DROP VIEW IF EXISTS v_trades;
CREATE VIEW v_trades AS
SELECT t.id, t.uid, t.date, t.instrument_id, i.key instrument_key, i.name instrument, i.asset_class, i.sub_class, i.isin,
       t.account_id, a.key platform_key, a.name platform, a.owner, a.included, a.investor, t.type, t.units,
       CASE WHEN t.type = 'Sell' THEN -t.units WHEN t.type = 'Interest' THEN 0 ELSE t.units END signed_units,
       t.price, t.amount_p, t.origin, t.estimated, t.note,
       (SELECT MIN(l.txn_id) FROM link l WHERE l.trade_id = t.id AND l.kind IN ('investment_funding','redemption_payout')) funded_by_txn_id,
       (SELECT COUNT(*) FROM trade_source s WHERE s.trade_id = t.id) sources
FROM trade t JOIN instrument i ON i.id = t.instrument_id LEFT JOIN account a ON a.id = t.account_id;

DROP VIEW IF EXISTS v_prices;
CREATE VIEW v_prices AS
SELECT p.instrument_id, i.key instrument_key, i.name instrument, p.date,
       p.price * COALESCE((SELECT f.factor FROM price_factor f WHERE f.instrument_id = p.instrument_id
                           AND p.date BETWEEN f.date_from AND f.date_to), 1.0) price,
       p.price feed_price
FROM price p JOIN instrument i ON i.id = p.instrument_id;

DROP VIEW IF EXISTS v_holdings;
CREATE VIEW v_holdings AS
-- units per (account, instrument); an instrument one person holds at several brokers is split by that person's
-- depository statement (platform_allocation), never mixing two people's units (core/investors.py)
WITH raw AS (SELECT account_id, instrument_id, COALESCE(investor, '') inv, SUM(signed_units) units FROM v_trades
             GROUP BY account_id, instrument_id, COALESCE(investor, '')),
alloc AS (SELECT p.instrument_id, p.account_id, COALESCE(a.investor, '') inv, p.units FROM platform_allocation p JOIN account a ON a.id = p.account_id),
tot AS (SELECT instrument_id, inv, SUM(units) units FROM raw GROUP BY instrument_id, inv),
share AS (SELECT instrument_id, account_id, inv, units * 1.0 / SUM(units) OVER (PARTITION BY instrument_id, inv) w FROM alloc),
pos AS (
    SELECT r.account_id, r.instrument_id, r.units FROM raw r
    WHERE NOT EXISTS (SELECT 1 FROM alloc x WHERE x.instrument_id = r.instrument_id AND x.inv = r.inv)
    UNION ALL SELECT s.account_id, s.instrument_id, tot.units * s.w FROM share s JOIN tot ON tot.instrument_id = s.instrument_id AND tot.inv = s.inv
),
lp AS (SELECT instrument_id, MAX(date) d FROM price GROUP BY instrument_id)
SELECT pos.account_id, a.key account_key, a.name platform, pos.instrument_id, i.key instrument_key, i.name instrument, i.asset_class,
       i.sub_class, ROUND(pos.units, 6) units, p.price last_price, lp.d price_date, i.liquid
FROM pos JOIN instrument i ON i.id = pos.instrument_id LEFT JOIN account a ON a.id = pos.account_id
LEFT JOIN lp ON lp.instrument_id = pos.instrument_id LEFT JOIN price p ON p.instrument_id = lp.instrument_id AND p.date = lp.d
WHERE pos.units > 1e-6;

DROP VIEW IF EXISTS v_valuations;
CREATE VIEW v_valuations AS
SELECT v.instrument_id, i.key instrument_key, i.name instrument, i.asset_class, v.account_id, a.name platform, v.as_of, v.units,
       v.value_p, v.contributed_p, v.kind, v.detail
FROM valuation v JOIN instrument i ON i.id = v.instrument_id LEFT JOIN account a ON a.id = v.account_id;
DROP VIEW IF EXISTS v_epf_transfers;
CREATE VIEW v_epf_transfers AS
SELECT DISTINCT c.member, c.date, COALESCE(c.ee_p, 0) + COALESCE(c.er_p, 0) amount_p
FROM epf_entry c
WHERE c.kind = 'claim' AND EXISTS (SELECT 1 FROM epf_entry x WHERE x.kind = 'contribution' AND x.member <> c.member AND x.date > c.date);
DROP VIEW IF EXISTS v_epf_contributions;
CREATE VIEW v_epf_contributions AS
SELECT DISTINCT member, date, due_month, COALESCE(ee_p, 0) + COALESCE(er_p, 0) amount_p
FROM epf_entry WHERE kind = 'contribution' AND COALESCE(ee_p, 0) + COALESCE(er_p, 0) > 0;

DROP VIEW IF EXISTS v_card_cycles;
CREATE VIEW v_card_cycles AS
WITH c0 AS (                -- a cycle known only from reminders starts card_due_days (20) before its due date
    SELECT cc.*, COALESCE(cc.statement_date, date(cc.due_date, '-20 day')) start_date FROM card_cycle cc
), cyc AS (
    SELECT c0.*, (SELECT MIN(n.start_date) FROM c0 n WHERE n.account_id = c0.account_id AND n.start_date > c0.start_date) next_date
    FROM c0
), pay AS (                 -- card-side payment credits after the statement, up to the next statement
    SELECT cyc.id cid, t.id tid, t.amount_p, t.date FROM cyc JOIN txn t ON t.account_id = cyc.account_id AND t.direction = 'credit'
         AND t.kind = 'card_payment' AND t.date > cyc.start_date AND t.date <= COALESCE(cyc.next_date, '9999')
), paid AS (
    SELECT pay.cid, SUM(pay.amount_p) paid_p, MAX(pay.date) paid_date, COUNT(*) payments, COUNT(l.id) linked_payments,
           GROUP_CONCAT(DISTINCT ba.name) paid_from
    FROM pay LEFT JOIN link l ON l.kind = 'card_settlement' AND l.other_txn_id = pay.tid
    LEFT JOIN txn bt ON bt.id = l.txn_id LEFT JOIN account ba ON ba.id = bt.account_id
    GROUP BY pay.cid
), rev AS (                 -- every card-side credit (payment, refund, reversal) after the card restated the bill
    SELECT cyc.id cid, SUM(t.amount_p) credited_p FROM cyc JOIN txn t ON t.account_id = cyc.account_id AND t.direction = 'credit'
         AND t.ts > cyc.revised_at AND t.date <= COALESCE(cyc.next_date, '9999')
    WHERE cyc.revised_at IS NOT NULL GROUP BY cyc.id
)
SELECT cyc.id cycle_id, cyc.uid cycle_uid, cyc.account_id, a.key account_key, a.name card, a.owner, a.status account_status, a.included, a.closed,
       cyc.statement_date, cyc.start_date, cyc.notices, cyc.due_date, cyc.total_due_p,
       cyc.min_due_p, cyc.credit_limit_p, COALESCE(paid.paid_p, 0) paid_p, paid.paid_date, COALESCE(paid.payments, 0) payments,
       COALESCE(paid.linked_payments, 0) linked_payments, paid.paid_from, cyc.next_date next_statement_date,
       cyc.revised_due_p, cyc.revised_at, COALESCE(rev.credited_p, 0) credited_since_revised_p,
       CASE WHEN cyc.total_due_p IS NULL THEN 'unknown'
            WHEN cyc.revised_due_p IS NOT NULL AND COALESCE(rev.credited_p, 0) >= cyc.revised_due_p THEN 'paid'
            WHEN cyc.total_due_p <= 0 OR COALESCE(paid.paid_p, 0) >= cyc.total_due_p THEN 'paid'
            WHEN COALESCE(paid.paid_p, 0) > 0 THEN 'partial'
            WHEN cyc.next_date IS NOT NULL THEN 'unknown'
            WHEN cyc.due_date IS NOT NULL AND cyc.due_date < date('now', 'localtime') THEN 'unpaid'
            ELSE 'open' END status
FROM cyc JOIN account a ON a.id = cyc.account_id LEFT JOIN paid ON paid.cid = cyc.id LEFT JOIN rev ON rev.cid = cyc.id;

DROP VIEW IF EXISTS v_link_coverage;
CREATE VIEW v_link_coverage AS
SELECT 'card_settlement (card side)' kind, COUNT(*) eligible,
       COALESCE(SUM(EXISTS (SELECT 1 FROM link l WHERE l.kind = 'card_settlement' AND l.other_txn_id = t.id)), 0) linked
FROM txn t JOIN account a ON a.id = t.account_id WHERE a.type = 'card' AND t.direction = 'credit' AND t.kind = 'card_payment'
UNION ALL
SELECT 'card_settlement (bank side)', COUNT(*), COALESCE(SUM(EXISTS (SELECT 1 FROM link l WHERE l.kind = 'card_settlement' AND l.txn_id = t.id)), 0)
FROM txn t JOIN account a ON a.id = t.account_id WHERE a.type IN ('bank','wallet') AND t.direction = 'debit' AND t.kind = 'card_payment'
UNION ALL
SELECT 'investment_funding', COUNT(*), COALESCE(SUM(EXISTS (SELECT 1 FROM link l WHERE l.kind = 'investment_funding' AND l.txn_id = t.id)), 0)
FROM txn t JOIN account a ON a.id = t.account_id WHERE a.type IN ('bank','wallet') AND t.direction = 'debit' AND t.kind = 'investment'
UNION ALL
SELECT 'redemption_payout', COUNT(*), COALESCE(SUM(EXISTS (SELECT 1 FROM link l WHERE l.kind = 'redemption_payout' AND l.txn_id = t.id)), 0)
FROM txn t WHERE t.direction = 'credit' AND t.kind = 'redemption'
UNION ALL
SELECT 'own_transfer', COUNT(*), COALESCE(SUM(EXISTS (SELECT 1 FROM link l WHERE l.kind IN ('own_transfer','family_transfer')
       AND (l.txn_id = t.id OR l.other_txn_id = t.id))), 0)
FROM txn t WHERE t.kind = 'transfer'
UNION ALL
SELECT 'refund', COUNT(*), COALESCE(SUM(EXISTS (SELECT 1 FROM link l WHERE l.kind = 'refund' AND l.txn_id = t.id)), 0)
FROM txn t WHERE t.kind = 'refund';

DROP VIEW IF EXISTS v_kind_violations;
CREATE VIEW v_kind_violations AS
WITH m AS ({_MATRIX})
SELECT t.id, t.uid, t.date, a.name account, a.type account_type, t.direction, t.kind, t.amount_p, t.merchant_raw
FROM txn t JOIN account a ON a.id = t.account_id
WHERE a.type IN ('bank','card','wallet') AND NOT EXISTS (SELECT 1 FROM m WHERE m.t = a.type AND m.d = t.direction AND m.k = t.kind);

DROP VIEW IF EXISTS v_balance_history;
CREATE VIEW v_balance_history AS
SELECT b.account_id, a.key account_key, a.name account, a.type, a.owner, a.status, a.included, a.closed, b.ts, b.balance_p, b.kind,
       b.document_id, d.kind document_kind, d.date_from document_from, d.date_to document_to
FROM balance b JOIN account a ON a.id = b.account_id LEFT JOIN document d ON d.id = b.document_id;

DROP VIEW IF EXISTS v_balances;
CREATE VIEW v_balances AS
SELECT account_id, account_key, account, type, owner, status, included, closed, balance_p, ts as_of, kind FROM (
    SELECT h.*, ROW_NUMBER() OVER (PARTITION BY account_id ORDER BY ts DESC,
           CASE kind WHEN 'statement' THEN 0 WHEN 'manual' THEN 1 ELSE 2 END) rn FROM v_balance_history h
) WHERE rn = 1;

DROP VIEW IF EXISTS v_month_coverage;
CREATE VIEW v_month_coverage AS
WITH RECURSIVE span AS (
    SELECT account_id, MIN(substr(ts, 1, 7)) m0, MAX(substr(ts, 1, 7)) m1 FROM txn GROUP BY account_id
), months(account_id, month, m1) AS (
    SELECT account_id, m0, m1 FROM span
    UNION ALL SELECT account_id, strftime('%Y-%m', month || '-01', '+1 month'), m1 FROM months WHERE month < m1
), cnt AS (
    SELECT account_id, substr(ts, 1, 7) month, COUNT(*) n_rows,
           SUM(origin = 'alert') alert_rows, SUM(origin IN ('statement','card_statement')) statement_rows
    FROM txn GROUP BY 1, 2
), cov AS (
    SELECT DISTINCT d.account_id, m.month FROM document d JOIN months m ON m.account_id = d.account_id
    WHERE d.kind IN ('bank_statement','card_statement') AND d.date_from <= m.month || '-31' AND d.date_to >= m.month || '-01'
)
SELECT m.account_id, a.key account_key, a.name account, m.month, COALESCE(c.n_rows, 0) rows,
       CASE WHEN cov.month IS NULL THEN 0 ELSE 1 END statement_covered,
       COALESCE(c.alert_rows, 0) alert_rows, COALESCE(c.statement_rows, 0) statement_rows,
       CASE WHEN COALESCE(c.n_rows, 0) = 0 THEN 1 ELSE 0 END gap
FROM months m JOIN account a ON a.id = m.account_id LEFT JOIN cnt c ON c.account_id = m.account_id AND c.month = m.month
LEFT JOIN cov ON cov.account_id = m.account_id AND cov.month = m.month;

DROP VIEW IF EXISTS v_provenance;
CREATE VIEW v_provenance AS
SELECT 'txn' entity, t.id entity_id, t.uid entity_uid, s.role, so.kind source_kind, so.key source_key,
       COALESCE(r.channel, d.kind) channel, so.raw_message_id, so.document_id, so.line, r.ref,
       COALESCE(r.received, d.received) received, COALESCE(r.sender, d.sender) sender, COALESCE(r.subject, d.subject) subject,
       d.file_name, so.rule, COALESCE(r.captured, d.added) stored
FROM txn_source s JOIN txn t ON t.id = s.txn_id JOIN source so ON so.id = s.source_id
LEFT JOIN raw_message r ON r.id = so.raw_message_id LEFT JOIN document d ON d.id = so.document_id
UNION ALL
SELECT 'trade', t.id, t.uid, s.role, so.kind, so.key, COALESCE(r.channel, d.kind), so.raw_message_id, so.document_id, so.line, r.ref,
       COALESCE(r.received, d.received), COALESCE(r.sender, d.sender), COALESCE(r.subject, d.subject), d.file_name, so.rule,
       COALESCE(r.captured, d.added)
FROM trade_source s JOIN trade t ON t.id = s.trade_id JOIN source so ON so.id = s.source_id
LEFT JOIN raw_message r ON r.id = so.raw_message_id LEFT JOIN document d ON d.id = so.document_id;

DROP VIEW IF EXISTS v_holding_statement;
CREATE VIEW v_holding_statement AS
-- what the statements say each person held on a date, one figure per (broker, instrument): two statements of the same
-- demat on the same date (a broker's DP holding statement and the depository's CAS) state one holding, not two;
-- the latest stored statement wins. Rows within one statement still add up (several demats in one CAS).
WITH per_doc AS (
    SELECT h.document_id, COALESCE(json_extract(d.payload, '$.investor'), '') inv, h.scope, h.as_of, h.account_id,
           h.instrument_id, SUM(h.units) units
    FROM holding_snapshot h LEFT JOIN document d ON d.id = h.document_id
    WHERE h.instrument_id IS NOT NULL GROUP BY h.document_id, h.scope, h.as_of, h.account_id, h.instrument_id
), ranked AS (
    SELECT p.*, ROW_NUMBER() OVER (PARTITION BY inv, scope, as_of, COALESCE(account_id, 0), instrument_id
                                   ORDER BY document_id DESC) rn FROM per_doc p
)
SELECT document_id, inv investor, scope, as_of, account_id, instrument_id, units FROM ranked WHERE rn = 1;

DROP VIEW IF EXISTS v_reconciliation;
CREATE VIEW v_reconciliation AS
-- each person's latest statement against that person's ledger only (investor '' = the user; core/investors.py)
WITH hs AS (SELECT h.*, h.investor inv FROM v_holding_statement h),
latest AS (SELECT scope, inv, MAX(as_of) as_of FROM hs GROUP BY scope, inv),
snap AS (
    SELECT h.instrument_id, MIN(h.account_id) account_id, h.scope, h.inv, h.as_of, SUM(h.units) source_units
    FROM hs h JOIN latest l ON l.scope = h.scope AND l.inv = h.inv AND l.as_of = h.as_of
    GROUP BY h.instrument_id, h.scope, h.inv, h.as_of
), led AS (
    SELECT s.instrument_id, s.scope, s.inv,
           ROUND(COALESCE((SELECT SUM(signed_units) FROM v_trades t WHERE t.instrument_id = s.instrument_id AND t.date <= s.as_of
                           AND COALESCE(t.investor, '') = s.inv), 0), 6) ledger_units,
           -- purchases in the last 3 days may be allotted after the statement date (settlement lag)
           ROUND(COALESCE((SELECT SUM(signed_units) FROM v_trades t WHERE t.instrument_id = s.instrument_id
                           AND t.date <= date(s.as_of, '-3 day') AND COALESCE(t.investor, '') = s.inv), 0), 6) settled_units FROM snap s
)
SELECT s.instrument_id, i.key instrument_key, i.name instrument, s.account_id, a.name platform, s.scope, s.as_of, s.source_units,
       led.ledger_units, CASE WHEN ABS(s.source_units - led.ledger_units) < 0.01 THEN 1
                              WHEN ABS(s.source_units - led.settled_units) < 0.01 THEN 1 ELSE 0 END ok,
       CASE WHEN ABS(s.source_units - led.ledger_units) >= 0.01 AND ABS(s.source_units - led.settled_units) < 0.01
            THEN 'matches once in-flight allotments settle' END note,
       NULLIF(s.inv, '') investor
FROM snap s JOIN led ON led.instrument_id = s.instrument_id AND led.scope = s.scope AND led.inv = s.inv
JOIN instrument i ON i.id = s.instrument_id LEFT JOIN account a ON a.id = s.account_id;

DROP VIEW IF EXISTS v_accounts;
CREATE VIEW v_accounts AS
SELECT a.id account_id, a.key account_key, a.name account, a.type, ins.name institution, a.last4, a.owner, a.status, a.included,
       a.closed, (SELECT COUNT(*) FROM txn t WHERE t.account_id = a.id) rows,
       (SELECT COUNT(DISTINCT f.raw_message_id) FROM txn_fact f WHERE f.account_id = a.id) alert_messages,
       (SELECT MIN(substr(ts,1,10)) FROM txn t WHERE t.account_id = a.id) first_date, (SELECT MAX(substr(ts,1,10)) FROM txn t WHERE t.account_id = a.id) last_date
FROM account a LEFT JOIN institution ins ON ins.id = a.institution_id;

DROP VIEW IF EXISTS v_jobs;
CREATE VIEW v_jobs AS
SELECT job, MAX(finished) last_run, (SELECT ok FROM runs r2 WHERE r2.job = r.job ORDER BY id DESC LIMIT 1) last_ok,
       SUM(ok = 0 AND finished >= datetime('now', 'localtime', '-1 day')) failures_24h, COUNT(*) runs
FROM runs r GROUP BY job;

DROP VIEW IF EXISTS v_unparsed;
CREATE VIEW v_unparsed AS
SELECT u.raw_message_id, r.received, r.sender, COALESCE(r.subject, '(SMS)') subject, substr(r.body, 1, 500) snippet,
       u.reason, r.channel, r.mailbox, r.body
FROM unparsed u JOIN raw_message r ON r.id = u.raw_message_id;

DROP VIEW IF EXISTS v_sender_coverage;
CREATE VIEW v_sender_coverage AS
WITH produced AS (
    SELECT raw_message_id FROM txn_fact WHERE raw_message_id IS NOT NULL
    UNION SELECT raw_message_id FROM evidence WHERE raw_message_id IS NOT NULL
    UNION SELECT raw_message_id FROM nach UNION SELECT raw_message_id FROM epf_entry WHERE raw_message_id IS NOT NULL
    UNION SELECT raw_message_id FROM valuation WHERE raw_message_id IS NOT NULL
    UNION SELECT raw_message_id FROM card_notice WHERE raw_message_id IS NOT NULL
    UNION SELECT raw_message_id FROM mf_failed UNION SELECT raw_message_id FROM mandate
)
SELECT r.channel, LOWER(CASE WHEN instr(r.sender, '@') > 0 THEN rtrim(substr(r.sender, instr(r.sender, '@') + 1), '>') ELSE r.sender END) sender,
       COUNT(*) messages, SUM(p.raw_message_id IS NOT NULL) produced, SUM(u.raw_message_id IS NOT NULL) not_understood
FROM raw_message r LEFT JOIN produced p ON p.raw_message_id = r.id LEFT JOIN unparsed u ON u.raw_message_id = r.id
GROUP BY 1, 2;

DROP VIEW IF EXISTS v_networth_daily;
CREATE VIEW v_networth_daily AS SELECT * FROM networth_daily;

DROP VIEW IF EXISTS v_documents;
CREATE VIEW v_documents AS
SELECT kind, MIN(date_from) date_from, MAX(date_to) date_to, COUNT(*) docs,
       SUM(COALESCE(json_array_length(payload, '$.rows'), 0)) rows
FROM document GROUP BY kind, CASE WHEN kind = 'exchange' THEN '' ELSE id END;
"""

# Default category tree: (group, kind, essential, [categories]). config.json analytics.spend_groups / income_groups /
# essential_groups re-parent categories on every resolve: code ships defaults, config carries the person's preferences.
GROUPS = [
    ("Essentials", "spend", 1, ["Rent & Housing", "Groceries", "Bills & Utilities", "Health", "Insurance", "Education", "Fuel", "EMI & Loans"]),
    ("Lifestyle", "spend", 0, ["Food & Dining", "Shopping", "Travel", "Entertainment"]),
    ("People & family", "spend", 0, ["Paid to people", "Family support"]),
    ("Fees & charges", "spend", 0, ["Taxes", "Fees & Charges"]),
    ("Unclassified", "spend", 0, ["Other", "Uncategorised", "Wallets & UPI apps", "Cash"]),
    ("Other spending", "spend", 0, []),
    ("Earned", "income", 0, ["Salary"]),
    ("Investment income", "income", 0, ["Interest & Dividends"]),
    ("From people", "income", 0, ["Received from people"]),
    ("Other income", "income", 0, ["Other income", "Tax refunds"]),
    ("Refunds", "refund", 0, ["Refunds"]),
    ("Investments", "investment", 0, ["Investments", "To investment account"]),
    ("Redemptions", "redemption", 0, ["Investment redemptions"]),
    ("Card payments", "card_payment", 0, ["Card Payments"]),
    ("Own transfers", "transfer", 0, ["Own accounts"]),
]
FALLBACK_GROUP = {"spend": "Other spending", "income": "Other income", "refund": "Refunds", "investment": "Investments",
                  "redemption": "Redemptions", "card_payment": "Card payments", "transfer": "Own transfers"}


def _statements(script):
    """Split a SQL script into complete statements (trigger bodies with inner ';' stay whole)."""
    import sqlite3
    out, buf = [], ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                out.append(buf)
            buf = ""
    if buf.strip():
        out.append(buf)
    return out


ADDED_COLUMNS = [("account", "investor", "TEXT"), ("card_notice", "revised", "INTEGER"),
                 ("card_cycle", "revised_due_p", "INTEGER"), ("card_cycle", "revised_at", "TEXT")]


def missing_columns(con):
    """Columns that TABLES declares but the database lacks: a column added to an existing table without an
    ADDED_COLUMNS entry (CREATE TABLE IF NOT EXISTS skips tables that exist). Empty on a correct upgrade."""
    import sqlite3
    ref = sqlite3.connect(":memory:")
    try:
        for stmt in _statements(TABLES):
            ref.execute(stmt)
        out = []
        for (t,) in ref.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            have = {r[1] for r in con.execute(f"PRAGMA table_info({t})")}
            out += [f"{t}.{r[1]}" for r in ref.execute(f"PRAGMA table_info({t})") if r[1] not in have]
        return out
    finally:
        ref.close()


def fingerprint():
    import hashlib
    import json
    return hashlib.sha1((TABLES + VIEWS + json.dumps(GROUPS) + str(VERSION)).encode()).hexdigest()


def create(con):
    """Create or upgrade the schema, only when it changed, atomically.

    Every process (server, watcher, tick) connects concurrently. Recreating views on every connect made one process drop
    a view while another created or read it ("view already exists", "no such table: v_ledger"). Now: a fingerprint of
    the schema text is stored in schema_meta. When it matches, nothing runs. When it differs, the whole rebuild runs in
    one BEGIN IMMEDIATE transaction (writers queue on it; WAL readers keep seeing the old views until it commits)."""
    fp = fingerprint()

    def current():
        try:
            r = con.execute("SELECT v FROM schema_meta WHERE k='fingerprint'").fetchone()
            return r[0] if r else None
        except Exception:
            return None
    if current() == fp:
        return
    con.execute("BEGIN IMMEDIATE")
    try:
        if current() != fp:                   # another process may have upgraded while we waited for the lock
            con.execute("CREATE TABLE IF NOT EXISTS schema_meta (k TEXT PRIMARY KEY, v TEXT)")
            for stmt in _statements(TABLES):
                con.execute(stmt)
            for table, col, decl in ADDED_COLUMNS:       # columns added after a table existed (CREATE IF NOT EXISTS skips them)
                if col not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            gap = missing_columns(con)          # never commit a half-upgraded schema: roll back, keep the old one
            if gap:
                raise RuntimeError(f"schema upgrade incomplete, rolled back: {', '.join(gap)} declared in TABLES but "
                                   "missing in this database; add them to schema.ADDED_COLUMNS")
            for stmt in _statements(VIEWS):
                con.execute(stmt)
            seed_categories(con)
            con.execute(f"PRAGMA user_version = {VERSION}")
            con.execute("INSERT OR REPLACE INTO schema_meta VALUES('fingerprint', ?)", (fp,))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def seed_categories(con):
    for sort, (group, kind, essential, cats) in enumerate(GROUPS):
        con.execute("INSERT OR IGNORE INTO category(name, parent_id, kind, essential, sort) VALUES(?,?,?,?,?)",
                    (group, None, kind, essential, sort * 100))
        gid = con.execute("SELECT id FROM category WHERE name=? AND parent_id IS NULL", (group,)).fetchone()[0]
        for i, c in enumerate(cats):
            if not con.execute("SELECT 1 FROM category WHERE name=? AND parent_id IS NOT NULL", (c,)).fetchone():
                con.execute("INSERT INTO category(name, parent_id, kind, essential, sort) VALUES(?,?,?,?,?)",
                            (c, gid, kind, 0, sort * 100 + i + 1))
