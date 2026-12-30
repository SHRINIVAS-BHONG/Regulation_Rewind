# Design decisions

Each entry gives the problem, the choice, and what it costs.

## Why not plain hybrid search?

The first version of this project was a general document search: vectors plus PostgreSQL text search, merged by rank. Many companies already sell that and many portfolios contain it. Checking its design against real regulations showed problems that matter to a business:

| First design | What goes wrong | Now |
|---|---|---|
| No idea of dates | 15% of its top-five results were not in force on the date asked about | The date is part of the query |
| Text search needs **every** word to match (`websearch_to_tsquery`) | It found nothing beyond the question's own source for 61% of questions | BM25: any word counts, rare words count more |
| If the AI model failed to load, it used made-up vectors | Search looked healthy and returned nonsense | The program refuses to start |
| Tests replaced the database and the model with imitations | They could not have caught the problem above | Tests use a real database and the real model |
| No login, and it fetched any web address it was given | Anyone could read everything, or reach private servers through it | Access keys, database-enforced separation, encryption, no fetching |
| PyMuPDF for PDFs | Its AGPL licence conflicts with the "proprietary" licence the project declared | pypdf, which is BSD-licensed |
| Celery, Redis, a cache | Three more services to run, for work that takes seconds | PostgreSQL only |

## How is text stored?

**Problem.** Regulation Z alone has 85 dated versions. Storing each in full means searching near-identical copies.

**Choice.** Text is split on the rule's own structure, one passage per lettered paragraph or part of one. Identical text is stored once with a list of periods (`datemultirange`), because wording sometimes returns after being removed.

**Cost.** Loading compares every version, so it takes minutes. Quotes and dashes must be made uniform first. The eCFR was re-typeset in 2023, and every new dash would otherwise look like an amendment.

A database constraint refuses two versions of one section on the same day, so there is only ever one answer to "what did it say then?"

## Why filter inside the search?

Taking the best ten and then dropping those from other dates is the usual shortcut. It loses answers, because old versions of the same rule use up the ten places. On the test questions it found 68.8% of answers, against 72.9%.

## Why no approximate vector index (HNSW)?

HNSW is fast on millions of vectors, but it can miss results, and date filters make that worse. Here, comparing every vector exactly takes about 10 ms.

That was 158 ms at first. PostgreSQL moves large values out of the row, and it was fetching each vector separately. One setting, `STORAGE PLAIN`, keeps them in place.

**When to change it.** Time grows with the number of passages. Somewhere past a few hundred thousand, an index would be worth its errors.

## Why this model, and no reranker?

Measured on 222 tuning questions, separate from the test questions, when the project covered its first 12 regulations:

| Right answer in the top five | bge-small-en-v1.5 (used) | all-MiniLM-L6-v2 (first design) |
|---|---|---|
| Meaning only | 73.0% | 68.5% |
| Words only | 70.7% | 70.7% |
| **Both, merged** | 77.5% | 74.8% |
| Both, then a reranker | 72.1% | 71.6% |

The reranker, a second model that rereads the best 20 results, made the chosen setup worse and took about 64 times longer, so it was left out. It was trained on web searches, not on law, which may be why.

## How is quality measured without inventing questions?

Regulations cite each other: "A servicer shall comply with § 1024.36 when…". The citation is hidden, the rest becomes the question, and the cited section is the correct answer. The regulators wrote both.

- Questions are split by *answer*, so no section is used for both tuning and testing.
- The section a question came from never counts as a result.
- Each question gets a random date on which both the sentence and its answer were in force.
- Intervals resample answers, not questions, because questions sharing an answer are not independent.

**Weaknesses.** The questions read like law. A few cannot be answered, such as "standards are found in § …". Only one section counts as correct, though others may help. One baseline was made stronger after the first run: "filter afterwards" had been returning repeated sections, which made it look 7 points worse than it should.

The engine was also run on SciFact, a public benchmark with human-judged answers, to compare with published scores.

## What if the question is misspelled, or not about a rule?

Search always returns its nearest passages, so "pizza recipe" used to get a page of confident results. `ask.py` now sits in front of it.

- **Spelling.** A word is corrected only if it is unknown: not in the regulations, not in the language model's own word list, and not in the company's policies. The closest word in the regulations replaces it. So "morgage" becomes "mortgage" and "pizza" stays. The page always shows the correction and offers the original.
- **Names.** Rules rarely repeat the name people know them by. "HIPAA patient access" first returned rules from other agencies, so naming a regulation now limits the search to it, with a link to search everything.
- **No match.** Below a similarity of 0.65 the page says there was no close match, and offers the nearest rules anyway. A first cutoff of 0.68, set on short phrases, refused "Can patients get a copy of their medical records?". Full questions were added and the cutoff lowered. Refusing a real question is worse than showing a poor match.

## What happens when two regulations use the same number?

12 CFR 1010 is about land sales and 31 CFR 1010 is about money laundering. A regulation is identified by title and part. If a policy cites a number that both contain without saying which, the check reports it as unclear instead of guessing.

## How are companies kept apart?

The web app connects with limited rights. For each request it names the company, and PostgreSQL hides every other company's rows. Tests run `SELECT` and `DELETE` with no condition at all and check that nothing leaks.

## What if someone steals the database?

Hiding rows does not help against a copied disk or backup, so policies are encrypted before they are stored.

- **The search index is encrypted too.** An early version hid policies but left their words readable in the index. Vectors also reveal much of the text they came from. Both are now sealed with the text.
- **So PostgreSQL cannot search them.** The app opens one company's passages in memory for each search and ranks them with the public rules, using the same formulas. This takes about 50 ms per 1,000 passages. It would not suit a company with hundreds of thousands.
- **Each value is tied to its company and place.** Copying a row to another company makes it unreadable instead of visible.
- **The app stops if the secret is wrong or missing,** so data is never saved under two secrets by accident.
- **The web app cannot list companies or access keys.** It can only ask which company one key belongs to.

A test saves a policy, reads every row of every table, and looks for the policy's words, its title, the company name and the key. Eleven of twelve bugs planted in this code were caught. The twelfth gave all companies one key, and leaks nothing because each value still names its company.

**Remaining gaps.** While saving, PostgreSQL briefly handles the text in memory to split it into words, and could write it to a temporary file. Review dates and sizes stay readable. The limit on wrong keys is counted per running copy of the app.

## How does sign-in work?

- **Two tokens, because one has to choose between safe and convenient.** The access token goes with every request, so it lives ten minutes and only in the page's memory. The refresh token lasts longer, so it is in a cookie that scripts cannot read and that is sent only to the sign-in addresses.
- **A refresh token works once.** If a used one comes back, either the thief or the owner has an old copy. Nobody can tell which, so the sign-in ends for both. Two tabs can send the same token at the same moment, so the one before is accepted for ten seconds. In that window a thief could get one ten-minute access token.
- **The person is still looked up on every request.** A signed token alone would let a removed employee read policies for up to ten minutes. This costs one small query and gives up the usual speed advantage of such tokens.
- **Before sign-in the app cannot see any person.** It asks the database which company one exact email, session or link belongs to, and only then sees that company's rows.
- **A wrong email and a wrong password look the same,** and take about as long. Sign-up does reveal that an email is taken. Hiding that needs a confirmation email.
- **The limit on wrong passwords is also per account,** which stops a guesser with many addresses, but lets someone block another person's new sign-ins for ten minutes.

## Why say so much about AI training?

People expect any site with AI in it to learn from what they upload. Here the claim is easy to test, so it is tested: saving a policy changes neither the model nor anything the search engine learned. A Python audit hook then refuses connections to other computers. It does not cover code outside Python, so a firewall rule is still the stronger protection.

## What would a real deployment need?

Single sign-on with the company's own system, an email service for invitations and verified addresses, a managed store for the secret with regular replacement, a nightly update from the eCFR, email alerts when a cited rule changes, backups, an outside security review, and a compliance officer to say whether the reports are useful.
