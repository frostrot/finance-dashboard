"""Storage (docs/SCHEMA.md): sources -> facts -> ledger, with integer keys, money in paise, deterministic ledger ids,
provenance rows and links between money movements.

    schema.py     DDL, views, default category tree      pipeline.py  connect, transaction, resolve, rebuild, replay
    store.py      message capture and facts               documents.py document facts (statements, CAS, passbooks)
    cash.py       cash ledger                             invest.py    trade ledger    authority.py  trade documents
    cards.py      card billing cycles                     links.py     links           sync.py       upsert by uid
    entities.py   accounts, instruments, merchants        market.py    instruments, prices, feed calibration
    inbox.py      document intake                         prices.py    price jobs      jobs.py       jobs, watcher helpers
    migrate.py / compare.py   import from the previous schema
"""
