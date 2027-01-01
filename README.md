# Regulation Rewind

**Search regulations as they stood on any date, and find company policies that cite outdated rules.**

Python, FastAPI, PostgreSQL with pgvector, a small language model that runs locally, and plain JavaScript. No outside AI service.

[Results](#results) · [How it works](#how-it-works) · [Run it](#run-it) · [API](#use-it-from-a-program) · [Limits](#limits) · [Design decisions](docs/DESIGN.md)

![The first page: a policy goes out of date as the years pass](docs/landing.png)

## The problem

Rules change, but documents stay. A bank's policy, reviewed in 2018, still quotes a test that regulators replaced in 2021. An auditor asks what the rule said on the day a loan was made. Ordinary document search answers neither question: it treats every version as equally true, or keeps only the latest.

Regulation Rewind answers three:

- **What was the rule on this date?** Every result was in force on the day you choose.
- **What changed, and why?** Any two versions compared word by word, with the official notices that announced the change.
- **Which of our policies are out of date?** Drop one in, and see which of the rules it cites have changed since its last review. No account is needed, and the file is not kept.

![A policy checked against the rules it cites](docs/policy-check.png)

It covers 22 US regulations in four areas, with every amendment since January 2017:

| Area | Examples |
|---|---|
| Lending and credit | Truth in Lending, credit reporting, debt collection |
| Payments and accounts | Electronic transfers, savings accounts |
| Privacy and security | HIPAA, children's online privacy, the FTC Safeguards Rule |
| Money laundering | Bank Secrecy Act |

Two official sources are combined: the text from the [eCFR](https://www.ecfr.gov), and the reasons for changes from the [Federal Register](https://www.federalregister.gov). A notice was found for 134 of the 165 days on which a regulation changed.

![Searching a rule on a past date](docs/search.png)

Also in the page: play the years like a film and watch answers change, follow a rule and be told when it changes, listen to a rule, share a link to it on a chosen day, and print a policy report. Animations and cursor effects have an off switch, and are skipped when a device asks for less motion. Followed rules and recent questions stay in your browser.

## Results

Measured on 512 questions about 174 different rules, each asked about a random date between 2017 and 2026. The questions and answers come from the regulations themselves: where one rule cites another, the citation is hidden and search has to find it.

| Search | Right rule, right version, in the top five | Top-five results not in force that day | Regulation Rewind finds more, points [95% interval] |
|---|---|---|---|
| Common hybrid search, no dates (this project's first design) | 60.9% | 15.1% | +11.9 [8.3, 15.7] |
| Only today's text | 66.2% | 9.4% | +6.6 [4.3, 9.2] |
| Every version, no dates | 67.8% | 11.4% | +5.1 [3.1, 7.2] |
| Search first, drop wrong dates afterwards | 68.8% | 0.0% | +4.1 [2.2, 6.2] |
| **Regulation Rewind** | 72.9% | 0.0% | baseline |

- Zero in the third column is by design, not luck: the database never returns text from another date. The other rows show how often that matters.
- **Merging both searches is not proven better than meaning alone** here: 72.9% against 71.5%, with an interval of [-1.4, 4.2]. It is clearly better than words alone (67.0%).
- **Spelling.** With three words of each question misspelled by a program, 97% of the words were restored exactly, and results returned to 72.9% from 70.5%. It wrongly changed 0.6% of correctly spelled questions.
- **Admitting there is no answer.** On 50 new everyday questions, it turned away 21 of 25 about other subjects ("Which wine goes with fish?") and none of the 25 it covers. The project's author wrote these, so treat them as a rough guide.
- **Check against a public benchmark.** On SciFact, with answers judged by people, word search scores 0.691 (nDCG@10). The [BEIR paper](https://arxiv.org/abs/2104.08663) reports 0.665 for BM25. Both searches merged score 0.726.
- **Speed.** Half of all searches take about 68 ms or less, and 95 of 100 under 86 ms, on a laptop, one at a time, without caching. With spelling correction and the other checks, a short question takes about 81 ms.

The recorded numbers are in [results/](results/), and the commands that produce them are under [Tests and measurements](#tests-and-measurements).

## How it works

```text
eCFR snapshots ─► split by the rule's own paragraphs ─► keep each text once, with its dates
                                                               │
question + date ─► by meaning (vectors) ─┐                     ▼
                                         ├─► merge ranks ◄─ PostgreSQL
                └► by words (BM25) ──────┘
```

1. **Text is stored once, with the dates it was in force.** A new version usually changes a few paragraphs. Keeping the rest once takes 13,117 passages instead of 31,453.
2. **The date is part of the search**, not a filter applied afterwards. Otherwise old versions fill the shortlist and push the right answer out.
3. **Two searches are merged.** Meaning finds "ring me about money I owe". Words find "§ 1026.43".
4. **If the best match belongs to another time, it says so:** "This rule took effect on 30 Nov 2021."
5. **Questions are typed by people.** Misspelled words are corrected, and it says so. "HIPAA" or "Reg Z" limits the search to that regulation, and "1026.43" opens that rule. If nothing matches well, it says that instead of showing its nearest guess.
6. **Company data is encrypted and kept apart.** See below.

## Company documents never train AI

- **There is no training step.** The language model only turns text into numbers for search. Tests check that its files are the same before and after a policy is saved, and that the vocabulary, word statistics and public index did not change either.
- **No outside AI service.** The model runs inside this program. Once started, the program blocks its own connections to other computers, and a test proves the app still works. This covers the program's own Python code. For a guarantee that covers everything on the server, also block outgoing traffic in the firewall.

## Accounts

| | |
|---|---|
| **Roles** | Viewers read policies, editors also save and delete them, admins manage people and data |
| **Joining** | An admin makes a single-use invitation link, valid for 7 days |
| **Access token** | A signed JWT, valid for 10 minutes, kept only in the page's memory |
| **Refresh token** | Random, in a cookie that scripts cannot read, replaced on every use. If an old one is used again, that sign-in ends, because someone may have stolen it |
| **Passwords** | Hashed with Argon2id, at least 12 characters, obvious ones refused, guessing limited |
| **Two-step sign-in** | Optional codes from an authenticator app. Each code works once |
| **Devices** | Everyone sees where they are signed in and can end any of it |
| **Activity log** | Who opened, saved or changed what. The web app can add to it but not edit it |
| **Leaving** | Removing a person works at once. An admin can download everything or delete the company |

## Protecting company data

- **A stolen database or backup does not reveal policies.** Their text, titles, search index and the company's name are encrypted (AES-256-GCM) before they reach PostgreSQL's tables. The secret is kept outside the database. Each company has its own key.
- **Companies cannot see each other.** PostgreSQL hides other companies' rows even if the code forgets to, and an encrypted row moved to another company does not open.
- **In the browser,** signing out removes recent questions and any policy text from the page. Sign-ins on shared computers end after 15 idle minutes. Only the site's own scripts can run.
- **On the network,** passwords, keys and policies are refused over plain HTTP, except on your own computer.
- **Checking a policy without saving it** needs no key and stores nothing.

What this does not cover: someone who controls the running server, or has both the database and the secret, can read everything. Review dates, the number of policies and their approximate size stay visible in the database. Invitation links are sent by the admin, because there is no email service, and email addresses are not verified. No outside expert has reviewed it.

**Back up `data/encryption.key`, away from the database.** Without it, nobody can recover saved policies.

The reasons behind each choice, and what was tried and dropped, are in [docs/DESIGN.md](docs/DESIGN.md).

## Run it

Needs Git, Docker (running) and Python 3.11 or newer.

```powershell
git clone https://github.com/SHRINIVAS-BHONG/Regulation_Rewind.git
cd Regulation_Rewind
docker compose up -d db
python -m venv .venv
.venv\Scripts\activate                        # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
python -m regulation_rewind.ecfr              # download the rules, about 15 minutes
python -m regulation_rewind.ingest            # load them, about 8 minutes the first time
python -m regulation_rewind serve             # http://127.0.0.1:8020, API docs at /docs
```

Open "Check a policy" and press "Try a sample policy". The company in it is made up, but the rules are real. To save policies, create a company account on the page.

Everything can also run in Docker: `docker compose run --rm load`, then `docker compose --profile web up`.

The project began as a document search called StrataSearch. The settings and the database still use the short name `strata`.

### Tests and measurements

```powershell
pytest                                        # 144 tests, about 25 s
python -m regulation_rewind.evaluate          # the results table, about a minute
python -m regulation_rewind.typed_questions   # spelling and unmatched questions, about a minute
python -m regulation_rewind.public_benchmark data/scifact.zip   # the SciFact check
```

All of them need the database running. The tests load their own small regulation, so they do not need the download. The link to the SciFact file is at the top of `regulation_rewind/public_benchmark.py`. GitHub Actions is set up to run the tests on Python 3.11 and 3.13 and to build the Docker image.

### Manage companies

Commands for whoever runs the server, each starting with `python -m regulation_rewind`:

| Command | Does |
|---|---|
| `list-companies` | Shows the companies |
| `admin-link "My Company" you@example.com` | A link to join as admin, or to replace a lost password |
| `create-company "My Company"` | Makes a company and prints an access key, for programs that use the API |
| `new-key "My Company"` | Replaces that key. The old one stops at once |
| `delete-company "My Company"` | Deletes it with everything it saved |

### Settings

Nothing needs to be set to run it on your own computer.

| Variable | Use |
|---|---|
| `STRATA_DATABASE_URL` | The PostgreSQL address. Default: the database started by `docker compose` |
| `STRATA_ENCRYPTION_KEY` | The encryption secret, 32 random bytes in base64. Without it, the key file is used |
| `STRATA_KEY_FILE` | Where the key file is. Default: `data/encryption.key` |
| `STRATA_URL` | The site's public address, used in `admin-link` links |
| `FORWARDED_ALLOW_IPS` | The address of the proxy in front of the app |

On a server, take `STRATA_ENCRYPTION_KEY` from a secret store and put the app behind HTTPS. Set `FORWARDED_ALLOW_IPS`, so the app can tell visitors apart and see that the connection is safe.

## Use it from a program

Searching and checking a policy need no account:

```bash
# What was the rule on 1 March 2021?
curl "http://127.0.0.1:8020/api/search?q=debt+to+income+limit&on=2021-03-01"

# Which rules cited in this policy have changed since its review? The file is not kept.
curl -F "file=@policy.pdf" -F "reviewed=2018-01-15" http://127.0.0.1:8020/api/check
```

To save and list a company's policies, send the key from `create-company` as `Authorization: Bearer KEY`. The running app describes every address at `/docs`.

## Limits

- **Not legal advice.** The eCFR is not the official legal edition of these rules. Compliance deadlines that differ from the date the text changed are not tracked.
- **The policy check follows written citations.** It does not notice a policy that relies on a rule without naming it, and it does not judge whether a policy complies.
- **The test questions come from legal text**, not from people typing into a search box. Everyday questions may do better or worse. For example, "large cash payment" misses the rule on "transactions in currency".
- It finds and quotes text. It does not write answers.
- Scanned PDFs need text recognition (OCR) first.
- **A notice explains a regulation, not one rule in it.** When several took effect on the same day, some may be about other rules.
- Following a rule shows a notice when you open the page. It does not send emails.
- It has not been deployed or used by a real company.

## Code map

| File | Role |
|---|---|
| `regulation_rewind/ecfr.py`, `parse.py` | Download the rules and notices, split them, work out their dates |
| `regulation_rewind/ingest.py`, `schema.sql` | Load and index, database rules |
| `regulation_rewind/search.py` | Dated search |
| `regulation_rewind/ask.py`, `spelling.py` | Typed questions: spelling, names, rule numbers, no match |
| `regulation_rewind/history.py`, `policies.py` | Comparing versions, checking policies |
| `regulation_rewind/accounts.py`, `people_api.py`, `accounts.sql` | People, sign-in, tokens, roles, invitations, activity log |
| `regulation_rewind/vault.py`, `private.py`, `guard.py` | Encryption, searching encrypted policies, limits and safe headers |
| `regulation_rewind/evaluate.py`, `typed_questions.py`, `public_benchmark.py` | Measurements |
| `regulation_rewind/api.py`, `static/` | Web app |
| `regulation_rewind/embed.py`, `db.py`, `__main__.py` | The language model, database access, the command line |
| `tests/` | Tests against a real PostgreSQL and the real language model |
| `results/` | The recorded measurements |
