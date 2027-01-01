"""Sign-up, sign-in, the team, and a person's own account."""

from __future__ import annotations

import base64
import io
import json
import re
import secrets
import uuid
import zipfile
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import accounts, guard, private
from .accounts import Actor, Refused
from .history import open_version

COOKIE = "strata_refresh"
router = APIRouter(prefix="/api", dependencies=[Depends(guard.require_safe_connection)])
Role = Literal["viewer", "editor", "admin"]
Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
Email = Annotated[str, Field(max_length=254)]
Secret = Annotated[str, Field(max_length=200)]
_decoy: list[str] = []


def signed_in(request: Request, authorization: Annotated[str, Header()] = "") -> Actor | None:
    """Who is asking: a person with an access token, or a program with an access key."""
    if not authorization:
        return None
    guard.require_safe_connection(request)
    token, db = authorization.removeprefix("Bearer ").strip(), request.app.state.db
    if token.count(".") == 2:
        claims = accounts.read_access_token(token)
        with db.session(claims["org"]) as conn:
            return accounts.actor(conn, claims)
    who, wrong_keys = guard.visitor(request), request.app.state.wrong_keys
    if wrong_keys.reached(who):
        raise HTTPException(429, "too many wrong access keys. Try again in a few minutes")
    with db.session() as conn:
        row = conn.execute("SELECT company_for_key(%s) AS org", (accounts.digest(token),))
        org = row.fetchone()["org"]
    if org is None:
        wrong_keys.add(who)
        raise HTTPException(401, "invalid access key")
    return Actor(org, "Access key", "editor")


Visitor = Annotated[Actor | None, Depends(signed_in)]


def needs(role: str, person: bool = False):
    def check(actor: Visitor) -> Actor:
        if actor is None:
            raise HTTPException(401, "please sign in")
        if not actor.may(role) or (person and actor.person is None):
            raise HTTPException(403, "your role does not allow this. Ask an admin of your company")
        return actor

    return Depends(check)


Viewer = Annotated[Actor, needs("viewer")]
Editor = Annotated[Actor, needs("editor")]
Person = Annotated[Actor, needs("viewer", person=True)]
Admin = Annotated[Actor, needs("admin", person=True)]


def same_site(request: Request) -> None:
    """Cookies travel by themselves, so another site could make a browser send ours."""
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, "this request came from another site")


def device(request: Request) -> str:
    agent = request.headers.get("user-agent", "")
    browsers = [("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                ("Chrome/", "Chrome"), ("Safari/", "Safari")]  # fmt: skip
    systems = [("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iPhone"),
               ("iPad", "iPad"), ("Mac OS", "Mac"), ("Linux", "Linux")]  # fmt: skip
    browser = next((name for mark, name in browsers if mark in agent), "A program")
    system = next((name for mark, name in systems if mark in agent), "")
    return f"{browser} on {system}" if system else browser


def reply_with(request: Request, response: Response, tokens: dict) -> dict:
    if "refresh_token" in tokens:
        response.set_cookie(
            COOKIE,
            tokens["refresh_token"],
            # Without an age the browser drops it when it closes.
            max_age=int(accounts.UNUSED[True].total_seconds()) if tokens["stay"] else None,
            path="/api/auth",
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
    return {
        "access_token": tokens["access_token"],
        "expires_in": accounts.ACCESS_SECONDS,
        "stay": tokens["stay"],
    }


def limited(limit: guard.Limit, *who: str) -> None:
    if any(limit.reached(w) for w in who):
        raise Refused("Too many tries. Wait a few minutes and try again.", 429)


class SignUp(BaseModel):
    company: Name
    name: Name
    email: Email
    password: Secret


@router.post("/auth/sign-up", status_code=201, dependencies=[Depends(same_site)])
def sign_up(body: SignUp, request: Request, response: Response):
    """Create a company with its first admin."""
    state, who = request.app.state, guard.visitor(request)
    limited(state.sign_ups, who)
    state.sign_ups.add(who)
    email = accounts.clean_email(body.email)
    accounts.check_password(body.password, body.name, email, body.company)
    org, name = uuid.uuid4().hex, body.name.strip()
    with state.db.session(org) as conn:
        accounts.new_company(conn, org, body.company.strip())
        person = accounts.add(conn, org, name, email, body.password, "admin")
        accounts.record(conn, org, name, "created the company")
        tokens = accounts.start_session(conn, org, person, False, device(request))
    return reply_with(request, response, tokens)


class SignIn(BaseModel):
    email: Email
    password: Secret
    code: Annotated[str, Field(max_length=10)] = ""
    stay: bool = False


@router.post("/auth/sign-in", dependencies=[Depends(same_site)])
def sign_in(body: SignIn, request: Request, response: Response):
    state, who = request.app.state, guard.visitor(request)
    tag = accounts.email_tag(body.email.strip().lower())
    limited(state.sign_ins, who, tag)
    wrong = Refused("The email or password is not right.", 401)

    def failed(error: Refused):
        state.sign_ins.add(who)
        state.sign_ins.add(tag)
        return error

    with state.db.session() as conn:
        org = conn.execute("SELECT company_for_email(%s) AS org", (tag,)).fetchone()["org"]
    if org is None:
        # Take as long as for a real account, so the time does not tell which emails exist.
        if not _decoy:
            _decoy.append(accounts.hash_password(secrets.token_hex()))
        accounts.matches(body.password, _decoy[0])
        raise failed(wrong)
    problem = None
    with state.db.session(org) as conn:
        row = conn.execute("SELECT id FROM people WHERE email_tag = %s", (tag,)).fetchone()
        person = accounts.find(conn, row["id"])
        if not accounts.matches(body.password, person["password"]):
            problem = failed(wrong)
        elif person.get("two_step"):
            if not body.code:
                problem = Refused(
                    "Enter the code from your authenticator app.", 401, needs_code=True
                )
            elif not accounts.use_code(conn, person["id"], person["two_step"], body.code):
                problem = failed(Refused("That code is not right.", 401, needs_code=True))
        if problem is None:
            tokens = accounts.start_session(conn, org, person["id"], body.stay, device(request))
            accounts.record(conn, org, person["name"], "signed in", device(request))
        elif body.code or problem is not None and not problem.extra:
            accounts.record(conn, org, person["name"], "could not sign in", device(request))
    if problem:  # raised here, because an error inside the block would undo the log entry
        raise problem
    return reply_with(request, response, tokens)


@router.post("/auth/refresh", dependencies=[Depends(same_site)])
def refresh(
    request: Request, response: Response, strata_refresh: Annotated[str | None, Cookie()] = None
):
    tokens = accounts.refresh(request.app.state.db, strata_refresh) if strata_refresh else None
    if tokens is None:
        reply = JSONResponse({"detail": "please sign in"}, 401)
        reply.delete_cookie(COOKIE, path="/api/auth")
        return reply
    return reply_with(request, response, tokens)


@router.post("/auth/sign-out", status_code=204, dependencies=[Depends(same_site)])
def sign_out(
    request: Request, response: Response, strata_refresh: Annotated[str | None, Cookie()] = None
):
    response.delete_cookie(COOKIE, path="/api/auth")
    session, _, secret = (strata_refresh or "").partition(".")
    db = request.app.state.db
    with db.session() as conn:
        org = conn.execute("SELECT company_for_session(%s) AS org", (session,)).fetchone()["org"]
    if org:
        with db.session(org) as conn:
            conn.execute(
                "DELETE FROM sessions WHERE id = %s AND %s IN (token, previous)",
                (session, accounts.digest(secret)),
            )


class Link(BaseModel):
    token: Secret


class Join(Link):
    name: Annotated[str, Field(max_length=100)] = ""
    password: Secret


def _company_for_link(request: Request, token: str) -> str:
    with request.app.state.db.session() as conn:
        row = conn.execute("SELECT company_for_invite(%s) AS org", (accounts.digest(token),))
        org = row.fetchone()["org"]
    if org is None:
        raise Refused(accounts.DEAD_LINK, 410)
    return org


@router.post("/auth/link")
def read_link(body: Link, request: Request):
    """What an invitation is for, shown before accepting it."""
    org = _company_for_link(request, body.token)
    with request.app.state.db.session(org) as conn:
        found = accounts.open_invite(conn, body.token)
        return {
            "company": accounts.company_name(conn, org),
            "email": found["email"],
            "role": found["role"],
            "new_password": found["person_id"] is not None,
        }


@router.post("/auth/join", dependencies=[Depends(same_site)])
def join(body: Join, request: Request, response: Response):
    """Accept an invitation, or choose a new password with a link from an admin."""
    org = _company_for_link(request, body.token)
    with request.app.state.db.session(org) as conn:
        found = accounts.open_invite(conn, body.token, use=True)
        if person := found["person_id"]:
            known = accounts.find(conn, person)
            accounts.check_password(body.password, known["name"], known["email"])
            # Two-step sign-in goes too: a lost phone is a common reason for the link.
            hashed = accounts.hash_password(body.password)
            accounts.update(conn, known, password=hashed, two_step=None, pending=None)
            accounts.end_sessions(conn, person)
            name, what = known["name"], "chose a new password with an admin's link"
        else:
            name = body.name.strip()
            if not name:
                raise Refused("Enter your name.", 422)
            accounts.check_password(body.password, name, found["email"])
            person = accounts.add(conn, org, name, found["email"], body.password, found["role"])
            what = f"joined as {found['role']}"
        accounts.record(conn, org, name, what)
        tokens = accounts.start_session(conn, org, person, False, device(request))
    return reply_with(request, response, tokens)


# ---- my own account ----


@router.get("/me")
def me(actor: Person, request: Request):
    with request.app.state.db.session(actor.org) as conn:
        person = accounts.find(conn, actor.person)
        return {
            "id": actor.person,
            "name": person["name"],
            "email": person["email"],
            "role": actor.role,
            "company": accounts.company_name(conn, actor.org),
            "two_step": bool(person.get("two_step")),
            "sessions": accounts.sessions(conn, actor),
        }


class Password(BaseModel):
    password: Secret


class NewPassword(Password):
    new_password: Secret


def confirmed(request: Request, conn, actor: Actor, password: str) -> dict:
    """Ask for the password again before something important, in case a screen was left open."""
    limit = request.app.state.sign_ins
    limited(limit, actor.person)
    person = accounts.find(conn, actor.person)
    if not accounts.matches(password, person["password"]):
        limit.add(actor.person)
        raise Refused("The password is not right.", 403)
    return person


@router.post("/me/password", status_code=204)
def change_password(body: NewPassword, actor: Person, request: Request):
    with request.app.state.db.session(actor.org) as conn:
        person = confirmed(request, conn, actor, body.password)
        accounts.check_password(body.new_password, person["name"], person["email"])
        accounts.update(conn, person, password=accounts.hash_password(body.new_password))
        accounts.end_sessions(conn, actor.person, but=actor.session)
        accounts.record(conn, actor.org, actor.name, "changed their password")


@router.post("/me/two-step")
def start_two_step(body: Password, actor: Person, request: Request):
    """A new secret for an authenticator app. It counts only after a code proves it works."""
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    with request.app.state.db.session(actor.org) as conn:
        person = confirmed(request, conn, actor, body.password)
        accounts.update(conn, person, pending=secret)
    label = f"Regulation%20Rewind:{person['email']}".replace("@", "%40")
    return {
        "secret": secret,
        "address": f"otpauth://totp/{label}?secret={secret}&issuer=Regulation%20Rewind",
    }


class Code(BaseModel):
    code: Annotated[str, Field(max_length=10)]


@router.post("/me/two-step/confirm", status_code=204)
def confirm_two_step(body: Code, actor: Person, request: Request):
    limit = request.app.state.sign_ins
    limited(limit, actor.person)
    with request.app.state.db.session(actor.org) as conn:
        person = accounts.find(conn, actor.person)
        pending = person.get("pending")
        if not pending or not accounts.use_code(conn, actor.person, pending, body.code):
            limit.add(actor.person)
            raise Refused("That code is not right. Check the time on your phone.", 422)
        accounts.update(conn, person, two_step=pending, pending=None)
        accounts.end_sessions(conn, actor.person, but=actor.session)
        accounts.record(conn, actor.org, actor.name, "turned on two-step sign-in")


@router.post("/me/two-step/off", status_code=204)
def stop_two_step(body: Password, actor: Person, request: Request):
    with request.app.state.db.session(actor.org) as conn:
        person = confirmed(request, conn, actor, body.password)
        accounts.update(conn, person, two_step=None, pending=None)
        accounts.record(conn, actor.org, actor.name, "turned off two-step sign-in")


@router.delete("/me/sessions", status_code=204)
def end_other_sessions(actor: Person, request: Request):
    with request.app.state.db.session(actor.org) as conn:
        accounts.end_sessions(conn, actor.person, but=actor.session)
        accounts.record(conn, actor.org, actor.name, "signed out their other devices")


@router.delete("/me/sessions/{session}", status_code=204)
def end_session(session: str, actor: Person, request: Request):
    with request.app.state.db.session(actor.org) as conn:
        if not accounts.end_sessions(conn, actor.person, only=session):
            raise Refused("That device is already signed out.", 404)


# ---- for admins ----


class Invitation(BaseModel):
    email: Email
    role: Role


class NewRole(BaseModel):
    role: Role


@router.get("/team")
def team(actor: Admin, request: Request):
    with request.app.state.db.session(actor.org) as conn:
        return {
            "people": accounts.team(conn),
            "invitations": [i for i in accounts.invitations(conn) if not i["person_id"]],
        }


@router.post("/team/invitations", status_code=201)
def invite(body: Invitation, actor: Admin, request: Request):
    """There is no email service: the admin sends the link in a way they trust."""
    email = accounts.clean_email(body.email)
    with request.app.state.db.session(actor.org) as conn:
        token = accounts.invite(conn, actor.org, email, body.role)
        accounts.record(conn, actor.org, actor.name, f"invited an {body.role}"
                        if body.role != "viewer" else "invited a viewer", email)  # fmt: skip
    return {"token": token, "days": accounts.INVITE_DAYS}


@router.delete("/team/invitations/{invitation}", status_code=204)
def cancel_invitation(invitation: str, actor: Admin, request: Request):
    with request.app.state.db.session(actor.org) as conn:
        if not conn.execute("DELETE FROM invites WHERE id = %s", (invitation,)).rowcount:
            raise Refused("That invitation is already gone.", 404)
        accounts.record(conn, actor.org, actor.name, "cancelled an invitation")


@router.patch("/team/{person}", status_code=204)
def change_role(person: str, body: NewRole, actor: Admin, request: Request):
    with request.app.state.db.session(actor.org) as conn:
        found = accounts.set_role(conn, actor.org, person, body.role)
        what = f"changed a role to {body.role}"
        accounts.record(conn, actor.org, actor.name, what, found["name"])


@router.delete("/team/{person}", status_code=204)
def remove(person: str, actor: Admin, request: Request):
    with request.app.state.db.session(actor.org) as conn:
        found = accounts.set_role(conn, actor.org, person, None)
        accounts.record(conn, actor.org, actor.name, "removed a person", found["name"])


@router.post("/team/{person}/new-password", status_code=201)
def new_password_link(person: str, actor: Admin, request: Request):
    with request.app.state.db.session(actor.org) as conn:
        found = accounts.find(conn, person)
        token = accounts.invite(conn, actor.org, found["email"], found["role"], person)
        accounts.record(conn, actor.org, actor.name, "made a new-password link", found["name"])
    return {"token": token, "days": accounts.INVITE_DAYS}


@router.get("/activity")
def activity(actor: Admin, request: Request, before: int | None = None):
    with request.app.state.db.session(actor.org) as conn:
        return accounts.activity(conn, before)


@router.get("/export")
def export(actor: Admin, request: Request):
    """Everything the company stored, to keep or to take elsewhere."""
    out = io.BytesIO()
    with request.app.state.db.session(actor.org) as conn:
        titles = private.titles(conn)
        rows = conn.execute(
            "SELECT * FROM versions WHERE org_id IS NOT NULL ORDER BY section_id, in_force"
        ).fetchall()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for r in rows:
                name = re.sub(r"[^\w\- ]+", "_", titles[r["section_id"]]).strip()[:80] or "policy"
                path = f"policies/{name} ({r['section_id']})/{r['in_force'].lower}.txt"
                archive.writestr(path, open_version(r))
            for name, data in (
                ("people.json", accounts.team(conn)),
                ("activity.json", accounts.activity(conn, limit=None)),
            ):
                archive.writestr(name, json.dumps(data, default=str, indent=2, ensure_ascii=False))
        accounts.record(conn, actor.org, actor.name, "downloaded all company data")
    return Response(
        out.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="regulation-rewind-export.zip"'},
    )


@router.post("/company/delete", status_code=204)
def delete_company(body: Password, actor: Admin, request: Request):
    """The company, its people, policies, access keys and log. It cannot be undone."""
    with request.app.state.db.session(actor.org) as conn:
        confirmed(request, conn, actor, body.password)
        conn.execute("DELETE FROM organisations WHERE id = %s", (actor.org,))
