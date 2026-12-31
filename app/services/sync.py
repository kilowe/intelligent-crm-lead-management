"""Moves queued leads into the CRM, one job at a time.

Every step looks up or upserts by a stable key and stores the CRM ID as soon as it is
known. A job can therefore stop anywhere and simply be run again.
"""

import random
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import Engine, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import Settings
from app.crm.base import BLOCKING, RETRYABLE, CompanyData, ContactData, CRMClient, CRMError, DealData
from app.models import CRMLink, Lead, SyncJob, SyncLog


@dataclass(frozen=True)
class Claim:
    job_id: int
    owner: str
    attempt: int


@dataclass(frozen=True)
class Outcome:
    state: str
    error: CRMError | None = None

    @property
    def blocks_worker(self) -> bool:
        return self.error is not None and self.error.category in BLOCKING


def claim_next(engine: Engine, settings: Settings) -> Claim | None:
    """Take the oldest due job. An expired lease means its worker died: take it over."""
    owner = str(uuid.uuid4())
    now = func.clock_timestamp()
    due = (
        select(SyncJob.id)
        .where(
            SyncJob.state.in_(["pending", "retry"]),
            SyncJob.next_attempt_at <= now,
            or_(SyncJob.locked_until.is_(None), SyncJob.locked_until < now),
        )
        .order_by(SyncJob.next_attempt_at, SyncJob.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    with Session(engine) as session:
        row = session.execute(
            update(SyncJob)
            .where(SyncJob.id == due)
            .values(
                locked_by=owner,
                locked_until=now + timedelta(seconds=settings.sync_lease_seconds),
                attempts=SyncJob.attempts + 1,
            )
            .returning(SyncJob.id, SyncJob.attempts)
        ).one_or_none()
        session.commit()
    return Claim(row.id, owner, row.attempts) if row else None


def run_job(engine: Engine, crm: CRMClient, settings: Settings, claim: Claim) -> Outcome:
    started = time.monotonic()
    if claim.attempt > settings.sync_max_attempts:
        # Only reachable when workers died during earlier attempts.
        outcome = Outcome("failed")
    else:
        try:
            _synchronise(engine, crm, claim.job_id)
            outcome = Outcome("synced")
        except CRMError as exc:
            again = exc.category in RETRYABLE and claim.attempt < settings.sync_max_attempts
            outcome = Outcome("retry" if again else "failed", exc)
    _finish(engine, settings, claim, outcome, round((time.monotonic() - started) * 1000))
    return outcome


def _synchronise(engine: Engine, crm: CRMClient, job_id: int) -> None:
    with Session(engine, expire_on_commit=False) as session:
        job = session.get_one(SyncJob, job_id)
        lead = job.lead
        contact, company = lead.contact, lead.company

    if job.kind == "stage":
        with _exclusive(engine, [f"lead:{lead.id}"]):
            with Session(engine) as session:
                stage = session.scalar(select(Lead.stage).where(Lead.id == lead.id))
            crm.update_deal_stage(_linked(engine, crm.account, "deal", lead.id), stage)
        return

    # Two leads from the same company or person must not be processed side by side.
    keys = [f"contact:{contact.id}"] + ([f"company:{company.id}"] if company else [])
    with _exclusive(engine, keys):
        # Company first: HubSpot can create one by itself from a new contact's email domain.
        company_id = None
        if company:
            company_id = _linked(engine, crm.account, "company", company.id)
            if company_id is None:
                company_id = crm.find_or_create_company(
                    CompanyData(company.domain, company.name, company.country)
                )
                _link(engine, crm.account, "company", company.id, company_id)

        contact_id = crm.upsert_contact(
            ContactData(contact.email, contact.first_name, contact.last_name, contact.country)
        )
        _link(engine, crm.account, "contact", contact.id, contact_id)
        if company_id:
            crm.associate("contacts", contact_id, "companies", company_id)

        if lead.stage is None:
            return
        deal_id = _linked(engine, crm.account, "deal", lead.id)
        if deal_id is None:
            deal_id = crm.find_or_create_deal(_deal_data(lead))
            _link(engine, crm.account, "deal", lead.id, deal_id)
        crm.associate("deals", deal_id, "contacts", contact_id)
        if company_id:
            crm.associate("deals", deal_id, "companies", company_id)


def _deal_data(lead: Lead) -> DealData:
    lines = [f"{lead.category} ({lead.score}/100)", *lead.score_reasons]
    if lead.message:
        lines.append(f"Message: {lead.message}")
    name = f"{lead.company_name or lead.company_domain or lead.last_name} - {lead.product_interest}"
    return DealData(lead.lead_id, name, lead.stage, "\n".join(lines))


@contextmanager
def _exclusive(engine: Engine, keys: list[str]):
    """Session-level advisory locks, taken in a fixed order and freed with the connection."""
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        try:
            for key in sorted(keys):
                connection.execute(text("SELECT pg_advisory_lock(hashtextextended(:k, 0))"), {"k": key})
            yield
        finally:
            connection.execute(text("SELECT pg_advisory_unlock_all()"))


def _linked(engine: Engine, account: str, object_type: str, local_id: int) -> str | None:
    with Session(engine) as session:
        return session.scalar(
            select(CRMLink.crm_id).where(
                CRMLink.account == account, CRMLink.object_type == object_type, CRMLink.local_id == local_id
            )
        )


def _link(engine: Engine, account: str, object_type: str, local_id: int, crm_id: str) -> None:
    statement = insert(CRMLink).values(
        account=account, object_type=object_type, local_id=local_id, crm_id=crm_id
    )
    with Session(engine) as session:
        # A contact that was merged in the CRM comes back with another ID: follow it.
        session.execute(
            statement.on_conflict_do_update(constraint="uq_crm_links_local", set_={"crm_id": crm_id})
        )
        session.commit()


def retry_delay(settings: Settings, attempt: int, retry_after: float | None) -> float:
    backoff = min(settings.sync_backoff_seconds * 2 ** (attempt - 1), settings.sync_backoff_max_seconds)
    backoff *= random.uniform(0.75, 1.25)
    return max(backoff, retry_after or 0.0)


def _finish(engine: Engine, settings: Settings, claim: Claim, outcome: Outcome, duration_ms: int) -> None:
    error = outcome.error
    now = func.clock_timestamp()
    values = {
        "state": outcome.state,
        "error_category": error.category if error else None,
        "locked_by": None,
        "locked_until": None,
    }
    if outcome.state == "retry":
        delay = retry_delay(settings, claim.attempt, error.retry_after)
        values["next_attempt_at"] = now + timedelta(seconds=delay)
    else:
        values["finished_at"] = now
    with Session(engine) as session:
        # If the lease expired and another worker took over, that worker decides.
        session.execute(
            update(SyncJob)
            .where(SyncJob.id == claim.job_id, SyncJob.locked_by == claim.owner)
            .values(**values)
        )
        session.add(
            SyncLog(
                job_id=claim.job_id,
                attempt=claim.attempt,
                outcome=outcome.state,
                error_category=values["error_category"],
                http_status=error.http_status if error else None,
                correlation_id=error.correlation_id if error else None,
                duration_ms=duration_ms,
            )
        )
        session.commit()


def requeue_failed(engine: Engine) -> int:
    with Session(engine) as session:
        result = session.execute(
            update(SyncJob)
            .where(SyncJob.state == "failed")
            .values(
                state="pending",
                attempts=0,
                error_category=None,
                finished_at=None,
                next_attempt_at=func.clock_timestamp(),
            )
        )
        session.commit()
        return result.rowcount
