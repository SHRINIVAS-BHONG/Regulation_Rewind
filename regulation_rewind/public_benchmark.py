"""Check the search engine itself against published results.

SciFact (Wadden et al., 2020; BEIR version) has 300 questions over 5,183 paper abstracts,
with answers judged by people. It says nothing about regulations or dates. It shows
whether this engine finds things about as well as others report for the same methods.

Run: python -m regulation_rewind.public_benchmark data/scifact.zip
Download: https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/scifact.zip
"""

from __future__ import annotations

import csv
import io
import json
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np
import psycopg

from . import embed
from .db import Database, owner, url
from .ingest import context, count_terms, index_terms, save_passages
from .search import search


def ndcg(found: list[str], judged: dict[str, int], k: int = 10) -> float:
    discount = 1 / np.log2(np.arange(2, k + 2))
    gains = [2 ** judged.get(d, 0) - 1 for d in found[:k]]
    best = sorted((2**g - 1 for g in judged.values()), reverse=True)[:k]
    return float(np.dot(gains, discount[: len(gains)]) / np.dot(best, discount[: len(best)]))


def main(path: str) -> dict:
    with zipfile.ZipFile(path) as archive:
        lines = lambda name: archive.read(f"scifact/{name}").decode().splitlines()  # noqa: E731
        papers = [json.loads(x) for x in lines("corpus.jsonl")]
        questions = {q["_id"]: q["text"] for q in map(json.loads, lines("queries.jsonl"))}
        judged: dict[str, dict[str, int]] = {}
        for r in csv.DictReader(io.StringIO("\n".join(lines("qrels/test.tsv"))), delimiter="\t"):
            judged.setdefault(r["query-id"], {})[r["corpus-id"]] = int(r["score"])

    server, name = url().rsplit("/", 1)[0], "strata_scifact"
    with psycopg.connect(f"{server}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {name}")
        admin.execute(f"CREATE DATABASE {name}")
    try:
        with owner(f"{server}/{name}") as conn:
            conn.execute("INSERT INTO regulations VALUES ('0-0', 'SciFact', '', '{}')")
            vectors = embed.passages([context(p["title"], p["text"]) for p in papers])
            ids = []
            for paper, vector in zip(papers, vectors, strict=True):
                section = conn.execute(
                    """INSERT INTO sections (kind, regulation, number, heading)
                       VALUES ('appendix', '0-0', %s, %s) RETURNING id""",
                    (paper["_id"], paper["title"]),
                ).fetchone()["id"]
                row = ("", paper["text"], [(date(2000, 1, 1), None)], vector)
                ids += save_passages(conn, section, [row])
            count_terms(conn)
            index_terms(conn, ids)
            conn.commit()
            conn.execute("ANALYZE")
        database = Database(f"{server}/{name}")

        def one(item, **options):
            question, answers = item
            with database.session() as conn:
                hits = search(conn, questions[question], date(2026, 1, 1), limit=10, **options)
            return ndcg([h.number for h in hits], answers)

        systems = {
            "words": {"methods": ("words",)},
            "meaning": {"methods": ("meaning",)},
            "both": {},
        }
        results = {"questions": len(judged), "model": embed.MODEL}
        with ThreadPoolExecutor(8) as pool:
            for label, options in systems.items():
                scores = list(pool.map(lambda i, o=options: one(i, **o), judged.items()))
                results[label] = round(float(np.mean(scores)), 4)
        database.close()
        return results
    finally:
        with psycopg.connect(f"{server}/postgres", autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


if __name__ == "__main__":
    outcome = json.dumps(main(sys.argv[1]), indent=2)
    Path("results").mkdir(exist_ok=True)
    Path("results/scifact.json").write_text(outcome + "\n")
    print(outcome)
