"""Sends a small fictional batch through the whole application to a HubSpot test account.

Afterwards it counts what HubSpot really stores, not what the local database claims. It can be
repeated, also with an empty local database: the numbers in HubSpot must stay the same.
"""

import argparse
from collections import Counter

from app.config import get_settings
from app.crm.base import CRMError
from app.crm.hubspot import API_VERSION, COMPANY_KEY, DEAL_KEY, HubSpotCRM
from scripts import common
from scripts.seed_leads import expected_objects, generate

TAG = "hs"
CLEAN_LEADS = 20
STAGES = [["demo_scheduled"], ["demo_scheduled", "proposal", "won"], ["demo_scheduled", "lost"], []]


def batch() -> list[dict]:
    """The first clean leads, everything that refers to them, and a few to review or refuse."""
    records = generate(tag=TAG)
    clean = [r for r in records if r["case"] == "clean"][:CLEAN_LEADS]
    people = {(r["payload"]["email"], r["payload"]["company_domain"]) for r in clean}
    related = [
        r
        for r in records
        if r["case"] in ("second product", "same person, same product", "exact resend")
        and (r["payload"]["email"], r["payload"]["company_domain"]) in people
    ]
    review = [r for r in records if r["expected"]["outcome"] == "review" and r["wave"] == 1][:3]
    invalid = [r for r in records if r["expected"]["outcome"] == "invalid"][:3]
    return clean + related + review + invalid


def stored(crm: HubSpotCRM) -> dict[str, list[dict]]:
    """Reads every record page by page. Meant for a small test account only."""
    found = {}
    for object_type, properties in {
        "companies": f"domain,{COMPANY_KEY}",
        "contacts": "email",
        "deals": f"dealstage,{DEAL_KEY}",
    }.items():
        rows, after = [], None
        while True:
            params = {"limit": 100, "properties": properties} | ({"after": after} if after else {})
            page = crm._request("GET", f"/crm/objects/{API_VERSION}/{object_type}", params=params)
            rows += [{"id": r["id"], **r["properties"]} for r in page["results"]]
            after = page.get("paging", {}).get("next", {}).get("after")
            if not after:
                break
        found[object_type] = rows
    return found


def ours(objects: dict[str, list[dict]]) -> dict[str, dict[str, str]]:
    """Record IDs by key, for this batch only. A key that appears twice stops the run."""
    keys = {
        "company": [(r["domain"], r["id"]) for r in objects["companies"]],
        "contact": [(r["email"], r["id"]) for r in objects["contacts"]],
        "deal": [(r[DEAL_KEY], r["id"]) for r in objects["deals"]],
    }
    result = {}
    for kind, pairs in keys.items():
        pairs = [(k, i) for k, i in pairs if k and (f"-{TAG}.example.com" in k or k.startswith(f"L-{TAG}-"))]
        if twice := [k for k, n in Counter(k for k, _ in pairs).items() if n > 1]:
            raise SystemExit(f"DUPLICATES in HubSpot, {kind}: {twice}")
        result[kind] = dict(pairs)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-portal", required=True, help="number of the HubSpot test account")
    confirmed = parser.parse_args().confirm_portal
    settings = get_settings()
    if settings.crm_backend != "hubspot" or confirmed != settings.hubspot_portal_id:
        raise SystemExit("needs CRM_BACKEND=hubspot and the account number from HUBSPOT_PORTAL_ID")
    crm = HubSpotCRM.from_settings(settings)
    records = batch()
    try:
        crm.verify()
        before = ours(stored(crm))
        with common.client() as api:
            answers = common.send_all(api, records)
            wrong = [a for a in answers if not common.matches(a)]
            print("answers:", dict(Counter(a["body"]["outcome"] for a in answers)))
            print("as annotated:", len(answers) - len(wrong), "of", len(answers))
            common.wait_for_queue(api)
            deals = [r["payload"]["lead_id"] for r in records if r["case"] == "clean"]
            deals = [i for i in deals if api.get(f"/leads/{i}").json()["category"] != "COLD"]
            for number, lead_id in enumerate(deals):
                for stage in STAGES[number % len(STAGES)]:
                    response = api.post(f"/leads/{lead_id}/stage", json={"stage": stage})
                    if response.status_code != 409:  # 409: already there from an earlier run
                        response.raise_for_status()
            jobs = common.wait_for_queue(api)["sync"]
        objects = stored(crm)
    except CRMError as exc:
        raise SystemExit(f"stopped: {exc}") from None
    after, expected = ours(objects), expected_objects(records)
    print("sync jobs:", jobs["jobs_by_state"], "failed attempts:", jobs["failed_attempts_by_error"])
    for kind, ids in after.items():
        counts = f"in HubSpot {len(ids):>3}  expected {expected[kind]:>3}"
        print(f"{kind:<8} {counts}  before this run {len(before[kind])}")
    kept = all(after[kind].get(key) == i for kind in before for key, i in before[kind].items())
    print("records from earlier runs kept their IDs:", kept if any(before.values()) else "first run")
    print("deals by stage:", dict(Counter(r["dealstage"] for r in objects["deals"])))
    print("all records in the account:", {k: len(v) for k, v in objects.items()})
    ok = not wrong and kept and not jobs["jobs_by_state"]["failed"]
    ok = ok and {k: len(v) for k, v in after.items()} == expected
    print("PASSED" if ok else "FAILED")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
