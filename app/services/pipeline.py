"""Decisions a person takes: clearing review cases and moving deals along the pipeline."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Lead, SyncJob
from app.services.intake import clear_for_crm

TRANSITIONS = {
    "new": {"demo_scheduled", "lost"},
    "demo_scheduled": {"proposal", "lost"},
    "proposal": {"won", "lost"},
    "won": set(),
    "lost": set(),
}


class NotAllowed(Exception):
    """The requested change does not fit the current state."""


def _locked(session: Session, lead_id: str) -> Lead | None:
    return session.scalars(select(Lead).where(Lead.lead_id == lead_id).with_for_update()).one_or_none()


def decide_review(session: Session, lead_id: str, approve: bool) -> Lead | None:
    lead = _locked(session, lead_id)
    if lead is None:
        return None
    if lead.status != "review":
        raise NotAllowed("the lead is not waiting for a review")
    job = next(j for j in lead.jobs if j.kind == "lead")
    if approve:
        clear_for_crm(session, lead)
        job.state = "pending"
    else:
        lead.status = "rejected"
        job.state = "cancelled"
    session.commit()
    return lead


def move_stage(session: Session, lead_id: str, stage: str) -> Lead | None:
    lead = _locked(session, lead_id)
    if lead is None:
        return None
    if lead.stage is None:
        raise NotAllowed("the lead has no deal")
    if any(j.kind == "lead" and j.state != "synced" for j in lead.jobs):
        raise NotAllowed("the deal is not in the CRM yet")
    if stage not in TRANSITIONS[lead.stage]:
        raise NotAllowed(f"cannot move from {lead.stage} to {stage}")
    lead.stage = stage
    # The job pushes whatever the stage is when it runs, so order does not matter.
    session.add(SyncJob(lead=lead, kind="stage", state="pending"))
    session.commit()
    return lead
