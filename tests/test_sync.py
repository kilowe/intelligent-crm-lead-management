import logging
import threading

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app import worker
from app.crm.base import CRMError, ErrorCategory
from app.crm.hubspot import HubSpotCRM
from app.crm.mock import STAGES, MockCRM
from app.models import CRMLink, MockCRMAssociation, MockCRMObject, SyncJob, SyncLog
from app.services import sync
from scripts.common import matches
from scripts.seed_leads import expected_objects, generate
from tests.fake_hubspot import PORTAL, STAGE_MAP, TOKEN, FakeHubSpot, error


def drain(db, crm, settings, limit=2000) -> list[sync.Outcome]:
    outcomes = []
    while (claim := sync.claim_next(db, settings)) and len(outcomes) < limit:
        outcomes.append(sync.run_job(db, crm, settings, claim))
        with Session(db) as session:  # do not wait for Retry-After in tests
            session.execute(update(SyncJob).values(next_attempt_at=func.clock_timestamp()))
            session.commit()
    return outcomes


def mock_objects(db) -> dict[str, int]:
    with Session(db) as session:
        query = select(MockCRMObject.object_type, func.count()).group_by(MockCRMObject.object_type)
        return {row[0]: row[1] for row in session.execute(query)}


def job(db) -> SyncJob:
    with Session(db) as session:
        return session.scalars(select(SyncJob).order_by(SyncJob.id.desc())).first()


class Failing(MockCRM):
    """Raises the planned errors on contact upserts, then behaves normally."""

    def __init__(self, engine, *errors: CRMError):
        super().__init__(engine)
        self.errors = list(errors)

    def upsert_contact(self, data):
        if self.errors:
            raise self.errors.pop(0)
        return super().upsert_contact(data)


def test_lead_becomes_company_contact_deal_and_associations(api, db, settings, lead):
    api.post("/leads", json=lead())
    assert [o.state for o in drain(db, MockCRM(db), settings)] == ["synced"]
    assert mock_objects(db) == {"company": 1, "contact": 1, "deal": 1}
    ids = api.get("/leads/T-0001").json()["crm_ids"]
    assert ids.keys() == {"company", "contact", "deal"}
    with Session(db) as session:
        pairs = {(a.from_id, a.to_id) for a in session.scalars(select(MockCRMAssociation))}
    company, contact, deal = (int(ids[k]) for k in ("company", "contact", "deal"))
    assert pairs == {(contact, company), (deal, contact), (deal, company)}


def test_cold_lead_gets_no_deal_and_a_second_product_shares_the_contact(api, db, settings, lead):
    api.post("/leads", json=lead())
    api.post("/leads", json=lead(lead_id="T-0002", product_interest="automation"))
    api.post(
        "/leads",
        json=lead(lead_id="T-0003", email="b@oakmere.example.com", requested_demo=False,
                  product_interest="other", team_size=3, source="newsletter"),
    )  # fmt: skip
    drain(db, MockCRM(db), settings)
    assert mock_objects(db) == {"company": 1, "contact": 2, "deal": 2}


def test_review_leads_never_reach_the_crm(api, db, settings, lead):
    api.post("/leads", json=lead(last_name="Test"))
    assert drain(db, MockCRM(db), settings) == []
    api.post("/leads/T-0001/review", json={"decision": "approve"})
    assert [o.state for o in drain(db, MockCRM(db), settings)] == ["synced"]


def test_whole_data_set_with_injected_faults(api, db, settings):
    records = generate()
    answers = [
        {"record": r, "body": api.post("/leads", json=r["payload"]).json()}
        for r in sorted(records, key=lambda r: r["wave"])
    ]
    assert [a for a in answers if not matches(a)] == []
    outcomes = drain(db, MockCRM(db, fault_every=9), settings)
    assert {o.error.http_status for o in outcomes if o.error} == {429, 503, None}
    assert mock_objects(db) == expected_objects(records)
    jobs = api.get("/metrics").json()["sync"]["jobs_by_state"]
    assert (jobs["synced"], jobs["failed"], jobs["retry"], jobs["pending"]) == (130, 0, 0, 0)


@pytest.mark.parametrize("category", [ErrorCategory.TEMPORARY, ErrorCategory.RATE_LIMIT])
def test_temporary_errors_are_retried_up_to_the_limit(api, db, settings, lead, category):
    api.post("/leads", json=lead())
    crm = Failing(db, *[CRMError(category, http_status=503) for _ in range(99)])
    assert [o.state for o in drain(db, crm, settings)] == ["retry"] * 4 + ["failed"]
    assert (job(db).attempts, job(db).error_category) == (5, category)

    crm.errors.clear()
    assert sync.requeue_failed(db) == 1
    assert [o.state for o in drain(db, crm, settings)] == ["synced"]
    assert mock_objects(db) == {"company": 1, "contact": 1, "deal": 1}


@pytest.mark.parametrize("category", [ErrorCategory.INVALID, ErrorCategory.AUTH, ErrorCategory.CONFIG])
def test_permanent_errors_fail_at_once(api, db, settings, lead, category):
    api.post("/leads", json=lead())
    (outcome,) = drain(db, Failing(db, CRMError(category)), settings)
    assert outcome.state == "failed"
    assert outcome.blocks_worker is (category is not ErrorCategory.INVALID)


def test_retry_after_is_respected(api, db, settings, lead):
    api.post("/leads", json=lead())
    crm = Failing(db, CRMError(ErrorCategory.RATE_LIMIT, http_status=429, retry_after=60))
    sync.run_job(db, crm, settings, sync.claim_next(db, settings))
    with db.connect() as connection:
        wait = connection.scalar(text("SELECT extract(epoch FROM next_attempt_at - now()) FROM sync_jobs"))
    assert 58 < wait <= 60
    assert sync.claim_next(db, settings) is None


def test_backoff_grows_and_is_capped(settings):
    real = settings.model_copy(update={"sync_backoff_seconds": 2.0, "sync_backoff_max_seconds": 20.0})
    for attempt, expected in ((1, 2), (2, 4), (3, 8), (9, 20)):
        assert 0.75 * expected <= sync.retry_delay(real, attempt, None) <= 1.25 * expected
    assert sync.retry_delay(real, 1, 90) == 90


@pytest.mark.parametrize("step", ["upsert_contact", "associate", "find_or_create_deal"])
def test_job_interrupted_midway_is_taken_over(api, db, settings, lead, step):
    """The worker process dies: no error handling runs, only the lease is left behind."""

    class Killed(BaseException):
        pass

    def die(*args):
        raise Killed

    api.post("/leads", json=lead())
    crm = MockCRM(db)
    setattr(crm, step, die)
    with pytest.raises(Killed):
        sync.run_job(db, crm, settings, sync.claim_next(db, settings))
    assert sync.claim_next(db, settings) is None, "the lease still protects the job"

    with Session(db) as session:
        session.execute(update(SyncJob).values(locked_until=func.now() - text("interval '1 second'")))
        session.commit()
    assert [o.state for o in drain(db, MockCRM(db), settings)] == ["synced"]
    assert job(db).attempts == 2
    assert mock_objects(db) == {"company": 1, "contact": 1, "deal": 1}


def test_worker_that_lost_its_lease_cannot_change_the_result(api, db, settings, lead):
    api.post("/leads", json=lead())
    slow = sync.claim_next(db, settings)
    with Session(db) as session:
        session.execute(update(SyncJob).values(locked_until=func.now() - text("interval '1 second'")))
        session.commit()
    drain(db, MockCRM(db), settings)
    sync.run_job(db, Failing(db, CRMError(ErrorCategory.INVALID)), settings, slow)
    assert job(db).state == "synced"


def test_parallel_workers_do_not_duplicate_anything(api, db, settings, lead):
    for i in range(20):
        api.post("/leads", json=lead(lead_id=f"T-{i:04d}", email=f"p{i}@oakmere.example.com"))

    class NoUniqueKeys(MockCRM):
        """A CRM without protection of its own: only our locks and links prevent duplicates."""

        created: list[str] = []

        def find_or_create_company(self, data):
            self.created.append(data.domain)
            return super().find_or_create_company(data)

    crm = NoUniqueKeys(db)

    def work():
        while claim := sync.claim_next(db, settings):
            sync.run_job(db, crm, settings, claim)

    threads = [threading.Thread(target=work) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert crm.created == ["oakmere.example.com"]
    assert mock_objects(db) == {"company": 1, "contact": 20, "deal": 20}
    with Session(db) as session:
        assert session.scalar(select(func.count()).select_from(SyncLog)) == 20


def test_stage_change_follows_the_pipeline(api, db, settings, lead):
    api.post("/leads", json=lead())
    move = lambda stage: api.post("/leads/T-0001/stage", json={"stage": stage})  # noqa: E731
    assert move("demo_scheduled").status_code == 409, "the deal is not in the CRM yet"
    drain(db, MockCRM(db), settings)
    assert move("won").status_code == 409
    assert move("somewhere").status_code == 422
    assert move("demo_scheduled").status_code == 200
    drain(db, MockCRM(db), settings)
    with Session(db) as session:
        deal = session.scalars(select(MockCRMObject).where(MockCRMObject.object_type == "deal")).one()
    assert deal.properties["dealstage"] == "demo_scheduled"
    assert deal.properties["dealname"] == "Oakmere - analytics"


def test_mock_refuses_an_incomplete_stage_list(db):
    with pytest.raises(CRMError) as caught:
        MockCRM(db, stages=STAGES - {"won"}).verify()
    assert caught.value.category is ErrorCategory.CONFIG


def hubspot(remote: FakeHubSpot) -> HubSpotCRM:
    return HubSpotCRM(TOKEN, PORTAL, "p1", STAGE_MAP, transport=remote.transport, sleep=lambda _: None)


def test_sync_through_the_hubspot_adapter(api, db, settings, lead):
    """The full job against the imitation server, with a rate limit, an outage and a lost answer."""
    remote = FakeHubSpot()
    remote.script = {
        ("POST", "/2026-09/companies"): [None, "lost"],
        ("POST", "/contacts/batch/upsert"): [error(429, "RATE_LIMITS", {"Retry-After": "1"})],
        ("PUT", "/associations/default/"): [error(503, "UNAVAILABLE")],
        ("POST", "/2026-09/deals"): ["lost"],
    }
    api.post("/leads", json=lead())
    states = [o.state for o in drain(db, hubspot(remote), settings)]
    assert states == ["retry"] * 4 + ["synced"]
    assert {kind: len(items) for kind, items in remote.objects.items()} == {
        "companies": 1,
        "contacts": 1,
        "deals": 1,
    }
    assert len(remote.associations) == 6  # three pairs, readable from both sides
    with Session(db) as session:
        assert set(session.scalars(select(CRMLink.account))) == {f"hubspot:{PORTAL}"}
        assert "a43683b0-5717-4ceb-80b4-104d02915d8c" in session.scalars(select(SyncLog.correlation_id)).all()


def test_links_of_one_account_are_not_used_for_another(api, db, settings, lead):
    api.post("/leads", json=lead())
    drain(db, MockCRM(db), settings)
    with Session(db) as session:
        session.execute(update(SyncJob).values(state="pending"))
        session.commit()
    remote = FakeHubSpot()
    drain(db, hubspot(remote), settings)
    assert len(remote.objects["deals"]) == 1
    assert api.get("/leads/T-0001").json()["crm_ids"]["deal"] not in remote.objects["deals"]


def test_worker_keeps_jobs_waiting_when_the_account_is_wrong(api, db, lead, monkeypatch, caplog):
    remote = FakeHubSpot()
    remote.account_type = "STANDARD"
    stop = threading.Event()

    def build(settings):
        stop.set()  # one round is enough
        return hubspot(remote)

    api.post("/leads", json=lead())
    monkeypatch.setattr(worker, "build_client", build)
    with caplog.at_level(logging.INFO, logger="worker"):
        worker.run(stop)
    assert (job(db).state, job(db).attempts) == ("pending", 0)
    assert remote.writes() == []
    assert "not a developer test account" in caplog.text


def test_logs_hold_neither_token_nor_personal_data(api, db, lead, monkeypatch, caplog):
    remote = FakeHubSpot()
    remote.script = {("POST", "/contacts/batch/upsert"): [error(400, "VALIDATION_ERROR")]}
    stop = threading.Event()
    crm = hubspot(remote)
    original = sync.run_job

    def run_once(*args):
        stop.set()
        return original(*args)

    api.post("/leads", json=lead())
    monkeypatch.setattr(worker, "build_client", lambda settings: crm)
    monkeypatch.setattr(sync, "run_job", run_once)
    with caplog.at_level(logging.INFO, logger="worker"):
        worker.run(stop)
    text_logged = "\n".join(r.getMessage() for r in caplog.records if r.name == "worker")
    assert "state=failed error=invalid status=400" in text_logged
    with db.connect() as connection:
        journal = str(connection.execute(text("SELECT * FROM sync_log")).all())
    for private in (TOKEN, "mira", "oakmere", "Costa", "refused"):
        assert private not in text_logged + journal
