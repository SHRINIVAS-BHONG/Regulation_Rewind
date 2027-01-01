"""Measure search quality on questions whose answers the regulators supplied.

Rules cite each other: "A servicer shall comply with § 1024.36 when ...". The citation is
hidden, the rest of the sentence becomes the question, and the cited section is the
answer. Nobody on this project wrote a question or judged an answer.

Run: python -m regulation_rewind.evaluate
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from . import embed
from .db import Database, owner
from .ecfr import REGULATIONS
from .search import DEPTH, merge, search

PARTS = "|".join(sorted({r.part for r in REGULATIONS.values()}))
SECTION = rf"(?<![\d.$])((?:{PARTS})\.\d{{1,4}})(?!\d)"
TAIL = r"(?:\([A-Za-z0-9]{1,5}\))*"
CITED = re.compile(rf"(?:\b(\d+) CFR )?(?:§+ ?)?{SECTION}")
# The citation with whatever hangs on to it: "§§ 1024.35(b)(2) and (c)", "12 CFR 1026.19"
MASK = re.compile(
    rf"(?:\d+ CFR )?(?:§+ ?|[Ss]ections? )?{SECTION}{TAIL}"
    rf"(?:(?:, |,? and |,? or | through |-){TAIL[:-1]}+)*(?:-\d+(?:\.[ivx]+)?)?"
)
COMMENT = re.compile(r"\b(?:see )?comments? (?:app\. )?\w+(?:\([A-Za-z0-9]{1,5}\))+(?:-\d+)?\S*")
FIRST_DAY, PER_ANSWER = date(2017, 1, 1), 5
TODAY = date(2026, 12, 28)  # fixed, so that a later run asks the same questions


@dataclass(frozen=True)
class Question:
    text: str
    answer: tuple[str, str]  # regulation and section number
    source: tuple[str, str, str]  # where the sentence came from; never counted as an answer
    day: date

    @property
    def group(self) -> str:
        """Split by answer, so no section is used for both tuning and testing."""
        return "tune" if hashlib.sha256(self.answer[1].encode()).digest()[0] % 3 == 0 else "test"


def hide_citation(sentence: str) -> str:
    text = COMMENT.sub(" ", MASK.sub(" ", sentence))
    text = re.sub(r"^\W*(?:\([A-Za-z0-9]{1,5}\)|[ivx\d]+\.)+\s*", "", text)
    return re.sub(r"\s+([,.;:)])", r"\1", re.sub(r"\s+", " ", text)).strip()


def build(conn, today: date, seed: int = 7) -> list[Question]:
    rng = random.Random(seed)
    periods: dict[tuple[str, str], list] = {}
    for r in conn.execute(
        """SELECT regulation, number, in_force FROM versions JOIN sections ON id = section_id
           WHERE kind = 'rule'"""
    ):
        periods.setdefault((r["regulation"], r["number"]), []).append(r["in_force"])
    rows = conn.execute(
        """SELECT p.text, p.in_force, s.kind, s.regulation, s.number FROM passages p
           JOIN sections s ON s.id = p.section_id
           WHERE s.kind IN ('rule', 'commentary') ORDER BY s.kind, s.regulation, s.number, p.id"""
    ).fetchall()
    rng.shuffle(rows)
    questions, seen, used = [], set(), Counter()
    for r in rows:
        for sentence in re.split(r"\n|(?<=[.;])\s+(?=[A-Z(])", r["text"]):
            own = r["regulation"].split("-")[0]  # "§ 1024.5" alone means the same title
            cited = {
                (f"{title or own}-{number.split('.')[0]}", number)
                for title, number in CITED.findall(sentence)
            }
            if len(cited) != 1 or (answer := cited.pop()) == (r["regulation"], r["number"]):
                continue
            text = hide_citation(sentence)
            if not 12 <= len(text.split()) <= 60 or CITED.search(text) or text.lower() in seen:
                continue
            if answer not in periods or used[answer] == PER_ANSWER:
                continue
            day = FIRST_DAY + timedelta(rng.randrange((today - FIRST_DAY).days))
            if not any(day in span for span in r["in_force"]):
                continue  # the sentence itself must have been in force
            if not any(day in span for span in periods[answer]):
                continue
            seen.add(text.lower())
            used[answer] += 1
            questions.append(Question(text, answer, (r["kind"], r["regulation"], r["number"]), day))
    return questions


ORIGINAL_WORDS = """
    SELECT id FROM first_design, websearch_to_tsquery('english', %(question)s) q
    WHERE tsv @@ q ORDER BY ts_rank_cd(tsv, q) DESC, id LIMIT %(depth)s"""


def prepare_original() -> None:
    """The word index the first design kept. Regulation Rewind itself does not use it."""
    with owner() as conn:
        conn.execute("DROP MATERIALIZED VIEW IF EXISTS first_design")
        conn.execute(
            """CREATE MATERIALIZED VIEW first_design AS
               SELECT id, to_tsvector('english', text) AS tsv FROM passages"""
        )
        conn.execute("CREATE INDEX ON first_design USING gin (tsv)")
        conn.execute("GRANT SELECT ON first_design TO strata_app")


def original_design(conn, q: Question, vector) -> list:
    """The first Regulation Rewind design: PostgreSQL full-text ranking, no dates."""
    from .search import BY_MEANING, DETAILS, Hit

    values = {"question": q.text, "vector": vector, "day": None, "kinds": None, "depth": DEPTH}
    values["regulations"] = None
    words = [r["id"] for r in conn.execute(ORIGINAL_WORDS, values)]
    meaning = [r["id"] for r in conn.execute(BY_MEANING, values)]
    order = list(merge({"meaning": meaning, "words": words}))[:30]
    rows = {r.pop("id"): r for r in conn.execute(DETAILS, (order,))}
    hits = []
    for i in order:
        spans = [(r.lower, r.upper) for r in rows[i].pop("in_force")]
        hits.append(Hit(**rows[i], in_force=spans, score=0))
    return hits


def words_found_nothing(conn, q: Question) -> bool:
    """Did the first design's word search find anything besides the question's own source?

    It needs every word of the question to appear in one passage.
    """
    ids = [r["id"] for r in conn.execute(ORIGINAL_WORDS, {"question": q.text, "depth": 200})]
    rows = conn.execute(
        """SELECT DISTINCT s.kind, s.regulation, s.number FROM passages p
           JOIN sections s ON s.id = section_id
           WHERE p.id = ANY(%s)""",
        (ids,),
    )
    return not any((r["kind"], r["regulation"], r["number"]) != q.source for r in rows)


def score(q: Question, hits: list) -> dict[str, float]:
    """Judge the first five and ten results, ignoring the sentence's own section."""
    hits = [h for h in hits if (h.kind, h.regulation, h.number) != q.source][:10]
    ranks = [
        i for i, h in enumerate(hits, 1) if (h.regulation, h.number) == q.answer and h.on(q.day)
    ]
    top = hits[:5]
    return {
        "found": float(bool(ranks) and ranks[0] <= 5),
        "first": float(bool(ranks) and ranks[0] == 1),
        "mrr": 1 / ranks[0] if ranks else 0.0,
        "not_in_force": sum(not h.on(q.day) for h in top) / max(len(top), 1),
    }


def run(database: Database, questions: list[Question], system, workers: int = 8) -> dict:
    """Every question through one system. `system(conn, question, vector)` returns hits."""

    def one(pair):
        with database.session() as conn:
            return score(pair[0], system(conn, *pair))

    vectors = embed_questions(questions)
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(one, zip(questions, vectors, strict=True)))
    return {name: np.array([r[name] for r in results]) for name in results[0]}


_vectors: dict[str, np.ndarray] = {}


def embed_questions(questions: list[Question]) -> list[np.ndarray]:
    missing = [q.text for q in questions if q.text not in _vectors]
    _vectors.update(zip(missing, embed.passages([embed.PREFIX + t for t in missing]), strict=True))
    return [_vectors[q.text] for q in questions]


def interval(values: np.ndarray, groups: list[str], seed: int = 1) -> list[float]:
    """95% bootstrap interval. Resamples answers, as questions sharing one are not independent."""
    rng = np.random.default_rng(seed)
    names, member = np.unique(groups, return_inverse=True)
    totals = np.bincount(member, values, len(names))
    counts = np.bincount(member, minlength=len(names))
    picks = rng.integers(len(names), size=(4000, len(names)))
    means = totals[picks].sum(1) / counts[picks].sum(1)
    return [round(float(x), 4) for x in np.quantile(means, [0.025, 0.975])]


def systems(today: date) -> dict:
    """What is compared. Each takes (conn, question, vector) and returns hits."""

    def ours(day=None, **options):
        return lambda conn, q, v: search(
            conn, q.text, day(q) if day else q.day, limit=12, vector=v, **options
        )

    def filter_afterwards(conn, q, v):
        """Search every version, take the best ten sections, drop text from other times."""
        hits = search(conn, q.text, None, limit=10, vector=v)
        return [h for h in hits if h.on(q.day)]

    return {
        "first_design": original_design,
        "todays_text_only": ours(lambda q: today),
        "every_version": ours(lambda q: None),
        "filter_afterwards": filter_afterwards,
        "regulation_rewind": ours(),
        "meaning_only": ours(methods=("meaning",)),
        "words_only": ours(methods=("words",)),
    }


def latency(database: Database, questions: list[Question], repeats: int = 200) -> dict:
    """One search at a time, including embedding the question, as a visitor experiences it."""
    chosen = random.Random(3).choices(questions, k=repeats)
    times = []
    for q in chosen:
        started = time.perf_counter()
        with database.session() as conn:
            search(conn, q.text, q.day, limit=8)
        times.append((time.perf_counter() - started) * 1000)
    return {f"p{p}_ms": round(float(np.percentile(times, p)), 1) for p in (50, 95, 99)}


def reranked():
    """A second model rereads the question beside each of the best 20 passages."""
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    model = TextCrossEncoder("Xenova/ms-marco-MiniLM-L-6-v2", cache_dir=embed.CACHE)

    def system(conn, q, v):
        hits = search(conn, q.text, q.day, limit=20, vector=v)
        scores = model.rerank(q.text, [f"{h.heading}\n{h.text}" for h in hits])
        return [h for _, h in sorted(zip(scores, hits, strict=True), key=lambda x: -x[0])]

    return system


def tune() -> None:
    """Compare designs on the tuning questions only: python -m regulation_rewind.evaluate --tune"""
    database, options = Database(size=10), systems(TODAY)
    with database.session() as conn:
        questions = [q for q in build(conn, TODAY) if q.group == "tune"]
    chosen = {n: options[n] for n in ("meaning_only", "words_only", "regulation_rewind")}
    results = {"questions": len(questions)}
    for name, system in (chosen | {"with_reranker": reranked()}).items():
        started = time.perf_counter()
        scores = run(database, questions, system, workers=2 if name == "with_reranker" else 8)
        results[name] = {m: round(float(v.mean()), 4) for m, v in scores.items()}
        results[name]["seconds"] = round(time.perf_counter() - started, 1)
        print(name, results[name], flush=True)
    database.close()
    Path("results").mkdir(exist_ok=True)
    path = Path(f"results/tuning-{embed.MODEL.split('/')[-1].lower()}.json")
    path.write_text(json.dumps(results, indent=2) + "\n")


def main() -> None:
    prepare_original()
    database = Database(size=10)
    with database.session() as conn:
        questions = [q for q in build(conn, TODAY) if q.group == "test"]
        stored = conn.execute(
            """SELECT count(*) AS unique_passages,
                      sum((SELECT count(*) FROM versions v WHERE v.section_id = p.section_id
                           AND p.in_force && datemultirange(v.in_force))) AS passages_in_versions
               FROM passages p"""
        ).fetchone()
        empty = sum(words_found_nothing(conn, q) for q in questions)
    answers = [" ".join(q.answer) for q in questions]
    results: dict = {
        "questions": len(questions),
        "answers": len(set(answers)),
        "model": embed.MODEL,
        "stored": {k: int(v) for k, v in stored.items()},
        "first_design_word_search_found_nothing": round(empty / len(questions), 4),
        "systems": {},
    }
    raw = {}
    for name, system in systems(TODAY).items():
        raw[name] = run(database, questions, system)
        results["systems"][name] = {
            metric: {"mean": round(float(v.mean()), 4), "ci": interval(v, answers)}
            for metric, v in raw[name].items()
        }
        print(name, {m: r["mean"] for m, r in results["systems"][name].items()}, flush=True)
    results["gain_in_found"] = {
        name: {
            "mean": round(float((raw["regulation_rewind"]["found"] - r["found"]).mean()), 4),
            "ci": interval(raw["regulation_rewind"]["found"] - r["found"], answers),
        }
        for name, r in raw.items()
        if name != "regulation_rewind"
    }
    results["latency"] = latency(database, questions)
    database.close()
    Path("results").mkdir(exist_ok=True)
    Path("results/evaluation.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps({k: v for k, v in results.items() if k != "systems"}, indent=2))


if __name__ == "__main__":
    tune() if "--tune" in sys.argv else main()
