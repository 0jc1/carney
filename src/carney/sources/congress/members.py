"""Members of Congress (CG-7) from the public-domain congress-legislators project.

Four files: the current and historical legislators (names, Bioguide IDs and every term with its
chamber, state, district and party) and the current committees and their members. Only members
with a term ending after ``general.start_date`` are kept. Committee assignments are current only:
no free source has their history.

``MemberIndex`` matches a report's filer to a member (``match``): for the House by state and
district on the filing date and the last name, for the Senate by the last name, state and term
dates. A filer matching no one gets a member row of their own (``resolve_filer``), without a
Bioguide ID, which the operator can later link to the right member.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from carney.db.models import Politician, PoliticianCommittee, PoliticianTerm
from carney.db.models.congress import HOUSE, SENATE
from carney.ingest.bookkeeping import get_state, put_state
from carney.ingest.runs import Run
from carney.sources.congress.context import CongressContext
from carney.sources.congress.names import (
    first_names_agree,
    last_names_agree,
    person_key,
    person_words,
)

logger = logging.getLogger(__name__)

SOURCE = "congress-members"
ARCHIVE_SOURCE = "congress-members"
FILES = (
    "legislators-current.json",
    "legislators-historical.json",
    "committees-current.json",
    "committee-membership-current.json",
)
#: Members file reports for a while after leaving office (a final report, late trades).
TERM_GRACE = timedelta(days=90)
#: Members are refreshed by the daily job when older than this.
REFRESH_DAYS = 7

_CHAMBER = {"rep": HOUSE, "sen": SENATE}
_COMMITTEE_CHAMBER = {"house": HOUSE, "senate": SENATE, "joint": "joint"}


class MembersFormatError(ValueError):
    """A members file isn't what congress-legislators publishes."""


@dataclass(frozen=True)
class Term:
    chamber: str
    state: str
    district: int | None
    party: str | None
    start: date
    end: date


@dataclass(frozen=True)
class Member:
    bioguide_id: str
    first_name: str
    last_name: str
    nickname: str | None
    full_name: str
    terms: tuple[Term, ...]
    current: bool

    @property
    def latest(self) -> Term:
        return max(self.terms, key=lambda t: t.start)


@dataclass(frozen=True)
class Assignment:
    bioguide_id: str
    code: str
    name: str
    chamber: str
    title: str | None
    rank: int | None


def _terms(raw: Iterable[dict[str, Any]], since: date) -> tuple[Term, ...]:
    terms = []
    for t in raw:
        chamber = _CHAMBER.get(t.get("type", ""))
        if chamber is None:
            continue
        try:
            start, end = date.fromisoformat(t["start"]), date.fromisoformat(t["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise MembersFormatError(f"term without dates: {t!r}") from exc
        if end < since:
            continue
        district = t.get("district")
        terms.append(
            Term(
                chamber=chamber,
                state=str(t.get("state", ""))[:2],
                district=int(district) if chamber == HOUSE and district is not None else None,
                party=t.get("party"),
                start=start,
                end=end,
            )
        )
    return tuple(sorted(terms, key=lambda t: t.start))


def parse_members(content: bytes, *, current: bool, since: date) -> list[Member]:
    """The members in a legislators file with a term ending on or after ``since``."""
    try:
        entries = json.loads(content)
    except json.JSONDecodeError as exc:
        raise MembersFormatError(f"not JSON: {exc}") from exc
    if not isinstance(entries, list):
        raise MembersFormatError("expected a list of legislators")
    members = []
    for entry in entries:
        ids = entry.get("id") or {}
        bioguide = ids.get("bioguide")
        name = entry.get("name") or {}
        if not bioguide or not name.get("last"):
            continue
        terms = _terms(entry.get("terms") or [], since)
        if not terms:
            continue
        first = name.get("first") or ""
        official = name.get("official_full")
        full = official or " ".join(p for p in (name.get("nickname") or first, name["last"]) if p)
        members.append(
            Member(
                bioguide_id=bioguide,
                first_name=first,
                last_name=name["last"],
                nickname=name.get("nickname"),
                full_name=full,
                terms=terms,
                current=current,
            )
        )
    return members


def parse_assignments(committees: bytes, memberships: bytes) -> list[Assignment]:
    """Current full-committee assignments (subcommittees are left out)."""
    try:
        listed = json.loads(committees)
        members = json.loads(memberships)
    except json.JSONDecodeError as exc:
        raise MembersFormatError(f"not JSON: {exc}") from exc
    if not isinstance(listed, list) or not isinstance(members, dict):
        raise MembersFormatError("unexpected committee files")
    names = {
        c["thomas_id"]: (c.get("name") or c["thomas_id"], c.get("type", ""))
        for c in listed
        if c.get("thomas_id")
    }
    out = []
    for code, people in members.items():
        if code not in names or not isinstance(people, list):
            continue
        name, kind = names[code]
        for person in people:
            if not person.get("bioguide"):
                continue
            rank = person.get("rank")
            out.append(
                Assignment(
                    bioguide_id=person["bioguide"],
                    code=code,
                    name=name,
                    chamber=_COMMITTEE_CHAMBER.get(kind, kind or "joint"),
                    title=person.get("title"),
                    rank=rank if isinstance(rank, int) else None,
                )
            )
    return out


def load_members(
    session: Session, members: Sequence[Member], assignments: Sequence[Assignment], today: date
) -> dict[str, int]:
    """Upsert members, replace their terms, and replace every committee assignment."""
    counts = {"members": 0, "terms": 0, "committee_seats": 0}
    by_id = {}
    # A member in both files (current wins): keep the current entry.
    for m in sorted(members, key=lambda m: m.current):
        by_id[m.bioguide_id] = m
    existing = dict(
        session.execute(
            select(Politician.bioguide_id, Politician.id).where(
                Politician.bioguide_id.in_(list(by_id))
            )
        ).all()
    )
    for m in by_id.values():
        latest = m.latest
        values = {
            "first_name": m.first_name,
            "last_name": m.last_name,
            "nickname": m.nickname,
            "full_name": m.full_name,
            "last_name_key": person_key(m.last_name),
            "chamber": latest.chamber,
            "state": latest.state,
            "district": latest.district,
            "party": latest.party,
            "term_start": latest.start,
            "term_end": latest.end,
            "current": m.current,
        }
        stmt = insert(Politician).values(bioguide_id=m.bioguide_id, **values)
        politician_id = session.execute(
            stmt.on_conflict_do_update(
                index_elements=[Politician.bioguide_id], set_=values
            ).returning(Politician.id)
        ).scalar_one()
        existing[m.bioguide_id] = politician_id
        session.execute(delete(PoliticianTerm).where(PoliticianTerm.politician_id == politician_id))
        session.add_all(
            PoliticianTerm(
                politician_id=politician_id,
                chamber=t.chamber,
                state=t.state,
                district=t.district,
                party=t.party,
                start=t.start,
                end=t.end,
            )
            for t in m.terms
        )
        counts["members"] += 1
        counts["terms"] += len(m.terms)
    # Members no longer in the current list are no longer serving.
    serving = [b for b, m in by_id.items() if m.current]
    session.execute(
        update(Politician)
        .where(Politician.current, Politician.bioguide_id.not_in(serving))
        .values(current=False)
    )
    session.execute(delete(PoliticianCommittee))
    seats = {}
    for a in assignments:
        politician_id = existing.get(a.bioguide_id)
        if politician_id is not None:
            seats[(politician_id, a.code)] = PoliticianCommittee(
                politician_id=politician_id,
                committee_code=a.code,
                committee_name=a.name,
                chamber=a.chamber,
                title=a.title,
                rank=a.rank,
                as_of=today,
            )
    session.add_all(seats.values())
    counts["committee_seats"] = len(seats)
    session.flush()
    return counts


def refresh(ctx: CongressContext, run: Run) -> dict[str, int]:
    """Fetch the four files, archive them and load the members (CG-7)."""
    base = ctx.settings.congress.members_url
    contents: dict[str, bytes] = {}
    with ctx.sessions() as session:
        for name in FILES:
            url = f"{base}/{name}"
            fetched = ctx.members.get(url)
            if fetched is None:
                raise MembersFormatError(f"{url} was not found")
            ctx.archive.put(
                session,
                source=ARCHIVE_SOURCE,
                url=url,
                content=fetched.content,
                content_type=fetched.content_type,
            )
            contents[name] = fetched.content
            run.heartbeat()
        session.commit()
    since = ctx.settings.general.start_date
    members = parse_members(contents[FILES[0]], current=True, since=since)
    members += parse_members(contents[FILES[1]], current=False, since=since)
    assignments = parse_assignments(contents[FILES[2]], contents[FILES[3]])
    today = ctx.today()
    with ctx.sessions() as session:
        counts = load_members(session, members, assignments, today)
        put_state(session, SOURCE, "refreshed", {"on": today.isoformat(), **counts})
        session.commit()
    run.add(**counts)
    logger.info("members: %s", counts)
    return counts


def refresh_if_stale(ctx: CongressContext, run: Run, *, days: int = REFRESH_DAYS) -> bool:
    """Refresh the members when they were last loaded more than ``days`` ago (or never)."""
    with ctx.sessions() as session:
        state = get_state(session, SOURCE, "refreshed")
    if state and date.fromisoformat(state["on"]) > ctx.today() - timedelta(days=days):
        return False
    refresh(ctx, run)
    return True


# --- matching filers to members ------------------------------------------------------------------


@dataclass(frozen=True)
class Filer:
    """Who a report says filed it."""

    chamber: str
    last_name: str
    first_name: str
    #: Two-letter state, when the report gives it.
    state: str | None
    #: House district, when the report gives it ("MO04" gives 4).
    district: int | None
    #: The report's filing date.
    day: date

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.first_name.strip(), self.last_name.strip()) if p)


def parse_state_district(state_dst: str | None) -> tuple[str | None, int | None]:
    """House "StateDst" codes: "MO04" is Missouri's 4th district, "AK00" an at-large seat."""
    raw = (state_dst or "").strip().upper()
    state = raw[:2] if len(raw) >= 2 and raw[:2].isalpha() else None
    district = int(raw[2:]) if state and raw[2:].isdigit() else None
    return state, district


@dataclass(frozen=True)
class _Candidate:
    politician_id: int
    first_name: str
    nickname: str | None
    last_name: str
    term: Term


@dataclass
class MemberIndex:
    """Every member's terms, for matching filers."""

    by_seat: dict[tuple[str, str, int | None], list[_Candidate]] = field(
        default_factory=lambda: defaultdict(list)
    )
    by_chamber: dict[str, list[_Candidate]] = field(default_factory=lambda: defaultdict(list))

    @classmethod
    def load(cls, session: Session) -> MemberIndex:
        index = cls()
        rows = session.execute(
            select(
                PoliticianTerm.politician_id,
                Politician.first_name,
                Politician.nickname,
                Politician.last_name,
                PoliticianTerm.chamber,
                PoliticianTerm.state,
                PoliticianTerm.district,
                PoliticianTerm.party,
                PoliticianTerm.start,
                PoliticianTerm.end,
            ).join(Politician, Politician.id == PoliticianTerm.politician_id)
        ).all()
        for pid, first, nick, last, chamber, state, district, party, start, end in rows:
            term = Term(chamber, state, district, party, start, end)
            candidate = _Candidate(pid, first, nick, last, term)
            index.by_seat[(chamber, state, district)].append(candidate)
            index.by_chamber[chamber].append(candidate)
        return index

    @staticmethod
    def _serving(c: _Candidate, day: date) -> bool:
        return c.term.start - TERM_GRACE <= day <= c.term.end + TERM_GRACE

    @staticmethod
    def _one(candidates: Iterable[_Candidate], filer: Filer) -> int | None:
        ids = {c.politician_id for c in candidates}
        if len(ids) == 1:
            return ids.pop()
        if len(ids) > 1:
            # Two members of the same name: the first name decides.
            narrowed = {
                c.politician_id
                for c in candidates
                if first_names_agree(filer.first_name, c.first_name, c.nickname)
            }
            if len(narrowed) == 1:
                return narrowed.pop()
        return None

    def match(self, filer: Filer) -> int | None:
        """The member who filed, or None when no member (or more than one) fits."""
        if not person_words(filer.last_name):
            return None
        if filer.chamber == HOUSE and filer.state and filer.district is not None:
            seat = [
                c
                for c in self.by_seat.get((HOUSE, filer.state, filer.district), [])
                if self._serving(c, filer.day) and last_names_agree(filer.last_name, c.last_name)
            ]
            found = self._one(seat, filer)
            if found is not None:
                return found
        # By name: in the state when known, serving on the day.
        named = [
            c
            for c in self.by_chamber.get(filer.chamber, [])
            if self._serving(c, filer.day)
            and (filer.state is None or c.term.state == filer.state)
            and last_names_agree(filer.last_name, c.last_name)
        ]
        found = self._one(named, filer)
        if found is not None or filer.state is not None:
            return found
        # No state given (Senate search results): the first name must agree too.
        return self._one(
            [c for c in named if first_names_agree(filer.first_name, c.first_name, c.nickname)],
            filer,
        )


def resolve_filer(session: Session, index: MemberIndex, filer: Filer) -> int:
    """The member who filed: matched, or a member row of the filer's own (no Bioguide ID),
    reused for their later reports (or the member it was linked to by hand)."""
    found = index.match(filer)
    if found is not None:
        return found
    key = person_key(filer.last_name)
    for pid, first, merged_into in session.execute(
        select(Politician.id, Politician.first_name, Politician.merged_into_id).where(
            Politician.bioguide_id.is_(None),
            Politician.last_name_key == key,
            Politician.chamber == filer.chamber,
            Politician.state.is_not_distinct_from(filer.state),
        )
    ).all():
        if first_names_agree(filer.first_name, first):
            # Linked by hand to a member: their later reports are the member's too.
            return merged_into or pid
    politician = Politician(
        bioguide_id=None,
        first_name=filer.first_name.strip(),
        last_name=filer.last_name.strip(),
        full_name=filer.full_name,
        last_name_key=key,
        chamber=filer.chamber,
        state=filer.state,
        district=filer.district,
    )
    session.add(politician)
    session.flush()
    return politician.id
