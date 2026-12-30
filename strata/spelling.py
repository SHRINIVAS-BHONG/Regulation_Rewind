"""Correct misspelled words in a question: "morgage servicng" -> "mortgage servicing".

A word is only corrected when it is unknown: not in the regulations, not an ordinary English
word, and not in the company's own policies. So "pizza" stays "pizza".
"""

from __future__ import annotations

import re

import psycopg

from . import embed

WORD = re.compile(r"[A-Za-z]{4,40}")


def distance(a: str, b: str) -> int:
    """Letters to add, drop, change or swap with a neighbour to turn one word into the other."""
    before, last = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            best = min(last[j] + 1, row[-1] + 1, last[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                best = min(best, before[j - 2] + 1)
            row.append(best)
        before, last = last, row
    return last[-1]


def known(conn: psycopg.Connection, word: str) -> bool:
    if embed.is_word(word):
        return True
    row = conn.execute(
        """SELECT EXISTS (SELECT 1 FROM words WHERE word = %(w)s AND uses > 1)
               OR EXISTS (SELECT 1 FROM postings o JOIN passages p ON p.id = o.passage_id
                          WHERE p.org_id IS NOT NULL
                            AND o.term = ANY(tsvector_to_array(to_tsvector('english', %(w)s))))
               AS known""",
        {"w": word},
    ).fetchone()
    return row["known"]


def best_match(conn: psycopg.Connection, word: str) -> str | None:
    allowed = 1 if len(word) < 6 else 2
    rows = conn.execute(
        """SELECT word, uses FROM words WHERE uses > 1
           AND length(word) BETWEEN length(%(w)s) - 2 AND length(%(w)s) + 2
           AND levenshtein_less_equal(word, %(w)s, 2) <= 2""",
        {"w": word},
    )
    # Fewest changes first. People rarely get the first letter wrong. Then the commoner word.
    options = sorted(
        (d, r["word"][0] != word[0], -r["uses"], r["word"])
        for r in rows
        if (d := distance(word, r["word"])) <= allowed
    )
    return options[0][3] if options else None


def correct(conn: psycopg.Connection, question: str) -> str:
    """The question with unknown words replaced, or unchanged."""

    def fix(match: re.Match) -> str:
        word = match[0].lower()
        if known(conn, word) or not (better := best_match(conn, word)):
            return match[0]
        if match[0].isupper():
            return better.upper()
        return better.capitalize() if match[0][0].isupper() else better

    return WORD.sub(fix, question)
