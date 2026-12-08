"""SIC codes of companies held by 13F filers, and the sectors they fall in (UI-4).

Form 3/4/5 headers give a company's SIC code; companies only held by funds get theirs from SEC's
submissions API (``data.sec.gov/submissions/CIK##########.json``), most valuable first, a
bounded number per mapping run. A company SEC gives no code is stored with an empty one, so it
isn't asked about again. Sectors are the SIC major groups (the first two digits).
"""

from __future__ import annotations

import json
import logging

import httpx
from sqlalchemy import text, update
from sqlalchemy.orm import Session

from carney.db.models import Issuer
from carney.ingest.runs import Run
from carney.net.sec import SecHttpError
from carney.sources.sec.context import SecContext

logger = logging.getLogger(__name__)

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
#: Companies looked up per mapping run: submissions documents are large, so about 1 to 2 a
#: second; the most valuable first, the rest on later runs.
MAX_PER_RUN = 500
#: Stored for a company SEC has no SIC code for: asked once, not again.
NONE = ""
UNCLASSIFIED = "Unclassified"

#: SIC major groups (the first two digits), as SEC's SIC manual names them.
MAJOR_GROUPS: dict[str, str] = {
    "01": "Agricultural Production - Crops",
    "02": "Agricultural Production - Livestock",
    "07": "Agricultural Services",
    "08": "Forestry",
    "09": "Fishing, Hunting and Trapping",
    "10": "Metal Mining",
    "12": "Coal Mining",
    "13": "Oil and Gas Extraction",
    "14": "Nonmetallic Minerals Mining",
    "15": "Building Construction",
    "16": "Heavy Construction",
    "17": "Construction Special Trade Contractors",
    "20": "Food and Kindred Products",
    "21": "Tobacco Products",
    "22": "Textile Mill Products",
    "23": "Apparel",
    "24": "Lumber and Wood Products",
    "25": "Furniture and Fixtures",
    "26": "Paper and Allied Products",
    "27": "Printing and Publishing",
    "28": "Chemicals and Pharmaceuticals",
    "29": "Petroleum Refining",
    "30": "Rubber and Plastics Products",
    "31": "Leather Products",
    "32": "Stone, Clay and Glass Products",
    "33": "Primary Metal Industries",
    "34": "Fabricated Metal Products",
    "35": "Industrial Machinery and Computer Equipment",
    "36": "Electronic Equipment and Semiconductors",
    "37": "Transportation Equipment",
    "38": "Instruments and Medical Devices",
    "39": "Miscellaneous Manufacturing",
    "40": "Railroad Transportation",
    "41": "Local and Interurban Passenger Transit",
    "42": "Motor Freight Transportation",
    "43": "Postal Service",
    "44": "Water Transportation",
    "45": "Air Transportation",
    "46": "Pipelines",
    "47": "Transportation Services",
    "48": "Communications",
    "49": "Electric, Gas and Sanitary Services",
    "50": "Wholesale - Durable Goods",
    "51": "Wholesale - Nondurable Goods",
    "52": "Building Materials and Garden Supplies",
    "53": "General Merchandise Stores",
    "54": "Food Stores",
    "55": "Auto Dealers and Gas Stations",
    "56": "Apparel and Accessory Stores",
    "57": "Home Furniture and Equipment Stores",
    "58": "Eating and Drinking Places",
    "59": "Miscellaneous Retail",
    "60": "Depository Institutions",
    "61": "Nondepository Credit Institutions",
    "62": "Security and Commodity Brokers",
    "63": "Insurance Carriers",
    "64": "Insurance Agents and Brokers",
    "65": "Real Estate",
    "67": "Holding and Investment Offices",
    "70": "Hotels and Lodging",
    "72": "Personal Services",
    "73": "Business Services and Software",
    "75": "Auto Repair and Services",
    "76": "Miscellaneous Repair Services",
    "78": "Motion Pictures",
    "79": "Amusement and Recreation Services",
    "80": "Health Services",
    "81": "Legal Services",
    "82": "Educational Services",
    "83": "Social Services",
    "84": "Museums and Zoos",
    "86": "Membership Organizations",
    "87": "Engineering, Accounting and Management Services",
    "88": "Private Households",
    "89": "Miscellaneous Services",
    "91": "Executive, Legislative and General Government",
    "92": "Justice, Public Order and Safety",
    "93": "Public Finance and Taxation",
    "94": "Administration of Human Resources",
    "95": "Environmental Quality and Housing",
    "96": "Administration of Economic Programs",
    "97": "National Security and International Affairs",
    "99": "Nonclassifiable Establishments",
}


def sector(sic: str | None) -> str:
    """The SIC major group a code falls in, or ``Unclassified``."""
    if not sic or len(sic) < 2:
        return UNCLASSIFIED
    return MAJOR_GROUPS.get(sic[:2], UNCLASSIFIED)


def parse_submissions(content: bytes) -> tuple[str, str | None]:
    """(SIC code, description) from a submissions document; the code is empty when SEC has
    none."""
    data = json.loads(content)
    raw = str(data.get("sic") or "").strip() if isinstance(data, dict) else ""
    code = raw.zfill(4) if raw.isdigit() and len(raw) <= 4 else NONE
    description = data.get("sicDescription") if isinstance(data, dict) else None
    return code, (str(description).strip() or None) if code and description else None


#: Companies 13F CUSIPs map to without a SIC code, by the value held in their latest quarter.
_MISSING = text(
    """
    SELECT i.id, i.cik
    FROM issuer AS i
    JOIN (
        SELECT issuer_id, max(last_quarter) AS last_quarter, sum(value) AS value
        FROM cusip_map
        WHERE issuer_id IS NOT NULL
        GROUP BY issuer_id
    ) AS m ON m.issuer_id = i.id
    WHERE i.sic IS NULL
    ORDER BY m.last_quarter DESC, m.value DESC NULLS LAST
    LIMIT :limit
    """
)


def fill_sic(ctx: SecContext, run: Run, *, limit: int = MAX_PER_RUN) -> int:
    """Look up the SIC codes of companies held by 13F filers that have none; returns how many
    were looked up. Stops quietly when SEC can't be reached (the next run continues)."""
    with ctx.sessions() as session:
        missing = session.execute(_MISSING, {"limit": limit}).all()
    done = 0
    for issuer_id, cik in missing:
        try:
            fetched = ctx.client.get(SUBMISSIONS_URL.format(cik=cik))
            code, description = (
                parse_submissions(fetched.content) if fetched is not None else (NONE, None)
            )
        except (SecHttpError, httpx.HTTPError, ValueError) as exc:
            logger.warning("SIC lookup stopped: %s", exc)
            run.note(sic_error=str(exc)[:300])
            break
        with ctx.sessions() as session:
            _store(session, issuer_id, code, description)
            session.commit()
        done += 1
        run.add(sic_looked_up=1, **({"sic_found": 1} if code else {}))
        if done % 50 == 0:
            run.heartbeat()
    return done


def _store(session: Session, issuer_id: int, code: str, description: str | None) -> None:
    session.execute(
        update(Issuer)
        .where(Issuer.id == issuer_id, Issuer.sic.is_(None))
        .values(sic=code, sic_description=description)
    )
