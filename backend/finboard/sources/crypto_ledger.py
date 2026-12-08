"""Crypto exchange account ledgers (Binance "Transaction History" CSV export: User ID, Time, Account, Operation, Coin,
Change, Remark). Every balance change of every wallet is one row, so the file states both the trades and the balance.

Parsed here into coin movements; store/inbox.py prices them in rupees and saves an `exchange` document with the stated
balance (`holdings`), which resolve applies like any other broker statement.

  - moves inside the account (spot <-> funding, into and out of Earn products) are not trades
  - Earn interest and rewards are acquisitions at nil cost
  - everything else (P2P buys, converts, spot trades, deposits, withdrawals, fees) changes what is held: a net Buy or
    Sell per coin per day
  - the balance at the end of the file = spot balance + what sits in Earn (subscribed minus redeemed)
  - coins that only ever arrived as rewards and left as dust conversions are ignored"""
import csv
import datetime as dt
import re
from collections import defaultdict

BROKER = "Binance"            # this CSV layout is Binance's transaction-history export

INTERNAL = re.compile(r"Transfer Between|Simple Earn .*(Subscription|Redemption)|Staking (Purchase|Redemption)", re.I)
EARN_IN = re.compile(r"Simple Earn .*Subscription|Staking Purchase", re.I)
EARN_OUT = re.compile(r"Simple Earn .*Redemption|Staking Redemption", re.I)
INCOME = re.compile(r"Interest|Reward|Distribution|Airdrop|Cashback|Crypto Box|Rebate", re.I)
DUST = re.compile(r"Small Assets Exchange", re.I)
HEADER = re.compile(r"User ID,\s*Time,\s*Account,\s*Operation,\s*Coin,\s*Change", re.I)


def is_ledger(head):
    return bool(HEADER.search(head))


def load_csv(path):
    """-> {"rows": [{coin, date, side: buy|sell, units, income: bool}], "holdings": {coin: units}, "as_of": date}"""
    moves = defaultdict(float)          # (coin, date, income) -> net units
    spot = defaultdict(float)
    earn = defaultdict(float)
    real = set()                        # coins with at least one movement that is not a reward or dust conversion
    last = None
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            try:
                coin, op, change = r["Coin"].strip(), r["Operation"].strip(), float(r["Change"])
                day = r["Time"][:10]
                dt.date.fromisoformat(day)
            except (KeyError, ValueError, TypeError):
                continue
            last = max(last or day, day)
            spot[coin] += change
            if EARN_IN.search(op):
                earn[coin] -= change
            elif EARN_OUT.search(op):
                earn[coin] -= change
            if INTERNAL.search(op):
                continue
            income = bool(INCOME.search(op))
            if not income and not DUST.search(op):
                real.add(coin)
            moves[(coin, day[:7] if income else day, income)] += change
    rows = []
    for (coin, day, income), units in sorted(moves.items()):
        if coin not in real or abs(units) < 1e-12:
            continue
        rows.append({"coin": coin, "date": min(day + "-28", last) if len(day) == 7 else day, "side": "buy" if units > 0 else "sell",
                     "units": round(abs(units), 10), "income": income})
    holdings = {c: round(max(spot[c], 0) + max(earn[c], 0), 10) for c in real}
    return {"rows": rows, "holdings": holdings, "as_of": last}
