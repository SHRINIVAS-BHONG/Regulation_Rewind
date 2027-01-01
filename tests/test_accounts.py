"""Sign-in, tokens, roles and invitations, tried the way someone would try to get around them."""

import base64
import io
import json
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor

import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.hashes import SHA1
from cryptography.hazmat.primitives.twofactor.totp import TOTP
from fastapi.testclient import TestClient

from regulation_rewind import accounts, vault
from regulation_rewind.__main__ import admin_link, companies, create_company
from regulation_rewind.db import owner

PASSWORD = "correct horse battery staple"


class Browser:
    """One person's browser: its own cookies, and the access token its page holds."""

    def __init__(self, app):
        self.http = TestClient(app, base_url="http://localhost")
        self.token = ""

    def __call__(self, method, path, body=None, **more):
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        reply = self.http.request(method, f"/api{path}", json=body, headers=headers, **more)
        if path.startswith("/auth/") and reply.is_success and reply.content:
            self.token = reply.json().get("access_token", self.token)
        return reply

    @property
    def cookie(self):
        return self.http.cookies.get("strata_refresh")

    def sign_in(self, email, password=PASSWORD, **more):
        return self("POST", "/auth/sign-in", {"email": email, "password": password, **more})

    def upload(self, title="Secret plan"):
        files = {"file": ("p.txt", b"Our wallaby discount follows 12 CFR 1099.9 every year.")}
        headers = {"Authorization": f"Bearer {self.token}"}
        form = {"title": title, "reviewed": "2021-06-01"}
        return self.http.post("/api/policies", headers=headers, data=form, files=files)


@pytest.fixture
def browser(client):
    return lambda: Browser(client.app)


@pytest.fixture
def new_company(browser):
    def new():
        admin = browser()
        admin.email = f"ada.{uuid.uuid4().hex[:8]}@bank.example"
        body = {"company": "Lorikeet Bank", "name": "Ada Admin", "email": admin.email}
        assert admin("POST", "/auth/sign-up", body | {"password": PASSWORD}).status_code == 201
        return admin

    return new


@pytest.fixture
def hire(browser):
    def hire(admin, role):
        email = f"{role}.{uuid.uuid4().hex[:8]}@bank.example"
        link = admin("POST", "/team/invitations", {"email": email, "role": role}).json()
        person = browser()
        person.email = email
        body = {"token": link["token"], "name": f"The {role}", "password": PASSWORD}
        assert person("POST", "/auth/join", body).status_code == 200
        person.id = person("GET", "/me").json()["id"]
        return person

    return hire


def code_for(secret, steps=0):
    return TOTP(base64.b32decode(secret), 6, SHA1(), 30).generate(time.time() + 30 * steps).decode()


def log(admin):
    return [(a["who"], a["what"]) for a in admin("GET", "/activity").json()]


def test_sign_up_sign_in_and_sign_out(new_company, browser):
    admin = new_company()
    me = admin("GET", "/me").json()
    assert (me["company"], me["name"], me["role"]) == ("Lorikeet Bank", "Ada Admin", "admin")
    other = browser()
    assert other.sign_in(admin.email.upper()).status_code == 200  # capitals do not matter
    assert other("GET", "/me").json()["id"] == me["id"]
    token = other.token
    assert other("POST", "/auth/sign-out").status_code == 204 and not other.cookie
    other.token = token
    assert other("GET", "/me").status_code == 401  # the access token has not expired, but is dead
    assert admin("GET", "/me").status_code == 200


def test_the_refresh_token_is_out_of_reach_of_scripts(new_company, client, browser):
    admin, person = new_company(), browser()
    reply = person.sign_in(admin.email)
    cookie = reply.headers["set-cookie"]
    for part in ("HttpOnly", "SameSite=strict", "Path=/api/auth"):
        assert part in cookie
    assert "Max-Age" not in cookie and "refresh" not in reply.text
    assert "Max-Age=604800" in person.sign_in(admin.email, stay=True).headers["set-cookie"]
    secure = TestClient(client.app, base_url="https://strata.example")
    body = {"email": admin.email, "password": PASSWORD}
    assert "Secure" in secure.post("/api/auth/sign-in", json=body).headers["set-cookie"]
    plain = TestClient(client.app, base_url="http://strata.example")
    assert plain.post("/api/auth/sign-in", json=body).status_code == 403


def test_a_stolen_refresh_token_ends_the_sign_in(new_company, browser, monkeypatch):
    admin = new_company()
    stolen = admin.cookie
    assert admin("POST", "/auth/refresh").status_code == 200
    assert admin.cookie != stolen
    monkeypatch.setattr(accounts, "GRACE", accounts.timedelta(0))
    thief = browser()
    thief.http.cookies.set("strata_refresh", stolen, path="/api/auth")
    assert thief("POST", "/auth/refresh").status_code == 401
    # The real owner has to sign in again too. Nobody can tell which of the two is the thief.
    assert admin("GET", "/me").status_code == 401
    assert admin("POST", "/auth/refresh").status_code == 401
    admin.token = ""
    assert admin.sign_in(admin.email).status_code == 200
    assert any("an old sign-in token" in what for _, what in log(admin))


def test_two_tabs_may_refresh_at_the_same_moment(new_company, browser):
    admin = new_company()
    old = admin.cookie
    tabs = [browser() for _ in range(5)]
    for tab in tabs:
        tab.http.cookies.set("strata_refresh", old, path="/api/auth")
    with ThreadPoolExecutor(5) as pool:
        codes = list(pool.map(lambda tab: tab("POST", "/auth/refresh").status_code, tabs))
    assert codes == [200] * 5
    assert sum(tab("GET", "/me").status_code == 200 for tab in tabs) == 5


@pytest.mark.parametrize(("stay", "column", "age", "code"), [
    (False, "used_at", "50 minutes", 200), (False, "used_at", "2 hours", 401),
    (True, "used_at", "6 days", 200), (True, "used_at", "8 days", 401),
    (True, "created_at", "31 days", 401),
])  # fmt: skip
def test_sign_ins_run_out(new_company, address, stay, column, age, code):
    admin = new_company()
    admin.sign_in(admin.email, stay=stay)
    with owner(address) as conn:
        session = admin.cookie.split(".")[0]
        conn.execute(f"UPDATE sessions SET {column} = now() - %s::interval WHERE id = %s",
                     (age, session))  # fmt: skip
        conn.commit()
    assert admin("POST", "/auth/refresh").status_code == code


def test_forged_and_expired_access_tokens_are_refused(new_company, browser):
    admin = new_company()
    claims = accounts.read_access_token(admin.token)
    key = vault.derive("access tokens")
    head, body, _ = admin.token.split(".")
    forged = [
        jwt.encode(claims, b"x" * 32, algorithm="HS256"),
        jwt.encode(claims, None, algorithm="none"),
        jwt.encode(claims, key, algorithm="HS512"),
        jwt.encode(claims | {"exp": int(time.time()) - 1}, key, algorithm="HS256"),
        jwt.encode({k: v for k, v in claims.items() if k != "exp"}, key, algorithm="HS256"),
        jwt.encode(claims | {"aud": "other"}, key, algorithm="HS256"),
        jwt.encode(claims | {"org": "other"}, key, algorithm="HS256"),
        f"{head}.{body}.", "a.b.c",
    ]  # fmt: skip
    person = browser()
    for token in forged:
        person.token = token
        assert person("GET", "/me").status_code == 401, token
    person.token = jwt.encode(claims, key, algorithm="HS256")
    assert person("GET", "/me").status_code == 200  # so the refusals above mean something


def test_sign_in_does_not_tell_which_emails_exist(new_company, browser):
    admin, person = new_company(), browser()
    wrong = person.sign_in(admin.email, "not the password at all")
    unknown = person.sign_in("nobody@bank.example", "not the password at all")
    assert (wrong.status_code, wrong.json()) == (unknown.status_code, unknown.json())
    assert wrong.status_code == 401
    assert ("Ada Admin", "could not sign in") in log(admin)


def test_password_guessing_is_stopped(new_company, client, browser):
    admin, person = new_company(), browser()
    limit = client.app.state.sign_ins
    limit.events.clear()
    limit.most = 5
    try:
        codes = [person.sign_in(admin.email, f"a wrong guess {i}").status_code for i in range(7)]
        assert codes == [401] * 5 + [429] * 2
        assert person.sign_in(admin.email).status_code == 429  # even the right one now
        limit.events.pop("testclient")  # a guesser with a new address still meets the account limit
        assert person.sign_in(admin.email).status_code == 429
        assert admin("GET", "/me").status_code == 200  # people already signed in are not affected
    finally:
        limit.most = 10_000
        limit.events.clear()


@pytest.mark.parametrize(
    "password", ["short", "Password1234", "123456789012", "aaaaaaaaaaaaaaaa", "lorikeetbank1"]
)
def test_weak_passwords_are_refused(browser, password):
    body = {"company": "Lorikeet Bank", "name": "Ada", "email": "weak@bank.example"}
    assert browser()("POST", "/auth/sign-up", body | {"password": password}).status_code == 422


def test_what_each_role_may_do(new_company, hire):
    admin = new_company()
    viewer, editor = hire(admin, "viewer"), hire(admin, "editor")
    assert viewer.upload().status_code == 403
    policy = editor.upload().json()
    assert [p["title"] for p in viewer("GET", "/policies").json()] == ["Secret plan"]
    assert viewer("DELETE", f"/policies/{policy['id']}").status_code == 403
    for person in (viewer, editor):
        for method, path, body in (
            ("GET", "/team", None), ("GET", "/activity", None), ("GET", "/export", None),
            ("POST", "/team/invitations", {"email": "x@y.example", "role": "admin"}),
            ("PATCH", f"/team/{person.id}", {"role": "admin"}),
            ("DELETE", f"/team/{person.id}", None),
            ("POST", f"/team/{person.id}/new-password", None),
            ("POST", "/company/delete", {"password": PASSWORD}),
        ):  # fmt: skip
            assert person(method, path, body).status_code == 403, path
    assert admin("PATCH", f"/team/{viewer.id}", {"role": "editor"}).status_code == 204
    assert viewer.upload("Second").status_code == 201  # at once, without signing in again


def test_removing_someone_works_at_once(new_company, hire):
    admin = new_company()
    editor = hire(admin, "editor")
    assert editor("GET", "/policies").status_code == 200
    assert admin("DELETE", f"/team/{editor.id}").status_code == 204
    assert editor("GET", "/policies").status_code == 401
    assert editor("POST", "/auth/refresh").status_code == 401
    assert editor.sign_in(editor.email).status_code == 401


def test_a_company_always_keeps_an_admin(new_company, hire):
    admin = new_company()
    me = admin("GET", "/me").json()["id"]
    assert admin("DELETE", f"/team/{me}").status_code == 409
    assert admin("PATCH", f"/team/{me}", {"role": "viewer"}).status_code == 409
    second = hire(admin, "admin")
    with ThreadPoolExecutor(2) as pool:  # both leave at the same moment
        a = pool.submit(admin, "PATCH", f"/team/{me}", {"role": "viewer"})
        b = pool.submit(second, "PATCH", f"/team/{second.id}", {"role": "viewer"})
        assert sorted([a.result().status_code, b.result().status_code]) == [204, 409]


def test_an_invitation_works_once_and_only_as_given(new_company, browser):
    admin = new_company()
    body = {"email": "New@Bank.example", "role": "viewer"}
    replaced = admin("POST", "/team/invitations", body).json()["token"]
    token = admin("POST", "/team/invitations", body).json()["token"]
    assert browser()("POST", "/auth/link", {"token": replaced}).status_code == 410
    shown = browser()("POST", "/auth/link", {"token": token}).json()
    assert (shown["company"], shown["email"], shown["role"]) == (
        "Lorikeet Bank", "new@bank.example", "viewer")  # fmt: skip
    # Asking for more than was offered changes nothing.
    join = {"token": token, "name": "Neo", "password": PASSWORD, "role": "admin"}
    weak = browser()("POST", "/auth/join", join | {"password": "short"})
    assert weak.status_code == 422  # and the link still works after a mistake
    people = [browser() for _ in range(4)]
    with ThreadPoolExecutor(4) as pool:
        codes = list(pool.map(lambda p: p("POST", "/auth/join", join).status_code, people))
    assert sorted(codes) == [200, 410, 410, 410]
    joined = people[codes.index(200)]
    assert joined("GET", "/me").json()["role"] == "viewer"
    assert admin("POST", "/team/invitations", body).status_code == 409  # has an account now


def test_companies_cannot_reach_each_others_people(new_company, hire):
    mine, rival = new_company(), new_company()
    person = hire(mine, "viewer")
    invitation = mine("POST", "/team/invitations", {"email": "q@bank.example", "role": "viewer"})
    assert invitation.status_code == 201
    waiting = mine("GET", "/team").json()["invitations"][0]["id"]
    assert len(rival("GET", "/team").json()["people"]) == 1
    assert rival("DELETE", f"/team/{person.id}").status_code == 404
    assert rival("PATCH", f"/team/{person.id}", {"role": "admin"}).status_code == 404
    assert rival("POST", f"/team/{person.id}/new-password").status_code == 404
    assert rival("DELETE", f"/team/invitations/{waiting}").status_code == 404
    assert rival("DELETE", f"/me/sessions/{mine.cookie.split('.')[0]}").status_code == 404
    assert "The viewer" not in rival("GET", "/activity").text
    assert person("GET", "/me").status_code == 200


def test_changing_a_password_signs_out_other_devices(new_company, browser):
    admin, laptop = new_company(), browser()
    laptop.sign_in(admin.email)
    assert len(admin("GET", "/me").json()["sessions"]) == 2
    new = "seven quiet purple tractors"
    body = {"password": "wrong", "new_password": new}
    assert admin("POST", "/me/password", body).status_code == 403
    assert admin("POST", "/me/password", body | {"password": PASSWORD}).status_code == 204
    assert admin("GET", "/me").status_code == 200 and laptop("GET", "/me").status_code == 401
    assert laptop("POST", "/auth/refresh").status_code == 401
    laptop.token = ""
    assert laptop.sign_in(admin.email).status_code == 401
    assert laptop.sign_in(admin.email, new).status_code == 200
    assert admin("DELETE", "/me/sessions").status_code == 204
    assert laptop("GET", "/me").status_code == 401


def test_two_step_sign_in(new_company, browser):
    admin, person = new_company(), browser()
    assert admin("POST", "/me/two-step", {"password": "wrong"}).status_code == 403
    secret = admin("POST", "/me/two-step", {"password": PASSWORD}).json()["secret"]
    assert person.sign_in(admin.email).status_code == 200  # not on until a code proves it
    assert admin("POST", "/me/two-step/confirm", {"code": "000000x"}).status_code == 422
    first = code_for(secret, -1)
    assert admin("POST", "/me/two-step/confirm", {"code": first}).status_code == 204
    person = browser()
    asked = person.sign_in(admin.email)
    assert asked.status_code == 401 and asked.json()["needs_code"]
    assert "needs_code" not in person.sign_in(admin.email, "a wrong password").json()
    assert person.sign_in(admin.email, code="123").status_code == 401
    assert person.sign_in(admin.email, code=first).status_code == 401  # a code works once
    assert person.sign_in(admin.email, code=code_for(secret)).status_code == 200
    assert admin("POST", "/me/two-step/off", {"password": PASSWORD}).status_code == 204
    assert browser().sign_in(admin.email).status_code == 200


def test_a_new_password_link(new_company, hire, browser):
    admin = new_company()
    editor = hire(admin, "editor")
    link = admin("POST", f"/team/{editor.id}/new-password").json()["token"]
    person = browser()
    assert person("POST", "/auth/link", {"token": link}).json()["new_password"]
    new = "seven quiet purple tractors"
    assert person("POST", "/auth/join", {"token": link, "password": new}).status_code == 200
    assert person("GET", "/me").json()["id"] == editor.id
    assert editor("GET", "/me").status_code == 401  # old sign-ins end
    assert browser().sign_in(editor.email).status_code == 401


def test_other_websites_cannot_use_the_cookie(new_company):
    admin = new_company()
    for path in ("refresh", "sign-out"):
        reply = admin.http.post(f"/api/auth/{path}", headers={"Origin": "https://evil.example"})
        assert reply.status_code == 403
    same = admin.http.post("/api/auth/refresh", headers={"Origin": "http://localhost"})
    assert same.status_code == 200


def test_the_log_shows_who_did_what_and_cannot_be_changed(new_company, hire, database):
    admin = new_company()
    editor = hire(admin, "editor")
    policy = editor.upload().json()
    admin("GET", f"/sections/{policy['id']}")
    admin("DELETE", f"/policies/{policy['id']}")
    assert log(admin)[:5] == [
        ("Ada Admin", "deleted a policy"), ("Ada Admin", "opened a policy"),
        ("The editor", "saved a policy"), ("The editor", "joined as editor"),
        ("Ada Admin", "invited an editor"),
    ]  # fmt: skip
    for sql in ("DELETE FROM activity", "UPDATE activity SET at = now()"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), database.session("x") as conn:
            conn.execute(sql)


def test_taking_the_data_out_and_deleting_the_company(new_company, address):
    admin = new_company()
    admin.upload("Fees / 2021: ../../plan")
    data = admin("GET", "/export").content
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        policy = next(n for n in names if n.startswith("policies/"))
        assert ".." not in policy and policy.count("/") == 2
        assert "wallaby" in archive.read(policy).decode()
        assert json.loads(archive.read("people.json"))[0]["email"] == admin.email
        assert "password" not in str(archive.read("people.json"))
    org = accounts.read_access_token(admin.token)["org"]
    assert admin("POST", "/company/delete", {"password": "wrong"}).status_code == 403
    assert admin("POST", "/company/delete", {"password": PASSWORD}).status_code == 204
    assert admin("GET", "/me").status_code == 401
    with owner(address) as conn:
        for table in ("people", "sessions", "invites", "activity", "api_keys", "sections",
                      "versions", "private_passages"):  # fmt: skip
            count = f"SELECT count(*) AS n FROM {table} WHERE org_id = %s"
            assert conn.execute(count, (org,)).fetchone()["n"] == 0, table


def test_a_company_made_on_the_command_line_gets_its_first_admin(address, browser):
    with owner(address) as conn:
        create_company(conn, "Older")
        org = next(org for org, name in companies(conn).items() if name == "Older")
        email = f"{uuid.uuid4().hex[:8]}@older.example"
        token = admin_link(conn, org, email).split("#")[1]
    person = browser()
    body = {"token": token, "name": "Olga", "password": PASSWORD}
    assert person("POST", "/auth/join", body).status_code == 200
    me = person("GET", "/me").json()
    assert (me["company"], me["role"]) == ("Older", "admin")
    with owner(address) as conn:  # the same command helps an admin who is locked out
        token = admin_link(conn, org, email).split("#")[1]
    assert browser()("POST", "/auth/link", {"token": token}).json()["new_password"]


def test_a_copy_of_the_database_reveals_no_people(new_company, hire, address):
    from test_security import everything

    admin = new_company()
    hire(admin, "editor")
    refresh = admin.cookie.split(".")[1]
    with owner(address) as conn:
        copy = everything(conn)
    for secret in ("ada admin", admin.email, "lorikeet", "argon2", refresh.lower(), "joined as"):
        assert secret not in copy


def test_huge_requests_are_refused_before_reading(client):
    reply = client.post("/api/check", content=b"x", headers={"Content-Length": str(10**9)})
    assert reply.status_code == 413
