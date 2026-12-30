"""HTTP API and web page."""

from __future__ import annotations

import hashlib
import logging
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError
from psycopg_pool import PoolTimeout

from . import embed, history, policies
from .ask import ask, suggest
from .db import Database
from .ingest import check_model

log = logging.getLogger(__name__)
STATIC = Path(__file__).with_name("static")
SAMPLE = STATIC / "sample-policy.md"
Kind = Literal["rule", "commentary", "appendix", "policy"]


def organisation(request: Request, authorization: Annotated[str, Header()] = "") -> str | None:
    """The company behind the access key. None without a key; a wrong key is an error."""
    if not authorization:
        return None
    key = authorization.removeprefix("Bearer ").strip()
    with request.app.state.db.session() as conn:
        row = conn.execute(
            "SELECT org_id FROM api_keys WHERE sha256 = %s",
            (hashlib.sha256(key.encode()).digest(),),
        ).fetchone()
    if row is None:
        raise HTTPException(401, "invalid access key")
    return row["org_id"]


def member(org: Annotated[str | None, Depends(organisation)]) -> str:
    if org is None:
        raise HTTPException(401, "an access key is needed for company policies")
    return org


def read_upload(file: UploadFile, reviewed: date) -> list[str]:
    if reviewed > date.today():
        raise HTTPException(422, "the review date is in the future")
    return policies.read_file(file.filename or "", file.file.read(policies.MAX_BYTES + 1))


Org = Annotated[str | None, Depends(organisation)]
Member = Annotated[str, Depends(member)]


def create_app(address: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.db = db = Database(address)
        try:
            with db.session() as conn:
                check_model(conn)
                row = conn.execute("SELECT value FROM settings WHERE name = 'model'").fetchone()
                if row is None:
                    raise RuntimeError("no regulations loaded: run python -m strata.ingest")
            embed.query("warm up")  # fail now rather than on the first search
            yield
        finally:
            db.close()

    app = FastAPI(title="StrataSearch", version="1.0.0", lifespan=lifespan)

    @app.exception_handler(OperationalError)
    @app.exception_handler(PoolTimeout)
    async def database_down(_: Request, error: Exception):
        log.error("database unavailable: %s", error)
        return JSONResponse({"detail": "temporarily unavailable"}, 503)

    def session(org: str | None = None):
        return app.state.db.session(org)

    @app.get("/api/search")
    def run_search(
        org: Org,
        q: Annotated[str, Query(min_length=2, max_length=1000)],
        on: date | None = None,
        limit: Annotated[int, Query(ge=1, le=20)] = 8,
        kind: Annotated[list[Kind] | None, Query()] = None,
        regulation: Annotated[list[str] | None, Query()] = None,
        exact: bool = False,
        everywhere: bool = False,
    ):
        """`exact` keeps the spelling as typed. `everywhere` searches beyond a named regulation."""
        day, question = on or date.today(), q.replace("\x00", " ")
        with session(org) as conn:
            return {"on": day} | ask(
                conn,
                question,
                day,
                exact=exact,
                everywhere=everywhere,
                limit=limit,
                kinds=kind,
                regulations=regulation,
            )

    @app.get("/api/suggest")
    def suggestions(org: Org, q: Annotated[str, Query(min_length=2, max_length=100)]):
        """Names that look like what is being typed, even if misspelled."""
        with session(org) as conn:
            return suggest(conn, q.replace("\x00", " "))

    @app.get("/api/regulations")
    def regulations():
        with session() as conn:
            return conn.execute(
                """SELECT r.key, r.name, r.area, count(s.id) AS sections FROM regulations r
                   LEFT JOIN sections s ON s.regulation = r.key AND s.kind = 'rule'
                   GROUP BY r.key ORDER BY r.area, r.name"""
            ).fetchall()

    @app.get("/api/regulations/{key}")
    def regulation(key: str, on: date | None = None):
        """The rules in one regulation that were in force on a day."""
        day = on or date.today()
        with session() as conn:
            row = conn.execute(
                "SELECT key, name, area FROM regulations WHERE key = %s", (key,)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "no such regulation")
            rules = conn.execute(
                """SELECT s.id, s.number, s.heading FROM sections s
                   JOIN versions v ON v.section_id = s.id AND v.in_force @> %s::date
                   WHERE s.regulation = %s AND s.kind = 'rule' ORDER BY s.id""",
                (day, key),
            ).fetchall()
        return {**row, "on": day, "rules": rules}

    @app.get("/api/find")
    def find(regulation: str, kind: Kind, number: str):
        """A section's current id. Links use names, because ids change when rules are reloaded."""
        with session() as conn:
            row = conn.execute(
                """SELECT id, heading FROM sections
                   WHERE regulation = %s AND kind = %s AND number = %s""",
                (regulation, kind, number),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "no such section")
            return {**row, "changed": history.versions(conn, row["id"])[-1]["start"]}

    @app.get("/api/sections/{section_id}")
    def section(section_id: int, org: Org, on: date | None = None):
        day = on or date.today()
        with session(org) as conn:
            row = conn.execute(
                """SELECT s.id, s.kind, s.number, s.heading, s.regulation AS key,
                          r.name AS regulation, r.area
                   FROM sections s LEFT JOIN regulations r ON r.key = s.regulation
                   WHERE s.id = %s""",
                (section_id,),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "no such section")
            return {
                **row,
                "on": day,
                "text": history.text_on(conn, section_id, day),
                "versions": history.versions(conn, section_id),
            }

    @app.get("/api/sections/{section_id}/compare")
    def compare(section_id: int, org: Org, before: date, after: date):
        with session(org) as conn:
            old = history.text_on(conn, section_id, before)
            new = history.text_on(conn, section_id, after)
        if old is None and new is None:
            raise HTTPException(404, "not in force on either date")
        return {"paragraphs": history.compare(old or "", new or "")}

    @app.get("/api/changes")
    def changes(after: date, until: date | None = None):
        with session() as conn:
            return history.changes(conn, after, until or date.today())

    @app.post("/api/check")
    def check_file(file: UploadFile, reviewed: Annotated[date, Form()]):
        """Check a policy without saving it. No key is needed, because nothing is kept."""
        text = read_upload(file, reviewed)
        with session() as conn:
            return {"title": Path(file.filename or "").stem} | policies.check_text(
                conn, text, reviewed, date.today()
            )

    @app.get("/api/sample")
    def sample():
        """A made-up policy that cites real rules."""
        return FileResponse(SAMPLE, media_type="text/markdown; charset=utf-8")

    @app.post("/api/policies", status_code=201)
    def add_policy(
        org: Member,
        file: UploadFile,
        title: Annotated[str, Form(min_length=1, max_length=200)],
        reviewed: Annotated[date, Form()],
    ):
        text = read_upload(file, reviewed)
        with session(org) as conn:
            policy_id = policies.save(conn, org, title.strip(), reviewed, text)
            return policies.check(conn, policy_id, date.today())

    @app.get("/api/policies")
    def list_policies(org: Member):
        with session(org) as conn:
            found = conn.execute("SELECT id FROM sections WHERE kind = 'policy' ORDER BY number")
            return [policies.check(conn, r["id"], date.today()) for r in found.fetchall()]

    @app.delete("/api/policies/{policy_id}", status_code=204)
    def delete_policy(policy_id: int, org: Member):
        with session(org) as conn:
            done = conn.execute(
                "DELETE FROM sections WHERE id = %s AND kind = 'policy'", (policy_id,)
            )
            if not done.rowcount:
                raise HTTPException(404, "no such policy")

    @app.exception_handler(policies.BadFile)
    async def bad_file(_: Request, error: Exception):
        return JSONResponse({"detail": str(error)}, 422)

    @app.exception_handler(policies.Conflict)
    async def conflict(_: Request, error: Exception):
        return JSONResponse({"detail": str(error)}, 409)

    @app.get("/api/about")
    def about():
        """Also the health check: it fails if the database or the regulations are missing."""
        with session() as conn:
            settings = {r["name"]: r["value"] for r in conn.execute("SELECT * FROM settings")}
            days = conn.execute(
                """SELECT lower(in_force) AS d, count(*) AS n FROM versions
                   WHERE org_id IS NULL GROUP BY d ORDER BY d"""
            ).fetchall()
        if not days:
            raise HTTPException(503, "no regulations loaded")
        return {
            "loaded_on": settings["loaded_on"],
            "model": settings["model"],
            "change_dates": [r["d"] for r in days],
            "changes_per_date": [r["n"] for r in days],
        }

    @app.get("/", include_in_schema=False)
    def page():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
