"""What happens to a question typed by a person, before and after the search itself.

People misspell words, type a rule's number or a regulation's nickname, or type something
that has no answer here. Search alone would return its nearest five passages every time.
"""

from __future__ import annotations

import re
from datetime import date
from typing import NamedTuple

import psycopg

from . import embed, private, spelling
from .search import DETAILS, Hit, other_times, search, terms

# A best match less similar than this is reported as "nothing matches well". Set a little
# below every covered question tried in typed_questions.py, because refusing a real question
# is worse than showing a poor match.
CLOSE_ENOUGH = 0.65


class Citation(NamedTuple):
    regulation: str | None  # None when two regulations share the number
    number: str
    letter: str


def citations(conn: psycopg.Connection, text: str) -> list[Citation]:
    """Section numbers in a text, such as "12 CFR 1026.43(c)" or "§ 164.308"."""
    keys = [r["key"] for r in conn.execute("SELECT key FROM regulations ORDER BY key")]
    parts = "|".join(sorted({k.split("-")[1] for k in keys}))
    pattern = re.compile(
        rf"(?:\b(\d+)\s*C\.?F\.?R\.?\s*)?(§+\s*|\b[Ss]ections?\s+)?(?<![\d.$€£])"
        rf"(({parts})\.\d{{1,4}})(?!\d)((?:\([A-Za-z0-9]{{1,5}}\))*)"
    )
    found = []
    for title, sign, number, part, tail in pattern.findall(text):
        options = [k for k in keys if k.split("-")[1] == part and title in ("", k.split("-")[0])]
        real = [
            r["regulation"]
            for r in conn.execute(
                """SELECT regulation FROM sections
                   WHERE kind = 'rule' AND number = %s AND regulation = ANY(%s)""",
                (number, options),
            )
        ]
        if not options or (not real and not (title or sign) and len(part) < 4):
            continue  # another title's rule, or an ordinary number such as 164.5
        letter = m[1] if (m := re.match(r"\(([a-z])\)", tail)) else ""
        # A number that exists nowhere is not unclear, just wrong.
        regulation = None if len(real) > 1 else (real or options)[0]
        found.append(Citation(regulation, number, letter))
    return list(dict.fromkeys(found))


def named(conn: psycopg.Connection, question: str) -> tuple[list[dict], str]:
    """Regulations mentioned by name or nickname, and the question without those names."""
    known: dict[str, dict[str, dict]] = {}  # name -> the regulations it can mean
    for r in conn.execute("SELECT key, name, area, aliases FROM regulations ORDER BY key"):
        full = re.sub(r"\s*\(.*\)", "", r["name"])
        letter = re.findall(r"\((Regulation [\w-]+)\)", r["name"])
        family = full.split(":")[0]  # "HIPAA" from "HIPAA: Security and Privacy"
        for name in (r["name"], full, family, *letter, *r.pop("aliases")):
            known.setdefault(name, {})[r["key"]] = r
    found: dict[str, dict] = {}
    for name in sorted(known, key=len, reverse=True):  # so a full name wins over a part of it
        shorter = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", " ", question, flags=re.I)
        if shorter != question:
            question = shorter
            found.update(known[name])
    return [found[key] for key in sorted(found)], question


def look_up(conn: psycopg.Connection, cited: list[Citation], day: date | None) -> list[Hit]:
    """The cited rules, then the official commentary on them. `day=None` means at any time."""
    hits = []
    for c in cited:
        ids = conn.execute(
            """SELECT DISTINCT ON (s.regulation, s.kind) p.id
               FROM sections s JOIN passages p ON p.section_id = s.id
               WHERE s.number = %(number)s AND s.regulation IS NOT NULL
                 AND (%(regulation)s::text IS NULL OR s.regulation = %(regulation)s)
                 AND (%(day)s::date IS NULL OR p.in_force @> %(day)s::date)
               ORDER BY s.regulation, s.kind DESC, (p.paragraph = %(letter)s) DESC, p.id""",
            {**c._asdict(), "day": day},
        ).fetchall()
        rows = {r["id"]: r for r in conn.execute(DETAILS, ([r["id"] for r in ids],))}
        for i in ids:
            row = rows[i["id"]]
            del row["id"]
            spans = [(r.lower, r.upper) for r in row.pop("in_force")]
            hits.append(Hit(**row, in_force=spans, score=1.0, found_by=["number"]))
    return hits


def ask(
    conn: psycopg.Connection,
    question: str,
    day: date,
    *,
    exact: bool = False,
    limit: int = 8,
    kinds: list[str] | None = None,
    regulations: list[str] | None = None,
    everywhere: bool = False,
) -> dict:
    """Answer a typed question. `exact` turns spelling correction off.

    "HIPAA patient access" is searched only in HIPAA, unless `everywhere` is set: the rules
    themselves rarely repeat the name people know them by.

    `match` says how far to trust the results: "good", "weak" (the nearest text, but
    probably not an answer) or "none" (there was nothing to search for).
    """
    own = private.load(conn)
    own_words = {word for p in own for word in p.weights}
    used = question if exact else spelling.correct(conn, question, own_words)
    mentioned, rest = named(conn, used)
    cited = citations(conn, used)
    answer = {
        "searched_for": used,
        "corrected": used != question,
        "regulations": mentioned,
        "only_in_named": False,
        "match": "good",
        "results": [],
        "not_in_force_on_this_date": None,
    }
    hits = look_up(conn, cited, day)
    if kinds or regulations:
        hits = [
            h
            for h in hits
            if (not kinds or h.kind in kinds) and (not regulations or h.regulation in regulations)
        ]
    # A question about § 1024.35 may be answered elsewhere too, but a bare number may not.
    if cited and not re.search(r"[A-Za-z]{3}", re.sub("(?i)cfr|sections?", "", used)):
        past = None if hits else next(iter(look_up(conn, cited, None)), None)
        return answer | {
            "results": hits[:limit],
            "not_in_force_on_this_date": past,
            "match": "good" if hits or past else "weak",
        }
    if not any(re.search(r"\w{2}", t) for t in terms(conn, used)):
        return answer | {"match": "none"}
    if mentioned and not re.search(r"\w{3}", rest):
        return answer | {"match": "name"}  # only a regulation's name: offer to browse it
    if mentioned and not regulations and not everywhere:
        regulations, answer["only_in_named"] = [r["key"] for r in mentioned], True
        used = rest if len(rest.split()) > 1 else used
    vector = embed.query(used)
    options = {"kinds": kinds, "regulations": regulations, "vector": vector, "own": own}
    found = search(conn, used, day, limit=limit, **options)
    pinned = {h.section_id for h in hits}
    results = (hits + [h for h in found if h.section_id not in pinned])[:limit]
    if not hits and closeness(conn, vector, day, kinds, regulations, own) < CLOSE_ENOUGH:
        return answer | {"match": "weak", "results": results}
    other = other_times(conn, used, day, results, **options)
    return answer | {"results": results, "not_in_force_on_this_date": other}


def closeness(conn, vector, day: date, kinds=None, regulations=None, own=()) -> float:
    """Cosine similarity between the question and the nearest passage."""
    row = conn.execute(
        """SELECT 1 - min(p.embedding <=> %(vector)s) AS s
           FROM passages p JOIN sections s ON s.id = p.section_id
           WHERE p.in_force @> %(day)s::date
             AND (%(kinds)s::text[] IS NULL OR s.kind = ANY(%(kinds)s))
             AND (%(regulations)s::text[] IS NULL OR s.regulation = ANY(%(regulations)s))""",
        {"vector": vector, "day": day, "kinds": kinds, "regulations": regulations},
    ).fetchone()
    mine = [] if regulations or (kinds and "policy" not in kinds) else [p for p in own if p.on(day)]
    return max([row["s"] or 0.0, *(1 - d for _, d in private.by_meaning(mine, vector))])


def suggest(conn: psycopg.Connection, typed: str, limit: int = 6) -> list[dict]:
    """Regulations, rules and the company's policies whose name looks like what was typed."""
    mine = private.load(conn)
    own, words = {p.section_id: p.title for p in mine}, {w for p in mine for w in p.weights}
    options = list(dict.fromkeys([typed, spelling.correct(conn, typed, words)]))
    return conn.execute(
        """
        WITH names AS (
            SELECT 'regulation' AS type, key AS id, name, area AS detail, 0.05 AS bonus,
                   name || ' ' || array_to_string(aliases, ' ') AS text
            FROM regulations
            UNION ALL
            SELECT s.kind, s.id::text, s.heading, r.name, 0, s.number || ' ' || s.heading
            FROM sections s JOIN regulations r ON r.key = s.regulation WHERE s.kind = 'rule'
            UNION ALL
            SELECT 'policy', id::text, title, 'Your policy', 0, title
            FROM unnest(%(ids)s::bigint[], %(titles)s::text[]) AS own (id, title)
        ), scored AS (
            SELECT names.*, max(word_similarity(t, text)) + bonus AS score
            FROM names, unnest(%(options)s::text[]) t
            GROUP BY type, id, name, detail, bonus, text
        )
        SELECT type, id, name, detail FROM scored WHERE score > 0.55
        ORDER BY score DESC, length(name), id LIMIT %(limit)s
        """,
        {"options": options, "limit": limit, "ids": list(own), "titles": list(own.values())},
    ).fetchall()
