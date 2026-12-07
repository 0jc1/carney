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
| S-06 | As the operator, a status page shows each source's last run, coverage, counts, errors and running jobs; I can retry failed documents and trigger jobs. | ING-7, ING-10, ING-11, UI-10 | ✅ |
| S-07 | As a user, daily prices, splits and dividends for every disclosed security and the benchmarks are fetched from free providers with fallback, with bad or missing data flagged. | PX-1 to PX-4 | ✅ |
| S-08 | As a user, I search companies and insiders by name, ticker or CIK. | UI-1 | ✅ |
| S-09 | As a user, a company page shows its price chart with insider trades marked and its insider transactions. | UI-2 | ✅ |
| S-10 | As a user, an insider page shows their roles, transactions and returns after each open-market trade. | UI-3 | ✅ |
| S-11 | As a user, a feed lists new insider disclosures, filterable by form, trade type, value and role. | UI-6, UI-8, UI-9 | ✅ |
| S-12 | As a user, checks run after each ingest flag suspect rows (Form 4 share math, duplicate accessions, implausible prices), and the status page shows what they found. | NF-R3 | ✅ |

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

### S-06 Status page, retries and jobs

- `/status` shows, per source (insider filings for now; ING-10):
  - the latest public date loaded and the last successful run;
  - filings and transactions loaded;
  - unresolved failures by stage, and the work queue (pending and failed);
  - rows flagged by the data checks (S-12), by flag.
- It also shows the workers with their last heartbeat, in red when none is registered, so a stopped
  worker is obvious.
- Jobs from the UI (ING-11): fetch latest filings, catch up from the daily indexes, parse failed or
  outdated filings again, and a backfill form (dates, reload loaded quarters). A job already queued
  answers 409, not a duplicate.
- Jobs table: queued and running jobs. A queued job can be cancelled; a running one is asked to
  abort.
- Runs table: every ingestion run with live counters. A running one can be stopped. Older runs page
  in.
- Failed documents (ING-7): stage, error, attempts, and whether the document is archived; the full
  traceback on demand. Select failures and retry them, or retry all:
  - fetch failures, and failures without an archived document, are fetched again;
  - parse and load failures are parsed again from the archive, with no download.
  - The same from the CLI: `carney ingest retry [--id N]... [--queue]`.
- The page polls every 5 seconds while a job is queued or running.
- Freshness (UI-10): every page says "Insider filings through DATE · last updated N ago", from
  `/api/freshness`.
- API: `/api/status`, `/api/freshness`, `/api/runs` (+ cancel), `/api/failures`, `/api/jobs`
  (`POST` queues a job, + cancel). Jobs are queued in the request's database transaction, so a
  refused duplicate leaves nothing behind.

### S-07 Daily prices

- `carney ingest prices [--ticker T]... [--full] [--queue]`, or the `carney.prices.update` job:
  nightly on weekdays at 18:30 US Eastern (`schedules.prices_nightly`), or "Update prices" on the
  status page.
- Securities (PX-1):
  - SEC's list of current tickers (`company_tickers_exchange.json`, archived) names every listed
    share class of the companies in the filings. A company's first class is its main one.
  - SEC's current ticker joins the company's ticker history (ID-2) and becomes its ticker, so
    "NASDAQ:DHC" in a filing doesn't matter once the company is listed.
  - Companies no longer listed get a security from the ticker in their filings, cleaned up
    ("GEF, GEF-B" → GEF; "[NONE]" and foreign listings → none), unless a listed company now uses
    it.
  - When a ticker passes to another company, its stored prices are dropped and fetched again.
  - The benchmarks (`prices.benchmarks`, default SPY, IWM, QQQ) are always included.
  - On 2024 Q4 data: 5,060 securities, 4,438 of them listed.
- Providers (PX-2), tried in order (`prices.providers`):
  - Yahoo Finance through `yfinance`, about 1,800 requests an hour.
  - Tiingo with a free API key, 50 requests an hour. It is skipped without a key, and only asked
    about listed securities: free tiers are too small to spend on delisted ones.
  - A provider is dropped for the rest of a run after its quota runs out or 5 failures in a row.
    If every provider is dropped, the run stops and the rest waits for the next one.
  - Stooq (DS-9) is not used: since 2026 its downloads need a key obtained through a captcha, and
    every page runs a browser check that scripts may not bypass (C-2). Naming it in
    `prices.providers` is an error that says so.
- Storage (`price_bar`, `corporate_action`):
  - Bars are stored as traded, not adjusted for later splits: history never changes, and filing
    prices compare directly. Yahoo's split-adjusted numbers are converted back with the splits in
    the same response.
  - Splits and dividends are kept as actions.
  - `adj_close` is the total-return close, recomputed when an action changes. It matched Yahoo's
    "Adj Close" for AAPL across its 2020 split.
  - Each bar records its provider; `price_series` records, per security, the provider, status,
    dates, counts, failures and checks (PX-3).
- Updates: each run fetches 10 days of overlap. If the overlap no longer matches what is stored
  (the provider revised its history, or a split was missed), the whole history is fetched again
  and replaced. Today's bar waits until 18:00 US Eastern, when the close is final.
- What is due: new securities; listed ones and benchmarks behind the last weekday, at most every
  12 hours; failures (each run up to 3 times, then weekly); securities with no data again after a
  week (listed) or a month (delisted). A delisted security's history is final.
- No history (PX-4): a security no provider has prices for is recorded with each provider's
  answer, for the backtests' bias report (BT-8). Yahoo has nothing for many delisted companies,
  and sometimes just a last day.
- Checks:
  - Suspicious bars are flagged (PX-3): a price of zero or less, a close outside the day's high
    and low, a split-adjusted move above `prices.jump_threshold`, and more than six days since
    the previous bar.
  - Filing prices against market prices (NF-R3): every open-market trade in the filings is
    compared with that day's range (15% tolerance). A series where most of at least 3 trades fall
    outside it is marked as disagreeing: probably another company's prices under a reused
    ticker. On the dev data, AAPL's 22 trades and WWD's 15 all fell inside.
- The status page shows the latest day with prices, the last run, securities by state, providers,
  suspicious bars and the filing check.
- Limits:
  - Filings don't say which share class a trade was in; trades are compared with each of the
    company's classes.
  - Importing a CSV price archive (SRS Q-1) is not done yet.

### S-08 Search

- `/search?q=`, also reached from the box in the header (UI-1).
- Companies by CIK (with or without leading zeros), ticker, former ticker or name. Insiders by
  name or CIK.
- Every word has to match, in any order, so "tim cook" finds COOK TIMOTHY D.
- Ranking: CIK, ticker, former ticker, exact name, name prefix, then trigram similarity.
- Each insider result shows their latest role and company. Each result shows its latest filing
  date.
- Funds, 5% holders and members of Congress join the search with their phases.

### S-11 Insider feed

- `/feed`: insider transactions, newest disclosure first (UI-6). Amended filings show only their
  latest version.
- Disclosure order uses the EDGAR acceptance time, or the start of the filing date (US Eastern)
  when that is unknown. Stored as `insider_txn.public_at` (migration 0004).
- Filters:
  - form, trade type, role, minimum value, disclosure dates;
  - leave out 10b5-1 plan trades;
  - shares only or derivatives only;
  - holdings (left out by default).
- Presets: open-market buys, sells, buys of $1M+, unplanned sells by officers.
- Filters live in the URL, so a filtered feed can be bookmarked.
- Sort by disclosure time, trade date or value, either way, on the server. Pages are fetched with
  a keyset cursor ("Load more"). On 2024 Q4 (114,000 rows) every page answers in under 100 ms.
- CSV (UI-8) streams every matching row, up to 100,000, with exact numbers. Cells starting with
  `= + - @` are prefixed with `'` so spreadsheets don't run them as formulas.
- Every row links to the filing on EDGAR (UI-9). A row flagged by the price checks shows
  "⚠ unchecked" instead of a value.
- Still to come from UI-6: filtering by issuer market cap (needs S-07 prices and shares
  outstanding) and by watchlist (phase 5).
- Tables: the SRS suggests TanStack Table (§2.7). carney uses its own small components instead:
  - transaction tables are sorted, filtered and paged by the server, so a client-side table
    library has nothing to do there;
  - the short tables (a company's insiders, an insider's companies) use a generic `DataTable` with
    sorting, a text filter and CSV.
  - The status page's lists of runs, jobs and failures are operational, newest first, and not
    exported.

### S-09 Company page

- `/company/{cik}` shows the name, ticker, CIK and a link to the company's filings on EDGAR (UI-2).
  It also shows:
  - open-market buying and selling over the last 90 and 365 days (value, trades, insiders);
  - a price chart with the insiders' open-market trades marked on it (below);
  - every insider with their roles, filing count, first and latest filing, and what they bought
    and sold (with how many trades were under a 10b5-1 plan);
  - the company's transactions, with quick filters.
- The chart (`GET /api/issuers/{cik}/chart`, TradingView Lightweight Charts):
  - daily closes, adjusted for later splits so splits don't show as cliffs; splits are marked;
  - open-market purchases (▲ below the line) and sales (▼ above it) of shares, grouped by day,
    from the current version of each filing. Markers are larger for days of $1M or more. Shape
    and position tell buys from sells as well as colour, and the two colours stay apart for
    colour-blind readers in light and dark mode;
  - markers at the trade date or at the disclosure date (the first trading day on or after it),
    with or without 10b5-1 plan trades;
  - 3M, 1Y, 3Y and All. It opens on the shortest range that still shows the latest trade;
  - a crosshair tooltip with the close and, on trade days, what was bought or sold and by whom;
  - a share-class picker when the company has more than one class with prices;
  - the bars shown as CSV (split-adjusted, not dividend-adjusted).
- When there are no prices the chart says why: no ticker, not fetched yet, no provider has the
  ticker, or fetching failed. It warns when most filing prices fall outside the day's range
  (probably another security's prices, see S-07).

### S-10 Insider page

- `/insider/{cik}` shows the insider's companies with roles, filing counts and totals bought and
  sold, and their transactions, with a link to their filings on EDGAR (UI-3).
- Returns after each open-market purchase and sale (`GET /api/filers/{cik}/returns`):
  - One row per filing and side: all of a filing's trades became public together. Only the
    current version of an amended filing counts, from its own (later) public date.
  - Entry is the first opening price after the filing became public (BT-1). With an EDGAR
    acceptance time, that is the same day's open if accepted before 9:30 ET, otherwise the next
    trading day's. The quarterly data sets have no time, so their entries are the first open
    after the public date.
  - Exit is the close 5, 20, 60 and 120 trading days later, counting the entry day. Returns are
    total returns (the entry open is scaled by the day's `adj_close / close`), raw and against a
    benchmark over the same days (SPY by default, any of `[prices] benchmarks`).
  - Each company is priced by its main security with prices, as on the company chart. A horizon
    that hasn't passed yet shows "not yet"; one past the end of a series that stopped (delisted)
    shows "prices end". With no price within six days of the disclosure, there is no return.
  - Summary per side and horizon: average, median, share beating the benchmark, standard error
    and count (AN-5's measures). Filings made entirely under a 10b5-1 plan are left out unless
    ticked, and so are securities whose prices don't match the filings (S-07).
- The calculation is in `carney/analytics/returns.py`, without database access, for AN-5 and the
  phase 3 backtests to reuse.

### S-12 Validation checks

Flags live in `insider_txn.flags`; the status page counts rows by flag, and transaction tables
show them.

- Price sanity without market data: a price above $1M a share, a price equal to the share count,
  or a value above $50B. These rows get no dollar value ("⚠ unchecked"). In 2024 Q4 that caught
  23 rows, including a $95 quadrillion "trade".
- Form 4 share arithmetic (`share_math`): within a filing, the shares directly owned after a
  transaction must equal the holdings after the row before, plus what was acquired or minus what
  was disposed, within a share. Checked when a filing is parsed.
  - A run of rows reporting the same holdings is checked as a whole, since the form allows one
    figure after several transactions.
  - Indirect holdings aren't checked: several trusts or companies often share one row label.
  - Rows are taken in filing order, which breaks fewer chains than date order.
  - In 2024 Q4 this flags 414 of 114,000 rows (in about 250 filings), for example holdings
    typed a thousand times too small, or a sale marked as acquired.
- Filing prices against market prices: per security (`mismatch`, see S-07), and per trade
  (`off_market`). An open-market trade whose price is more than 15% outside the day's range for
  every security of the company is flagged, unless that security's prices disagree with most
  filings (then its prices are the suspects). This runs after each price update and removes flags
  that no longer hold.
- `share_math` and `off_market` are warnings: the value stays, with a ⚠ beside it.
- Duplicate accessions: prevented by construction. Filings are unique by accession number, and
  loading replaces in place.
- Still to come: 13F totals against the cover page (phase 2). Holdings across filings (the first
  row against the insider's previous filing) aren't compared: gifts, splits and unreported
  changes break that chain too often to tell errors apart.
