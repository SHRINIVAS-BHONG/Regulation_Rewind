"""What someone could learn or do with a copy of the database, a wrong key, or the network."""

import base64
import json
import secrets

import pytest
from fastapi.testclient import TestClient

from regulation_rewind import private, vault
from regulation_rewind.__main__ import companies, create_company, new_key
from regulation_rewind.api import create_app
from regulation_rewind.db import owner

TEXT = "Our quokka rebate is 40 dollars under § 1099.5(b) at every branch."


def upload(client, who, text=TEXT, title="Wombat plan", reviewed="2021-06-01"):
    form, files = {"title": title, "reviewed": reviewed}, {"file": ("p.txt", text.encode())}
    return client.post("/api/policies", headers=who, data=form, files=files)


def everything(conn) -> str:
    """Every row of every table as text. Byte columns are read as characters, not hex."""
    tables = conn.execute("SELECT tablename AS t FROM pg_tables WHERE schemaname = 'public'")
    rows = [r for t in tables.fetchall() for r in conn.execute(f"SELECT * FROM {t['t']}")]
    return "\n".join(
        v.decode("latin-1") if isinstance(v, bytes) else str(v) for r in rows for v in r.values()
    ).lower()


def test_a_copy_of_the_database_reveals_nothing(client, company, address):
    who = company("Kookaburra Savings")
    assert upload(client, who).status_code == 201
    with owner(address) as conn:
        copy = everything(conn)
        assert "kookaburra savings" in map(str.lower, companies(conn).values())
    assert "late fee" in copy  # the public rules are there, so the search below means something
    for secret in ("quokka", "rebat", "wombat", "kookaburra", who["Authorization"][7:].lower()):
        assert secret not in copy


def test_private_search_still_works(client, company):
    who = company()
    upload(client, who)
    for q in ("quokka", "money back for customers at each branch office", "quokka rebaet"):
        found = client.get("/api/search", headers=who, params={"q": q, "kind": "policy"}).json()
        assert [r["heading"] for r in found["results"]] == ["Wombat plan"], q
    params = {"q": "quokka rebate", "on": "2021-05-31", "kind": "policy"}  # the day before
    assert client.get("/api/search", headers=who, params=params).json()["results"] == []
    params = {"q": "quokka rebate", "kind": "rule"}
    results = client.get("/api/search", headers=who, params=params).json()["results"]
    assert "quokka" not in str(results)
    names = client.get("/api/suggest", headers=who, params={"q": "wombta"}).json()
    assert names[0]["name"] == "Wombat plan"
    assert "Wombat" not in client.get("/api/suggest", params={"q": "wombat"}).text
    policy = client.get("/api/policies", headers=who).json()[0]
    opened = client.get(f"/api/sections/{policy['id']}", headers=who).json()
    assert opened["text"] == TEXT and opened["heading"] == "Wombat plan"


def test_a_private_match_is_weighed_like_a_public_one(conn):
    """The same text gets the same word score, whether it is stored openly or not."""
    from regulation_rewind.ingest import term_weights

    row = conn.execute(
        """SELECT p.id, s.heading || ' ' || p.text AS text FROM passages p
           JOIN sections s ON s.id = p.section_id LIMIT 1"""
    ).fetchone()
    stored = conn.execute("SELECT term, weight FROM postings WHERE passage_id = %s", (row["id"],))
    expected = {r["term"]: pytest.approx(r["weight"]) for r in stored}
    assert term_weights(conn, [row["text"]]) == [expected]


def test_sealed_data_cannot_be_moved_changed_or_opened_with_another_key(monkeypatch):
    sealed = vault.seal("a", "title", b"secret")
    assert vault.unseal("a", "title", sealed) == b"secret"
    assert vault.seal("a", "title", b"secret") != sealed  # equal texts do not look equal
    changed = sealed[:-1] + bytes([sealed[-1] ^ 1])
    for org, place, data in (("b", "title", sealed), ("a", "x", sealed), ("a", "title", changed)):
        with pytest.raises(vault.KeyProblem):
            vault.unseal(org, place, data)
    monkeypatch.setenv("STRATA_ENCRYPTION_KEY", base64.b64encode(secrets.token_bytes(32)).decode())
    with pytest.raises(vault.KeyProblem):
        vault.unseal("a", "title", sealed)


def test_rows_moved_to_another_company_do_not_open(client, company, address):
    victim, thief = company("Victim"), company("Thief")
    policy = upload(client, victim).json()
    with owner(address) as conn:
        ids = {name: org for org, name in companies(conn).items()}
        for table, column in (("sections", "id"), ("versions", "section_id"),
                              ("private_passages", "section_id")):  # fmt: skip
            conn.execute(
                f"UPDATE {table} SET org_id = %s WHERE {column} = %s", (ids["Thief"], policy["id"])
            )
        with pytest.raises(vault.KeyProblem):
            private.load(conn)
        conn.rollback()
    assert client.get("/api/policies", headers=thief).json() == []


def test_the_app_refuses_to_start_with_a_wrong_or_missing_key(address, company, monkeypatch):
    company()
    monkeypatch.setenv("STRATA_KEY_FILE", "does/not/exist")
    for value in (base64.b64encode(secrets.token_bytes(32)).decode(), "", "short", "c2hvcnQ="):
        monkeypatch.setenv("STRATA_ENCRYPTION_KEY", value)
        with pytest.raises(vault.KeyProblem), TestClient(create_app(address)):
            pass
        with owner(address) as conn, pytest.raises(vault.KeyProblem):
            create_company(conn, "Another")  # must not quietly make a second key


def test_a_new_key_stops_the_old_one(client, address):
    with owner(address) as conn:
        old = create_company(conn, "Leaky")
        org = next(org for org, name in companies(conn).items() if name == "Leaky")
        assert upload(client, {"Authorization": f"Bearer {old}"}).status_code == 201
        new = new_key(conn, org)
    assert (
        client.get("/api/policies", headers={"Authorization": f"Bearer {old}"}).status_code == 401
    )
    kept = client.get("/api/policies", headers={"Authorization": f"Bearer {new}"}).json()
    assert [p["title"] for p in kept] == ["Wombat plan"]


def test_guessing_keys_is_stopped(address, company):
    who, wrong = company(), {"Authorization": "Bearer guess"}
    with TestClient(create_app(address), base_url="http://localhost") as client:
        codes = [client.get("/api/policies", headers=wrong).status_code for _ in range(12)]
        assert codes == [401] * 10 + [429] * 2
        assert client.get("/api/policies", headers=who).status_code == 429  # even a right guess
        assert client.get("/api/search", params={"q": "late fee"}).status_code == 200
        client.app.state.wrong_keys.seconds = 0
        assert client.get("/api/policies", headers=who).status_code == 200
        client.app.state.uploads.most = 2
        assert [upload(client, who, title=str(i)).status_code for i in range(3)] == [201, 201, 429]


def test_keys_and_policies_need_a_safe_connection(address, company):
    who = company()
    form, files = {"reviewed": "2021-06-01"}, {"file": ("p.txt", TEXT.encode())}
    app = create_app(address)
    with TestClient(app, base_url="http://strata.example") as client:
        assert client.get("/api/policies", headers=who).status_code == 403
        assert client.post("/api/check", data=form, files=files).status_code == 403
        assert client.get("/api/search", params={"q": "late fee"}).status_code == 200
    with TestClient(app, base_url="https://strata.example") as client:
        reply = client.get("/api/policies", headers=who)
        assert reply.status_code == 200 and "Strict-Transport-Security" in reply.headers


def test_replies_carry_protective_headers(client, company):
    private_reply = client.get("/api/policies", headers=company())
    assert private_reply.headers["Cache-Control"] == "no-store"
    page = client.get("/")
    rules = page.headers["Content-Security-Policy"]
    assert "script-src 'self';" in rules and "frame-ancestors 'none'" in rules
    assert "unsafe" not in rules and "<script>" not in page.text
    assert page.headers["X-Content-Type-Options"] == "nosniff"


def test_errors_do_not_repeat_a_key_or_a_policy(client, company):
    wrong = client.get("/api/policies", headers={"Authorization": "Bearer tapir-key"})
    late = upload(client, company(), reviewed="2999-01-01")
    assert "tapir" not in json.dumps(wrong.json()) and "quokka" not in late.text
