"""An insider's role from the officer title on their filing (free text, as filed)."""

from __future__ import annotations

import re

CEO, CFO = "ceo", "cfo"

_CEO = re.compile(r"\bCEO\b|\bchief\s+executive\b|\bprincipal\s+executive\s+officer\b", re.I)
_CFO = re.compile(r"\bCFO\b|\bchief\s+financial\b|\bprincipal\s+financial\s+officer\b", re.I)
#: Titles that name the role without holding it.
_NOT = re.compile(r"\b(?:former|deputy|assistant|asst\.?|vice\s+chief|to\s+the)\b", re.I)


def chief_roles(title: str | None) -> frozenset[str]:
    """``ceo`` and/or ``cfo`` when the title holds that role ("President & CEO",
    "EVP, Chief Financial Officer", "Interim CFO"), else nothing ("Deputy CFO", "Former CEO",
    "See Remarks")."""
    if not title or _NOT.search(title):
        return frozenset()
    roles = set()
    if _CEO.search(title):
        roles.add(CEO)
    if _CFO.search(title):
        roles.add(CFO)
    return frozenset(roles)
