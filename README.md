# carney

Self-hosted web app to collect, explore and backtest US public trading disclosures from corporate insiders,
institutional managers (13F), 5%+ holders and members of Congress.

> **Status:** under construction: delivery phases 1 (insider filings, prices), 2 (13F holdings), 3 (backtests) and 4 (Congress) are done; phase 5 (5% holders, Form 144, watchlists and alerts, sweeps) is next. Requirements are in [docs/SRS.md](docs/SRS.md);
> what works so far is tracked in [STORIES.md](STORIES.md).

## What it does

- **Ingests** every disclosure type below from 1 January 2020 to the present and keeps it current on a schedule.
- **Links** filers, issuers and securities, so one company, person or fund can be followed across forms.
- **Explores** the data in a web UI: company, insider, fund and Congress member pages, feeds, screeners,
  watchlists and alerts (email, webhook, ntfy).
- **Backtests** copy-strategies honestly: entry only after a disclosure became public, against benchmarks, with
  costs and a holdout period, and with every attempt logged so overfitting is visible.

It does **not** trade or connect to a broker, give investment advice, serve more than one user, or need paid data.

## Data sources (all free)

| Source | Content |
|---|---|
| SEC EDGAR archives and daily index | Forms 3, 4, 5, 13F-HR, SC 13D/G, 144 and amendments |
| SEC `data.sec.gov`, `company_tickers.json` | Filer metadata, CIK ↔ ticker |
| SEC Insider Transactions and Form 13F Data Sets | Quarterly bulk data for the 2020+ backfill |
| SEC Official List of 13(f) Securities | CUSIP reference |
| House Clerk Financial Disclosure | Congress trade reports (PTRs), House |
| Senate eFD | Congress trade reports (PTRs), Senate |
| OpenFIGI | CUSIP → ticker mapping |
| Yahoo Finance; Tiingo with a free API key | Daily prices, splits, dividends |

Things to know about the data:

- The SEC requires a User-Agent with your contact email and fewer than 10 requests per second.
- Form 144 coverage effectively starts in 2023, and structured 13D/G filings in December 2024.
- Congress amounts are disclosed as ranges, and some PTRs are scanned handwritten forms.
- Free price data lacks most delisted tickers, so each backtest reports its survivorship bias.
- Stooq, once a common free price source, now blocks scripted downloads, so carney does not use it.

## Quick start (Docker)

You need Docker with Compose, 4 CPU cores, 8 GB RAM and about 100 GB of free disk for a full backfill.

```sh
cp carney.example.toml carney.toml
# edit carney.toml: set sec.user_agent to your name and email (the SEC requires it)
docker compose up -d
```

Open <http://127.0.0.1:8000>. The UI is only published on localhost. To reach it from other machines, set a
password hash (`docker compose run --rm app carney auth hash-password`, then `server.password_hash` in
`carney.toml`) and `CARNEY_BIND_ADDRESS=0.0.0.0` in `.env`.

Services: `db` (PostgreSQL 16), `app` (API and web UI) and `worker` (scheduled ingestion and background jobs).
Both `app` and `worker` apply database migrations on start. The worker refuses to start until
`sec.user_agent` contains a real contact email.

On first start the worker loads the last 30 days of insider filings (Forms 3, 4 and 5), newest first. At the
default 6 requests a second this takes about an hour. Then it loads the last two quarters of institutional
holdings (13F filings from the last 6 months, about 1.5 GB of database): from the SEC's 13F data sets where
they exist (about 90 MB each, two minutes to load), and filing by filing for the recent months they don't cover
yet, which can take another hour. After that it checks EDGAR's latest filings every hour on business days and
catches up from the daily indexes every night.

For history back to `general.start_date` (2020-01-01 by default), run the backfill once:

```sh
docker compose exec worker carney ingest backfill
```

The backfill loads the SEC's bulk data sets, then fetches filings one by one for the months after the latest
data set. You can stop it and run it again: it picks up where it left off.

- Forms 3, 4 and 5: about 30 quarterly downloads, under an hour.
- 13F holdings: about 28 downloads of about 90 MB, two minutes or so of loading each, and about 14 GB of
  database for 2020 to now (about 3 million holdings a quarter). `--source insider` or `--source 13f` runs
  one of them; `form13f.enabled = false` in `carney.toml` leaves 13F out of everything.
- After each 13F load the securities are mapped to tickers with OpenFIGI, most valuable first, for up to an
  hour a run (`openfigi.max_minutes_per_run`). Without a key that is about 15,000 CUSIPs an hour, so 2020 to
  now (about 80,000) takes several nightly runs; a free [OpenFIGI](https://www.openfigi.com/api) key
  (`openfigi.api_key`) does it in minutes. OpenFIGI is sent CUSIPs and a generic User-Agent, nothing else.
- Then the quarters that changed are rebuilt: each manager's changes quarter over quarter, filings whose
  values are 1000 times off corrected, splits applied. About 45 seconds a quarter, so 20 minutes or so for
  2020 to now.

Prices are fetched every weekday evening after the US close, for every company in the filings and the benchmarks
(SPY, IWM, QQQ). The first run fetches full histories and takes a few hours at Yahoo's default pace; later runs
fetch only the new days. A free [Tiingo](https://www.tiingo.com) key (`prices.tiingo_api_key`) adds a fallback
for listed companies Yahoo fails on.

## Using it

- **Feed:** new disclosures, newest first, a tab per source. Insider transactions filter by trade type, role,
  form, value, dates, 10b5-1 plan and derivative or not, and sort by disclosure date, trade date or value.
  Congress trades filter by chamber, type, owner, asset, minimum amount, report date and late reporting. The
  filters are kept in the URL, so a filtered feed can be bookmarked.
- **Search** (also the box at the top of every page): companies by name, ticker, former ticker or CIK,
  insiders by name in either order ("tim cook" finds COOK TIMOTHY D), funds (13F managers) by name or
  CIK, and members of Congress by name, Bioguide ID or House seat ("MO-4").
- **Company page:** a price chart with the insiders' open-market buys and sells marked on it (at the trade
  or the disclosure date), open-market buying and selling over the last 90 and 365 days, every insider with
  what they bought and sold, and the company's transactions. Its institutional ownership from 13F reports:
  holders by quarter, how many opened, added to, reduced and sold out of positions, and each quarter's holders
  with their changes. Members of Congress's trades in it, also marked on the chart.
- **Insider page:** the companies they report at, their roles, their transactions, and the returns after each
  open-market purchase and sale: from the first open after the filing was public to 5, 20, 60 and 120 trading
  days later, raw and against SPY, with averages.
- **Fund page** (`/fund/<CIK>`): a 13F manager's holdings for any quarter it reported, with each position's
  change from the quarter before (new, added, reduced, sold out; adjusted for splits), weights, long value
  by quarter, sectors, top-10 weight, turnover and the filings behind it. Each position opens to its
  history. Values are as reported at the quarter's end; 13F reports are public up to 45 days later.
- **Member page** (`/member/<Bioguide ID>`): a member of Congress's terms and committees, how late they
  report trades, their trades as reported (amounts are ranges), the holdings their trades imply, and returns
  after their trades from the report's filing date and, not achievable, from the trade date. Reports carney
  couldn't read (scans) are listed with links, and their rows can be entered by hand.
- **Screeners** (`/screeners`): the 13F consensus: which securities managers held most, bought and sold most
  on net, and opened new positions in, for any quarter (by default the latest one whose 45-day filing
  deadline has passed; a quarter still being filed is marked as incomplete). Insider clusters: companies
  where several insiders, or the CEO or CFO, bought on the open market within a window, dated by the filing
  that completed the cluster. The largest Congress trades reported lately.
- **Feed returns:** above the feed, the forward returns of every event matching its filters (5 to 120
  trading days, raw and against a benchmark), from the first open after each filing was public.
- **Backtests** (`/backtests`): templates for insider clusters, any feed filter, copying one fund or several,
  the 13F consensus top N, and copying members of Congress (chosen members, or a chamber or party). A form made from each template's parameters sets the period, holdout split,
  capital, sizing, costs and slippage, and what happens when prices stop. Runs go to the worker with progress
  and cancel. Each run shows its equity curve against the benchmarks (and, for 13F, the "as-held" result no
  copier could get; for Congress, buying on the trade date), metrics for training, holdout and the whole period, year by year, its trades with their
  filings, and a bias report of the signals it skipped and why. Every run is kept: the attempt log counts the
  variants tried, and up to five runs can be compared.
- **Status:** per source (insider filings, 13F holdings, House and Senate reports), the latest filing loaded, counts, queued and
  failed documents, rows with data-quality flags (implausible prices, holdings that don't add up, prices far
  outside the day's range, 13F totals that don't match the cover page, guessed amendment types), the
  worker, jobs and runs. Start, cancel and retry jobs from here.
- **CUSIP mappings** (from the status page): 13F filings name securities by CUSIP. carney maps them to tickers
  and companies with OpenFIGI, then by name against SEC's lists, and shows how much of the latest complete
  quarter's value has a ticker. The review page lists what it couldn't map or isn't sure of, most valuable
  first; an override you set there is applied at once and kept.

Every table can be sorted and exported to CSV; the transaction CSV includes every matching row (up to
100,000). Every transaction links to the original filing on EDGAR, and every page says how fresh its data is.

## Configuration

One TOML file plus environment variables; see [carney.example.toml](carney.example.toml). Every key can be
overridden as `CARNEY_<SECTION>__<KEY>` (for example `CARNEY_SEC__RATE_LIMIT=4`), and secrets can go in `.env`
([.env.example](.env.example)). `carney config check` validates the result without printing secrets.

## Command line

```text
carney serve                 run the API and web UI
carney worker                run scheduled ingestion and background jobs
carney ingest backfill       history: bulk data sets, then filing by filing (--since, --until, --force)
carney ingest bootstrap      recent filings: --source insider (30 days) or 13f (6 months); run on first start
carney ingest latest         new filings from EDGAR's latest-filings feed (the hourly job)
carney ingest catch-up       the daily indexes since the last pass, retrying failures (the nightly job)
carney ingest reparse        parse archived filings again: failed ones, --outdated, or --accession
carney ingest retry          retry failures now: fetch again, or parse the archived copy (--id)
carney ingest cusips         map 13F CUSIPs to tickers (--cusip, --retry-not-found, --minutes; after 13F loads too)
carney ingest prices         daily prices, splits and dividends (the nightly job; --ticker, --full)
carney rebuild 13f           13F changes quarter over quarter (--quarter, --all; after 13F loads too)
carney backtest strategies   the backtest templates and their parameters
carney backtest run          run a template (--param name=value …; --queue for the worker)
carney backtest list         the attempt log
carney backtest show         a run's parameters, report and bias report as JSON
carney db upgrade            create the schema or apply pending migrations
carney db status             show applied vs. expected migrations
carney config check          validate configuration
carney auth hash-password
carney openapi               print the API schema
```

`ingest` commands run in the terminal and print a summary; add `--queue` to hand the job to the worker
instead. Except for `bootstrap`, they work on every source unless `--source insider` or `--source 13f` picks
one. In Docker: `docker compose exec worker carney <command>`.

Everything fetched from the SEC is kept, compressed, under `<data_dir>/raw`, so filings can be parsed again
without downloading them.

## Development

Prerequisites: [uv](https://docs.astral.sh/uv/), Node 24+, Docker.

```sh
make install     # Python (uv) and web (npm) dependencies
make dev-db      # PostgreSQL on localhost:5433
make migrate
make api         # API on :8000, auto-reload
make worker      # background worker
make web         # UI dev server on :5173, proxies /api to :8000
make test lint
```

`make` targets use `CARNEY_DATABASE__URL=postgresql+psycopg://carney:carney@localhost:5433/carney` unless you
set it. Tests use a separate `carney_test` database on the same server (override with
`CARNEY_TEST_DATABASE_URL`); tests that need the internet are skipped unless `CARNEY_TEST_NETWORK=1`.

After changing API endpoints or response models, run `make gen-api` to regenerate the UI's TypeScript types.
After changing ORM models, create a migration with `uv run carney db revision -m "describe the change"` and
review it.

### Layout

```text
src/carney/
  config.py        settings (TOML + environment)
  cli.py           `carney` command
  api/             FastAPI app: JSON API under /api (routers/), serves the built UI
  queries/         read queries behind the API: feed, search, entity pages, status
  analytics/       returns after disclosures, insider roles and clusters, returns after filtered events
  backtest/        engine (no look-ahead), price loader, metrics, bias report, point-in-time 13F, runs
  backtest/strategies/  templates: insider clusters, event filter, fund copy, multi-fund, 13F consensus,
                   Congress copy
  db/              SQLAlchemy models, engine, Alembic migrations
  jobs/            procrastinate job queue: tasks and schedules
  ingest/          run records, resume cursors, failure records
  net/             SEC, Congress and OpenFIGI HTTP clients and the shared rate limiters
  sources/sec/     EDGAR formats, the per-filing work queue, Forms 3/4/5 (ownership/), 13F (form13f/)
  sources/congress/  members, House and Senate trade reports (PTRs), assets to securities, rows by hand
  sources/identifiers/  CUSIPs: validation and repair, mapping to tickers (OpenFIGI, names), SEC's 13(f) list
  sources/prices/  price providers (Yahoo, Tiingo), adjustments and checks, the nightly update
  archive.py       write-once archive of fetched documents
web/               SvelteKit UI (static build, TypeScript, Tailwind, shadcn-svelte)
tests/             unit/ (no database) and integration/ (PostgreSQL)
docs/SRS.md        requirements
```

### Stack

Python 3.12 (FastAPI, SQLAlchemy 2 with Alembic, Procrastinate, httpx, lxml, Polars), PostgreSQL 16, SvelteKit
(static build, Svelte 5, Tailwind CSS 4, shadcn-svelte, Lightweight Charts, ECharts), Docker Compose. UI API
types are generated from the OpenAPI schema with `openapi-typescript`. See
[SRS §2.7](docs/SRS.md#27-proposed-technology-changeable).

## License

[MIT](LICENSE). Data comes from US government sources (SEC, House Clerk, Senate) and free price providers; check
each source's terms before redistributing it.
