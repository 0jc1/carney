# Stories

What carney can do, story by story, traced to [docs/SRS.md](docs/SRS.md). Update this file in the
same commit as the feature it describes.

Status: ✅ done · 🚧 partial · ⬜ planned

## Phase 1: skeleton, Form 4, prices, company and insider pages, feed

| # | Story | SRS | Status |
|---|---|---|---|
| S-01 | As the operator, I copy the example config, set my SEC User-Agent and run `docker compose up` to get the database, API, web UI and worker running. | NF-U1, AD-1, AD-3, NF-S1, NF-S2, §2.7 | ✅ |
| S-02 | As the operator, all SEC traffic from every carney process shares one polite rate limit, identifies me, and backs off when the SEC pushes back; everything fetched is archived so it can be re-parsed offline. | ING-4, ING-5, NF-C1, NF-R4 | ✅ |
| S-03 | As a user, insider filings (Forms 3, 4, 5 and amendments) are parsed into owners, roles, transactions and holdings, with 10b5-1 plans flagged and a normalized trade type. | F4-1 to F4-5, ING-6, ING-8, NF-S4 | ✅ |
| S-04 | As the operator, one command backfills insider filings from 2020 using the SEC quarterly data sets, and can be interrupted and resumed without duplicates. | ING-2, ING-3, ING-9, AD-2 | ✅ |
| S-05 | As a user, new insider filings appear within two hours of EDGAR acceptance on business days. | ING-1, ING-3, NF-P4, NF-U1 | ✅ |
| S-06 | As the operator, a status page shows each source's last run, coverage, counts, errors and running jobs; I can retry failed documents and trigger jobs. | ING-7, ING-10, ING-11, UI-10, NF-R3 | 🚧 |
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

### S-03 Forms 3, 4 and 5

- Parsers (`src/carney/sources/sec/`): EDGAR full-submission files (SEC header with the acceptance
  time in US Eastern time and the issuer's SIC code), ownership XML, and the SEC's quarterly
  Insider Transactions Data Sets. All three produce the same `OwnershipFiling` model.
- XML from outside is parsed with DOCTYPE and entity declarations refused, no DTD or network
  access, and a size limit (NF-S4).
- Trade type comes from the transaction code: P buy, S sell, A grant, M/X/O exercise, F tax
  withholding, G gift, C conversion, everything else "other". A non-derivative purchase reported
  as a disposal, or a sale reported as an acquisition, is "other" (about 40 rows a quarter).
- Value is shares times price, for non-derivative transactions with a positive price.
- Rule 10b5-1 flag, checked in order: footnotes cited by the transaction, then the 10b5-1
  checkbox (2023 onwards), then the remarks. Negated mentions ("not made pursuant to...") don't
  count. The basis used is stored with the flag.
- Tables:
  - `issuer`, with ticker history in `issuer_ticker` (first and last seen; a manual mapping wins).
    Names change only when a newer filing has a different one.
  - `filer`, with a person/entity guess from the name.
  - `filing`, whose public date is the EDGAR filing date.
  - `filing_owner` and `insider_txn`. A filing with several owners stores its transactions once
    and links them to every owner, so values aren't double-counted (F4-5).
  - Trigram indexes on issuer and filer names, for search.
- Loading is idempotent by accession number. A filing fetched as XML replaces a row loaded from a
  data set, keeping the same id and adding the acceptance time, SIC code and full-precision
  numbers. A data set row never replaces XML.
- Amendments are linked to the filing they amend: same issuer, same base form, filed on the
  amendment's date of original submission, at least one owner in common. The latest version
  supersedes the others, whatever order they arrive in (ING-8).
- The SEC data sets put nature-of-ownership text on the wrong row whenever a direct holding comes
  before indirect ones (about 2,000 of 56,000 tables in 2024 Q4). The reader detects this and moves
  the text back. Checked against 75 XML filings: 3 were affected, and all now match.
- Tests use 11 real filings and a subset of the 2024 Q4 data set as fixtures. They cover parsing,
  classification, XML and data-set agreement, and loading: replacement, amendments, multiple
  owners, ticker history and name changes.

### S-02 SEC access and raw archive

- `SecClient` (`src/carney/net/sec.py`) is the only way carney talks to the SEC. Every request:
  - carries the configured User-Agent and goes through the shared rate limiter;
  - is retried on 403, 429, 5xx and network errors with exponential backoff;
  - after a 403 or 429, also holds back every other carney process for 60 or 30 seconds.
- Responses are capped in memory; large files stream to disk.
- `PostgresRateLimiter` spaces requests strictly using one row per remote host in
  `rate_limiter`, so the API, worker and CLI share one budget (default 6 requests/second).
- `RawArchive` keeps every fetched document, recorded in `raw_document` with its URL and SHA-256:
  - stored at `<data_dir>/raw/<source>/<sha256[:2]>/<sha256>`, zstd-compressed and read-only;
  - written once and never rewritten.
- The ingestion pipelines (S-04, S-05) archive every submission, daily index and data set they
  fetch. The feed pages are not archived: they only point at filings, which are.

### S-04 Backfill

- `carney ingest backfill [--since] [--until] [--force]`, or the `carney.sec.insider_backfill`
  job (`--queue`).
- Quarterly data sets first (ING-9). The listing page is the source of truth for the zip URLs.
  - Each quarter is downloaded, archived, read and loaded in batches of 2,000 filings, with a
    commit per batch.
  - 2024 Q4 (38,500 filings, 114,000 rows) takes about a minute and peaks at about 370 MB.
- After the latest data set, the backfill fetches filings one by one: it queues them from the
  daily indexes, then fetches them oldest first.
- Resuming:
  - a cursor per quarter and per daily index day means finished work is skipped;
  - a downloaded zip is reused from the archive;
  - loading is idempotent by accession number, so an interrupted batch simply reloads.
- `--force` reloads quarters, replacing their rows in place (after a parser change).
- Each run is recorded in `ingest_run` with live counters. It can be cancelled: Ctrl-C in the
  terminal, an abort from the job queue, or a request from the status page. All of these stop it
  at the next heartbeat.

### S-05 New filings, hourly and nightly

- First start (NF-U1): the worker queues a bootstrap job. It reads the latest-filings feed and
  the daily indexes for the last 30 days, then fetches newest first, so the UI fills from the top.
  It is queued again on each start until it finishes once.
- Hourly on business days (`schedules.sec_hourly`, `5 * * * 1-5` US Eastern):
  - reads EDGAR's latest-filings feed for Forms 4, 3 and 5, paging until a page brings nothing
    new;
  - then fetches filings from the last 3 days, newest first.
- Nightly (`schedules.sec_nightly`): reads every daily index since per-filing coverage began
  (skipping days already read; the last 2 days are always re-read). It then retries failed
  fetches and loads, up to 5 attempts each.
- The work queue (`sec_index_entry`):
  - Keyed by accession number. Entries are taken with `FOR UPDATE SKIP LOCKED`, so the backfill,
    hourly and nightly jobs can run at once.
  - Each failure is recorded in `parse_error` with its stage (fetch, parse or load) and the
    archived document. Failures never stop the queue.
  - Five fetch failures in a row end the run, since the SEC is then unreachable or blocking.
- `carney ingest reparse` parses archived filings again, without downloading them (ING-7): those
  that failed, those parsed by an older parser (`--outdated`), or specific ones (`--accession`).
- Other commands: `carney ingest latest`, `catch-up` and `bootstrap` run the same pipelines by
  hand. Every `ingest` command takes `--queue` (ING-11).
- Jobs:
  - one running and one queued instance per task at most;
  - a job interrupted by a worker shutdown is retried;
  - a job left running by a crashed worker is requeued within 10 minutes;
  - its run record is marked failed after 15 minutes without a heartbeat.
- Checked against the live SEC with a small run: the latest-filings feed, 40 filings, two daily
  indexes and the 2024 Q4 data set.

### S-06 Status (partial)

- Done: the data the status page will show.
  - `ingest_run`: every run, with status, counters, error and heartbeat.
  - `source_state`: coverage cursors.
  - `parse_error`: failures by stage, retryable.
  - `sec_index_entry`: the queue.
- Done: price sanity checks without market data (NF-R3). A price above $1M a share, a price
  equal to the share count, or a value above $50B is flagged in `insider_txn.flags`, and the row
  gets no dollar value. In 2024 Q4 that caught 23 rows, including a $95 quadrillion "trade".
- To do: the status page and API, retry and trigger buttons, and the remaining NF-R3 checks
  (Form 4 share arithmetic, prices against market data once S-07 lands).
