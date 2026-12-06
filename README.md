# carney

Self-hosted web app to collect, explore and backtest US public trading disclosures from corporate insiders,
institutional managers (13F), 5%+ holders and members of Congress.

> **Status:** design stage. Requirements are in [docs/SRS.md](docs/SRS.md). No code yet.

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
| Stooq, Yahoo Finance, optional free-tier keys (e.g. Tiingo) | Daily prices, splits, dividends |

Things to know about the data:

- The SEC requires a User-Agent with your contact email and fewer than 10 requests per second.
- Form 144 coverage effectively starts in 2023, and structured 13D/G filings in December 2024.
- Congress amounts are disclosed as ranges, and some PTRs are scanned handwritten forms.
- Free price data lacks most delisted tickers, so each backtest reports its survivorship bias.

## Proposed stack

Python 3.12 (FastAPI, Polars, Procrastinate), PostgreSQL 16, SvelteKit, Docker Compose.
See [SRS §2.7](docs/SRS.md#27-proposed-technology-changeable).

## License

[MIT](LICENSE)
