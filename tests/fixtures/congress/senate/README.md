# Senate eFD fixtures (hand-made)

**These files are hand-made, not downloaded.** The Senate's eFD (efdsearch.senate.gov) answered
every scripted request from the development machine with HTTP 403, so no real pages could be
saved. They follow the eFD's documented flow and page structure as public descriptions of it give
them: the terms form on `/search/home/`, the DataTables JSON of `/search/report/data/`, and the
report pages under `/search/view/ptr/{id}/` and `/search/view/paper/{id}/`. The members and
trades in them are illustrative; replace them with real saved pages once the site can be reached.

| File | What it is |
| --- | --- |
| `home.html` | The home page with the prohibition statement form and its CSRF token |
| `search_2026.json` | Search results: two electronic reports and one scan |
| `ptr_tuberville.html` | An electronic report: stock, option, municipal bond, crypto; a child's trade; "--" cells |
| `ptr_amendment.html` | An amended report ("Amendment 1") |
| `paper_scan.html` | A scanned report: two page images |
| `challenge.html` | A page that isn't the terms form (as a challenge or a redesign would be) |
