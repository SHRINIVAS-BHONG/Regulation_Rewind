"""Download every dated version of the regulations, and the official reasons for changes.

Run: python -m regulation_rewind.ecfr
Two US government sources, both free and without a login:
- eCFR: the text of each regulation on every day it changed.
- Federal Register: the notices that announced those changes, with a summary of each.
Files are kept in data/, so a second run only downloads what is missing.
"""

from __future__ import annotations

import gzip
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

API = "https://www.ecfr.gov/api/versioner/v1"
NOTICES_API = "https://www.federalregister.gov/api/v1/documents.json"
BEGINNING = "2017-01-01"
FOLDER = Path("data/ecfr")
NOTICES = Path("data/federal_register")


@dataclass(frozen=True)
class Regulation:
    title: int  # of the Code of Federal Regulations: 12 is Banks and Banking
    part: str
    name: str
    area: str
    aliases: str = ""  # other names people use, separated by commas

    @property
    def key(self) -> str:
        """Both 12 CFR 1010 and 31 CFR 1010 exist, so a part number alone is not enough."""
        return f"{self.title}-{self.part}"


LENDING, PAYMENTS = "Lending and credit", "Payments and accounts"
PRIVACY, CRIME = "Privacy and security", "Money laundering"
_ALL = [
    Regulation(12, "1002", "Equal Credit Opportunity Act (Regulation B)", LENDING, "Reg B, ECOA"),
    Regulation(12, "1003", "Home Mortgage Disclosure (Regulation C)", LENDING, "Reg C, HMDA"),
    Regulation(12, "1005", "Electronic Fund Transfers (Regulation E)", PAYMENTS, "Reg E, EFTA"),
    Regulation(12, "1006", "Debt Collection Practices (Regulation F)", LENDING, "Reg F, FDCPA"),
    Regulation(12, "1010", "Land Registration (Regulation J)", LENDING, "Reg J, ILSA"),
    Regulation(12, "1013", "Consumer Leasing (Regulation M)", LENDING, "Reg M, CLA"),
    Regulation(
        12, "1016", "Privacy of Consumer Financial Information (Regulation P)", PRIVACY,
        "Reg P, GLBA, Gramm-Leach-Bliley",
    ),
    Regulation(12, "1022", "Fair Credit Reporting (Regulation V)", LENDING, "Reg V, FCRA"),
    Regulation(
        12, "1024", "Real Estate Settlement Procedures Act (Regulation X)", LENDING, "Reg X, RESPA"
    ),
    Regulation(12, "1026", "Truth in Lending (Regulation Z)", LENDING, "Reg Z, TILA"),
    Regulation(12, "1030", "Truth in Savings (Regulation DD)", PAYMENTS, "Reg DD, TISA"),
    Regulation(12, "1033", "Personal Financial Data Rights", PRIVACY, "Open Banking Rule"),
    Regulation(
        12, "1041", "Payday, Vehicle Title, and Certain High-Cost Installment Loans", LENDING,
        "Payday Lending Rule",
    ),
    Regulation(16, "310", "Telemarketing Sales Rule", PRIVACY, "TSR"),
    Regulation(16, "312", "Children's Online Privacy Protection Rule", PRIVACY, "COPPA"),
    Regulation(
        16, "314", "Standards for Safeguarding Customer Information", PRIVACY, "Safeguards Rule"
    ),
    Regulation(16, "318", "Health Breach Notification Rule", PRIVACY, "HBNR"),
    Regulation(
        17, "248", "Privacy and Identity Theft Rules for Securities Firms (Regulation S-P)",
        PRIVACY, "Reg S-P, Reg S-AM, Reg S-ID, Red Flags",
    ),
    Regulation(
        31, "1010", "Bank Secrecy Act: General Provisions", CRIME, "BSA, AML, FinCEN, CTR, KYC"
    ),
    Regulation(31, "1020", "Bank Secrecy Act: Rules for Banks", CRIME, "BSA, AML, SAR, CIP"),
    Regulation(45, "160", "HIPAA: General and Enforcement Rules", PRIVACY, "HIPAA Enforcement"),
    Regulation(
        45, "164", "HIPAA: Security and Privacy", PRIVACY,
        "HIPAA Privacy Rule, HIPAA Security Rule, HIPAA Breach Notification",
    ),
]  # fmt: skip
REGULATIONS = {r.key: r for r in _ALL}


def get(url: str) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": "regulation-rewind", "Accept-Encoding": "gzip"}
    )
    for wait in (2, 5, 15, 40, None):
        try:
            with urllib.request.urlopen(request, timeout=90) as reply:
                body = reply.read()
                return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body
        except (urllib.error.URLError, TimeoutError) as error:
            code = getattr(error, "code", None)
            if wait is None or (code and code not in (429, 500, 502, 503, 504)):
                raise
            time.sleep(wait)
    raise AssertionError("unreachable")


def dates(key: str) -> list[str]:
    """The days on which any section of this regulation changed.

    The records begin a few days apart, around the end of 2016. All are counted from BEGINNING.
    """
    path = FOLDER / f"{key}.json"
    if not path.exists():
        title, part = key.split("-")
        path.write_bytes(get(f"{API}/versions/title-{title}.json?part={part}"))
    versions = json.loads(path.read_text(encoding="utf-8"))["content_versions"]
    return sorted({max(v["date"], BEGINNING) for v in versions})


def snapshot(job: tuple[str, str]) -> None:
    key, day = job
    path = FOLDER / key / f"{day}.xml.gz"
    if path.exists():
        return
    title, part = key.split("-")
    path.parent.mkdir(parents=True, exist_ok=True)
    body = get(f"{API}/full/{day}/title-{title}.xml?part={part}")
    temporary = path.with_suffix(".part")
    temporary.write_bytes(gzip.compress(body, mtime=0))
    temporary.replace(path)  # a half-written file never looks finished


def notices(key: str) -> list[dict]:
    """The final rules that changed this regulation, newest first."""
    path = NOTICES / f"{key}.json"
    if not path.exists():
        title, part = key.split("-")
        fields = ("title", "abstract", "html_url", "citation", "publication_date", "effective_on")
        query = [
            ("conditions[type][]", "RULE"),
            ("conditions[cfr][title]", title),
            ("conditions[cfr][part]", part),
            ("conditions[publication_date][gte]", "2015-01-01"),
            ("order", "newest"),
            ("per_page", "1000"),
            *(("fields[]", f) for f in fields),
        ]
        reply = json.loads(get(f"{NOTICES_API}?{urllib.parse.urlencode(query)}"))
        if reply.get("next_page_url"):
            raise RuntimeError(f"more notices for {key} than one page holds")
        path.write_text(json.dumps(reply.get("results", [])), encoding="utf-8")
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    NOTICES.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:  # gentle on a public service
        found = sum(map(len, pool.map(notices, REGULATIONS)))
        days = list(pool.map(dates, REGULATIONS))
        jobs = [(key, day) for key, d in zip(REGULATIONS, days, strict=True) for day in d]
        print(f"{len(jobs)} snapshots of {len(REGULATIONS)} regulations, {found} notices")
        for done, _ in enumerate(pool.map(snapshot, jobs), 1):
            if done % 25 == 0 or done == len(jobs):
                print(f"  {done}/{len(jobs)}", flush=True)


if __name__ == "__main__":
    main()
