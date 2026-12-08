# House PTR fixtures

Real periodic transaction reports from the House Clerk (public records), chosen for their edge
cases, and a trimmed copy of the 2026 filing index:

| File | What it covers |
|---|---|
| `20034201.pdf` | Three pages, a row split across pages, descriptions, subholdings, `NYSEARCA: DIA`, `BRK.B`, a fund without a ticker |
| `20033981.pdf` | Cryptocurrency (`CRYPTO:BTC`, no ticker), subholdings, spouse and self rows |
| `20035821.pdf` | Rick Allen (GA-12), matched to a member in the members fixture |
| `20024923.pdf` | An amended report: the Clerk's transaction IDs and "Filing status: Amended" |
| `20025424.pdf` | Spouse rows, government securities, "Spouse/DC Over $1,000,000", a location and description |
| `20024542.pdf` | Call options (`[OP]`) with descriptions |
| `20024403.pdf` | A dependent child's (`DC`) trades |
| `20024606.pdf` | Joint (`JT`) trades |
| `20026639.pdf` | Exchanges (`E`) of non-public stock (`[PS]`) |
| `9116249.pdf` | A scanned paper report: no text layer |
| `2026FD_subset.zip` | The 2026 index, trimmed to 20034201, 20035821, 20033981, 9116249 and one candidate report (not a PTR); plus one made-up entry, 20099999, whose PDF doesn't exist (tests use it for a report not posted yet) |
