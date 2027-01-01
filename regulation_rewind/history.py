"""What a section said on a day, and what changed between two days."""

from __future__ import annotations

import re
from datetime import date
from difflib import SequenceMatcher

import psycopg

from . import vault

Part = tuple[str, str]  # ("same" | "added" | "removed", text)


def _words(old: str, new: str) -> list[Part]:
    a, b = re.findall(r"\S+\s*", old), re.findall(r"\S+\s*", new)
    parts: list[Part] = []
    for op, i, j, k, m in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            parts.append(("same", "".join(a[i:j])))
        else:
            parts += [("removed", "".join(a[i:j]))] if j > i else []
            parts += [("added", "".join(b[k:m]))] if m > k else []
    return parts


def compare(old: str, new: str) -> list[list[Part]]:
    """Paragraph by paragraph. A reworded paragraph is compared word by word."""
    a, b = [[p for p in re.split(r"\n+", t) if p] for t in (old, new)]
    result: list[list[Part]] = []
    for op, i, j, k, m in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            result += [[("same", p)] for p in a[i:j]]
            continue
        before, after = a[i:j], b[k:m]
        while before and after:
            likeness = SequenceMatcher(None, before[0].split(), after[0].split(), autojunk=False)
            if likeness.ratio() > 0.4:
                result.append(_words(before.pop(0), after.pop(0)))
            elif len(before) >= len(after):
                result.append([("removed", before.pop(0))])
            else:
                result.append([("added", after.pop(0))])
        result += [[("removed", p)] for p in before] + [[("added", p)] for p in after]
    return result


def text_on(conn: psycopg.Connection, section_id: int, day: date) -> str | None:
    row = conn.execute(
        "SELECT * FROM versions WHERE section_id = %s AND in_force @> %s::date",
        (section_id, day),
    ).fetchone()
    if row is None:
        return None
    return row["text"] if row["org_id"] is None else open_version(row)


def open_version(row: dict) -> str:
    """The text of a policy's version."""
    place = f"version/{row['section_id']}/{row['in_force'].lower}"
    return vault.unseal(row["org_id"], place, row["sealed"]).decode()


def versions(conn: psycopg.Connection, section_id: int) -> list[dict]:
    """Every version, with the official notices about this regulation from the day it began.

    A notice names the regulation, not the section, so on a busy day some of them may be
    about other sections.
    """
    rows = conn.execute(
        """SELECT lower(v.in_force) AS start, upper(v.in_force) AS "end",
                  coalesce((SELECT json_agg(json_build_object('name', n.name, 'url', n.url,
                                'summary', n.summary, 'citation', n.citation) ORDER BY n.published)
                            FROM notices n WHERE n.regulation = s.regulation
                              AND lower(v.in_force) IN (n.effective_on, n.published)
                              AND lower(v.in_force) > date '2017-01-01'), '[]') AS notices
           FROM versions v JOIN sections s ON s.id = v.section_id
           WHERE v.section_id = %s ORDER BY v.in_force""",
        (section_id,),
    )
    return rows.fetchall()


def changes(conn: psycopg.Connection, after: date, until: date) -> list[dict]:
    """Regulation sections whose text differs between two days."""
    return conn.execute(
        """
        SELECT s.id AS section_id, s.kind, s.regulation, s.number, s.heading,
               CASE WHEN a.text IS NULL THEN 'added' WHEN b.text IS NULL THEN 'removed'
                    ELSE 'changed' END AS what,
               (SELECT max(d) FROM versions v,
                       LATERAL (VALUES (lower(v.in_force)), (upper(v.in_force))) AS e (d)
                WHERE v.section_id = s.id AND d > %(after)s AND d <= %(until)s) AS last_change
        FROM sections s
        LEFT JOIN versions a ON a.section_id = s.id AND a.in_force @> %(after)s::date
        LEFT JOIN versions b ON b.section_id = s.id AND b.in_force @> %(until)s::date
        WHERE s.org_id IS NULL AND a.text IS DISTINCT FROM b.text
        ORDER BY last_change DESC, s.regulation, s.id
        """,
        {"after": after, "until": until},
    ).fetchall()
