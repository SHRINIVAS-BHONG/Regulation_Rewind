"""Load regulations into the database, and save passages for search.

Run: python -m regulation_rewind.ingest
Safe to repeat. The whole load is one transaction, so searches see either the old
regulations or the new ones, never half of each. Text already embedded is not redone.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import psycopg
from psycopg.types.multirange import Multirange
from psycopg.types.range import Range

from . import ecfr, embed
from .db import owner
from .ecfr import Regulation
from .parse import Span, history, load

K1, B = 1.2, 0.75  # the usual BM25 constants


class WrongModel(Exception):
    pass


def period(span: Span) -> Range:
    return Range(span[0], span[1], "[)")


def context(heading: str, text: str) -> str:
    """What is embedded: a passage alone often does not say what it is about."""
    return f"{heading}\n{text}"


def check_model(conn: psycopg.Connection) -> None:
    """Vectors from two models cannot be compared. Refuse, rather than return nonsense."""
    row = conn.execute("SELECT value FROM settings WHERE name = 'model'").fetchone()
    if row and row["value"] != embed.MODEL:
        raise WrongModel(
            f"the database was built with {row['value']}, not {embed.MODEL}. "
            "To switch models, load into a new database"
        )


def save_passages(conn, section_id: int, rows: Sequence[tuple]) -> list[int]:
    """Rows are (paragraph, text, spans, vector)."""
    ids = []
    for paragraph, text, spans, vector in rows:
        found = conn.execute(
            """INSERT INTO passages (section_id, paragraph, text, in_force, embedding)
               VALUES (%s, %s, %s, %s, %s) RETURNING id""",
            (section_id, paragraph, text, Multirange([period(s) for s in spans]), vector),
        ).fetchone()
        ids.append(found["id"])
    return ids


# BM25, over rows of (id, text). Words are PostgreSQL's own English forms: "servicers" is
# "servic". A word the regulations never use counts as very rare.
WEIGHTS = """
    WITH source AS ({source}), words AS (
        SELECT id, w.lexeme AS term, cardinality(w.positions) AS tf,
               sum(cardinality(w.positions)) OVER (PARTITION BY id) AS length
        FROM source, unnest(to_tsvector('english', text)) w
    ), average AS (SELECT value::real AS length FROM settings WHERE name = 'average_length'),
    rare AS (SELECT max(idf) AS idf FROM terms)
    SELECT w.term, w.id, (coalesce(t.idf, rare.idf) * w.tf * (%(k1)s + 1)
           / (w.tf + %(k1)s * (1 - %(b)s + %(b)s * w.length / average.length)))::real AS weight
    FROM words w CROSS JOIN average CROSS JOIN rare LEFT JOIN terms t USING (term)"""


def index_terms(conn, passage_ids: list[int]) -> None:
    source = """SELECT p.id, s.heading || ' ' || p.text AS text FROM passages p
                JOIN sections s ON s.id = p.section_id WHERE p.id = ANY(%(ids)s)"""
    conn.execute(
        "INSERT INTO postings (term, passage_id, weight) " + WEIGHTS.format(source=source),
        {"ids": passage_ids, "k1": K1, "b": B},
    )


def term_weights(conn, texts: list[str]) -> list[dict[str, float]]:
    """The same weights for text that must not be stored in readable form."""
    source = "SELECT id, text FROM unnest(%(texts)s::text[]) WITH ORDINALITY AS t (text, id)"
    found: list[dict[str, float]] = [{} for _ in texts]
    for r in conn.execute(WEIGHTS.format(source=source), {"texts": texts, "k1": K1, "b": B}):
        found[r["id"] - 1][r["term"]] = r["weight"]
    return found


def count_terms(conn) -> None:
    """How rare each word is, over the public regulations."""
    conn.execute("DELETE FROM terms")
    conn.execute(
        """
        WITH words AS (
            SELECT p.id, w.lexeme AS term, cardinality(w.positions) AS tf
            FROM passages p JOIN sections s ON s.id = p.section_id,
                 unnest(to_tsvector('english', s.heading || ' ' || p.text)) w
        ), total AS (SELECT count(DISTINCT id) AS n, sum(tf) AS words FROM words),
        average AS (
            INSERT INTO settings SELECT 'average_length', (words::numeric / n)::text FROM total
            ON CONFLICT (name) DO UPDATE SET value = excluded.value
        )
        INSERT INTO terms
        SELECT term, ln(1 + (n - count(*) + 0.5) / (count(*) + 0.5)) FROM words, total
        GROUP BY term, n
        """
    )


def count_words(conn) -> None:
    """The vocabulary for spelling correction, as whole words, with the regulations' names."""
    conn.execute("DELETE FROM words")
    conn.execute(
        """
        INSERT INTO words
        SELECT word, sum(uses) FROM (
            SELECT regexp_split_to_table(lower(s.heading || ' ' || p.text), '[^a-z]+') AS word,
                   1 AS uses
            FROM passages p JOIN sections s ON s.id = p.section_id
            UNION ALL
            SELECT regexp_split_to_table(lower(name || ' ' || array_to_string(aliases, ' ')),
                                         '[^a-z]+'), 20
            FROM regulations
        ) w WHERE length(word) BETWEEN 4 AND 40 GROUP BY word
        """
    )


def load_regulations(
    conn, folder: Path, regulations: dict[str, Regulation], notices: dict[str, list[dict]]
) -> dict:
    # Two loads at once would do the same work twice. The second waits for the first.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('strata.load'))")
    check_model(conn)
    histories = {}
    for key in regulations:
        files = {f.name[:10] for f in (folder / key).glob("*.xml.gz")}
        if not files or (folder == ecfr.FOLDER and files != set(ecfr.dates(key))):
            raise SystemExit(f"{key} is incomplete: run python -m regulation_rewind.ecfr first")
        histories[key] = history(key, load(folder / key))

    wanted = {
        context(h.section.heading, p.text)
        for found in histories.values()
        for h in found
        for p in h.passages
    }
    known = {}
    for row in conn.execute(
        """SELECT s.heading, p.text, p.embedding FROM passages p
           JOIN sections s ON s.id = p.section_id"""
    ):
        known[context(row["heading"], row["text"])] = row["embedding"]
    missing = sorted(wanted - known.keys())
    known.update(zip(missing, embed.passages(missing), strict=True))

    conn.execute("DELETE FROM sections WHERE org_id IS NULL")
    conn.execute("DELETE FROM regulations")
    for key, r in regulations.items():
        aliases = [a.strip() for a in r.aliases.split(",") if a.strip()]
        conn.execute(
            "INSERT INTO regulations VALUES (%s, %s, %s, %s)", (key, r.name, r.area, aliases)
        )
        for n in notices.get(key, []):
            conn.execute(
                "INSERT INTO notices VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (key, n["effective_on"], n["publication_date"], n["title"], n["abstract"],
                 n["html_url"], n["citation"]),
            )  # fmt: skip
    ids = []
    for key, found in histories.items():
        for h in found:
            s = h.section
            section_id = conn.execute(
                """INSERT INTO sections (kind, regulation, number, heading)
                   VALUES (%s, %s, %s, %s) RETURNING id""",
                (s.kind, key, s.number, s.heading),
            ).fetchone()["id"]
            for span, text in h.versions:
                conn.execute(
                    "INSERT INTO versions (section_id, in_force, text) VALUES (%s, %s, %s)",
                    (section_id, period(span), text),
                )
            rows = [
                (p.paragraph, p.text, spans, known[context(s.heading, p.text)])
                for p, spans in h.passages.items()
            ]
            ids += save_passages(conn, section_id, rows)
    count_terms(conn)
    count_words(conn)
    index_terms(conn, ids)
    conn.execute(
        """INSERT INTO settings VALUES ('model', %s), ('loaded_on', %s)
           ON CONFLICT (name) DO UPDATE SET value = excluded.value""",
        (embed.MODEL, date.today().isoformat()),
    )
    conn.commit()
    conn.execute("ANALYZE")
    return {
        "sections": sum(map(len, histories.values())),
        "passages": len(ids),
        "newly_embedded": len(missing),
    }


if __name__ == "__main__":
    started = time.perf_counter()
    with owner() as connection:
        reasons = {key: ecfr.notices(key) for key in ecfr.REGULATIONS}
        print(load_regulations(connection, ecfr.FOLDER, ecfr.REGULATIONS, reasons))
    print(f"{time.perf_counter() - started:.0f} s")
