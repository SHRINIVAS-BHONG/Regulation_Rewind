"""Measure what `ask` adds: spelling correction, and admitting that nothing matches.

Spelling: the test questions from evaluate.py, with three words of each misspelled by a
program. Nothing matches: everyday questions written for this project by its
author, so treat those numbers as a rough guide.

Run: python -m regulation_rewind.typed_questions
"""

from __future__ import annotations

import json
import random
import re
import string
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import ask, embed, spelling
from .db import Database
from .evaluate import TODAY, build, score
from .search import search

# These chose the cutoff.
COVERED = """When can a debt collector call me? | late fee limit credit card
how long do I have to dispute a credit report error | escrow account rules
can a bank charge me for unauthorized debit card use | what happens if my card is stolen
rules for remittance transfers | overdraft fee opt in | appraisal copy before closing
can lender ask if I am married | adverse action notice timing | mortgage servicer must fix errors
force placed insurance | kickbacks for referrals | loan estimate deadline
right to cancel home loan | reverse mortgage disclosure | gift card expiry
privacy notice to customers | opt out of sharing my data | children under 13 parental consent
do not call list | robocalls prerecorded message | encrypt customer information
security incident notify FTC | patient access to medical records
who can see my health information | breach of health records notice
business associate contract | cash transactions over 10000 | suspicious activity
identify beneficial owner | know your customer | travel rule wire transfers
identity theft red flags | payday loan limit | car lease early termination
interest on savings account disclosure | student loan disclosure
credit card for people under 21
Can patients get a copy of their medical records?
Can my doctor share my records with my family?
How soon must patients be told about a data breach?
Do hospitals have to train staff on privacy?
What happens if a company loses my health data?
Can my bank sell my personal information?
How long does the bank have to refund a stolen payment?
Who pays if someone uses my debit card without permission?
Can a collector text me at night?
Can a debt collector tell my boss what I owe?
How do I stop a collector from contacting me?
Can a lender turn me down because of my age?
Does the lender have to tell me why I was rejected?
How do I fix a mistake on my credit report?
Who is allowed to look at my credit report?
Can my mortgage company start foreclosure while I apply for help?
How long do I have to change my mind after signing a loan?
What must a lender show me before I sign a mortgage?
How much can a credit card charge for paying late?
Can a gift card run out?
Do apps need permission from parents to collect data from kids?
When can telemarketers call my home?
Does a bank need to check who I am when I open an account?
When does a bank have to report strange behaviour?
Which companies must report who owns them?
How long must a bank keep its records?
Does a car dealer need a security plan for customer data?
What do I get told when I lease a car?
What does APY mean on my savings account?
Can I send money abroad and cancel it?"""
NOT_COVERED = """pizza recipe | best football team | how to fix a flat tyre | weather tomorrow
capital of France | python list comprehension | how tall is Mount Everest
speed limit on motorways | drone flying rules | how to train a puppy | minimum wage
maternity leave | building permit for a fence | asthma treatment | vaccines for travel
cheap flights to Delhi | who won the world cup | chocolate cake ingredients
copyright on music | how to grow tomatoes | visa for students | chemistry of water
tax return deadline | speeding ticket fine | fishing licence | food allergy labels
fire exits in offices | parking permit | marriage certificate | gun licence | cricket score
learn guitar chords | photosynthesis | laptop battery life | movie tickets
marathon training plan | the moon landing | dog breeds | yoga for beginners | asdfgh qwerty
How do I renew my passport?
What is the best way to lose weight?
Can my landlord raise the rent?
How many days off do I get at work?
Can my neighbour build a wall next to my house?
Do I need a licence to sell food?
How do I fix a leaking tap?
What time does the train leave?
Can I bring my dog on a plane?
How long should I boil an egg?
Which phone has the best camera?
Do I have to wear a seat belt in the back?
How much sugar is in a banana?
Who wrote Romeo and Juliet?
Can I park in front of a fire hydrant?
How do I learn to swim?
What should I plant in spring?
Is it going to rain at the weekend?
How do vaccines work?
Can my school search my bag?
What is the speed of light?
How do I get a divorce?
Can I vote if I moved last month?
How much does it cost to adopt a cat?
What is the legal age to drink?
How do I register a trademark?
Do I need planning permission for a shed?
How do I change a car battery?
What are the rules of chess?
Can my boss fire me for being ill?"""
# These were written after the cutoff was fixed, and only measure it.
NEW_COVERED = """Can a creditor ask if I plan to have children?
How do I block collection emails?
Is my bank allowed to charge overdraft fees on ATM withdrawals?
What must be on my monthly mortgage bill?
Can I see the appraisal of my house?
How do I opt out of prescreened credit offers?
Who has to appoint someone in charge of information security?
How long do I have to report a lost debit card?
Can a payday lender keep trying to take money from my account?
What information does a bank collect for customer identification?
Can a hospital use my records for research?
When must a health app tell me about a breach?
Are recorded sales calls legal?
How are closing costs disclosed?
Can my credit card interest rate go up?
Do I have to be told when my loan is sold?
What counts as protected health information?
Can parents delete data collected about their child?
When is a home loan considered high cost?
Is a teenager able to get a credit card?
What records of international wire transfers are kept?
Can medical debt affect a lending decision?
How is the annual percentage rate calculated?
What happens if a company breaks the HIPAA rules?
Can a lender require me to use their insurance company?"""
NEW_NOT_COVERED = """How do I bake sourdough bread?
Which planet is the largest?
Can I keep chickens in my garden?
What size tyres fit my car?
How do I reset my wifi router?
Do I need a visa for Japan?
When does the museum open?
How do I get a birth certificate?
Is it legal to record a concert?
How many players are in a rugby team?
What is the penalty for littering?
Can I return shoes without a receipt?
How do I treat a sunburn?
Who invented the telephone?
What age can you start driving?
How do I apply to university?
Can I build an extension on my house?
Which wine goes with fish?
How do solar panels work?
Do bicycles need lights at night?
How do I become a pilot?
What is the average rainfall in Kerala?
Are fireworks allowed in the park?
How do I stop my baby crying?
What is the overtime rate on Sundays?"""


def split(text: str) -> list[str]:
    return [q.strip() for q in re.split(r"[|\n]", text)]


def misspell(word: str, rng: random.Random) -> str:
    """One slip: a letter dropped, doubled, replaced, or swapped with the next."""
    i = rng.randrange(1, len(word) - 1)  # the first letter is rarely the mistake
    return rng.choice(
        [
            word[:i] + word[i + 1 :],
            word[:i] + word[i] + word[i:],
            word[:i] + rng.choice(string.ascii_lowercase) + word[i + 1 :],
            word[:i] + word[i + 1] + word[i] + word[i + 2 :],
        ]
    )


def damage(text: str, rng: random.Random, words: int = 3) -> str:
    places = [m for m in re.finditer(r"\b[a-z]{5,}\b", text)]
    for m in sorted(rng.sample(places, min(words, len(places))), key=lambda m: -m.start()):
        text = text[: m.start()] + misspell(m[0], rng) + text[m.end() :]
    return text


def main() -> dict:
    database, rng = Database(size=10), random.Random(11)
    with database.session() as conn:
        questions = [q for q in build(conn, TODAY) if q.group == "test"]
    typed = [damage(q.text, rng) for q in questions]

    def fix(text: str) -> str:
        with database.session() as conn:
            return spelling.correct(conn, text)

    def found(pair) -> float:
        q, text = pair
        with database.session() as conn:
            hits = search(conn, text, q.day, limit=12, vector=embed.query(text))
        return score(q, hits)["found"]

    def closeness(text: str) -> float:
        with database.session() as conn:
            return ask.closeness(conn, embed.query(spelling.correct(conn, text)), TODAY)

    with ThreadPoolExecutor(8) as pool:
        fixed = list(pool.map(fix, typed))
        clean = list(pool.map(fix, (q.text for q in questions)))
        as_words = lambda t: t.lower().split()  # noqa: E731
        wrong = right = 0
        for q, bad, good in zip(questions, typed, fixed, strict=True):
            for a, b, c in zip(*map(as_words, (q.text, bad, good)), strict=True):
                wrong += a != b
                right += a != b and a == c
        result = {
            "spelling": {
                "questions": len(questions),
                "misspelled_words": wrong,
                "restored_exactly": round(right / wrong, 4),
                "correct_questions_wrongly_changed": round(
                    float(np.mean([c != q.text for c, q in zip(clean, questions, strict=True)])), 4
                ),
                "found_in_top_five": {
                    name: round(
                        float(np.mean(list(pool.map(found, zip(questions, texts, strict=True))))), 4
                    )
                    for name, texts in {
                        "spelled_correctly": [q.text for q in questions],
                        "misspelled": typed,
                        "misspelled_then_corrected": fixed,
                    }.items()
                },
            }
        }
        for name, covered, other in (
            ("used_to_choose_the_cutoff", COVERED, NOT_COVERED),
            ("new_questions", NEW_COVERED, NEW_NOT_COVERED),
        ):
            yes, no = (list(pool.map(closeness, split(t))) for t in (covered, other))
            result[f"nothing_matches_{name}"] = {
                "covered": len(yes),
                "covered_but_refused": sum(s < ask.CLOSE_ENOUGH for s in yes),
                "not_covered": len(no),
                "not_covered_and_refused": sum(s < ask.CLOSE_ENOUGH for s in no),
            }
    database.close()
    return result


if __name__ == "__main__":
    outcome = json.dumps(main(), indent=2)
    Path("results").mkdir(exist_ok=True)
    Path("results/typed_questions.json").write_text(outcome + "\n")
    print(outcome)
