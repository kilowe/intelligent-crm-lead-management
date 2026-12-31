"""Opt-in check against a real HubSpot test account: three fictional leads, nothing deleted.

Refuses to run unless the account number typed on the command line, the one in .env and
the one HubSpot reports are the same, and HubSpot calls the account a test account.
"""

import argparse

from app.config import get_settings
from app.crm.base import CompanyData, ContactData, CRMError, DealData
from app.crm.hubspot import HubSpotCRM

COMPANIES = [
    CompanyData("smoke-one.example.com", "Smoke One", "DE"),
    CompanyData("smoke-two.example.com", "Smoke Two", "FR"),
]
LEADS = [  # company index, contact, deal
    (0, ContactData("ada@smoke-one.example.com", "Ada", "Fictional", "DE"), "SMOKE-0001"),
    (0, ContactData("ben@smoke-one.example.com", "Ben", "Fictional", "DE"), "SMOKE-0002"),
    (1, ContactData("cleo@smoke-two.example.com", "Cleo", "Fictional", "FR"), "SMOKE-0003"),
]


def write_once(crm: HubSpotCRM) -> list[tuple[str, str, str]]:
    ids = []
    for index, contact, lead_id in LEADS:
        company_id = crm.find_or_create_company(COMPANIES[index])
        contact_id = crm.upsert_contact(contact)
        deal_id = crm.find_or_create_deal(
            DealData(lead_id, f"{COMPANIES[index].name} - smoke test", "new", "Fictional smoke test record")
        )
        crm.associate("contacts", contact_id, "companies", company_id)
        crm.associate("deals", deal_id, "contacts", contact_id)
        crm.associate("deals", deal_id, "companies", company_id)
        ids.append((company_id, contact_id, deal_id))
    return ids


def run(crm: HubSpotCRM) -> bool:
    crm.verify()
    first = write_once(crm)
    second = write_once(crm)
    ok = first == second and len({c for c, _, _ in first}) == len(COMPANIES)
    print(f"second pass returned the same IDs: {first == second}")
    for (_, _, lead_id), (company_id, contact_id, deal_id) in zip(LEADS, first, strict=True):
        linked = {
            "contact->company": company_id in crm.associated_ids("contacts", contact_id, "companies"),
            "deal->contact": contact_id in crm.associated_ids("deals", deal_id, "contacts"),
            "deal->company": company_id in crm.associated_ids("deals", deal_id, "companies"),
        }
        ok = ok and all(linked.values())
        print(f"{lead_id} company={company_id} contact={contact_id} deal={deal_id} {linked}")
    return ok


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirm-portal", required=True, help="number of the HubSpot test account")
    confirmed = parser.parse_args().confirm_portal
    settings = get_settings()
    if confirmed != settings.hubspot_portal_id:
        raise SystemExit("--confirm-portal does not match HUBSPOT_PORTAL_ID")
    try:
        ok = run(HubSpotCRM.from_settings(settings))
    except CRMError as exc:
        raise SystemExit(f"stopped: {exc}") from None
    print("PASSED" if ok else "FAILED")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
