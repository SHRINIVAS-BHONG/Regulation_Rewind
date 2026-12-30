"""Command line: python -m strata serve | create-company NAME"""

from __future__ import annotations

import argparse
import hashlib
import secrets
import uuid

from .db import owner


def main() -> None:
    parser = argparse.ArgumentParser(prog="strata")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="start the web app")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8020)
    company = commands.add_parser("create-company", help="register a company, print its key once")
    company.add_argument("name")
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(), host=args.host, port=args.port)
    else:
        with owner() as conn:
            print(create_company(conn, args.name))


def create_company(conn, name: str) -> str:
    key, org = secrets.token_urlsafe(32), uuid.uuid4().hex
    conn.execute("INSERT INTO organisations VALUES (%s, %s)", (org, name))
    conn.execute(
        "INSERT INTO api_keys (sha256, org_id) VALUES (%s, %s)",
        (hashlib.sha256(key.encode()).digest(), org),  # 256 random bits: a fast hash is enough
    )
    conn.commit()
    return key


if __name__ == "__main__":
    main()
