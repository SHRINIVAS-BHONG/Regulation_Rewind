"""People, sign-ins and roles.

A sign-in gives two tokens. The access token is short-lived, signed, and sent with every
request. The refresh token gets a new one, and lives in a cookie that scripts cannot read.
It changes on every use, so when an old one turns up again, someone has a copy, and that
sign-in is ended for both of them.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
import psycopg
from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.hashes import SHA1
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from cryptography.hazmat.primitives.twofactor.totp import TOTP

from . import vault

ROLES = ["viewer", "editor", "admin"]  # each may do what the ones before it may
ACCESS_SECONDS = 600
LONGEST = timedelta(days=30)  # then sign in again, whatever happens
UNUSED = {True: timedelta(days=7), False: timedelta(hours=1)}  # by "keep me signed in"
GRACE = timedelta(seconds=10)  # two tabs, or a lost reply, may send the token before
INVITE_DAYS = 7
MEMORY, PASSES = 64 * 1024, 3  # Argon2id, as RFC 9106 advises when memory is limited
DEAD_LINK = "This link was used already or has expired. Ask your admin for a new one."
_hashing = threading.Semaphore(4)  # 64 MB each, so a burst cannot use up the memory


class Refused(Exception):
    """Shown to the visitor as it is, so it must not say more than they may know."""

    def __init__(self, message: str, status: int = 400, **extra):
        super().__init__(message)
        self.status, self.extra = status, extra


@dataclass
class Actor:
    org: str
    name: str
    role: str
    person: str | None = None  # None for an access key, used by programs
    session: str | None = None

    def may(self, role: str) -> bool:
        return ROLES.index(self.role) >= ROLES.index(role)


def digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()  # tokens are 256 random bits: fast is fine


# ---- passwords ----


def hash_password(password: str) -> str:
    with _hashing:
        return Argon2id(
            salt=secrets.token_bytes(16), length=32, iterations=PASSES, lanes=1, memory_cost=MEMORY
        ).derive_phc_encoded(password.encode())


def matches(password: str, stored: str) -> bool:
    try:
        with _hashing:
            Argon2id.verify_phc_encoded(password.encode(), stored)
        return True
    except InvalidKey:
        return False


def check_password(password: str, *personal: str) -> None:
    """Long and not obvious. Rules such as "one capital, one digit" mostly give "Password1"."""
    simple = password.lower()
    parts = {w for p in personal for w in re.split(r"[^a-z0-9]+", p.lower()) if len(w) > 3}
    rest = simple
    common = {"password", "qwerty", "letmein", "welcome", "strata", "search"}
    for word in parts | common | {"regulation", "rewind"}:
        rest = rest.replace(word, "")
    rest = re.sub(r"0?123456789?0?|(.)\1{2,}", "", rest)
    if len(password) < 12:
        raise Refused("Use at least 12 characters. A few unrelated words work well.", 422)
    if len(rest) < 8:
        raise Refused("That password is easy to guess. Try a few unrelated words.", 422)


# ---- people ----


def email_tag(email: str) -> str:
    return vault.tag("emails", email)


def clean_email(email: str) -> str:
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s.]{2,}", email):
        raise Refused("That does not look like an email address.", 422)
    return email


def _seal(org: str, person: str, data: dict) -> bytes:
    return vault.seal(org, f"person/{person}", json.dumps(data).encode())


def _open(row: dict) -> dict:
    data = json.loads(vault.unseal(row["org_id"], f"person/{row['id']}", row["sealed"]))
    return {k: row[k] for k in ("id", "org_id", "role", "joined_at")} | data


def find(conn, person: str) -> dict:
    row = conn.execute("SELECT * FROM people WHERE id = %s", (person,)).fetchone()
    if row is None:
        raise Refused("There is no such person in your company.", 404)
    return _open(row)


def team(conn) -> list[dict]:
    rows = [_open(r) for r in conn.execute("SELECT * FROM people ORDER BY joined_at")]
    return [
        {k: p[k] for k in ("id", "name", "email", "role", "joined_at")}
        | {"two_step": bool(p.get("two_step"))}
        for p in rows
    ]


def update(conn, person: dict, **changes) -> None:
    data = {k: person.get(k) for k in ("name", "email", "password", "two_step", "pending")}
    sealed = _seal(person["org_id"], person["id"], data | changes)
    conn.execute("UPDATE people SET sealed = %s WHERE id = %s", (sealed, person["id"]))


def add(conn, org: str, name: str, email: str, password: str, role: str) -> str:
    person = uuid.uuid4().hex
    data = {"name": name, "email": email, "password": hash_password(password)}
    try:
        conn.execute(
            "INSERT INTO people (id, org_id, email_tag, role, sealed) VALUES (%s, %s, %s, %s, %s)",
            (person, org, email_tag(email), role, _seal(org, person, data)),
        )
    except psycopg.errors.UniqueViolation as error:
        raise Refused("This email already has an account. Sign in instead.", 409) from error
    return person


def set_role(conn, org: str, person: str, role: str | None) -> dict:
    """Change someone's role, or remove them with None. A company always keeps an admin."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 1))", (org,))
    found = find(conn, person)
    admins = conn.execute("SELECT count(*) AS n FROM people WHERE role = 'admin'").fetchone()["n"]
    if found["role"] == "admin" and role != "admin" and admins == 1:
        raise Refused("This is the only admin. Make someone else an admin first.", 409)
    if role is None:
        conn.execute("DELETE FROM people WHERE id = %s", (person,))
    else:
        conn.execute("UPDATE people SET role = %s WHERE id = %s", (role, person))
    return found


# ---- the activity log ----


def record(conn, org: str, who: str, what: str, about: str = "") -> None:
    data = json.dumps({"who": who, "what": what, "about": about}).encode()
    sealed = vault.seal(org, "activity", data)
    conn.execute("INSERT INTO activity (org_id, sealed) VALUES (%s, %s)", (org, sealed))


def activity(conn, before: int | None = None, limit: int | None = 50) -> list[dict]:
    rows = conn.execute(
        """SELECT * FROM activity WHERE %(before)s::bigint IS NULL OR id < %(before)s
           ORDER BY id DESC LIMIT %(limit)s""",
        {"before": before, "limit": limit},
    )
    return [
        {"id": r["id"], "at": r["at"]}
        | json.loads(vault.unseal(r["org_id"], "activity", r["sealed"]))
        for r in rows
    ]


# ---- two-step codes, from an authenticator app ----


def code_step(secret: str, code: str) -> int | None:
    """Which 30 seconds the code belongs to. Clocks may differ by one step."""
    totp = TOTP(base64.b32decode(secret), 6, SHA1(), 30)
    now = int(time.time()) // 30
    for step in (now, now - 1, now + 1):
        if hmac.compare_digest(totp.generate(step * 30), code.replace(" ", "").encode()):
            return step
    return None


def use_code(conn, person: str, secret: str, code: str) -> bool:
    step = code_step(secret, code)
    return step is not None and bool(
        conn.execute(
            "UPDATE people SET last_code = %s WHERE id = %s AND last_code < %s",
            (step, person, step),
        ).rowcount
    )


# ---- sessions and tokens ----


def access_token(org: str, person: str, session: str) -> str:
    now = int(time.time())
    claims = {"iss": "strata", "aud": "strata", "sub": person, "org": org, "sid": session,
              "iat": now, "exp": now + ACCESS_SECONDS}  # fmt: skip
    return jwt.encode(claims, vault.derive("access tokens"), algorithm="HS256")


def read_access_token(token: str) -> dict:
    try:
        return jwt.decode(
            token, vault.derive("access tokens"), algorithms=["HS256"], audience="strata",
            issuer="strata", options={"require": ["exp", "iat", "sub", "org", "sid"]},
        )  # fmt: skip
    except jwt.InvalidTokenError as error:
        raise Refused("Please sign in again.", 401) from error


def actor(conn, claims: dict) -> Actor:
    """Looked up on every request, so removing someone works at once, not ten minutes later."""
    row = conn.execute(
        """SELECT p.* FROM people p JOIN sessions s ON s.person_id = p.id
           WHERE p.id = %s AND s.id = %s""",
        (claims["sub"], claims["sid"]),
    ).fetchone()
    if row is None:
        raise Refused("Please sign in again.", 401)
    return Actor(row["org_id"], _open(row)["name"], row["role"], row["id"], claims["sid"])


def start_session(conn, org: str, person: str, stay: bool, device: str) -> dict:
    conn.execute(
        """DELETE FROM sessions WHERE person_id = %s AND (created_at < now() - %s
           OR used_at < now() - CASE WHEN stay THEN %s ELSE %s END)""",
        (person, LONGEST, UNUSED[True], UNUSED[False]),
    )
    session, secret = uuid.uuid4().hex, secrets.token_urlsafe(32)
    conn.execute(
        """INSERT INTO sessions (id, org_id, person_id, token, stay, sealed)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (session, org, person, digest(secret), stay,
         vault.seal(org, f"session/{session}", device.encode())),
    )  # fmt: skip
    return {
        "access_token": access_token(org, person, session),
        "refresh_token": f"{session}.{secret}",
        "stay": stay,
    }


def refresh(database, token: str) -> dict | None:
    """New tokens for a refresh token, or None if it is not good any more."""
    session, _, secret = token.partition(".")
    with database.session() as conn:
        org = conn.execute("SELECT company_for_session(%s) AS org", (session,)).fetchone()["org"]
    if org is None:
        return None
    with database.session(org) as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id = %s FOR UPDATE", (session,)).fetchone()
        if row is None:
            return None
        now, given = datetime.now(UTC), digest(secret)
        old = now - row["created_at"] > LONGEST or now - row["used_at"] > UNUSED[row["stay"]]
        tokens = {"access_token": access_token(org, row["person_id"], session), "stay": row["stay"]}
        if not old and hmac.compare_digest(given, row["token"]):
            fresh = secrets.token_urlsafe(32)
            conn.execute(
                "UPDATE sessions SET token = %s, previous = token, used_at = %s WHERE id = %s",
                (digest(fresh), now, session),
            )
            return tokens | {"refresh_token": f"{session}.{fresh}"}
        if not old and given == row["previous"] and now - row["used_at"] < GRACE:
            return tokens  # the browser already has the newer refresh token
        conn.execute("DELETE FROM sessions WHERE id = %s", (session,))
        if not old:
            who = find(conn, row["person_id"])["name"]
            record(conn, org, who, "was signed out: an old sign-in token was used again")
    return None


def sessions(conn, me: Actor) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM sessions WHERE person_id = %s ORDER BY used_at DESC", (me.person,)
    )
    return [
        {
            "id": r["id"],
            "device": vault.unseal(r["org_id"], f"session/{r['id']}", r["sealed"]).decode(),
            "created_at": r["created_at"],
            "used_at": r["used_at"],
            "current": r["id"] == me.session,
        }
        for r in rows
    ]


def end_sessions(conn, person: str, *, but: str | None = None, only: str | None = None) -> int:
    return conn.execute(
        """DELETE FROM sessions WHERE person_id = %(person)s
           AND (%(but)s::text IS NULL OR id <> %(but)s)
           AND (%(only)s::text IS NULL OR id = %(only)s)""",
        {"person": person, "but": but, "only": only},
    ).rowcount


# ---- invitations and new passwords ----


def invite(conn, org: str, email: str, role: str, person: str | None = None) -> str:
    """A single-use link's token. An earlier link for the same email stops working."""
    for r in invitations(conn):
        if r["email"] == email:
            conn.execute("DELETE FROM invites WHERE id = %s", (r["id"],))
    known = conn.execute("SELECT company_for_email(%s) AS org", (email_tag(email),)).fetchone()
    if person is None and known["org"]:
        raise Refused("There is already an account with this email.", 409)
    invite_id, token = uuid.uuid4().hex, secrets.token_urlsafe(32)
    conn.execute(
        """INSERT INTO invites (id, org_id, person_id, token, role, expires_at, sealed)
           VALUES (%s, %s, %s, %s, %s, now() + %s, %s)""",
        (invite_id, org, person, digest(token), role, timedelta(days=INVITE_DAYS),
         vault.seal(org, f"invite/{invite_id}", email.encode())),
    )  # fmt: skip
    return token


def _invitation(row: dict) -> dict:
    email = vault.unseal(row["org_id"], f"invite/{row['id']}", row["sealed"]).decode()
    return {k: row[k] for k in ("id", "role", "expires_at", "person_id")} | {"email": email}


def invitations(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM invites WHERE expires_at > now() AND org_id = current_setting('strata.org')"
        " ORDER BY expires_at"
    )
    return [_invitation(r) for r in rows]


def open_invite(conn, token: str, *, use: bool = False) -> dict:
    """Taking a link deletes it in the same step, so two people cannot both use it."""
    sql = "SELECT * FROM invites" if not use else "DELETE FROM invites"
    row = conn.execute(
        f"{sql} WHERE token = %s AND expires_at > now(){' RETURNING *' if use else ''}",
        (digest(token),),
    ).fetchone()
    if row is None:
        raise Refused(DEAD_LINK, 410)
    return _invitation(row)


# ---- companies ----


def company_name(conn, org: str) -> str:
    row = conn.execute("SELECT sealed FROM organisations WHERE id = %s", (org,)).fetchone()
    return vault.unseal(org, "name", row["sealed"]).decode()


def new_company(conn, org: str, name: str) -> None:
    sealed = vault.seal(org, "name", name.encode())
    conn.execute("INSERT INTO organisations (id, sealed) VALUES (%s, %s)", (org, sealed))
