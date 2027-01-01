import io
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import psycopg
import pytest
from docx import Document
from fastapi.testclient import TestClient

from regulation_rewind import embed
from regulation_rewind.api import create_app
from regulation_rewind.db import owner
from regulation_rewind.policies import BadFile, read_file

POLICY = """Our late fee is $30, as § 1099.5(b) allows.

We call between 8 a.m. and 9 p.m. only. See 12 CFR 1099.7(a).

We send a yearly privacy notice under 12 CFR 1099.9.

The scope is in § 1099.5(a). An old memo mentions § 1099.44."""


def upload(client, who, text=POLICY, reviewed="2021-06-01", title="Collections", name="p.txt"):
    data = text if isinstance(text, bytes) else text.encode()
    form = {"title": title, "reviewed": reviewed}
    return client.post("/api/policies", headers=who, data=form, files={"file": (name, data)})


def statuses(report):
    return {f["citation"]: f["status"] for f in report["findings"]}


def test_finds_exactly_the_outdated_citations(client, company):
    report = upload(client, company()).json()
    assert statuses(report) == {
        "§ 1099.5(b)": "changed",  # $30 then, $25 now
        "§ 1099.7(a)": "removed",
        "§ 1099.9": "current",
        "§ 1099.5(a)": "current",  # paragraph (b) changed, but this one did not
        "§ 1099.44": "not_found",
    }
    assert report["needs_review"]


def test_commentary_changes_are_reported_separately(client, company):
    report = upload(
        client, company(), "Our late fee follows § 1099.5(b) at all times.", "2023-01-01"
    )
    assert statuses(report.json()) == {"§ 1099.5(b)": "commentary_changed"}
    opened = client.get(f"/api/sections/{report.json()['findings'][0]['section_id']}").json()
    assert opened["kind"] == "commentary"


def test_rule_that_came_and_went_since_the_review(client, company):
    report = upload(
        client, company(), "We follow the calling hours of § 1099.7 already.", "2019-01-01"
    )
    assert statuses(report.json()) == {"§ 1099.7": "removed"}


def test_a_new_version_replaces_the_old_and_keeps_history(client, company):
    who = company()
    first = upload(client, who).json()
    second = upload(client, who, "The late fee is now $25 under § 1099.5(b).", "2025-01-01").json()
    assert second["id"] == first["id"] and not second["needs_review"]
    for day, amount in (("2022-01-01", "$30"), ("2025-06-01", "$25")):
        found = client.get(
            "/api/search", headers=who, params={"q": "our late fee", "on": day, "kind": "policy"}
        ).json()["results"]
        assert len(found) == 1 and amount in found[0]["text"]
    assert upload(client, who, reviewed="2024-01-01").status_code == 409


def test_parallel_uploads_of_one_title_take_turns(client, company):
    who = company()
    with ThreadPoolExecutor(6) as pool:
        codes = list(pool.map(lambda _: upload(client, who).status_code, range(6)))
    assert sorted(codes) == [201, 409, 409, 409, 409, 409]


def test_companies_cannot_see_or_change_each_other(client, company):
    mine, rival = company("Mine"), company("Rival")
    policy = upload(client, mine, "Our secret zebra discount follows 12 CFR 1099.9 rules.").json()
    q = {"q": "secret zebra discount"}
    assert any(
        r["kind"] == "policy"
        for r in client.get("/api/search", headers=mine, params=q).json()["results"]
    )
    for who in (rival, {}):
        results = client.get("/api/search", headers=who, params=q).json()["results"]
        assert "zebra" not in str(results)
        assert client.get(f"/api/sections/{policy['id']}", headers=who).status_code == 404
        compare = {"before": "2021-06-01", "after": "2025-01-01"}
        url = f"/api/sections/{policy['id']}/compare"
        assert client.get(url, headers=who, params=compare).status_code == 404
    assert client.get("/api/policies", headers=rival).json() == []
    assert client.delete(f"/api/policies/{policy['id']}", headers=rival).status_code == 404
    assert len(client.get("/api/policies", headers=mine).json()) == 1


def test_the_database_hides_rows_even_if_our_code_forgets_to(client, company, database):
    upload(client, company(), "Our secret walrus plan follows 12 CFR 1099.9 rules.")
    with database.session("somebody-else") as conn:
        assert conn.execute("SELECT * FROM organisations").fetchall() == []
        for table in ("sections", "versions", "private_passages"):
            count = f"SELECT count(*) AS n FROM {table} WHERE org_id IS NOT NULL"
            assert conn.execute(count).fetchone()["n"] == 0
        for table in ("sections", "versions", "private_passages"):
            assert conn.execute(f"DELETE FROM {table}").rowcount == 0  # no WHERE


@pytest.mark.parametrize(
    "sql",
    ["INSERT INTO sections (kind, regulation, number, heading) VALUES ('rule', '12-1099', '1', '')",
     "INSERT INTO organisations VALUES ('y', 'y')", "DELETE FROM api_keys", "DROP TABLE passages",
     "UPDATE organisations SET sealed = 'x'", "SELECT * FROM api_keys",
     "UPDATE passages SET text = 'x'",
     "UPDATE settings SET value = 'x'"],
)  # fmt: skip
def test_the_web_app_cannot_change_regulations_or_keys(database, sql):
    with pytest.raises(psycopg.errors.InsufficientPrivilege), database.session("x") as conn:
        conn.execute(sql)


def test_the_company_does_not_stick_to_a_connection(database):
    with database.session("a-company"):
        pass
    for _ in range(10):
        with database.pool.connection() as conn:  # without our code setting it again
            assert conn.execute("SELECT current_setting('strata.org') AS o").fetchone()["o"] == ""


def test_deleting_a_policy_removes_everything(client, company, address):
    who = company()
    policy = upload(client, who, "An xylophonic promise under 12 CFR 1099.9 of the rules.").json()
    assert client.delete(f"/api/policies/{policy['id']}", headers=who).status_code == 204
    with owner(address) as conn:
        for table in ("versions", "private_passages"):
            count = f"SELECT count(*) AS n FROM {table} WHERE section_id = %s"
            assert conn.execute(count, (policy["id"],)).fetchone()["n"] == 0


def word_file(*paragraphs):
    document, out = Document(), io.BytesIO()
    for p in paragraphs:
        document.add_paragraph(p)
    table = document.add_table(1, 2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Fee", "§ 1099.5(b)"
    document.save(out)
    return out.getvalue()


def pdf_file(text=""):
    stream = f"BT /F1 12 Tf 40 700 Td ({text}) Tj ET".encode()
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj" % i + body + b"endobj\n"
    start = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % start


def test_reads_word_and_pdf_files():
    assert read_file("a.docx", word_file("Our late fee is thirty dollars.")) == [
        "Our late fee is thirty dollars.", "Fee | § 1099.5(b)",
    ]  # fmt: skip
    assert read_file("a.PDF", pdf_file("The fee limit is in 1099.5 as amended.")) == [
        "The fee limit is in 1099.5 as amended."
    ]


def bomb():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"0" * (60 * 1024 * 1024))
    return out.getvalue()


@pytest.mark.parametrize(
    ("name", "data", "reason"),
    [("scan.pdf", pdf_file(), "OCR"), ("fake.pdf", b"not a pdf at all", "damaged"),
     ("fake.docx", b"PK nonsense", "damaged"), ("bomb.docx", bomb(), "expands"),
     ("a.exe", b"MZ", "use a PDF"), ("a.txt", b"\xff\xfe\x00bad", "UTF-8"),
     ("empty.txt", b"", "no text"), ("big.txt", b"a " * 3_000_000, "5 MB")],
)  # fmt: skip
def test_bad_files_get_a_clear_reason(name, data, reason):
    with pytest.raises(BadFile, match=reason):
        read_file(name, data)


def test_keys_are_required_and_checked(client, company):
    assert upload(client, {}).status_code == 401
    wrong = {"Authorization": "Bearer nope"}
    assert upload(client, wrong).status_code == 401
    assert client.get("/api/search", headers=wrong, params={"q": "fees"}).status_code == 401
    assert client.get("/api/search", params={"q": "fees"}).status_code == 200


def test_bad_requests_are_refused(client, company):
    assert client.get("/api/search", params={"q": "x"}).status_code == 422
    assert client.get("/api/search", params={"q": "fees", "on": "2020-13-01"}).status_code == 422
    assert upload(client, company(), reviewed="2999-01-01").status_code == 422
    assert client.get("/api/sections/999999").status_code == 404


def test_section_history_and_changes(client):
    fee = client.get("/api/search", params={"q": "late fee limit", "kind": "rule"}).json()[
        "results"
    ][0]
    section = client.get(f"/api/sections/{fee['section_id']}", params={"on": "2021-01-01"}).json()
    assert "$30" in section["text"] and len(section["versions"]) == 3
    parts = client.get(
        f"/api/sections/{fee['section_id']}/compare",
        params={"before": "2019-01-01", "after": "2021-01-01"},
    ).json()["paragraphs"]
    changed = [p for p in parts if any(op != "same" for op, _ in p)]
    assert [[op, t.strip()] for op, t in changed[0] if op != "same"] == [
        ["removed", "$25"],
        ["added", "$30"],
    ]
    # From 2019 to 2023 the fee rule went up and came back, so nothing differs.
    params = {"after": "2019-01-01", "until": "2023-01-01"}
    assert client.get("/api/changes", params=params).json() == []
    params["until"] = "2021-01-01"
    found = client.get("/api/changes", params=params).json()
    assert {(c["number"], c["what"]) for c in found} == {("1099.5", "changed"), ("1099.7", "added")}


def test_health_page_and_wrong_model(client, address, monkeypatch):
    about = client.get("/api/about").json()
    assert about["change_dates"][0] == "2017-01-01"
    assert "Regulation Rewind" in client.get("/").text
    assert "1024.35" in client.get("/api/sample").text
    monkeypatch.setattr(embed, "MODEL", "another/model")
    with pytest.raises(Exception, match="built with"), TestClient(create_app(address)):
        pass


def test_today_is_the_default(client):
    found = client.get("/api/search", params={"q": "privacy notice"}).json()
    assert found["on"] == date.today().isoformat()


def test_a_number_in_two_titles_needs_the_title(client):
    def check(text):
        form = {"reviewed": "2021-06-01"}
        files = {"file": ("Cash rules.txt", text.encode())}
        return client.post("/api/check", data=form, files=files).json()

    unclear = check("We keep every record that § 1099.9 asks for.")
    assert statuses(unclear) == {"§ 1099.9": "unclear"} and unclear["needs_review"]
    for title, name in ((12, "Fees and Calls (Regulation Q)"), (31, "Cash Reports")):
        clear = check(f"We keep every record that {title} CFR 1099.9 asks for.")
        assert statuses(clear) == {"§ 1099.9": "current"}
        assert clear["findings"][0]["regulation"] == name
    # Only one of the two has a section 80, and title 45 is not covered at all.
    assert statuses(check("We send the reports in § 1099.80 on time.")) == {"§ 1099.80": "current"}
    assert statuses(check("The rule in 45 CFR 1099.80 is not covered here.")) == {}


def test_checking_without_a_key_saves_nothing(client, address):
    count = "SELECT count(*) AS n FROM sections WHERE kind = 'policy'"
    with owner(address) as conn:
        before = conn.execute(count).fetchone()["n"]
    form, files = {"reviewed": "2021-06-01"}, {"file": ("My policy.txt", POLICY.encode())}
    report = client.post("/api/check", data=form, files=files).json()
    assert report["title"] == "My policy" and statuses(report)["§ 1099.5(b)"] == "changed"
    with owner(address) as conn:
        assert conn.execute(count).fetchone()["n"] == before
    late = client.post("/api/check", data={"reviewed": "2999-01-01"}, files=files)
    assert late.status_code == 422


def test_reasons_for_a_change_come_with_the_version(client):
    fee = client.get("/api/search", params={"q": "§ 1099.5", "on": "2021-01-01"}).json()["results"]
    versions = client.get(f"/api/sections/{fee[0]['section_id']}").json()["versions"]
    assert [[n["name"] for n in v["notices"]] for v in versions] == [
        [], ["Late fee limit raised"], []
    ]  # fmt: skip


def test_browsing_a_regulation(client):
    listed = {r["key"]: r["sections"] for r in client.get("/api/regulations").json()}
    assert listed == {"12-1099": 3, "31-1099": 2}
    for day, numbers in (("2018-01-01", ["1099.5", "1099.9"]),
                         ("2021-01-01", ["1099.5", "1099.7", "1099.9"])):  # fmt: skip
        rules = client.get("/api/regulations/12-1099", params={"on": day}).json()["rules"]
        assert sorted(r["number"] for r in rules) == numbers
    assert client.get("/api/regulations/99-1").status_code == 404


def test_a_link_finds_a_rule_by_name(client):
    rule = {"regulation": "12-1099", "kind": "rule", "number": "1099.5"}
    found = client.get("/api/find", params=rule).json()
    assert found["changed"] == "2022-01-01"
    opened = client.get(f"/api/sections/{found['id']}").json()
    assert (opened["key"], opened["number"]) == ("12-1099", "1099.5")
    other = client.get("/api/find", params=rule | {"regulation": "31-1099"})
    assert other.status_code == 404
    policy = client.get("/api/find", params=rule | {"kind": "policy", "number": "Collections"})
    assert policy.status_code == 404
