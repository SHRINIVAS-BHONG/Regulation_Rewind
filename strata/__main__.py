"""Command line: python -m strata serve, or manage companies and their access keys."""

from __future__ import annotations

import argparse
import hashlib
import secrets
import sys
import uuid

from . import vault
from .db import owner


def main() -> None:
    parser = argparse.ArgumentParser(prog="strata")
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
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn

        from .api import create_app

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
        if args.command == "new-key":
            print(new_key(conn, matches[0]))
        elif input(f"Type the name again to delete {args.name}: ") == args.name:
            conn.execute("DELETE FROM organisations WHERE id = %s", matches)
            conn.commit()
            print("Deleted.")


def companies(conn) -> dict[str, str]:
    rows = conn.execute("SELECT id, sealed FROM organisations").fetchall()
    return {r["id"]: vault.unseal(r["id"], "name", r["sealed"]).decode() for r in rows}


def create_company(conn, name: str) -> str:
    vault.prepare(conn)
    org = uuid.uuid4().hex
    sealed = vault.seal(org, "name", name.encode())
    conn.execute("INSERT INTO organisations VALUES (%s, %s)", (org, sealed))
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
