import random
from datetime import date

from conftest import KEY, SNAPSHOTS, regulation, rule

from regulation_rewind.history import compare
from regulation_rewind.parse import (
    Passage,
    clean,
    extend,
    history,
    pack,
    sections,
    split_long,
    top_level,
)


def snapshots():
    return [(date.fromisoformat(d), xml) for d, xml in SNAPSHOTS.items()]


def by_number(kind, number):
    return next(h for h in history(KEY, snapshots()) if h.section.key == (kind, number))


def test_unchanged_text_is_kept_once_with_a_longer_period():
    fees = by_number("rule", "1099.5")
    periods = {p.text[:9]: spans for p, spans in fees.passages.items() if p.paragraph == "a"}
    assert periods == {"(a) Scope": [(date(2017, 1, 1), None)]}
    assert len(fees.versions) == 3  # the 2024 snapshot changed only the commentary


def test_text_that_returns_has_two_periods():
    fees = by_number("rule", "1099.5")
    spans = {p.text[-32:]: s for p, s in fees.passages.items() if p.paragraph == "b"}
    old = next(s for text, s in spans.items() if "$25" in text)
    assert old == [(date(2017, 1, 1), date(2020, 1, 1)), (date(2022, 1, 1), None)]


def test_withdrawn_rule_ends():
    calls = by_number("rule", "1099.7")
    assert [span for span, _ in calls.versions] == [(date(2020, 1, 1), date(2022, 1, 1))]


def test_commentary_is_filed_under_the_rule_it_explains():
    note = by_number("commentary", "1099.5")
    assert {p.paragraph for p in note.passages} == {"b"}
    assert all(p.text.startswith("5(b) Limit\n") for p in note.passages)


def test_a_shared_title_is_shown_once():
    words = " ".join(["word"] * 150)
    note = f"<HD2>Section 1099.5 Fees</HD2><HD3>5(b) Limit</HD3><P>1. {words}</P><P>2. {words}</P>"
    (only,) = sections(KEY, regulation(comments=note))
    assert [p.text.split("\n")[0] for p in only.passages] == ["5(b) Limit", "5(b) Limit"]
    assert only.text.count("5(b) Limit") == 1


def test_new_typesetting_is_not_an_amendment():
    old = regulation(rule("1099.1", "A - B.", '(a) The "rate" - see (b) - applies.'))
    new = regulation(rule("1099.1", "A—B.", "(a) The “rate”\u00a0— see (b)—applies."))
    found = history(KEY, [(date(2020, 1, 1), old), (date(2023, 1, 1), new)])
    assert len(found[0].versions) == 1
    assert clean("first- and second-lien") == "first- and second-lien"


def test_letter_i_and_roman_numeral_i():
    first = [f"({letter}) x" for letter in "abcdefg"]
    roman = ["(h) x", "(1) x", "(i) x", "(ii) x", "(2) x", "(i) New subject", "(j) x"]
    assert top_level(first + roman)[7:] == ["h", "h", "h", "h", "h", "i", "j"]
    assert top_level(["(a) x", "(1) x", "(i) x", "(ii) x", "(b) x"]) == ["a", "a", "a", "a", "b"]


def test_splitting_loses_no_words():
    rng = random.Random(3)
    for _ in range(200):
        words = [f"w{i}" + rng.choice(["", "", "", ".", ";"]) for i in range(rng.randrange(1, 900))]
        pieces = split_long(" ".join(words))
        assert " ".join(pieces).split() == words
        assert all(len(p.split()) <= 180 for p in pieces)


def test_passages_never_mix_paragraphs():
    found = pack(["(a) one", "(b) two", "(1) three"], ["a", "b", "b"])
    assert found == [Passage("a", "(a) one"), Passage("b", "(b) two\n(1) three")]


def test_periods_join_only_when_they_touch():
    a, b, c, d = (date(y, 1, 1) for y in (2017, 2018, 2019, 2020))
    spans = [(a, b)]
    extend(spans, (b, c))
    assert spans == [(a, c)]
    extend(spans, (d, None))
    assert spans == [(a, c), (d, None)]


def test_reserved_sections_are_skipped_and_tables_are_read():
    row = "<TR><TD>{}</TD><TD>{}</TD></TR>"
    table = f"<TABLE>{row.format('Year', 'Limit')}{row.format('2020', '$30')}</TABLE></DIV8>"
    limits = rule("1099.3", "Limits.").replace("</DIV8>", table)
    xml = regulation(rule("1099.2", "[Reserved]"), limits)
    (only,) = sections(KEY, xml)
    assert only.text == "Year | Limit\n2020 | $30"


def test_comparison_rebuilds_both_texts():
    """Nothing may be lost or invented when showing what changed."""
    rng = random.Random(5)
    for _ in range(300):
        old = [" ".join(rng.choices("abcdefg", k=rng.randrange(1, 9))) for _ in range(5)]
        new = [p if rng.random() < 0.5 else p + " z" for p in old if rng.random() < 0.8]
        rng.random() < 0.3 and rng.shuffle(new)
        result = compare("\n".join(old), "\n".join(new))
        for unwanted, wanted in (("added", old), ("removed", new)):
            rebuilt = ["".join(t for op, t in parts if op != unwanted) for parts in result]
            assert [r.strip() for r in rebuilt if r.strip()] == wanted
