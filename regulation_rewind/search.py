"""Search the text that was in force on a given day.

Two searches run and their rankings are merged: one by meaning (vectors) and one by words
(BM25). The date is part of both queries. Filtering afterwards instead would let old
versions fill the shortlist and push the right answer out.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import psycopg

from . import embed, private

DEPTH = 50  # candidates taken from each search
RRF_K = 60  # from the original paper; larger values trust top ranks less

IN_FORCE = "(%(day)s::date IS NULL OR p.in_force @> %(day)s::date)"
SCOPE = """(%(kinds)s::text[] IS NULL OR s.kind = ANY(%(kinds)s))
    AND (%(regulations)s::text[] IS NULL OR s.regulation = ANY(%(regulations)s))"""

BY_MEANING = f"""
    SELECT p.id, p.embedding <=> %(vector)s AS distance
    FROM passages p JOIN sections s ON s.id = p.section_id
    WHERE {IN_FORCE} AND {SCOPE}
    ORDER BY p.embedding <=> %(vector)s, p.id LIMIT %(depth)s"""

# MATERIALIZED: work out the scores before joining, so few rows are touched.
BY_WORDS = f"""
    WITH scores AS MATERIALIZED (
        SELECT passage_id, sum(weight) AS score FROM postings
        WHERE term = ANY(tsvector_to_array(to_tsvector('english', %(question)s)))
        GROUP BY passage_id
    )
    SELECT p.id, scores.score FROM scores JOIN passages p ON p.id = scores.passage_id
    JOIN sections s ON s.id = p.section_id
    WHERE {IN_FORCE} AND {SCOPE}
    ORDER BY scores.score DESC, p.id LIMIT %(depth)s"""

DETAILS = """
    SELECT p.id, p.paragraph, p.text, p.in_force, s.id AS section_id, s.kind, s.regulation,
           s.number, s.heading, r.name AS regulation_name, r.area
    FROM passages p JOIN sections s ON s.id = p.section_id
    LEFT JOIN regulations r ON r.key = s.regulation WHERE p.id = ANY(%s)"""


@dataclass
class Hit:
    section_id: int
    kind: str
    regulation: str | None  # '12-1026', or None for a policy
    number: str
    heading: str
    paragraph: str
    text: str
    in_force: list[tuple[date, date | None]]
    score: float
    regulation_name: str | None = None
    area: str | None = None
    found_by: list[str] = field(default_factory=list)

    def on(self, day: date) -> bool:
        return any(a <= day and (b is None or day < b) for a, b in self.in_force)


def merge(rankings: dict[str, list[int]], k: int = RRF_K) -> dict[int, float]:
    """Reciprocal rank fusion. Uses positions only, because the two scores share no scale."""
    scores: dict[int, float] = defaultdict(float)
    for ranking in rankings.values():
        for position, passage in enumerate(ranking, 1):
            scores[passage] += 1 / (k + position)
    return dict(sorted(scores.items(), key=lambda item: (-item[1], item[0])))


def terms(conn: psycopg.Connection, text: str) -> list[str]:
    row = conn.execute("SELECT tsvector_to_array(to_tsvector('english', %s)) AS t", (text,))
    return row.fetchone()["t"]


def _details(p: private.Passage) -> dict:
    return {
        "id": p.id, "paragraph": "", "text": p.text, "in_force": p.in_force,
        "section_id": p.section_id, "kind": "policy", "regulation": None,
        "number": p.title, "heading": p.title,
    }  # fmt: skip


def search(
    conn: psycopg.Connection,
    question: str,
    day: date | None,
    *,
    limit: int = 5,
    kinds: list[str] | None = None,
    regulations: list[str] | None = None,
    methods: tuple[str, ...] = ("meaning", "words"),
    vector: np.ndarray | None = None,
    own: list[private.Passage] | None = None,
) -> list[Hit]:
    """The best passages, at most one per section. `day=None` searches every version.

    `own` is the company's policies from private.load, ranked together with the rules.
    """
    values = {"day": day, "kinds": kinds, "depth": DEPTH, "question": question}
    values["regulations"] = regulations
    use_own = not regulations and (not kinds or "policy" in kinds)
    own = [p for p in own or [] if use_own and p.on(day)]
    rankings = {}
    if "meaning" in methods:
        values["vector"] = embed.query(question) if vector is None else vector
        found = [(r["id"], r["distance"]) for r in conn.execute(BY_MEANING, values)]
        found += private.by_meaning(own, values["vector"])
        rankings["meaning"] = [i for i, _ in sorted(found, key=lambda x: x[1])][:DEPTH]
    if "words" in methods:
        found = [(r["id"], r["score"]) for r in conn.execute(BY_WORDS, values)]
        found += private.by_words(own, terms(conn, question) if own else [])
        rankings["words"] = [i for i, _ in sorted(found, key=lambda x: -x[1])][:DEPTH]
    scores = merge(rankings)
    rows = {r["id"]: r for r in conn.execute(DETAILS, (list(scores),))}
    mine = {p.id: p for p in own}
    hits, seen = [], set()
    for passage, score in scores.items():
        row = rows.get(passage) or _details(mine[passage])
        if row["section_id"] in seen:
            continue
        seen.add(row["section_id"])
        spans = row.pop("in_force")
        if passage > 0:
            spans = [(r.lower, r.upper) for r in spans]
        del row["id"]
        found_by = [name for name, ranking in rankings.items() if passage in ranking]
        hits.append(Hit(**row, in_force=spans, score=score, found_by=found_by))
        if len(hits) == limit:
            break
    return hits


def other_times(conn, question: str, day: date, found: list[Hit], **options) -> Hit | None:
    """The best match from any time, if its section had nothing to show on this day.

    Catches "that rule did not exist yet", which would otherwise look like a poor search.
    """
    best = search(conn, question, None, limit=1, **options)
    if not best or best[0].on(day) or best[0].section_id in {h.section_id for h in found}:
        return None
    exists = conn.execute(
        "SELECT 1 FROM versions WHERE section_id = %s AND in_force @> %s::date",
        (best[0].section_id, day),
    ).fetchone()
    return None if exists else best[0]
