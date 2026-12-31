"""Turns one submission into a stored lead, a review case, or a refusal."""

import hashlib
import re

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Company, Contact, Lead, SubmissionLog, SyncJob
from app.schemas import LEAD_ID, ErrorItem, LeadIn, LeadResult
from app.services.scoring import qualify, words

# Stand-ins for public mailbox providers: these domains say nothing about an employer.
PERSONAL_MAIL_DOMAINS = {"mail.example.net", "inbox.example.net"}
PLACEHOLDER_NAMES = {"test", "asdf", "none", "unknown", "xxx"}
OPT_OUT_WORDS = {"unsubscribe", "opt-out"}
LEGAL_FORMS = {"gmbh", "ag", "inc", "ltd", "llc", "sarl", "bv", "ab", "srl"}

ERROR_CODES = {
    "missing": "REQUIRED",
    "extra_forbidden": "UNKNOWN_FIELD",
    "literal_error": "NOT_ALLOWED",
    "string_too_long": "TOO_LONG",
    "greater_than_equal": "OUT_OF_RANGE",
    "less_than_equal": "OUT_OF_RANGE",
    "string_pattern_mismatch": "BAD_FORMAT",
    "domain_not_reserved": "DOMAIN_NOT_RESERVED",
    "domain_invalid": "BAD_FORMAT",
    "email_invalid": "BAD_FORMAT",
    "lead_id_invalid": "BAD_FORMAT",
    "timezone_missing": "TIMEZONE_MISSING",
    "date_in_future": "DATE_IN_FUTURE",
    "consent_missing": "CONSENT_MISSING",
}


def error_items(exc: ValidationError) -> list[ErrorItem]:
    """Field and code only: the rejected values are never echoed or stored."""
    items = []
    for error in exc.errors(include_input=False, include_url=False, include_context=False):
        code = ERROR_CODES.get(error["type"], "BAD_TYPE")
        name = str(error["loc"][0]) if error["loc"] else "body"
        if code == "UNKNOWN_FIELD":
            name = "body"  # the name itself comes from the caller
        elif code == "CONSENT_MISSING":
            name = "consent_to_processing"
        elif error["type"] == "string_type" and name in LeadIn.model_fields:
            code = "REQUIRED"  # a blank string was normalised to None
        items.append(ErrorItem(field=name, code=code))
    return items


def comparable_name(name: str) -> str:
    return " ".join(w for w in re.sub(r"[\W_]+", " ", name.casefold()).split() if w not in LEGAL_FORMS)


def company_domain_of(lead: LeadIn) -> str | None:
    if lead.company_domain:
        return lead.company_domain
    mail_domain = lead.email.rpartition("@")[2]
    return None if mail_domain in PERSONAL_MAIL_DOMAINS else mail_domain


def review_codes(lead: LeadIn, domain: str | None, known_company: Company | None) -> list[str]:
    codes = []
    mail_domain = lead.email.rpartition("@")[2]
    if domain is None:
        codes.append("COMPANY_UNKNOWN")
    elif mail_domain not in PERSONAL_MAIL_DOMAINS and mail_domain != domain:
        codes.append("EMAIL_COMPANY_MISMATCH")
    if len(lead.last_name) < 2 or lead.last_name.lower() in PLACEHOLDER_NAMES:
        codes.append("NAME_IMPLAUSIBLE")
    text = words(lead.message)
    if text & OPT_OUT_WORDS or "do not contact" in (lead.message or "").lower():
        codes.append("CONTACT_OBJECTION")
    if (
        known_company
        and known_company.name
        and lead.company_name
        and comparable_name(known_company.name) != comparable_name(lead.company_name)
    ):
        codes.append("COMPANY_NAME_CONFLICT")
    return codes


def clear_for_crm(session: Session, lead: Lead) -> None:
    """Attach the canonical company and contact rows and choose the first pipeline stage."""
    if lead.company_domain:
        session.execute(
            insert(Company)
            .values(domain=lead.company_domain, name=lead.company_name, country=lead.country)
            .on_conflict_do_nothing(index_elements=["domain"])
        )
        lead.company = session.scalars(select(Company).where(Company.domain == lead.company_domain)).one()
        lead.company.name = lead.company.name or lead.company_name
        lead.company.country = lead.company.country or lead.country
    session.execute(
        insert(Contact)
        .values(email=lead.email, first_name=lead.first_name, last_name=lead.last_name, country=lead.country)
        .on_conflict_do_nothing(index_elements=["email"])
    )
    lead.contact = session.scalars(select(Contact).where(Contact.email == lead.email)).one()
    # Later leads complete a contact but do not overwrite it.
    lead.contact.first_name = lead.contact.first_name or lead.first_name
    lead.contact.country = lead.contact.country or lead.country
    lead.status = "accepted"
    lead.stage = None if lead.category == "COLD" else "new"


def result_for(lead: Lead, *, replayed: bool = False) -> LeadResult:
    return LeadResult(
        lead_id=lead.lead_id,
        # A rejected review case is still answered as "review" when it is replayed.
        outcome="accepted" if lead.status == "accepted" else "review",
        replayed=replayed,
        score=lead.score,
        category=lead.category,
        score_reasons=lead.score_reasons,
        review_codes=lead.review_codes,
    )


def submit(session: Session, payload: object) -> LeadResult:
    """Stores the submission in one transaction. Safe to repeat and to call concurrently."""
    try:
        data = LeadIn.model_validate(payload)
    except ValidationError as exc:
        raw_id = payload.get("lead_id") if isinstance(payload, dict) else None
        lead_id = raw_id if isinstance(raw_id, str) and LEAD_ID.fullmatch(raw_id) else None
        errors = error_items(exc)
        _log(session, lead_id, "invalid", sorted({e.code for e in errors}))
        session.commit()
        return LeadResult(lead_id=lead_id, outcome="invalid", errors=errors)

    digest = hashlib.sha256(data.model_dump_json().encode()).hexdigest()
    domain = company_domain_of(data)
    known = session.scalars(select(Company).where(Company.domain == domain)).one_or_none() if domain else None
    codes = review_codes(data, domain, known)
    qualification = qualify(data)

    # The unique indexes decide between concurrent requests: the loser waits for the
    # winner to commit, inserts nothing, and is classified by reading the winner's row.
    new_id = session.scalar(
        insert(Lead)
        .values(
            **data.model_dump(exclude={"company_domain"}),
            company_domain=domain,
            payload_hash=digest,
            status="review" if codes else "accepted",
            review_codes=codes,
            score=qualification.score,
            category=qualification.category,
            score_reasons=qualification.reasons,
        )
        .on_conflict_do_nothing()
        .returning(Lead.id)
    )
    if new_id is None:
        result = _classify_existing(session, data.lead_id, digest)
    else:
        lead = session.get_one(Lead, new_id)
        if not codes:
            clear_for_crm(session, lead)
        session.add(SyncJob(lead=lead, kind="lead", state="review" if codes else "pending"))
        result = result_for(lead)

    _log(session, data.lead_id, "replay" if result.replayed else result.outcome, result.review_codes)
    session.commit()
    return result


def _classify_existing(session: Session, lead_id: str, digest: str) -> LeadResult:
    existing = session.scalars(select(Lead).where(Lead.lead_id == lead_id)).one_or_none()
    if existing is None:
        return LeadResult(lead_id=lead_id, outcome="duplicate")
    if existing.payload_hash != digest:
        return LeadResult(lead_id=lead_id, outcome="conflict")
    return result_for(existing, replayed=True)


def _log(session: Session, lead_id: str | None, outcome: str, codes: list[str]) -> None:
    session.add(SubmissionLog(lead_id=lead_id, outcome=outcome, codes=codes))
