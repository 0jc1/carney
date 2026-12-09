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

## Phase 2: 13F holdings, CUSIP mapping, fund pages, consensus screener

| # | Story | SRS | Status |
|---|---|---|---|
| S-13 | As a user, 13F filings (holdings reports, notices, combination reports and their amendments) are stored as reported, with amendments applied, puts and calls kept apart and totals checked against the cover page. | 13F-1 to 13F-4, 13F-6, ING-8, NF-M2, NF-R3 | ✅ |
| S-14 | As the operator, 13F filings are backfilled from 2020 with the quarterly data sets, the last two quarters load on first start, and new filings arrive hourly. | ING-1 to ING-3, ING-9, NF-U1 | ✅ |
| S-15 | As a user, the securities in 13F filings are mapped to tickers and companies from free sources, with history. | ID-1 to ID-3 | ✅ |
| S-16 | As the operator, I review unresolved and low-confidence CUSIP mappings and override them. | ID-4 | ✅ |
| S-17 | As a user, each manager's positions show their quarter-over-quarter change (new, added, reduced, sold out), adjusted for splits, with filings whose values are a thousand times off corrected. | 13F-2, 13F-5, NF-R2 | ✅ |
| S-18 | As a user, a fund page shows a manager's holdings, changes, history and sectors. | UI-4 | ✅ |
| S-19 | As a user, a consensus screener shows what funds bought, sold and held most this quarter. | AN-3, UI-7 | ✅ |
| S-20 | As a user, search finds funds, and a company page shows its institutional holders. | UI-1, UI-2 | ✅ |

Phase 2 checked by hand on the dev database (13F filings of March to August 2026), December 2026:

- Eight filings' information tables, fetched from EDGAR and totaled with a separate parser, match
  what carney stored: row count, dollar value and shares. They were Berkshire Hathaway's and
  Renaissance's Q2 2026 reports; Oaktree's Q1 original and both restatements; and Vanguard
  Capital Management's Q1 original, restatement and "new holdings" amendment.
- Amendments applied: Oaktree's Q1 counts only its last restatement ($6.56B, 147 rows).
  Vanguard's counts its restatement plus the new holdings ($4.04T), matching EDGAR to the dollar.
- Splits: none in the price data for Q2 2026, so the eight largest were inferred from holders'
  shares (VUG 6:1, KLAC 10:1, BKNG 25:1, HON 1:2, …). NVDA's June 2024 split falls outside the
  loaded quarters.
- Pages respond within NF-P1's 1 s: fund page, screener, company holders and search (see S-18
  to S-20). They were clicked through in the browser and render at 390 px wide.

## Phase 3: backtest engine, insider and 13F templates, attempt log, bias report

| # | Story | SRS | Status |
|---|---|---|---|
| S-21 | As a user, a backtest engine fills each decision no earlier than the first open after its disclosure was public, with costs, slippage, position sizing and limits, total-return prices, and delisted securities sold or written off; tests prove it can't look ahead. | BT-1, BT-3, BT-4, BT-11, NF-M3 | ✅ |
| S-22 | As a user, every backtest is stored for good with its parameters and the data it saw, runs in the background with progress and can be cancelled, and the log shows how many variants I have tried. | BT-7, BT-13, AD-2 | ✅ |
| S-23 | As a user, a backtest reports its equity curve against benchmarks and its returns, risk and trading statistics, year by year, with the holdout period shown apart as the only out-of-sample evidence. | BT-5, BT-6 | ✅ |
| S-24 | As a user, each backtest says how many signals it skipped and why (no prices, unresolved securities, unparsed documents, capacity), with a standing note on survivorship bias. | BT-8 | ✅ |
| S-25 | As a user, insider clusters (several insiders, or the CEO or CFO, buying within a window) are listed in a screener and can be backtested. | AN-1, BT-2, UI-7 | ✅ |
| S-26 | As a user, I backtest copying one fund or several, or the funds' consensus top holdings, from each 13F's filing date, next to the "as-held" result no copier could get. | BT-2, BT-9, BT-1 | ✅ |
| S-27 | As a user, any filtered set of insider trades shows its forward returns against a benchmark, and can be backtested with a fixed hold. | AN-5, BT-2 | ✅ |
| S-28 | As a user, I start, follow, read and compare backtests in the UI, with the notice that backtests don't predict future results. | BT-5 to BT-7, BT-12, BT-13, NF-C3, NF-U2 | ✅ |

Phase 3 checked by hand on the dev database, December 2026:

- Prices: the dev database priced few securities, so prices were fetched from Yahoo for 272
  tickers (the benchmarks, the clustered issuers and the larger 13F holdings), giving 260 usable
  series. The SEC ticker list wasn't refreshed: without an SEC User-Agent in `carney.toml`,
  `carney ingest prices` and the worker won't start.
- Every template ran end to end through `runner.execute`, the job's own code path, and
  produced the full report, bias report and attempt count. Times are well within NF-P5's 60 s:
  `insider_cluster` (October 2024 to June 2025, holdout from December 2024) 0.3 s, `event_filter`
  0.2 s, `fund_copy` on Berkshire Hathaway 0.1 s (as-weighted and scaled), `multi_fund_copy`
  0.1 s, and `consensus_top_n` from January 2020 5.7 s.
- Variants: the two Berkshire `fund_copy` runs show 2 variants tried, and so do the two
  `multi_fund_copy` runs.
- No look-ahead: all 75 13F trades entered after their filing's filed date (a SQL check of
  `run_trade` against `filing_13f`).
- Weights: Berkshire's Q2 2026 rebalance (AAPL 22.04%, AXP 17.14%, KO 10.86%, GOOGL 9.41%, BAC
  9.20%, CVX 4.67%, …) matches a separate SQL recomputation from `holding_13f`. It was not
  compared with EDGAR's information table again, which would need the SEC User-Agent; phase 2
  already checked that table against what carney stored.
- The `consensus_top_n` run from 2020 trails SPY by 141 points: the dev database's 13F filings
  start in 2026, so the run holds cash until then. That is the data, not the engine.
- Pages: the attempt log, the new-run form, run pages and compare were clicked through at
  1280 px; the attempt log, form and run page also at a real 390 px viewport, with no horizontal
  overflow (see S-28).

## Phase 4: Congress PTRs (House, then Senate), member pages, Congress template

| # | Story | SRS | Status |
|---|---|---|---|
| S-29 | As a user, members of Congress are known with their chamber, state, district, party, terms and current committees, and every report's filer is matched to one. | CG-7 | ✅ |
| S-30 | As a user, House trade reports (PTRs) since 2020 are loaded daily: each transaction's member, owner, asset, type, dates and amount range, with its reporting lag and late filings flagged; scanned reports are listed as unparsed. | CG-1 to CG-4, CG-8, ING-6 | ✅ |
| S-31 | As a user, the assets members traded are linked to companies and priced securities by ticker or name, and I review and override the ones that aren't. | ID-3, ID-4 | ✅ |
| S-32 | As a user, I see the documents that couldn't be parsed, with links to the originals, and enter or correct a report's rows by hand; my rows survive re-parsing. | CG-4, CG-6 | ✅ |
| S-33 | As a user, Senate PTRs are loaded the same way, through the eFD's terms page; when the site refuses automated access the source turns itself off and says why. | CG-1, CG-2, NF-C2 | ✅ |
| S-34 | As a user, a member page shows their trades, reporting lag, holdings implied by their trades and returns after them, and search finds members. | UI-5, UI-1 | ✅ |
| S-35 | As a user, a company page shows Congress trades, a screener lists the largest ones, and the feed lists new ones. | UI-2, UI-6, UI-7 | ✅ |
| S-36 | As a user, I backtest copying members, a chamber or a party from each report's filing date, next to trading on the trade date, which no copier could. | BT-2, BT-1, BT-3, BT-8 | ✅ |

Phase 4 checked by hand on the dev database (this year's House reports), December 2026:

- Reports: 437 electronic House PTRs, all parsed (acceptance #1 asks 95%), and 58 scans listed as
  unparsed with links. 20 rows drawn at random were compared with a separate text extraction of
  their archived PDFs: date, type, both ends of the amount range and the asset's name match in
  all 20 (acceptance #2).
- Senate: not checked live. The eFD refused scripted access from this machine during planning,
  and turning the source on accepts its terms for the operator (see S-33).
- Pages: member, trades, holdings and returns, the Congress feed and screener, a company's chart
  and trades, search and the unparsed list all answer within 120 ms (NF-P1's 1 s), and were
  looked at in Chrome at 1280 px and at a 390 px viewport (S-34, S-35).
- The Congress template ran end to end with its bias report (S-36, acceptance #5).

## Phase 5: Schedules 13D/G, Form 144, watchlists and alerts, sweeps, polish

| # | Story | SRS | Status |
|---|---|---|---|
| S-37 | As a user, Schedules 13D and 13G are loaded hourly and nightly: each holder's stake (shares, percent, class, CUSIP, purpose) from the XML forms, and best-effort with a confidence from older text filings, chained per holder and company. | 13D-1 to 13D-3, ING-1 to ING-3 | ✅ |
| S-38 | As a user, a company page lists its 5% holders and their stake history, a holder page lists their stakes, and the feed, search and a screener of new activist stakes show them. | UI-1, UI-2, UI-6, UI-7, NF-U3 | ✅ |
| S-39 | As a user, Form 144 notices of proposed sales are loaded and matched to the Form 4 sales that followed them. | 144-1, 144-2 | ✅ |
| S-40 | As a user, a company page, insider page, the feed and a screener show Form 144 notices and whether a sale followed. | UI-2, UI-6, UI-7 | ✅ |
| S-41 | As a user, I backtest following 13D activist stakes, exiting on a fixed hold or when the stake falls. | BT-2 | ⬜ |
| S-42 | As a user, I sweep a strategy over a grid of parameters and see the variants ranked on the training period, with the holdout beside them and a warning about luck. | BT-10, BT-7 | ⬜ |
| S-43 | As a user, I keep watchlists of companies, insiders, funds, holders and members, and filter the feed to them. | AL-1, UI-6 | ⬜ |
| S-44 | As a user, alert rules fire once per new disclosure that matches them, and I read the alerts in the app. | AL-2, AL-5 | ⬜ |
| S-45 | As a user, alerts are also sent by email, webhook or ntfy, at once or as a daily or weekly digest, exactly once per channel. | AL-3, AL-4, AL-5, NF-S2, NF-S3 | ⬜ |
| S-46 | As a user, the new pages are consistent, explained and usable on a phone; phase 5 is checked by hand. | NF-U2, UI-6 | ⬜ |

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
- 13F totals against the cover page: see S-13. Holdings across filings (the first
  row against the insider's previous filing) aren't compared: gifts, splits and unreported
  changes break that chain too often to tell errors apart.

### S-13 13F filings

Each 13F filing is a `filing` row (no issuer) plus a `filing_13f` row for its cover and summary
pages. Its information table goes to `holding_13f` as reported. Code is in
`carney/sources/sec/form13f/`; S-14 fetches them.

- Two parsers, one result (`Form13F`):
  - the quarterly data sets (`bulk.py`);
  - EDGAR full submissions (`xml_parser.py`).
  - Tests check that both give the same filing, row for row, for five real filings: before and
    after 2023, a notice, a combination report, and a "new holdings" amendment.
- What is stored (13F-1, 13F-4, 13F-6):
  - from the cover and summary pages: manager, quarter (period of report), report type
    (holdings, notice or combination), amendment number and type, entry and value totals, and
    whether confidential holdings were left out;
  - the other managers included in the report;
  - for notices and combination reports, the managers that report for this one;
  - every row as filed. Puts and calls are separate rows (`put_call`), never added to shares.
- Values stay in the units filed: `value_unit` is 1000 for filings before 2023-01-03, else 1
  (13F-2). The ×1000 unit check needs prices across managers, so it comes with S-17.
- CUSIPs (`carney/sources/identifiers/cusip.py`): check digits are validated. Lost leading zeros
  and missing check digits are repaired when the check digit confirms the fix; the filed value is
  kept in `cusip_reported`. Unfixable CUSIPs and placeholders (`000000000`) are flagged, not
  dropped.
- Unreadable numbers and codes become null, with a row flag (`bad_value`, `bad_code`, ...).
- Checks (NF-R3), recomputed whenever rows change:
  - `total_mismatch`: the rows' sum is off the cover total by more than rounding (one unit per row,
    or 0.5%);
  - `count_mismatch`: the row count differs from a non-zero entry total;
  - `missing_table`: no rows, but an entry total above zero.
  - An entry total of 0 with rows present is common filing-agent output and is not flagged.
- Amendments (13F-3, ING-8) are resolved per manager and quarter (`amendments.py`), whatever order
  the filings arrive in:
  - the first 13F-HR is the report; a restatement replaces everything so far; a "new holdings"
    amendment adds to it; a 13F-HR filed again replaces it (flag `refiled`);
  - the label is checked: a "new holdings" amendment most of whose rows repeat positions already
    reported (same CUSIP, amount and put/call) is a restatement, and an unlabeled amendment is
    whichever its rows say (flag `amendment_type_guessed`). Amounts count because some "new
    holdings" add rows in a security the report already lists;
  - a restatement without rows amends the cover only (`empty_restatement`); one much smaller than
    what it replaces is flagged `partial_restatement`;
  - an amendment whose original isn't loaded stands alone (`orphan_amendment`) until it arrives;
  - superseded filings point at the current version, and `effective_from`/`effective_to` record
    when each filing's holdings were current, for phase 3's as-of-date views.
  - Notices take no part.
- Loading (`loader.py`): rows go in with COPY. A filing already loaded is skipped; an EDGAR
  document replaces a data set row in place. Each write holds an advisory lock on its managers
  (hashed into 64 buckets) before it reads anything, so a backfill and the hourly pass can't
  resolve one manager's amendments from partial views. Loads mark their quarter and the next
  dirty for S-17's rebuild (`quarter_13f`).
- The data set reader streams the 400 MB information table. A filing's rows are contiguous but not
  in document order, so they are sorted by `INFOTABLE_SK`. Quoted fields are unquoted per field,
  so a stray quote can't swallow the rest of the file.
- Measured on the Jun–Aug 2026 data set (11,852 filings, 3.83M rows):
  - reading takes 24 s; loading takes 112 s in batches of 2,000 filings or 50,000 rows, with a peak
    of 165 MB;
  - it takes 700 MB in the database, so 2020 to now will be about 14 GB;
  - a second load skips everything in 33 s;
  - flags raised: 207 orphan amendments (originals in an earlier window), 131 count and 101 total
    mismatches, 20 guessed amendment types, 5 partial restatements.
- Fixtures (`tests/fixtures/sec/form13f/`): real data set subsets from 2022 Q4 (values in
  thousands) and Jun–Aug 2026 (dollars), and five full submissions.

### S-14 13F backfill, bootstrap, hourly and nightly

The 13F pipelines (`carney/sources/sec/form13f/ingest.py`) run like the Form 3/4/5 ones (S-04, S-05)
under their own source, `sec-13f`: their own runs, cursors, failures and jobs.

- Backfill (ING-2, ING-9): `carney ingest backfill` loads 13F alongside Forms 3/4/5 (`--source 13f`
  for 13F alone), or the `carney.sec.form13f_backfill` job.
  - The data set page lists quarterly zips through 2023, then windows named by filing date
    (`01jun2026-31aug2026`). Both are read from the link, and each loads only the filings filed
    in the requested range, so a window can be loaded in parts.
  - Batches of 2,000 filings or 50,000 rows, a commit and a heartbeat after each. An interrupted
    window loads again from the archived zip, skipping what is already in (tested by failing the
    second batch).
  - After the latest data set: the daily indexes, then filing by filing. An amendment fetched this
    way joins the data set's filings of the same report.
  - Loading code shared with Forms 3/4/5: `carney/sources/sec/datasets.py` downloads, archives and
    remembers each zip.
- First start (NF-U1): once the Form 3/4/5 bootstrap finishes, the worker queues a 13F bootstrap:
  a backfill of the last `form13f.bootstrap_months` months (6), which holds the last two
  quarters. It is queued again on each start until it finishes once.
- Hourly: EDGAR's latest-filings feed for 13F-HR and 13F-NT, then filings from the last 3 days.
  Amendments the feed doesn't list under those types arrive with the nightly pass.
- Nightly: the daily indexes since the start of coverage, skipping days the data sets cover, and
  failed fetches again.
- `reparse` and `retry` work for 13F as for Forms 3/4/5. Every `carney ingest` command but
  `bootstrap` takes `--source insider|13f|all` (default all); `bootstrap` takes `--source` and
  `--months`.
- `[form13f] enabled = false` stops the scheduled 13F jobs and the bootstrap, and leaves 13F out of
  `--source all`. Jobs queued by hand still run.
- Status page:
  - a 13F card: filings, managers, holdings, quarters, failures, queue, and filings by flag;
  - a selector picks which filings the job buttons and the backfill form work on;
  - retrying failures queues one job per source the failures belong to (`{"job": "retry"}`);
  - failures and runs show their source.
- API: job kinds `form13f-latest`, `-catch-up`, `-bootstrap` (`months`), `-backfill`, `-reparse`,
  `-retry`, and `retry`. `POST /api/jobs` returns every job it queued (`job_ids`).
- Tests (`tests/integration/test_form13f_pipeline.py`) use a fake SEC serving the listing, both zip
  styles, daily indexes, the feed and full submissions.
  - Backfill with the tail; a rerun downloads no zips.
  - Interrupted and partial windows completed later without duplicates.
  - Bootstrap range; hourly feed; parse failures recorded under `sec-13f`.
  - The bootstrap ordering (`tests/integration/test_jobs.py`).
  - The CLI's source choice (`tests/unit/test_cli.py`).

### S-15 CUSIP to ticker mapping

13F filings name securities by CUSIP. `carney/sources/identifiers/mapping.py` maps each to a
ticker and a company, and keeps what it found in `cusip_map`: one row per CUSIP, with its
source, its confidence and a note on why (ID-1). A run:

- Collects the CUSIPs of quarters whose filings changed. It records the name and class filers
  most often gave, and the long value and holders in the CUSIP's latest quarter.
- Reads SEC's Official List of 13(f) Securities (`list13f.py`). The text files are fixed width
  (since 2020); the page is checked weekly for a new quarter. Its names are a second spelling for
  the checks below.
- Asks OpenFIGI (`net/openfigi.py`) about pending CUSIPs, most valuable first:
  - 10 CUSIPs a request at 25 requests a minute without a key, 100 at 25 every 6 seconds with
    one. The pace is shared through the database, and a 429 holds every process back.
  - Requests carry a generic `carney` User-Agent and nothing but CUSIPs. Responses are archived.
  - The run stops after `openfigi.max_minutes_per_run` (60) and the next one continues (SRS Q-3).
- Takes the US composite listing's ticker (`figi.py`), or another US exchange's. Bonds,
  foreign-only and delisted securities (Bloomberg's `1234567D` placeholders) are `unlisted`.
  Preferreds count as listed.
- Finds the company: the ticker's owner in SEC's ticker list when the names agree. Otherwise a
  company whose Form 3/4/5 filings used the ticker and whose name agrees (a ticker may have been
  reused: ID-2). A ticker owned by a company with another name is kept at low confidence, with no
  company. Names are compared loosely (`names.py`): first words, 13F abbreviations allowed.
- Matches what OpenFIGI doesn't know, and invalid CUSIPs, by name against SEC's ticker list and the
  companies in the database: low confidence, never for a company with more than 3 tickers.
- Creates companies for new CIKs, so the nightly price job prices them (ID-3).
- Links each mapping to its priced security when the security belongs to the same company. Links
  are recomputed after each mapping run and each price run; a stale link is cleared.
- Marks the quarters whose mappings or links changed for rebuilding (S-17).
- Records how much of the latest complete quarter's long value has a ticker and a priced security
  (SRS acceptance #3). "Complete" means 50 days past the quarter end, with holdings reports in
  numbers.
- Runs at the end of every 13F backfill, bootstrap and nightly job; also `carney ingest cusips`
  (`--cusip`, `--retry-not-found`, `--minutes`), the `carney.cusips.map` job and a status-page
  button. An OpenFIGI or SEC failure doesn't fail the load. One run at a time (advisory lock).
- `ticker_as_of(issuer, date)` (`tickers.py`) resolves a company's ticker on a day from
  `issuer_ticker` (ID-2).
- Status page: a CUSIP card with the coverage against the 95% target, counts by status, low
  confidence, overrides, and whether an OpenFIGI key is set.
- Live run on the dev database (Jun–Aug 2026 window, no OpenFIGI key, 20-minute limit):
  - collected 143,320 CUSIPs from 101 quarters (late and amended filings reach back years), and
    12,462 names from SEC's 2026 Q3 list;
  - 470 OpenFIGI requests (about 2.5 s each, the odd 429 absorbed): 4,087 mapped, 304 unlisted,
    309 not found; 6,306 matched by name (mostly CUSIPs with bad check digits: filer typos);
  - 6,471 security links; 100 quarters marked for rebuilding; 230 MB peak memory;
  - **96.9% of Q2 2026's long value has a ticker** (target 95%), with the rest of the queue left
    for later runs.
  - Non-US CUSIPs (CINS, first character a letter) are only found as OpenFIGI's `ID_CINS`; asked
    as `ID_CUSIP` they came back "not found" and fell to name matching. Fixed after this run:
    G54950103 → LIN, G0593M107 → AZN and N07059210 → ASML now map through OpenFIGI.
- Deferred: SIC codes for companies only held by funds (S-18 needs them for sectors), and mapping
  by CUSIP-6 issuer prefix (unsafe for fund trusts with many series).
- Tests: a fake OpenFIGI with real CUSIPs from a filing; the name checks; listing choice; the
  13(f) list parser on real lines from 2020 and 2026; 429 handling; overrides; time limit; links
  following securities; coverage.

### S-16 Mapping review

- `/status/cusips` (linked from the CUSIP card): mappings that need review are the ones not found,
  invalid, low confidence or delisted, without an override, most valuable first. Other views:
  all, and overrides. Search by CUSIP, ticker or name, sort, page.
- Each row shows what filers, SEC's 13(f) list and OpenFIGI call the security, the quarters it was
  held, its value and holders, and the mapping with its source, confidence and note.
- An override sets a ticker, a company CIK, or "not a listed security", with a note (ID-4).
  It is stored in `cusip_override` and applied at once: the mapping changes, the security is
  relinked and the quarters holding it are marked for rebuilding. Mapping runs never look an
  overridden CUSIP up again and reapply overrides each run. Removing an override sends the CUSIP
  back to the queue.
- API: `GET /api/cusips` (`view`, `status`, `confidence`, `q`, `sort`, `order`, `offset`,
  `limit`), `GET /api/cusips/{cusip}`, `PUT` and `DELETE /api/cusips/{cusip}/override`.

### S-17 Changes quarter over quarter

`carney/sources/sec/form13f/derive.py` turns each quarter's holdings into positions and their
changes, and summarizes them per manager and per security (13F-5, NF-R2).

- A position is a manager's rows for one security and one kind (SH, PRN, CALL, PUT) in its current
  report. CUSIPs linked to one priced security are one security, so a CUSIP that changed (a reverse
  split, say) doesn't look like a sale and a purchase; unlinked CUSIPs stand alone.
- Changes: `new`, `added`, `reduced`, `unchanged` (within 0.1%, for cash in lieu of fractional
  shares), `sold_out`, and `first_report` when the manager filed no holdings report the quarter
  before. A manager that hasn't filed this quarter yet sells nothing.
- Splits: previous shares are adjusted by the splits in the price data with ex-dates between the
  quarter ends, unless holders' shares don't show it (`split_unconfirmed`). A split missing from
  the price data is inferred when at least 10 holders' median share ratio is within 2% of a split
  ratio (2 to 50, their inverses, 3:2, 5:4): `split_inferred`.
- Units (13F-2): each filing's implied prices are compared with other filers' for the same CUSIPs
  (CUSIPs held by at least 5 filings, at least 3 such rows). A median ratio of about 1000 or
  1/1000 sets `unit_fix` (×0.001 or ×1000) and the flag `units`; the reported values are kept.
- `manager_quarter_13f`: the filings in the report, reported and long value, positions, options,
  top-10 weight, counts of each change, bought and sold at the manager's own implied prices (a
  sale capped at the position's value the quarter before, so one wrong share count can't make it
  bigger than the position was), and turnover (min(bought, sold) over the average long value).
- `security_quarter_13f`: holders, holders the quarter before (of managers that filed both), new,
  added, reduced, unchanged and sold-out holders, shares, value, bought, sold, and the split
  applied.
- The same SQL serves the rebuild (all managers) and the pages (one manager, or one company's
  CUSIPs), so pages show what the summaries counted.
- Rebuilds: quarters whose filings, unit fixes, mappings or splits changed are rebuilt oldest
  first, one transaction each, under an advisory lock. The 13F backfill, bootstrap and nightly jobs
  rebuild after mapping CUSIPs; also `carney rebuild 13f` (`--quarter`, `--all`, `--queue`), the
  `carney.sec.form13f_rebuild` job and a status-page button. The status page counts quarters
  waiting to be rebuilt.
- Live, on the dev database (13F filings of March to August 2026: Q1 and Q2 2026 complete):
  - Q1 2026 (3.8M rows) rebuilds in 31 s and Q2 2026 (3.5M rows) in 42–45 s; all 101 quarters
    in 143 s. The database does the work: the process stays under 100 MB.
  - Unit fixes: 340 filings in Q1 and 336 in Q2 (about 4%), all but one reported in thousands
    after 2023 (T. Rowe Price's $999M is $999B). The other one reported dollars ×1000.
  - Splits inferred: 64 in Q2 (VUG 6, KLAC 10, BKNG 25, HON 1:2, …) and 17 in Q1, because the dev
    database has prices for few securities. Without them KLAC showed $329B of net buying.
  - Q2 2026: 8,734 of 8,857 managers also reported Q1; median turnover 4.8% (BlackRock 1.6%,
    JPMorgan 8.9%).
- Tests (`tests/integration/test_form13f_derive.py`): two synthetic quarters with a recorded
  split, an unconfirmed one, an inferred one, a CUSIP change, puts and calls, first reports, a
  manager that hasn't filed yet, a filing in thousands; the turnover and top-10 arithmetic; page
  queries equal the rebuild; an incremental rebuild equals a full one; a new split marks its
  quarter dirty.

### S-18 Fund page

- `/fund/<CIK>`: the manager's name, CIK, file number, EDGAR link, the other managers its reports
  include, and its latest notice (13F-NT: whose reports hold its positions) on one line. Filers
  that also file Forms 3/4/5 link to their insider page; the insider page links back, and sends
  a filer with only 13F reports to its fund page.
- A quarter picker (period of report) and tiles for the quarter: long value and its change, positions
  and options, top-10 weight, turnover, new and sold-out positions, and the public date. Filing
  flags (totals, amendments, units) are listed; a notice says when the quarter awaits a rebuild.
- Holdings, paged and sorted on the server: shares, value, weight, change, change in shares and
  percent (after splits; a split applied is named), and the value the quarter before. Filters:
  kind (long, options, shares, principal, calls, puts), change, and a search by ticker, name or
  CUSIP. CSV of every matching row (up to 100,000). Each row opens to the position's history, as
  reported each quarter. The quarter's filings link to EDGAR (UI-9) with their amendment type and
  unit correction.
- Long value by quarter (columns, one hue, the latest labeled, every value on hover and focus) and
  the quarters table (sortable, CSV); sectors as ranked bars by SIC major group.
- SIC codes: companies only held by funds get theirs from SEC's submissions API during mapping
  runs, most valuable first, 500 a run (`sources/identifiers/sic.py`); a company without one is
  marked so it isn't asked again.
- API: `GET /api/managers/{cik}`, `/holdings` (`quarter`, `kind`, `change`, `q`, `sort`, `order`,
  `offset`, `limit`), `/holdings.csv`, `/positions?key=`, `/sectors`; `GET /api/filers/{cik}`
  says `is_manager` and `has_insider_filings`.
- Live, on the dev database: BlackRock (6,007 positions) loads in 0.5 s, its CSV in 1.4 s;
  State Street's holdings in 0.1 s; a position's history in 0.2 s (NF-P1).
- Deferred: "as-held" versus "copy" performance (phase 3, BT-9); the page says so.
- Tests (`tests/integration/test_funds_api.py`): paging past the end, sorting, filters, CSV, unit
  corrections shown, a position held under two CUSIPs, sectors; the SIC parser and sectors; SIC
  filled during a mapping run.

### S-19 Consensus screener

- `/screeners`: the 13F consensus screener (AN-3) in four views: most held (by holders), most
  bought and most sold (net dollars, bought minus sold, by managers that reported both quarters)
  and new positions (by managers opening one). Filters: quarter, kind (shares, principal, calls,
  puts) and a minimum number of holders (of new holders, in the new view). Paged; CSV of every
  match (up to 100,000). Each row: holders, new, added, reduced and sold-out holders, value and net
  bought, the split applied and split flags; companies link to their page.
- The quarter defaults to the latest complete one: past the 45-day deadline (with 5 days' grace)
  and with reports in numbers. Picking a more recent quarter shows how many managers have filed,
  against the quarter before, and that the numbers will change. Managers reporting for the first
  time count as holders, not buyers.
- Reads the rebuilt `security_quarter_13f` (`carney/queries/consensus.py`). Insider clusters
  (AN-1) and the other UI-7 screeners are not built yet; the page says so.
- API: `GET /api/screeners/13f` (`quarter`, `view` = held | bought | sold | new, `kind`,
  `min_holders`, `offset`, `limit`) with completeness, and `/api/screeners/13f.csv`.
- Found on live data and fixed in the rebuild: GFS Advisors reported 55 shares of Cardinal Health
  worth $76.8M ($1.4M a share), so its sale of 275,664 shares counted as $385B; and LM Advisors'
  Berkshire class A fell from 7,181 shares worth $10 to 9. Sales are now capped at the position's
  value the quarter before.
- Live, on the dev database (Q2 2026, 8,857 managers; 9,822 securities held by 10 or more): each view in
  0.04–0.09 s, the CSV of all held in 2.5 s (NF-P1). Most held: MSFT (6,215 holders), AMZN, AAPL,
  NVDA. Most bought: SpaceX (SPCX, 1,708 new holders), NVDA, IVV. Most
  sold are mostly companies acquired in the quarter (Hologic, Coterra, Air Lease) and CUSIPs
  without a ticker: holders moving from Thomson Reuters' old CUSIP (884903709, which OpenFIGI
  doesn't know) to its new one look like sellers until the old one is overridden on the mapping
  review page.
- Tests (`tests/integration/test_screeners_api.py`): each view's order and filters, paging past
  the end, the completeness counts, an older quarter, the CSV, no quarters yet, and a misreported
  share count that can't swamp the totals.

### S-20 Company ownership and fund search

- Company page, "Institutional ownership (13F)": holders by quarter (columns for the last 12
  quarters) and tiles for the latest complete quarter (holders, new and sold out, value held,
  holders adding and reducing, net bought). A table of quarters (the last 12, or all) with
  managers reporting, holders, new, sold out, shares and their change, value and net bought;
  quarters still being filed are marked. A company with several classes or unlinked CUSIPs gets
  a security picker; kind picks shares, principal, calls or puts.
- The chosen quarter's holders, paged and sorted on the server: shares, value, weight in the
  manager's portfolio, change, change in shares and percent (after splits), and the value the
  quarter before. Filters: change and manager name. CSV of every match (up to 100,000). Each
  manager links to its fund page.
- Search has a third column, Funds (13F managers), with each one's latest quarter, long value and
  positions; larger managers first among equally good matches. Filers that only file 13F reports
  stay out of Insiders.
- API: `GET /api/issuers/{cik}/ownership` (`kind`), `/api/issuers/{cik}/holders` and
  `/holders.csv` (`key`, `quarter`, `kind`, `change`, `q`, `sort`, `order`, `offset`, `limit`);
  `GET /api/search` returns `managers`.
- Holders come from the same positions SQL as the fund pages and the rebuild, for the company's
  CUSIPs. Postgres guesses one position where a security has thousands and then joins by nested
  loop (12 s for Apple); that query runs with nested loops and JIT off, in 0.13 s.
- Live, on the dev database: Apple's ownership history in 0.07 s, its 6,214 Q2 2026 holders in
  0.13 s (any page, sort or filter), their CSV in 0.9 s; search in 0.02–0.03 s (NF-P1). Hand
  checks: BlackRock, Vanguard and State Street are Apple's largest holders; Berkshire Hathaway's
  227.9M shares are unchanged from Q1 and 22% of its portfolio.
- Tests (`tests/integration/test_ownership_api.py`): ownership by quarter (a manager yet to file
  isn't a seller; a company under two CUSIPs is one security; calls), holders' order, changes,
  filters, sorting, paging past the end and CSV, another company's CUSIP refused, and funds in
  search by name and CIK, larger first.

### S-21 Backtest engine

`carney/backtest/` simulates strategies that copy disclosures, day by day.

- Strategies (BT-11, `interface.py`): a class with a name, a Pydantic parameter model (whose
  JSON Schema the UI will render) and a `decisions` method, registered with `@register`. A
  decision says when its information became public (`public_date`, and `accepted_at` when EDGAR
  gave one) and what to do:
  - `open`: open a position in each item and hold it (event strategies);
  - `target`: rebalance to the items' weights, the rest in cash (copy strategies). `normalize`
    spreads unpriced items' weight over the priced ones (scaled to 100%).
  - Items carry the disclosed dollars (for value sizing and the bias report) and, when they
    can't be traded, why (unresolved, no prices, price mismatch).
- Entry (BT-1): the first open on or after `earliest_entry` (shared with the insider returns of
  S-10): that day's open if EDGAR accepted the filing before 9:30 ET, else the next trading day's;
  without an acceptance time (data set rows, 13F), the first open after the public date. A missing
  bar waits up to 6 calendar days. A `target` public before the period starts applies on its first
  day.
- Prices (`prices.py`): total return (`adj_close`, the open scaled by `adj_close / close`), so a
  split or dividend during a hold needs no bookkeeping. Loaded with one query per 500 securities
  into NumPy arrays; the calendar is the first benchmark's trading days. The engine reads them only
  through `PriceView`, pinned to the simulated day: asking for a later day raises
  `LookAheadError` (NF-M3).
- Each day (`engine.py`): sell held securities whose prices stopped for more than 6 days, at their
  last close or at zero (BT-4, `on_missing_prices`); rebalance at the open (sells first, trades
  under 0.1% of equity skipped); open new positions at the open; exit holds at the close of their
  `hold_days`-th day; mark at the close and accrue interest on cash.
- Parameters (BT-3): period, capital, costs and slippage in basis points per side (10 and 0), cash
  rate, and for event strategies sizing (`equal`: one slot of equity / `max_positions`; `value`:
  the day's new positions share their slots by dollars disclosed), `max_positions`, `max_weight`
  and `hold_days`. Purchases never overdraw the cash; the largest disclosures fill first. A
  security already held isn't bought again: its hold is extended.
- Output: the daily equity, cash and exposure; round trips (first purchase to sale, costs in,
  with the decisions' references); what became of every decision item (entered, pending, or why
  it was skipped); exits by reason; amounts bought and sold; costs. `as_held_decisions` moves
  decisions to their holdings' as-of date for BT-9, and `benchmark_curve` buys and holds a
  benchmark.
- Tests:
  - `tests/unit/test_backtest_engine.py`: fills, costs and slippage, sizing, caps, capacity, cash
    limits, extended holds, entry waits, pending decisions, open trades, both missing-price
    treatments, a dividend and a split during a hold, cash interest, rebalancing, scaling to
    100%, drift.
  - `tests/unit/test_no_lookahead.py` (NF-M3, acceptance #4): a stock that doubles during a day
    is captured only by a filing accepted before that day's open, not at or after it or without
    a time. A 13F copy enters after the filing date, not the period end (as-held does). Random
    decisions never fill before they are public. Rewriting every price after a day leaves the
    equity before it unchanged. The price view refuses later days.

### S-22 Runs, jobs and the attempt log

- Every backtest is a `strategy_run` row (migration `0009`), never deleted (BT-7). It keeps:
  - the strategy and its validated parameters, defaults filled in;
  - its *variant*: a hash of the parameters without the period, capital and benchmarks;
  - status (queued, running, cancelling, succeeded, failed, cancelled), progress, stage and error;
  - a snapshot of the data it saw: the latest public date of insider and 13F filings and the
    latest price;
  - its report, year-by-year table and bias report.
  - Its positions go to `run_trade` and its daily values (strategy, as-held, each benchmark) to
    `run_equity_point`.
- Runs execute as `carney.backtest.run` jobs on the `analysis` queue (BT-13; `backtest/runner.py`,
  `jobs/backtest.py`):
  - progress and stage are saved at most every 2 s (finding signals, loading prices, simulating,
    saving), and each report checks for a cancel;
  - cancelling a queued run cancels its job; a running one stops at its next report;
  - results are saved in one transaction at the end, so a failed or cancelled run has none;
  - a run with no benchmark prices fails with "run `carney ingest prices`";
  - the worker marks runs without progress for 15 minutes as failed when it starts.
- The run's period ends at the latest benchmark price unless an earlier end is given. Items whose
  security has no usable price history (`price_series` not `ok`) or whose prices probably belong
  to another security (`mismatch`) are skipped, with the reason.
- Attempts (BT-7): the number of variants of a strategy, and the runs behind them, on
  overlapping periods (failed and cancelled runs don't count; a queued run without an end runs
  to today).
- Your own strategies (BT-11): any module listed in `[backtest] strategy_modules` is imported
  and registers its strategies; `interface.py` documents how.
- API: `GET /api/backtests/strategies` (with each one's parameter JSON Schema), `POST
  /api/backtests`, `GET /api/backtests` (`strategy`, `status`, `offset`, `limit`), `GET
  /api/backtests/{id}`, `/equity`, `/trades` (`exit_reason`, `q`, `sort`, `order`, `offset`,
  `limit`), `/trades.csv`, and `POST /api/backtests/{id}/cancel`.
- CLI (AD-2): `carney backtest strategies`, `carney backtest run <strategy> -p name=value ...
  [--queue]` (values are JSON when they parse; lists may be comma-separated), `carney backtest
  list` and `carney backtest show <id>`, which warns when several variants were tried.
- Tests (`tests/integration/test_backtests_api.py`, `tests/unit/test_backtest_interface.py`), with
  a test strategy of fixed signals: queueing writes the job; a run's trades, skips, equity curves
  and CSV; bad strategies and parameters; no benchmark prices; cancelling queued and running runs
  and aborting from the queue; attempt counts; stale runs; the CLI; loading a user's strategy
  module; variants; parameter checks.

### S-23 Report and holdout

`carney/backtest/metrics.py` measures a finished run (BT-5), saved in `strategy_run.metrics` and
`yearly` and typed in the API (`Report`).

- Per period: total return, CAGR (per calendar year), volatility, Sharpe and Sortino (over the
  cash rate), maximum drawdown with its peak and trough dates, beta and alpha (annualized) against
  the first benchmark, excess return, turnover (bought plus sold, halved, over average equity,
  per year), exposure, trades closed in the period with their hit rate (costs in) and average
  return, and trades opened. Each benchmark's return, CAGR, volatility, Sharpe and drawdown over
  the same days.
- Periods (BT-6): the whole run, and with `holdout_from`, the training period and the holdout. The
  holdout is measured from the last training day's value, so the two chain into the whole; trades
  belong to the period they close in. The UI (S-28) will mark the holdout as the only
  out-of-sample evidence.
- Year by year: each calendar year's return of the strategy, as-held (S-26) and each benchmark,
  from the last value of the year before (a benchmark's first year from its first price).
- Totals: costs paid, bought, sold, final value. The engine records the dollars traded each day for
  turnover.
- Benchmarks are bought at the first open of the period and held (total return); days before a
  benchmark's first price are left out of its statistics and of beta.
- Tests (`tests/unit/test_backtest_metrics.py`): a flat curve, a drawdown and its dates, CAGR over
  two years, volatility, Sharpe and Sortino by hand, the cash rate, beta 1 against itself and 2
  for doubled returns, a constant daily alpha, a benchmark starting late, the split, train and
  holdout chaining to the whole, excess return and exposure, turnover, trades by period, as-held,
  years; and the API's report with a holdout (`test_backtests_api.py`).

### S-24 Bias report

`carney/backtest/bias.py` builds each run's bias report (BT-8), saved in `strategy_run.bias` and
typed in the API (`BiasReport`).

- Every decision item (a security a decision wanted to buy) has one outcome, counted by item and
  by the dollars disclosed:
  - entered;
  - skipped for data reasons: `unresolved` (no security for what was disclosed), `no_prices`
    (no price history, PX-4), `price_mismatch` (prices that probably belong to another security),
    `no_bar` (no price within 6 days of entry);
  - skipped by the strategy's rules: `capacity` (every slot taken, or no cash), `already_held`
    (its hold extended);
  - `pending`: public too late for the period.
- The data skips together, with their share of all signals by count and by value.
- Exits by reason, and how positions whose prices stopped were closed (last price or zero).
- Unparsed documents: unresolved fetch and parse failures of the strategy's sources (a strategy
  names them in `sources`) whose accession numbers date from the run's years. Their disclosures
  are missing from the run.
- Standing notes: free price data lacks most delisted securities, so results lean optimistic
  (survivorship, SRS Q-1); prices are total return. Strategies add their own (S-26: CUSIP
  mappings use today's knowledge).
- Tests (`tests/unit/test_backtest_bias.py`, `test_backtests_api.py`): every outcome counted by
  item and value, shares, an empty run; unparsed documents of the run's years only, unresolved
  only.

### S-25 Insider clusters

- Roles (`carney/analytics/roles.py`): officer titles are free text, so the CEO and CFO are read
  from them: "Chief Executive Officer", "President & CEO", "EVP, Chief Financial Officer",
  "Interim CFO", "Principal Financial Officer"; not "Deputy CFO", "Former CEO", "Assistant to
  the CEO" or "See Remarks".
- Clusters (AN-1, `carney/analytics/clusters.py`): a company clusters when, within a window of
  public dates, at least N distinct insiders bought at least $X together, or one CEO or CFO bought
  at least $Y.
  - Only open-market purchases of shares with a dollar value count, from current filing versions.
    Trades under 10b5-1 plans and owners who are only 10% holders are left out unless included.
  - A filing's value counts once however many owners it has (F4-5); a joint filing by two chiefs
    splits its value between them.
  - A cluster is dated by the filing that completed it (with its acceptance time), so a backtest
    acts on it when it became public. A company can't cluster again until the window has passed.
    Purchases before the period count towards clusters in it, as they would have at the time.
  - Defaults in `[analytics.clusters]`: 3 insiders, $250,000, 30 days, CEO or CFO $100,000.
- Screener (UI-7): `/screeners` has two tabs, 13F consensus and insider clusters (`?screener=
  clusters`). Clusters show the completing date, company, trigger, insiders, dollars, the
  window's start, the CEOs and CFOs, and the window's filings (EDGAR links, buyers linked to their
  pages). Filters: completion dates (default the last 90 days), the rule's four numbers, and
  including planned trades or 10% holders. Paged; CSV; "Backtest this rule" opens the new-backtest
  form with the rule. The screeners page carries the NF-C3 notice (`Disclaimer.svelte`).
- API: `GET /api/screeners/insider-clusters` and `.csv` (`since`, `until`, `min_insiders`,
  `min_value`, `window_days`, `ceo_cfo_value`, `include_planned`, `include_ten_percent`,
  `offset`, `limit`).
- Template (BT-2a, `backtest/strategies/insider.py`): `insider_cluster` opens a position in the
  company's main share class (as on the company page) at the first open after each cluster, with
  the run's sizing (by dollars bought, or equal) and hold. Companies without a security are
  skipped as unresolved.
- Live, on the dev database (insider filings of October to December 2024): 221 clusters (137 CEO or
  CFO, 75 several insiders, 9 both) in 0.16 s.
- Tests (`tests/unit/test_clusters.py`, `tests/integration/test_clusters.py`): titles; window
  edges; one insider twice; too few dollars; a CEO alone; the rule turned off; both triggers; a
  joint filing of two chiefs; no new cluster within the window; companies apart; same-day order by
  acceptance; from loaded filings, 10b5-1 and 10%-only exclusions and their inclusion, an amended
  filing counted once from the amendment, a joint filing counted once; the screener's filters,
  paging and CSV; a backtest entering the day after the cluster, or the same day when accepted
  before the open.

### S-26 13F templates and "as-held"

- Holdings as known on a day (BT-1, `carney/backtest/data13f.py`): a manager's report for a
  quarter is its filings with `effective_from <= day < effective_to` (filed dates, set when
  amendments are resolved). A restatement counts from its filing date, a new-holdings amendment
  adds its rows from its own, and a late filer is missing until it filed. Long positions only
  (shares and principal amounts; options left out, 13F-4), in dollars after units and unit fixes,
  keyed by security like the derived tables. 13F rows carry no acceptance time, so entry is at the
  first open after the filed date, never the period end.
- Templates (`backtest/strategies/form13f.py`), each rebalancing to target weights:
  - `fund_copy` (BT-2b): one manager's latest report, at the first open after each new report or
    amendment of the latest quarter (a late amendment of an older quarter changes nothing).
    `as_weighted` keeps the weight of holdings that can't be priced in cash; `scaled` spreads it
    over the rest. `max_holdings` copies only the largest. A report already public when the run
    starts is bought on its first day.
  - `multi_fund_copy` (BT-2c): several managers' latest reports combined whenever one files: each
    fund's portfolio equally, by fund size, or each security by how many of the funds hold it.
  - `consensus_top_n` (BT-2d): once a quarter, `days_after_quarter` (default 45, the deadline)
    after its end, the top N securities by managers holding their shares among the reports public
    that day, equal or by dollars, optionally only managers reporting at least `min_aum`.
  - CIKs may be given with or without leading zeros; an unknown one fails the run with its CIK.
- Counting a whole quarter's holders as of a day takes about 8 s on a full EDGAR quarter, so the
  consensus counts candidates only, exactly as of the day: today's most widely held (three times
  N, at least N + 50), and any security whose holders today plus its holders in since-superseded
  filings reach the last candidate's count (only those filings can have held something that has
  fewer holders now). The answer stands when its last place had more holders than that, and
  otherwise the whole quarter is counted. On the dev database the two always agreed (two quarters,
  three days, top 10, 20 and 50).
- As-held (BT-9): each quarter's holdings, in the last version the copier saw, entered at the first
  open after the quarter end with no costs: the `as_held` series, which no copier could get.
- Bias report: unmapped CUSIPs count as unresolved, by number and value; the run's notes say that
  CUSIP mappings and unit fixes are today's.
- Fund page: "Backtest copying this fund" opens the new-backtest form for `fund_copy` with the
  manager.
- Live, on the dev database (13F quarters 2026-03-31 and 2026-06-30, prices for few securities):
  `fund_copy` of Berkshire Hathaway in 0.1 s (bought AAPL on 2026-05-18, the Monday after its
  report was filed on Friday 2026-05-15; 51 holdings without prices, 5 unmapped);
  `multi_fund_copy` in 0.1 s; `consensus_top_n` (top 20) in 3.8 s, about 1.2 s a quarter with
  the candidates, so about 35 s for 2020 to now (NF-P5).
- Tests (`tests/integration/test_backtest_13f.py`): a restatement invisible before its filing
  date; a new-holdings amendment adding from its own; a report public before the start; the
  largest holdings only; as-held from each quarter's last version; the three multi-fund
  weightings; a late filer missing from the consensus until it filed, with and without the
  candidates and when they don't settle it; once-a-quarter consensus decisions; a full run
  entering the day after each filing, with as-held entering at the quarter end and catching a
  jump the copier missed; as-weighted at 90% invested with an unmapped holding, scaled at 100%;
  an unknown manager.

### S-27 Event returns

- Events (AN-5, `carney/analytics/events.py`): the feed's filters (`queries/feed.FeedFilter`) pick
  transactions from current filing versions; one filing's matching trades of one type in one
  company are one event, entered at the first open after the filing was public (that day's open
  when EDGAR accepted it before 9:30). Companies are priced by their main security with prices.
- Returns: to the close 5, 20, 60 and 120 trading days later by default (any horizons up to 2,520),
  raw and minus the benchmark's over the same days, with dividends. They are computed as
  `analytics.returns.forward_returns` computes them for the insider page, on the backtest's bulk
  price arrays. Summaries by trade type and horizon: count, mean, median, share above zero (hit
  rate) and standard error. Events whose prices don't match their filings are left out of them;
  events not old enough yet, and those whose prices stop first, are counted apart.
- At most 50,000 events are measured, the latest; the answer says when there were more. Each
  event's outcome is counted: measured, pending, no prices, no security, mismatched prices.
- API: `GET /api/analytics/event-returns` takes the feed's filters plus `benchmark` (one of the
  configured ones) and `horizon` (repeat for several). The feed's filter model is shared
  (`FeedFilterQuery`).
- Feed page: "Returns of these events" measures the current filters on request, with the
  benchmark choice, returns or excess, the outcome counts, the NF-C3 notice and "Backtest these
  events".
- Template (BT-2g, `backtest/strategies/events.py`): `event_filter` opens a position after each
  event matching its filters (named as in the feed's address: `trade_type`, `role`, `form`,
  `min_value`, `exclude_planned`, `derivative`), with the run's sizing and fixed hold. By default,
  open-market purchases of shares, leaving out 10b5-1 plan trades.
- Live, on the dev database: the 3,077 open-market purchase events in 0.3 s; all 43,811 events in
  0.74 s (prices exist for few of them there).
- Tests (`tests/unit/test_event_returns.py`, `tests/integration/test_event_returns.py`): the bulk
  computation equals `forward_returns` entry by entry (plain, a stock whose prices stop, a
  benchmark with a hole, a long gap); hand-computed averages and excess; one event per filing;
  the same events as the feed's rows; trade types apart; the cap keeping the latest; bad
  benchmarks, horizons and dates; a backtest entering the day after each event.

### S-28 Backtests UI

- `/backtests`, the attempt log (BT-7): every run, newest first, with its strategy, status (and
  progress while running), period, variants tried (highlighted above one), return, excess, Sharpe,
  drawdown and holdout return. Filter by strategy; sortable; CSV. Tick up to five finished runs
  to compare.
- `/backtests/new` (BT-3, BT-11): a strategy picker and a form made from the strategy's parameter
  JSON Schema (`web/src/lib/backtests.ts`): numbers, dates, choices, multiple choices, lists and
  switches, each with the parameter's description. The strategy's own parameters come first,
  then the period, money and costs every run takes. The address fills it in
  (`?strategy=…&name=value`), which the cluster screener, the fund page and the feed use.
  Validation errors are shown at their fields.
- `/backtests/[id]` (BT-5, BT-6, BT-8, BT-9, BT-13):
  - While queued or running, the stage, a progress bar and Cancel, refreshed every 2 s; a failed
    run shows its error.
  - When done: the equity curve against the benchmarks and as-held (ECharts' first use in carney,
    `EquityChart.svelte`, zoomable), with the holdout shaded and labelled "the only out-of-sample
    evidence".
  - Metrics in training, holdout and whole-period columns, each with a tooltip saying what it is
    and which days it uses (NF-U2); as-held and the benchmarks side by side; year by year.
  - The trade log (`RunTrades.svelte`), paged and sorted on the server, filtered by exit reason
    or ticker, with CSV and each trade's filings linked to EDGAR (UI-9: the API now returns
    `filings` with their URLs).
  - The bias report; the parameters and the data the run saw.
  - A warning when several variants were tried: "the best of many tries is likely luck".
- `/backtests/compare?ids=` (BT-12): up to five runs' equity rebased to 1 on one chart, and
  their metrics side by side, for the whole period or the holdout.
- The NF-C3 notice (`Disclaimer.svelte`) is on every backtest page, the screeners, the event
  returns panel and the insider page's returns.
- The API's backtest list model is now `BacktestPage` (it clashed with the status page's
  `RunPage` in the generated types).
- Checked by hand in headless Chrome against the dev database: the pages at 1280 px, and at a
  real 390 px mobile viewport (device emulation; Chrome won't open a window that narrow). There
  the run page, the attempt log, the form and the status page scroll only down: page width 390,
  nothing past the edge but table scrollers.

### S-29 Members

- Members (CG-7) come from the public-domain congress-legislators project
  (`congress.members_url`): the current and historical legislators and the current committees
  and their members, each archived. Members with a term ending after `general.start_date` are
  kept (803 for 2020 onward): `politician` (Bioguide ID, names, the latest term's chamber,
  state, district and party, serving now), `politician_term` (every term since, with dates) and
  `politician_committee` (current full-committee seats and titles; no free source has their
  history). Migration `0010`.
- Requests to Congress sites go through `net/congress.py`: one client per site, paced by its own
  database limiter (`congress.rate_limit`, 1 a second by default, at most 2), with a generic
  User-Agent (the SEC contact goes only to the SEC). A 403 is not retried: these sites use it to
  refuse automated access, which carney does not work around (NF-C2).
- Filers (`members.MemberIndex.match`): a House filer by the state and district on their report
  and the last name, for terms covering the filing date (with 90 days' grace after a term); then
  by last name in the state; a senator by last name, state when known, and term dates. Two
  members of one name are told apart by first name or nickname ("Richard W." is Rick Allen).
  Names are compared without accents, punctuation, honorifics or suffixes, and a compound last
  name matches either part ("Wasserman Schultz"). A filer matching no one gets a member row of
  their own without a Bioguide ID (`resolve_filer`), reused for their later reports.
- `carney ingest members` (or the `carney.congress.members` job) loads them; the daily Congress
  jobs refresh them weekly.
- Tests (`tests/unit/test_congress_members.py`, `tests/integration/test_congress_members.py`,
  fixtures trimmed from the real files): terms since the start date only, members who left
  before it left out, committees without subcommittees, names, matching by seat, by state, by
  first name and within a term's grace; loading, refreshing again, refreshing when stale, and
  filers matched or given their own row.

### S-30 House PTRs

- The House Clerk's yearly index (`financial-pdfs/{YEAR}FD.zip`, read with `xmlsafe`) lists every
  filing; the periodic transaction reports (type `P`) are queued in `congress_index_entry`.
  Every PTR, typed or scanned, is at `ptr-pdfs/{YEAR}/{DocID}.pdf`. Electronic ones have 8-digit
  IDs starting with 2 and a text layer; paper ones (7 digits) are scans.
- Each report is a `filing` row (source `house`, accession the DocID, form `PTR`) whose public
  date is its filing date, with no time (ING-6, BT-1), plus a `congress_document` (filer as
  filed, matched member, electronic or paper, parsed / unparsed / failed, pages) and its
  `congress_txn` rows. Migration `0011`.
- The parser (`house/pdf.py`, pdfplumber, MIT) reads word positions under each document's own
  column headers, not pdfplumber's tables, which merge rows on these PDFs. A row is a line with a
  type (P, S, S (partial), E) and a date; the asset text around it, and the labelled lines under
  it (filing status, subholding of, location, description, comments) belong to it, across page
  breaks. Limits: 20 MB, 200 pages (NF-S4).
- Each row keeps (CG-2, CG-3) the owner (self, spouse, joint, dependent), the asset as written,
  its stated ticker (`(BRK.B)` is `BRK-B`; `NYSEARCA: DIA`; never a crypto or CUSIP), the
  Clerk's asset code and a class (stock, ETF, option, fund, bond, government, crypto, other),
  the type, trade and notification dates, and the amount as a range (`amount_low`,
  `amount_high`, NULL for "Over $X"), never one number.
- Lag (CG-8) is the filing date minus the trade date; over `congress.late_days` (45) is late. A
  trade dated after its filing, or notified before it happened, is flagged (NF-R3).
- An amending row supersedes the earlier row it restates (same member, owner, asset, type and
  trade date); `loader.current_rows()` gives the rows as they stand. Re-reading a report
  replaces only its parsed rows: rows entered by hand stay (CG-6; their pages come in S-32).
- Scans are loaded as unparsed with their page count and link, without rows (CG-4; no OCR,
  CG-5 is deferred). An electronic report that can't be read is failed, with its error in the
  failures list; retrying reads the archived copy again, and a forced backfill fetches it again.
  A report listed but not posted yet is fetched again on later runs, and given up after five
  tries.
- Jobs: `carney.congress.house_daily` (this year's index, and last year's in January, scheduled by
  `schedules.congress_daily`), `house_backfill`, `house_bootstrap` (members, then this year, on
  first start), `house_reparse`, `house_retry`. CLI: `carney ingest {latest,backfill,bootstrap}
  --source house`; `all` includes the House when `congress.enabled` and `congress.house` are on.
  Settings: `[congress]` in `carney.example.toml`.
- Status page: a House card with reports read, scans, failures, rows, late rows, members and
  unmatched filers, and the share of electronic reports read (acceptance #1); its queue and
  flags; job buttons for latest reports, members, parse again and backfill.
- Checked live on the dev database: this year's 495 PTRs (437 electronic, 58 scans). Every
  electronic report parsed (4,100 rows), the 58 scans are listed, and nothing failed. On 119
  sampled PDFs the parser's row counts matched a hand count (1,072 rows).
- Tests (`tests/unit/test_house_ptr.py`, `tests/integration/test_house_pipeline.py`, real PDFs
  and a subset of the real 2026 index, described in `tests/fixtures/congress/house/README.md`):
  amounts, tickers, classes, the index, every field of the fixture rows (multi-page, amended,
  spouse, dependent, joint, options, exchanges, crypto, "Over $X"), scans, broken and oversized
  documents, lag and flags; end to end: loading, running again, give-up and retry, failed and
  fixed, manual rows surviving, amendments, status counts; API job requests and CLI sources.

### S-31 Assets to securities

- Each distinct reported asset (`congress_txn.asset_key`: "T:" and the stated ticker, else "N:"
  and the name) has a `congress_asset_map` row: what it is, how that was decided, how sure, its
  ticker, company and priced security. Rows join to it by key, so remapping never rewrites them.
  Migration `0012`.
- Resolving (`sources/congress/securities.py`), after every House load and for every asset
  each time (it is cheap, and SEC's list and the companies known change):
  - the operator's override wins (ID-4);
  - Treasuries, bonds and crypto are not listed securities;
  - a stated ticker in SEC's current list whose company's name agrees with the asset's is
    mapped with high confidence (names agree on their first words, or share a distinctive
    word: "SCHWAB CHARLES CORP" is "Charles Schwab Corporation"); a ticker used before by a
    company whose name agrees, known from its filings, is that company (ID-2); a listed ticker
    whose company's name differs ("GE Aerospace", listed as GENERAL ELECTRIC CO) or a ticker
    SEC doesn't list (mutual funds, foreign shares) is kept at low confidence;
  - an option is its underlying's ticker (its rows keep the class `option`);
  - without a ticker, the name is matched against SEC's list and the companies in the database,
    at low confidence; a fund or partnership without a ticker ("Smash Capital Fund II LP") is
    taken to be private, at low confidence; anything else is unresolved.
- A mapped company that is new is created, so the nightly price job prices it; the price job
  then links assets to the priced security of the same ticker and company (or, for a ticker of
  no known company, a security of none: a fund).
- "TICKER: CCLFX" in an asset's text is read as its ticker (parser `house-ptr-2`).
- Review: `/status/congress` ("Assets to map") lists the unresolved and low-confidence assets,
  the most reported first, with overrides (ticker, CIK, or not a listed security) applied at
  once; the House card counts the assets to review. API: `GET /api/congress/assets`,
  `GET`/`PUT`/`DELETE /api/congress/assets/{key}/override`.
- Checked live on this year's House reports: of 1,192 assets in 4,100 rows, 693 map to a
  ticker stated and confirmed by name (3,330 rows), 22 by the company's past tickers, 47 at
  low confidence, 2 by name; 387 are not listed securities (555 rows, mostly Treasuries);
  41 assets in 51 rows are left for review (private companies, preferred shares, annuities).
- Tests (`tests/unit/test_congress_assets.py`, `tests/integration/test_house_pipeline.py`,
  `tests/integration/test_congress_api.py`): company names from asset text, name agreement,
  every resolution path, mapping after loading, linking after the price job, overrides
  winning and surviving, the review list, override validation and removal.

### S-32 Unparsed reports and rows entered by hand

- `/status/congress` ("Unparsed reports") lists the reports carney couldn't read: scans (filed
  on paper) and failures, with the member, the filing date, the reason, the page count and a
  link to the original (CG-4). "To enter" shows those with no rows entered yet; the House card
  counts them. API: `GET /api/congress/documents?view=open|unparsed|failed|all`.
- The report page `/congress/{house|senate}/{id}` shows its rows, read from the document and
  entered by hand: owner, asset (with its mapped ticker and company), type, dates, the amount
  as a range ("$1K–$15K", "over $50M", exact on hover; CG-3), lag and a late badge, flags, and
  why a row doesn't count (hidden, corrected, amended later).
- Rows entered by hand (CG-6): a scan's rows are typed in; a parsed row is corrected (the
  manual row stands in for it) or hidden; rows entered by hand are edited or deleted. Amounts
  are typed as the report gives them (the form offers the standard ranges). Each change
  recomputes the row's lag, late flag and checks, which rows amending rows supersede, and the
  asset's mapping. Re-parsing replaces only the rows read from the document. Errors (an amount
  that isn't one, a ticker that isn't one, a correction of a row the report doesn't have) show
  at their field. API: `GET /api/congress/documents/{source}/{id}`, `POST .../rows`,
  `PUT`/`DELETE .../rows/{row_id}`, `PUT .../rows/{row_id}/hidden`.
- Checked in Chrome against the dev database: the review tab lists this year's 58 House scans;
  a parsed report and a scan render at 1280 px and at a 390 px viewport (tables scroll
  sideways; long descriptions are clamped, in full on hover).
- Tests (`tests/integration/test_congress_api.py`): the list and its views, entering a scan's
  rows (lag, late, key), correcting, editing (an open-ended amount), hiding, deleting, refusing
  to edit or delete parsed rows, field errors, unknown reports.

### S-33 Senate eFD

- What both chambers share moved to `sources/congress/pipeline.py`: queueing, fetching,
  archiving, reading and loading, giving up on a report after five failed fetches, re-reading,
  retrying and asset mapping. Each chamber describes itself (`pipeline.Chamber`: its sources,
  parser version, size limit, reader and fetcher). A 403 from either site now stops the run
  instead of counting as a failed report (NF-C2).
- The Senate source (`sources/congress/senate/`) follows the eFD's documented flow: the terms
  page (`GET /search/home/` for its CSRF token, `POST` with `prohibition_agreement=1`), the search
  (`POST /search/report/data/`, report type 11, 100 at a time, by date received, with the CSRF
  cookie), then each report: `/search/view/ptr/{id}/` is parsed (`senate/html.py`: date, owner,
  ticker, asset, asset type, type, amount, comment; "Amendment" in the title marks its rows
  amended), and `/search/view/paper/{id}/` is a scan, listed as unparsed with its page count.
  Report IDs are stored without dashes (a UUID is then 32 characters, `filing.accession`'s size).
  Senators are matched by name and term dates.
- Jobs: `carney.congress.senate_daily` (scheduled with the House; the days since the last search,
  with a week's overlap; this year on its first run), `senate_backfill` (year by year from
  `start_date`), `senate_bootstrap`, `senate_reparse` (no requests), `senate_retry`. CLI:
  `--source senate`. API job requests `senate-*`; the status page's job form has the Senate.
- Self-disabling (NF-C2): a 403 at any step, a home page without the terms form (a challenge or a
  redesign), a search answering something other than results, or a report page asking to agree
  again stops the run there. carney records why (`source_state` "access"), and the Senate card
  says so ("Off since …: the eFD refused access (HTTP 403); carney doesn't work around a refusal;
  the next daily run asks once more"). It never retries a refusal, changes how it identifies
  itself, or answers a challenge. Nothing is recorded against a report for the site's refusal.
- **Off unless turned on** (`congress.senate = false`): the eFD asks every visitor to agree to
  its prohibition statement (no unlawful or commercial use other than by news media, no credit
  ratings, no soliciting money), and turning the source on agrees to it for the operator. The
  example config quotes it, and the status card says when the source is off in settings.
- **Not checked live.** During planning the eFD answered every scripted request from this machine
  with 403. Running the source live means turning it on, which accepts the eFD's terms; that is
  the operator's decision, so it wasn't done here. The fixtures are hand-made from the
  documented flow and labelled as such (`tests/fixtures/congress/senate/README.md`); replace
  them with saved pages once the site can be reached.
- Tests (`tests/unit/test_senate_ptr.py`, `tests/integration/test_senate_pipeline.py`): the terms
  form and a challenge, search results and bad answers, every field of an electronic report
  (stock, class shares, an option, a child's municipal bond, crypto with an open-ended amount),
  an amendment, a scan's pages, unreadable reports; end to end: the flow's order and tokens,
  loading and matching the senator, lag, searching again from the last search, a refusal at
  each step turning the source off with no retry, asking again the next day, off in settings,
  re-reading without requests; job schedule, API job requests and CLI sources.

### S-34 Member page and search

- The member page `/member/{bioguide id}` (carney's id works too and redirects) shows:
  - who they are: chamber, seat, party, their terms since the start date, and committees (current
    membership only, the only list freely available; CG-7);
  - reports carney couldn't read and nobody has entered rows for, since their trades are
    missing from the rest of the page;
  - how late they report (CG-8): median, average, 90th percentile, rows past `late_days`, and a
    chart of rows by days from trade to report;
  - trades as they stand (amendments, hidden and corrected rows applied), paged on the server,
    filtered by type, owner, asset class and late, sorted by trade date, report date, amount or
    lag, with amounts as ranges and a CSV of the filtered rows;
  - holdings implied by trades: per asset, purchases less sales as a cost range. A partial sale
    takes away between its low and high amount, a full sale closes the position, an open-ended
    purchase leaves the top open. Sales of things bought before the start date are left out.
    These are cost ranges, not market values, and the page says so;
  - returns after trades: each report's purchases (or sales) of one priced security count once,
    from the first open after the filing date (what copying the report could get) and from the
    first open on or after the trade date (labelled not achievable). The summary averages both
    on the same trades at each horizon and shows the difference as the delay's cost, against a
    chosen benchmark or plain.
- API: `GET /api/members/{ref}`, `.../trades`, `.../trades.csv`, `.../holdings`, `.../returns`.
- Search (UI-1) finds members by name (every word, nickname included), Bioguide ID or House seat
  ("MO-4", "MO04"), serving members first, in a fourth column on `/search`. The header box's
  placeholder says so.
- Unmatched filers: `/status/congress` ("Unmatched filers") lists report filers matched to no
  member. Linking one to a member (found by name) moves their reports and rows to the member and
  records the link (`politician.merged_into_id`, migration 0013), so their later reports go to
  the member as well. API: `GET /api/congress/filers`, `POST /api/congress/filers/{id}/link`.
- Report and review pages link member names to their pages. The labels for owners, types and
  asset classes are shared (`web/src/lib/congress.ts`). `DataTable` can show its first rows with
  a "Show all" button; the member page shows 25 holdings and 25 returns rows that way.
- Checked in Chrome against the dev database (a member with 1,005 rows: median lag 24 days, 55
  late): the page renders at 1280 px and at a 390 px viewport. On a phone the trade type, owner
  and lag move under the asset and date so the amount stays in view. Every 2026 filer matched a
  member, so the unmatched tab is empty there. Only 260 securities have prices on the dev
  database so far, so most returns show no prices until the price job runs (phase check).
- Tests (`tests/integration/test_member_api.py`, `tests/integration/test_api.py`): the member
  and lag statistics, unknown members, trade filters, sorting and CSV, implied holdings and the
  range arithmetic, returns from both entries and their paired summary, search by name, ID and
  seat, linking a filer (and their next report following the link), a member without trades.

### S-35 Congress on the company page, screener and feed

- One query serves every page (`queries/members.congress_trades`): trades as they stand, by any
  member, filtered by member, company (assets mapped to it, options under their underlying),
  chamber, type, owner, asset class, late, a minimum amount (the range's low end) and filing
  dates, sorted by trade date, filing date, lag or amount. Sorting by amount ranks by the range's
  top, an open-ended "over $X" above a closed range starting at X. API:
  `GET /api/congress/trades` and `.csv`; each row names its member.
- `CongressTrades.svelte` (the member page's table, generalized) pages that endpoint. With
  `showMember` it adds a member column, which on a phone moves under the asset so the amount
  stays in view.
- Company page: a "Congress trades" section, and members' trades on the price chart as squares
  (buys below the line, sells above, in the insider colours), one per report, member and side,
  placed at the trade date or the filing date like insider trades, with a toggle. The chart API
  returns them as `events` (`ChartEvent`), which later disclosures will join.
- Feed: tabs per source (`/feed`, `/feed?source=congress`). The Congress tab's filters (chamber,
  type, owner, asset, minimum amount, reported since, late) live in the address. The insider
  feed's address now keeps `issuer_id` and `filer_id` too.
- Screener: "Largest Congress trades", purchases reported in the last 90 days by default.
- Checked against the dev database: the feed, screener and MSFT's page (70 trades, 53 marks) at
  1280 px and at a 390 px viewport; the feed's first page answers in 30 ms.
- Tests (`tests/integration/test_member_api.py`): every filter, member and company scope,
  unknown ones, amount order, CSV, and the chart's Congress events.

### S-36 Congress copy template

- `congress_copy` (`backtest/strategies/congress.py`, BT-2e) buys members' purchases at the
  first open after each report's filing date (BT-1) and holds them `hold_days`. Several purchases
  of one security in one report are one position. Parameters: members (Bioguide IDs), or a
  chamber and party (from the term covering the trade date, not today's); owners (self, spouse,
  joint, child); asset classes (stock, ETF and options by default, an option bought as its
  underlying); a minimum amount; and how ranges weigh positions under value sizing (BT-3: lower
  bound, midpoint, or equal; an open-ended "over $X" counts as X, and the bias report says so).
- "On the trade date" is its as-held curve: the same purchases bought at the first open on or
  after the trade date, at no cost, which no copier could. A strategy now names its as-held
  curve and explains it (`as_held_label`, `as_held_note`, in the strategy list and run detail);
  13F strategies keep "As held".
- Bias report (BT-8): assets mapped to no priced security are unresolved; Treasuries, bonds and
  private holdings (mapped as not securities) are left out, never counted; reports carney
  couldn't read and nobody entered rows for, filed in the period, are counted per chamber; and a
  note says amendments, corrections and asset mappings use today's knowledge. The run snapshot
  records the latest Congress filing date.
- The trade log links Congress reports (`house:DocID` in a trade's ref) to their originals, as it
  does EDGAR filings. The member page links to a backtest of the member.
- Checked on the dev database: 2026, 60-day hold, holdout from July, in about a second; 49
  positions entered; most purchases are skipped for want of prices (only 260 securities are
  priced there), and the run says so. The run page at 1280 px.
- Tests (`tests/integration/test_backtest_congress.py`): one position per report and security,
  entry after the filing date, the trade-date curve, members, chamber and party at the trade
  date, owners, minimum amount, the three weightings, unresolved and left-out assets, unread
  reports, the snapshot, filing links and labels.

### S-37 13D and 13G filings

- Source `sec-13dg` (`sources/sec/schedule13/`), forms `SC 13D`, `SC 13G` and, from December
  2024, the structured `SCHEDULE 13D` and `SCHEDULE 13G`, each with its `/A`. No bulk data set
  exists, so every pipeline works per filing through the shared EDGAR queue: hourly from the
  latest-filings feed, nightly from the daily indexes, a first-start bootstrap of the last 90
  days (`schedule13.bootstrap_days`, queued after the insider bootstrap with 13F's), reparse and
  retry. The backfill from `start_date` is opt-in (about 25,000 filings a year, hours of
  fetching): `carney ingest backfill --source 13dg` or the status page; a backfill of `all`
  leaves it out and says so.
- XML: subject company (CIK, name, CUSIP, class), each reporting person (CIK when given, name,
  sole and shared voting and dispositive power, aggregate shares, percent, type), event date,
  amendment number and the filing it amends, a 13G's rule, and a 13D's Item 4 (purpose). These
  are `high` confidence.
- Legacy HTML and text, read best-effort: the header gives the companies, form and dates; each
  cover page's aggregate amount and percent of class, the CUSIP, amendment number and Item 4 come
  from the text. `high` when every cover page yields both numbers, `low` when some do, `none` when
  none do (13D-2, NF-U3). Numbers that can't be stakes (over 100%, absurd share counts) are left
  out rather than stored.
- `stake_13dg` (one row per filing: the group's stake is the largest a reporting person reports,
  not a sum) and `stake_13dg_person` (each cover page). Chains (13D-3): a holder's filings about a
  company share `chain_key` (FILED BY CIK and subject CIK, across old and new form names) and are
  numbered by public date; an amendment points at the filing it names, else the one before it.
  Amendments are history, not corrections, so nothing is superseded; a switch from 13G to 13D
  shows in the chain. Form 4 amendment linking and the insider pages now look at Forms 3, 4 and 5
  only, so schedules filed about the same companies don't disturb them.
- Status: the card counts 13D and 13G, filings read from XML and from text, and the confidence
  mix (acceptance #1), with a note on the opt-in backfill.
- Checked live: `carney ingest latest --source 13dg` loaded 146 filings in a minute with no
  failures; 145 high and 1 low confidence (a person whose shares were left blank).
- Tests: 19 real filings (10 XML, 9 legacy text from 2023) parse to hand-checked numbers
  (`tests/unit/test_schedule13_parsing.py`); chains, reparse and the pipelines in
  `tests/integration/test_schedule13.py`.

### S-38 5% holders in the UI

- One stakes API (`api/routers/holders.py`, `queries/stakes.py`): `/api/stakes` lists 13D and 13G
  filings with each holder's previous filing about the company for the change, filtered by
  company, holder, chain, schedule, kind (`new`: a holder's first filing about a company;
  `activist`: a first 13D or a 13D after 13Gs), latest per chain, minimum stake, confidence and
  filing dates; sorted by filing date, stake or change; with CSV. `/api/stakes/{accession}` adds
  Item 4 in full and every reporting person's cover page; `/api/holders/{cik}` summarizes a
  holder.
- A chain whose first loaded filing is an amendment didn't start then (its earlier filings are
  before coverage): it is neither new nor activist, and its change shows "—".
- Company page: "5% holders (13D and 13G)", each holder's latest filing, largest first, with a
  history per holder (every filing in the chain, oldest first). Price chart: 13D and 13G filings
  as circles, plotted at the event date or the filing date like the other markers, green for a
  new or larger stake and red for a smaller one, with a toggle and legend.
- Holder page `/holder/[cik]`: their stakes (latest per company) and every filing with purposes.
- Feed: a "5% holders" tab, filters kept in the address. Screener: "New activist stakes" (last
  90 days by default) with the start of each Item 4. Search: a "5% holders" column.
- Stakes read best-effort from older text filings show "≈" and an explanation (NF-U3); "Sure
  numbers only" leaves them out.
- Checked on the dev database (146 filings from the feed) in Chrome at 1280 px and a 390 px
  viewport: feed, screener, holder and company pages. On phones the filing date and schedule move
  under the company so the stake stays in view.
- Tests: `tests/integration/test_holders_api.py` (a company's holders, a chain, feed and
  screener filters, CSV, detail, holder page and search, chart markers, amendments first in
  their chain).

### S-39 Form 144 notices and matching

- Source `sec-144` (`sources/sec/form144/`): forms 144 and 144/A, XML only. Form 144 has been
  filed electronically only since 2023-04-13, so coverage starts at the later of `start_date` and
  that day; the status card says so. Hourly from the latest-filings feed, nightly from the daily
  indexes, a 90-day bootstrap on first start (after Forms 3, 4, 5) and an opt-in backfill (about
  30,000 notices a year, hours of fetching), like 13D and 13G.
- `notice_144`: the company, the seller (a filer by the header's reporting-owner CIK, else the
  XML filer, with the name as filed), relationships, the first class, broker and exchange, total
  shares and market value, the approximate sale date, every line of Table 1, sales in the past
  three months, the 10b5-1 adoption date and the date of notice. An amendment amends the notice
  it names, else the seller's latest earlier notice about the company, which then reads as
  superseded.
- Matching (144-2), `notice_144_match`: an open-market sale on a current Form 4 of the same
  company by the notice's seller, dated from 5 days before the notice to 90 days after the later
  of the approximate sale date and the filing date. The seller is matched by CIK, or, when they
  have no Form 4 there under that CIK, by name within the company (method `name`). Each sale
  counts once, against the earliest notice covering it, up to the shares the notice has left.
  Matching runs again for a company whenever its notices or Form 4s load.
- Status is worked out when read, so it never goes stale: matched (sales cover 95% of the
  notice), partial, open (no sale yet, the window still open) or expired. The status card counts
  each.
- Tests: `tests/unit/test_form144_parsing.py` (8 real notices, two of them amendments, from 2023
  and 2026; name matching) and `tests/integration/test_form144.py` (loading, amendments with and
  without a reference, the window, allocation across notices, status over time, name matching,
  Form 4s loaded after the notice, and the hourly, backfill and failure paths against a fake
  SEC).


### S-40 Form 144 in the UI

- API (`api/routers/form144.py`, `queries/notices.py`): `/api/notices` lists current notices (an
  amended notice as its latest amendment) with the shares and number of matched Form 4 sales,
  the last sale date, how the seller was matched and the status as of today; filtered by
  company, seller, status (`unmatched` is open or expired), minimum value, minimum age and
  filing dates; sorted by filing date or value; with CSV. `/api/notices/{accession}` adds every
  line of Table 1, the past three months' sales and each matched Form 4 sale (how many of its
  shares count against the notice).
- Company page: "Proposed sales (Form 144)". Price chart: notices as amber down-arrows at the
  approximate sale date (or the filing date), with a toggle, legend and tooltip giving the value
  and status. Insider page: the person's notices. Feed: a "Form 144" tab, filters kept in the
  address. Screener: "Form 144s with no Form 4 yet": open notices filed 5 or more days ago in
  the last 90 days, largest first.
- A row with sales opens them: date, shares counted (of the sale's shares), price, 10b5-1 and
  the Form 4. Matches by name show "≈".
- Fixed while there: number selects (minimum stake, value, age) showed blank when their value
  came from the address or a default.
- Checked on the dev database (the 8 fixture notices) in Chrome at 1280 px and a 390 px
  viewport: feed tab, screener, company page and chart (US Antimony), insider page.
- Tests: `tests/integration/test_form144_api.py` (a company's notices and their status, status,
  age, value and seller filters, CSV, detail with matched sales, chart markers).