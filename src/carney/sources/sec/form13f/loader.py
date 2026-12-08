"""Write parsed 13F filings to the database, idempotently (ING-3, 13F-1 to 13F-3).

Filings are keyed by accession number: one already loaded is skipped, except that a per-filing
EDGAR document replaces a data set row (it carries the acceptance time and the conformed
manager name), in place, so the filing id is stable. Rows go in with COPY.

Every write holds an advisory lock on the manager (hashed into ``LOCK_BUCKETS``), taken before
anything is read, so two jobs loading filings of one manager at once (a backfill and the hourly
pass) can't both resolve its amendments from a partial view.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from sqlalchemy import bindparam, case, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from carney.db.models import Filer, Filing, Filing13F
from carney.sources.sec.edgar import filing_index_url
from carney.sources.sec.form13f import amendments
from carney.sources.sec.form13f.model import NOTICE, PARSER_VERSION, Form13F, quarter_end
from carney.sources.sec.ownership.loader import filer_kind

SOURCE = "sec"
#: Higher wins when the same accession arrives through two ingestion paths.
_DATASET_RANK = {"sec-form13f": 1, "edgar": 2}
#: Advisory lock namespace and number of manager buckets.
LOCK_CLASS = 13013
LOCK_BUCKETS = 64
#: Flags owned by ``refresh_checks``.
CHECK_FLAGS = ("count_mismatch", "missing_table", "total_mismatch")

_HOLDING_COLUMNS = (
    "filing_id",
    "row_no",
    "quarter",
    "cusip",
    "cusip_reported",
    "figi",
    "name",
    "title_of_class",
    "value",
    "amount",
    "amount_type",
    "put_call",
    "discretion",
    "other_managers",
    "voting_sole",
    "voting_shared",
    "voting_none",
    "flags",
)
_COPY_HOLDINGS = f"COPY holding_13f ({', '.join(_HOLDING_COLUMNS)}) FROM STDIN"


@dataclass
class LoadResult:
    inserted: int = 0
    replaced: int = 0
    skipped: int = 0
    rows: int = 0
    #: Continuation parts of filings loaded earlier in the same pass (rows appended).
    continued: int = 0
    #: Continuation parts whose filing was not loaded in this pass (rows dropped).
    continuation_skipped: int = 0
    groups_resolved: int = 0
    filing_ids: dict[str, int] = field(default_factory=dict)

    def merge(self, other: LoadResult) -> None:
        for name in (
            "inserted",
            "replaced",
            "skipped",
            "rows",
            "continued",
            "continuation_skipped",
            "groups_resolved",
        ):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.filing_ids.update(other.filing_ids)


def lock_managers(session: Session, ciks: Iterable[str]) -> None:
    """Hold, until commit, the advisory locks of these managers' buckets (in a fixed order)."""
    for bucket in sorted({int(cik) % LOCK_BUCKETS for cik in ciks}):
        session.execute(
            text("SELECT pg_advisory_xact_lock(:cls, :bucket)"),
            {"cls": LOCK_CLASS, "bucket": bucket},
        )


def _upsert_managers(session: Session, filings: Sequence[Form13F]) -> dict[str, int]:
    """Make sure every manager is a filer; returns their ids. Only EDGAR's conformed names
    (from submission headers) update an existing filer's name."""
    latest: dict[str, dict[str, Any]] = {}
    conformed: dict[str, dict[str, Any]] = {}
    for f in filings:
        target = conformed if f.name_is_conformed else latest
        current = target.get(f.manager_cik)
        if current is None or f.filed_date >= current["name_as_of"]:
            target[f.manager_cik] = {
                "cik": f.manager_cik,
                "name": f.manager_name,
                "name_as_of": f.filed_date,
                "kind": filer_kind(f.manager_name),
            }
    if latest:
        stmt = insert(Filer).values([latest[cik] for cik in sorted(latest)])
        session.execute(stmt.on_conflict_do_nothing(index_elements=[Filer.cik]))
    if conformed:
        stmt = insert(Filer).values([conformed[cik] for cik in sorted(conformed)])
        newer = stmt.excluded.name_as_of >= Filer.name_as_of
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=[Filer.cik],
                set_={
                    "name": case((newer, stmt.excluded.name), else_=Filer.name),
                    "kind": case((newer, stmt.excluded.kind), else_=Filer.kind),
                    "name_as_of": func.greatest(stmt.excluded.name_as_of, Filer.name_as_of),
                    "updated_at": func.now(),
                },
            )
        )
    ciks = sorted({f.manager_cik for f in filings})
    return dict(session.execute(select(Filer.cik, Filer.id).where(Filer.cik.in_(ciks))).all())


def _filing_values(f: Form13F, raw_document_id: int | None) -> dict[str, Any]:
    return {
        "source": SOURCE,
        "accession": f.accession,
        "form_type": f.form_type,
        "issuer_id": None,
        "period_of_report": f.period_of_report,
        "filed_date": f.filed_date,
        "accepted_at": f.accepted_at,
        # EDGAR dates a filing by when it was disseminated: its public date (ING-6).
        "public_date": f.filed_date,
        "date_of_orig_sub": None,
        "dataset": f.dataset,
        "raw_document_id": raw_document_id,
        "url": filing_index_url(f.manager_cik, f.accession),
        "parser_version": PARSER_VERSION,
        "extra": {},
    }


def _filing_13f_values(f: Form13F, filing_id: int, manager_id: int) -> dict[str, Any]:
    original = not f.is_amendment and f.report_type != NOTICE
    return {
        "filing_id": filing_id,
        "manager_id": manager_id,
        "quarter": f.quarter,
        "report_type": f.report_type,
        "is_amendment": f.is_amendment,
        "amendment_no": f.amendment_no,
        "amendment_type": f.amendment_type,
        # A lone original applies as is; groups with amendments are resolved below.
        "effective_type": amendments.ORIGINAL if original else None,
        "effective_from": f.filed_date if original else None,
        "entry_total": f.entry_total,
        "value_total": f.value_total,
        "confidential_omitted": f.confidential_omitted,
        "other_included_count": f.other_included_count,
        "included_managers": f.included_managers,
        "other_managers": f.other_managers,
        "file_number": f.file_number,
        "crd_number": f.crd_number,
        "sec_file_number": f.sec_file_number,
        "value_unit": f.value_unit,
    }


def _copy_holdings(session: Session, parts: Sequence[tuple[int, Form13F]]) -> int:
    rows = 0
    dbapi = session.connection().connection.driver_connection
    with dbapi.cursor() as cur, cur.copy(_COPY_HOLDINGS) as copy:
        for filing_id, f in parts:
            quarter = f.quarter
            for h in f.holdings:
                copy.write_row((filing_id, h.row_no, quarter, *h[1:]))
            rows += len(f.holdings)
    return rows


def load_filings(
    session: Session,
    filings: Iterable[Form13F],
    *,
    raw_document_ids: dict[str, int] | None = None,
    replace: bool = False,
    known: dict[str, int] | None = None,
) -> LoadResult:
    """Insert (or upgrade) a batch of filings with their rows. Does not commit.

    ``known`` maps accessions loaded earlier in the same pass to their filing ids: continuation
    parts of those filings get their rows appended (it is updated with this batch's filings).
    With ``replace``, filings loaded from an equally good source are replaced too (a parser
    upgrade); a data set row still never replaces XML.
    """
    raw_document_ids = raw_document_ids or {}
    known = known if known is not None else {}
    batch: dict[str, Form13F] = {}
    continuations: list[Form13F] = []
    for f in filings:
        if f.continuation:
            continuations.append(f)
        else:
            batch[f.accession] = f
    result = LoadResult()
    if not batch and not continuations:
        return result
    lock_managers(session, [f.manager_cik for f in (*batch.values(), *continuations)])

    existing = {
        acc: (id_, dataset)
        for acc, id_, dataset in session.execute(
            select(Filing.accession, Filing.id, Filing.dataset).where(
                Filing.source == SOURCE, Filing.accession.in_(list(batch))
            )
        )
    }
    to_insert: list[Form13F] = []
    to_replace: list[tuple[int, Form13F]] = []
    for acc, f in batch.items():
        if acc not in existing:
            to_insert.append(f)
            continue
        existing_id, existing_dataset = existing[acc]
        result.filing_ids[acc] = existing_id
        new_rank = _DATASET_RANK.get(f.dataset, 0)
        old_rank = _DATASET_RANK.get(existing_dataset, 0)
        if new_rank > old_rank or (replace and new_rank == old_rank):
            to_replace.append((existing_id, f))
        else:
            result.skipped += 1

    work = to_insert + [f for _, f in to_replace]
    manager_ids = _upsert_managers(session, work) if work else {}
    filing_ids: dict[str, int] = {}
    if to_insert:
        stmt = (
            insert(Filing)
            .on_conflict_do_nothing(index_elements=[Filing.source, Filing.accession])
            .returning(Filing.accession, Filing.id)
        )
        values = [_filing_values(f, raw_document_ids.get(f.accession)) for f in to_insert]
        for acc, id_ in session.execute(stmt, values):
            filing_ids[acc] = id_
        result.inserted += len(filing_ids)
        result.skipped += len(to_insert) - len(filing_ids)
    if to_replace:
        replaced_ids = [id_ for id_, _ in to_replace]
        session.execute(Filing13F.__table__.delete().where(Filing13F.filing_id.in_(replaced_ids)))
        for existing_id, f in to_replace:
            session.execute(
                update(Filing)
                .where(Filing.id == existing_id)
                .values(
                    **_filing_values(f, raw_document_ids.get(f.accession)), updated_at=func.now()
                )
            )
            filing_ids[f.accession] = existing_id
        result.replaced += len(to_replace)
    loaded = [f for f in work if f.accession in filing_ids]
    if loaded:
        session.execute(
            insert(Filing13F),
            [
                _filing_13f_values(f, filing_ids[f.accession], manager_ids[f.manager_cik])
                for f in loaded
            ],
        )
    result.filing_ids.update(filing_ids)
    known.update(filing_ids)

    parts = [(filing_ids[f.accession], f) for f in loaded]
    for f in continuations:
        filing_id = known.get(f.accession)
        if filing_id is None:
            result.continuation_skipped += 1
        else:
            parts.append((filing_id, f))
            result.continued += 1
    result.rows += _copy_holdings(session, parts)
    touched = sorted({filing_id for filing_id, _ in parts})
    refresh_checks(session, touched)
    groups = sorted({(manager_ids.get(f.manager_cik), f.quarter) for f in loaded})
    if continuations:
        groups = sorted(set(groups) | set(_groups_of(session, touched)))
    result.groups_resolved += resolve_groups(session, [g for g in groups if g[0] is not None])
    mark_dirty(session, {q for _, q in groups})
    return result


def _groups_of(session: Session, filing_ids: Sequence[int]) -> list[tuple[int, date]]:
    return [
        (m, q)
        for m, q in session.execute(
            select(Filing13F.manager_id, Filing13F.quarter).where(
                Filing13F.filing_id.in_(filing_ids)
            )
        )
    ]


_REFRESH_CHECKS = text(
    """
    WITH stats AS (
        SELECT f.filing_id, count(h.row_no) AS n, coalesce(sum(h.value), 0) AS v
        FROM filing_13f AS f
        LEFT JOIN holding_13f AS h ON h.filing_id = f.filing_id
        WHERE f.filing_id = ANY(:ids)
        GROUP BY f.filing_id
    )
    UPDATE filing_13f AS f
    SET row_count = s.n,
        value_sum = s.v,
        flags = ARRAY(
            SELECT x FROM unnest(f.flags) AS x WHERE x <> ALL(CAST(:owned AS varchar[]))
            UNION
            SELECT 'total_mismatch'
            WHERE f.value_total IS NOT NULL AND s.n > 0
              AND abs(f.value_total - s.v) > greatest(s.n, 0.005 * greatest(s.v, f.value_total))
            UNION
            SELECT 'count_mismatch'
            WHERE f.entry_total > 0 AND s.n > 0 AND f.entry_total <> s.n
            UNION
            SELECT 'missing_table'
            WHERE f.report_type <> 'notice' AND s.n = 0 AND f.entry_total > 0
            ORDER BY 1
        )
    FROM stats AS s
    WHERE f.filing_id = s.filing_id
    """
)


def refresh_checks(session: Session, filing_ids: Sequence[int]) -> None:
    """Recount rows and values, and compare them with the summary page (13F-2, NF-R3).

    Totals are compared allowing for rounding: one unit per row or 0.5%. A summary entry total
    of 0 with rows present is common filing-agent output and is not flagged.
    """
    if filing_ids:
        session.execute(_REFRESH_CHECKS, {"ids": list(filing_ids), "owned": list(CHECK_FLAGS)})


_NEEDS_RESOLVING = text(
    """
    SELECT f.manager_id, f.quarter
    FROM filing_13f AS f
    JOIN unnest(CAST(:managers AS bigint[]), CAST(:quarters AS date[])) AS g(manager_id, quarter)
      ON g.manager_id = f.manager_id AND g.quarter = f.quarter
    WHERE f.report_type <> 'notice'
    GROUP BY f.manager_id, f.quarter
    HAVING count(*) > 1 OR bool_or(f.is_amendment)
    ORDER BY 1, 2
    """
)

_GROUP_MEMBERS = text(
    """
    SELECT f.filing_id, fl.accession, f.is_amendment, fl.filed_date, f.amendment_no,
           f.amendment_type, f.row_count
    FROM filing_13f AS f
    JOIN filing AS fl ON fl.id = f.filing_id
    WHERE f.manager_id = :manager_id AND f.quarter = :quarter AND f.report_type <> 'notice'
    """
)

_GROUP_KEYS = text(
    """
    SELECT DISTINCT filing_id, cusip, amount, put_call
    FROM holding_13f
    WHERE filing_id = ANY(:ids)
    """
)

_APPLY_13F = text(
    """
    UPDATE filing_13f
    SET effective_type = :effective_type,
        effective_from = :effective_from,
        effective_to = :effective_to,
        flags = ARRAY(
            SELECT x FROM unnest(flags) AS x WHERE x <> ALL(CAST(:owned AS varchar[]))
            UNION SELECT unnest(CAST(:flags AS varchar[]))
            ORDER BY 1
        )
    WHERE filing_id = :filing_id
    """
)

_APPLY_FILING = text(
    """
    UPDATE filing
    SET amends_filing_id = :amends_filing_id, superseded_by_id = :superseded_by_id
    WHERE id = :filing_id
      AND (amends_filing_id IS DISTINCT FROM :amends_filing_id
           OR superseded_by_id IS DISTINCT FROM :superseded_by_id)
    """
).bindparams(
    bindparam("amends_filing_id", type_=Filing.amends_filing_id.type),
    bindparam("superseded_by_id", type_=Filing.superseded_by_id.type),
)


def resolve_groups(session: Session, groups: Sequence[tuple[int, date]]) -> int:
    """Re-resolve the amendments of these (manager id, quarter) groups where there is anything
    to resolve; returns how many were. The managers must be locked (``lock_managers``)."""
    if not groups:
        return 0
    todo = session.execute(
        _NEEDS_RESOLVING,
        {"managers": [m for m, _ in groups], "quarters": [q for _, q in groups]},
    ).all()
    for manager_id, quarter in todo:
        resolve_group(session, manager_id, quarter)
    return len(todo)


def resolve_group(session: Session, manager_id: int, quarter: date) -> None:
    rows = session.execute(_GROUP_MEMBERS, {"manager_id": manager_id, "quarter": quarter}).all()
    members = [
        amendments.Member(
            filing_id=r.filing_id,
            accession=r.accession,
            is_amendment=r.is_amendment,
            filed_date=r.filed_date,
            amendment_no=r.amendment_no,
            amendment_type=r.amendment_type,
            row_count=r.row_count,
        )
        for r in rows
    ]
    if amendments.needs_keys(members):
        keys: dict[int, set[amendments.Key]] = {m.filing_id: set() for m in members}
        for filing_id, cusip, amount, put_call in session.execute(_GROUP_KEYS, {"ids": list(keys)}):
            keys[filing_id].add((cusip, amount, put_call))
        members = [replace(m, keys=frozenset(keys[m.filing_id])) for m in members]
    outcomes = amendments.resolve(members)
    owned = sorted(amendments.FLAGS)
    session.execute(
        _APPLY_13F,
        [
            {
                "filing_id": filing_id,
                "effective_type": o.effective_type,
                "effective_from": o.effective_from,
                "effective_to": o.effective_to,
                "flags": sorted(o.flags),
                "owned": owned,
            }
            for filing_id, o in outcomes.items()
        ],
    )
    session.execute(
        _APPLY_FILING,
        [
            {
                "filing_id": filing_id,
                "amends_filing_id": o.amends_filing_id,
                "superseded_by_id": o.superseded_by_id,
            }
            for filing_id, o in outcomes.items()
        ],
    )


def next_quarter(quarter: date) -> date:
    return quarter_end(date.fromordinal(quarter.toordinal() + 1))


_MARK_DIRTY = text(
    """
    INSERT INTO quarter_13f (quarter, dirty_at, loaded_at)
    SELECT q, now(), CASE WHEN q = ANY(CAST(:loaded AS date[])) THEN now() END
    FROM unnest(CAST(:quarters AS date[])) AS q ORDER BY q
    ON CONFLICT (quarter) DO UPDATE
        SET dirty_at = now(), loaded_at = coalesce(excluded.loaded_at, quarter_13f.loaded_at)
    """
)


def mark_dirty(session: Session, quarters: Iterable[date], *, loaded: bool = True) -> None:
    """Derived tables for these quarters, and the quarters after them (whose changes compare
    with them), need rebuilding (NF-R2). ``loaded``: the quarters' filings changed (not just
    their mappings). Run last in a transaction: it locks the rows."""
    own = sorted(set(quarters))
    affected = sorted({q for quarter in own for q in (quarter, next_quarter(quarter))})
    if affected:
        session.execute(_MARK_DIRTY, {"quarters": affected, "loaded": own if loaded else []})
