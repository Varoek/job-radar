# Build status (v2.1 deploy prep, 23 Nov 2026)

Tests: 110 passed (`python -m pytest -q`). Docker image build: NOT yet run (no Docker daemon in the build sandbox).

| # | Feature | Code | Automated tests | Checked by hand |
|---|---------|------|-----------------|-----------------|
| 1 | Foundation: config validation, SQLite WAL, login, UI | written | yes | server started, login + pages load |
| 2 | Feed/API collectors + Sources page | written | yes (recorded fixtures, no live calls) | page loads |
| 3 | Gmail IMAP ingest, parser framework, generic parser, health flag | written | yes (parsers on real emails; IMAP loop on a fake server) | `ingest-eml` CLI on 3 real emails |
| 4 | Parsers: LinkedIn (real alert; forwarded copy synthetic), JobStreet (real), SEEK (synthetic), Indeed (real) | written | yes | - |
| 5 | Rule filter, dedupe, market match, remote eligibility | written | yes | - |
| 6 | AI grading (OpenRouter) | written | yes (fake model server) | NO (needs your key) |
| 7 | Four inboxes, votes | written | yes | page loads |
| 8 | Tracker | written | yes | page loads |
| 9 | Telegram digest (+ discreet mode, #24) | written | yes (fake Telegram server) | NO (needs your bot) |
| 10 | CV tailoring prompt | written | page renders only | NO |
| 11 | Backup | written | yes | NO |
| 12 | README.md, DEPLOY_NOTES.md | written | - | commands not yet run on a real Docker host |
| 13 | Couple view lite | written | renders | page loads |
| 16 | Adzuna | written | yes (fixture) | NO (needs your key) |
| 21 | Manual watchlist | written | renders | page loads |
| 23 | Source-broken / cap / AI-setup alerts | written | yes | NO |
| - | Employer Group page | written | yes (full flow) | page loads |

Not exercised live by the builder: Docker image build, real Gmail IMAP, real Telegram, real OpenRouter, real Adzuna.
DEPLOY_NOTES.md parts 5 and 7-10 are the first live runs.

v2.1 changes (23 Nov 2026): `profiles.<name>.enabled` switch (Varoek-only start); container joins
`proxy-net` and is served by NPM at https://jobradar.datanest.my.id; published port bound to 127.0.0.1.
