"""The search field's little query language.

    Alice                    words, as before (an exact person's name: that person)
    #Alice                   the person named Alice -- or a keyword (#Strand, #beach)
    #Alice AND #Ben        both in the photo; "#Alice #Ben" means the same
    #Alice OR #Ben         either of them
    #Alice NOT #Ben        Alice without Ben (also "AND NOT", or "-#Ben")

AND binds tighter than OR: "#A AND #B OR #C" is (A and B) or C. The operators are
written in capitals (also UND / ODER / NICHT), so "rock and roll" stays plain words.
A tag runs to the next operator or tag, so names with spaces work: "#Sam K. AND #Alice".

Dates: a term that is only a date expression is a date condition (on the capture date only:
photos without one have no date and never match), not a text match:

    2026                    a year (1950-2100)
    2026-05, 2026/5         a month of a year
    October 2026, 2026 Okt  a month name (English or German, full or abbreviated, any
                            case, "März" or "Maerz") together with a year, either order

A month name without a year, and numbers like 1080, photo_2026 or 2026abc, stay ordinary
words. After a #tag, a date expression at the end of the tag's text becomes its own date
term: "#Alice 2026" is Alice AND 2026, "#Alice October 2026" Alice AND October 2026; a name
that is only a date ("#2026") stays a name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

_OPERATORS = {"AND": "AND", "UND": "AND", "&": "AND", "OR": "OR", "ODER": "OR", "|": "OR",
              "NOT": "NOT", "NICHT": "NOT"}
_SPLIT = re.compile(r"(?<!\S)(AND|UND|OR|ODER|NOT|NICHT|&|\|)(?!\S)")


@dataclass(frozen=True)
class Term:
    text: str
    tag: bool = False  # written as #text
    negated: bool = False
    date: tuple[int, int | None] | None = None  # (year, month or None) for a date term


Query = list[list[Term]]  # OR of AND groups


def parse(text: str) -> Query:
    """[[Term, ...], ...]: any group matching, each of its terms matching."""
    groups: Query = [[]]
    negate = False
    for i, part in enumerate(_SPLIT.split(text or "")):
        word = part.strip()
        if not word:
            continue
        op = _OPERATORS[word] if i % 2 else None  # the split keeps the operators at odd places
        if op == "OR":
            if groups[-1]:
                groups.append([])
            negate = False
        elif op == "NOT":
            negate = True
        elif op == "AND":
            pass
        else:
            for term in _terms(word):
                groups[-1].append(replace(term, negated=term.negated or negate))
            negate = False
    return [g for g in groups if g]


_YEAR = re.compile(r"(19[5-9]\d|20\d\d|2100)")
_YEAR_MONTH = re.compile(r"(19[5-9]\d|20\d\d|2100)[-/](\d{1,2})")
_MONTHS = {}
for _n, _names in enumerate([
    "jan january januar", "feb february februar", "mar march maer maerz marz mrz", "apr april",
    "may mai", "jun june juni", "jul july juli", "aug august", "sep sept september",
    "oct october okt oktober", "nov november", "dec december dez dezember"], 1):
    _MONTHS.update({name: _n for name in _names.split()})


def _month_name(word: str) -> int | None:
    word = word.casefold().rstrip(".").replace("ä", "ae").replace("ü", "ue")
    return _MONTHS.get(word)


def date_of(text: str) -> tuple[int, int | None] | None:
    """(year, month or None) when the whole text is a date expression, else None."""
    words = text.split()
    if len(words) == 1:
        if _YEAR.fullmatch(words[0]):
            return int(words[0]), None
        m = _YEAR_MONTH.fullmatch(words[0])
        if m and 1 <= int(m.group(2)) <= 12:
            return int(m.group(1)), int(m.group(2))
    elif len(words) == 2:
        for name, year in (words, words[::-1]):
            if _YEAR.fullmatch(year) and _month_name(name):
                return int(year), _month_name(name)
    return None


def _word_term(text: str, negated: bool = False) -> Term:
    return Term(text, negated=negated, date=date_of(text))


def _terms(chunk: str) -> list[Term]:
    """A chunk between operators: plain words, or one or more #tags (each to the next #)."""
    if "#" not in chunk:
        negated = chunk.startswith("-") and len(chunk) > 1 and not chunk[1].isspace()
        return [_word_term(chunk[1:].strip() if negated else chunk, negated)]
    terms = []
    before, *tags = re.split(r"(?:^|(?<=\s))(-?)#", chunk)
    if before.strip():
        terms.append(_word_term(before.strip()))
    for minus, name in zip(tags[::2], tags[1::2]):
        words = name.split()
        date_words = 0
        for n in (2, 1):  # a date expression at the end of the tag's text
            if len(words) > n and date_of(" ".join(words[-n:])):
                date_words = n
                break
        if words[: len(words) - date_words]:
            terms.append(Term(" ".join(words[: len(words) - date_words]), tag=True, negated=minus == "-"))
        if date_words:
            terms.append(Term(" ".join(words[-date_words:]), date=date_of(" ".join(words[-date_words:]))))
    return terms


def is_plain(query: Query) -> bool:
    """One term of plain words: searched the way it always was."""
    return len(query) == 1 and len(query[0]) == 1 and not query[0][0].tag and not query[0][0].negated and query[0][0].date is None
