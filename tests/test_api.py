import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import Base, Company, Contact, Lead, SubmissionLog, SyncJob
from scripts.seed_leads import generate


def count(db, model) -> int:
    with Session(db) as session:
        return session.scalar(select(func.count()).select_from(model))


def test_accepted_lead_is_normalised_scored_and_queued(api, lead):
    answer = api.post(
        "/leads", json=lead(email="  MIRA@Oakmere.Example.com ", company_domain="www.OAKMERE.example.com")
    )
    assert answer.status_code == 201
    assert answer.json()["category"] == "HOT"
    assert "+30 asked for a demo" in answer.json()["score_reasons"]

    stored = api.get("/leads/T-0001").json()
    assert stored["email"] == "mira@oakmere.example.com"
    assert stored["company_domain"] == "oakmere.example.com"
    assert stored["submitted_at"] == "2026-12-01T08:00:00Z"
    assert (stored["stage"], stored["crm_ids"]) == ("new", {})
    assert [(j["kind"], j["state"]) for j in stored["sync"]] == [("lead", "pending")]


INVALID = [r for r in generate() if r["expected"]["outcome"] == "invalid"]


@pytest.mark.parametrize("record", INVALID, ids=lambda r: r["case"])
def test_invalid_lead_leaves_only_codes(api, db, record):
    answer = api.post("/leads", json=record["payload"])
    assert answer.status_code == 422
    assert answer.json()["errors"] == record["expected"]["errors"]
    assert count(db, Lead) == 0
    with Session(db) as session:
        row = session.scalars(select(SubmissionLog)).one()
    assert (row.outcome, row.lead_id) == ("invalid", record["payload"]["lead_id"])
    assert row.codes == [record["expected"]["errors"][0]["code"]]


@pytest.mark.parametrize("body", [b"", b"{broken", b"[]", b'"text"', b"null"])
def test_malformed_body(api, body):
    answer = api.post("/leads", content=body, headers={"Content-Type": "application/json"})
    assert (answer.status_code, answer.json()["outcome"]) == (422, "invalid")


def test_personal_data_in_a_bad_lead_id_is_not_logged(api, db, lead):
    api.post("/leads", json=lead(lead_id="mira@oakmere.example.com"))
    with Session(db) as session:
        assert session.scalars(select(SubmissionLog.lead_id)).one() is None


REVIEW = [r for r in generate() if r["expected"]["outcome"] == "review" and r["wave"] == 1]


@pytest.mark.parametrize("record", REVIEW, ids=lambda r: r["payload"]["lead_id"])
def test_uncertain_lead_is_held_back(api, db, record):
    answer = api.post("/leads", json=record["payload"])
    assert answer.status_code == 202
    assert answer.json()["review_codes"] == record["expected"]["review_codes"]
    with Session(db) as session:
        assert session.scalars(select(SyncJob.state)).all() == ["review"]
    assert (count(db, Company), count(db, Contact)) == (0, 0)


def test_conflicting_company_name_needs_review(api, lead):
    api.post("/leads", json=lead())
    same = api.post(
        "/leads", json=lead(lead_id="T-0002", email="a@oakmere.example.com", company_name="OAKMERE GmbH")
    )
    other = api.post(
        "/leads", json=lead(lead_id="T-0003", email="b@oakmere.example.com", company_name="Elsewhere")
    )
    assert (same.status_code, other.status_code) == (201, 202)
    assert other.json()["review_codes"] == ["COMPANY_NAME_CONFLICT"]


def test_replay_duplicate_and_conflict(api, db, lead):
    first = api.post("/leads", json=lead())
    replay = api.post("/leads", json=lead())
    duplicate = api.post("/leads", json=lead(lead_id="T-0002"))
    conflict = api.post("/leads", json=lead(message="Something else"))
    second_product = api.post("/leads", json=lead(lead_id="T-0003", product_interest="automation"))

    assert (replay.status_code, replay.json()) == (200, first.json() | {"replayed": True})
    assert (duplicate.status_code, duplicate.json()["outcome"]) == (409, "duplicate")
    assert (conflict.status_code, conflict.json()["outcome"]) == (409, "conflict")
    assert second_product.status_code == 201
    assert (count(db, Lead), count(db, Contact), count(db, Company), count(db, SyncJob)) == (2, 1, 1, 2)


def test_concurrent_resends_store_one_lead(api, db, lead):
    with ThreadPoolExecutor(12) as pool:
        codes = list(pool.map(lambda _: api.post("/leads", json=lead()).status_code, range(24)))
    assert sorted(codes) == [200] * 23 + [201]
    assert (count(db, Lead), count(db, SyncJob)) == (1, 1)


def test_concurrent_double_submission_with_new_ids_stores_one_lead(api, db, lead):
    payloads = [lead(lead_id=f"T-{i:04d}") for i in range(24)]
    with ThreadPoolExecutor(12) as pool:
        codes = list(pool.map(lambda p: api.post("/leads", json=p).status_code, payloads))
    assert sorted(codes) == [201] + [409] * 23
    assert (count(db, Lead), count(db, Contact)) == (1, 1)


def test_review_decisions(api, db, lead):
    for i in (1, 2):
        api.post(
            "/leads", json=lead(lead_id=f"T-{i:04d}", last_name="Test", email=f"p{i}@oakmere.example.com")
        )
    approved = api.post("/leads/T-0001/review", json={"decision": "approve"}).json()
    rejected = api.post("/leads/T-0002/review", json={"decision": "reject"}).json()
    assert (approved["status"], approved["stage"], approved["sync"][0]["state"]) == (
        "accepted",
        "new",
        "pending",
    )
    assert (rejected["status"], rejected["stage"], rejected["sync"][0]["state"]) == (
        "rejected",
        None,
        "cancelled",
    )
    assert api.post("/leads/T-0001/review", json={"decision": "reject"}).status_code == 409
    assert count(db, Contact) == 1


def test_operator_endpoints_need_the_key(api, lead):
    api.post("/leads", json=lead())
    wrong = {"X-API-Key": "wrong"}
    assert api.get("/leads/T-0001", headers=wrong).status_code == 401
    assert api.get("/metrics", headers=wrong).status_code == 401
    assert api.post("/leads/T-0001/review", json={"decision": "approve"}, headers=wrong).status_code == 401
    assert api.post("/leads/T-0001/stage", json={"stage": "won"}, headers=wrong).status_code == 401
    assert api.post("/leads", json=lead(), headers=wrong).status_code == 200


def test_unknown_lead(api):
    assert api.get("/leads/T-9999").status_code == 404
    assert api.post("/leads/T-9999/review", json={"decision": "approve"}).status_code == 404


def test_metrics_are_counted_from_what_happened(api, lead):
    api.post("/leads", json=lead())
    api.post("/leads", json=lead())
    api.post("/leads", json=lead(lead_id="T-0002"))
    api.post("/leads", json=lead(lead_id="T-0003", email=None))
    metrics = api.get("/metrics").json()
    assert metrics["submissions"] == {
        "accepted": 1, "review": 0, "duplicate": 1, "replay": 1, "conflict": 0, "invalid": 1,
    }  # fmt: skip
    assert metrics["leads_by_source"] == {"referral": {"HOT": 1, "WARM": 0, "COLD": 0}}
    assert metrics["sync"]["sync_rate"] == 0.0
    assert metrics["simulated_pipeline"]["simulated_win_rate"] is None


def test_database_outage_is_reported_as_retryable(api, lead, monkeypatch):
    from sqlalchemy.exc import OperationalError

    def broken(*args):
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr("app.services.intake.submit", broken)
    answer = api.post("/leads", json=lead())
    assert (answer.status_code, answer.headers["Retry-After"]) == (503, "5")
    assert "connection refused" not in answer.text


def test_openapi_documents_the_lead_schema(api):
    operation = api.get("/openapi.json").json()["paths"]["/leads"]["post"]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert "consent_to_processing" in schema["required"]
    assert {"200", "201", "202", "409", "422", "503"} <= operation["responses"].keys()


def test_migration_matches_the_models(db):
    with db.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_dashboard_and_csv_hold_no_personal_data(api, lead, tmp_path):
    from dashboard.build import build

    api.post("/leads", json=lead())
    build(tmp_path)
    page = (tmp_path / "dashboard.html").read_text(encoding="utf-8")
    exported = (tmp_path / "metrics.csv").read_text(encoding="utf-8")
    assert "{{" not in page and "Submissions received" in page
    assert "submissions,accepted,1" in exported.splitlines()
    for private in ("mira", "costa", "oakmere"):
        assert private not in (page + exported).lower()


def test_rejected_values_never_reach_the_answer(api, lead):
    answer = api.post("/leads", json=lead(email="private-person@somewhere.io", secret_note="hidden"))
    assert "private-person" not in json.dumps(answer.json()) and "secret_note" not in answer.text


def test_health(api, db):
    assert api.get("/health").json() == {"status": "ok"}
    with db.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) == "leads_test"
