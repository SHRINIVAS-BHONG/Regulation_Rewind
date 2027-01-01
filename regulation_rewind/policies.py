"""A company's own policies: store them, search them, and find the ones that are out of date.

The check follows citations written in the policy. It does not guess which rules an
uncited paragraph relies on, and it does not decide whether a policy complies.
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import date
from pathlib import PurePath

import psycopg
from psycopg.types.multirange import Multirange

from . import embed, private, vault
from .ask import citations
from .history import open_version
from .ingest import context, period, term_weights
from .parse import clean, extend, pack

MAX_BYTES = 5 * 1024 * 1024
MAX_UNZIPPED = 50 * 1024 * 1024
MAX_WORDS_TOTAL = 60_000


class BadFile(Exception):
    pass


class Conflict(Exception):
    pass


def read_file(name: str, data: bytes) -> list[str]:
    """The paragraphs of a PDF, Word or text file."""
    if len(data) > MAX_BYTES:
        raise BadFile("the file is larger than 5 MB")
    kind = PurePath(name).suffix.lower()
    try:
        if kind == ".pdf":
            from pypdf import PdfReader

            pages = [page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages]
            # A PDF stores lines, not paragraphs. A line ending a sentence ends a paragraph.
            raw = re.split(r"\n\s*\n|(?<=[.:;])\s*\n", "\n".join(pages))
        elif kind == ".docx":
            from docx import Document

            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if sum(i.file_size for i in archive.infolist()) > MAX_UNZIPPED:
                    raise BadFile("the file expands to more than 50 MB")
            document = Document(io.BytesIO(data))
            raw = []
            for item in document.iter_inner_content():  # paragraphs and tables, in order
                if hasattr(item, "rows"):
                    raw += [" | ".join(cell.text for cell in row.cells) for row in item.rows]
                else:
                    raw.append(item.text)
        elif kind in (".txt", ".md"):
            raw = re.split(r"\n\s*\n", data.decode("utf-8-sig"))
        else:
            raise BadFile("use a PDF, DOCX, TXT or MD file")
    except BadFile:
        raise
    except UnicodeDecodeError as error:
        raise BadFile("the text file is not UTF-8") from error
    except Exception as error:
        raise BadFile("the file is damaged, protected, or not what its name says") from error
    paragraphs = [text for p in raw if (text := clean(p.replace("\x00", "")))]
    words = sum(len(p.split()) for p in paragraphs)
    if words < 5:
        raise BadFile("no text found. If this is a scan, run text recognition (OCR) on it first")
    if words > MAX_WORDS_TOTAL:
        raise BadFile("the file has more than 60,000 words")
    return paragraphs


def save(conn: psycopg.Connection, org: str, title: str, reviewed: date, text: list[str]) -> int:
    """Add a policy, or a newer version of one with the same title."""
    # Two uploads of one title take turns, instead of overwriting each other.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (vault.tag(org, title),))
    row = conn.execute(
        "SELECT id FROM sections WHERE org_id = %s AND kind = 'policy' AND number = %s",
        (org, vault.tag(org, title)),
    ).fetchone()
    body = "\n\n".join(text)
    if row is None:
        section = conn.execute(
            """INSERT INTO sections (org_id, kind, number, sealed)
               VALUES (%s, 'policy', %s, %s) RETURNING id""",
            (org, vault.tag(org, title), vault.seal(org, "title", title.encode())),
        ).fetchone()["id"]
    else:
        section = row["id"]
        last = conn.execute(
            """SELECT lower(in_force) AS start FROM versions WHERE section_id = %s
               ORDER BY in_force DESC LIMIT 1""",
            (section,),
        ).fetchone()["start"]
        if reviewed <= last:
            raise Conflict(f"this policy already has a version from {last}. Use a later date")
        conn.execute(
            """UPDATE versions SET in_force = daterange(lower(in_force), %s)
               WHERE section_id = %s AND upper_inf(in_force)""",
            (reviewed, section),
        )
    sealed = vault.seal(org, f"version/{section}/{reviewed}", body.encode())
    conn.execute(
        "INSERT INTO versions (section_id, org_id, in_force, sealed) VALUES (%s, %s, %s, %s)",
        (section, org, period((reviewed, None)), sealed),
    )
    _index(conn, org, section, title)
    return section


def _index(conn, org: str, section: int, title: str) -> None:
    """Rebuild the searchable passages from every version. Vectors already made are reused."""
    known = {p.text: p.vector for p in private.load(conn) if p.section_id == section}
    found: dict = {}
    for v in conn.execute(
        "SELECT * FROM versions WHERE section_id = %s ORDER BY in_force", (section,)
    ):
        paragraphs = open_version(v).split("\n\n")
        for passage in dict.fromkeys(pack(paragraphs, [""] * len(paragraphs))):
            extend(found.setdefault(passage, []), (v["in_force"].lower, v["in_force"].upper))
    missing = [p.text for p in found if p.text not in known]
    vectors = embed.passages([context(title, t) for t in missing])
    known.update(zip(missing, vectors, strict=True))
    conn.execute("DELETE FROM private_passages WHERE section_id = %s", (section,))
    weights = term_weights(conn, [f"{title} {p.text}" for p in found])
    for (p, spans), words in zip(found.items(), weights, strict=True):
        conn.execute(
            """INSERT INTO private_passages (section_id, org_id, in_force, sealed)
               VALUES (%s, %s, %s, %s)""",
            (section, org, Multirange([period(s) for s in spans]),
             private.pack(org, section, p.text, known[p.text], words)),
        )  # fmt: skip


def _wording(
    conn, regulation: str | None, number: str, letter: str, day: date
) -> dict[str, list[str]]:
    """What a rule and its official commentary said on a day, as far as the citation goes."""
    rows = conn.execute(
        """SELECT s.kind, p.text FROM passages p JOIN sections s ON s.id = p.section_id
           WHERE s.regulation = %s AND s.number = %s AND p.in_force @> %s::date
             AND (%s = '' OR p.paragraph = %s) ORDER BY p.text""",
        (regulation, number, day, letter, letter),
    )
    found: dict[str, list[str]] = {"rule": [], "commentary": []}
    for r in rows:
        found[r["kind"]].append(r["text"])
    return found


def check(conn: psycopg.Connection, policy_id: int, today: date) -> dict | None:
    """Check a saved policy against today's rules."""
    policy = conn.execute(
        """SELECT s.sealed AS title, v.* FROM sections s JOIN versions v ON v.section_id = s.id
           WHERE s.id = %s AND s.kind = 'policy' AND upper_inf(v.in_force)""",
        (policy_id,),
    ).fetchone()
    if policy is None:
        return None
    title = vault.unseal(policy["org_id"], "title", policy["title"]).decode()
    text, reviewed = open_version(policy).split("\n\n"), policy["in_force"].lower
    return {"id": policy_id, "title": title} | check_text(conn, text, reviewed, today)


def check_text(conn: psycopg.Connection, text: list[str], reviewed: date, today: date) -> dict:
    """Compare every rule the text cites, on its review date and today. Saves nothing."""
    cited: dict = {}
    for paragraph in text:
        for citation in citations(conn, paragraph):
            cited.setdefault(citation, paragraph)
    findings = [
        _finding(conn, citation, reviewed, today) | {"policy_text": paragraph}
        for citation, paragraph in cited.items()
    ]
    order = ["removed", "not_found", "unclear", "changed", "commentary_changed", "new", "current"]
    findings.sort(key=lambda f: (order.index(f["status"]), f["citation"]))
    return {
        "reviewed": reviewed,
        "checked": today,
        "needs_review": any(f["status"] != "current" for f in findings),
        "findings": findings,
    }


def _finding(conn, citation, reviewed: date, today: date) -> dict:
    regulation, number, letter = citation.regulation, citation.number, citation.letter
    section = conn.execute(
        """SELECT r.id, r.heading, c.id AS commentary_id, g.name AS regulation,
                  EXISTS (SELECT 1 FROM versions v WHERE v.section_id = r.id
                          AND v.in_force @> %s::date) AS in_force
           FROM sections r JOIN regulations g ON g.key = r.regulation
           LEFT JOIN sections c ON c.kind = 'commentary' AND c.number = r.number
                AND c.regulation = r.regulation
           WHERE r.kind = 'rule' AND r.regulation = %s AND r.number = %s""",
        (today, regulation, number),
    ).fetchone()
    then = _wording(conn, regulation, number, letter, reviewed)
    now = _wording(conn, regulation, number, letter, today)
    if regulation is None:
        status = "unclear"  # two regulations have a section with this number
    elif not (then["rule"] or now["rule"]):
        # A rule that came and went since the review was real; anything else never was.
        status = "removed" if section and not section["in_force"] else "not_found"
    elif not now["rule"]:
        status = "removed"
    elif not then["rule"]:
        status = "new"  # cited before it was in force
    elif then["rule"] != now["rule"]:
        status = "changed"
    elif then["commentary"] != now["commentary"]:
        status = "commentary_changed"
    else:
        status = "current"
    # What to open to see the change
    opens = "commentary_id" if status == "commentary_changed" else "id"
    return {
        "citation": f"§ {number}" + (f"({letter})" if letter else ""),
        "status": status,
        "section_id": section and section[opens],
        "heading": section and section["heading"],
        "regulation": section and section["regulation"],
    }
