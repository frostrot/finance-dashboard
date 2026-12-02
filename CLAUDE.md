# CLAUDE.md

Guidance for Claude (and humans) working in this repo.

## Setup / run
Follow README.md "Setup". Key commands:
- tests: `.venv/bin/python -m pytest backend -q`
- one pipeline cycle: `.venv/bin/python -m finboard tick`
- API + UI (foreground): `.venv/bin/python -m finboard.api.server` → http://127.0.0.1:8765
- services: `scripts/install-services.sh` (re-run after code changes to restart them)
- UI build: `cd frontend && npm ci && npm run build` (writes `frontend/dist`, which the server then serves instead of
  `frontend/legacy`: a cut-over step; to verify without switching the live UI, build with `--outDir` elsewhere and use
  `npx vite preview`). Dev: `npm run dev` → :5173, proxies /api to :8765. Tests: `npm test`.
- UI typecheck: `cd frontend && npm run typecheck`
- UI check: `cd automation && node tools/console-errors.mjs http://127.0.0.1:8765/` (visits every page; silent = clean) and
  `node tools/screenshot.mjs http://127.0.0.1:8765/ /tmp/ui.png [tab|/route] [dark]` (`VIEWPORT=390x844` for phone).
  Add `?data=mock` to the URL for synthetic data in screenshots.
- UI design rules (tokens, motion, IA, components): docs/DESIGN.md. Views get data only via `frontend/src/api/`.
- API types: the UI imports `frontend/src/api/types.gen.ts`, generated from `backend/finboard/api/schemas.py`
  (`.venv/bin/python -m finboard.api.schemas > frontend/src/api/types.gen.ts`). After changing a response model,
  regenerate, then `cd frontend && npm run typecheck && npm run validate:mock`.

## Hard rules
- **Never commit personal data.** No real messages, account/card numbers, names, PANs or emails in code, tests or
  docs. Use synthetic samples (`XX1234`, `Jane Doe`). Personal values belong in `config.json`, `data/` or Keychain.
  The pre-commit hook enforces this; don't bypass it with `--no-verify`.
- Never ask a user to paste secrets into chat; use the Keychain commands in README step 3.
- Gmail access is read and label only. Never delete or send mail.
- The SMS reader needs Full Disk Access for the venv Python. Your own shell usually lacks it, so test SMS changes
  through the launchd job (`launchctl kickstart -k gui/$(id -u)/com.finboard.tick`) or with synthetic tests.

- **Code is for everyone; config is for one person.** Never fit code to one user's data (their bank, broker,
  employer, family names, amounts, account numbers, dates). Institution knowledge is fine only as a *format*
  (a parser for "how HDFC words an alert", a broker name map). Everything about the person (which accounts are
  theirs, who family is, where they invest from, known balances) goes in `config.json` rules. Every fix must also
  work for a user with different banks, brokers and no seed sheet; add a synthetic test in another bank's wording.

## Conventions
- Sources only **capture and process** (`pipeline.capture/process`). Every derived step lives in `pipeline.resolve()`;
  never call derived steps from a source module.
- A document that states trades as fact becomes a `trade_documents` row (`core/authority.py`), never ad-hoc trade inserts.
- Merge on the strongest key that exists (network reference, document hash, instrument + date) before any fuzzy key.
- Parsers return lists of dicts with a `kind`; unrecognised money-like messages go to `unparsed`, never silently dropped.
- Derived data must be idempotent: recompute from stored source rows each run (see docs/ARCHITECTURE.md).
- Matching between sources is one-to-one and follows the precedence table in docs/ARCHITECTURE.md.
- Before changing a parser, check the real distribution of formats (the `unparsed` and `missed` tables), then add a
  synthetic test for every new wording.
- Validate money logic against an independent truth (a statement balance, a CAS, a tradebook), not just "looks right".
