"""Persist parsed records: bank/card txns directly; investment facts as `evidence` (reconciled separately)."""
from .config import load_config
import datetime as dt
import json
import re

from . import parsers
from .db import ROOT


def cfg():
    return load_config()


# ---------------------------------------------------------------- FX for foreign-currency card spends
def fx_rate(con, cur, date):
    if cur == "INR":
        return 1.0
    pair = f"{cur}INR"
    r = con.execute("SELECT rate FROM fx WHERE pair=? AND date<=? ORDER BY date DESC LIMIT 1", (pair, date)).fetchone()
    have = con.execute("SELECT COUNT(*) n FROM fx WHERE pair=?", (pair,)).fetchone()["n"]
    if not have:
        try:
            from ..sources.prices import yahoo_chart
            _, hist = yahoo_chart(f"{cur}INR=X", rng="10y", raw=False)
            con.executemany("INSERT OR REPLACE INTO fx VALUES(?,?,?)", [(pair, d, v) for d, v in hist.items()])
            r = con.execute("SELECT rate FROM fx WHERE pair=? AND date<=? ORDER BY date DESC LIMIT 1", (pair, date)).fetchone()
        except Exception:
            r = None
    return r["rate"] if r else None


# ---------------------------------------------------------------- mutual fund name resolution
def _tokens(s):
    stop = {"fund", "direct", "plan", "growth", "option", "mutual", "regular", "the", "of", "india", "dir", "gr", "g"}
    s = re.sub(r"\b(mid|small|large|multi|flexi|micro)\s*-?\s*cap\b", r"\1cap", s.lower())
    s = s.replace("large & midcap", "largeandmidcap").replace("large and midcap", "largeandmidcap")
    return {w for w in re.findall(r"[a-z0-9]+", s) if w not in stop}


def resolve_mf(con, hint, amfi=None, plan=None):
    """Fund name / AMFI code -> canonical asset. New funds are registered with their AMFI code (plan-aware)."""
    c = cfg()
    if amfi:
        r = con.execute("SELECT asset FROM assets WHERE provider='mfapi' AND symbol=?", (str(amfi),)).fetchone()
        if r:
            return r["asset"]
    for alias, target in c.get("mf_aliases", {}).items():
        if alias.lower() in hint.lower():
            return target
    is_regular = bool(plan and plan.lower().startswith("reg")) or bool(re.search(r"\bregular\b", hint, re.I))
    known = [(r["asset"], r["symbol"]) for r in con.execute("SELECT asset, symbol FROM assets WHERE asset_class='Mutual Funds'")]
    ht = _tokens(hint)
    best, score = None, 0.0
    for k, _ in known:
        if bool(re.search(r"\(Regular\)", k)) != is_regular:
            continue
        kt = _tokens(k)
        s = len(ht & kt) / max(1, len(kt | ht))
        if s > score:
            best, score = k, s
    if best and score >= 0.85:          # near-identical names only; similar schemes (Mid Cap vs Large & Mid Cap) differ by one word
        return best
    # look the scheme up on AMFI (via mfapi) in the right plan
    base = re.sub(r"(?i)\s*[-–]?\s*(direct|regular)\b.*$", "", hint).strip()
    code, name = amfi, None
    if not code:
        try:
            from ..sources.prices import S
            variants = {base, re.sub(r"(?i)\b(mid|small|large|multi|flexi|micro) cap\b", r"\1cap", base),
                        re.sub(r"(?i)\b(mid|small|large|multi|flexi|micro)cap\b", r"\1 Cap", base)}
            res, seen = [], set()
            for q in variants:
                for x in S.get("https://api.mfapi.in/mf/search", params={"q": q}, timeout=20).json():
                    if x["schemeCode"] not in seen:
                        seen.add(x["schemeCode"])
                        res.append(x)
            want = "regular" if is_regular else "direct"
            res = [x for x in res if want in x["schemeName"].lower() and "growth" in x["schemeName"].lower()
                   and not re.search("idcw|dividend|bonus", x["schemeName"], re.I)]
            sim = lambda x: len(_tokens(x["schemeName"]) & ht) / max(1, len(_tokens(x["schemeName"]) | ht))
            res.sort(key=lambda x: -sim(x))
            if res and sim(res[0]) >= 0.5:
                code, name = res[0]["schemeCode"], res[0]["schemeName"]
        except Exception:
            pass
    if code:
        r = con.execute("SELECT asset FROM assets WHERE provider='mfapi' AND symbol=?", (str(code),)).fetchone()
        if r:
            return r["asset"]
    asset = base.title() + (" (Regular)" if is_regular else "")
    con.execute("INSERT OR IGNORE INTO assets(asset,asset_class,provider,symbol) VALUES(?,?,?,?)",
                (asset, "Mutual Funds", "mfapi", str(code or "")))
    return asset


# ---------------------------------------------------------------- store
def store(con, rec, source, source_ref, mailbox=None):
    kind = rec["kind"]
    c = cfg()
    if kind == "noise":
        return "noise"
    if kind == "mf_failed":     # a failed/cancelled MF order: no units; a debit for it is refunded, so it is not an investment
        con.execute("CREATE TABLE IF NOT EXISTS mf_failed (source_ref TEXT, date TEXT, fund TEXT, amount REAL, reason TEXT, platform TEXT,"
                    " PRIMARY KEY (source_ref, fund, amount))")
        con.execute("INSERT OR IGNORE INTO mf_failed VALUES(?,?,?,?,?,?)",
                    (source_ref, rec["date"], rec["fund"], rec["amount"], rec["reason"], rec.get("platform")))
        con.commit()
        return "mf_failed"
    if kind == "epf":
        r = con.execute("INSERT OR IGNORE INTO epf(source_ref,date,member,balance,contribution,month) VALUES(?,?,?,?,?,?)",
                        (source_ref, rec["date"], rec["member"], rec["balance"], rec["contribution"], rec["month"]))
        return "epf" if r.rowcount else "dupes"
    if kind == "epf_interest":
        r = con.execute("INSERT OR IGNORE INTO epf(source_ref,date,member,balance,interest,fy) VALUES(?,?,?,?,?,?)",
                        (source_ref, rec["date"], "(all)", rec["closing_balance"], rec["interest"], rec["fy"]))   # date = when credited
        return "epf" if r.rowcount else "dupes"
    if kind == "mandate":
        cur = json.loads((con.execute("SELECT v FROM state WHERE k='mandates'").fetchone() or {"v": "[]"})["v"])
        if not any(x["merchant"] == rec["merchant"] for x in cur):
            cur.append({k: rec[k] for k in ("merchant", "amount", "card", "date")})
            con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('mandates',?)", (json.dumps(cur),))
        return "mandate"
    if kind == "nach":
        con.execute("INSERT OR IGNORE INTO nach VALUES(?,?,?,?,?,?)",
                    (source_ref, rec["date"], rec["account"], rec["amount"], rec["merchant"], int(rec["returned"])))
        return "nach"
    if kind == "txn":
        cur = rec.get("currency") or "INR"
        amount, orig = rec["amount"], None
        if cur != "INR":
            rate = fx_rate(con, cur, rec["ts"][:10])
            if not rate:
                return "fx_missing"
            orig, amount = rec["amount"], round(rec["amount"] * rate, 2)
        extra = [(r["kind"], r.get("category"), r["pattern"]) for r in c.get("category_rules", [])]
        k, cat = parsers.categorize(rec["direction"], rec.get("merchant"), rec.get("core") or rec.get("info"),
                                    extra, c.get("self_patterns", []))
        acct = c.get("accounts", {}).get("names", {}).get(rec["account"][-4:], rec["account"])
        ref = rec.get("ref") or parsers.txn_ref(rec.get("raw") or rec.get("core") or "")
        # same transaction reported by another channel (email vs SMS).
        # key 1: the network reference (UPI/IMPS RRN, NEFT UTR) -- exact
        if ref and con.execute("SELECT 1 FROM txns WHERE account=? AND ref=? AND direction=?", (acct, ref, rec["direction"])).fetchone():
            return "dupes"
        # key 2 (only when a side has no reference): account + amount + direction within 3 min, or same day if a side
        # has no time of day. Two rows with DIFFERENT references are never twins.
        # Different channels hours apart (an SMS stamped on arrival, an email on sending) are one payment only when both
        # print the same balance afterwards: two real payments of one amount leave different balances.
        # One channel: a bank may send two texts for one debit (one naming the payee, one the balance) with the exact
        # timestamp the bank printed; they are one payment only if exactly one carries a balance, or both carry the same
        # one, or the text is word for word the same (one text delivered twice). Otherwise they are two payments.
        bal = rec.get("balance_after")
        text = (rec.get("core") or "")[:400]
        twin = con.execute("""SELECT id FROM txns WHERE account=? AND amount=? AND direction=?
                              AND (ref IS NULL OR ? IS NULL)
                              AND ((source<>? AND ABS(julianday(ts)-julianday(?)) <= 0.0021)
                                   OR (source<>? AND ABS(julianday(ts)-julianday(?)) <= 0.125 AND balance_after IS NOT NULL AND balance_after=?)
                                   OR (source=? AND ts=? AND (((balance_after IS NULL) <> (? IS NULL)) OR balance_after=? OR raw=?))
                                   OR (source<>? AND substr(ts,1,10)=substr(?,1,10) AND (ts LIKE '%T00:00:00' OR ? LIKE '%T00:00:00')))""",
                           (acct, amount, rec["direction"], ref, source, rec["ts"], source, rec["ts"], bal,
                            source, rec["ts"], bal, bal, text, source, rec["ts"], rec["ts"])).fetchone()
        if twin:
            if ref:
                con.execute("UPDATE txns SET ref=? WHERE id=? AND ref IS NULL", (ref, twin["id"]))
            if bal is not None:            # the balance text of a two-text debit completes the row the payee text created
                con.execute("UPDATE txns SET balance_after=? WHERE id=? AND balance_after IS NULL", (bal, twin["id"]))
            return "dupes"
        # confirmation-style SMS (e.g. NEFT 'credited to beneficiary') and the plain debit SMS describe one transfer
        same_day = con.execute("""SELECT id, raw FROM txns WHERE account=? AND amount=? AND direction=? AND substr(ts,1,10)=substr(?,1,10)""",
                               (acct, amount, rec["direction"], rec["ts"])).fetchall()
        if rec.get("confirmation") and same_day:
            return "dupes"
        if same_day and any("credited to beneficiary" in (x["raw"] or "") for x in same_day):
            return "dupes"
        r = con.execute(
            "INSERT OR IGNORE INTO txns(ts,account,account_type,direction,amount,merchant,category,kind,balance_after,raw,source,source_ref,mailbox,currency,amount_orig,ref)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rec["ts"], acct, rec["account_type"], rec["direction"], amount, rec.get("merchant"), cat, k,
             rec.get("balance_after"), (rec.get("core") or "")[:400], source, source_ref, mailbox, cur, orig, ref))
        if rec.get("balance_after") is not None:
            con.execute("INSERT OR REPLACE INTO account_balances VALUES(?,?,?,?,?)", (acct, rec["ts"], rec["balance_after"], "bank", source))
        return "txns" if r.rowcount else "dupes"

    if kind == "card_statement":
        l4 = rec["last4"]
        if len(l4) < 4:          # Axis prints only the last 2 digits: match a known card of that bank
            k = con.execute("SELECT DISTINCT account FROM txns WHERE account LIKE ? AND account_type='card'",
                            (f"{rec['bank']} CC xx%{l4}",)).fetchall()
            l4 = k[0]["account"][-4:] if len(k) == 1 else l4
        acct = f"{rec['bank']} CC xx{l4}"
        acct = c.get("accounts", {}).get("names", {}).get(rec["last4"], acct)
        con.execute("INSERT OR REPLACE INTO account_balances VALUES(?,?,?,?,?)", (acct, rec["ts"], rec["amount"], "card_statement", source))
        return "statements"

    if kind == "demat":
        r = con.execute("INSERT OR IGNORE INTO evidence(kind,date,asset_hint,isin,demat,direction,units,mailbox,source_ref)"
                        " VALUES('demat',?,?,?,?,?,?,?,?)",
                        (rec["date"], rec["name"], rec["isin"], rec.get("demat"), rec["direction"], rec["units"], mailbox, source_ref))
        return "evidence" if r.rowcount else "dupes"

    if kind == "mf":
        if con.execute("""SELECT 1 FROM evidence WHERE kind='mf' AND source_ref=? AND asset_hint=? AND date=?
                          AND COALESCE(amount,0)=? AND direction=?""",
                       (source_ref, rec["fund"], rec["date"], rec.get("amount") or 0, rec.get("type", "Buy"))).fetchone():
            return "dupes"                 # (the UNIQUE index can't catch rows whose units are NULL)
        r = con.execute("INSERT OR IGNORE INTO evidence(kind,date,asset_hint,plan,platform,direction,units,amount,nav,mailbox,source_ref)"
                        " VALUES('mf',?,?,?,?,?,?,?,?,?,?)",
                        (rec["date"], rec["fund"], rec.get("plan"), rec.get("platform"), rec.get("type", "Buy"),
                         rec.get("units"), rec.get("amount"), rec.get("nav"), mailbox, source_ref))
        return "evidence" if r.rowcount else "dupes"

    if kind == "nps_value":
        cur = con.execute("SELECT v FROM state WHERE k='nps_valuation'").fetchone()
        if not cur or json.loads(cur["v"])["date"] <= rec["date"]:
            con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('nps_valuation',?)", (json.dumps(rec),))
        return "nps_value"

    if kind == "nps":
        asset = f"NPS Tier 1 (PRAN xx{rec['pran'][-4:]})"
        con.execute("INSERT OR IGNORE INTO assets(asset,asset_class,provider,symbol) VALUES(?,?,?,?)", (asset, "NPS", "cost", None))
        r = con.execute("INSERT OR IGNORE INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (rec["date"], "NPS", asset, "Buy", rec["amount"], 1.0, rec["amount"], "NPS (Protean CRA)", "gmail:nps", source_ref, mailbox))
        return "trades" if r.rowcount else "dupes"

    if kind == "trade":          # generic broker mail with explicit price
        cls = rec["asset_class"]
        asset = rec["asset_hint"].upper().replace("NSE:", "").replace("BSE:", "")
        con.execute("INSERT OR IGNORE INTO assets(asset,asset_class,provider,symbol) VALUES(?,?,?,?)",
                    (asset, cls, {"Stocks": "yahoo", "US Stocks": "yahoo_usd", "Crypto": "crypto"}.get(cls, "manual"),
                     {"Stocks": f"{asset}.NS"}.get(cls, asset)))
        price, amount = rec.get("price"), rec.get("amount")
        if rec.get("currency", "INR") != "INR":
            rate = fx_rate(con, rec["currency"], rec["date"]) or 85.0
            price = price * rate if price else None
            amount = amount * rate if amount else None
        if amount is None and price:
            amount = price * rec["units"]
        if price is None and amount and rec["units"]:
            price = amount / rec["units"]
        if price is None and not amount:          # mail gave no price: value at that day's market price, never at 0
            from .reconcile import price_on
            sym = cfg().get("yahoo_overrides", {}).get(asset, f"{asset}-INR") if cls == "Crypto" else None
            price = price_on(con, asset, cls, rec["date"], sym)
            amount = price * rec["units"] if price else 0
        dup = con.execute("""SELECT 1 FROM trades WHERE asset=? AND type=? AND ABS(julianday(date)-julianday(?))<=4
                             AND ABS(units-?) < MIN(0.01, 0.001 * ?) AND COALESCE(source_ref,'')<>?""",     # fractional shares: 0.01 is too coarse
                          (asset, rec["type"], rec["date"], rec["units"], rec["units"], source_ref)).fetchone()
        if dup:
            return "dupes"
        r = con.execute("INSERT OR IGNORE INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (rec["date"], cls, asset, rec["type"], rec["units"], price, amount or 0, rec.get("platform"), "gmail", source_ref, mailbox))
        return "trades" if r.rowcount else "dupes"
    return "ignored"


def seed_cutoff(con):
    r = con.execute("SELECT MAX(date) d FROM trades WHERE source='seed_xlsx'").fetchone()
    return r["d"] or "0000-00-00"


def inv_match(con, txn_id, direction):
    """A bank credit/debit equal (±1%) to a recorded sale/purchase within a week is investment cash flow."""
    t = con.execute("SELECT ts, amount FROM txns WHERE id=?", (txn_id,)).fetchone()
    if t["amount"] < 5000:
        return False
    types = ("Sell",) if direction == "credit" else ("Buy", "SIP")
    return con.execute(f"""SELECT 1 FROM trades WHERE type IN ({",".join("?" * len(types))}) AND ABS(amount - ?) <= 0.01 * ?
                           AND ABS(julianday(date) - julianday(substr(?,1,10))) <= 7 LIMIT 1""",
                       (*types, t["amount"], t["amount"], t["ts"])).fetchone() is not None


def recategorize(con):
    """Re-apply categorisation to every transaction, so rule edits in config.json apply to history too."""
    c = cfg()
    extra = [(r["kind"], r.get("category"), r["pattern"]) for r in c.get("category_rules", [])]
    rows = con.execute("SELECT id, account, direction, merchant, raw, kind, category FROM txns").fetchall()
    n = 0
    for r in rows:
        core = parsers.trim_core(r["raw"])
        k, cat = parsers.categorize(r["direction"], r["merchant"], core, extra, c.get("self_patterns", []))
        if k == "income" and r["direction"] == "credit" and re.search(r"\bCC\b|card", r["account"] or "", re.I):
            # a credit card never receives income: a non-payment credit is a refund or an EMI conversion
            # (the purchase is reversed and re-billed as monthly principal instalments, so it must net out)
            k, cat = "refund", "Refunds"
        if k in ("income", "spend", "transfer") and inv_match(con, r["id"], r["direction"]):
            k, cat = ("redemption", "Investment redemptions") if r["direction"] == "credit" else ("investment", "Investments")
        if (k, cat) != (r["kind"], r["category"]):
            con.execute("UPDATE txns SET kind=?, category=? WHERE id=?", (k, cat, r["id"]))
            n += 1
    con.commit()
    return n


_UNNAMED_OUT = ("Other", "Wallets & UPI apps", "Own accounts")        # debit categories that name no merchant and no person
_UNNAMED_IN = ("Other income", "Own accounts")
# "Paid to people" / "Received from people" are left out on purpose: paying one friend and being paid the same amount by
# another the next day is a coincidence, not a transfer. Payments to yourself are caught by config "self_patterns".


def _not_mine(c=None):
    """Account-label test for accounts config marks as someone else's: accounts.owners {"bank:sbi:1234": "family"}.
    Money from or to such an account is never an own-account transfer."""
    c = c or cfg()
    acc = c.get("accounts") or {}
    names = acc.get("names") or {}
    others = []
    for key, owner in (acc.get("owners") or {}).items():
        if key.startswith("_") or str(owner).lower() in ("self", "me", "mine", "own"):
            continue
        parts = key.split(":")
        last4 = re.sub(r"\D", "", parts[-1])[-4:]
        inst = parts[-2].lower() if len(parts) >= 2 else ""
        if last4:
            others.append((inst, last4, (names.get(last4) or "").lower()))

    def test(account):
        a = (account or "").lower()
        return any((a.endswith(l4) and (not inst or inst in a)) or (nm and a == nm) for inst, l4, nm in others)
    return test


def match_own_transfers(con, window_hours=36, min_amount=1000):
    """Money moved between your own bank accounts is neither spending nor income. A debit from one account and a credit of
    the same amount into ANOTHER account within about a day are one movement, so both sides become 'Own accounts'.
    One-to-one, nearest in time first. Only debits and credits that name no merchant and no person are candidates, so a
    salary, a shop payment or a friend's payment is never swallowed by a coincidence of amounts; accounts config marks as
    someone else's (accounts.owners) never take part."""
    def at(ts):
        return dt.datetime.fromisoformat(ts)
    not_mine = _not_mine()
    rows = [r for r in con.execute("SELECT id, ts, account, direction, amount, kind, category FROM txns WHERE account_type='bank' AND amount>=?",
                                   (min_amount,)).fetchall() if not not_mine(r["account"])]
    outs = [r for r in rows if r["direction"] == "debit" and r["kind"] in ("spend", "transfer") and r["category"] in _UNNAMED_OUT]
    ins = [r for r in rows if r["direction"] == "credit" and r["kind"] in ("income", "transfer") and r["category"] in _UNNAMED_IN]
    pairs = []
    for o in outs:
        for i in ins:
            if i["account"] != o["account"] and abs(i["amount"] - o["amount"]) < 0.5:
                gap = abs((at(i["ts"]) - at(o["ts"])).total_seconds()) / 3600
                if gap <= window_hours:
                    pairs.append((gap, o["id"], i["id"]))
    used, n = set(), 0
    for gap, oid, iid in sorted(pairs):
        if oid in used or iid in used:
            continue
        used.update((oid, iid))
        con.execute("UPDATE txns SET kind='transfer', category='Own accounts' WHERE id IN (?,?)", (oid, iid))
        n += 1
    con.commit()
    return n


_DEPOSIT = re.compile(r"(?:deposit of\s*(?:₹|Rs\.?|INR)\s?([\d,]+(?:\.\d+)?))|(?:(?:₹|Rs\.?|INR)\s?([\d,]+(?:\.\d+)?)\s*deposit)", re.I)
_DEPOSIT_DID_NOT_HAPPEN = re.compile(r"\b(?:fail|declin|reject|revers|refund|cancel|unsuccessful|returned|bounced)", re.I)
_DEPOSIT_NOT_BROKER = re.compile(r"\b(?:fixed|recurring|term|cash|cheque|security|rent(?:al)?)\s+deposit", re.I)
_INVEST_SENDER = re.compile(r"\b(?:securities|broking|stock ?broking|brokers?|wealth|demat|invest\w*|stocks?|trading|capital markets?)\b", re.I)
_INVEST_ACCOUNT = re.compile(r"\b(?:US stocks?|stocks?|trading|demat|brokerage|broking|investment|securities|wallet)\s+account\b|"
                             r"\badd(?:ed)?\s+funds\b|\bfunds?\s+added\b|\bmargin\b", re.I)


def _from_investing_platform(sender, subject, body):
    """By content, not by a list of brokers: a known broker format, or a non-bank sender whose mail is about money put into
    an investing account. A bank's 'deposit' mail (cash, cheque, FD) is about the bank account itself."""
    from .mailclass import sender_text
    hay = sender_text(sender)
    if parsers.institutions.broker_name(hay):
        return True
    if parsers.institutions.detect_bank(hay):
        return False
    if _INVEST_SENDER.search(hay):                 # "Acme Securities", "acmebroking.com", "xyz wealth": generic words, no names
        return True
    return bool(_INVEST_ACCOUNT.search(f"{subject or ''} {(body or '')[:2000]}"))


def match_broker_deposits(con, tolerance=0.01, days=3):
    """'₹50,000 deposit on hold' / 'Deposit of ₹150000 is being processed' (investing platform mail) names the bank debit
    that funded it, even when the bank's own alert names no payee (e.g. a payment-aggregator transfer). Such a debit is
    investment funding, not spending.
    One deposit -> one debit: repeated notices for one deposit ('on hold', then 'processed') count once, each notice
    claims at most one bank debit (nearest date, then nearest amount), and notices for deposits that failed, were
    refunded or cancelled claim nothing."""
    notices = []
    for ts, sender, subject, body in con.execute("SELECT received, sender, subject, body FROM raw_messages WHERE channel='email' AND subject LIKE '%deposit%'"):
        if _DEPOSIT_DID_NOT_HAPPEN.search(subject or "") or _DEPOSIT_NOT_BROKER.search(subject or ""):
            continue
        m = _DEPOSIT.search(subject or "")
        if m and _from_investing_platform(sender, subject, body):
            notices.append((float(next(g for g in m.groups() if g).replace(",", "")), dt.date.fromisoformat(ts[:10])))
    deposits = []                                      # same amount within `days` of the previous notice: the same deposit
    for amt, day in sorted(notices):
        if deposits and deposits[-1][0] == amt and (day - deposits[-1][2]).days <= days:
            deposits[-1][2] = day
            continue
        deposits.append([amt, day, day])
    debits = con.execute("""SELECT id, substr(ts,1,10) d, amount FROM txns WHERE direction='debit' AND account_type='bank' AND kind='spend'
                            AND category IN ('Other','Wallets & UPI apps')""").fetchall()
    pairs = []
    for k, (amt, first, last) in enumerate(deposits):
        for r in debits:
            d = dt.date.fromisoformat(r["d"])
            gap = 0 if first <= d <= last else min(abs((d - first).days), abs((d - last).days))
            if gap <= days and abs(r["amount"] - amt) <= tolerance * amt:
                pairs.append((gap, abs(r["amount"] - amt), k, r["id"]))
    used_dep, used_txn, n = set(), set(), 0
    for gap, diff, k, tid in sorted(pairs):
        if k in used_dep or tid in used_txn:
            continue
        used_dep.add(k)
        used_txn.add(tid)
        con.execute("UPDATE txns SET kind='investment', category='Investments' WHERE id=?", (tid,))
        n += 1
    con.commit()
    return n


def bank_investments(con):
    """Investments only visible as bank flows (e.g. P2P lending): debits -> Buy, credits -> Sell (cost-valued, 1 unit = Rs 1)."""
    out = 0
    # derived rows: rebuilt from the current txns each run. A reparse re-creates txns under new ids, so rows keyed on
    # old ids would otherwise linger and double-count; rows for rules removed from config.json go away too
    con.execute("DELETE FROM trades WHERE source='gmail:bank'")
    for rule in cfg().get("bank_investments", []):
        con.execute("INSERT OR IGNORE INTO assets(asset,asset_class,provider,symbol) VALUES(?,?,?,?)", (rule["asset"], rule["class"], "cost", None))
        held = con.execute("SELECT COALESCE(SUM(CASE WHEN type='Sell' THEN -units ELSE units END),0) u FROM trades WHERE asset=?", (rule["asset"],)).fetchone()["u"]
        rows = con.execute("SELECT * FROM txns WHERE (merchant REGEXP ? OR raw REGEXP ?) AND id NOT IN "
                           "(SELECT CAST(substr(source_ref, 5) AS INT) FROM trades WHERE source='gmail:bank' AND source_ref LIKE 'txn:%') ORDER BY ts",
                           (rule["pattern"], rule["pattern"])).fetchall()
        for t in rows:
            if t["direction"] == "debit":
                typ, units = "Buy", t["amount"]
            else:
                typ, units = "Sell", min(t["amount"], max(held, 0))
            held += units if typ == "Buy" else -units
            con.execute("INSERT INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (t["ts"][:10], rule["class"], rule["asset"], typ, units, t["amount"] / units if units else 1, t["amount"],
                         rule.get("platform", rule["asset"]), "gmail:bank", f"txn:{t['id']}", t["mailbox"]))
            out += 1
    con.commit()
    return out


def dedupe_by_ref(con):
    """One network reference = one transaction. Copies of the same alert (banks sometimes deliver twice) are dropped,
    keeping the most authoritative row: bank statement, then the alert with the exact time."""
    rank = "CASE WHEN source LIKE '%statement%' THEN 0 WHEN source IN ('sms','gmail') THEN 1 ELSE 2 END"
    rows = con.execute(f"""SELECT id FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY account, ref, direction ORDER BY {rank}, id) rn
                                          FROM txns WHERE ref IS NOT NULL) WHERE rn > 1""").fetchall()
    con.executemany("DELETE FROM txns WHERE id=?", [(r["id"],) for r in rows])
    con.commit()
    return len(rows)


def dedupe_statements(con):
    """A card/bank statement line that duplicates an SMS/email alert (same account, same amount, within 3 days) is
    removed; alerts carry the exact time and a cleaner merchant. Statement lines with no alert (deleted mail) stay."""
    rows = con.execute("""SELECT s.id FROM txns s WHERE s.source='statement' AND EXISTS (
                            SELECT 1 FROM txns a WHERE a.source IN ('sms','gmail') AND a.account=s.account
                            AND a.amount=s.amount AND a.direction=s.direction
                            AND ABS(julianday(substr(a.ts,1,10)) - julianday(substr(s.ts,1,10))) <= 3)""").fetchall()
    con.executemany("DELETE FROM txns WHERE id=?", [(r["id"],) for r in rows])
    # near-duplicates: the statement bills the alerted amount plus a fuel surcharge (1%) or forex markup (~3.5%).
    # Keep the alert (exact time, cleaner merchant) but adopt the billed amount from the statement.
    stm = [dict(r) for r in con.execute("SELECT id, ts, account, amount, direction, merchant FROM txns WHERE source='statement'")]
    paired = set()
    tok = lambda m: set(re.findall(r"[A-Z]{3,}", (m or "").upper())) - {"PVT", "LTD", "THE", "AND", "INDIA", "SERVIC", "SERVICES"}
    fixes = 0
    for st in stm:
        cands = con.execute("""SELECT id, amount, merchant FROM txns WHERE source IN ('sms','gmail') AND account=? AND direction=?
                               AND ABS(julianday(substr(ts,1,10)) - julianday(substr(?,1,10))) <= 3
                               AND ABS(amount - ?) <= MAX(0.035 * ?, 15) AND ABS(amount - ?) > 0.009""",
                            (st["account"], st["direction"], st["ts"], st["amount"], st["amount"], st["amount"])).fetchall()
        best = None
        for c in cands:
            if c["id"] in paired:
                continue
            same_name = bool(tok(c["merchant"]) & tok(st["merchant"]))
            if not same_name and abs(c["amount"] - st["amount"]) > 0.005 * st["amount"]:
                continue
            d = abs(c["amount"] - st["amount"]) - (1000 if same_name else 0)
            if best is None or d < best[0]:
                best = (d, c)
        if best:
            paired.add(best[1]["id"])
            con.execute("UPDATE txns SET amount=? WHERE id=?", (st["amount"], best[1]["id"]))
            con.execute("DELETE FROM txns WHERE id=?", (st["id"],))
            fixes += 1
    # same transaction reported twice by alerts of different channels on the same day
    rows = con.execute("""SELECT b.id FROM txns a JOIN txns b ON a.id < b.id AND a.account=b.account AND a.amount=b.amount
                          AND a.direction=b.direction AND a.source<>b.source AND a.source IN ('sms','gmail') AND b.source IN ('sms','gmail')
                          AND ABS(julianday(a.ts) - julianday(b.ts)) <= 0.0021""").fetchall()
    con.executemany("DELETE FROM txns WHERE id=?", [(r["id"],) for r in rows])
    con.commit()
    return len(rows) + fixes


# who collects SIP / auto-debit money: clearing corporations, exchanges' MF platforms, RTAs and the brokers' own collection accounts
MF_COLLECTORS = r"ZERODHA|CLEARING|ICCL|INDIAN CLEARING|NSE ?CLEARING|NSCCL|BSE|NSE MF|MFSS|STAR ?MF|GROWW|NEXTBILLION|UPSTOX|RKSV|KUVERA|" \
                r"PAYTM ?MONEY|INDMONEY|ET ?MONEY|DHAN|ANGEL|CAMS|KFIN|BILLDESK.*MF|MUTUAL ?FUND|\bMF\b|\bAMC\b"
AUTO = f"(merchant REGEXP '(?i){MF_COLLECTORS}' OR raw LIKE '%ACH-DR%' OR raw LIKE '%ACH DR%' OR raw LIKE '%NACH%' OR raw LIKE '%ECS%')"


def reconcile_nach(con):
    """Each successful NACH confirmation is one auto-debit. If a day has more confirmations than itemised auto-debit
    alerts, the extra debits are added, using the NACH amounts that the itemised alerts don't already explain."""
    con.execute("DELETE FROM txns WHERE source='nach'")      # ('nach+statement' rows were confirmed by the bank: kept)
    added = 0
    covered = {}
    for k, v in con.execute("SELECT k, v FROM state WHERE k LIKE 'bank_statement:%'"):
        j = json.loads(v)
        covered.setdefault(k.split(":", 1)[1], []).append((j["from"], j["to"]))
    for d, acct in con.execute("SELECT DISTINCT date, account FROM nach WHERE returned=0").fetchall():
        if any(a <= d <= b for a, b in covered.get(acct, [])):
            continue                                  # the bank statement is the truth for this period
        nach = sorted(r[0] for r in con.execute("SELECT amount FROM nach WHERE date=? AND account=? AND returned=0", (d, acct)))
        alerts = [r[0] for r in con.execute(f"SELECT amount FROM txns WHERE account=? AND direction='debit' AND substr(ts,1,10)=? AND {AUTO}", (acct, d))]
        missing = len(nach) - len(alerts)
        if missing <= 0:
            continue
        left = list(nach)
        for a in alerts:
            if a in left:
                left.remove(a)
        for i, amt in enumerate(sorted(left, reverse=True)[:missing]):
            merch = con.execute("SELECT merchant FROM nach WHERE date=? AND account=? AND amount=? LIMIT 1", (d, acct, amt)).fetchone()[0]
            con.execute("INSERT INTO txns(ts,account,account_type,direction,amount,merchant,category,kind,raw,source,source_ref,mailbox,currency)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"{d}T09:00:00", acct, "bank", "debit", amt, merch, "Investments", "investment",
                                                              "NACH auto-debit (no itemised alert)", "nach", f"nach:{d}:{i}", "sms", "INR"))
            added += 1
    con.commit()
    return added


def infer_sip_trades(con):
    """Auto-debits to Zerodha/Clearing Corp after a fund's last recorded purchase are attributed to the fund whose current
    SIP amount they match (unique match only); units from AMFI NAV on the allotment day. Anything unattributable after the
    last authoritative MF record goes into an 'awaiting statement' pool at cost. Allotment mails/CAS later override."""
    from .reconcile import price_on
    con.execute("DELETE FROM trades WHERE source IN ('inferred:sip', 'pending:mf')")
    funds = {}
    for (asset,) in con.execute("SELECT DISTINCT asset FROM trades WHERE asset_class='Mutual Funds'").fetchall():
        t = con.execute("""SELECT date, amount FROM trades WHERE asset=? AND type IN ('SIP','Buy') AND source NOT IN ('inferred:sip','pending:mf')
                           ORDER BY date DESC LIMIT 8""", (asset,)).fetchall()
        if len(t) < 3:
            continue
        # the SIP amount is the most common recent amount (one-off lump sums don't change it)
        buckets = {}
        for x in t:
            k = next((b for b in buckets if abs(b - x["amount"]) <= 3), x["amount"])
            buckets.setdefault(k, []).append(x["date"])
        amt, dates = max(buckets.items(), key=lambda kv: len(kv[1]))
        held = con.execute("SELECT COALESCE(SUM(CASE WHEN type='Sell' THEN -units ELSE units END),0) FROM trades WHERE asset=?", (asset,)).fetchone()[0]
        recent = (dt.date.today() - dt.date.fromisoformat(max(dates))).days <= 180
        if len(dates) >= 3 and held > 0.001 and recent:          # only SIPs that are still running
            funds[asset] = {"amount": amt, "last": max(dates)}
    # bank flows after an imported history (if any) are explained one-to-one by recorded purchases, else inferred
    since = con.execute("SELECT MAX(date) FROM trades WHERE asset_class='Mutual Funds' AND source LIKE 'seed_xlsx%'").fetchone()[0] or "0000"
    flows = con.execute(f"""SELECT id, ts, amount, direction, merchant FROM txns WHERE kind IN ('investment','redemption')
                           AND substr(ts,1,10) > ? AND merchant REGEXP '(?i){MF_COLLECTORS}' ORDER BY ts""", (since,)).fetchall()
    fund_plat = {r["asset"]: r["platform"] for r in con.execute(
        "SELECT asset, platform FROM trades WHERE asset_class='Mutual Funds' AND platform IS NOT NULL AND platform<>'' ORDER BY date")}
    def plat(merchant, asset=None):
        b = parsers.broker_name(merchant or "")
        return parsers.MF_PLATFORM.get(b, b) if b else fund_plat.get(asset) or cfg().get("default_platform", {}).get("Mutual Funds") or "Mutual funds"
    added, pool, explained = 0, [], set()
    has_failed = con.execute("SELECT 1 FROM sqlite_master WHERE name='mf_failed'").fetchone()
    failed = [dict(r) for r in con.execute("SELECT date, amount FROM mf_failed")] if has_failed else []
    used = set()
    def is_failed(day, amount):
        """a debit 0-6 days before a failed-order report (or its refund 0-8 days after) belongs to that order: one-to-one"""
        for k, f in enumerate(failed):
            gap = (dt.date.fromisoformat(day) - dt.date.fromisoformat(f["date"])).days
            if k not in used and abs(f["amount"] - amount) <= 1 and -6 <= gap <= 8:
                used.add(k)
                return True
        return False
    for d in flows:
        day = d["ts"][:10]
        if is_failed(day, d["amount"]):
            continue
        if d["direction"] == "credit":
            # a redemption payout settles 0-6 days after the sale: match one-to-one to a recorded MF sale
            hit = con.execute(f"""SELECT id FROM trades WHERE asset_class='Mutual Funds' AND type='Sell' AND source<>'pending:mf'
                                  AND ABS(amount - ?) <= MAX(0.02 * ?, 5) AND julianday(?) - julianday(date) BETWEEN 0 AND 6
                                  AND id NOT IN ({",".join(map(str, explained)) or 0})
                                  ORDER BY ABS(amount - ?) LIMIT 1""", (d["amount"], d["amount"], day, d["amount"])).fetchone()
            if hit:
                explained.add(hit["id"])
            elif d["amount"] >= 1000:
                pool.append((day, -d["amount"], d["id"], d["merchant"]))
            continue
        hit = con.execute(f"""SELECT id FROM trades WHERE asset_class='Mutual Funds' AND type IN ('SIP','Buy') AND ABS(amount - ?) <= 3
                              AND ABS(julianday(date) - julianday(?)) <= 3 AND source NOT IN ('inferred:sip','pending:mf')
                              AND id NOT IN ({",".join(map(str, explained)) or 0}) ORDER BY ABS(julianday(date) - julianday(?)) LIMIT 1""",
                          (d["amount"], day, day)).fetchone()
        if hit:                                   # one recorded purchase explains exactly one bank debit
            explained.add(hit["id"])
            continue
        match = [a for a, f in funds.items() if abs(f["amount"] - d["amount"]) <= 3 and day > f["last"]]
        if len(match) == 1:
            a = match[0]
            alloc = (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()
            nav = price_on(con, a, "Mutual Funds", alloc) or price_on(con, a, "Mutual Funds", day)
            if nav:
                con.execute("INSERT INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox)"
                            " VALUES(?,?,?,?,?,?,?,?,?,?,?)", (alloc, "Mutual Funds", a, "SIP", round(d["amount"] * 0.99995 / nav, 3), nav,
                                                                 d["amount"], plat(d["merchant"], a), "inferred:sip", f"txn:{d['id']}", "bank"))
                added += 1
                continue
        pool.append((day, d["amount"], d["id"], d["merchant"]))
    con.execute("INSERT OR IGNORE INTO assets(asset,asset_class,provider,symbol) VALUES('MF flows awaiting statement','Mutual Funds','cost',NULL)")
    for day, amt, tid, mer in pool:
        con.execute("INSERT INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (day, "Mutual Funds", "MF flows awaiting statement", "Buy" if amt > 0 else "Sell", abs(amt), 1.0, abs(amt),
                     plat(mer), "pending:mf", f"txn:{tid}", "bank"))
    con.commit()
    return {"sip_inferred": added, "unattributed": len(pool), "net_pending": round(sum(p[1] for p in pool), 2)}


def apply_confirmed_balances(con):
    """config.json "confirmed_balances": facts you assert about a platform, e.g.
         {"platform": "WazirX", "asset": "*", "units": 0, "as_of": "2021-06-01", "note": "account emptied"}
    The ledger for that platform is reconciled to the fact with one labelled adjustment per asset (source 'assert'),
    so an incomplete trail of trade emails can neither invent nor erase holdings. Re-applied every run."""
    from .reconcile import price_on
    con.execute("DELETE FROM trades WHERE source='assert'")
    c = cfg()
    plat_cfg, plat_def = c.get("platforms", {}), c.get("default_platform", {})
    eff = lambda t: t["platform"] or plat_cfg.get(t["asset"]) or plat_def.get(t["asset_class"])
    out = []
    for fact in c.get("confirmed_balances", []):
        P, as_of = fact["platform"], fact["as_of"]
        rows = [dict(r) for r in con.execute("SELECT asset, asset_class, type, units, platform FROM trades WHERE date<=?", (as_of,))]
        rows = [r for r in rows if eff(r) == P]
        assets = {r["asset"] for r in rows} if fact.get("asset", "*") == "*" else {fact["asset"]}
        for a in sorted(assets):
            held = sum(-r["units"] if r["type"] == "Sell" else (0 if r["type"] == "Interest" else r["units"]) for r in rows if r["asset"] == a)
            target = 0.0 if fact.get("asset", "*") == "*" else float(fact.get("units", 0))
            diff = round(target - held, 8)
            if abs(diff) < 1e-9:
                continue
            cls = next((r["asset_class"] for r in rows if r["asset"] == a), "Crypto")
            sym = c.get("yahoo_overrides", {}).get(a, f"{a}-INR") if cls == "Crypto" else None
            px = price_on(con, a, cls, as_of, sym) or 0
            con.execute("INSERT INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (as_of, cls, a, "Buy" if diff > 0 else "Sell", abs(diff), px, abs(diff) * px, P, "assert",
                         f"confirmed balance: {fact.get('note', '')}"[:200], "config"))
            out.append((P, a, diff))
    con.commit()
    return out


def epf_trades(con, active_days=365):
    """Rebuild the EPF ledger (idempotent). EPF is ONE asset per UAN: money follows you across employers.
    Sources, best first: passbook PDFs (every contribution) > EPFO SMS (months after the last passbook) >
    estimates (one contribution per salary month after the last real data). Transfers between member IDs are moves,
    not withdrawals; a claim with no later member ID is a withdrawal."""
    con.execute("DELETE FROM trades WHERE source='epf'")
    con.execute("INSERT OR IGNORE INTO assets(asset,asset_class,provider,symbol) VALUES('EPF','EPF','epf','')")
    con.execute("DELETE FROM assets WHERE asset LIKE 'EPF (%'")
    has_pb = con.execute("SELECT name FROM sqlite_master WHERE name='epf_passbook'").fetchone()
    pb = [dict(r) for r in con.execute("SELECT * FROM epf_passbook ORDER BY date")] if has_pb else []
    add = lambda d, typ, amt, ref, mb: con.execute(
        "INSERT INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (d, "EPF", "EPF", typ, amt, 1.0, amt, "EPFO", "epf", ref, mb))
    covered = set()
    for r in pb:
        if r["kind"] == "contribution" and r["ee"] + r["er"] > 0:
            add(r["date"], "Buy", r["ee"] + r["er"], f"epf:pb:{r['member']}:{r['due_month']}", "passbook")
            covered.add(r["due_month"])
        elif r["kind"] == "claim":
            later = any(x["member"] != r["member"] and x["kind"] == "contribution" and x["date"] > r["date"] for x in pb)
            if not later:                                   # money left EPF: a real withdrawal
                add(r["date"], "Sell", r["ee"] + r["er"], f"epf:pb:{r['member']}:claim:{r['date']}", "passbook")
    sms = [dict(r) for r in con.execute("SELECT date, member, balance, contribution, month FROM epf WHERE member<>'(all)' AND month NOT LIKE 'passbook%' ORDER BY date")]
    mon = lambda m: dt.datetime.strptime(m, "%b-%y").strftime("%m%Y")
    if not pb and sms:                                      # SMS only: opening lot at the first reported balance
        first = sms[0]
        add(first["date"], "Buy", first["balance"], "epf:sms:opening", "sms")
        covered.add(mon(first["month"]))
    for r in sms:
        if r["contribution"] and mon(r["month"]) not in covered:
            add(r["date"], "Buy", r["contribution"], f"epf:sms:{r['month']}", "sms")
            covered.add(mon(r["month"]))
    last_real = max([r["date"] for r in pb if r["kind"] == "contribution"] + [r["date"] for r in sms] or ["0000"])
    last_amt = next((r["ee"] + r["er"] for r in reversed(pb) if r["kind"] == "contribution"), None) or (sms[-1]["contribution"] if sms else None)
    if last_amt:
        for (mth,) in con.execute("""SELECT DISTINCT substr(ts,1,7) FROM txns WHERE category='Salary' AND direction='credit'
                                     AND substr(ts,1,10) > ? ORDER BY 1""", (last_real,)).fetchall():
            y, m = map(int, mth.split("-"))
            due = dt.date(y + (m == 12), m % 12 + 1, 15)          # credited the month after the salary month
            if due <= dt.date.today():
                add(due.isoformat(), "Buy", last_amt, f"epf:est:{mth}", "estimate")
    con.commit()
    return {"passbook_rows": len(pb), "sms_rows": len(sms)}