from datetime import date

import pytest

from regulation_rewind.ask import ask, citations, named, suggest
from regulation_rewind.spelling import correct, distance

NOW = date(2021, 1, 1)


@pytest.mark.parametrize(
    ("a", "b", "n"),
    [("late", "late", 0), ("lat", "late", 1), ("lste", "late", 1), ("laet", "late", 1),
     ("", "late", 4), ("privcay", "privacy", 1), ("kitten", "sitting", 3)],
)  # fmt: skip
def test_letters_apart(a, b, n):
    assert distance(a, b) == distance(b, a) == n


def test_misspelled_words_are_corrected(conn):
    assert correct(conn, "Colector telephne CONSUMRE") == "Collector telephone CONSUMER"
    for right in ("pizza and guitar", "late fee", "xq zzzzzzzz", "§ 1099.5(b)", "日本語"):
        assert correct(conn, right) == right


def test_a_misspelled_question_finds_the_rule_and_says_so(conn):
    answer = ask(conn, "debt colector telephne hours", NOW)
    assert answer["corrected"] and answer["searched_for"] == "debt collector telephone hours"
    assert answer["results"][0].number == "1099.7"
    kept = ask(conn, "debt colector telephne hours", NOW, exact=True)
    assert not kept["corrected"] and kept["searched_for"] == "debt colector telephne hours"


def test_words_from_a_companys_policy_are_not_corrected_away(client, company):
    who = company()
    form = {"title": "Plan", "reviewed": "2021-01-01"}
    text = b"The privacee programme covers every customer of the bank."
    client.post("/api/policies", headers=who, data=form, files={"file": ("a.txt", text)})
    q = {"q": "privacee programme"}
    assert not client.get("/api/search", headers=who, params=q).json()["corrected"]
    assert client.get("/api/search", params=q).json()["corrected"]  # others learn nothing


@pytest.mark.parametrize("q", ["what", "the of and", "?!", "a b c"])
def test_too_little_to_search_for(conn, q):
    answer = ask(conn, q, NOW)
    assert answer["match"] == "none" and answer["results"] == []


def test_a_question_about_something_else_is_admitted(conn):
    for q in ("pizza recipe", "asdfgh qwerty", "cricket score"):
        assert ask(conn, q, NOW)["match"] == "weak", q
    assert ask(conn, "When may a debt collector telephone a consumer?", NOW)["match"] == "good"


def test_a_rule_number_goes_straight_to_the_rule(conn):
    for q in ("1099.5", "§ 1099.5(b)", "12 CFR 1099.5"):
        found = [(h.kind, h.number) for h in ask(conn, q, NOW)["results"]]
        assert found == [("rule", "1099.5"), ("commentary", "1099.5")], q
    assert "$30" in ask(conn, "§ 1099.5(b)", NOW)["results"][0].text
    mixed = ask(conn, "privacy notice, not § 1099.5", NOW)["results"]
    assert mixed[0].number == "1099.5" and any(h.number == "1099.9" for h in mixed)


def test_a_rule_number_from_another_time_says_so(conn):
    answer = ask(conn, "1099.7", date(2023, 1, 1))
    assert answer["results"] == [] and answer["not_in_force_on_this_date"].number == "1099.7"
    assert ask(conn, "§ 1099.44", NOW)["match"] == "weak"  # never existed


def test_a_number_shared_by_two_titles(conn):
    assert {h.regulation for h in ask(conn, "§ 1099.9", NOW)["results"]} == {"12-1099", "31-1099"}
    assert {h.regulation for h in ask(conn, "31 CFR 1099.9", NOW)["results"]} == {"31-1099"}


def test_ordinary_numbers_are_not_rule_numbers(conn):
    assert citations(conn, "It costs $1099.50, or 21099.5 in all, on page 11099.55.") == []
    assert len(citations(conn, "Sections 1099.5(b) and 1099.7, and § 1099.5(b) again.")) == 2


@pytest.mark.parametrize(
    "q", ["Regulation Q", "reg q", "FCAQ", "fees and calls", "Fees and Calls (Regulation Q)"]
)
def test_a_regulations_name_offers_to_browse_it(conn, q):
    answer = ask(conn, q, NOW)
    assert answer["match"] == "name" and [r["key"] for r in answer["regulations"]] == ["12-1099"]


def test_a_named_regulation_limits_the_search(conn):
    answer = ask(conn, "CRX rules for a customer payment", NOW)
    assert answer["only_in_named"] and {h.regulation for h in answer["results"]} == {"31-1099"}
    wide = ask(conn, "CRX rules for a customer payment", NOW, everywhere=True)
    assert len({h.regulation for h in wide["results"]}) == 2
    assert named(conn, "The crxs and a reg quota")[0] == []  # whole words only


def test_suggestions_survive_misspelling(conn, client, company):
    expected = {
        "telephon cals": "§ 1099.7 Telephone calls.",
        "Regulaton Q": "Fees and Calls (Regulation Q)",
        "1099.8": "§ 1099.80 Reports.",
    }
    for typed, name in expected.items():
        assert suggest(conn, typed)[0]["name"] == name, typed
    assert suggest(conn, "%_\\") == []
    who = company()
    form = {"title": "Walrus handbook", "reviewed": "2021-01-01"}
    text = b"This is the handbook about looking after walruses."
    client.post("/api/policies", headers=who, data=form, files={"file": ("a.txt", text)})
    q = {"q": "walrus handbok"}
    assert client.get("/api/suggest", headers=who, params=q).json()[0]["name"] == "Walrus handbook"
    assert client.get("/api/suggest", params=q).json() == []
