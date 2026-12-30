"""Search a company's own policies.

Their text is encrypted, so PostgreSQL cannot search it. The visible rows are opened here, in
memory, for one request. This takes about 50 ms per 1,000 passages.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import date

import numpy as np
import psycopg

from . import vault


@dataclass
class Passage:
    id: int  # negative, so it never collides with a public passage
    section_id: int
    title: str
    text: str
    in_force: list[tuple[date, date | None]]
    vector: np.ndarray
    weights: dict[str, float]  # BM25, by word

    def on(self, day: date | None) -> bool:
        return day is None or any(a <= day and (b is None or day < b) for a, b in self.in_force)


def pack(org: str, section: int, text: str, vector: np.ndarray, weights: dict) -> bytes:
    numbers = base64.b64encode(np.asarray(vector, dtype="<f4").tobytes()).decode()
    data = json.dumps({"text": text, "vector": numbers, "weights": weights})
    return vault.seal(org, f"passage/{section}", data.encode())


def titles(conn: psycopg.Connection) -> dict[int, str]:
    """Row-level security decides which policies are visible here."""
    rows = conn.execute("SELECT id, org_id, sealed FROM sections WHERE org_id IS NOT NULL")
    return {r["id"]: vault.unseal(r["org_id"], "title", r["sealed"]).decode() for r in rows}


def load(conn: psycopg.Connection) -> list[Passage]:
    names = titles(conn)
    if not names:
        return []
    found = []
    for r in conn.execute("SELECT id, org_id, section_id, in_force, sealed FROM private_passages"):
        data = json.loads(vault.unseal(r["org_id"], f"passage/{r['section_id']}", r["sealed"]))
        vector = np.frombuffer(base64.b64decode(data["vector"]), dtype="<f4")
        spans = [(s.lower, s.upper) for s in r["in_force"]]
        title = names[r["section_id"]]
        found.append(
            Passage(-r["id"], r["section_id"], title, data["text"], spans, vector, data["weights"])
        )
    return found


def by_meaning(passages: list[Passage], vector: np.ndarray) -> list[tuple[int, float]]:
    """(id, cosine distance)"""
    size = np.linalg.norm(vector)
    return [
        (p.id, 1 - float(p.vector @ vector / (np.linalg.norm(p.vector) * size))) for p in passages
    ]


def by_words(passages: list[Passage], terms: list[str]) -> list[tuple[int, float]]:
    """(id, BM25 score), for passages with at least one of the words"""
    scores = ((p.id, sum(p.weights.get(t, 0.0) for t in terms)) for p in passages)
    return [(i, s) for i, s in scores if s > 0]
