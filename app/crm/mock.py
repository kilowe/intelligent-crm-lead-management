"""A stand-in CRM for running everything locally. It is NOT HubSpot and proves nothing about it.

Objects live in their own mock_crm_* tables. Failures can be injected to exercise the
retry logic, including the awkward one: the write happened but the answer was lost.
"""

import itertools

from sqlalchemy import Engine, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.crm.base import CompanyData, ContactData, CRMError, DealData, ErrorCategory
from app.models import MockCRMAssociation, MockCRMObject

FAULTS = ("rate_limit", "outage", "lost_response")
STAGES = {"new", "demo_scheduled", "proposal", "won", "lost"}


class MockCRM:
    account = "mock"

    def __init__(self, engine: Engine, fault_every: int = 0, stages: set[str] | None = None):
        self._engine = engine
        self._fault_every = fault_every
        self._faults = itertools.cycle(FAULTS)
        self._writes = 0
        self._stages = STAGES if stages is None else stages

    def verify(self) -> None:
        if missing := STAGES - self._stages:
            raise CRMError(ErrorCategory.CONFIG, detail=f"unmapped stages: {sorted(missing)}")

    def find_or_create_company(self, data: CompanyData) -> str:
        return self._put(
            "company", data.domain, {"name": data.name, "country": data.country}, overwrite=False
        )

    def upsert_contact(self, data: ContactData) -> str:
        properties = {"firstname": data.first_name, "lastname": data.last_name, "country": data.country}
        return self._put("contact", data.email, properties, overwrite=True)

    def find_or_create_deal(self, data: DealData) -> str:
        self._check_stage(data.stage)
        properties = {"dealname": data.name, "dealstage": data.stage, "description": data.description}
        return self._put("deal", data.lead_id, properties, overwrite=False)

    def update_deal_stage(self, deal_id: str, stage: str) -> None:
        self._check_stage(stage)
        lose_response = self._maybe_fail()
        with Session(self._engine) as session:
            merged = MockCRMObject.properties.op("||")({"dealstage": stage})
            session.execute(
                update(MockCRMObject)
                .where(MockCRMObject.id == int(deal_id), MockCRMObject.object_type == "deal")
                .values(properties=merged)
            )
            session.commit()
        self._answer(lose_response)

    def associate(self, from_type: str, from_id: str, to_type: str, to_id: str) -> None:
        lose_response = self._maybe_fail()
        with Session(self._engine) as session:
            session.execute(
                insert(MockCRMAssociation)
                .values(from_id=int(from_id), to_id=int(to_id))
                .on_conflict_do_nothing()
            )
            session.commit()
        self._answer(lose_response)

    def _check_stage(self, stage: str) -> None:
        if stage not in self._stages:
            raise CRMError(ErrorCategory.CONFIG, detail=f"unknown stage: {stage}")

    def _put(self, object_type: str, key: str, properties: dict, *, overwrite: bool) -> str:
        lose_response = self._maybe_fail()
        statement = insert(MockCRMObject).values(
            object_type=object_type, unique_key=key, properties=properties
        )
        index = ["object_type", "unique_key"]
        if overwrite:
            statement = statement.on_conflict_do_update(index_elements=index, set_={"properties": properties})
        else:
            statement = statement.on_conflict_do_nothing(index_elements=index)
        with Session(self._engine) as session:
            session.execute(statement)
            object_id = session.scalar(
                select(MockCRMObject.id).where(
                    MockCRMObject.object_type == object_type, MockCRMObject.unique_key == key
                )
            )
            session.commit()
        self._answer(lose_response)
        return str(object_id)

    def _maybe_fail(self) -> bool:
        """Raises before the write, or returns True when the write should succeed unheard."""
        self._writes += 1
        if not self._fault_every or self._writes % self._fault_every:
            return False
        fault = next(self._faults)
        if fault == "rate_limit":
            raise CRMError(ErrorCategory.RATE_LIMIT, http_status=429, retry_after=1.0)
        if fault == "outage":
            raise CRMError(ErrorCategory.TEMPORARY, http_status=503)
        return True

    @staticmethod
    def _answer(lose_response: bool) -> None:
        if lose_response:
            raise CRMError(ErrorCategory.TEMPORARY, detail="response lost after the write")
