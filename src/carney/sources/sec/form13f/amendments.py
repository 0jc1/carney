"""Which of a manager's 13F filings for a quarter make up its current report (13F-3, ING-8).

A manager's report for a quarter is its first 13F-HR plus any amendments:

- a *restatement* replaces everything filed so far;
- a *new holdings* amendment adds rows to it;
- a later 13F-HR (a refiled report) replaces it, like a restatement.

Filers mislabel amendments, so the label is checked against the rows: a "new holdings"
amendment most of whose rows repeat positions already reported (same CUSIP, amount and put/call)
is a restatement, and an unlabeled one is whichever its rows say. Amendments filed the same day apply in amendment number
order. Notices (13F-NT) hold no rows and take no part.

``resolve`` is pure: given every filing of one manager and quarter, in any order, it returns
the same answer, so filings may arrive in any order (bulk, per filing, amendments first).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date

from carney.sources.sec.form13f.model import NEW_HOLDINGS, RESTATEMENT

ORIGINAL = "original"
#: Flags this module owns on ``filing_13f.flags``.
GUESSED = "amendment_type_guessed"
PARTIAL = "partial_restatement"
ORPHAN = "orphan_amendment"
EMPTY = "empty_restatement"
REFILED = "refiled"
FLAGS = frozenset({GUESSED, PARTIAL, ORPHAN, EMPTY, REFILED})

#: A "new holdings" amendment more than this share of whose rows repeat positions of the current
#: report (same CUSIP, amount and put/call) is a restatement.
OVERLAP_RESTATES = 0.5
#: A restatement with fewer rows than this share of what it replaces is flagged partial.
PARTIAL_BELOW = 0.5
#: Restatements of reports smaller than this are never flagged partial.
PARTIAL_MIN_ROWS = 10

#: A position key: (CUSIP, amount, put/call). Amounts count: a "new holdings" amendment may add
#: rows in a security the report already lists (another account), which is not a repeat.
Key = tuple[str | None, int | None, str | None]


@dataclass(frozen=True)
class Member:
    filing_id: int
    accession: str
    is_amendment: bool
    filed_date: date
    amendment_no: int | None
    amendment_type: str | None
    row_count: int
    #: Position keys of the filing's rows; needed only when an amendment's type is checked.
    keys: frozenset[Key] = frozenset()

    @property
    def order(self) -> tuple:
        return (self.filed_date, self.is_amendment, self.amendment_no or 0, self.accession)


@dataclass
class Outcome:
    effective_type: str
    #: The filing this one amends (the base of the report when it was filed); None for
    #: originals and orphans.
    amends_filing_id: int | None = None
    #: The filing that replaced this one, when it is no longer part of the current report.
    superseded_by_id: int | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    flags: list[str] = field(default_factory=list)

    @property
    def is_current(self) -> bool:
        return self.superseded_by_id is None


def _overlap(member: Member, current: Collection[Member]) -> float:
    if not member.keys:
        return 0.0
    existing: set[Key] = set()
    for m in current:
        existing |= m.keys
    return len(member.keys & existing) / len(member.keys)


def needs_keys(members: Sequence[Member]) -> bool:
    """True when resolving these members compares rows (a group with a non-restatement
    amendment and something before it)."""
    return len(members) > 1 and any(
        m.is_amendment and m.amendment_type != RESTATEMENT for m in members
    )


def resolve(members: Sequence[Member]) -> dict[int, Outcome]:
    """How each filing of one manager's quarter applies, by filing id."""
    outcomes: dict[int, Outcome] = {}
    current: list[Member] = []

    def replace_with(member: Member) -> None:
        for old in current:
            outcomes[old.filing_id].effective_to = member.filed_date
            outcomes[old.filing_id].superseded_by_id = member.filing_id
        current.clear()
        current.append(member)

    for m in sorted(members, key=lambda m: m.order):
        outcome = Outcome(effective_type=ORIGINAL, effective_from=m.filed_date)
        outcomes[m.filing_id] = outcome
        if not current:
            if m.is_amendment:
                outcome.effective_type = m.amendment_type or RESTATEMENT
                outcome.flags.append(ORPHAN)
            current.append(m)
            continue
        base = current[0]
        if not m.is_amendment:
            outcome.flags.append(REFILED)
            replace_with(m)
            continue
        outcome.amends_filing_id = base.filing_id
        kind = m.amendment_type
        if kind != RESTATEMENT:
            restates = _overlap(m, current) > OVERLAP_RESTATES
            guessed = RESTATEMENT if restates else NEW_HOLDINGS
            if kind is None or guessed != kind:
                outcome.flags.append(GUESSED)
            kind = guessed
        outcome.effective_type = kind
        if kind == NEW_HOLDINGS:
            current.append(m)
            continue
        if m.row_count == 0:
            # A restatement without an information table amends the cover page only.
            outcome.flags.append(EMPTY)
            current.append(m)
            continue
        replaced_rows = sum(c.row_count for c in current)
        if replaced_rows >= PARTIAL_MIN_ROWS and m.row_count < PARTIAL_BELOW * replaced_rows:
            outcome.flags.append(PARTIAL)
        replace_with(m)

    # Superseded filings point at the latest version of the report (ING-8 convention).
    latest = current[0].filing_id if current else None
    for outcome in outcomes.values():
        if outcome.superseded_by_id is not None:
            outcome.superseded_by_id = latest
    return outcomes
