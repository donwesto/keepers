"""The search field's query language (app/search_query.py)."""

from __future__ import annotations

import pytest

from app.search_query import is_plain, parse


def _shape(text):
    return [[(t.text, t.tag, t.negated) for t in group] for group in parse(text)]


@pytest.mark.parametrize("text, expected", [
    ("Alice", [[("Alice", False, False)]]),
    ("rock and roll", [[("rock and roll", False, False)]]),  # lower-case "and" is a word
    ("#Alice AND #Ben", [[("Alice", True, False), ("Ben", True, False)]]),
    ("#Alice #Ben", [[("Alice", True, False), ("Ben", True, False)]]),
    ("#Alice OR #Ben", [[("Alice", True, False)], [("Ben", True, False)]]),
    ("#Alice NOT #Ben", [[("Alice", True, False), ("Ben", True, True)]]),
    ("#Alice -#Ben", [[("Alice", True, False), ("Ben", True, True)]]),
    ("#A AND #B OR #C", [[("A", True, False), ("B", True, False)], [("C", True, False)]]),
    ("#Sam K. AND #Alice B.", [[("Sam K.", True, False), ("Alice B.", True, False)]]),
    ("Hochzeit UND NICHT #Ben", [[("Hochzeit", False, False), ("Ben", True, True)]]),
    ("beach #Alice", [[("beach", False, False), ("Alice", True, False)]]),
    ("foo#bar", [[("foo#bar", False, False)]]),
    ("AND", []),
    ("#", []),
])
def test_parse(text, expected):
    assert _shape(text) == expected


def test_only_a_single_plain_term_is_searched_the_old_way():
    assert is_plain(parse("Alice")) and is_plain(parse("rock and roll"))
    assert not is_plain(parse("#Alice")) and not is_plain(parse("a OR b"))


def _dates(text):
    return [[(t.text, t.tag, t.negated, t.date) for t in group] for group in parse(text)]


@pytest.mark.parametrize("text, date", [
    ("2026", (2026, None)), ("1950", (1950, None)), ("2100", (2100, None)),
    ("2026-05", (2026, 5)), ("2026/05", (2026, 5)), ("2026-5", (2026, 5)), ("2026-12", (2026, 12)),
    ("October 2026", (2026, 10)), ("oct 2026", (2026, 10)), ("OCT. 2026", (2026, 10)),
    ("Oktober 2026", (2026, 10)), ("Okt 2026", (2026, 10)), ("März 2026", (2026, 3)),
    ("Maerz 2026", (2026, 3)), ("Marz 2026", (2026, 3)), ("Mrz 2026", (2026, 3)),
    ("Mär 2026", (2026, 3)), ("Dez 2026", (2026, 12)), ("Dec 2026", (2026, 12)),
    ("Sept 2026", (2026, 9)), ("Sep 2026", (2026, 9)), ("Mai 2026", (2026, 5)), ("May 2026", (2026, 5)),
    ("Jan 2026", (2026, 1)), ("Januar 2026", (2026, 1)), ("Feb 2026", (2026, 2)),
    ("Apr 2026", (2026, 4)), ("Juni 2026", (2026, 6)), ("Jul 2026", (2026, 7)),
    ("Aug 2026", (2026, 8)), ("Nov 2026", (2026, 11)),
    ("2026 October", (2026, 10)), ("2026 Okt", (2026, 10)), ("2026 März", (2026, 3)),
])
def test_date_terms(text, date):
    assert _dates(text) == [[(text, False, False, date)]]
    assert not is_plain(parse(text))


@pytest.mark.parametrize("text", ["1080", "photo_2026", "2026abc", "12345", "1949", "2101", "2026-13",
                                  "2026-00", "October", "Mai", "März", "Okt", "oktober 26", "rock 2026"])
def test_not_dates_stay_plain_words(text):
    assert _dates(text) == [[(text, False, False, None)]]
    assert is_plain(parse(text))


def test_dates_with_operators_and_tags():
    assert _dates("#Alice AND #Ben AND 2026") == [[("Alice", True, False, None), ("Ben", True, False, None),
                                                  ("2026", False, False, (2026, None))]]
    assert _dates("NOT 2026-05") == [[("2026-05", False, True, (2026, 5))]]
    assert _dates("2026 OR 2027") == [[("2026", False, False, (2026, None))], [("2027", False, False, (2027, None))]]
    assert _dates("#Alice 2026") == [[("Alice", True, False, None), ("2026", False, False, (2026, None))]]
    assert _dates("#Alice October 2026") == [[("Alice", True, False, None), ("October 2026", False, False, (2026, 10))]]
    assert _dates("#Alice 2026 Okt") == [[("Alice", True, False, None), ("2026 Okt", False, False, (2026, 10))]]
    assert _dates("#Alice AND NOT Okt 2026") == [[("Alice", True, False, None), ("Okt 2026", False, True, (2026, 10))]]
    assert _dates("2026 #Alice") == [[("2026", False, False, (2026, None)), ("Alice", True, False, None)]]
    assert _dates("-2026") == [[("2026", False, True, (2026, None))]]


def test_tag_names_with_spaces_or_only_a_date_keep_working():
    assert _dates("#Sam K. AND #Alice") == [[("Sam K.", True, False, None), ("Alice", True, False, None)]]
    assert _dates("#Sam K. 2026") == [[("Sam K.", True, False, None), ("2026", False, False, (2026, None))]]
    assert _dates("#2026") == [[("2026", True, False, None)]]
    assert _dates("#Mai") == [[("Mai", True, False, None)]]
    assert _dates("#Alice Mai") == [[("Alice Mai", True, False, None)]]
    assert _dates("rock and roll") == [[("rock and roll", False, False, None)]]
