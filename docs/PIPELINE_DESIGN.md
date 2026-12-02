# Pipeline design v2: canonical sources, one fact store, explicit keys

> Historical design notes (2026-11). The implemented storage design is [SCHEMA.md](SCHEMA.md); the current flow is
> [ARCHITECTURE.md](ARCHITECTURE.md).

Status: **implemented** (phases 1-4 and 6); phase 5 was dropped after measurement (below).

## 1. Problems with v1 (measured on a real installation)

| Problem | Evidence |
|---|---|
| Investment history depends on a hand-kept spreadsheet | ~90% of invested value came from the seed sheet, not from any document. A new user without one gets a weak, email-reconstructed history. |
| Alerts are lossy | Over 12 months, about a quarter of the lines in a bank statement had no SMS or email alert. |
| Investment parsing is per-broker email | 12 sender-specific branches, mostly one broker's mail formats. A user of a different broker (e.g. Groww, Upstox) gets nothing until someone writes parsers for that broker's emails. |
| Merge logic is scattered | 8 to 11 post-sync steps, run from two places (mail and SMS) in slightly different orders. 22 distinct trade "source" labels, about 70 fallback/except sites. Hard to reason about and easy to regress. |
| Fuzzy keys where exact ones exist | Bank rows were matched on amount + date window, although 70-90% of them carry the payment network's reference number. Doing so missed real duplicates. |
| Unread enrichment | Most unparsed mail is UPI-app receipts (Paytm, PhonePe, Amazon Pay, slice). They carry the same UPI reference as the bank debit, plus the real merchant name. |

## 2. Research: sources that don't depend on the app you used

| Domain | Canonical source | Covers | Delivery | Notes |
|---|---|---|---|---|
| Mutual funds | **CAMS + KFintech consolidated account statement (CAS), "Detailed", from 01-Jan-1990, with zero-balance folios** | Every folio at these registrars, whichever app bought it (Groww, Zerodha Coin, Kuvera, INDmoney, direct), with every transaction and units | Email (PDF, PAN password). One-time request for full history; monthly CAS follows when there are transactions | A few fund houses use other registrars and need separate statements. Parsed by `casparser` (MIT). [AMFI](https://www.amfiindia.com/investor-corner/investor-center/cas.html), [Groww help](https://groww.in/help/mutual-funds/mf-track-and-switch/how-to-generate-my-consolidated-account-statement--cas--from-the-cams-website--60), [casparser](https://pypi.org/project/casparser/) |
| Demat holdings (stocks, ETFs, bonds, demat MFs) | **NSDL / CDSL monthly CAS** | All demat accounts under the PAN, any broker | Automatic monthly email | Holdings are parsed reliably. Transaction sections are not, in the open-source parsers ([cas2json](https://github.com/BeyondIRR/cas2json) notes the same limit) |
| Stock trades | **Exchange trade alerts (NSE/BSE)** | Every trade, any broker | Email/SMS from the exchange, end of day | Mandated by SEBI since 2011 ([SEBI investor page](https://investor.sebi.gov.in/sms_email_alerts.html), [BSE](https://bseindia.com/static/investors/Tradealert.aspx)). Same format whatever the broker. Broker contract notes add charges |
| Bank cash | **Bank e-statement** (monthly, by email) | Every transaction, running balance | Email | Alerts give real time between statements |
| Credit cards | **Card statement** | Billed amounts incl. surcharge and markup | Email | |
| EPF / NPS | EPFO passbook / CRA statement and SMS | Contributions, balance | Download / email / SMS | |
| Live prices and positions (optional) | Kite Connect (free personal tier), Groww Trade API (subscription, stocks only, no MFs) | Live holdings | API | Adapters, not required. [Groww API](https://groww.in/trade-api/docs/python-sdk/portfolio) |
| Everything, structured | Account Aggregator (RBI framework) | Banks, MFs, demat | API with consent | **Not viable here:** only regulated FIUs can request data ([Setu docs](https://docs.setu.co/data/account-aggregator/licenses-and-go-live/licenses), [Sahamati](https://sahamati.org.in/faq/)). Revisit if a personal route appears |

The conclusion: **every domain has an authoritative, institution-independent document**. Broker and bank
alert emails become what they should be: provisional "nowcast" data for the days since the last statement.

## 3. Target design

```
capture ──> extract ──> facts ──> resolve ──> ledger ──> analytics
 (raw,       (pure        (typed,   (one rule       (derived,
 immutable)  parsers)     keyed)    per domain)     recomputed)
                                        │
                                        └──> breaks (disagreements, shown in Pipeline)
```

1. **Capture.** Every email, SMS and document is stored once, raw and immutable, keyed by Message-ID / SMS row ID /
   content hash. Re-parsing is a replay from this store, not a re-download.
2. **Extract.** Parsers are pure functions `raw -> [facts]`, one module per *format* (not per user), each with
   sender/content matchers and fixture tests. Every fact is tagged **authoritative** (statement, CAS, passbook,
   exchange alert, tradebook) or **provisional** (alerts, broker mails, app receipts).
3. **Facts, with explicit keys:**

   | Fact | Primary key | Secondary key (only if the primary is absent) |
   |---|---|---|
   | Bank transaction | account + network reference (UPI/IMPS RRN, NEFT/RTGS UTR) | account + amount + direction + date ±3d, payee name as tie-break |
   | Card transaction | card + amount + date ±3d | statement billed amount within surcharge tolerance |
   | MF transaction | folio + ISIN + date + units (from CAS) | ISIN + amount ±₹1 + date ±5d |
   | Stock trade | exchange trade ID, else ISIN + trade date + side + quantity | |
   | Holding snapshot | account + ISIN + as-of date | |
   | Balance snapshot | account + as-of date | |
   | Document | content hash | |

   Two facts with different primary keys are never merged, however close their amounts and dates.
4. **Resolve: one rule per domain.** Authoritative facts own their date window: inside it the ledger is exactly the
   authoritative facts. After the last authoritative coverage, provisional facts fill in, and they are replaced when
   the next statement arrives. No per-source special cases.
5. **Breaks.** When a provisional fact disagrees with an authoritative one (an alert the bank never booked, an
   allotment with different units, holdings that differ from the depository), a break is recorded and shown,
   instead of silently adjusting.
6. **Ledger and analytics** are pure functions of resolved facts; a full rebuild gives identical results.

Effects:
- A Groww (or any broker) user is covered on day one, through CAS plus exchange alerts.
- Broker-specific email parsers become optional nowcast plugins.
- The seed spreadsheet becomes an optional bootstrap that the CAS overrides.

## 4. Plan

| Phase | Change | Acceptance test |
|---|---|---|
| 1 ✅ | Network reference (RRN/UTR) as the primary bank key in alert dedupe and statement matching; duplicate references collapsed | Statement matching unchanged on totals and the cash balance; duplicates found by the old fuzzy key removed |
| 2 ✅ | Raw capture store + replay; one `pipeline.run()` with a single ordered resolve, replacing the duplicated post-sync chains | Rebuild from raw yields an identical ledger; reparse needs no network |
| 3 ✅ | MF ledger from CAMS/KFin detailed CAS (authoritative); spreadsheet optional | With the seed sheet removed, units per folio equal the CAS exactly |
| 4 ✅ | Stocks from exchange trade alerts + depository CAS holdings | With the seed sheet removed, holdings equal the latest CDSL/NSDL CAS |
| 5 ✗ | UPI-app receipts enrich bank rows by RRN | **Dropped:** measured on a real mailbox, none of ~320 Paytm/PhonePe/Amazon Pay/slice receipts carries the UPI reference (only the app's own order ID). Matching on amount + time would be the guesswork this design removes, so the bank's record stays the only source |
| 6 ✅ | Parser plugin layout (`parsers/<format>.py` + fixtures), per-institution coverage report in Pipeline | Every parser has fixtures; the coverage report lists unknown senders |

User actions this design needs, once: request the CAMS + KFintech detailed CAS (from 1990, with zero-balance folios)
to the Gmail you connected, and keep exchange trade alerts on (the default).
