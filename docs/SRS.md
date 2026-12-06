# carney — Software Requirements Specification

| | |
|---|---|
| Version | 0.1 (draft) |
| Date | 2026-12-06 |
| Status | For review |
| Structure | Loosely follows ISO/IEC/IEEE 29148 (successor to IEEE 830) |

---

## 1. Introduction

### 1.1 Purpose

This document specifies the requirements for **carney**, a self-hosted web application that collects US public
trading disclosures (corporate insiders, institutional managers, large holders, and members of Congress),
lets one user explore them, and backtests strategies that copy them. It is the reference for design,
implementation and acceptance testing.

### 1.2 Scope

carney will:

- Ingest, from free public sources, every disclosure type in §2.4, from **1 January 2020** to the present, and keep
  it current on a schedule.
- Normalize filers, issuers and securities so one company, person or fund can be followed across forms.
- Provide a web UI for browsing, searching, watchlists, aggregate analysis and alerts.
- Backtest copy-strategies honestly: only using information as of the date it became public, against benchmarks,
  with costs, and with a holdout period.

carney will **not**:

- Place orders, connect to a broker, or offer paper or live trading.
- Give investment advice or rank anything as a recommendation.
- Serve more than one user, or be offered as a hosted multi-tenant service.
- Depend on any paid data source.

### 1.3 Background and lessons from prior work

Two open-source projects informed this specification:

| Project | What it does | What carney takes from it |
|---|---|---|
| `jrdpaulino/edgar-insider-copytrader` | Parses daily Form 4 XML, detects insider-purchase clusters, backtests on SEC bulk data, trades via Alpaca. | Form 4 parsing rules (code P, officer/director, 10b5-1 exclusion); bulk-dataset backtests; train/holdout sweeps. Its finding that the cluster signal had **no edge** (about −2% vs SPY/IWM at 90 days over ~2,100 signals) is why carney does analysis only and makes overfitting visible. |
| `denk1k/hedgesage` | Pulls 13F-HR for a curated fund list, backtests "copy this fund" portfolios, static Svelte UI. | 13F aggregation, manager-weighted and scaled-to-100% copy portfolios, multi-fund portfolio builder. It avoids storing generated data in git (~1.7 GB repo), relying on a paid CUSIP→ticker API, and leaving point-in-time entry and benchmarks unclear. |

Requirements below that come directly from those lessons are marked **[L]**.

### 1.4 Definitions

| Term | Meaning |
|---|---|
| Accession number | EDGAR's unique filing ID, `##########-YY-######`. |
| CIK | SEC Central Index Key; stable ID for a filer or issuer. |
| CUSIP | 9-character security identifier used in 13F filings. |
| FIGI | Bloomberg Open Symbology identifier, obtainable free via OpenFIGI. |
| Filing date / public date | The date a disclosure became publicly available. All backtests key off this, never the trade or period date. |
| PTR | Periodic Transaction Report filed by members of Congress under the STOCK Act. |
| Point-in-time (PIT) | Using only data that was knowable on the simulated date. |
| Holdout | A later date range excluded while choosing parameters, used once to evaluate. |
| Strategy run | One backtest execution with fixed parameters, recorded permanently. |

### 1.5 References

- SEC, *Accessing EDGAR Data* and *Fair Access* policy (User-Agent and ≤10 requests/second).
- SEC, *Insider Transactions Data Sets* (Forms 3/4/5), quarterly.
- SEC, *Form 13F Data Sets*, and *Official List of Section 13(f) Securities*.
- SEC EDGAR Ownership XML technical specification (Forms 3/4/5), Form 13F XML specification, Form 144 and
  Schedule 13D/G XML specifications.
- US House Clerk, Financial Disclosure Reports; US Senate, Electronic Financial Disclosure (eFD).
- OpenFIGI API documentation.

---

## 2. Overall description

### 2.1 Product perspective

carney is a standalone system run by its owner on a home server, workstation or small VPS. It has four
subsystems:

```
          ┌───────────────────────── carney ─────────────────────────┐
 SEC ───► │ Ingestion workers ─► Normalization ─► Database ◄─ API ◄──┼── Browser (UI)
 House ─► │   (scheduler, rate limits,  (entities,                   │
 Senate ► │    raw archive)            identifiers)   ▲              │
 Prices ► │                                           │              │
 FIGI ──► │                          Analytics & backtest engine ────┘
          └──────────────────────────────────────────────────────────┘
                                 │
                                 └─► Notifications (email / webhook / ntfy)
```

### 2.2 User

One **owner/operator**, technically capable (can run Docker and edit a config file), interested in markets and
research. The same person installs, configures and uses the system. No roles or permissions are needed beyond
signing in.

### 2.3 Operating environment

- Linux or macOS host with Docker and Docker Compose. Windows through WSL2 is best-effort.
- Minimum hardware: 4 CPU cores, 8 GB RAM, 100 GB free disk. Full backfill size is estimated in §5.3.
- Outbound HTTPS to the sources in §2.4.
- Modern evergreen browser (current Chrome, Firefox, Safari).

### 2.4 Data sources (all free)

| ID | Source | Content | Public delay | Used for |
|---|---|---|---|---|
| DS-1 | EDGAR daily/full index + filing archives (`www.sec.gov/Archives`) | Forms 3, 4, 5, 13F-HR, SC 13D/G, 144 and amendments | Real-time (index complete next morning) | Incremental ingest |
| DS-2 | EDGAR `data.sec.gov` submissions & `company_tickers.json` | Filer metadata, filing lists, current CIK↔ticker | Real-time | Entity metadata, lookups |
| DS-3 | SEC Insider Transactions Data Sets | Forms 3/4/5 in tabular form, quarterly | ~1 quarter | 2020+ backfill |
| DS-4 | SEC Form 13F Data Sets | 13F cover pages and holdings, tabular | ~1 quarter | 2020+ backfill |
| DS-5 | SEC Official List of 13(f) Securities | CUSIP, issuer name, class, quarterly | Quarterly | CUSIP reference |
| DS-6 | House Clerk Financial Disclosure | Yearly filing index (XML in zip) + PTR PDFs | Filing up to 45 days after trade | Congress trades (House) |
| DS-7 | Senate eFD | PTR search and reports (HTML for electronic filings, scanned images for paper ones) | Up to 45 days after trade | Congress trades (Senate) |
| DS-8 | OpenFIGI API (free tier, optional free key) | CUSIP → ticker / FIGI | — | Security mapping |
| DS-9 | Free price providers: Stooq and Yahoo Finance (via `yfinance`); optional free-tier key providers (e.g. Tiingo) | Daily OHLCV, splits, dividends | End of day | Valuation, backtests, benchmarks |

Source-specific constraints:

- **SEC:** every request must send a User-Agent naming the operator and an email address, and the total rate must
  stay under 10 requests/second. The SEC blocks clients that break these rules.
- **13F values:** since January 2023, 13F values are reported in dollars. Earlier filings reported thousands of
  dollars. Normalization must handle both.
- **Form 144:** electronic filing became mandatory in April 2023. Earlier notices were largely on paper, so Form 144
  coverage effectively begins in 2023.
- **Schedules 13D/G:** these became structured XML in December 2024. Earlier filings are HTML or text and can only
  be parsed best-effort.
- **Congress:** amounts are disclosed as ranges, not exact values. Some PTRs are scanned handwritten forms that cannot
  be parsed reliably without OCR.
- **Free price data:** it is unofficial, can change without notice, and generally lacks delisted tickers, which
  creates survivorship bias. See §3.6.

### 2.5 Constraints

- C-1 Only free data sources may be required. Optional free-tier API keys are allowed.
- C-2 Comply with each source's published access policy. Do not bypass access controls or terms pages.
- C-3 Single-user, self-hosted. No external telemetry.
- C-4 Open source under the repository's MIT license. Dependencies must have compatible licenses.
- C-5 No brokerage integration of any kind.

### 2.6 Assumptions and dependencies

- A-1 The SEC bulk data sets continue to be published at their current URLs and in their current formats.
- A-2 House and Senate disclosure sites remain publicly reachable without authentication beyond accepting terms.
- A-3 At least one free price provider remains usable. The provider layer is pluggable so a broken one can be
  replaced.
- A-4 The operator supplies a valid contact email for the SEC User-Agent.

### 2.7 Proposed technology (changeable)

| Layer | Proposal | Reason |
|---|---|---|
| Language / tooling | Python 3.12, `uv`, ruff, pytest | Both reference projects are Python; best XML, PDF and data libraries |
| API | FastAPI + Pydantic v2 | Typed JSON API with generated OpenAPI (AD-5) |
| Database | PostgreSQL 16, SQLAlchemy 2 + Alembic | Tens of millions of 13F rows (§5.3); window functions; API and worker writing at once |
| Job queue / scheduler | Procrastinate (Postgres-backed queue with periodic tasks) | Durable, resumable, cancellable jobs (ING-2, BT-13) with no Redis to run |
| HTTP / parsing | httpx, tenacity, a shared token-bucket limiter; lxml with `defusedxml` | ING-4 rate limits and retries; safe XML (NF-S4) |
| PDF / OCR | pdfplumber; Tesseract via pytesseract optional | House PTRs (CG-5) |
| Analytics / backtests | Polars + NumPy, custom engine | Point-in-time semantics (BT-1) are easier to guarantee in a small owned engine than in a generic framework |
| Frontend | SvelteKit (static build, TypeScript), Tailwind + shadcn-svelte, TanStack Table | Matches hedgesage; small bundle; good tables (UI-8) |
| Charts | TradingView Lightweight Charts (prices with event markers); Apache ECharts (everything else) | Both free and open source |
| API types | `openapi-typescript` generated from FastAPI | Frontend and backend stay in sync |
| Packaging | Docker Compose: `db`, `app` (API + built UI), `worker` | One-command self-hosting (NF-U1) |

---

## 3. Functional requirements

Priority: **M** = must (v1), **S** = should (v1 if feasible), **C** = could (later).

### 3.1 Ingestion — common

| ID | Requirement | Pri |
|---|---|---|
| ING-1 | The system shall run ingestion jobs on a configurable schedule (default: SEC sources hourly on business days and once nightly; Congress sources daily; prices nightly after US market close). | M |
| ING-2 | The system shall provide a **backfill** command that loads all sources from 2020-01-01 (configurable start date) and can be interrupted and resumed without duplicating data. | M |
| ING-3 | Incremental ingestion shall be idempotent: re-processing a filing (keyed by accession number or source document ID) shall not create duplicates. | M |
| ING-4 | All SEC HTTP access shall pass through one shared rate limiter (default 6 req/s, hard cap 9 req/s), send the configured User-Agent, retry with exponential backoff on 403/429/5xx, and refuse to start if the User-Agent lacks an email address. **[L]** | M |
| ING-5 | The system shall store each fetched raw document (compressed) with its source URL and fetch time, so parsing can be repeated without re-downloading. | M |
| ING-6 | Every parsed record shall keep a link to its source filing and the public date (EDGAR acceptance date/time or Congress filing date). | M |
| ING-7 | Parse failures shall be recorded per document with a reason, shown in an admin view, and retryable after parser upgrades. Ingestion shall continue past failures. | M |
| ING-8 | Amendments (`/A` forms) shall be linked to the filing they amend, and views shall use the latest version by default while keeping the original. | M |
| ING-9 | Backfill shall prefer SEC bulk data sets (DS-3, DS-4) over per-filing downloads where they cover the period, and switch to per-filing ingestion for the period after the latest bulk release. **[L]** | M |
| ING-10 | An ingestion status page shall show, per source: last successful run, latest public date covered, record counts, error counts, and running jobs. | M |
| ING-11 | Jobs shall be triggerable manually from the UI and the CLI. | S |

### 3.2 Ingestion — per source

#### Forms 3/4/5 (insiders)

| ID | Requirement | Pri |
|---|---|---|
| F4-1 | Parse issuer (CIK, name, ticker), each reporting owner (CIK, name, director/officer/10%-owner/other flags, officer title), and every non-derivative and derivative transaction and holding. | M |
| F4-2 | Store for each transaction: security title, date, transaction code, shares, price, acquired/disposed, shares owned after, direct/indirect ownership, footnotes, equity-swap flag. | M |
| F4-3 | Flag transactions made under a Rule 10b5-1 plan, using the structured checkbox (where present) or footnote text matching. **[L]** | M |
| F4-4 | Derive a normalized `trade_type` (open-market buy, open-market sell, grant/award, option exercise, tax withholding, gift, conversion, other) from the transaction code. | M |
| F4-5 | Handle filings with several reporting owners without double-counting the value of a transaction. | M |

#### Form 13F-HR (institutional managers)

| ID | Requirement | Pri |
|---|---|---|
| 13F-1 | Parse the cover page (manager CIK/name, period of report, filing date, amendment type, other included managers, table entry total and value total) and every information-table row (issuer, class, CUSIP, value, shares/principal amount, SH/PRN, put/call, investment discretion, voting authority). | M |
| 13F-2 | Normalize values to US dollars, accounting for the January 2023 change from thousands to dollars, and check the sum against the cover-page total, flagging mismatches. | M |
| 13F-3 | Apply amendments correctly: a **restatement** replaces the quarter's holdings, while a **new holdings** amendment adds to them (e.g. positions released from confidential treatment). | M |
| 13F-4 | Keep put and call rows separate from long equity positions. | M |
| 13F-5 | Compute quarter-over-quarter changes per manager and position: new, added, reduced, sold out, unchanged (share- and value-based). | M |
| 13F-6 | Ingest 13F-NT and combination reports enough to show which managers report through another filer. | C |

#### Schedules 13D / 13G (5%+ holders)

| ID | Requirement | Pri |
|---|---|---|
| 13D-1 | For XML-format filings (Dec 2024 onward), parse filer(s), subject company, CUSIP, shares, percent of class, schedule type (13D activist vs 13G passive) and, for 13D, Item 4 (purpose of transaction) text. | M |
| 13D-2 | For legacy HTML/text filings, capture filer, subject company, form type and filing date, and make a best-effort extraction of percent of class and shares, with a confidence flag. | S |
| 13D-3 | Link amendments in sequence so the UI can show a holder's stake history in one issuer. | M |

#### Form 144 (proposed insider sales)

| ID | Requirement | Pri |
|---|---|---|
| 144-1 | Parse issuer, seller, relationship to issuer, securities class, shares to be sold, aggregate market value, approximate sale date, and broker. | M |
| 144-2 | Where possible, match a Form 144 to subsequent Form 4 sales by the same person in the same issuer. | S |

#### Congress (STOCK Act PTRs)

| ID | Requirement | Pri |
|---|---|---|
| CG-1 | Download the House yearly filing index and PTR documents, and the Senate eFD PTR listings and reports, for 2020 onward. | M |
| CG-2 | Parse each transaction: member, chamber, owner (self/spouse/joint/dependent), asset description, ticker if stated, asset type, transaction type (purchase, sale, partial sale, exchange), transaction date, notification date, amount range. | M |
| CG-3 | Store amount ranges as lower and upper bounds, never as a single invented number. | M |
| CG-4 | Documents that cannot be parsed (e.g. scanned handwritten PTRs) shall be listed as "unparsed" with a link to the original, and shall be excluded from analytics. | M |
| CG-5 | Optional OCR pipeline for scanned PTRs, with every OCR-derived row flagged for review. | C |
| CG-6 | The UI shall allow the user to correct or enter rows for a document by hand. Manual rows are kept separate and survive re-parsing. | S |
| CG-7 | Maintain member metadata (name, chamber, state, party, committee assignments if freely available, term dates). | S |
| CG-8 | Compute reporting lag (filing date − transaction date) and flag late filings (over 45 days). | S |

#### Prices and identifiers

| ID | Requirement | Pri |
|---|---|---|
| PX-1 | Fetch daily OHLCV, split and dividend history for every security that appears in any disclosure and for configured benchmarks (default SPY, IWM, QQQ). | M |
| PX-2 | Use a provider interface with at least two free implementations and a configured fallback order. | M |
| PX-3 | Record which provider supplied each series, and detect and flag suspicious data (gaps, jumps over a set threshold, zero or negative prices). | M |
| PX-4 | Record tickers with no available price history, so their exclusion can be reported in backtests (survivorship). **[L]** | M |
| ID-1 | Map CUSIPs to tickers using, in order: local cache, user overrides, OpenFIGI, then a name match against the SEC 13(f) list and `company_tickers.json`. No paid source shall be required. **[L]** | M |
| ID-2 | Keep identifier history with validity dates (a ticker can change or be reused), and resolve tickers as of a given date. | M |
| ID-3 | Use issuer CIK as the primary company identity across forms. Congress assets are linked by ticker, with fuzzy name matching as a fallback, and unmatched assets queued for manual mapping. | M |
| ID-4 | Provide a UI to review and override unresolved or low-confidence mappings. | S |

### 3.3 Exploration UI

| ID | Requirement | Pri |
|---|---|---|
| UI-1 | **Global search** across companies (name, ticker, CIK), insiders, funds/managers, 5% holders and members of Congress. | M |
| UI-2 | **Company page:** price chart with disclosure events marked on it (insider buys/sells, 13D/G, Form 144, Congress trades); insider transaction table; institutional ownership by quarter (holders, shares, % change); 5%+ holders; Congress trades. | M |
| UI-3 | **Insider page:** roles across companies, transaction history, and returns after each open-market purchase or sale. | M |
| UI-4 | **Fund/manager page:** current holdings with weights, sector breakdown if available, quarter-over-quarter changes, holdings history, concentration (top-10 weight, number of positions), turnover, and the "as-held" vs "copy" performance in §3.5. | M |
| UI-5 | **Member of Congress page:** trades, lag statistics, holdings implied by net trades, and copy performance. | M |
| UI-6 | **Feeds:** a chronological feed of new disclosures, filterable by form type, trade type, value, role, issuer market cap, watchlist only. | M |
| UI-7 | **Screeners:** insider clusters (§3.4); most-bought/sold by funds this quarter; new 13D activist stakes; largest Congress trades; Form 144s with no matching Form 4 yet. | M |
| UI-8 | Every table shall be sortable, filterable and exportable to CSV. | M |
| UI-9 | Every row derived from a filing shall link to the original document on the source site. | M |
| UI-10 | Every page shall show how fresh its data is (latest public date ingested for the relevant source). | M |
| UI-11 | Responsive layout usable on a phone for reading feeds and entity pages. | S |
| UI-12 | Light and dark theme. | C |

### 3.4 Analytics

| ID | Requirement | Pri |
|---|---|---|
| AN-1 | **Insider clusters:** detect issuers where at least N distinct insiders made open-market buys totaling at least $X within W days by filing date, or one CEO/CFO bought at least $Y. N, X, W and Y are configurable. 10b5-1 trades and 10%-only owners are excluded by default. **[L]** | M |
| AN-2 | **Insider sentiment** per issuer and market-wide: buy/sell counts and values over rolling windows, excluding planned (10b5-1) and non-open-market trades. | M |
| AN-3 | **13F consensus:** securities held by the most tracked managers, largest aggregate net buying/selling per quarter, and new positions shared by multiple managers. | M |
| AN-4 | **Manager groups:** user-defined groups of managers (e.g. "value funds") with group-level holdings and changes. | S |
| AN-5 | **Event returns:** for any filtered set of disclosure events, forward returns at configurable horizons (default 5, 20, 60, 120 trading days) measured from the next open after the public date, raw and in excess of a chosen benchmark, with mean, median, hit rate, count and standard error. | M |
| AN-6 | **Ownership overlap:** compare two or more funds' holdings (shared positions, weight differences). | S |
| AN-7 | **Congress committee overlap:** flag trades in issuers whose sector falls under the member's committee jurisdiction, where committee and sector data are freely available. | C |

### 3.5 Backtesting

| ID | Requirement | Pri |
|---|---|---|
| BT-1 | **Point-in-time entry:** a simulated trade may only use information public before the simulated decision. Default entry is the next trading day's open after the public date. For Congress, that is the PTR filing date, not the transaction date. For 13F, it is the filing date, not the period end. **[L]** | M |
| BT-2 | Built-in strategy templates: (a) insider-cluster follow; (b) single-fund 13F copy, either as-weighted or scaled to 100% equity; (c) multi-fund / group copy with configurable weighting (equal per fund, by fund AUM, consensus count); (d) 13F consensus top-N; (e) member/chamber/party Congress copy; (f) 13D activist follow; (g) user-defined event filter from AN-5 with fixed hold period. | M |
| BT-3 | Parameters per run: start/end dates, initial capital, position sizing (equal, value-weighted, capped), maximum positions, hold period or rebalance-on-filing, transaction cost (bps per side, default 10), slippage, cash return (default 0). For Congress range amounts: lower bound, midpoint or equal-weight. | M |
| BT-4 | Handle splits and dividends (total-return prices), and positions whose price series ends (delisting / missing). Treatment is configurable: exit at last price, or exit at zero. It shall be reported. | M |
| BT-5 | Report: equity curve versus one or more benchmarks; CAGR, volatility, Sharpe, Sortino, maximum drawdown, beta and alpha against the benchmark, turnover, number of trades, hit rate, exposure; per-trade log; year-by-year table. | M |
| BT-6 | **Holdout discipline:** each run may set a train/holdout split date. Results show the two periods side by side, and the holdout is visually marked as the only out-of-sample evidence. **[L]** | M |
| BT-7 | **Attempt log:** every run is stored permanently (strategy, parameters, data snapshot date, results). The UI shows how many variants of a strategy have been tried on the same period, with a warning that the best of many tries is likely luck. **[L]** | M |
| BT-8 | **Bias report** attached to each run: number and share of signals skipped for missing prices, unresolved identifiers or unparsed documents, and a standing note on survivorship bias of free price data. **[L]** | M |
| BT-9 | For 13F strategies, also show **"as-held" performance** (holdings valued from period end), clearly labelled as not achievable by a copier, next to the copy result, so the cost of the 45-day delay is visible. | S |
| BT-10 | Parameter sweeps: run a grid of parameter values in one job, each as a logged attempt (BT-7), with results ranked by train-period metric and holdout shown alongside. | S |
| BT-11 | Strategies are defined in code behind a documented Python interface so the user can add new ones without changing the engine. | S |
| BT-12 | Comparison view: overlay up to five runs' equity curves and metrics. | S |
| BT-13 | Backtests run as background jobs with progress, and can be cancelled. A typical single-strategy 2020-present run should finish in under 60 seconds (§4.1). | M |

### 3.6 Watchlists and alerts

| ID | Requirement | Pri |
|---|---|---|
| AL-1 | Watchlists of companies, insiders, managers, 5% holders and members of Congress. | M |
| AL-2 | Alert rules: any new disclosure matching a saved feed filter (UI-6) or screener (UI-7), including "new insider cluster" and "watched fund filed new 13F". | M |
| AL-3 | Delivery channels: in-app notification list, email via user-supplied SMTP, generic webhook (JSON), and ntfy. | M |
| AL-4 | Optional daily or weekly digest instead of instant alerts. | S |
| AL-5 | Each alert links to the disclosure and records when it was sent. Rules do not fire twice for the same disclosure. | M |

### 3.7 Administration

| ID | Requirement | Pri |
|---|---|---|
| AD-1 | Configuration through one file plus environment variables: SEC User-Agent, start date, schedules, rate limits, provider order and optional keys, notification settings, default benchmarks. | M |
| AD-2 | CLI covering: init database, backfill (per source and date range), run incremental ingest, re-parse failures, rebuild derived tables, run a backtest, and export/import the database. | M |
| AD-3 | Database migrations shall be versioned and applied automatically on upgrade. | M |
| AD-4 | Backup and restore commands (database dump plus raw-document archive). | S |
| AD-5 | Read-only JSON API covering everything the UI shows, documented with OpenAPI. | S |

---

## 4. Non-functional requirements

### 4.1 Performance

| ID | Requirement |
|---|---|
| NF-P1 | Entity pages and feeds load in under 1 second (p95) on the minimum hardware, with full 2020-present data loaded. |
| NF-P2 | Global search returns results in under 300 ms (p95). |
| NF-P3 | Full backfill from 2020, using bulk data sets, completes in under 24 hours on the minimum hardware with default rate limits. Congress OCR is excluded. |
| NF-P4 | Incremental SEC ingest shows a new Form 4 in carney within 2 hours of EDGAR acceptance under the default schedule. |
| NF-P5 | A single-strategy backtest over 2020-present finishes in under 60 seconds. A 50-variant sweep finishes in under 30 minutes. |

### 4.2 Reliability and data integrity

| ID | Requirement |
|---|---|
| NF-R1 | Ingestion jobs are crash-safe: work is committed in batches, and a restart resumes from the last committed point. |
| NF-R2 | Derived tables (QoQ changes, clusters, aggregates) can be rebuilt fully from raw stored filings. |
| NF-R3 | Automated validation checks run after each ingest: 13F value totals vs cover page, Form 4 share math, duplicate accessions, and price sanity. Failures appear on the status page. |
| NF-R4 | Raw documents are never modified after storage. |

### 4.3 Security and privacy

| ID | Requirement |
|---|---|
| NF-S1 | The web UI listens on localhost by default. Exposing it on a network requires an explicit setting, and then a password (stored hashed) is required. |
| NF-S2 | Secrets (SMTP password, optional API keys) are read from the environment or a secrets file, and never shown in the UI or logs. |
| NF-S3 | No telemetry or outbound calls other than the configured data sources and notification channels. |
| NF-S4 | Parsers treat all fetched documents as untrusted: XML entity expansion disabled, size limits on PDFs and documents. |

### 4.4 Compliance

| ID | Requirement |
|---|---|
| NF-C1 | SEC fair-access policy is followed (ING-4). The configured rate cannot exceed 9 requests/second. |
| NF-C2 | The Senate eFD terms of use are accepted the way the site intends and are not bypassed. If access requires more than that, the Senate source is disabled with a clear status message. |
| NF-C3 | The UI shows a permanent "not investment advice; past performance and backtests do not predict future results" notice on backtest and analytics pages. |

### 4.5 Usability

| ID | Requirement |
|---|---|
| NF-U1 | First run to a working UI with recent data (last 30 days) takes no more than three commands after cloning: copy config, edit User-Agent, `docker compose up`. |
| NF-U2 | Every metric and column has a tooltip or help text defining it, including which date (trade, filing, period) it uses. |
| NF-U3 | Ranges (Congress amounts) and estimates (OCR, fuzzy matches) are visually distinct from exact values. |

### 4.6 Maintainability

| ID | Requirement |
|---|---|
| NF-M1 | Each data source is an isolated module behind a common interface (`discover`, `fetch`, `parse`, `load`), so a source can be fixed or disabled without touching others. |
| NF-M2 | Parsers have offline tests using saved sample documents, including known edge cases: multi-owner Form 4, pre- and post-2023 13F values, 13F restatement amendment, 13D legacy and XML, House electronic and scanned PTR, Senate electronic PTR. |
| NF-M3 | Backtest engine has tests that prove no look-ahead, e.g. a synthetic signal whose return is known only after its public date must not be captured. |
| NF-M4 | Test coverage of parsers and backtest engine is at least 80% of lines. |

---

## 5. Data requirements

### 5.1 Core entities

| Entity | Key fields |
|---|---|
| `filer` | CIK, name, type (person, manager, company), name history |
| `issuer` | CIK, name, SIC/sector, exchange, ticker history |
| `security` | internal ID, CUSIP, FIGI, ticker history (with validity dates), issuer ID, class |
| `politician` | ID, name, chamber, state, party, term dates |
| `filing` | source, accession/doc ID, form type, filer, issuer, period, public date/time, amendment-of, raw document ref, parse status |
| `insider_txn` | filing, owner, roles, security, date, code, normalized trade type, shares, price, value, A/D, owned after, direct/indirect, 10b5-1 flag |
| `holding_13f` | filing, manager, period, security, value USD, shares/principal, SH/PRN, put/call, discretion, voting |
| `holding_13f_change` | manager, security, period, prior/current shares and value, change type |
| `stake_13dg` | filing, filer(s), issuer, schedule type, shares, percent, purpose text, confidence |
| `notice_144` | filing, seller, issuer, shares, market value, planned date, matched Form 4 |
| `congress_txn` | document, politician, owner, asset text, security (nullable), type, txn date, notification date, filing date, amount low/high, parse method (text/OCR/manual) |
| `price_bar` | security, date, OHLCV, adjusted close, provider |
| `corporate_action` | security, date, split ratio / dividend |
| `watchlist`, `alert_rule`, `alert_event` | §3.6 |
| `strategy_run`, `run_trade`, `run_equity_point` | §3.5 |
| `ingest_job`, `parse_error` | §3.1 |

### 5.2 Retention

All data is kept indefinitely. Raw documents are kept compressed. The user can prune raw documents older than a
chosen date, but only after confirming that this prevents re-parsing those documents.

### 5.3 Volume estimates (2020 to present, approximate, to be verified during backfill)

| Data | Approximate volume |
|---|---|
| Forms 3/4/5 | ~1,000+ filings per business day → roughly 2M filings |
| 13F holdings | ~7–9k managers per quarter, ~2–3M rows per quarter → tens of millions of rows |
| 13D/G, Form 144 | Hundreds of thousands of filings combined |
| Congress PTR transactions | Tens of thousands |
| Price bars | ~15–20k securities × ~1,750 trading days → roughly 30M rows |
| Total database | ~30–60 GB, plus raw-document archive (compressed) |

These estimates set the minimum hardware in §2.3 and make bulk data sets necessary for backfill (ING-9): fetching
~2M Form 4 filings one by one at 6 req/s would take about four days.

---

## 6. External interfaces

### 6.1 User interface

A web UI served by the `web` container. Main navigation: Feed, Screeners, Search, Watchlists, Backtests, Status,
Settings.

### 6.2 Software interfaces

| Interface | Direction | Protocol |
|---|---|---|
| SEC EDGAR, data.sec.gov, SEC bulk datasets | Out | HTTPS GET, rate-limited |
| House Clerk, Senate eFD | Out | HTTPS GET/POST (form-based search), polite rate |
| OpenFIGI | Out | HTTPS POST (batch mapping) |
| Price providers | Out | HTTPS GET via provider adapters |
| SMTP / webhook / ntfy | Out | SMTP+TLS / HTTPS POST |
| carney API | In | HTTP JSON (OpenAPI), same auth as UI |

### 6.3 Hardware interfaces

None.

---

## 7. Acceptance criteria (v1)

1. A clean install on minimum hardware completes the 2020-present backfill of all **M** sources within NF-P3, with
   per-source parse success rates of at least: Form 4 99%, 13F 99%, 13D/G (XML) 98%, Form 144 98%, House electronic
   PTRs 95%, Senate electronic PTRs 95%.
2. For a sample of 20 hand-checked filings per source, every parsed field matches the source document.
3. CUSIP→ticker resolution covers at least 95% of 13F holding value in the latest quarter, using free sources and
   no manual overrides.
4. The no-look-ahead test (NF-M3) passes. A 13F copy backtest enters each position no earlier than the next open
   after its filing date.
5. Each strategy template in BT-2 runs end to end and produces the full report in BT-5 with a bias report (BT-8).
6. An alert rule for a watched fund triggers exactly once, through each channel, when that fund files a new 13F.

---

## 8. Open questions and risks

| # | Item | Plan |
|---|---|---|
| Q-1 | Free price data lacks most delisted tickers, so backtests are biased upward. | Report the bias (BT-8, PX-4). Allow import of a user-supplied CSV price archive. |
| Q-2 | The Senate eFD may change its access flow or add bot protection. | Isolate it as a module (NF-M1) and disable it with a clear message (NF-C2). |
| Q-3 | OpenFIGI free-tier limits may slow the first CUSIP mapping. | Cache permanently. Map in batches during backfill. Name-match fallback. |
| Q-4 | Pre-December-2024 13D/G filings are unstructured. | Best-effort extraction with a confidence flag (13D-2). |
| Q-5 | Scanned House PTRs. | Unparsed by default, optional OCR (CG-5), manual entry (CG-6). |
| Q-6 | Stack choice in §2.7 is a proposal. | Confirm before implementation starts. |
| Q-7 | Whether to also ingest Form 13F-NT, N-PORT (mutual fund holdings), or Form 4 for non-listed issuers. | Out of scope for v1. Revisit after v1. |

---

## Appendix A — Suggested delivery phases

| Phase | Contents |
|---|---|
| 1 | Skeleton (Docker, DB, config, scheduler, status page); Form 4 bulk + incremental; prices; company and insider pages; feed. |
| 2 | 13F bulk + incremental, CUSIP mapping, fund pages, QoQ changes, consensus screener. |
| 3 | Backtest engine with no-look-ahead tests; insider and 13F templates; attempt log; bias report. |
| 4 | Congress (House, then Senate); Congress pages and templates. |
| 5 | 13D/G, Form 144; watchlists and alerts; sweeps; polish. |
