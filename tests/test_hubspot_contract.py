"""Checks the HTTP requests of the HubSpot adapter against an imitation of the documented API."""

import httpx
import pytest

from app.crm.base import CompanyData, ContactData, CRMError, DealData, ErrorCategory
from app.crm.hubspot import HubSpotCRM
from scripts import hubspot_demo
from scripts.hubspot_smoke_test import run
from scripts.seed_leads import expected_objects
from tests.fake_hubspot import PORTAL, STAGE_MAP, TOKEN, FakeHubSpot, error

COMPANY = CompanyData("oakmere.example.com", "Oakmere", None)
CONTACT = ContactData("mira@oakmere.example.com", "Mira", "Costa", "DE")
DEAL = DealData("T-0001", "Oakmere - analytics", "new", "HOT (90/100)")
OBJECTS = "/crm/objects/2026-09"


@pytest.fixture
def remote() -> FakeHubSpot:
    return FakeHubSpot()


def adapter(
    remote: FakeHubSpot, *, token=TOKEN, portal=PORTAL, pipeline="p1", stages=STAGE_MAP
) -> HubSpotCRM:
    return HubSpotCRM(token, portal, pipeline, stages, transport=remote.transport, sleep=lambda _: None)


def test_company_is_looked_up_by_key_then_domain_then_created(remote):
    crm = adapter(remote)
    crm.verify()
    remote.calls.clear()
    company_id = crm.find_or_create_company(COMPANY)
    assert [(m, p) for m, p, _ in remote.calls] == [
        ("GET", f"{OBJECTS}/companies/oakmere.example.com"),
        ("POST", f"{OBJECTS}/companies/search"),
        ("POST", f"{OBJECTS}/companies"),
    ]
    assert remote.calls[-1][2] == {
        "properties": {
            "domain": "oakmere.example.com",
            "name": "Oakmere",
            "ilm_company_key": "oakmere.example.com",
        }
    }
    remote.calls.clear()
    assert crm.find_or_create_company(COMPANY) == company_id
    assert len(remote.calls) == 1


def test_company_created_by_someone_else_is_reused(remote):
    remote.create("companies", {"domain": COMPANY.domain, "name": "Typed in by a colleague"})
    assert adapter(remote).find_or_create_company(COMPANY) in remote.objects["companies"]
    assert len(remote.objects["companies"]) == 1


def test_contact_upsert_request(remote):
    crm = adapter(remote)
    contact_id = crm.upsert_contact(CONTACT)
    method, path, body = remote.calls[-1]
    assert (method, path) == ("POST", f"{OBJECTS}/contacts/batch/upsert")
    assert body == {
        "inputs": [
            {
                "idProperty": "email",
                "id": "mira@oakmere.example.com",
                "properties": {
                    "email": "mira@oakmere.example.com",
                    "firstname": "Mira",
                    "lastname": "Costa",
                    "country": "DE",
                },
            }
        ]
    }
    assert crm.upsert_contact(CONTACT) == contact_id


def test_deal_uses_mapped_pipeline_and_stage(remote):
    adapter(remote).find_or_create_deal(DEAL)
    assert remote.calls[-1][2]["properties"] == {
        "dealname": "Oakmere - analytics",
        "pipeline": "p1",
        "dealstage": "s1",
        "description": "HOT (90/100)",
        "ilm_lead_key": "T-0001",
    }


def test_existing_deal_keeps_the_stage_a_person_chose(remote):
    crm = adapter(remote)
    deal_id = crm.find_or_create_deal(DEAL)
    crm.update_deal_stage(deal_id, "proposal")
    assert crm.find_or_create_deal(DEAL) == deal_id
    assert remote.objects["deals"][deal_id]["properties"]["dealstage"] == "s3"


def test_associations(remote):
    crm = adapter(remote)
    company, contact = crm.find_or_create_company(COMPANY), crm.upsert_contact(CONTACT)
    crm.associate("contacts", contact, "companies", company)
    crm.associate("contacts", contact, "companies", company)
    assert remote.calls[-1][:2] == (
        "PUT",
        f"{OBJECTS}/contacts/{contact}/associations/default/companies/{company}",
    )
    assert crm.associated_ids("contacts", contact, "companies") == [company]


def test_create_conflict_falls_back_to_the_existing_record(remote):
    crm = adapter(remote)
    existing = crm.find_or_create_deal(DEAL)
    # The lookup misses once, as if another process created the deal in between.
    remote.script[("GET", "/deals/T-0001")] = [error(404, "OBJECT_NOT_FOUND")]
    assert crm.find_or_create_deal(DEAL) == existing


def test_lost_response_does_not_create_a_second_record(remote):
    crm = adapter(remote)
    crm.verify()
    remote.script[("POST", "/2026-09/deals")] = ["lost"]
    with pytest.raises(CRMError) as caught:
        crm.find_or_create_deal(DEAL)
    assert caught.value.category is ErrorCategory.TEMPORARY
    crm.find_or_create_deal(DEAL)
    assert len(remote.objects["deals"]) == 1


@pytest.mark.parametrize(
    ("response", "category", "retry_after"),
    [
        (error(400, "VALIDATION_ERROR"), ErrorCategory.INVALID, None),
        (error(401, "INVALID_AUTHENTICATION"), ErrorCategory.AUTH, None),
        (error(403, "MISSING_SCOPES"), ErrorCategory.AUTH, None),
        (error(423, "LOCKED"), ErrorCategory.TEMPORARY, None),
        (error(429, "RATE_LIMITS", policyName="TEN_SECONDLY_ROLLING"), ErrorCategory.RATE_LIMIT, 10.0),
        (error(429, "RATE_LIMITS", policyName="DAILY"), ErrorCategory.RATE_LIMIT, 3600.0),
        (error(429, "RATE_LIMITS", {"Retry-After": "7"}), ErrorCategory.RATE_LIMIT, 7.0),
        (error(477, "MIGRATION", {"Retry-After": "120"}), ErrorCategory.TEMPORARY, 120.0),
        (error(502, "GATEWAY"), ErrorCategory.TEMPORARY, None),
        (httpx.Response(503, text="<html>down</html>"), ErrorCategory.TEMPORARY, None),
    ],
    ids=lambda v: str(v.status_code) if isinstance(v, httpx.Response) else None,
)
def test_error_classes(remote, response, category, retry_after):
    crm = adapter(remote)
    crm.verify()
    remote.script[("POST", "/contacts/batch/upsert")] = [response]
    with pytest.raises(CRMError) as caught:
        crm.upsert_contact(CONTACT)
    assert (caught.value.category, caught.value.retry_after) == (category, retry_after)
    assert "mira" not in str(caught.value) and TOKEN not in str(caught.value)


def test_refused_upsert_inside_a_207(remote):
    remote.script[("POST", "/contacts/batch/upsert")] = [
        httpx.Response(207, json={"status": "COMPLETE", "results": [], "numErrors": 1, "errors": [{}]})
    ]
    with pytest.raises(CRMError) as caught:
        adapter(remote).upsert_contact(CONTACT)
    assert caught.value.category is ErrorCategory.INVALID


@pytest.mark.parametrize(
    ("change", "options", "category"),
    [
        ({"account_type": "STANDARD"}, {}, ErrorCategory.CONFIG),
        ({"portal": "999"}, {}, ErrorCategory.CONFIG),
        ({}, {"token": "wrong"}, ErrorCategory.AUTH),
        ({}, {"pipeline": "nope"}, ErrorCategory.CONFIG),
        ({}, {"stages": STAGE_MAP | {"won": "does-not-exist"}}, ErrorCategory.CONFIG),
        ({}, {"stages": {"new": "s1"}}, ErrorCategory.CONFIG),
    ],
    ids=[
        "production account",
        "other account",
        "bad token",
        "unknown pipeline",
        "unknown stage",
        "unmapped stage",
    ],
)
def test_nothing_is_written_when_the_setup_is_wrong(remote, change, options, category):
    for name, value in change.items():
        setattr(remote, name, value)
    with pytest.raises(CRMError) as caught:
        adapter(remote, **options).upsert_contact(CONTACT)
    assert caught.value.category is category
    assert remote.writes() == []


def test_token_and_portal_are_required(remote):
    for options in ({"token": ""}, {"portal": ""}):
        with pytest.raises(CRMError, match="required"):
            adapter(remote, **options)


def test_unique_properties_are_created_once(remote):
    crm = adapter(remote)
    assert set(crm.create_unique_properties().values()) == {"created"}
    assert set(crm.create_unique_properties().values()) == {"already there"}
    assert remote.properties[("companies", "ilm_company_key")] == {
        "groupName": "company_group",
        "name": "ilm_company_key",
        "label": "Lead app company key",
        "hasUniqueValue": True,
        "type": "string",
        "fieldType": "text",
    }
    assert remote.properties[("deals", "ilm_lead_key")]["groupName"] == "deal_group"
    remote.properties[("deals", "ilm_lead_key")]["hasUniqueValue"] = False
    with pytest.raises(CRMError, match="not unique"):
        crm.create_unique_properties()


def test_properties_are_not_created_in_a_production_account(remote):
    remote.account_type = "STANDARD"
    with pytest.raises(CRMError):
        adapter(remote).create_unique_properties()
    assert remote.writes() == []


def test_smoke_test_logic(remote, capsys):
    assert run(adapter(remote))
    assert {kind: len(items) for kind, items in remote.objects.items()} == {
        "companies": 2,
        "contacts": 3,
        "deals": 3,
    }
    assert TOKEN not in capsys.readouterr().out


def test_batch_covers_every_kind_of_submission():
    records = hubspot_demo.batch()
    assert {r["expected"]["outcome"] for r in records} == {"accepted", "duplicate", "review", "invalid"}
    assert any(r["expected"].get("replayed") for r in records)
    assert expected_objects(records) == {"company": 20, "contact": 20, "deal": 16}


def test_batch_check_notices_duplicates_and_ignores_other_records():
    def deals(*keys):
        rows = [{"id": str(i), "ilm_lead_key": k} for i, k in enumerate(keys)]
        return {"companies": [], "contacts": [{"id": "9", "email": "sample@example.org"}], "deals": rows}

    found = hubspot_demo.ours(deals("L-hs-0001", None))
    assert found == {"company": {}, "contact": {}, "deal": {"L-hs-0001": "0"}}
    with pytest.raises(SystemExit, match="DUPLICATES"):
        hubspot_demo.ours(deals("L-hs-0001", "L-hs-0001"))
