# Stories

What carney can do, story by story, traced to [docs/SRS.md](docs/SRS.md). Update this file in the
same commit as the feature it describes.

Status: ✅ done · 🚧 partial · ⬜ planned

## Phase 1: skeleton, Form 4, prices, company and insider pages, feed

| # | Story | SRS | Status |
|---|---|---|---|
| S-01 | As the operator, I copy the example config, set my SEC User-Agent and run `docker compose up` to get the database, API, web UI and worker running. | NF-U1, AD-1, AD-3, NF-S1, NF-S2, §2.7 | ✅ |
| S-02 | As the operator, all SEC traffic from every carney process shares one polite rate limit, identifies me, and backs off when the SEC pushes back; everything fetched is archived so it can be re-parsed offline. | ING-4, ING-5, NF-C1, NF-R4 | ⬜ |
| S-03 | As a user, insider filings (Forms 3, 4, 5 and amendments) are parsed into owners, roles, transactions and holdings, with 10b5-1 plans flagged and a normalized trade type. | F4-1 to F4-5, ING-6, ING-8, NF-S4 | ⬜ |
| S-04 | As the operator, one command backfills insider filings from 2020 using the SEC quarterly data sets, and can be interrupted and resumed without duplicates. | ING-2, ING-3, ING-9, AD-2 | ⬜ |
| S-05 | As a user, new insider filings appear within two hours of EDGAR acceptance on business days. | ING-1, ING-3, NF-P4 | ⬜ |
| S-06 | As the operator, a status page shows each source's last run, coverage, counts, errors and running jobs; I can retry failed documents and trigger jobs. | ING-7, ING-10, ING-11, UI-10 | ⬜ |
| S-07 | As a user, daily prices, splits and dividends for every disclosed security and the benchmarks are fetched from free providers with fallback, with bad or missing data flagged. | PX-1 to PX-4 | ⬜ |
| S-08 | As a user, I search companies and insiders by name, ticker or CIK. | UI-1 | ⬜ |
| S-09 | As a user, a company page shows its price chart with insider trades marked and its insider transactions. | UI-2 | ⬜ |
| S-10 | As a user, an insider page shows their roles, transactions and returns after each open-market trade. | UI-3 | ⬜ |
| S-11 | As a user, a feed lists new insider disclosures, filterable by form, trade type, value and role. | UI-6, UI-8, UI-9 | ⬜ |

## Later phases (SRS Appendix A)

- **Phase 2:** 13F bulk and incremental ingest, CUSIP→ticker mapping (OpenFIGI, SEC 13(f) list), fund
  pages, quarter-over-quarter changes, consensus screener (13F-1 to 13F-5, ID-1 to ID-4, UI-4, AN-3).
- **Phase 3:** backtest engine with no-look-ahead tests, insider and 13F templates, attempt log, bias
  report (BT-1 to BT-13, AN-5, NF-M3).
- **Phase 4:** Congress PTRs (House, then Senate), member pages and templates (CG-1 to CG-8, UI-5).
- **Phase 5:** Schedules 13D/G, Form 144, watchlists and alerts, parameter sweeps, polish (13D-1 to
  13D-3, 144-1, 144-2, AL-1 to AL-5, BT-10).

## Done

### S-01 Project skeleton

- `docker compose up` runs `db` (PostgreSQL 16, tuned for 8 GB hosts), `app` (`carney serve`) and
  `worker` (`carney worker`). The UI is published on 127.0.0.1 only. Both services apply migrations
  on start, serialized by a Postgres advisory lock.
- Configuration: `carney.toml` plus `CARNEY_*` environment variables and `.env`
  (`src/carney/config.py`). Secrets are `SecretStr` and never printed. `carney config check`
  validates the setup.
- The worker refuses to start unless `sec.user_agent` contains a contact email that is not the
  example one (ING-4). The SEC rate limit cannot be configured above 9 requests/second (NF-C1).
- Exposing the UI beyond localhost is refused unless `server.password_hash` is set; then every API
  call except health and sign-in needs a session cookie (scrypt password hash, HMAC-signed session
  that is invalidated by a password change). `carney auth hash-password` creates the hash.
- Database: SQLAlchemy 2 models, Alembic migrations applied with procrastinate's own job-queue
  migrations as a second branch. First tables: `raw_document`, `ingest_run`, `source_state`,
  `parse_error`, `rate_limiter`.
- Job queue: procrastinate app with queues `ingest`, `prices`, `analysis`, `maintenance`; cron
  schedules come from configuration (timezone-aware). A nightly task prunes finished job rows.
- Web UI: SvelteKit static build served by FastAPI with client-side routing, navigation per SRS
  §6.1 (Feed, Screeners, Search, Watchlists, Backtests, Status, Settings: placeholders for now),
  sign-in form, typed API client generated from OpenAPI (`npm run gen:api`).
- CLI (`carney`): `serve`, `worker`, `db upgrade|status|revision`, `config check`,
  `auth hash-password`, `openapi`.
- CI: ruff, pytest against PostgreSQL, web lint/type-check/build, Docker build.
- Tests: configuration rules, auth, UI serving, migrations (including a check that models and
  migrations agree).
