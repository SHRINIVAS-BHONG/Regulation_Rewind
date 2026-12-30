import math
from collections import Counter
from datetime import date, timedelta

import numpy as np
import psycopg
import pytest
from conftest import NOTICES, REGULATIONS

from strata import embed
from strata.db import owner
from strata.evaluate import hide_citation, interval
from strata.ingest import WrongModel, check_model, load_regulations
from strata.search import Hit, merge, other_times, search

FEE = "How much may a late fee be for a missed payment?"


@pytest.mark.parametrize(
    ("day", "limit"),
    [("2017-01-01", "$25"), ("2019-12-31", "$25"), ("2020-01-01", "$30"), ("2021-12-31", "$30"),
     ("2022-01-01", "$25"), ("2026-06-01", "$25")],
)  # fmt: skip
def test_the_answer_depends_on_the_date(conn, day, limit):
    hits = search(conn, FEE, date.fromisoformat(day), kinds=["rule"])
    assert hits[0].number == "1099.5" and limit in hits[0].text


def test_nothing_outside_the_date_is_ever_returned(conn):
    questions = [FEE, "debt collector telephone hours", "privacy notice", "payment days late"]
    for i in range(0, 3500, 125):
        on = date(2017, 1, 1) + timedelta(i)
        for q in questions:
            assert all(h.on(on) for h in search(conn, q, on, limit=20)), (on, q)


def test_the_last_day_is_not_in_force():
    a, b, c = date(2020, 1, 1), date(2021, 1, 1), date(2022, 1, 1)
    hit = Hit(1, "rule", "", "", "", "", "", in_force=[(a, b), (c, None)], score=0)
    one = timedelta(1)
    days = [a - one, a, b - one, b, c - one, c, c + one]
    assert [hit.on(d) for d in days] == [False, True, True, False, False, True, True]


def test_before_the_records_begin_nothing_is_found(conn):
    assert search(conn, FEE, date(2016, 12, 31)) == []


def test_a_rule_from_another_time_is_pointed_out(conn):
    q = "When may a debt collector telephone a consumer?"
    for day in (date(2018, 1, 1), date(2023, 1, 1)):
        other = other_times(conn, q, day, search(conn, q, day))
        assert other.number == "1099.7"
    assert other_times(conn, q, date(2021, 1, 1), []) is None


def test_word_scores_match_a_separate_bm25(conn):
    """The stored weights against the textbook formula, written out again in Python."""
    rows = conn.execute(
        """SELECT p.id, w.lexeme, cardinality(w.positions) AS n
           FROM passages p JOIN sections s ON s.id = section_id,
                unnest(to_tsvector('english', s.heading || ' ' || p.text)) w"""
    ).fetchall()
    documents: dict[int, Counter] = {}
    for r in rows:
        documents.setdefault(r["id"], Counter())[r["lexeme"]] = r["n"]
    average = sum(sum(d.values()) for d in documents.values()) / len(documents)
    in_documents = Counter(term for d in documents.values() for term in d)
    stored = conn.execute(
        "SELECT o.* FROM postings o JOIN passages p ON p.id = passage_id"  # public ones only
    ).fetchall()
    assert len(stored) == sum(map(len, documents.values()))
    for r in stored:
        d, n = documents[r["passage_id"]], in_documents[r["term"]]
        idf = math.log(1 + (len(documents) - n + 0.5) / (n + 0.5))
        tf = d[r["term"]]
        weight = idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * sum(d.values()) / average))
        assert r["weight"] == pytest.approx(weight, rel=1e-4)


def test_meaning_finds_what_words_miss(conn):
    q = "How early in the morning can they ring me about money I owe?"
    hits = search(conn, q, date(2021, 1, 1), methods=("meaning",))
    assert hits[0].number == "1099.7"


def test_merging_by_position():
    scores = merge({"a": [1, 2, 3], "b": [3, 1]}, k=60)
    assert list(scores) == [1, 3, 2]
    assert scores[1] == pytest.approx(1 / 61 + 1 / 62)


@pytest.mark.parametrize(
    "q", ["' OR 1=1 --", "%", "\\", "the of and", "§ 1099.5(b)", "日本語", ":*&|!"]
)
def test_odd_questions_do_not_break_search(conn, q):
    search(conn, q, date(2021, 1, 1))


def test_a_different_model_is_refused(address, monkeypatch):
    monkeypatch.setattr(embed, "MODEL", "another/model")
    with owner(address) as conn, pytest.raises(WrongModel):
        check_model(conn)


def test_an_unknown_model_stops_the_program(monkeypatch):
    """The first design fell back to made-up vectors here and carried on."""
    embed._model.cache_clear()
    monkeypatch.setattr(embed, "MODEL", "does/not-exist")
    with pytest.raises(ValueError):
        embed.query("anything")
    embed._model.cache_clear()


def test_loading_again_changes_nothing_and_embeds_nothing(address, folder):
    with owner(address) as conn:
        content = "SELECT text, in_force::text FROM passages WHERE org_id IS NULL ORDER BY 1, 2"
        before = conn.execute(content).fetchall()
        result = load_regulations(conn, folder, REGULATIONS, NOTICES)
        assert result["newly_embedded"] == 0
        assert conn.execute(content).fetchall() == before


def test_the_database_refuses_overlapping_versions(address):
    with owner(address) as conn, pytest.raises(psycopg.errors.ExclusionViolation):
        conn.execute(
            """INSERT INTO versions (section_id, in_force, text)
               SELECT section_id, '[2018-01-01,2019-01-01)', 'x' FROM versions
               WHERE org_id IS NULL AND in_force @> date '2018-06-01' LIMIT 1"""
        )


def test_citations_are_fully_hidden():
    for sentence, expected in {
        "A servicer must comply with § 1024.36(b)(1) and (c) when asked.":
            "A servicer must comply with when asked.",
        "(ii) See 12 CFR 1026.19(e)(1)(iii) for timing.": "See for timing.",
        "Under §§ 1005.10(b) and (c), and comment 10(b)-5, consent lasts.":
            "Under, and consent lasts.",
    }.items():  # fmt: skip
        assert hide_citation(sentence) == expected


def test_interval_contains_the_mean():
    values = np.random.default_rng(0).random(400)
    low, high = interval(values, [str(i // 4) for i in range(400)])
    assert low < values.mean() < high
