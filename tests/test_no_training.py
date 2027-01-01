"""The promise to companies: documents never train an AI model and never leave this computer."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

from regulation_rewind import embed
from regulation_rewind.db import owner

TEXT = "Our bandicoot surcharge of 12 dollars follows § 1099.5(b). Bandicoot rules apply."


def model_files():
    files = [p for p in Path(embed.CACHE).rglob("*") if p.is_file()]
    return {
        str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files if "lock" not in p.name
    }


def learned(conn):
    """Everything the search engine learns from text: vocabulary, rarity, index and passages."""
    tables = ("words", "terms", "postings", "passages", "settings")
    return {t: conn.execute(f"SELECT count(*), md5(string_agg(t::text, '|' ORDER BY t::text))"
                            f" FROM {t} t").fetchone() for t in tables}  # fmt: skip


def test_nothing_learns_from_a_company_document(client, company, address):
    who, question = company(), "bandicoot surcharge"
    with owner(address) as conn:
        before = learned(conn)
    files, vector = model_files(), embed.query(question)
    assert any(name.endswith(".onnx") for name in files)
    form = {"title": "Plan", "reviewed": "2021-06-01"}
    upload = {"file": ("p.txt", TEXT.encode())}
    assert client.post("/api/policies", headers=who, data=form, files=upload).status_code == 201
    client.get("/api/search", headers=who, params={"q": question})
    with owner(address) as conn:
        assert learned(conn) == before
    assert model_files() == files
    embed._model.cache_clear()  # load it again from disk
    assert np.array_equal(embed.query(question), vector)


def test_no_text_can_be_sent_to_another_computer(address):
    """In a separate program, because the block cannot be undone."""
    script = f"""
import socket
from fastapi.testclient import TestClient
from regulation_rewind import embed, guard
from regulation_rewind.api import create_app
embed.query("load")
guard.block_outgoing()
for kind, send in ((socket.SOCK_STREAM, lambda s: s.connect(("192.0.2.1", 443))),
                   (socket.SOCK_DGRAM, lambda s: s.sendto(b"x", ("192.0.2.1", 53)))):
    try:
        with socket.socket(socket.AF_INET, kind) as s:
            s.settimeout(1)
            send(s)
        raise SystemExit("it was sent")
    except PermissionError as error:
        assert "blocked" in str(error)
with TestClient(create_app({address!r}), base_url="http://localhost") as client:
    files = {{"file": ("p.txt", {TEXT.encode()!r})}}
    reply = client.post("/api/check", data={{"reviewed": "2021-06-01"}}, files=files)
    assert reply.json()["findings"][0]["status"] == "changed"
print("everything works without a connection")
"""
    environment = os.environ | {"PYTHONPATH": str(Path(__file__).parents[1])}
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, env=environment, timeout=100
    )
    assert "everything works" in done.stdout, done.stdout + done.stderr
