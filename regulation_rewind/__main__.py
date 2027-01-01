"""Command line: python -m regulation_rewind serve, or manage companies and their access keys."""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import sys
import uuid

from . import accounts, vault
from .db import owner


def main() -> None:
    parser = argparse.ArgumentParser(prog="regulation_rewind")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="start the web app")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8020)
    commands.add_parser("list-companies", help="show the companies")
    for name, text in {
        "create-company": "register a company, print its key once",
        "new-key": "replace a lost or leaked key; the old one stops working at once",
        "delete-company": "delete a company and everything it saved",
    }.items():
        commands.add_parser(name, help=text).add_argument("name")
    link = commands.add_parser(
        "admin-link", help="a link to join a company as admin, or to replace a lost password"
    )
    link.add_argument("name")
    link.add_argument("email")
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn

        from . import embed, guard
        from .api import create_app

        with owner() as conn:  # creates missing tables and, the first time, the encryption key
            vault.prepare(conn)
            conn.commit()
        embed.query("load the model")  # the first time, this downloads it
        guard.block_outgoing()
        # No access log: it would write down everyone's questions.
        uvicorn.run(create_app(), host=args.host, port=args.port, access_log=False)
        return
    with owner() as conn:
        if args.command == "list-companies":
            print("\n".join(sorted(companies(conn).values())))
            return
        if args.command == "create-company":
            if args.name in companies(conn).values():
                sys.exit("a company with this name exists. For a new key use new-key")
            print(create_company(conn, args.name))
            return
        matches = [org for org, name in companies(conn).items() if name == args.name]
        if len(matches) != 1:
            sys.exit(f"{len(matches)} companies have this name")
        if args.command == "admin-link":
            print(admin_link(conn, matches[0], args.email))
        elif args.command == "new-key":
            print(new_key(conn, matches[0]))
        elif input(f"Type the name again to delete {args.name}: ") == args.name:
            conn.execute("DELETE FROM organisations WHERE id = %s", matches)
            conn.commit()
            print("Deleted.")


def companies(conn) -> dict[str, str]:
    rows = conn.execute("SELECT id, sealed FROM organisations").fetchall()
    return {r["id"]: vault.unseal(r["id"], "name", r["sealed"]).decode() for r in rows}


def admin_link(conn, org: str, email: str) -> str:
    """For the first admin of a company made here, or an admin who is locked out."""
    email = accounts.clean_email(email)
    conn.execute("SELECT set_config('strata.org', %s, true)", (org,))
    row = conn.execute(
        "SELECT id, org_id FROM people WHERE email_tag = %s", (accounts.email_tag(email),)
    ).fetchone()
    if row and row["org_id"] != org:
        sys.exit("this email belongs to another company")
    token = accounts.invite(conn, org, email, "admin", row and row["id"])
    conn.commit()
    return f"{os.environ.get('STRATA_URL', 'http://127.0.0.1:8020')}/join#{token}"


def create_company(conn, name: str) -> str:
    vault.prepare(conn)
    org = uuid.uuid4().hex
    accounts.new_company(conn, org, name)
    return new_key(conn, org)


def new_key(conn, org: str) -> str:
    key = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM api_keys WHERE org_id = %s", (org,))
    conn.execute(
        "INSERT INTO api_keys (sha256, org_id) VALUES (%s, %s)",
        (hashlib.sha256(key.encode()).digest(), org),  # 256 random bits: a fast hash is enough
    )
    conn.commit()
    return key


if __name__ == "__main__":
    main()
