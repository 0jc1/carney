"""People's names as Congress reports and congress-legislators spell them.

The House index says "Hon. Richard W. Allen"; congress-legislators says "Rick W. Allen" with the
nickname "Rick". Names are compared word by word after removing accents, punctuation, honorifics
and suffixes.
"""

from __future__ import annotations

import re
import unicodedata

_HONORIFICS = frozenset(
    ["HON", "HONORABLE", "MR", "MRS", "MS", "MISS", "DR", "SEN", "SENATOR", "REP", "REPRESENTATIVE"]
)
_SUFFIXES = frozenset(["JR", "SR", "II", "III", "IV", "V", "ESQ", "MD", "PHD"])
_NON_WORD = re.compile(r"[^A-Z ]+")


def person_words(name: str | None) -> tuple[str, ...]:
    """The words of a person's name, upper case, without accents, punctuation, honorifics or
    suffixes ("Ocasio-Cortez" gives OCASIO, CORTEZ; "O'Rourke" gives OROURKE)."""
    if not name:
        return ()
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    text = ascii_name.upper().replace("'", "").replace("-", " ").replace(".", " ")
    words = _NON_WORD.sub(" ", text).split()
    return tuple(w for w in words if w not in _HONORIFICS and w not in _SUFFIXES)


def person_key(name: str | None) -> str:
    return " ".join(person_words(name))


def last_names_agree(a: str | None, b: str | None) -> bool:
    """Same last name, allowing one of two words (a compound name filed in part:
    "Wasserman Schultz", "Schultz"). Words of one or two letters don't count alone."""
    wa, wb = person_words(a), person_words(b)
    if not wa or not wb:
        return False
    if wa == wb:
        return True
    return any(len(w) >= 3 for w in set(wa) & set(wb))


def first_names_agree(a: str | None, *others: str | None) -> bool:
    """Whether a filed first name ("Richard W.", "Tommy") fits any of a member's first names or
    nickname: the first words match, or one starts with the other's first three letters."""
    wa = person_words(a)
    if not wa:
        return False
    first = wa[0]
    for other in others:
        wb = person_words(other)
        if not wb:
            continue
        theirs = wb[0]
        if first == theirs:
            return True
        short, long = sorted((first, theirs), key=len)
        if len(short) >= 3 and long.startswith(short[:3]):
            return True
        # Initials: "J. Gresham Barrett" files as "J. Gresham".
        if any(w == theirs for w in wa[1:]) or any(w == first for w in wb[1:]):
            return True
    return False
