"""Builds the synthetic data set. The same seed always gives the same 200 submissions.

Every record carries the result it should lead to. Categories follow from how each
profile is put together below; the scoring module is deliberately not imported, so
comparing the two is a real check of the rules (though not of any sales reality).
"""

import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

SEED = 2026
FIXTURE = Path(__file__).parents[1] / "fixtures" / "leads.json"

PREFIXES = ["Alder", "Birch", "Cobalt", "Delta", "Ember", "Fjord", "Granite", "Harbor", "Indigo", "Juniper"]
SUFFIXES = ["works", "loom", "field", "bridge", "point", "forge"]
FIRST = [
    "Aiko",
    "Bruno",
    "Chloé",
    "Dario",
    "Elif",
    "Farah",
    "Goran",
    "Hanna",
    "Inès",
    "Jonas",
    "Kofi",
    "Lena",
]
LAST = ["Abara", "Bianchi", "Costa", "Dubois", "Eriksen", "Fischer", "García", "Haddad", "Ivanova", "Jansen"]
COUNTRIES = ["DE", "FR", "NL", "ES", "IT", "SE", "PL", "BE"]
NEUTRAL = ["We compare several tools.", "Please send an overview.", "Our reports take too long.", None]
BUYING = ["What is the pricing for our team?", "We want to migrate this quarter.", "Can we start a trial?"]
START = datetime(2026, 11, 2, 8, 0, tzinfo=UTC)


def _profile(rng: random.Random, category: str) -> dict:
    """Answers that put a lead clearly inside one category."""
    if category == "HOT":
        return {
            "requested_demo": True,
            "product_interest": rng.choice(["analytics", "automation"]),
            "team_size": rng.randint(50, 900),
            "source": rng.choice(["website", "referral", "webinar", "event"]),
            "message": rng.choice(BUYING),
        }
    if category == "WARM" and rng.random() < 0.5:
        return {
            "requested_demo": True,
            "product_interest": rng.choice(["integrations", "other"]),
            "team_size": rng.randint(1, 49),
            "source": rng.choice(["webinar", "event", "newsletter"]),
            "message": rng.choice(NEUTRAL),
        }
    if category == "WARM":
        return {
            "requested_demo": False,
            "product_interest": rng.choice(["analytics", "automation"]),
            "team_size": rng.randint(50, 900),
            "source": rng.choice(["website", "referral", "webinar"]),
            "message": rng.choice(NEUTRAL),
        }
    return {
        "requested_demo": False,
        "product_interest": rng.choice(["integrations", "other"]),
        "team_size": rng.choice([None, rng.randint(1, 49)]),
        "source": rng.choice(["event", "webinar", "newsletter"]),
        "message": rng.choice(NEUTRAL),
    }


def generate(seed: int = SEED, tag: str = "") -> list[dict]:
    """A tag gives a run its own IDs, addresses and domains, so runs do not collide."""
    rng = random.Random(seed)
    mark = f"-{tag}" if tag else ""
    companies = [(f"{p}{s}", f"{p}{s}{mark}.example.com".lower()) for p in PREFIXES for s in SUFFIXES]
    rng.shuffle(companies)
    records: list[dict] = []

    def add(case: str, payload: dict, expected: dict, wave: int = 1) -> dict:
        record = {"case": case, "wave": wave, "expected": expected, "payload": payload}
        records.append(record)
        return record

    def person(number: int, company: tuple[str, str], category: str) -> dict:
        first, last = rng.choice(FIRST), rng.choice(LAST)
        name, domain = company
        return {
            "lead_id": f"L{mark}-{number:04d}",
            "submitted_at": (START + timedelta(minutes=number * 37)).isoformat(),
            "first_name": first,
            "last_name": last,
            "email": f"contact{number}@{domain}",
            "company_name": name,
            "company_domain": domain,
            "country": rng.choice(COUNTRIES),
            **_profile(rng, category),
            "consent_to_processing": True,
        }

    def accepted(category: str) -> dict:
        return {"outcome": "accepted", "category": category}

    number = 0
    clean: list[dict] = []
    for i in range(125):
        number += 1
        category = ["HOT", "WARM", "COLD", "WARM", "COLD"][i % 5]
        payload = person(number, companies[i % 55], category)
        if i % 10 == 3:  # sloppy typing that normalisation has to repair
            payload["email"] = f"  {payload['email'].upper()} "
            payload["company_domain"] = f"WWW.{payload['company_domain']}"
            payload["last_name"] = f" {payload['last_name']}  "
        clean.append(add("clean", payload, accepted(category)))

    for original in clean[0:25:5]:  # HOT leads whose owner also asks about a second product
        number += 1
        payload = {**original["payload"], "lead_id": f"L{mark}-{number:04d}"}
        payload["product_interest"] = {"analytics": "automation", "automation": "analytics"}[
            payload["product_interest"]
        ]
        clean.append(add("second product", payload, accepted("HOT"), wave=2))

    def review(case: str, code: str, count: int, change, wave: int = 1) -> None:
        nonlocal number
        for _ in range(count):
            number += 1
            payload = person(number, companies[55 + number % 5], rng.choice(["HOT", "WARM", "COLD"]))
            payload.update(change(payload))
            add(case, payload, {"outcome": "review", "review_codes": [code]}, wave)

    review(
        "mail domain differs from company",
        "EMAIL_COMPANY_MISMATCH",
        6,
        lambda p: {"email": p["email"].replace("@", "@agency-")},
    )
    review(
        "private mailbox, no company",
        "COMPANY_UNKNOWN",
        5,
        lambda p: {
            "email": f"{p['email'].split('@')[0]}{mark}@mail.example.net",
            "company_name": None,
            "company_domain": None,
        },
    )
    review("placeholder name", "NAME_IMPLAUSIBLE", 3, lambda p: {"last_name": rng.choice(["x", "Test"])})
    review(
        "objects to contact",
        "CONTACT_OBJECTION",
        3,
        lambda p: {"message": "Please unsubscribe me, do not contact me again."},
    )
    review(
        "other company name on a known domain",
        "COMPANY_NAME_CONFLICT",
        3,
        lambda p: {
            "company_name": "Unrelated Holding",
            "company_domain": companies[number % 5][1],
            "email": f"contact{number}@{companies[number % 5][1]}",
        },
        wave=2,
    )

    invalid = [
        ("no email", {"email": None}, "email", "REQUIRED"),
        ("malformed email", {"email": "contact.example.com"}, "email", "BAD_FORMAT"),
        ("real-world domain", {"email": "someone@not-reserved.io"}, "email", "DOMAIN_NOT_RESERVED"),
        ("no consent", {"consent_to_processing": False}, "consent_to_processing", "CONSENT_MISSING"),
        ("blank last name", {"last_name": "   "}, "last_name", "REQUIRED"),
        ("unknown product", {"product_interest": "blockchain"}, "product_interest", "NOT_ALLOWED"),
        ("unknown source", {"source": "cold-call"}, "source", "NOT_ALLOWED"),
        ("team of zero", {"team_size": 0}, "team_size", "OUT_OF_RANGE"),
        ("team as words", {"team_size": "a few"}, "team_size", "BAD_TYPE"),
        ("country name", {"country": "Germany"}, "country", "BAD_FORMAT"),
        (
            "date in the future",
            {"submitted_at": "2999-01-01T00:00:00+00:00"},
            "submitted_at",
            "DATE_IN_FUTURE",
        ),
        ("date without offset", {"submitted_at": "2026-11-02T08:00:00"}, "submitted_at", "TIMEZONE_MISSING"),
        ("message too long", {"message": "x" * 2001}, "message", "TOO_LONG"),
        ("unexpected field", {"phone": "none"}, "body", "UNKNOWN_FIELD"),
        ("demo flag as text", {"requested_demo": "yes"}, "requested_demo", "BAD_TYPE"),
    ]
    for case, change, field, code in invalid:
        number += 1
        payload = {**person(number, companies[0], "WARM"), **change}
        add(case, payload, {"outcome": "invalid", "errors": [{"field": field, "code": code}]})

    for original in rng.sample(clean, 20):
        number += 1
        payload = {**original["payload"], "lead_id": f"L{mark}-{number:04d}"}
        add("same person, same product", payload, {"outcome": "duplicate"}, wave=3)
    for original in rng.sample(clean, 15):
        add("exact resend", original["payload"], {**original["expected"], "replayed": True}, wave=3)
    return records


def expected_objects(records: list[dict]) -> dict[str, int]:
    """CRM objects the accepted leads should produce."""
    leads = [
        r for r in records if r["expected"]["outcome"] == "accepted" and not r["expected"].get("replayed")
    ]
    return {
        "company": len({r["payload"]["company_domain"].lower().removeprefix("www.") for r in leads}),
        "contact": len({r["payload"]["email"].strip().lower() for r in leads}),
        "deal": sum(r["expected"]["category"] != "COLD" for r in leads),
    }


def dump(records: list[dict]) -> str:
    return json.dumps(records, indent=1, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    FIXTURE.write_text(dump(generate()), encoding="utf-8", newline="\n")
    print(f"wrote {FIXTURE}")
