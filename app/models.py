from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


class Company(Base):
    """One row per company domain. Only created for leads that are cleared for the CRM."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(primary_key=True)
    domain: Mapped[str] = mapped_column(String(253), unique=True)
    name: Mapped[str | None] = mapped_column(String(200))
    country: Mapped[str | None] = mapped_column(String(2))


class Contact(Base):
    """One row per email address. Only created for leads that are cleared for the CRM."""

    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    first_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    country: Mapped[str | None] = mapped_column(String(2))


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (
        CheckConstraint("status IN ('accepted', 'review', 'rejected')", name="ck_leads_status"),
        CheckConstraint("category IN ('HOT', 'WARM', 'COLD')", name="ck_leads_category"),
        CheckConstraint("score BETWEEN 0 AND 100", name="ck_leads_score"),
        CheckConstraint("consent_to_processing", name="ck_leads_consent"),
        # The same person asking for the same product again is a duplicate, even when
        # two requests arrive at the same moment. A rejected lead does not block a new one.
        Index(
            "uq_leads_open_request",
            "email",
            "product_interest",
            unique=True,
            postgresql_where=text("status <> 'rejected'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[str] = mapped_column(String(64), unique=True)
    payload_hash: Mapped[str] = mapped_column(String(64))
    submitted_at: Mapped[datetime]
    received_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())

    first_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(254))
    company_name: Mapped[str | None] = mapped_column(String(200))
    company_domain: Mapped[str | None] = mapped_column(String(253))
    country: Mapped[str | None] = mapped_column(String(2))
    team_size: Mapped[int | None]
    product_interest: Mapped[str] = mapped_column(String(32))
    message: Mapped[str | None] = mapped_column(String(2000))
    source: Mapped[str] = mapped_column(String(32))
    requested_demo: Mapped[bool]
    consent_to_processing: Mapped[bool]

    status: Mapped[str] = mapped_column(String(16))
    review_codes: Mapped[list[str]] = mapped_column(JSONB)
    score: Mapped[int]
    category: Mapped[str] = mapped_column(String(8))
    score_reasons: Mapped[list[str]] = mapped_column(JSONB)
    # Local pipeline stage. Null when the lead gets no deal (COLD) or is not cleared yet.
    stage: Mapped[str | None] = mapped_column(String(32))

    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id"))
    company: Mapped[Company | None] = relationship()
    contact: Mapped[Contact | None] = relationship()
    jobs: Mapped[list["SyncJob"]] = relationship(back_populates="lead", order_by="SyncJob.id")


class SubmissionLog(Base):
    """One row per request, without personal data. Invalid payloads leave only this trace."""

    __tablename__ = "submission_log"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('accepted', 'review', 'duplicate', 'replay', 'conflict', 'invalid')",
            name="ck_submission_log_outcome",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    received_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())
    lead_id: Mapped[str | None] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(16))
    codes: Mapped[list[str]] = mapped_column(JSONB)


class SyncJob(Base):
    """Persistent queue. A worker owns a job while locked_until is in the future."""

    __tablename__ = "sync_jobs"
    __table_args__ = (
        CheckConstraint("kind IN ('lead', 'stage')", name="ck_sync_jobs_kind"),
        CheckConstraint(
            "state IN ('pending', 'synced', 'retry', 'failed', 'review', 'cancelled')",
            name="ck_sync_jobs_state",
        ),
        Index("uq_sync_jobs_lead", "lead_pk", unique=True, postgresql_where=text("kind = 'lead'")),
        Index("ix_sync_jobs_due", "next_attempt_at", postgresql_where=text("state IN ('pending', 'retry')")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    lead_pk: Mapped[int] = mapped_column(ForeignKey("leads.id"))
    kind: Mapped[str] = mapped_column(String(8))
    state: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())
    locked_until: Mapped[datetime | None]
    locked_by: Mapped[str | None] = mapped_column(String(36))
    error_category: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())
    finished_at: Mapped[datetime | None]
    lead: Mapped[Lead] = relationship(back_populates="jobs")


class SyncLog(Base):
    """One row per attempt. Holds codes only, never a payload or a CRM error message."""

    __tablename__ = "sync_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("sync_jobs.id"), index=True)
    attempt: Mapped[int]
    outcome: Mapped[str] = mapped_column(String(16))
    error_category: Mapped[str | None] = mapped_column(String(16))
    http_status: Mapped[int | None]
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int]
    logged_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())


class CRMLink(Base):
    """Local record <-> CRM record. The account is part of the key, so mock IDs and
    IDs from different HubSpot accounts can never be mixed up."""

    __tablename__ = "crm_links"
    __table_args__ = (UniqueConstraint("account", "object_type", "local_id", name="uq_crm_links_local"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    account: Mapped[str] = mapped_column(String(64))
    object_type: Mapped[str] = mapped_column(String(16))
    local_id: Mapped[int]
    crm_id: Mapped[str] = mapped_column(String(64))
    linked_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())


class MockCRMObject(Base):
    """Storage of the local MockCRM. It stands in for the remote side and is not lead data."""

    __tablename__ = "mock_crm_objects"
    __table_args__ = (UniqueConstraint("object_type", "unique_key", name="uq_mock_crm_objects_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    object_type: Mapped[str] = mapped_column(String(16))
    unique_key: Mapped[str] = mapped_column(String(254))
    properties: Mapped[dict] = mapped_column(JSONB)


class MockCRMAssociation(Base):
    __tablename__ = "mock_crm_associations"

    from_id: Mapped[int] = mapped_column(ForeignKey("mock_crm_objects.id"), primary_key=True)
    to_id: Mapped[int] = mapped_column(ForeignKey("mock_crm_objects.id"), primary_key=True)
