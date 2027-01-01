"""Real PostgreSQL and the real embedding model, on a small made-up regulation."""

import base64
import gzip
import os
import secrets
import uuid
from datetime import date

import psycopg
import pytest
from fastapi.testclient import TestClient

from regulation_rewind import accounts, vault
from regulation_rewind.__main__ import create_company
from regulation_rewind.api import create_app
from regulation_rewind.db import DEFAULT_URL, Database, owner
from regulation_rewind.ecfr import Regulation
from regulation_rewind.ingest import load_regulations

# A throwaway key, so tests never touch the real one.
os.environ["STRATA_ENCRYPTION_KEY"] = base64.b64encode(secrets.token_bytes(32)).decode()
accounts.MEMORY, accounts.PASSES = 1024, 1  # quick password hashes
SERVER = os.environ.get("TEST_DATABASE_SERVER", DEFAULT_URL.rsplit("/", 1)[0])
KEY = "12-1099"
REGULATIONS = {
    KEY: Regulation(12, "1099", "Fees and Calls (Regulation Q)", "Lending", "Reg Q, FCAQ"),
    # The same part number under another title, as with the real 12 and 31 CFR 1010.
    "31-1099": Regulation(31, "1099", "Cash Reports", "Money laundering", "CRX"),
}
NOTICES = {
    KEY: [
        {"title": "Late fee limit raised", "abstract": "Costs went up.", "citation": "84 FR 1",
         "html_url": "https://www.federalregister.gov/d/1", "publication_date": "2019-11-01",
         "effective_on": "2020-01-01"},
    ]
}  # fmt: skip


def rule(number, title, *paragraphs):
    text = "".join(f"<P>{p}</P>" for p in paragraphs)
    return f'<DIV8 N="{number}" TYPE="SECTION"><HEAD>§ {number} {title}</HEAD>{text}</DIV8>'


def regulation(*sections, comments=""):
    if comments:
        comments = (
            '<DIV9 N="Supplement I to Part 1099" TYPE="APPENDIX">'
            f"<HEAD>Supplement I to Part 1099—Official Interpretations</HEAD>{comments}</DIV9>"
        )
    return f'<DIV5 N="1099" TYPE="PART">{"".join(sections)}{comments}</DIV5>'.encode()


FEES = ("1099.5", "Late fees.")
CAP = "(b) <I>Limit.</I> A late fee may not be more than ${} for a missed payment."
SCOPE = "(a) <I>Scope.</I> This section covers a late fee charged by a credit card issuer."
CALLS = rule(
    "1099.7",
    "Telephone calls.",
    "(a) A debt collector must not telephone a consumer before 8 a.m. or after 9 p.m.",
    "(b) A debt collector must stop calling when the consumer asks in writing.",
)
PRIVACY = rule("1099.9", "Privacy.", "(a) A bank must give each customer a privacy notice yearly.")
NOTE = (
    "<HD2>Section 1099.5 Late fees</HD2><HD3>5(b) Limit</HD3>"
    "<P>1. <I>Meaning of missed.</I> A payment is missed when it is {} days late.</P>"
)
SNAPSHOTS = {
    "2017-01-01": regulation(rule(*FEES, SCOPE, CAP.format(25)), PRIVACY, comments=NOTE.format(10)),
    "2020-01-01": regulation(
        rule(*FEES, SCOPE, CAP.format(30)), PRIVACY, CALLS, comments=NOTE.format(10)
    ),
    # The limit goes back to $25, and the calls rule is withdrawn.
    "2022-01-01": regulation(rule(*FEES, SCOPE, CAP.format(25)), PRIVACY, comments=NOTE.format(10)),
    "2024-01-01": regulation(rule(*FEES, SCOPE, CAP.format(25)), PRIVACY, comments=NOTE.format(15)),
}
OTHER_TITLE = {
    "2017-01-01": regulation(
        rule("1099.9", "Records.", "(a) A casino must keep records of large cash payments."),
        rule("1099.80", "Reports.", "(a) A casino must report cash payments above $10,000."),
    )
}


@pytest.fixture(scope="session")
def folder(tmp_path_factory):
    folder = tmp_path_factory.mktemp("ecfr")
    for key, snapshots in {KEY: SNAPSHOTS, "31-1099": OTHER_TITLE}.items():
        (folder / key).mkdir()
        for day, xml in snapshots.items():
            (folder / key / f"{day}.xml.gz").write_bytes(gzip.compress(xml))
    return folder


@pytest.fixture(scope="session")
def address(folder):
    name = f"test_{uuid.uuid4().hex[:12]}"
    try:
        admin = psycopg.connect(f"{SERVER}/postgres", autocommit=True, connect_timeout=3)
    except psycopg.OperationalError:
        if os.environ.get("CI"):
            raise
        pytest.skip("PostgreSQL is not running: docker compose up -d db")
    admin.execute(f"CREATE DATABASE {name}")
    with owner(f"{SERVER}/{name}") as conn:
        load_regulations(conn, folder, REGULATIONS, NOTICES)
        vault.prepare(conn)
        conn.commit()
    yield f"{SERVER}/{name}"
    admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
    admin.close()


@pytest.fixture(scope="session")
def database(address):
    database = Database(address)
    yield database
    database.close()


@pytest.fixture
def conn(database):
    with database.session() as conn:
        yield conn


@pytest.fixture(scope="session")
def client(address):
    app = create_app(address)
    for limit in ("uploads", "wrong_keys", "sign_ins", "sign_ups"):
        getattr(app.state, limit).most = 10_000  # the tests come from one visitor
    with TestClient(app, base_url="http://localhost") as client:
        yield client


@pytest.fixture
def company(address):
    """A new company on each use, so tests cannot affect each other."""

    def new(name="Bank"):
        with owner(address) as conn:
            return {"Authorization": f"Bearer {create_company(conn, name)}"}

    return new


@pytest.fixture
def day():
    return date.fromisoformat
