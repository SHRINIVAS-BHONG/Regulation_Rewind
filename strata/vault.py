"""Encrypt what companies store, so a copied database or backup does not reveal it.

AES-256-GCM, which also detects tampering. One secret, kept outside the database, gives each
company its own key. Every value is tied to its company and place, so a row moved to another
company or policy cannot be opened.

The secret comes from STRATA_ENCRYPTION_KEY, or from the file STRATA_KEY_FILE. Without it,
saved policies cannot be recovered by anyone. Back it up, but not next to the database.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import secrets
from functools import lru_cache
from pathlib import Path

import psycopg
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = b"\x01"  # of this format, so it can change later


class KeyProblem(Exception):
    pass


def _file() -> Path:
    return Path(os.environ.get("STRATA_KEY_FILE", "data/encryption.key"))


@lru_cache
def _read(file: Path) -> str:
    try:
        return file.read_text().strip()
    except FileNotFoundError as error:
        raise KeyProblem(
            "no encryption key: set STRATA_ENCRYPTION_KEY or restore the key file"
        ) from error


def _secret() -> bytes:
    text = os.environ.get("STRATA_ENCRYPTION_KEY") or _read(_file())
    try:
        secret = base64.b64decode(text, validate=True)
    except binascii.Error as error:
        raise KeyProblem("the encryption key is not valid base64") from error
    if len(secret) != 32:
        raise KeyProblem("the encryption key must be 32 bytes")
    return secret


def _derive(purpose: str) -> bytes:
    return hmac.digest(_secret(), purpose.encode(), hashlib.sha256)


def seal(org: str, place: str, data: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    box = AESGCM(_derive(f"encrypt:{org}"))
    return VERSION + nonce + box.encrypt(nonce, data, f"{org}/{place}".encode())


def unseal(org: str, place: str, sealed: bytes) -> bytes:
    if sealed[:1] != VERSION:
        raise KeyProblem("unknown encryption format")
    try:
        box = AESGCM(_derive(f"encrypt:{org}"))
        return box.decrypt(sealed[1:13], sealed[13:], f"{org}/{place}".encode())
    except InvalidTag as error:
        raise KeyProblem("wrong encryption key, or the stored data was changed") from error


def tag(org: str, text: str) -> str:
    """A stand-in for a title: equal titles give equal tags, and a tag reveals nothing."""
    return hmac.digest(_derive(f"tag:{org}"), text.encode(), hashlib.sha256).hex()


def verify(conn: psycopg.Connection) -> None:
    """Refuse to run with a key that cannot open what is already stored."""
    row = conn.execute("SELECT value FROM settings WHERE name = 'key_check'").fetchone()
    if row:
        unseal("", "key_check", base64.b64decode(row["value"]))


def prepare(conn: psycopg.Connection) -> None:
    """Make a key the first time a company is created, and remember which key it was."""
    if conn.execute("SELECT 1 FROM settings WHERE name = 'key_check'").fetchone():
        return verify(conn)
    if not os.environ.get("STRATA_ENCRYPTION_KEY") and not _file().exists():
        _file().parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(_file(), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w") as file:
            file.write(base64.b64encode(secrets.token_bytes(32)).decode())
    check = base64.b64encode(seal("", "key_check", b"ok")).decode()
    conn.execute("INSERT INTO settings VALUES ('key_check', %s)", (check,))
