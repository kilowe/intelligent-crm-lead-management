import secrets

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from app.config import Settings, get_settings
from app.crm import account_key
from app.db import get_session
from app.models import CRMLink, Lead
from app.schemas import LeadIn, LeadResult, LeadView, ReviewDecision, StageChange, SyncView
from app.services import intake, pipeline, reporting

STATUS_CODES = {"accepted": 201, "review": 202, "duplicate": 409, "conflict": 409, "invalid": 422}

app = FastAPI(
    title="Intelligent CRM and Lead Management",
    description="Portfolio prototype. Accepts fictional leads on reserved domains only.",
    version="0.1.0",
)


@app.exception_handler(OperationalError)
def database_unavailable(request: Request, exc: OperationalError) -> JSONResponse:
    return JSONResponse({"detail": "storage unavailable, retry later"}, 503, {"Retry-After": "5"})


def require_operator(x_api_key: str = Header(default=""), settings: Settings = Depends(get_settings)) -> None:
    if not secrets.compare_digest(x_api_key.encode(), settings.operator_api_key.get_secret_value().encode()):
        raise HTTPException(401, "missing or wrong X-API-Key")


@app.get("/health")
def health(session: Session = Depends(get_session)) -> dict[str, str]:
    session.execute(text("SELECT 1"))
    return {"status": "ok"}


async def json_body(request: Request) -> object:
    try:
        return await request.json()
    except ValueError:
        return None  # handled, logged and answered like any other invalid payload


@app.post(
    "/leads",
    response_model=LeadResult,
    status_code=201,
    responses={
        200: {"model": LeadResult, "description": "Replay: this exact submission was stored before"},
        202: {"model": LeadResult, "description": "Stored, waiting for a person. Nothing goes to the CRM"},
        409: {"model": LeadResult, "description": "Duplicate request, or lead_id reused with other data"},
        422: {"model": LeadResult, "description": "Invalid. Only the error codes are kept"},
        503: {"description": "Database unavailable. Safe to retry with the same lead_id"},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": LeadIn.model_json_schema()}},
        }
    },
)
def post_lead(
    response: Response, payload: object = Depends(json_body), session: Session = Depends(get_session)
) -> LeadResult:
    result = intake.submit(session, payload)
    response.status_code = 200 if result.replayed else STATUS_CODES[result.outcome]
    return result


def lead_view(session: Session, lead: Lead, account: str) -> LeadView:
    wanted = {"deal": lead.id, "contact": lead.contact_id, "company": lead.company_id}
    links = session.scalars(
        select(CRMLink).where(
            CRMLink.account == account, CRMLink.local_id.in_([v for v in wanted.values() if v])
        )
    )
    fields = {name: getattr(lead, name) for name in LeadView.model_fields if name not in ("sync", "crm_ids")}
    return LeadView(
        **fields,
        sync=[
            SyncView(
                kind=job.kind,
                state=job.state,
                attempts=job.attempts,
                error_category=job.error_category,
                next_attempt_at=job.next_attempt_at if job.state in ("pending", "retry") else None,
                finished_at=job.finished_at,
            )
            for job in lead.jobs
        ],
        crm_ids={
            link.object_type: link.crm_id for link in links if wanted[link.object_type] == link.local_id
        },
    )


@app.get("/leads/{lead_id}", response_model=LeadView, dependencies=[Depends(require_operator)])
def get_lead(
    lead_id: str, session: Session = Depends(get_session), settings: Settings = Depends(get_settings)
) -> LeadView:
    lead = session.scalars(select(Lead).where(Lead.lead_id == lead_id)).one_or_none()
    if lead is None:
        raise HTTPException(404, "unknown lead")
    return lead_view(session, lead, account_key(settings))


@app.post("/leads/{lead_id}/review", response_model=LeadView, dependencies=[Depends(require_operator)])
def review_lead(
    lead_id: str,
    body: ReviewDecision,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> LeadView:
    try:
        lead = pipeline.decide_review(session, lead_id, body.decision == "approve")
    except pipeline.NotAllowed as exc:
        raise HTTPException(409, str(exc)) from exc
    if lead is None:
        raise HTTPException(404, "unknown lead")
    return lead_view(session, lead, account_key(settings))


@app.post("/leads/{lead_id}/stage", response_model=LeadView, dependencies=[Depends(require_operator)])
def change_stage(
    lead_id: str,
    body: StageChange,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> LeadView:
    try:
        lead = pipeline.move_stage(session, lead_id, body.stage)
    except pipeline.NotAllowed as exc:
        raise HTTPException(409, str(exc)) from exc
    if lead is None:
        raise HTTPException(404, "unknown lead")
    return lead_view(session, lead, account_key(settings))


@app.get("/metrics", dependencies=[Depends(require_operator)])
def metrics(session: Session = Depends(get_session)) -> dict:
    return reporting.collect(session)
