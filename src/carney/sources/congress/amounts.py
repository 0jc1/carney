"""Congress amounts are ranges (CG-3): "$1,001 - $15,000", "Over $50,000,000",
"Spouse/DC Over $1,000,000". They are kept as bounds, never as one invented number."""

from __future__ import annotations

import re
from dataclasses import dataclass

_DOLLARS = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)")


class AmountError(ValueError):
    pass


@dataclass(frozen=True)
class Amount:
    low: int
    #: None for open-ended ranges ("Over $50,000,000").
    high: int | None
    text: str


def parse_amount(text: str) -> Amount:
    """Bounds of a disclosed range. "Over $X" is X + 1 and up; a single figure is exact."""
    clean = " ".join(text.split())
    figures = [int(float(m.replace(",", ""))) for m in _DOLLARS.findall(clean)]
    if not figures:
        raise AmountError(f"no amount in {text!r}")
    if re.search(r"(?i)\bover\b", clean):
        if len(figures) != 1:
            raise AmountError(f"unexpected amount {text!r}")
        return Amount(figures[0] + 1, None, clean)
    if len(figures) == 1:
        return Amount(figures[0], figures[0], clean)
    if len(figures) == 2 and figures[0] <= figures[1]:
        return Amount(figures[0], figures[1], clean)
    raise AmountError(f"unexpected amount {text!r}")
