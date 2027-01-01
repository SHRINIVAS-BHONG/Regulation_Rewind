"""HTTP API and web page."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError
from psycopg_pool import PoolTimeout

from . import accounts, embed, guard, history, people_api, policies, private, vault
from .ask import ask, suggest
from .db import Database
from .ingest import check_model
from .people_api import Editor, Viewer, Visitor

log = logging.getLogger(__name__)
STATIC = Path(__file__).with_name("static")
SAMPLE = STATIC / "sample-policy.md"
Kind = Literal["rule", "commentary", "appendix", "policy"]


def read_upload(request: Request, file: UploadFile, reviewed: date) -> list[str]:
    guard.require_safe_connection(request)
    who, uploads = guard.visitor(request), request.app.state.uploads
    if uploads.reached(who):
        raise HTTPException(429, "too many files in a short time. Try again in a minute")
    uploads.add(who)
    if reviewed > date.today():
        raise HTTPException(422, "the review date is in the future")
    return policies.read_file(file.filename or "", file.file.read(policies.MAX_BYTES + 1))


def create_app(address: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.db = db = Database(address)
        try:
            with db.session() as conn:
                check_model(conn)
                vault.verify(conn)
                row = conn.execute("SELECT value FROM settings WHERE name = 'model'").fetchone()
                if row is None:
                    raise RuntimeError(
                        "no regulations loaded: run python -m regulation_rewind.ingest"
                    )
            embed.query("warm up")  # fail now rather than on the first search
            yield
        finally:
            db.close()

    app = FastAPI(title="Regulation Rewind", version="1.0.0", lifespan=lifespan)
    app.state.wrong_keys = guard.Limit(10, 300)
    app.state.uploads = guard.Limit(30, 60)
    app.state.sign_ins = guard.Limit(10, 600)
    app.state.sign_ups = guard.Limit(5, 3600)
    app.include_router(people_api.router)

    @app.exception_handler(accounts.Refused)
    async def refused(_: Request, error: accounts.Refused):
        return JSONResponse({"detail": str(error)} | error.extra, error.status)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        reply = guard.too_large(request) or await call_next(request)
        for name, value in guard.HEADERS.items():
            # The API's own documentation page loads its viewer from another site.
            if not (request.url.path == "/docs" and name == "Content-Security-Policy"):
                reply.headers[name] = value
        api = request.url.path.startswith("/api/")
        reply.headers["Cache-Control"] = "no-store" if api else "no-cache"
        if request.url.scheme == "https":
            reply.headers["Strict-Transport-Security"] = "max-age=31536000"
        return reply

    @app.exception_handler(OperationalError)
    @app.exception_handler(PoolTimeout)
    async def database_down(_: Request, error: Exception):
        log.error("database unavailable: %s", error)
        return JSONResponse({"detail": "temporarily unavailable"}, 503)

    def session(actor: accounts.Actor | None = None):
        return app.state.db.session(actor and actor.org)

    @app.get("/api/search")
    def run_search(
        actor: Visitor,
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
        with session(actor) as conn:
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
    def suggestions(actor: Visitor, q: Annotated[str, Query(min_length=2, max_length=100)]):
        """Names that look like what is being typed, even if misspelled."""
        with session(actor) as conn:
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
    def section(section_id: int, actor: Visitor, on: date | None = None):
        day = on or date.today()
        with session(actor) as conn:
            row = conn.execute(
                """SELECT s.id, s.kind, s.number, s.heading, s.regulation AS key,
                          r.name AS regulation, r.area
                   FROM sections s LEFT JOIN regulations r ON r.key = s.regulation
                   WHERE s.id = %s""",
                (section_id,),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "no such section")
            if row["kind"] == "policy":
                row["number"] = row["heading"] = private.titles(conn)[section_id]
                accounts.record(conn, actor.org, actor.name, "opened a policy", row["heading"])
            return {
                **row,
                "on": day,
                "text": history.text_on(conn, section_id, day),
                "versions": history.versions(conn, section_id),
            }

    @app.get("/api/sections/{section_id}/compare")
    def compare(section_id: int, actor: Visitor, before: date, after: date):
        with session(actor) as conn:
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
    def check_file(request: Request, file: UploadFile, reviewed: Annotated[date, Form()]):
        """Check a policy without saving it. No key is needed, because nothing is kept."""
        text = read_upload(request, file, reviewed)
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
        request: Request,
        actor: Editor,
        file: UploadFile,
        title: Annotated[str, Form(min_length=1, max_length=200)],
        reviewed: Annotated[date, Form()],
    ):
        text = read_upload(request, file, reviewed)
        with session(actor) as conn:
            policy_id = policies.save(conn, actor.org, title.strip(), reviewed, text)
            accounts.record(conn, actor.org, actor.name, "saved a policy", title.strip())
            return policies.check(conn, policy_id, date.today())

    @app.get("/api/policies")
    def list_policies(actor: Viewer):
        with session(actor) as conn:
            found = conn.execute("SELECT id FROM sections WHERE kind = 'policy' ORDER BY id")
            reports = [policies.check(conn, r["id"], date.today()) for r in found.fetchall()]
        return sorted(reports, key=lambda report: report["title"].lower())

    @app.delete("/api/policies/{policy_id}", status_code=204)
    def delete_policy(policy_id: int, actor: Editor):
        with session(actor) as conn:
            title = private.titles(conn).get(policy_id)
            if title is None:
                raise HTTPException(404, "no such policy")
            conn.execute("DELETE FROM sections WHERE id = %s AND kind = 'policy'", (policy_id,))
            accounts.record(conn, actor.org, actor.name, "deleted a policy", title)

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
    def landing(request: Request):
        if request.query_params:  # links shared before there was a landing page
            return RedirectResponse(f"/app?{request.url.query}")
        return FileResponse(STATIC / "landing.html")

    @app.get("/app", include_in_schema=False)
    def page():
        return FileResponse(STATIC / "index.html")

    @app.get("/sign-in", include_in_schema=False)
    @app.get("/sign-up", include_in_schema=False)
    @app.get("/join", include_in_schema=False)
    def account_page():
        return FileResponse(STATIC / "account.html")

    @app.get("/company", include_in_schema=False)
    def company_page():
        return FileResponse(STATIC / "company.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
